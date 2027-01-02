"""Catalog Management Hub (Departments, Subjects, Official/Personal Topics, Tags) + Inline Quick-Add APIs."""

from decimal import Decimal
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from judge.models import Profile
from lms.forms import DepartmentForm, ResourceTagForm, SubjectForm, TopicForm
from lms.models import (
    GRADE_LEVEL_CHOICES,
    Department,
    DepartmentMembership,
    ResourceTag,
    Rubric,
    RubricCriterion,
    Subject,
    Topic,
)
from lms.permissions import (
    can_edit_topic,
    can_manage_official_catalog,
    get_profile,
    is_department_head,
    is_lms_admin,
    is_lms_teacher,
    visible_topics_queryset,
)
from lms.services.catalogs import (
    find_or_create_tag_smart,
    find_or_create_topic_smart,
    grouped_topics_for_user,
)
from lms.services.pagination import paginate_queryset


def _can_edit_topic(user, topic):
    return can_edit_topic(user, topic)


def _safe_org_next(request, default_sec=''):
    """Return a validated /lms/org-hub/ URL preserving active tab, filters & open section."""
    raw = (request.POST.get('next') or request.GET.get('next') or '').strip()
    base_url = reverse('lms:organization_hub')
    if raw and url_has_allowed_host_and_scheme(
        raw,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        parts = urlsplit(raw)
        if parts.path == base_url:
            params = dict(parse_qsl(parts.query, keep_blank_values=False))
            if default_sec and not params.get('open'):
                params['open'] = default_sec
            return urlunsplit(('', '', base_url, urlencode(params), ''))
    if default_sec:
        return f'{base_url}?{urlencode({"open": default_sec})}'
    return base_url


def _redirect_org_hub(request, default_sec=''):
    return redirect(_safe_org_next(request, default_sec=default_sec))


def _natural_code_key(code):
    parts = re.split(r'(\d+)', (code or '').strip())
    return [(0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts]


def _build_topic_tree_groups(topics_iterable, user):
    """Group topics by (Subject, Grade) and build a clean multi-level tree.

    Hierarchy resolution order:
    1. Explicit `topic.parent_id` FK (if present in the filtered set).
    2. Dot-separated `topic.code` prefix matching (e.g. `10.A` -> `10.A.1` -> `10.A.1.1`).
    3. Virtual prefix grouping when >= 2 root topics share the same prefix before the first `.`
       (e.g. Grade 12 `F.1`..`F.10`, `A.1`..`A.4`).
    """
    grade_labels = dict(GRADE_LEVEL_CHOICES)
    by_group = {}
    for t in topics_iterable:
        gkey = (t.subject.order, t.subject.name, t.subject_id, t.grade_level)
        if gkey not in by_group:
            by_group[gkey] = {
                'subject_id': t.subject_id,
                'subject_code': t.subject.code,
                'subject_name': t.subject.name,
                'subject_color': t.subject.color or '#2563eb',
                'grade_level': t.grade_level,
                'grade_label': grade_labels.get(t.grade_level, str(t.grade_level)),
                'items': [],
            }
        by_group[gkey]['items'].append(t)

    groups = []
    for gkey in sorted(by_group.keys()):
        g = by_group[gkey]
        items = sorted(g['items'], key=lambda t: (t.order, _natural_code_key(t.code), t.name.lower()))
        nodes_by_id = {}
        nodes_by_code = {}
        for t in items:
            node = {
                'topic': t,
                'code': t.code,
                'name': t.name,
                'is_virtual': False,
                'can_edit': can_edit_topic(user, t),
                'children': [],
                'descendant_count': 0,
            }
            nodes_by_id[t.id] = node
            norm_code = (t.code or '').strip().upper()
            if norm_code and norm_code not in nodes_by_code:
                nodes_by_code[norm_code] = node

        roots = []
        for t in items:
            node = nodes_by_id[t.id]
            parent_node = None
            if t.parent_id and t.parent_id in nodes_by_id and t.parent_id != t.id:
                parent_node = nodes_by_id[t.parent_id]
            else:
                norm_code = (t.code or '').strip().upper()
                if '.' in norm_code:
                    segs = norm_code.split('.')
                    for cut in range(len(segs) - 1, 0, -1):
                        cand = '.'.join(segs[:cut])
                        if cand in nodes_by_code and nodes_by_code[cand] is not node:
                            parent_node = nodes_by_code[cand]
                            break
            if parent_node is not None:
                parent_node['children'].append(node)
            else:
                roots.append(node)

        # Group orphan dot-prefixed roots (e.g. A.1..A.4, F.1..F.10) into clean virtual branch headers
        prefix_buckets = {}
        for r in roots:
            c = (r['code'] or '').strip()
            if '.' in c and not r['children']:
                pref = c.split('.', 1)[0].upper()
                prefix_buckets.setdefault(pref, []).append(r)

        final_roots = []
        emitted_prefixes = set()
        for r in roots:
            c = (r['code'] or '').strip()
            pref = c.split('.', 1)[0].upper() if ('.' in c and not r['children']) else ''
            if pref and len(prefix_buckets.get(pref, [])) >= 2:
                if pref not in emitted_prefixes:
                    emitted_prefixes.add(pref)
                    bucket = prefix_buckets[pref]
                    final_roots.append({
                        'topic': None,
                        'code': pref,
                        'name': f'{_("Nhánh")} {pref}',
                        'is_virtual': True,
                        'can_edit': False,
                        'children': bucket,
                        'descendant_count': len(bucket),
                    })
            else:
                final_roots.append(r)

        def _count_desc(n):
            total = 0
            for ch in n['children']:
                total += 1 + _count_desc(ch)
            n['descendant_count'] = total
            return total

        for r in final_roots:
            _count_desc(r)

        g['roots'] = final_roots
        g['total_count'] = len(items)
        del g['items']
        groups.append(g)

    return groups


@login_required
def organization_hub(request):
    """Central Catalog Management Hub with per-catalog filters, pagination & unified Import/Export."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được truy cập trang Quản trị danh mục LMS.')

    admin_view = is_lms_admin(request.user)
    official_manager = can_manage_official_catalog(request.user)

    active_tab = (request.GET.get('tab') or 'all').strip()
    if active_tab not in ('all', 'departments', 'subjects', 'topics', 'tags'):
        active_tab = 'all'

    q = (request.GET.get('q') or '').strip()
    subj_filter = (request.GET.get('subject') or '').strip()
    grade_filter = (request.GET.get('grade') or '').strip()
    scope_filter = (request.GET.get('scope') or '').strip()
    tag_cat_filter = (request.GET.get('category') or '').strip()
    tag_q_filter = (request.GET.get('tag_q') or '').strip()
    tag_official_filter = (request.GET.get('tag_official') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    departments_qs = Department.objects.select_related('organization').prefetch_related(
        'subjects', 'memberships__profile__user',
    ).order_by('name')
    if active_tab in ('all', 'departments'):
        if q:
            departments_qs = departments_qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        if subj_filter.isdigit():
            departments_qs = departments_qs.filter(subjects__id=int(subj_filter)).distinct()
        if status_filter == 'active':
            departments_qs = departments_qs.filter(is_active=True)
        elif status_filter == 'inactive':
            departments_qs = departments_qs.filter(is_active=False)
    dept_pag = paginate_queryset(request, departments_qs, default_per_page=10, page_param='dept_page')
    dept_rows = [
        {'dept': d, 'can_manage': is_department_head(request.user, d)}
        for d in dept_pag['items']
    ]

    all_subjects = Subject.objects.order_by('order', 'name')
    subjects_qs = Subject.objects.prefetch_related('topics').order_by('order', 'name')
    if active_tab in ('all', 'subjects'):
        if q:
            subjects_qs = subjects_qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
        if status_filter == 'active':
            subjects_qs = subjects_qs.filter(is_active=True)
        elif status_filter == 'inactive':
            subjects_qs = subjects_qs.filter(is_active=False)
    subject_pag = paginate_queryset(request, subjects_qs, default_per_page=10, page_param='subj_page')

    profile = get_profile(request.user)
    topics_all_visible = visible_topics_queryset(request.user).select_related('subject', 'owner__user', 'department', 'parent')
    topics_subject_filtered = topics_all_visible
    if active_tab in ('all', 'topics'):
        if q:
            topics_subject_filtered = topics_subject_filtered.filter(Q(name__icontains=q) | Q(code__icontains=q))
        if subj_filter.isdigit():
            topics_subject_filtered = topics_subject_filtered.filter(subject_id=int(subj_filter))

    # Per-grade counts (after subject & keyword filter, before grade filter) for quick grade chips
    grade_counts_map = {}
    for g_val in topics_subject_filtered.values_list('grade_level', flat=True):
        grade_counts_map[g_val] = grade_counts_map.get(g_val, 0) + 1
    topic_grade_chips = [
        {
            'value': str(gval),
            'label': glabel,
            'count': grade_counts_map.get(gval, 0),
        }
        for gval, glabel in GRADE_LEVEL_CHOICES
        if grade_counts_map.get(gval, 0) > 0 or grade_filter == str(gval)
    ]

    topics_base = topics_subject_filtered
    if active_tab in ('all', 'topics') and grade_filter.isdigit():
        topics_base = topics_base.filter(grade_level=int(grade_filter))

    official_qs = topics_base.filter(scope='official')
    personal_qs = topics_base.filter(scope='personal', owner=profile) if profile else Topic.objects.none()
    if active_tab in ('all', 'topics'):
        if scope_filter == 'official':
            personal_qs = Topic.objects.none()
        elif scope_filter == 'personal':
            official_qs = Topic.objects.none()

    topic_view = (request.GET.get('topic_view') or 'tree').strip()
    if topic_view not in ('tree', 'table'):
        topic_view = 'tree'

    official_topic_pag = paginate_queryset(request, official_qs, default_per_page=10, page_param='off_page')
    personal_topic_pag = paginate_queryset(request, personal_qs, default_per_page=10, page_param='per_page_topic')
    official_topic_rows = [
        {'topic': t, 'can_edit': can_edit_topic(request.user, t)}
        for t in official_topic_pag['items']
    ]
    official_topic_tree = _build_topic_tree_groups(list(official_qs), request.user) if topic_view == 'tree' else []
    personal_topic_tree = _build_topic_tree_groups(list(personal_qs), request.user) if topic_view == 'tree' else []

    tags_qs = ResourceTag.objects.all().order_by('-is_official', 'category', 'name')
    if active_tab in ('all', 'tags'):
        if q:
            tags_qs = tags_qs.filter(name__icontains=q)
        if tag_q_filter:
            tags_qs = tags_qs.filter(Q(name__icontains=tag_q_filter) | Q(slug__icontains=tag_q_filter))
        if tag_cat_filter:
            tags_qs = tags_qs.filter(category=tag_cat_filter)
        if tag_official_filter == '1':
            tags_qs = tags_qs.filter(is_official=True)
        elif tag_official_filter == '0':
            tags_qs = tags_qs.filter(is_official=False)
    tag_pag = paginate_queryset(request, tags_qs, default_per_page=25, page_param='tag_page')

    topic_form = TopicForm()
    if not official_manager:
        topic_form.fields['scope'].initial = 'personal'

    open_sec = (request.GET.get('open') or '').strip()
    if open_sec not in ('departments', 'subjects', 'topics', 'official_topics', 'personal_topics', 'tags'):
        open_sec = ''

    return render(request, 'lms/organization_hub.html', {
        'title': _('Quản trị Danh mục LMS'),
        'nav_tab': ['lms'],
        'admin_view': admin_view,
        'official_manager': official_manager,
        'active_tab': active_tab,
        'open_sec': open_sec,
        'departments': dept_pag['items'],
        'dept_rows': dept_rows,
        'dept_pagination': dept_pag,
        'subjects': subject_pag['items'],
        'all_subjects': all_subjects,
        'subject_pagination': subject_pag,
        'official_topics': official_topic_pag['items'],
        'official_topic_rows': official_topic_rows,
        'official_topic_pagination': official_topic_pag,
        'official_topic_tree': official_topic_tree,
        'personal_topics': personal_topic_pag['items'],
        'personal_topic_pagination': personal_topic_pag,
        'personal_topic_tree': personal_topic_tree,
        'topic_view': topic_view,
        'topic_grade_chips': topic_grade_chips,
        'tags': tag_pag['items'],
        'tag_pagination': tag_pag,
        'dept_form': DepartmentForm(),
        'subject_form': SubjectForm(),
        'topic_form': topic_form,
        'tag_form': ResourceTagForm(),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'counts': {
            'departments': dept_pag['total_count'],
            'subjects': subject_pag['total_count'],
            'topics': official_topic_pag['total_count'] + personal_topic_pag['total_count'],
            'tags': tag_pag['total_count'],
        },
        'filters': {
            'q': q,
            'subject': subj_filter,
            'grade': grade_filter,
            'scope': scope_filter,
            'category': tag_cat_filter,
            'tag_q': tag_q_filter,
            'tag_official': tag_official_filter,
            'status': status_filter,
        },
    })


# --- Department CRUD ---

@login_required
@require_POST
def department_create(request):
    if not is_lms_admin(request.user):
        raise PermissionDenied('Chỉ quản trị LMS mới được tạo Tổ chuyên môn.')
    form = DepartmentForm(request.POST)
    if form.is_valid():
        dept = form.save()
        messages.success(request, f'Đã tạo Tổ chuyên môn "{dept.name}".')
    else:
        messages.error(request, f'Lỗi tạo tổ: {form.errors.as_text()}')
    return _redirect_org_hub(request, 'departments')


@login_required
def department_edit(request, dept_id):
    dept = get_object_or_404(Department, pk=dept_id)
    if not is_department_head(request.user, dept):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được sửa Tổ chuyên môn.')
    next_url = _safe_org_next(request, 'departments')
    if request.method == 'POST':
        form = DepartmentForm(request.POST, instance=dept)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật Tổ chuyên môn "{dept.name}".')
            return redirect(next_url)
    else:
        form = DepartmentForm(instance=dept)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Tổ chuyên môn: {dept.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
        'back_url_resolved': next_url,
        'next_url': next_url,
    })


@login_required
@require_POST
def department_add_member(request, dept_id):
    dept = get_object_or_404(Department, pk=dept_id)
    if not is_department_head(request.user, dept):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được thêm giáo viên vào tổ.')
    username = (request.POST.get('username') or '').strip()
    role = request.POST.get('role', 'member')
    if role not in ('head', 'member'):
        role = 'member'
    profile = Profile.objects.select_related('user').filter(user__username__iexact=username).first()
    if not profile:
        messages.error(request, f'Không tìm thấy tài khoản "{username}".')
    elif not is_lms_teacher(profile.user):
        messages.error(
            request,
            f'Tài khoản "{profile.user.username}" chưa có quyền Giáo viên LMS (nhóm Giáo viên / quyền create_course). '
            'Không thể thêm tài khoản học sinh vào Tổ chuyên môn.',
        )
    else:
        DepartmentMembership.objects.update_or_create(
            department=dept,
            profile=profile,
            defaults={'role': role},
        )
        messages.success(request, f'Đã thêm/cập nhật {profile.user.username} vào {dept.name}.')
    return _redirect_org_hub(request, 'departments')


@login_required
@require_POST
def department_remove_member(request, membership_id):
    mem = get_object_or_404(DepartmentMembership.objects.select_related('department', 'profile__user'), pk=membership_id)
    if not is_department_head(request.user, mem.department):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được gỡ thành viên tổ.')
    uname = mem.profile.user.username
    mem.delete()
    messages.info(request, f'Đã gỡ {uname} khỏi {mem.department.name}.')
    return _redirect_org_hub(request, 'departments')


# --- Subject CRUD ---

@login_required
@require_POST
def subject_create(request):
    if not is_lms_admin(request.user):
        raise PermissionDenied('Chỉ quản trị LMS mới được thêm Môn học.')
    form = SubjectForm(request.POST)
    if form.is_valid():
        subj = form.save()
        messages.success(request, f'Đã thêm môn học "{subj.name}".')
    else:
        messages.error(request, f'Lỗi tạo môn học: {form.errors.as_text()}')
    return _redirect_org_hub(request, 'subjects')


@login_required
def subject_edit(request, subject_id):
    if not is_lms_admin(request.user):
        raise PermissionDenied('Chỉ quản trị LMS mới được sửa Môn học.')
    subj = get_object_or_404(Subject, pk=subject_id)
    next_url = _safe_org_next(request, 'subjects')
    if request.method == 'POST':
        form = SubjectForm(request.POST, instance=subj)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật môn học "{subj.name}".')
            return redirect(next_url)
    else:
        form = SubjectForm(instance=subj)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Môn học: {subj.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
        'back_url_resolved': next_url,
        'next_url': next_url,
    })


# --- Topic CRUD (Official School/Dept + Personal Teacher with smart dedup & Promote) ---

@login_required
@require_POST
def topic_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được thêm Chủ đề.')
    subj_id = request.POST.get('subject')
    subject = Subject.objects.filter(pk=subj_id).first() if (subj_id and subj_id.isdigit()) else None
    name = (request.POST.get('name') or '').strip()
    if not subject or not name:
        messages.error(request, 'Vui lòng chọn Môn học và nhập Tên chủ đề.')
        return _redirect_org_hub(request, 'topics')

    parent_id = request.POST.get('parent')
    parent = Topic.objects.filter(pk=parent_id).first() if (parent_id and parent_id.isdigit()) else None
    dept_id = request.POST.get('department')
    dept = Department.objects.filter(pk=dept_id).first() if (dept_id and dept_id.isdigit()) else None

    res = find_or_create_topic_smart(
        request.user,
        subject=subject,
        name=name,
        grade_level=int(request.POST.get('grade_level') or 0),
        parent=parent,
        code=request.POST.get('code', ''),
        requested_scope=request.POST.get('scope', 'personal'),
        department=dept,
        description=request.POST.get('description', ''),
        order=int(request.POST.get('order') or 0),
    )
    if res['reused_official']:
        messages.warning(request, res['message'])
    else:
        messages.success(request, res['message'])
    default_sec = 'official_topics' if (res.get('topic') and res['topic'].scope == 'official') else 'personal_topics'
    return _redirect_org_hub(request, default_sec)


@login_required
def topic_edit(request, topic_id):
    topic = get_object_or_404(Topic, pk=topic_id)
    if not _can_edit_topic(request.user, topic):
        raise PermissionDenied('Bạn không có quyền sửa chủ đề này.')
    default_sec = 'official_topics' if topic.scope == 'official' else 'personal_topics'
    next_url = _safe_org_next(request, default_sec)
    if request.method == 'POST':
        form = TopicForm(request.POST, instance=topic)
        if form.is_valid():
            updated = form.save(commit=False)
            if not can_manage_official_catalog(request.user):
                updated.scope = 'personal'
                updated.owner = get_profile(request.user)
                updated.department = None
            updated.save()
            messages.success(request, f'Đã cập nhật chủ đề "{updated.name}".')
            return redirect(next_url)
    else:
        form = TopicForm(instance=topic)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Chủ đề: {topic.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
        'back_url_resolved': next_url,
        'next_url': next_url,
    })


@login_required
@require_POST
def topic_delete(request, topic_id):
    topic = get_object_or_404(Topic, pk=topic_id)
    if not _can_edit_topic(request.user, topic):
        raise PermissionDenied('Bạn không có quyền xóa chủ đề này.')
    default_sec = 'official_topics' if topic.scope == 'official' else 'personal_topics'
    name = topic.name
    topic.delete()
    messages.info(request, f'Đã xóa chủ đề "{name}".')
    return _redirect_org_hub(request, default_sec)


@login_required
@require_POST
def topic_promote(request, topic_id):
    """Promote a teacher's personal Topic to Official School/Department catalog."""
    if not can_manage_official_catalog(request.user):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được thăng cấp chủ đề lên chuẩn Trường/Tổ.')
    topic = get_object_or_404(Topic, pk=topic_id)
    profile = get_profile(request.user)
    if not is_lms_admin(request.user):
        head_dept_ids = set(
            DepartmentMembership.objects.filter(profile=profile, role='head').values_list('department_id', flat=True)
        )
        owner_dept_ids = set(
            DepartmentMembership.objects.filter(profile_id=topic.owner_id).values_list('department_id', flat=True)
        ) if topic.owner_id else set()
        if topic.owner_id != getattr(profile, 'id', None) and not (head_dept_ids & owner_dept_ids):
            raise PermissionDenied('Bạn không có quyền thăng cấp chủ đề cá nhân của giáo viên thuộc tổ khác.')
    topic.scope = 'official'
    topic.owner = None
    dept_id = request.POST.get('department_id')
    if dept_id and dept_id.isdigit():
        target_dept = Department.objects.filter(pk=int(dept_id)).first()
        if target_dept and is_department_head(request.user, target_dept):
            topic.department = target_dept
    topic.save(update_fields=['scope', 'owner', 'department'])
    messages.success(request, f'Đã đưa chủ đề "{topic.name}" lên danh mục chuẩn Trường/Tổ!')
    return _redirect_org_hub(request, 'personal_topics')


# --- ResourceTag CRUD ---

@login_required
@require_POST
def tag_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được thêm thẻ.')
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, 'Tên thẻ không được để trống.')
        return _redirect_org_hub(request, 'tags')
    res = find_or_create_tag_smart(
        request.user,
        name=name,
        category=request.POST.get('category', 'general'),
        requested_official=request.POST.get('is_official') == 'on',
    )
    messages.success(request, res['message'])
    return _redirect_org_hub(request, 'tags')


@login_required
def tag_edit(request, tag_id):
    if not can_manage_official_catalog(request.user):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được sửa thẻ.')
    tag = get_object_or_404(ResourceTag, pk=tag_id)
    next_url = _safe_org_next(request, 'tags')
    if request.method == 'POST':
        form = ResourceTagForm(request.POST, instance=tag)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật thẻ "#{tag.name}".')
            return redirect(next_url)
    else:
        form = ResourceTagForm(instance=tag)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Thẻ: #{tag.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
        'back_url_resolved': next_url,
        'next_url': next_url,
    })


@login_required
@require_POST
def tag_delete(request, tag_id):
    if not can_manage_official_catalog(request.user):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được xóa thẻ.')
    tag = get_object_or_404(ResourceTag, pk=tag_id)
    name = tag.name
    tag.delete()
    messages.info(request, f'Đã xóa thẻ "#{name}".')
    return _redirect_org_hub(request, 'tags')


# --- Inline Quick-Add JSON APIs (no page reload from any LMS form!) ---

@login_required
@require_POST
def api_quick_add_topic(request):
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Chỉ giáo viên mới được thêm chủ đề.'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    subj_id = data.get('subject_id')
    subject = Subject.objects.filter(pk=subj_id).first() if subj_id else Subject.objects.filter(is_active=True).first()
    name = (data.get('name') or '').strip()
    if not subject or not name:
        return JsonResponse({'ok': False, 'error': 'Vui lòng chọn Môn học và nhập Tên chủ đề.'}, status=400)

    res = find_or_create_topic_smart(
        request.user,
        subject=subject,
        name=name,
        grade_level=int(data.get('grade_level') or 0),
        requested_scope=data.get('scope', 'personal'),
    )
    t = res['topic']
    return JsonResponse({
        'ok': True,
        'created': res['created'],
        'reused_official': res['reused_official'],
        'message': res['message'],
        'id': t.id,
        'code': t.code,
        'label': str(t),
        'scope': t.scope,
        'scope_badge': t.scope_badge,
    })


@login_required
@require_POST
def api_quick_add_tag(request):
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Chỉ giáo viên mới được thêm thẻ.'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    name = (data.get('name') or '').strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'Vui lòng nhập tên thẻ.'}, status=400)

    res = find_or_create_tag_smart(
        request.user,
        name=name,
        category=data.get('category', 'general'),
        requested_official=bool(data.get('is_official', False)),
    )
    tag = res['tag']
    return JsonResponse({
        'ok': True,
        'created': res['created'],
        'reused_official': res['reused_official'],
        'message': res['message'],
        'id': tag.id,
        'name': tag.name,
        'is_official': tag.is_official,
    })


@login_required
@require_POST
def api_quick_add_rubric(request):
    """Inline Quick-Add Rubric (+ optional comma/line-separated criteria) from Peer Review config."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Chỉ giáo viên mới được tạo Rubric.'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    title = (data.get('title') or '').strip()
    if not title:
        return JsonResponse({'ok': False, 'error': 'Vui lòng nhập tên Rubric.'}, status=400)

    profile = get_profile(request.user)
    subj_id = data.get('subject_id')
    rubric = Rubric.objects.create(
        title=title,
        description=(data.get('description') or '').strip(),
        owner=profile,
        subject_id=int(subj_id) if (subj_id and str(subj_id).isdigit()) else None,
        share_scope=data.get('share_scope', 'private'),
    )
    # Optional quick criteria lines: "Tên tiêu chí | điểm"
    raw_criteria = (data.get('criteria_lines') or '').strip()
    created_crit = 0
    for idx, line in enumerate(raw_criteria.splitlines()):
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split('|')]
        ctitle = parts[0][:255]
        try:
            cpts = Decimal(parts[1]) if len(parts) > 1 else Decimal('2.50')
        except Exception:
            cpts = Decimal('2.50')
        RubricCriterion.objects.create(rubric=rubric, title=ctitle, max_points=cpts, order=idx)
        created_crit += 1

    return JsonResponse({
        'ok': True,
        'id': rubric.id,
        'title': rubric.title,
        'criteria_count': created_crit,
        'message': f'Đã tạo nhanh Rubric "{rubric.title}" ({created_crit} tiêu chí).',
    })
