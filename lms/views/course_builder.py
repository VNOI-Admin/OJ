"""3-zone Course & Class Builder (HTMX + SortableJS) with dynamic handler picker & slide-over panel."""

from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from judge.models import Contest, Problem
from lms.forms import CourseItemConfigForm, ModuleForm, ResourceMetaForm
from lms.models import Course, CourseItem, Module, Prerequisite, Resource, ResourceTag, Subject
from lms.permissions import (
    can_view_resource,
    get_profile,
    is_class_staff,
    is_lms_teacher,
    visible_resources_queryset,
    visible_topics_queryset,
)
from lms.resources.registry import get_handler, list_handlers
from lms.services.judge_alias import (
    can_teacher_link_contest,
    can_teacher_link_problem,
    can_user_link_resource,
    ensure_judge_alias,
    filter_linkable_contests_queryset,
    filter_linkable_problems_queryset,
    reconcile_alias_grades,
)
from lms.services.sync_vnoj import reconcile_course_item


def _require_course_editor(user, course):
    classroom = getattr(course, 'classroom', None)
    if classroom:
        if not is_class_staff(user, classroom):
            raise PermissionDenied('Bạn không có quyền chỉnh sửa cấu trúc lớp học này.')
        return classroom
    profile = get_profile(user)
    if user.is_superuser or (is_lms_teacher(user) and profile and course.owner_id == profile.id):
        return None
    raise PermissionDenied('Bạn không có quyền chỉnh sửa khóa học mẫu này.')


def _attach_tags(resource, tags_text):
    names = [t.strip() for t in (tags_text or '').split(',') if t.strip()]
    tags = []
    for name in names:
        tag, _ = ResourceTag.objects.get_or_create(name=name)
        tags.append(tag)
    if tags:
        resource.tags.set(tags)


@login_required
def course_builder(request, course_id):
    course = get_object_or_404(Course.objects.select_related('subject', 'owner__user'), pk=course_id)
    classroom = _require_course_editor(request.user, course)

    modules = course.modules.prefetch_related(
        'items__resource',
        'items__pinned_version',
        'items__prerequisites__required_item',
    ).order_by('order', 'id')

    modules_view = []
    for mod in modules:
        items_info = []
        for item in mod.items.all().order_by('order', 'id'):
            items_info.append({
                'item': item,
                'handler': item.resource.get_handler(),
                'usage': item.resource.usage_stats(),
                'prereq_count': item.prerequisites.count(),
            })
        modules_view.append({'module': mod, 'item_rows': items_info})

    handlers = list_handlers()
    subjects = Subject.objects.filter(is_active=True)

    return render(request, 'lms/course_builder.html', {
        'title': f'Soạn nội dung: {course.title}',
        'nav_tab': ['lms'],
        'course': course,
        'classroom': classroom,
        'modules_view': modules_view,
        'handlers': handlers,
        'subjects': subjects,
        'module_form': ModuleForm(),
    })


@login_required
@require_POST
def module_create(request, course_id):
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    form = ModuleForm(request.POST)
    if form.is_valid():
        mod = form.save(commit=False)
        mod.course = course
        mod.order = course.modules.count()
        mod.save()
        messages.success(request, f'Đã thêm chương "{mod.title}".')
    else:
        messages.error(request, 'Tên chương không hợp lệ.')
    return redirect('lms:course_builder', course_id=course.id)


@login_required
@require_POST
def module_edit(request, module_id):
    mod = get_object_or_404(Module.objects.select_related('course'), pk=module_id)
    _require_course_editor(request.user, mod.course)
    title = (request.POST.get('title') or '').strip()
    if title:
        mod.title = title
    if 'description' in request.POST:
        mod.description = (request.POST.get('description') or '').strip()
    if 'is_visible' in request.POST:
        mod.is_visible = request.POST.get('is_visible') in ('1', 'on', 'true')
    mod.save(update_fields=['title', 'description', 'is_visible'])
    messages.success(request, f'Đã cập nhật chương "{mod.title}".')
    return redirect('lms:course_builder', course_id=mod.course_id)


@login_required
@require_POST
def module_delete(request, module_id):
    mod = get_object_or_404(Module.objects.select_related('course'), pk=module_id)
    _require_course_editor(request.user, mod.course)
    course_id = mod.course_id
    mod.delete()
    messages.info(request, 'Đã xóa chương học.')
    return redirect('lms:course_builder', course_id=course_id)


@login_required
@require_POST
@transaction.atomic
def reorder_structure(request, course_id):
    """Persist drag-and-drop ordering of modules and items (including cross-module moves)."""
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    module_order = payload.get('modules', [])
    for idx, mod_data in enumerate(module_order):
        mod_id = mod_data.get('id')
        mod = Module.objects.filter(pk=mod_id, course=course).first()
        if not mod:
            continue
        if mod.order != idx:
            mod.order = idx
            mod.save(update_fields=['order'])
        for item_idx, item_id in enumerate(mod_data.get('items', [])):
            CourseItem.objects.filter(
                pk=item_id,
                module__course=course,
            ).update(module=mod, order=item_idx)

    return JsonResponse({'ok': True})


@login_required
def picker_library_search(request, course_id):
    """HTMX partial for Tab 1: instant search in Resource Library."""
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)

    qs = visible_resources_queryset(request.user).filter(is_archived=False).select_related(
        'owner__user', 'subject', 'current_version',
    )
    q = (request.GET.get('q') or '').strip()
    handler_code = (request.GET.get('handler') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    grade = (request.GET.get('grade') or '').strip()

    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q) | Q(tags__name__icontains=q)).distinct()
    if handler_code:
        qs = qs.filter(handler_code=handler_code)
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if grade.isdigit():
        qs = qs.filter(grade_level=int(grade))

    resources = []
    for r in qs[:30]:
        resources.append({'resource': r, 'handler': r.get_handler(), 'usage': r.usage_stats()})

    return render(request, 'lms/partials/picker_library_results.html', {
        'course': course,
        'module_id': request.GET.get('module_id', ''),
        'resources': resources,
    })


def _build_handler_form(handler, *args, user=None, **kwargs):
    form_cls = handler.get_form_class()
    try:
        return form_cls(*args, user=user, **kwargs)
    except TypeError:
        return form_cls(*args, **kwargs)


@login_required
def picker_create_form(request, course_id, handler_code):
    """HTMX partial for Tab 2: load dynamic handler form for creating a new Resource + CourseItem."""
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    handler = get_handler(handler_code)
    if not handler:
        return HttpResponse('<div class="alert alert-danger">Loại học liệu không hợp lệ.</div>', status=404)

    return render(request, 'lms/partials/picker_create_form.html', {
        'course': course,
        'module_id': request.GET.get('module_id', ''),
        'handler': handler,
        'meta_form': ResourceMetaForm(
            initial={'subject': course.subject_id, 'grade_level': course.grade_level},
            topics_qs=visible_topics_queryset(request.user),
        ),
        'handler_form': _build_handler_form(handler, user=request.user),
    })


@login_required
def picker_csoj_search(request, course_id):
    """HTMX partial for Tab 3: search existing CSOJ Problems and Contests."""
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)

    q = (request.GET.get('q') or '').strip()
    kind = request.GET.get('kind', 'problem')
    problems = []
    contests = []

    if kind in ('problem', 'all'):
        pqs = filter_linkable_problems_queryset(request.user)
        if q:
            pqs = pqs.filter(Q(code__icontains=q) | Q(name__icontains=q))
        problems = list(pqs.order_by('-id')[:20])
    if kind in ('contest', 'all'):
        cqs = filter_linkable_contests_queryset(request.user)
        if q:
            cqs = cqs.filter(Q(key__icontains=q) | Q(name__icontains=q))
        contests = list(cqs.order_by('-start_time')[:20])

    return render(request, 'lms/partials/picker_csoj_results.html', {
        'course': course,
        'module_id': request.GET.get('module_id', ''),
        'kind': kind,
        'problems': problems,
        'contests': contests,
    })


def _get_target_module(course, module_id):
    if module_id and str(module_id).isdigit():
        mod = Module.objects.filter(pk=int(module_id), course=course).first()
        if mod:
            return mod
    mod = course.modules.order_by('order', 'id').first()
    if mod:
        return mod
    return Module.objects.create(course=course, title='Chương 1', order=0)


@login_required
@require_POST
def item_add_from_library(request, course_id):
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    resource = get_object_or_404(Resource, pk=request.POST.get('resource_id'))
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền sử dụng học liệu này.')
    if resource.handler_code in ('vnoj_problem', 'vnoj_contest') and not can_user_link_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền truy cập bài tập/kỳ thi CSOJ gốc để gắn vào lớp này.')
    mod = _get_target_module(course, request.POST.get('module_id'))
    extra_item_kw = {}
    if resource.handler_code == 'interactive_lesson':
        extra_item_kw = {'grade_category': 'practice', 'weight': Decimal('0.00'), 'max_score': Decimal('0.00')}
    item = CourseItem.objects.create(
        module=mod,
        resource=resource,
        pinned_version=resource.current_version,
        order=mod.items.count(),
        **extra_item_kw,
    )
    if resource.handler_code in ('vnoj_problem', 'vnoj_contest'):
        ensure_judge_alias(item, created_by=get_profile(request.user))
    messages.success(request, f'Đã gắn "{resource.title}" vào chương "{mod.title}".')
    return redirect('lms:course_builder', course_id=course.id)


@login_required
@require_POST
@transaction.atomic
def item_create_new(request, course_id, handler_code):
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    handler = get_handler(handler_code)
    if not handler:
        raise PermissionDenied('Loại học liệu không tồn tại.')

    meta_form = ResourceMetaForm(request.POST, topics_qs=visible_topics_queryset(request.user))
    handler_form = _build_handler_form(handler, request.POST, request.FILES, user=request.user)
    if meta_form.is_valid() and handler_form.is_valid():
        resource = meta_form.save(commit=False)
        resource.owner = get_profile(request.user)
        resource.handler_code = handler.code
        resource.save()
        meta_form.save_m2m()
        _attach_tags(resource, meta_form.cleaned_data.get('tags_text'))
        version = handler.on_save(resource, handler_form.cleaned_data, uploaded_files=request.FILES, user=request.user)

        mod = _get_target_module(course, request.POST.get('module_id'))
        extra_item_kw = {}
        if handler.code == 'interactive_lesson':
            extra_item_kw = {'grade_category': 'practice', 'weight': Decimal('0.00'), 'max_score': Decimal('0.00')}
        item = CourseItem.objects.create(
            module=mod,
            resource=resource,
            pinned_version=version,
            order=mod.items.count(),
            **extra_item_kw,
        )
        if handler.code in ('vnoj_problem', 'vnoj_contest'):
            ensure_judge_alias(item, created_by=get_profile(request.user))
        messages.success(request, f'Đã tạo học liệu "{resource.title}" và gắn vào "{mod.title}".')
    else:
        errors = '; '.join([str(e) for e in list(meta_form.errors.values()) + list(handler_form.errors.values())])
        messages.error(request, f'Không thể tạo học liệu: {errors}')
    return redirect('lms:course_builder', course_id=course.id)


@login_required
@require_POST
@transaction.atomic
def item_link_csoj(request, course_id):
    """Quickly link an existing judge.Problem or judge.Contest into a Module (reuses canonical Resource)."""
    course = get_object_or_404(Course, pk=course_id)
    _require_course_editor(request.user, course)
    kind = request.POST.get('kind')
    mod = _get_target_module(course, request.POST.get('module_id'))
    profile = get_profile(request.user)

    if kind == 'problem':
        problem = get_object_or_404(Problem, code=request.POST.get('code'))
        if not can_teacher_link_problem(request.user, problem):
            raise PermissionDenied(f'Bạn không có quyền truy cập bài tập CSOJ "{problem.code}" để tạo Alias.')
        handler = get_handler('vnoj_problem')
        resource = Resource.objects.filter(
            handler_code='vnoj_problem', object_id=problem.id, owner=profile, is_archived=False,
        ).first()
        if not resource:
            resource = Resource.objects.create(
                title=f'{problem.code} - {problem.name}',
                owner=profile,
                subject=course.subject,
                grade_level=course.grade_level,
                handler_code='vnoj_problem',
                share_scope='department' if getattr(course, 'classroom', None) and course.classroom.department_id else 'private',
            )
            handler.on_save(resource, {'problem_code': problem.code}, user=request.user)
        item = CourseItem.objects.create(
            module=mod,
            resource=resource,
            pinned_version=resource.current_version,
            order=mod.items.count(),
        )
        alias = ensure_judge_alias(item, created_by=profile)
        messages.success(
            request,
            f'Đã gắn bài CSOJ "{problem.code}" vào "{mod.title}" (tạo LMS Alias: {alias.alias_slug}, không sửa bài gốc CSOJ).',
        )
    elif kind == 'contest':
        contest = get_object_or_404(Contest, key=request.POST.get('code'))
        if not can_teacher_link_contest(request.user, contest):
            raise PermissionDenied(f'Bạn không có quyền truy cập Contest CSOJ "{contest.key}" để tạo Alias.')
        handler = get_handler('vnoj_contest')
        resource = Resource.objects.filter(
            handler_code='vnoj_contest', object_id=contest.id, owner=profile, is_archived=False,
        ).first()
        if not resource:
            resource = Resource.objects.create(
                title=f'Contest: {contest.name}',
                owner=profile,
                subject=course.subject,
                grade_level=course.grade_level,
                handler_code='vnoj_contest',
                share_scope='private',
            )
            handler.on_save(resource, {'contest_key': contest.key}, user=request.user)
        item = CourseItem.objects.create(
            module=mod,
            resource=resource,
            pinned_version=resource.current_version,
            order=mod.items.count(),
        )
        alias = ensure_judge_alias(item, created_by=profile)
        messages.success(
            request,
            f'Đã gắn Contest "{contest.key}" vào "{mod.title}" (tạo LMS Alias: {alias.alias_slug}, giữ nguyên Contest gốc trên CSOJ).',
        )
    else:
        messages.error(request, 'Loại liên kết CSOJ không hợp lệ.')
    return redirect('lms:course_builder', course_id=course.id)


@login_required
def item_config_panel(request, item_id):
    """HTMX slide-over configuration panel dynamically driven by handler capability flags."""
    item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    classroom = _require_course_editor(request.user, item.module.course)
    handler = item.resource.get_handler()

    if request.method == 'POST':
        form = CourseItemConfigForm(request.POST, instance=item, classroom=classroom)
        if form.is_valid():
            old_cfg = dict(item.config or {})
            saved = form.save()
            # Automatically sync active in-progress Attempts when teacher changes time settings (zero mismatch!)
            new_cfg = dict(saved.config or {})
            time_changed = (
                old_cfg.get('time_limit_minutes') != new_cfg.get('time_limit_minutes')
                or bool(old_cfg.get('time_limit_unlimited')) != bool(new_cfg.get('time_limit_unlimited'))
            )
            sync_note = ''
            if time_changed:
                from lms.services.time_control import sync_course_item_time_to_active_attempts
                sync_res = sync_course_item_time_to_active_attempts(saved, acting_user=request.user)
                if sync_res['synced'] > 0:
                    sync_note = f' — đã tự động đồng bộ đồng hồ mới xuống {sync_res["synced"]} học sinh đang làm bài!'
            # Optional prerequisite addition
            req_id = request.POST.get('add_prereq_item_id')
            if req_id and req_id.isdigit():
                req_item = CourseItem.objects.filter(
                    pk=int(req_id), module__course=item.module.course,
                ).first()
                if req_item:
                    try:
                        Prerequisite.objects.get_or_create(
                            course_item=saved,
                            required_item=req_item,
                            defaults={
                                'rule_type': request.POST.get('add_prereq_rule', 'completed'),
                                'threshold': request.POST.get('add_prereq_threshold') or 0,
                            },
                        )
                    except ValidationError as exc:
                        messages.error(request, '; '.join(exc.messages))
            messages.success(request, f'Đã lưu cấu hình "{saved.display_title}"{sync_note}.')
            return redirect('lms:course_builder', course_id=item.module.course_id)
    else:
        form = CourseItemConfigForm(instance=item, classroom=classroom)

    sibling_items = CourseItem.objects.filter(
        module__course=item.module.course,
    ).exclude(pk=item.pk).select_related('module', 'resource')

    alias = ensure_judge_alias(item) if item.resource.handler_code in ('vnoj_problem', 'vnoj_contest') else None

    from lms.services.group_tasks import GROUP_TASK_SUPPORTED_HANDLERS, get_group_audit_summary
    from lms.services.scoring import REVIEW_POLICY_META
    supports_group_task = item.resource.handler_code in GROUP_TASK_SUPPORTED_HANDLERS
    group_summary = get_group_audit_summary(item) if (classroom and supports_group_task) else None

    # Build transparent Inheritance vs Classroom-Override summary badges
    item_cfg = item.config or {}
    res_cfg = item.resource.config or {}
    if item_cfg.get('time_limit_unlimited'):
        time_label, time_src = 'Không giới hạn', 'override'
    elif int(item_cfg.get('time_limit_minutes') or 0) > 0:
        time_label, time_src = f"{int(item_cfg['time_limit_minutes'])} phút", 'override'
    elif int(res_cfg.get('time_limit_minutes') or res_cfg.get('suggested_minutes') or 0) > 0:
        res_m = int(res_cfg.get('time_limit_minutes') or res_cfg.get('suggested_minutes') or 0)
        time_label, time_src = f'{res_m} phút', 'inherited'
    else:
        time_label, time_src = 'Không giới hạn', 'inherited'

    eff_rp, eff_rp_src = item.effective_review_policy()
    rp_meta = REVIEW_POLICY_META.get(eff_rp, REVIEW_POLICY_META['after_submit'])
    inheritance_summary = {
        'time_label': time_label,
        'time_src': time_src,
        'review_code': eff_rp,
        'review_label': rp_meta['short'],
        'review_badge_class': rp_meta['badge_class'],
        'review_src': 'override' if eff_rp_src == 'item' else 'inherited',
    }

    return render(request, 'lms/partials/item_config_panel.html', {
        'item': item,
        'classroom': classroom,
        'handler': handler,
        'alias': alias,
        'form': form,
        'supports_group_task': supports_group_task,
        'group_summary': group_summary,
        'inheritance_summary': inheritance_summary,
        'prereqs': item.prerequisites.select_related('required_item__resource'),
        'sibling_items': sibling_items,
    })


@login_required
@require_POST
def item_delete_prerequisite(request, prereq_id):
    prereq = get_object_or_404(Prerequisite.objects.select_related('course_item__module__course'), pk=prereq_id)
    _require_course_editor(request.user, prereq.course_item.module.course)
    course_id = prereq.course_item.module.course_id
    prereq.delete()
    messages.info(request, 'Đã gỡ điều kiện tiên quyết.')
    return redirect('lms:course_builder', course_id=course_id)


@login_required
@require_POST
def item_toggle_visibility(request, item_id):
    item = get_object_or_404(CourseItem.objects.select_related('module__course'), pk=item_id)
    _require_course_editor(request.user, item.module.course)
    item.is_visible = not item.is_visible
    item.save(update_fields=['is_visible', 'updated_at'])
    return redirect('lms:course_builder', course_id=item.module.course_id)


@login_required
@require_POST
def item_upgrade_version(request, item_id):
    """Upgrade a CourseItem's pinned_version to the Resource's latest current_version."""
    item = get_object_or_404(CourseItem.objects.select_related('module__course', 'resource'), pk=item_id)
    _require_course_editor(request.user, item.module.course)
    if item.resource.current_version_id:
        item.pinned_version = item.resource.current_version
        item.save(update_fields=['pinned_version', 'updated_at'])
        messages.success(request, f'Đã cập nhật "{item.display_title}" lên phiên bản v{item.pinned_version.version_number}.')
    return redirect('lms:course_builder', course_id=item.module.course_id)


@login_required
@require_POST
def item_resync_vnoj(request, item_id):
    """Trigger manual idempotent LMS Alias / VNOJ score resync (never mutates CSOJ core)."""
    item = get_object_or_404(CourseItem.objects.select_related('module__course', 'resource'), pk=item_id)
    _require_course_editor(request.user, item.module.course)
    alias = ensure_judge_alias(item) if item.resource.handler_code in ('vnoj_problem', 'vnoj_contest') else None
    alias_synced = reconcile_alias_grades(alias) if alias else 0
    legacy_synced = reconcile_course_item(item) if alias_synced == 0 else 0
    synced = alias_synced + legacy_synced
    messages.success(request, f'Đã đồng bộ điểm cho {synced} học sinh.')
    next_url = request.POST.get('next')
    if next_url and next_url.startswith('/lms/'):
        return redirect(next_url)
    return redirect('lms:course_builder', course_id=item.module.course_id)


@login_required
@require_POST
def item_delete(request, item_id):
    item = get_object_or_404(CourseItem.objects.select_related('module__course'), pk=item_id)
    _require_course_editor(request.user, item.module.course)
    course_id = item.module.course_id
    item.delete()
    messages.info(request, 'Đã gỡ bài học khỏi khóa (học liệu gốc trong Kho vẫn được giữ nguyên).')
    return redirect('lms:course_builder', course_id=course_id)
