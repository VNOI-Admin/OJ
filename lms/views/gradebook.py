"""Unified Classroom Gradebook view, manual override/excuse & Excel (.xlsx) export."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from judge.models import Profile
from lms.models import Classroom, CourseItem, GradeEntry
from lms.permissions import is_class_staff
from lms.services.assessment_tools import compute_classroom_participation_summary, suggest_tt22_comment
from lms.services.data_exchange.exporters import export_tabular_csv, export_tabular_pdf
from lms.services.export_excel import build_gradebook_matrix, export_gradebook_xlsx


@login_required
def classroom_gradebook(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được xem Sổ điểm tổng hợp.')

    group_id = request.GET.get('group', '')
    module_id = request.GET.get('module', '')
    category = request.GET.get('category', '')

    matrix = build_gradebook_matrix(
        classroom, group_id=group_id, module_id=module_id, category=category,
    )
    part_map = {r['profile_id']: r for r in compute_classroom_participation_summary(classroom)}
    for row in matrix['rows']:
        pinfo = part_map.get(row['profile'].id, {})
        row['bonus_total'] = pinfo.get('bonus_total', Decimal('0.00'))
        row['oral_avg'] = pinfo.get('oral_avg')
        row['absent_count'] = pinfo.get('absent_count', 0)
        row['tt22_suggestion'] = suggest_tt22_comment(
            row['weighted_avg'],
            bonus_points=row['bonus_total'],
            absent_count=row['absent_count'],
        )

    all_items = matrix['items']
    published_count = sum(1 for it in all_items if it.scores_published)

    return render(request, 'lms/gradebook.html', {
        'title': f'Sổ điểm tổng hợp: {classroom.name}',
        'nav_tab': ['lms'],
        'classroom': classroom,
        'matrix': matrix,
        'published_count': published_count,
        'total_items_count': len(all_items),
        'groups': classroom.groups.all(),
        'modules': classroom.course.modules.all(),
        'category_choices': CourseItem.GRADE_CATEGORY_CHOICES,
        'filters': {'group': group_id, 'module': module_id, 'category': category},
    })


def _safe_next_url(request, fallback_url):
    nxt = (request.POST.get('next') or request.GET.get('next') or '').strip()
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return fallback_url


@login_required
@require_POST
def item_toggle_publish_scores(request, item_id):
    """Toggle or set 4-level score/answer publication policy for a single CourseItem (classroom-scoped, NEVER touches root Quiz/Resource)."""
    from lms.services.scoring import REVIEW_POLICY_META

    item = get_object_or_404(CourseItem.objects.select_related('module__course__classroom', 'resource'), pk=item_id)
    classroom = item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được công bố hoặc khóa công bố điểm.')

    req_policy = (request.POST.get('review_policy') or '').strip()
    if req_policy in ('never', 'score_only', 'after_due', 'after_submit', 'inherit'):
        target_policy = '' if req_policy == 'inherit' else req_policy
        item.set_review_policy(target_policy, by_user=request.user)
        if target_policy == '':
            eff_code, _ = item.effective_review_policy()
            lbl = REVIEW_POLICY_META.get(eff_code, {}).get('label', eff_code)
            messages.info(request, f'Bài "{item.display_title}" (lớp {classroom.name}) đã chuyển về kế thừa mặc định Đề gốc ({lbl}).')
        elif target_policy == 'never':
            messages.warning(request, f'Đã KHÓA điểm & đáp án bài "{item.display_title}" trong lớp {classroom.name} (chỉ áp dụng riêng lớp này).')
        else:
            lbl = REVIEW_POLICY_META.get(target_policy, {}).get('label', target_policy)
            messages.success(request, f'Đã chuyển chế độ công bố bài "{item.display_title}" (lớp {classroom.name}) → {lbl}.')
        return redirect(_safe_next_url(request, request.META.get('HTTP_REFERER') or f'/lms/classes/{classroom.code}/gradebook/'))

    explicit = (request.POST.get('publish') or '').strip()
    if explicit in ('1', 'true', 'on'):
        new_state = True
    elif explicit in ('0', 'false', 'off'):
        new_state = False
    else:
        new_state = not item.scores_published

    item.set_scores_published(new_state, by_user=request.user)
    if new_state:
        messages.success(request, f'Đã CÔNG BỐ điểm bài "{item.display_title}" cho học sinh lớp {classroom.name}.')
    else:
        messages.warning(request, f'Đã KHÓA CÔNG BỐ điểm bài "{item.display_title}" trong lớp {classroom.name} (học sinh tạm thời không thấy điểm).')

    return redirect(_safe_next_url(request, request.META.get('HTTP_REFERER') or f'/lms/classes/{classroom.code}/gradebook/'))


@login_required
@require_POST
@transaction.atomic
def classroom_toggle_publish_scores(request, code):
    """Bulk publish or lock score visibility for ALL CourseItems in a Classroom (isolated to this classroom only)."""
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được công bố hoặc khóa công bố điểm lớp.')

    action = (request.POST.get('action') or '').strip()
    publish = (action == 'publish_all')
    items = list(CourseItem.objects.filter(module__course=classroom.course))
    for it in items:
        it.set_scores_published(publish, by_user=request.user)

    if publish:
        messages.success(request, f'Đã CÔNG BỐ toàn bộ {len(items)} cột điểm cho học sinh lớp {classroom.name}.')
    else:
        messages.warning(request, f'Đã KHÓA CÔNG BỐ toàn bộ {len(items)} cột điểm trong lớp {classroom.name} (học sinh tạm ẩn toàn bộ điểm).')

    return redirect(_safe_next_url(request, f'/lms/classes/{classroom.code}/gradebook/'))


@login_required
@require_POST
def gradebook_override(request, code):
    """Allow teacher to set manual override_score, override_reason, or toggle is_excused on a GradeEntry."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền sửa điểm lớp này.')

    item = get_object_or_404(CourseItem, pk=request.POST.get('course_item_id'), module__course=classroom.course)
    profile = get_object_or_404(Profile, pk=request.POST.get('profile_id'))
    if not classroom.enrollments.filter(profile=profile, role='student', status='active').exists():
        raise PermissionDenied('Học sinh này không thuộc danh sách đang học của lớp này.')

    entry, _ = GradeEntry.objects.get_or_create(
        course_item=item,
        profile=profile,
        defaults={'classroom': classroom, 'source_type': item.resource.handler_code, 'max_score': item.max_score},
    )

    is_excused = request.POST.get('is_excused') == 'on'
    override_raw = (request.POST.get('override_score') or '').strip()
    reason = (request.POST.get('override_reason') or '').strip()[:255]

    entry.is_excused = is_excused
    entry.override_reason = reason
    if override_raw == '':
        entry.override_score = None
    else:
        try:
            val = Decimal(override_raw).quantize(Decimal('0.01'))
            if val < 0 or val > item.max_score:
                messages.error(request, f'Điểm ghi đè phải nằm trong [0, {item.max_score}].')
                return redirect('lms:classroom_gradebook', code=classroom.code)
            entry.override_score = val
            entry.status = 'graded'
            entry.synced_at = timezone.now()
        except Exception:
            messages.error(request, 'Điểm ghi đè không hợp lệ.')
            return redirect('lms:classroom_gradebook', code=classroom.code)

    entry.save()
    messages.success(request, f'Đã cập nhật điểm cho {profile.user.username} ở "{item.display_title}".')
    return redirect('lms:classroom_gradebook', code=classroom.code)


@login_required
@require_GET
def gradebook_export_xlsx(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject', 'organization'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất Sổ điểm lớp này.')

    xlsx_bytes = export_gradebook_xlsx(
        classroom,
        group_id=request.GET.get('group', ''),
        module_id=request.GET.get('module', ''),
        category=request.GET.get('category', ''),
    )
    filename = f'SoDiem_{classroom.code}.xlsx'
    resp = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    return resp


@login_required
@require_GET
def gradebook_export_format(request, code, fmt):
    """Export Classroom Gradebook as CSV (UTF-8 BOM) or Unicode Vietnamese PDF via shared exporter engine."""
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject', 'organization'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất Sổ điểm lớp này.')

    fmt = fmt.lower()
    if fmt == 'xlsx':
        return gradebook_export_xlsx(request, code)
    if fmt not in ('csv', 'pdf'):
        raise Http404('Định dạng không hỗ trợ.')

    matrix = build_gradebook_matrix(
        classroom,
        group_id=request.GET.get('group', ''),
        module_id=request.GET.get('module', ''),
        category=request.GET.get('category', ''),
    )
    items = matrix['items']
    headers = ['STT', 'Tài khoản', 'Họ tên'] + [it.display_title for it in items] + ['ĐTB TX', 'Tổng kết']
    rows = []
    for idx, row in enumerate(matrix['rows'], start=1):
        cells_txt = []
        for cell in row['cells']:
            if cell['is_excused']:
                cells_txt.append('Miễn')
            elif cell['score'] is not None:
                cells_txt.append(str(cell['score']))
            else:
                cells_txt.append('-')
        rows.append([
            idx,
            row['profile'].user.username,
            row['profile'].user.get_full_name() or '',
            *cells_txt,
            str(row['regular_avg']) if row['regular_avg'] is not None else '-',
            str(row['weighted_avg']) if row['weighted_avg'] is not None else '-',
        ])

    if fmt == 'csv':
        data = export_tabular_csv(headers, rows)
        resp = HttpResponse(data, content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="SoDiem_{classroom.code}.csv"'
        return resp

    data = export_tabular_pdf(
        f'SỔ ĐIỂM LỚP HỌC: {classroom.name}',
        headers,
        rows,
        subtitle=f'Mã lớp: {classroom.code} · Năm học: {classroom.academic_year or "-"} · Sĩ số: {len(rows)} HS',
        force_landscape=True,
    )
    resp = HttpResponse(data, content_type='application/pdf')
    resp['Content-Disposition'] = f'attachment; filename="SoDiem_{classroom.code}.pdf"'
    return resp
