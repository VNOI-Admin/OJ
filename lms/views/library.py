"""Resource Library views (browse, create, inspect reverse-references, fork, archive)."""

import inspect
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from lms.forms import ResourceMetaForm
from lms.models import (
    GRADE_LEVEL_CHOICES,
    Attempt,
    CourseItem,
    OpenAccessShare,
    OpenSubmission,
    ReadingLog,
    Resource,
    ResourceTag,
    ResourceVersion,
    Subject,
    Topic,
)
from lms.permissions import (
    can_edit_resource,
    can_view_resource,
    get_profile,
    is_class_staff,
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
    group_by = (request.GET.get('group') or '').strip()
    if group_by not in ('type', 'subject', 'topic'):
        group_by = ''
    show_all = request.GET.get('all') == '1'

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

    ordered_qs = qs.order_by('-updated_at', '-id')
    total_count = ordered_qs.count()
    truncated = False

    if group_by or show_all:
        max_items = 1000
        items = list(ordered_qs[:max_items])
        truncated = total_count > max_items
        pagination = None
    else:
        pagination = paginate_queryset(request, ordered_qs, default_per_page=20)
        items = list(pagination['items'])

    # Batch reverse-reference counts in 1 query (instead of 3 queries per resource)
    res_ids = [r.id for r in items]
    usage_map = {}
    if res_ids:
        for rid, cid, clid in CourseItem.objects.filter(resource_id__in=res_ids).values_list(
            'resource_id', 'module__course_id', 'module__course__classroom__id'
        ):
            st = usage_map.setdefault(rid, {'item_count': 0, 'courses': set(), 'classrooms': set()})
            st['item_count'] += 1
            if cid:
                st['courses'].add(cid)
            if clid:
                st['classrooms'].add(clid)

    rows = []
    for r in items:
        st = usage_map.get(r.id)
        usage = {
            'item_count': st['item_count'] if st else 0,
            'course_count': len(st['courses']) if st else 0,
            'classroom_count': len(st['classrooms']) if st else 0,
        }
        rows.append({
            'resource': r,
            'handler': r.get_handler(),
            'usage': usage,
            'can_edit': can_edit_resource(request.user, r),
        })

    grouped_sections = []
    if group_by == 'type':
        all_handlers = list_handlers()
        h_order = {h.code: idx for idx, h in enumerate(all_handlers)}
        buckets = {}
        for row in rows:
            code = row['resource'].handler_code or '_other'
            h = row['handler']
            if code not in buckets:
                buckets[code] = {
                    'key': code,
                    'order': h_order.get(code, 999),
                    'title': h.label if h else code,
                    'subtitle': '',
                    'icon': h.icon if h else 'fa-file-o',
                    'color': h.color if h else '#475569',
                    'create_url': reverse('lms:library_create_handler', args=[code]) if h else '',
                    'rows': [],
                }
            buckets[code]['rows'].append(row)
        grouped_sections = sorted(buckets.values(), key=lambda b: (b['order'], b['title']))
        for sec in grouped_sections:
            sec['count'] = len(sec['rows'])
    elif group_by == 'subject':
        buckets = {}
        for row in rows:
            r = row['resource']
            subj_name = r.subject.name if r.subject else 'Chưa phân môn'
            g_lvl = r.grade_level or 0
            bkey = (0 if r.subject else 1, subj_name.lower(), g_lvl)
            if bkey not in buckets:
                title = f'{subj_name} · Khối {g_lvl}' if g_lvl else subj_name
                buckets[bkey] = {
                    'key': f'{r.subject_id or 0}_{g_lvl}',
                    'sort_key': bkey,
                    'title': title,
                    'subtitle': '',
                    'icon': 'fa-book',
                    'color': '#2563eb' if r.subject else '#64748b',
                    'create_url': '',
                    'rows': [],
                }
            buckets[bkey]['rows'].append(row)
        grouped_sections = sorted(buckets.values(), key=lambda b: b['sort_key'])
        for sec in grouped_sections:
            sec['count'] = len(sec['rows'])
    elif group_by == 'topic':
        buckets = {}
        for row in rows:
            r = row['resource']
            t = r.topic
            bkey = (0 if t else 1, (t.name.lower() if t else 'zzz'), t.id if t else 0)
            if bkey not in buckets:
                buckets[bkey] = {
                    'key': str(t.id if t else 0),
                    'sort_key': bkey,
                    'title': t.name if t else 'Chưa gán chủ đề',
                    'subtitle': (t.subject.name if (t and t.subject) else ''),
                    'icon': 'fa-folder-open-o' if t else 'fa-inbox',
                    'color': '#0d9488' if t else '#64748b',
                    'create_url': '',
                    'rows': [],
                }
            buckets[bkey]['rows'].append(row)
        grouped_sections = sorted(buckets.values(), key=lambda b: b['sort_key'])
        for sec in grouped_sections:
            sec['count'] = len(sec['rows'])

    def _mode_url(target_group='', target_all=False):
        params = []
        if q:
            params.append(('q', q))
        if handler_code:
            params.append(('handler', handler_code))
        if subject_id:
            params.append(('subject', subject_id))
        if grade:
            params.append(('grade', grade))
        if scope:
            params.append(('scope', scope))
        if show_archived:
            params.append(('archived', '1'))
        if target_group:
            params.append(('group', target_group))
        elif target_all:
            params.append(('all', '1'))
        base = reverse('lms:library_list')
        return f'{base}?{urlencode(params)}' if params else base

    mode_urls = {
        'paged': _mode_url('', False),
        'all': _mode_url('', True),
        'type': _mode_url('type', False),
        'subject': _mode_url('subject', False),
        'topic': _mode_url('topic', False),
    }

    return render(request, 'lms/library_list.html', {
        'title': 'Kho học liệu gốc',
        'nav_tab': ['lms'],
        'rows': rows,
        'grouped_sections': grouped_sections,
        'total_count': total_count,
        'truncated': truncated,
        'pagination': pagination,
        'mode_urls': mode_urls,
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
            'group': group_by,
            'all': show_all,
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
            sid = transaction.savepoint()
            try:
                resource = meta_form.save(commit=False)
                resource.owner = get_profile(request.user)
                resource.handler_code = handler.code
                resource.save()
                meta_form.save_m2m()
                _sync_tags(resource, meta_form.cleaned_data.get('tags_text'))
                ver = handler.on_save(resource, handler_form.cleaned_data, uploaded_files=request.FILES, user=request.user)
            except ValidationError as exc:
                transaction.savepoint_rollback(sid)
                messages.error(request, '; '.join(exc.messages))
            else:
                transaction.savepoint_commit(sid)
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

    from lms.services.rubric_integrity import (
        get_course_items_impact,
        get_resource_fallback_course_items,
        is_rubric_reset_double_confirmed,
        reset_course_items_for_rubric_change,
    )
    fallback_items = get_resource_fallback_course_items(resource)
    resource_rubric_impact = get_course_items_impact(fallback_items)
    orig_resource_rubric_id = (resource.config or {}).get('rubric_id')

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
            rubric_changed_on_resource = False
            if publish_new and handler_form and 'rubric' in handler_form.cleaned_data:
                new_rb = handler_form.cleaned_data.get('rubric')
                new_rb_id = new_rb.id if new_rb else None
                rubric_changed_on_resource = (new_rb_id != orig_resource_rubric_id)

            if rubric_changed_on_resource and resource_rubric_impact['has_graded_data']:
                if not is_rubric_reset_double_confirmed(request):
                    messages.error(
                        request,
                        f'Học liệu "{resource.title}" đang có {resource_rubric_impact["total_affected_attempts"]} '
                        'bài làm đã chấm / đã chạy AI dùng Rubric gốc này. '
                        'Vui lòng xác nhận đầy đủ 2 bước cảnh báo trước khi đổi Rubric.',
                    )
                    return redirect('lms:library_edit', resource_id=resource.id)

            sid = transaction.savepoint()
            try:
                saved = meta_form.save()
                _sync_tags(saved, meta_form.cleaned_data.get('tags_text'))
                if publish_new and handler and handler_form:
                    new_ver = handler.on_save(saved, handler_form.cleaned_data, uploaded_files=request.FILES, user=request.user)
                    if rubric_changed_on_resource and resource_rubric_impact['has_graded_data']:
                        res_stat = reset_course_items_for_rubric_change(
                            fallback_items,
                            actor_user=request.user,
                            reason=f'Đổi Rubric ở Học liệu gốc "{saved.title}"',
                        )
                        messages.warning(
                            request,
                            f'Đã đổi Rubric trên học liệu gốc và reset {res_stat["reset_attempts"]} bài làm '
                            f'({res_stat["reset_ai"]} kết quả AI nhận dạng lần 1, {res_stat["reset_grades"]} mục Sổ điểm) '
                            'để chấm lại từ đầu.',
                        )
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
            except ValidationError as exc:
                transaction.savepoint_rollback(sid)
                messages.error(request, '; '.join(exc.messages))
            else:
                transaction.savepoint_commit(sid)
                return redirect('lms:library_detail', resource_id=saved.id)
    else:
        meta_form = ResourceMetaForm(instance=resource, topics_qs=topics_qs)
        handler_form = (
            _build_handler_form(handler, user=request.user, is_edit=True, initial=handler_initial)
            if handler else None
        )

    linked_quiz_id = None
    edit_review = {}
    cur_ver = resource.current_version
    if handler:
        if handler.code == 'quiz':
            linked_quiz_id = handler_initial.get('quiz')
            if linked_quiz_id:
                from lms.models import Quiz
                lq = Quiz.objects.filter(pk=linked_quiz_id).first()
                if lq:
                    from decimal import Decimal as _Dec
                    q_cnt = lq.quiz_questions.count()
                    q_pts = sum((qq.points for qq in lq.quiz_questions.all()), _Dec('0.00'))
                    edit_review['linked_quiz'] = lq
                    edit_review['quiz_question_count'] = q_cnt
                    edit_review['quiz_total_points'] = q_pts
        elif handler.code == 'embed_url':
            from lms.resources.handlers.embed_url import normalize_embed_url
            raw_u = handler_initial.get('embed_url') or ''
            edit_review['embed_raw_url'] = raw_u
            edit_review['embed_preview_url'] = normalize_embed_url(raw_u)
            edit_review['embed_height'] = int(handler_initial.get('iframe_height') or 480)
        elif handler.code == 'doc_pdf' and cur_ver:
            from django.urls import reverse
            vp = cur_ver.payload or {}
            edit_review['doc_filename'] = cur_ver.original_filename or ''
            edit_review['doc_status'] = cur_ver.conversion_status
            edit_review['doc_status_display'] = cur_ver.get_conversion_status_display()
            edit_review['doc_page_count'] = cur_ver.page_count or 0
            edit_review['doc_has_svg'] = bool(vp.get('svg_path'))
            edit_review['doc_svg_url'] = reverse('lms:preview_resource_doc_file', args=[resource.id, 'svg']) if edit_review['doc_has_svg'] else ''
            edit_review['doc_is_pdf_ready'] = bool(cur_ver.conversion_status == 'ready' and vp.get('pdf_path'))
            edit_review['doc_pdf_url'] = reverse('lms:preview_resource_doc_file', args=[resource.id, 'pdf']) if edit_review['doc_is_pdf_ready'] else ''
            edit_review['doc_orig_url'] = reverse('lms:preview_resource_doc_file', args=[resource.id, 'original']) if cur_ver.file_path else ''
        elif handler.code == 'web_project':
            from django.urls import reverse
            from lms.models import WebProjectAsset
            ref_list = []
            shared_list = []
            for ast in WebProjectAsset.objects.filter(
                resource=resource,
                scope__in=('teacher_reference', 'teacher_shared'),
            ).order_by('scope', 'logical_name', 'id'):
                row = {
                    'id': ast.id,
                    'filename': ast.logical_name,
                    'media_kind': ast.asset_kind,
                    'size_kb': max(1, round((ast.size_bytes or 0) / 1024)),
                    'url': reverse('lms:web_project_asset', args=[ast.id]),
                }
                if ast.scope == 'teacher_reference':
                    ref_list.append(row)
                else:
                    shared_list.append(row)
            edit_review['web_ref_assets'] = ref_list
            edit_review['web_shared_assets'] = shared_list

    return render(request, 'lms/library_form.html', {
        'title': f'Sửa học liệu: {resource.title}',
        'nav_tab': ['lms'],
        'resource': resource,
        'handler': handler,
        'meta_form': meta_form,
        'handler_form': handler_form,
        'subjects': Subject.objects.filter(is_active=True),
        'linked_quiz_id': linked_quiz_id,
        'edit_review': edit_review,
        'resource_rubric_impact': resource_rubric_impact,
        'orig_resource_rubric_id': orig_resource_rubric_id or '',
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
    can_edit = can_edit_resource(request.user, resource)
    version_rows = []
    for v in resource.versions.select_related('created_by__user').order_by('-version_number'):
        pinned_cnt = CourseItem.objects.filter(pinned_version=v).count()
        att_cnt = Attempt.objects.filter(resource_version=v).count()
        read_cnt = ReadingLog.objects.filter(resource_version=v).count()
        qr_cnt = OpenAccessShare.objects.filter(pinned_version=v).count()
        qr_sub_cnt = OpenSubmission.objects.filter(resource_version=v).count()
        in_use = (pinned_cnt + att_cnt + read_cnt + qr_cnt + qr_sub_cnt) > 0
        is_cur = (v.id == resource.current_version_id)
        version_rows.append({
            'version': v,
            'is_current': is_cur,
            'pinned_cnt': pinned_cnt,
            'att_cnt': att_cnt,
            'read_cnt': read_cnt,
            'qr_cnt': qr_cnt,
            'qr_sub_cnt': qr_sub_cnt,
            'in_use': in_use,
            'can_delete': bool(can_edit and not is_cur and not in_use),
        })

    return render(request, 'lms/library_detail.html', {
        'title': resource.title,
        'nav_tab': ['lms'],
        'resource': resource,
        'handler': resource.get_handler(),
        'usage': resource.usage_stats(),
        'versions': [r['version'] for r in version_rows],
        'version_rows': version_rows,
        'referencing_items': referencing_items,
        'can_edit': can_edit,
    })


@login_required
def library_version_preview(request, resource_id, version_id):
    """Preview any specific historical ResourceVersion as a student without changing current_version."""
    from django.urls import reverse
    from lms.services.preview import build_virtual_item_for_resource

    resource = get_object_or_404(Resource.objects.select_related('owner__user', 'current_version'), pk=resource_id)
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xem học liệu này.')
    ver = get_object_or_404(ResourceVersion, pk=version_id, resource=resource)
    handler = resource.get_handler()
    if not handler:
        messages.error(request, 'Không tìm thấy handler cho học liệu này.')
        return redirect('lms:library_detail', resource_id=resource.id)

    virtual_item = build_virtual_item_for_resource(resource)
    virtual_item.pinned_version = ver
    request._lms_student_preview = True
    request._lms_preview_exit_url = reverse('lms:library_detail', args=[resource.id])
    request._lms_preview_label = f'Xem trước phiên bản v{ver.version_number} của "{resource.title}"'
    return handler.render_player(request, virtual_item)


@login_required
@require_POST
@transaction.atomic
def library_version_restore(request, resource_id, version_id):
    """Restore an older ResourceVersion as `resource.current_version` without losing newer versions or history."""
    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền khôi phục phiên bản học liệu này.')
    ver = get_object_or_404(ResourceVersion, pk=version_id, resource=resource)

    resource.current_version = ver
    if isinstance(ver.config_snapshot, dict) and ver.config_snapshot:
        resource.config = dict(ver.config_snapshot)
    resource.save(update_fields=['current_version', 'config', 'updated_at'])
    messages.success(
        request,
        f'Đã khôi phục phiên bản v{ver.version_number} làm phiên bản hiện tại của "{resource.title}". '
        '(Các lớp đã khóa phiên bản cũ hơn vẫn giữ nguyên lịch sử bài làm cho tới khi bạn chủ động đồng bộ).',
    )
    return redirect('lms:library_detail', resource_id=resource.id)


@login_required
@require_POST
@transaction.atomic
def library_version_delete(request, resource_id, version_id):
    """Safely delete an UNUSED non-current ResourceVersion and clean up orphaned private files on disk."""
    import os
    import shutil
    from lms.services.storage import safe_resolve_private_path

    resource = get_object_or_404(Resource, pk=resource_id)
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xóa phiên bản học liệu này.')
    ver = get_object_or_404(ResourceVersion, pk=version_id, resource=resource)

    if ver.id == resource.current_version_id:
        messages.error(request, 'Không thể xóa phiên bản đang là phiên bản hiện tại. Hãy chọn/khôi phục phiên bản khác trước.')
        return redirect('lms:library_detail', resource_id=resource.id)

    ref_reasons = []
    if CourseItem.objects.filter(pinned_version=ver).exists():
        ref_reasons.append('đang được gắn trong lớp học/khóa học')
    if Attempt.objects.filter(resource_version=ver).exists():
        ref_reasons.append('đang có lượt làm bài của học sinh')
    if ReadingLog.objects.filter(resource_version=ver).exists():
        ref_reasons.append('đang có nhật ký học tập')
    if OpenAccessShare.objects.filter(pinned_version=ver).exists() or OpenSubmission.objects.filter(resource_version=ver).exists():
        ref_reasons.append('đang có phiên Học liệu mở / QR tham chiếu')

    if ref_reasons:
        messages.error(request, f'Không thể xóa phiên bản v{ver.version_number} vì {", ".join(ref_reasons)}.')
        return redirect('lms:library_detail', resource_id=resource.id)

    ver_num = ver.version_number
    rel_file = (ver.file_path or '').strip()
    pdf_rel = ((ver.payload or {}).get('pdf_path') or '').strip()
    ver.delete()

    # Clean up disk files ONLY when no other ResourceVersion (e.g. forked resource) shares the same path!
    for candidate in (rel_file, pdf_rel):
        if not candidate:
            continue
        if ResourceVersion.objects.filter(file_path=candidate).exists():
            continue
        try:
            abs_p = safe_resolve_private_path(candidate)
            if os.path.isdir(abs_p):
                shutil.rmtree(abs_p, ignore_errors=True)
            elif os.path.isfile(abs_p):
                os.remove(abs_p)
        except Exception:
            pass

    messages.success(request, f'Đã xóa vĩnh viễn phiên bản thừa v{ver_num} và dọn tệp rác trên đĩa.')
    return redirect('lms:library_detail', resource_id=resource.id)


@login_required
@require_POST
def library_item_sync_version(request, resource_id, item_id):
    """Upgrade/pin a referencing CourseItem to the Resource's current_version."""
    resource = get_object_or_404(Resource.objects.select_related('current_version'), pk=resource_id)
    ci = get_object_or_404(CourseItem.objects.select_related('module__course__classroom'), pk=item_id, resource=resource)
    classroom = ci.classroom
    prof = get_profile(request.user)
    allowed = request.user.is_superuser or (
        (classroom and is_class_staff(request.user, classroom))
        or (not classroom and ci.module.course.owner_id == getattr(prof, 'id', None))
    )
    if not allowed:
        raise PermissionDenied('Bạn không có quyền cập nhật phiên bản cho lớp học này.')
    if not resource.current_version:
        messages.error(request, 'Học liệu chưa có phiên bản hiện tại.')
        return redirect('lms:library_detail', resource_id=resource.id)
    ci.pinned_version = resource.current_version
    ci.save(update_fields=['pinned_version'])
    messages.success(request, f'Đã cập nhật "{ci.module.course.title} → {ci.display_title}" sang phiên bản v{resource.current_version.version_number}.')
    return redirect('lms:library_detail', resource_id=resource.id)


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
