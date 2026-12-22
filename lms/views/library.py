"""Resource Library views (browse, create, inspect reverse-references, fork, archive)."""

import inspect

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from lms.forms import ResourceMetaForm
from lms.models import GRADE_LEVEL_CHOICES, CourseItem, OpenAccessShare, Resource, ResourceTag, Subject, Topic
from lms.permissions import (
    can_edit_resource,
    can_view_resource,
    get_profile,
    is_lms_teacher,
    visible_resources_queryset,
    visible_topics_queryset,
)
from lms.resources.registry import get_handler, list_handlers
from lms.services.judge_alias import can_user_link_resource
from lms.services.pagination import paginate_queryset


def _build_handler_form(handler, *args, user=None, is_edit=False, initial=None, **kwargs):
    form_cls = handler.get_form_class()
    sig = inspect.signature(form_cls.__init__)
    params = sig.parameters
    extra = dict(kwargs)
    if initial is not None:
        extra['initial'] = initial
    if 'user' in params:
        extra['user'] = user
    if 'is_edit' in params:
        extra['is_edit'] = is_edit
    return form_cls(*args, **extra)


def _sync_tags(resource, tags_text):
    names = [t.strip() for t in (tags_text or '').split(',') if t.strip()]
    tags = []
    for name in names:
        tag, _ = ResourceTag.objects.get_or_create(name=name)
        tags.append(tag)
    resource.tags.set(tags)


@login_required
def library_list(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Kho học liệu chỉ dành cho giáo viên.')

    qs = visible_resources_queryset(request.user).select_related(
        'owner__user', 'subject', 'topic', 'current_version',
    ).prefetch_related('tags')

    show_archived = request.GET.get('archived') == '1'
    qs = qs.filter(is_archived=show_archived)

    q = (request.GET.get('q') or '').strip()
    handler_code = (request.GET.get('handler') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    grade = (request.GET.get('grade') or '').strip()
    scope = (request.GET.get('scope') or '').strip()

    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q) | Q(tags__name__icontains=q)).distinct()
    if handler_code:
        qs = qs.filter(handler_code=handler_code)
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if grade.isdigit():
        qs = qs.filter(grade_level=int(grade))
    if scope:
        qs = qs.filter(share_scope=scope)

    pagination = paginate_queryset(request, qs.order_by('-updated_at', '-id'), default_per_page=20)
    rows = []
    for r in pagination['items']:
        rows.append({
            'resource': r,
            'handler': r.get_handler(),
            'usage': r.usage_stats(),
            'can_edit': can_edit_resource(request.user, r),
        })

    return render(request, 'lms/library_list.html', {
        'title': 'Kho học liệu gốc',
        'nav_tab': ['lms'],
        'rows': rows,
        'pagination': pagination,
        'handlers': list_handlers(),
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'filters': {
            'q': q,
            'handler': handler_code,
            'subject': subject_id,
            'grade': grade,
            'scope': scope,
            'archived': show_archived,
        },
    })


@login_required
@transaction.atomic
def library_create(request, handler_code=None):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được tạo học liệu.')

    handlers = list_handlers()
    if not handler_code:
        return render(request, 'lms/library_choose_handler.html', {
            'title': 'Chọn loại học liệu mới',
            'nav_tab': ['lms'],
            'handlers': handlers,
        })

    handler = get_handler(handler_code)
    if not handler:
        messages.error(request, 'Loại học liệu không tồn tại.')
        return redirect('lms:library_list')

    topics_qs = visible_topics_queryset(request.user)
    if request.method == 'POST':
        meta_form = ResourceMetaForm(request.POST, topics_qs=topics_qs)
        handler_form = _build_handler_form(handler, request.POST, request.FILES, user=request.user)
        if meta_form.is_valid() and handler_form.is_valid():
            resource = meta_form.save(commit=False)
            resource.owner = get_profile(request.user)
            resource.handler_code = handler.code
            resource.save()
            meta_form.save_m2m()
            _sync_tags(resource, meta_form.cleaned_data.get('tags_text'))
            ver = handler.on_save(resource, handler_form.cleaned_data, uploaded_files=request.FILES, user=request.user)
            imgs = (ver.payload or {}).get('images') if ver else []
            extra_msg = f' (đã tự động lưu {len(imgs)} ảnh từ gói .zip lên server và cập nhật link trong HTML)' if imgs else ''
            messages.success(request, f'Đã tạo học liệu "{resource.title}" trong Kho{extra_msg}.')
            return redirect('lms:library_detail', resource_id=resource.id)
    else:
        meta_form = ResourceMetaForm(topics_qs=topics_qs)
        handler_form = _build_handler_form(handler, user=request.user)

    return render(request, 'lms/library_form.html', {
        'title': f'Tạo học liệu: {handler.label}',
        'nav_tab': ['lms'],
        'handler': handler,
        'meta_form': meta_form,
        'handler_form': handler_form,
        'subjects': Subject.objects.filter(is_active=True),
        'is_edit': False,
    })


@login_required
@transaction.atomic
def library_edit(request, resource_id):
    """Edit Resource metadata AND pre-populated content, publishing an immutable ResourceVersion (v2, v3...)."""
    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền chỉnh sửa học liệu này.')

    handler = resource.get_handler()
    topics_qs = visible_topics_queryset(request.user)
    handler_initial = handler.get_initial_data(resource) if handler else {}
    publish_new = request.POST.get('publish_new_version') == 'on'
    sync_unattempted = request.POST.get('sync_unattempted_items') == 'on'

    if request.method == 'POST':
        meta_form = ResourceMetaForm(request.POST, instance=resource, topics_qs=topics_qs)
        handler_form = (
            _build_handler_form(
                handler, request.POST, request.FILES,
                user=request.user, is_edit=True, initial=handler_initial,
            )
            if (handler and publish_new)
            else (_build_handler_form(handler, user=request.user, is_edit=True, initial=handler_initial) if handler else None)
        )
        meta_ok = meta_form.is_valid()
        handler_ok = (not publish_new) or (handler_form is not None and handler_form.is_valid())
        if meta_ok and handler_ok:
            saved = meta_form.save()
            _sync_tags(saved, meta_form.cleaned_data.get('tags_text'))
            if publish_new and handler and handler_form:
                new_ver = handler.on_save(saved, handler_form.cleaned_data, uploaded_files=request.FILES, user=request.user)
                upgraded_ci = 0
                upgraded_qr = 0
                if sync_unattempted and new_ver:
                    prof = get_profile(request.user)
                    ci_qs = (
                        CourseItem.objects.filter(resource=saved)
                        .annotate(att_cnt=Count('attempts'))
                        .filter(att_cnt=0)
                    )
                    if not request.user.is_superuser:
                        ci_qs = ci_qs.filter(
                            Q(module__course__owner=prof)
                            | Q(module__course__classroom__created_by=prof)
                            | Q(
                                module__course__classroom__enrollments__profile=prof,
                                module__course__classroom__enrollments__role__in=('teacher', 'ta'),
                                module__course__classroom__enrollments__status='active',
                            )
                        ).distinct()
                    upgraded_ci = ci_qs.update(pinned_version=new_ver)

                    qr_qs = (
                        OpenAccessShare.objects.filter(resource=saved)
                        .annotate(sub_cnt=Count('submissions'))
                        .filter(sub_cnt=0)
                    )
                    if not request.user.is_superuser:
                        qr_qs = qr_qs.filter(owner=prof)
                    upgraded_qr = qr_qs.update(pinned_version=new_ver)

                sync_note = ''
                if upgraded_ci or upgraded_qr:
                    sync_note = f' Đã tự cập nhật cho {upgraded_ci} bài trong lớp & {upgraded_qr} mã QR chưa có học sinh làm.'
                messages.success(
                    request,
                    f'Đã cập nhật "{saved.title}" và xuất bản phiên bản mới v{new_ver.version_number}.{sync_note} '
                    '(Các lớp đã có bài làm vẫn giữ an toàn phiên bản đã khóa cho tới khi giáo viên bấm nâng cấp).',
                )
            else:
                messages.success(request, f'Đã cập nhật thông tin học liệu "{saved.title}".')
            return redirect('lms:library_detail', resource_id=saved.id)
    else:
        meta_form = ResourceMetaForm(instance=resource, topics_qs=topics_qs)
        handler_form = (
            _build_handler_form(handler, user=request.user, is_edit=True, initial=handler_initial)
            if handler else None
        )

    linked_quiz_id = None
    if handler and handler.code == 'quiz':
        linked_quiz_id = handler_initial.get('quiz')

    return render(request, 'lms/library_form.html', {
        'title': f'Sửa học liệu: {resource.title}',
        'nav_tab': ['lms'],
        'resource': resource,
        'handler': handler,
        'meta_form': meta_form,
        'handler_form': handler_form,
        'subjects': Subject.objects.filter(is_active=True),
        'linked_quiz_id': linked_quiz_id,
        'is_edit': True,
    })


@login_required
def library_detail(request, resource_id):
    resource = get_object_or_404(
        Resource.objects.select_related('owner__user', 'subject', 'topic', 'current_version', 'forked_from'),
        pk=resource_id,
    )
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xem học liệu này.')

    ref_qs = CourseItem.objects.filter(resource=resource).select_related(
        'module__course__classroom', 'pinned_version',
    )
    if not request.user.is_superuser:
        prof = get_profile(request.user)
        ref_qs = ref_qs.filter(
            Q(module__course__owner=prof)
            | Q(module__course__classroom__created_by=prof)
            | Q(
                module__course__classroom__enrollments__profile=prof,
                module__course__classroom__enrollments__role__in=('teacher', 'ta'),
                module__course__classroom__enrollments__status='active',
            )
        ).distinct()
    referencing_items = ref_qs
    return render(request, 'lms/library_detail.html', {
        'title': resource.title,
        'nav_tab': ['lms'],
        'resource': resource,
        'handler': resource.get_handler(),
        'usage': resource.usage_stats(),
        'versions': resource.versions.select_related('created_by__user'),
        'referencing_items': referencing_items,
        'can_edit': can_edit_resource(request.user, resource),
    })


@login_required
@require_POST
def library_fork(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền nhân bản học liệu này.')
    if resource.handler_code in ('vnoj_problem', 'vnoj_contest') and not can_user_link_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền truy cập bài tập/kỳ thi CSOJ gốc để nhân bản học liệu này.')
    forked = resource.fork_for(get_profile(request.user))
    messages.success(request, f'Đã nhân bản thành "{forked.title}" (bản riêng của bạn).')
    return redirect('lms:library_detail', resource_id=forked.id)


@login_required
@require_POST
def library_archive(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền lưu trữ học liệu này.')
    resource.is_archived = not resource.is_archived
    resource.save(update_fields=['is_archived', 'updated_at'])
    state = 'lưu trữ' if resource.is_archived else 'khôi phục'
    messages.success(request, f'Đã {state} học liệu "{resource.title}".')
    return redirect('lms:library_detail', resource_id=resource.id)


@login_required
@require_POST
def library_delete(request, resource_id):
    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xóa học liệu này.')
    try:
        resource.delete()
        messages.success(request, 'Đã xóa vĩnh viễn học liệu chưa từng được sử dụng.')
        return redirect('lms:library_list')
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('lms:library_detail', resource_id=resource.id)
