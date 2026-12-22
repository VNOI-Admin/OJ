"""Unified Data Exchange views: single hub, 3-tab Import (AI Prompt / Excel / JSON), Templates & Excel/CSV/PDF Export."""

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from lms.models import Subject
from lms.permissions import is_lms_teacher
from lms.services.data_exchange import get_exchange_spec, list_exchange_specs


def _get_spec_or_404(slug):
    spec = get_exchange_spec(slug)
    if not spec:
        raise Http404(f'Không tồn tại danh mục dữ liệu "{slug}".')
    return spec


def _extra_system_context_hint(spec):
    if any(f.name in ('subject_code', 'subject_codes') for f in spec.import_fields):
        subjs = list(Subject.objects.filter(is_active=True).values_list('code', 'name')[:20])
        if subjs:
            return 'Các mã môn học đang có: ' + ', '.join(f'{c} ({n})' for c, n in subjs)
    return ''


@login_required
def data_exchange_hub(request):
    """Centralized Import/Export Hub for all registered LMS catalogs & datasets."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được truy cập Trung tâm Nhập/Xuất dữ liệu.')

    specs = list_exchange_specs(user=request.user)
    grouped = {
        'catalog': {'label': 'Danh mục hệ thống (Tổ, Môn, Chủ đề, Thẻ)', 'items': []},
        'content': {'label': 'Kho học liệu', 'items': []},
        'assessment': {'label': 'Ngân hàng câu hỏi, Đề kiểm tra & Rubric', 'items': []},
        'report': {'label': 'Lớp học & Bảng điểm (Chỉ xuất báo cáo)', 'items': []},
    }
    for s in specs:
        bucket = grouped.get(s.group, grouped['catalog'])
        bucket['items'].append({
            'spec': s,
            'can_import': s.can_import(request.user),
            'can_export': s.can_export(request.user),
        })

    return render(request, 'lms/data_exchange/hub.html', {
        'title': 'Trung tâm Nhập / Xuất dữ liệu LMS (Excel · JSON · AI · CSV · PDF)',
        'nav_tab': ['lms'],
        'grouped': grouped,
    })


@login_required
def data_exchange_import(request, slug):
    """Unified 3-tab Import page (AI Prompt -> JSON, Excel .xlsx, JSON file/text) with dry-run preview & commit."""
    spec = _get_spec_or_404(slug)
    if not spec.can_import(request.user):
        raise PermissionDenied(f'Bạn không có quyền nhập dữ liệu cho "{spec.label}".')

    active_tab = request.POST.get('active_tab') or request.GET.get('tab') or 'ai'
    user_note = (request.POST.get('user_note') or request.GET.get('user_note') or '').strip()
    try:
        prompt_count = max(1, min(50, int(request.POST.get('prompt_count') or request.GET.get('prompt_count') or 10)))
    except ValueError:
        prompt_count = 10

    raw_json = (request.POST.get('raw_json') or '').strip()
    update_existing = request.POST.get('update_existing', '1') in ('1', 'on', 'true')
    preview_rows = []
    preview_json = ''
    parse_errors = []
    commit_stats = None

    if request.method == 'POST':
        action = request.POST.get('action', 'preview')
        if action == 'commit':
            payload_str = request.POST.get('validated_json') or raw_json
            valid_rows, parse_errors = spec.parse_json_payload(payload_str)
            if valid_rows and not parse_errors:
                commit_stats = spec.commit_import(valid_rows, request.user, update_existing=update_existing)
                msg = (
                    f'Nhập "{spec.label}" hoàn tất: +{commit_stats["created"]} mới, '
                    f'{commit_stats["updated"]} cập nhật, {commit_stats["skipped"]} bỏ qua.'
                )
                if commit_stats['errors']:
                    messages.warning(request, msg + f' ({len(commit_stats["errors"])} dòng lỗi)')
                else:
                    messages.success(request, msg)
                    if request.POST.get('redirect_back') == '1':
                        return redirect(spec.back_url_name)
            else:
                preview_rows = valid_rows
        elif action == 'preview_excel':
            active_tab = 'excel'
            up = request.FILES.get('excel_file')
            if not up:
                parse_errors = ['Vui lòng chọn file Excel (.xlsx).']
            elif not up.name.lower().endswith('.xlsx'):
                parse_errors = ['Chỉ hỗ trợ định dạng Excel .xlsx.']
            elif up.size > 10 * 1024 * 1024:
                parse_errors = ['Dung lượng file vượt quá 10MB.']
            else:
                preview_rows, parse_errors = spec.parse_excel_file(up)
        elif action == 'preview_json':
            up = request.FILES.get('json_file')
            if up:
                active_tab = 'json'
                if up.size > 10 * 1024 * 1024:
                    parse_errors = ['Dung lượng file JSON vượt quá 10MB.']
                else:
                    raw_json = up.read().decode('utf-8-sig', errors='replace')
            preview_rows, parse_errors = spec.parse_json_payload(raw_json)

        if preview_rows:
            serializable = []
            for r in preview_rows:
                clean = {}
                for k, v in r.items():
                    clean[k] = str(v) if hasattr(v, 'quantize') else v
                serializable.append(clean)
            preview_json = json.dumps(serializable, ensure_ascii=False)

    ai_prompt = spec.build_ai_prompt(
        user_note=user_note,
        count=prompt_count,
        extra_context=_extra_system_context_hint(spec),
    )

    return render(request, 'lms/data_exchange/import.html', {
        'title': f'Nhập dữ liệu: {spec.label}',
        'nav_tab': ['lms'],
        'spec': spec,
        'active_tab': active_tab,
        'user_note': user_note,
        'prompt_count': prompt_count,
        'ai_prompt': ai_prompt,
        'raw_json': raw_json,
        'update_existing': update_existing,
        'preview_rows': preview_rows,
        'preview_json': preview_json,
        'parse_errors': parse_errors,
        'commit_stats': commit_stats,
        'back_url': reverse(spec.back_url_name),
    })


@login_required
@require_GET
def data_exchange_template(request, slug, fmt):
    """Download ready-to-fill Excel (.xlsx) or JSON (.json) template for any registered spec."""
    spec = _get_spec_or_404(slug)
    if not spec.can_import(request.user):
        raise PermissionDenied('Bạn không có quyền tải mẫu nhập của mục này.')
    fmt = fmt.lower()
    if fmt == 'xlsx':
        data = spec.generate_excel_template()
        resp = HttpResponse(
            data,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="MauNhap_{spec.slug}.xlsx"'
        return resp
    if fmt == 'json':
        data = spec.generate_json_template()
        resp = HttpResponse(data, content_type='application/json; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="MauNhap_{spec.slug}.json"'
        return resp
    raise Http404('Định dạng mẫu chỉ hỗ trợ xlsx hoặc json.')


@login_required
@require_GET
def data_exchange_export(request, slug, fmt):
    """Export any registered LMS catalog/dataset to Excel (.xlsx), CSV (.csv), or PDF (.pdf) honoring GET filters."""
    spec = _get_spec_or_404(slug)
    if not spec.can_export(request.user):
        raise PermissionDenied(f'Bạn không có quyền xuất dữ liệu "{spec.label}".')
    fmt = fmt.lower()
    if fmt == 'xlsx':
        data = spec.export_xlsx(request.user, params=request.GET)
        resp = HttpResponse(
            data,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="CSOJ_{spec.slug}.xlsx"'
        return resp
    if fmt == 'csv':
        data = spec.export_csv(request.user, params=request.GET)
        resp = HttpResponse(data, content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="CSOJ_{spec.slug}.csv"'
        return resp
    if fmt == 'pdf':
        data = spec.export_pdf(request.user, params=request.GET)
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="CSOJ_{spec.slug}.pdf"'
        return resp
    raise Http404('Định dạng xuất chỉ hỗ trợ xlsx, csv hoặc pdf.')
