"""Catalog Management Hub (Departments, Subjects, Official/Personal Topics, Tags) + Inline Quick-Add APIs."""

from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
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


def _can_edit_topic(user, topic):
    return can_edit_topic(user, topic)


@login_required
def organization_hub(request):
    """Central Catalog Management Hub separating Official (School/Dept) vs Personal Teacher catalogs."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được truy cập trang Quản trị danh mục LMS.')

    admin_view = is_lms_admin(request.user)
    official_manager = can_manage_official_catalog(request.user)
    departments = Department.objects.select_related('organization').prefetch_related(
        'subjects', 'memberships__profile__user',
    )
    dept_rows = [
        {'dept': d, 'can_manage': is_department_head(request.user, d)}
        for d in departments
    ]
    subjects = Subject.objects.prefetch_related('topics').order_by('order', 'name')
    grouped = grouped_topics_for_user(request.user)
    official_topic_rows = [
        {'topic': t, 'can_edit': can_edit_topic(request.user, t)}
        for t in grouped['official']
    ]
    tags = ResourceTag.objects.all().order_by('-is_official', 'category', 'name')

    topic_form = TopicForm()
    if not official_manager:
        topic_form.fields['scope'].initial = 'personal'

    return render(request, 'lms/organization_hub.html', {
        'title': 'Quản trị Danh mục LMS (Tổ, Môn, Chủ đề, Thẻ)',
        'nav_tab': ['lms'],
        'admin_view': admin_view,
        'official_manager': official_manager,
        'departments': departments,
        'dept_rows': dept_rows,
        'subjects': subjects,
        'official_topics': grouped['official'],
        'official_topic_rows': official_topic_rows,
        'personal_topics': grouped['personal'],
        'tags': tags,
        'dept_form': DepartmentForm(),
        'subject_form': SubjectForm(),
        'topic_form': topic_form,
        'tag_form': ResourceTagForm(),
        'grade_choices': GRADE_LEVEL_CHOICES,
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
    return redirect('lms:organization_hub')


@login_required
def department_edit(request, dept_id):
    dept = get_object_or_404(Department, pk=dept_id)
    if not is_department_head(request.user, dept):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được sửa Tổ chuyên môn.')
    if request.method == 'POST':
        form = DepartmentForm(request.POST, instance=dept)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật Tổ chuyên môn "{dept.name}".')
            return redirect('lms:organization_hub')
    else:
        form = DepartmentForm(instance=dept)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Tổ chuyên môn: {dept.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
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
    else:
        DepartmentMembership.objects.update_or_create(
            department=dept,
            profile=profile,
            defaults={'role': role},
        )
        messages.success(request, f'Đã thêm/cập nhật {profile.user.username} vào {dept.name}.')
    return redirect('lms:organization_hub')


@login_required
@require_POST
def department_remove_member(request, membership_id):
    mem = get_object_or_404(DepartmentMembership.objects.select_related('department', 'profile__user'), pk=membership_id)
    if not is_department_head(request.user, mem.department):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được gỡ thành viên tổ.')
    uname = mem.profile.user.username
    mem.delete()
    messages.info(request, f'Đã gỡ {uname} khỏi {mem.department.name}.')
    return redirect('lms:organization_hub')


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
    return redirect('lms:organization_hub')


@login_required
def subject_edit(request, subject_id):
    if not is_lms_admin(request.user):
        raise PermissionDenied('Chỉ quản trị LMS mới được sửa Môn học.')
    subj = get_object_or_404(Subject, pk=subject_id)
    if request.method == 'POST':
        form = SubjectForm(request.POST, instance=subj)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật môn học "{subj.name}".')
            return redirect('lms:organization_hub')
    else:
        form = SubjectForm(instance=subj)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Môn học: {subj.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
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
        return redirect('lms:organization_hub')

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
    return redirect('lms:organization_hub')


@login_required
def topic_edit(request, topic_id):
    topic = get_object_or_404(Topic, pk=topic_id)
    if not _can_edit_topic(request.user, topic):
        raise PermissionDenied('Bạn không có quyền sửa chủ đề này.')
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
            return redirect('lms:organization_hub')
    else:
        form = TopicForm(instance=topic)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Chủ đề: {topic.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
    })


@login_required
@require_POST
def topic_delete(request, topic_id):
    topic = get_object_or_404(Topic, pk=topic_id)
    if not _can_edit_topic(request.user, topic):
        raise PermissionDenied('Bạn không có quyền xóa chủ đề này.')
    name = topic.name
    topic.delete()
    messages.info(request, f'Đã xóa chủ đề "{name}".')
    return redirect('lms:organization_hub')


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
    return redirect('lms:organization_hub')


# --- ResourceTag CRUD ---

@login_required
@require_POST
def tag_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được thêm thẻ.')
    name = (request.POST.get('name') or '').strip()
    if not name:
        messages.error(request, 'Tên thẻ không được để trống.')
        return redirect('lms:organization_hub')
    res = find_or_create_tag_smart(
        request.user,
        name=name,
        category=request.POST.get('category', 'general'),
        requested_official=request.POST.get('is_official') == 'on',
    )
    messages.success(request, res['message'])
    return redirect('lms:organization_hub')


@login_required
def tag_edit(request, tag_id):
    if not can_manage_official_catalog(request.user):
        raise PermissionDenied('Chỉ Tổ trưởng hoặc Quản trị LMS mới được sửa thẻ.')
    tag = get_object_or_404(ResourceTag, pk=tag_id)
    if request.method == 'POST':
        form = ResourceTagForm(request.POST, instance=tag)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật thẻ "#{tag.name}".')
            return redirect('lms:organization_hub')
    else:
        form = ResourceTagForm(instance=tag)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa Thẻ: #{tag.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url': 'lms:organization_hub',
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
    return redirect('lms:organization_hub')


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
