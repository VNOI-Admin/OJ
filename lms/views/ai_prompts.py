"""Super Admin AI Prompt Management views (list, edit, create, live preview, toggle, reset to default)."""

import json
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from lms.models import AI_PROMPT_CATEGORY_CHOICES, AiPromptTemplate
from lms.permissions import get_profile
from lms.services.ai_prompts import (
    build_prompt_preview,
    ensure_default_ai_prompts,
    get_default_prompt_def,
    is_prompt_customized,
    reset_prompt_to_default,
    substitute_prompt_vars,
)
from lms.services.pagination import paginate_queryset


def _require_superuser(request):
    if not (request.user and request.user.is_authenticated and request.user.is_superuser):
        raise PermissionDenied('Chỉ Super Admin mới có quyền quản lý và chỉnh sửa Prompt AI của hệ thống LMS.')


@login_required
def ai_prompt_list(request):
    """Central Super Admin dashboard listing all editable AI Prompt Templates across LMS."""
    _require_superuser(request)
    ensure_default_ai_prompts()

    qs = AiPromptTemplate.objects.select_related('updated_by__user').all()
    q = (request.GET.get('q') or '').strip()
    category = (request.GET.get('category') or '').strip()
    status = (request.GET.get('status') or '').strip()

    if q:
        qs = qs.filter(
            Q(code__icontains=q)
            | Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(template_body__icontains=q)
        )
    if category:
        qs = qs.filter(category=category)
    if status == 'inactive':
        qs = qs.filter(is_active=False)
    elif status == 'active':
        qs = qs.filter(is_active=True)

    all_items = list(qs.order_by('category', 'code'))
    rows = []
    for p in all_items:
        customized = is_prompt_customized(p)
        if status == 'customized' and not customized:
            continue
        rows.append({
            'prompt': p,
            'is_customized': customized,
        })

    pagination = paginate_queryset(request, rows, default_per_page=20)
    category_counts = {
        key: AiPromptTemplate.objects.filter(category=key).count()
        for key, _ in AI_PROMPT_CATEGORY_CHOICES
    }

    return render(request, 'lms/prompts/list.html', {
        'title': 'Quản lý Prompt AI (Super Admin)',
        'nav_tab': ['lms'],
        'prompt_rows': pagination['items'],
        'pagination': pagination,
        'categories': AI_PROMPT_CATEGORY_CHOICES,
        'category_counts': category_counts,
        'total_count': AiPromptTemplate.objects.count(),
        'filters': {'q': q, 'category': category, 'status': status},
    })


@login_required
@require_POST
def ai_prompt_sync(request):
    """Sync any newly introduced system prompts into DB without touching customized templates."""
    _require_superuser(request)
    created = ensure_default_ai_prompts()
    if created:
        messages.success(request, f'Đã đồng bộ bổ sung {created} mẫu Prompt AI hệ thống mới.')
    else:
        messages.info(request, 'Tất cả các mẫu Prompt AI hệ thống đã có đầy đủ trong CSDL.')
    return redirect('lms:ai_prompt_list')


@login_required
def ai_prompt_create(request):
    """Allow Super Admin to create a new custom reusable AI Prompt template."""
    _require_superuser(request)
    if request.method == 'POST':
        code = (request.POST.get('code') or '').strip().lower()
        title = (request.POST.get('title') or '').strip()
        category = (request.POST.get('category') or 'custom').strip()
        description = (request.POST.get('description') or '').strip()
        template_body = (request.POST.get('template_body') or '').strip()

        if not code or not re.match(r'^[a-z0-9_-]{2,80}$', code):
            messages.error(request, 'Mã Prompt chỉ gồm chữ thường, số, gạch dưới hoặc gạch nối (2–80 ký tự).')
        elif AiPromptTemplate.objects.filter(code=code).exists():
            messages.error(request, f'Mã Prompt "{code}" đã tồn tại.')
        elif not title or not template_body:
            messages.error(request, 'Vui lòng nhập đầy đủ Tên Prompt và Nội dung khuôn mẫu.')
        else:
            valid_cats = {k for k, _ in AI_PROMPT_CATEGORY_CHOICES}
            obj = AiPromptTemplate.objects.create(
                code=code,
                title=title,
                category=category if category in valid_cats else 'custom',
                description=description,
                template_body=template_body,
                is_active=True,
                is_system=False,
                version=1,
                updated_by=get_profile(request.user),
            )
            messages.success(request, f'Đã tạo mẫu Prompt AI "{obj.title}" ({obj.code}).')
            return redirect('lms:ai_prompt_edit', code=obj.code)

    return render(request, 'lms/prompts/edit.html', {
        'title': 'Tạo mới Mẫu Prompt AI',
        'nav_tab': ['lms'],
        'prompt_obj': None,
        'is_create': True,
        'categories': AI_PROMPT_CATEGORY_CHOICES,
        'default_def': None,
        'is_customized': False,
        'preview_text': '',
    })


@login_required
def ai_prompt_edit(request, code):
    """Super Admin editor for a single AI Prompt template with variable chips, live preview & reset."""
    _require_superuser(request)
    ensure_default_ai_prompts()
    prompt_obj = get_object_or_404(AiPromptTemplate, code=code)
    default_def = get_default_prompt_def(prompt_obj.code)

    if request.method == 'POST':
        action = (request.POST.get('action') or 'save').strip()
        profile = get_profile(request.user)

        if action == 'reset':
            if reset_prompt_to_default(prompt_obj, updated_by=profile):
                messages.success(request, f'Đã khôi phục Prompt "{prompt_obj.title}" về bản mặc định gốc của hệ thống.')
            else:
                messages.warning(request, 'Prompt này không có bản mặc định gốc trong mã nguồn.')
            return redirect('lms:ai_prompt_edit', code=prompt_obj.code)

        if action == 'toggle':
            prompt_obj.is_active = not prompt_obj.is_active
            prompt_obj.updated_by = profile
            prompt_obj.save(update_fields=['is_active', 'updated_by', 'updated_at'])
            state_txt = 'đã BẬT áp dụng' if prompt_obj.is_active else 'đã TẮT (hệ thống tạm dùng bản mặc định gốc)'
            messages.info(request, f'Prompt "{prompt_obj.title}" {state_txt}.')
            return redirect('lms:ai_prompt_edit', code=prompt_obj.code)

        if action == 'delete':
            if prompt_obj.is_system:
                messages.error(request, 'Không thể xóa Prompt lõi của hệ thống. Bạn có thể tắt áp dụng hoặc khôi phục mặc định.')
                return redirect('lms:ai_prompt_edit', code=prompt_obj.code)
            title = prompt_obj.title
            prompt_obj.delete()
            messages.info(request, f'Đã xóa Prompt tùy biến "{title}".')
            return redirect('lms:ai_prompt_list')

        # Default action: save edits
        title = (request.POST.get('title') or '').strip()
        description = (request.POST.get('description') or '').strip()
        template_body = request.POST.get('template_body') or ''
        is_active = request.POST.get('is_active') == 'on'
        category = (request.POST.get('category') or prompt_obj.category).strip()
        valid_cats = {k for k, _ in AI_PROMPT_CATEGORY_CHOICES}

        if not title:
            messages.error(request, 'Tên Prompt không được để trống.')
        elif not template_body.strip() and not prompt_obj.code.startswith('data_exchange_hint_'):
            messages.error(request, 'Nội dung khuôn mẫu Prompt không được để trống.')
        else:
            prompt_obj.title = title
            prompt_obj.description = description
            prompt_obj.template_body = template_body
            prompt_obj.is_active = is_active
            if not prompt_obj.is_system and category in valid_cats:
                prompt_obj.category = category
            prompt_obj.version = (prompt_obj.version or 1) + 1
            prompt_obj.updated_by = profile
            prompt_obj.save()
            messages.success(request, f'Đã lưu Prompt "{prompt_obj.title}" (phiên bản v{prompt_obj.version}).')
            return redirect('lms:ai_prompt_edit', code=prompt_obj.code)

    return render(request, 'lms/prompts/edit.html', {
        'title': f'Sửa Prompt AI: {prompt_obj.title}',
        'nav_tab': ['lms'],
        'prompt_obj': prompt_obj,
        'is_create': False,
        'categories': AI_PROMPT_CATEGORY_CHOICES,
        'default_def': default_def,
        'is_customized': is_prompt_customized(prompt_obj),
        'preview_text': build_prompt_preview(prompt_obj),
    })


@login_required
@require_POST
def ai_prompt_preview_api(request):
    """AJAX endpoint rendering a live preview of an unsaved draft template using sample context."""
    _require_superuser(request)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        payload = {}
    code = (payload.get('code') or '').strip()
    body = payload.get('template_body') or ''
    d = get_default_prompt_def(code) if code else None
    sample_ctx = dict(d.get('sample_context') or {}) if d else {}
    return JsonResponse({
        'ok': True,
        'preview': substitute_prompt_vars(body, sample_ctx),
    })
