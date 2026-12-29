"""Classroom management, Blueprint management, Enrollment & Announcements."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from judge.models import Organization
from lms.forms import AnnouncementForm, ClassroomCreateForm, ClassroomEditForm, CourseBlueprintForm
from lms.models import (
    GRADE_LEVEL_CHOICES,
    ClassAnnouncement,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    Course,
    GradeEntry,
    ReadingLog,
    Subject,
)
from lms.permissions import (
    can_manage_organization,
    get_profile,
    is_class_member,
    is_class_staff,
    is_class_teacher,
    is_lms_teacher,
    manageable_organizations_queryset,
    visible_blueprints_queryset,
)
from lms.services.blueprint import clone_blueprint_to_course
from lms.services.enrollment import (
    bulk_enroll_usernames,
    join_classroom_by_code,
    sync_students_from_organization,
)
from lms.services.pagination import paginate_queryset
from lms.services.prerequisites import check_item_unlocked


def _format_teacher_name(profile_obj):
    if not profile_obj or not getattr(profile_obj, 'user', None):
        return ''
    u = profile_obj.user
    full = (u.get_full_name() or '').strip()
    return full or u.username


def enrich_classrooms_with_teachers(classrooms):
    """Attach `teacher_display` and `class_unit_label` to each Classroom in 1 query (no N+1)."""
    cls_list = list(classrooms)
    if not cls_list:
        return cls_list
    cids = [c.id for c in cls_list]
    enr_map = {}
    for enr in (
        ClassEnrollment.objects.filter(
            classroom_id__in=cids, role='teacher', status='active',
        )
        .select_related('profile__user')
        .order_by('id')
    ):
        enr_map.setdefault(enr.classroom_id, []).append(enr.profile)

    for c in cls_list:
        profs = enr_map.get(c.id) or []
        if not profs and getattr(c, 'created_by', None):
            profs = [c.created_by]
        names = []
        seen = set()
        for p in profs:
            if p.id in seen:
                continue
            seen.add(p.id)
            nm = _format_teacher_name(p)
            if nm:
                names.append(nm)
        c.teacher_display = ', '.join(names)

        parts = []
        if getattr(c, 'organization_id', None) and getattr(c, 'organization', None):
            org_name = (c.organization.name or '').strip()
            if org_name and org_name.lower() != (c.name or '').strip().lower():
                parts.append(org_name)
        if getattr(c, 'course', None) and getattr(c.course, 'grade_level', 0):
            parts.append(c.course.get_grade_level_display())
        c.class_unit_label = ' · '.join(parts)
    return cls_list


def get_teacher_filter_choices(base_qs):
    """Return sorted list of {'id': profile_id, 'label': 'Full Name (username)'} for teachers in base_qs."""
    cids = list(base_qs.values_list('id', flat=True))
    if not cids:
        return []
    from judge.models import Profile
    t_pids = set(
        ClassEnrollment.objects.filter(
            classroom_id__in=cids, role='teacher', status='active',
        ).values_list('profile_id', flat=True)
    )
    t_pids.update(
        pid for pid in base_qs.values_list('created_by_id', flat=True) if pid
    )
    if not t_pids:
        return []
    choices = []
    for p in Profile.objects.filter(id__in=t_pids).select_related('user'):
        u = p.user
        full = (u.get_full_name() or '').strip()
        label = f'{full} ({u.username})' if full else u.username
        choices.append({'id': p.id, 'label': label, '_sort': (full or u.username).lower()})
    choices.sort(key=lambda x: x['_sort'])
    return choices


@login_required
def classroom_list(request):
    profile = get_profile(request.user)
    teacher_mode = is_lms_teacher(request.user)
    show_archived = request.GET.get('archived') == '1'

    if request.user.is_superuser:
        base_qs = Classroom.objects.all()
    else:
        base_qs = Classroom.objects.filter(
            Q(created_by=profile)
            | Q(enrollments__profile=profile, enrollments__status='active')
        ).distinct()

    base_qs = base_qs.filter(is_archived=show_archived)
    teacher_choices = get_teacher_filter_choices(base_qs)

    qs = base_qs.select_related('course', 'course__subject', 'department', 'organization', 'created_by__user')
    q = (request.GET.get('q') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    teacher_id = (request.GET.get('teacher') or '').strip()
    year = (request.GET.get('academic_year') or '').strip()
    if q:
        qs = qs.filter(
            Q(name__icontains=q)
            | Q(code__icontains=q)
            | Q(description__icontains=q)
            | Q(organization__name__icontains=q)
            | Q(created_by__user__username__icontains=q)
            | Q(created_by__user__first_name__icontains=q)
            | Q(created_by__user__last_name__icontains=q)
        )
    if subject_id.isdigit():
        qs = qs.filter(course__subject_id=int(subject_id))
    if teacher_id.isdigit():
        tid = int(teacher_id)
        qs = qs.filter(
            Q(created_by_id=tid)
            | Q(enrollments__profile_id=tid, enrollments__role='teacher', enrollments__status='active')
        ).distinct()
    if year:
        qs = qs.filter(academic_year__icontains=year)

    qs = qs.annotate(
        student_count=Count(
            'enrollments',
            filter=Q(enrollments__role='student', enrollments__status='active'),
            distinct=True,
        )
    ).order_by('-id')
    pagination = paginate_queryset(request, qs, default_per_page=12)
    classrooms_page = enrich_classrooms_with_teachers(pagination['items'])
    for cls_obj in classrooms_page:
        cls_obj.can_manage = is_class_staff(request.user, cls_obj)
    return render(request, 'lms/classroom_list.html', {
        'title': 'Danh sách lớp học',
        'nav_tab': ['lms'],
        'classrooms': classrooms_page,
        'pagination': pagination,
        'is_teacher': teacher_mode,
        'show_archived': show_archived,
        'subjects': Subject.objects.filter(is_active=True),
        'teacher_choices': teacher_choices,
        'filters': {'q': q, 'subject': subject_id, 'teacher': teacher_id, 'academic_year': year},
    })


@login_required
@transaction.atomic
def classroom_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Bạn cần quyền Giáo viên LMS để tạo lớp học.')
    profile = get_profile(request.user)
    blueprints_qs = visible_blueprints_queryset(request.user)

    if request.method == 'POST':
        form = ClassroomCreateForm(request.POST, blueprints_qs=blueprints_qs)
        if form.is_valid():
            cd = form.cleaned_data
            course = Course.objects.create(
                title=cd['name'],
                description=cd['description'],
                owner=profile,
                subject=cd['subject'],
                grade_level=int(cd['grade_level']),
                is_blueprint=False,
            )
            classroom = Classroom.objects.create(
                name=cd['name'],
                description=cd['description'],
                course=course,
                organization=cd['organization'],
                department=cd['department'],
                academic_year=cd['academic_year'],
                semester=cd['semester'],
                require_join_approval=cd['require_join_approval'],
                created_by=profile,
            )
            ClassEnrollment.objects.create(
                classroom=classroom,
                profile=profile,
                role='teacher',
                status='active',
            )
            if cd.get('blueprint'):
                cloned = clone_blueprint_to_course(
                    cd['blueprint'], course, clear_schedule=True, acting_user=request.user,
                )
                messages.success(
                    request,
                    f'Đã tạo lớp "{classroom.name}" và áp dụng {cloned} mục từ khóa mẫu "{cd["blueprint"].title}".',
                )
            else:
                messages.success(request, f'Đã tạo lớp học "{classroom.name}". Bấm biểu tượng con mắt khi cần xem mã tham gia lớp.')
            return redirect('lms:classroom_detail', code=classroom.code)
    else:
        form = ClassroomCreateForm(blueprints_qs=blueprints_qs)

    return render(request, 'lms/classroom_create.html', {
        'title': 'Tạo lớp học mới',
        'nav_tab': ['lms'],
        'form': form,
    })


@login_required
@require_POST
def classroom_join(request):
    profile = get_profile(request.user)
    code = request.POST.get('join_code', '')
    classroom, msg = join_classroom_by_code(profile, code)
    if classroom:
        messages.success(request, msg)
        if is_class_member(request.user, classroom):
            return redirect('lms:classroom_detail', code=classroom.code)
    else:
        messages.error(request, msg)
    return redirect('lms:dashboard')


@login_required
def classroom_detail(request, code):
    classroom = get_object_or_404(
        Classroom.objects.select_related('course', 'course__subject', 'department', 'organization'),
        code=code,
    )
    if not is_class_member(request.user, classroom):
        raise PermissionDenied('Bạn không thuộc lớp học này.')

    profile = get_profile(request.user)
    real_staff_view = is_class_staff(request.user, classroom)
    real_teacher_view = is_class_teacher(request.user, classroom)
    preview_mode = bool(real_staff_view and request.GET.get('as_student') == '1')
    staff_view = False if preview_mode else real_staff_view
    teacher_view = False if preview_mode else real_teacher_view

    modules_qs = classroom.course.modules.prefetch_related(
        'items__resource',
        'items__pinned_version',
        'items__prerequisites__required_item',
        'items__target_groups',
    ).order_by('order', 'id')
    if not staff_view:
        modules_qs = modules_qs.filter(is_visible=True)

    grade_map = (
        {}
        if preview_mode
        else {g.course_item_id: g for g in GradeEntry.objects.filter(classroom=classroom, profile=profile)}
    )
    reading_map = (
        {}
        if preview_mode
        else {r.course_item_id: r for r in ReadingLog.objects.filter(course_item__module__course=classroom.course, profile=profile)}
    )
    peer_by_item = {}
    pending_peer_total = 0
    if not preview_mode and profile:
        from lms.models import PeerReviewAssignment
        peer_qs = (
            PeerReviewAssignment.objects.filter(
                course_item__module__course=classroom.course,
                reviewer=profile,
            )
            .select_related('course_item')
            .order_by('status', 'anonymous_label', 'id')
        )
        for pa in peer_qs:
            peer_by_item.setdefault(pa.course_item_id, []).append(pa)
            if pa.status != 'completed':
                pending_peer_total += 1

    modules_data = []
    total_items = 0
    completed_items = 0
    for mod in modules_qs:
        items_data = []
        for item in mod.items.all():
            if not staff_view:
                if not item.is_visible:
                    continue
                if not preview_mode and not item.is_profile_targeted(profile):
                    continue
            unlocked, unmet = (True, []) if (staff_view or preview_mode) else check_item_unlocked(profile, item)
            grade = grade_map.get(item.id)
            reading = reading_map.get(item.id)
            total_items += 1
            if grade and grade.status in ('submitted', 'graded'):
                completed_items += 1
            items_data.append({
                'item': item,
                'handler': item.resource.get_handler(),
                'unlocked': unlocked,
                'unmet': unmet,
                'grade': grade,
                'reading': reading,
                'peer_assignments': peer_by_item.get(item.id, []),
            })
        modules_data.append({'module': mod, 'item_rows': items_data})

    progress_pct = round((completed_items / total_items) * 100) if total_items else 0
    announcements = classroom.announcements.select_related('author__user')[:10]
    active_polls = list(classroom.quick_polls.filter(is_active=True).order_by('-created_at')[:3])
    blueprints = visible_blueprints_queryset(request.user) if teacher_view else Course.objects.none()

    return render(request, 'lms/classroom_detail.html', {
        'title': classroom.name,
        'nav_tab': ['lms'],
        'classroom': classroom,
        'staff_view': staff_view,
        'teacher_view': teacher_view,
        'preview_mode': preview_mode,
        'can_toggle_preview': real_staff_view,
        'preview_enter_url': f'{request.path}?as_student=1',
        'preview_exit_url': request.path,
        'preview_source_label': f'Xem lớp "{classroom.name}" đúng như học sinh nhìn thấy (đã ẩn bài/chương tắt hiển thị và mã tham gia)',
        'modules_data': modules_data,
        'progress_pct': progress_pct,
        'total_items': total_items,
        'completed_items': completed_items,
        'announcements': announcements,
        'active_polls': active_polls,
        'pending_peer_total': pending_peer_total,
        'announcement_form': AnnouncementForm(),
        'blueprints': blueprints,
    })


@login_required
@require_POST
def announcement_create(request, code):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng mới được đăng thông báo lớp.')
    form = AnnouncementForm(request.POST)
    if form.is_valid():
        ann = form.save(commit=False)
        ann.classroom = classroom
        ann.author = get_profile(request.user)
        ann.save()
        messages.success(request, 'Đã đăng thông báo lớp học.')
    else:
        messages.error(request, 'Vui lòng nhập đầy đủ tiêu đề và nội dung thông báo.')
    return redirect('lms:classroom_detail', code=classroom.code)


@login_required
@require_POST
def announcement_edit(request, code, ann_id):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng mới được sửa thông báo lớp.')
    ann = get_object_or_404(ClassAnnouncement, pk=ann_id, classroom=classroom)
    new_title = (request.POST.get('title') or '').strip()
    new_content = (request.POST.get('content') or '').strip()
    if not new_title or not new_content:
        messages.error(request, 'Tiêu đề và nội dung thông báo không được để trống.')
    else:
        ann.title = new_title[:255]
        ann.content = new_content
        ann.is_pinned = request.POST.get('is_pinned') in ('1', 'on', 'true')
        ann.save(update_fields=['title', 'content', 'is_pinned'])
        messages.success(request, f'Đã cập nhật thông báo "{ann.title}".')
    return redirect('lms:classroom_detail', code=classroom.code)


@login_required
@require_POST
def announcement_delete(request, code, ann_id):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng mới được xóa thông báo lớp.')
    ann = get_object_or_404(ClassAnnouncement, pk=ann_id, classroom=classroom)
    ann.delete()
    messages.info(request, 'Đã xóa thông báo lớp học.')
    return redirect('lms:classroom_detail', code=classroom.code)


@login_required
@require_POST
def apply_blueprint_view(request, code):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_teacher(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên lớp mới được áp dụng khóa học mẫu.')
    bp_id = request.POST.get('blueprint_id')
    blueprint = get_object_or_404(visible_blueprints_queryset(request.user), pk=bp_id)
    count = clone_blueprint_to_course(blueprint, classroom.course, clear_schedule=True, acting_user=request.user)
    messages.success(request, f'Đã sao chép {count} mục từ khóa học mẫu "{blueprint.title}" vào lớp.')
    return redirect('lms:course_builder', course_id=classroom.course_id)


@login_required
def classroom_roster(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('organization'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Bạn không có quyền quản lý thành viên lớp này.')
    teacher_view = is_class_teacher(request.user, classroom)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'bulk_enroll':
            role = request.POST.get('role', 'student')
            if role != 'student' and not teacher_view:
                raise PermissionDenied('Chỉ giáo viên chính mới được thêm giáo viên/trợ giảng.')
            res = bulk_enroll_usernames(classroom, request.POST.get('usernames', ''), role=role)
            msg = f'Đã thêm {res["added"]} thành viên, cập nhật {res["updated"]}.'
            if res['not_found']:
                msg += f' Không tìm thấy: {", ".join(res["not_found"][:10])}.'
            messages.success(request, msg)
        elif action == 'sync_org':
            if not teacher_view:
                raise PermissionDenied('Chỉ giáo viên chính mới được đồng bộ từ Tổ chức CSOJ.')
            org_id = request.POST.get('organization_id') or classroom.organization_id
            org = Organization.objects.filter(pk=org_id).first() if org_id else None
            if org:
                if not can_manage_organization(request.user, org):
                    raise PermissionDenied('Bạn không có quyền đồng bộ thành viên từ Tổ chức CSOJ này.')
                res = sync_students_from_organization(classroom, org)
                messages.success(request, f'Đồng bộ từ "{org.name}": thêm {res["added"]} học sinh (bỏ qua {res["skipped"]}).')
            else:
                messages.error(request, 'Vui lòng chọn Tổ chức CSOJ để đồng bộ.')
        elif action == 'regenerate_code':
            if not teacher_view:
                raise PermissionDenied('Chỉ giáo viên chính mới được đổi mã tham gia lớp.')
            classroom.regenerate_join_code()
            messages.success(request, 'Đã tạo mã tham gia lớp mới thành công. Bấm biểu tượng con mắt để hiển thị mã mới.')
        elif action == 'toggle_join_code':
            if not teacher_view:
                raise PermissionDenied('Chỉ giáo viên chính mới được bật/tắt mã tham gia lớp.')
            classroom.join_code_enabled = not classroom.join_code_enabled
            classroom.save(update_fields=['join_code_enabled', 'updated_at'])
            messages.success(request, 'Đã cập nhật trạng thái mã tham gia lớp.')
        elif action == 'approve_enrollment':
            enr = get_object_or_404(ClassEnrollment, pk=request.POST.get('enrollment_id'), classroom=classroom)
            enr.status = 'active'
            enr.save(update_fields=['status'])
            messages.success(request, f'Đã duyệt {enr.profile.user.username} vào lớp.')
        elif action == 'remove_enrollment':
            if not teacher_view:
                raise PermissionDenied('Chỉ giáo viên chính mới được xóa thành viên khỏi lớp.')
            enr = get_object_or_404(ClassEnrollment, pk=request.POST.get('enrollment_id'), classroom=classroom)
            enr.status = 'removed'
            enr.save(update_fields=['status'])
            messages.info(request, f'Đã xóa {enr.profile.user.username} khỏi lớp.')
        elif action == 'create_group':
            gname = (request.POST.get('group_name') or '').strip()
            if gname:
                grp, created = ClassGroup.objects.get_or_create(classroom=classroom, name=gname)
                raw_ids = [int(i) for i in request.POST.getlist('member_ids') if str(i).isdigit()]
                valid_ids = list(
                    classroom.enrollments.filter(
                        profile_id__in=raw_ids, role='student', status='active',
                    ).values_list('profile_id', flat=True)
                )
                grp.members.set(valid_ids)
                messages.success(request, f'Đã {"tạo" if created else "cập nhật"} nhóm "{gname}".')
        elif action == 'edit_group':
            grp = get_object_or_404(ClassGroup, pk=request.POST.get('group_id'), classroom=classroom)
            new_name = (request.POST.get('group_name') or '').strip()
            if not new_name:
                messages.error(request, 'Tên nhóm không được để trống.')
            elif ClassGroup.objects.filter(classroom=classroom, name=new_name).exclude(pk=grp.pk).exists():
                messages.error(request, f'Đã có nhóm tên "{new_name}" trong lớp này.')
            else:
                grp.name = new_name[:120]
                grp.save(update_fields=['name'])
                raw_ids = [int(i) for i in request.POST.getlist('member_ids') if str(i).isdigit()]
                valid_ids = list(
                    classroom.enrollments.filter(
                        profile_id__in=raw_ids, role='student', status='active',
                    ).values_list('profile_id', flat=True)
                )
                grp.members.set(valid_ids)
                messages.success(request, f'Đã cập nhật nhóm "{grp.name}" ({len(valid_ids)} học sinh).')
        elif action == 'delete_group':
            grp = get_object_or_404(ClassGroup, pk=request.POST.get('group_id'), classroom=classroom)
            g_label = grp.name
            grp.delete()
            messages.info(request, f'Đã xóa nhóm "{g_label}".')
        return redirect('lms:classroom_roster', code=classroom.code)

    enrollments = classroom.enrollments.exclude(status='removed').select_related('profile', 'profile__user')
    groups = classroom.groups.prefetch_related('members__user')
    students_active = enrollments.filter(role='student', status='active')

    return render(request, 'lms/classroom_roster.html', {
        'title': f'Thành viên lớp: {classroom.name}',
        'nav_tab': ['lms'],
        'classroom': classroom,
        'teacher_view': teacher_view,
        'enrollments': enrollments,
        'students_active': students_active,
        'groups': groups,
        'organizations': manageable_organizations_queryset(request.user),
    })


@login_required
def blueprint_list(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xem danh sách Khóa học mẫu.')
    qs = (
        visible_blueprints_queryset(request.user)
        .select_related('owner__user', 'subject')
        .annotate(module_count=Count('modules', distinct=True))
    )
    q = (request.GET.get('q') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    grade = (request.GET.get('grade') or '').strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if grade.isdigit():
        qs = qs.filter(grade_level=int(grade))

    pagination = paginate_queryset(request, qs.order_by('-updated_at', '-id'), default_per_page=12)
    return render(request, 'lms/blueprint_list.html', {
        'title': 'Khóa học mẫu (Master Blueprints)',
        'nav_tab': ['lms'],
        'blueprints': pagination['items'],
        'pagination': pagination,
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'filters': {'q': q, 'subject': subject_id, 'grade': grade},
    })


@login_required
def blueprint_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được tạo Khóa học mẫu.')
    if request.method == 'POST':
        form = CourseBlueprintForm(request.POST)
        if form.is_valid():
            bp = form.save(commit=False)
            bp.owner = get_profile(request.user)
            bp.is_blueprint = True
            bp.save()
            form.save_m2m()
            messages.success(request, f'Đã tạo khóa học mẫu "{bp.title}".')
            return redirect('lms:course_builder', course_id=bp.id)
    else:
        form = CourseBlueprintForm()
    return render(request, 'lms/blueprint_form.html', {
        'title': 'Tạo khóa học mẫu (Blueprint)',
        'nav_tab': ['lms'],
        'form': form,
    })


@login_required
def classroom_edit(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_teacher(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên lớp mới được sửa thông tin lớp học.')
    if request.method == 'POST':
        form = ClassroomEditForm(request.POST, instance=classroom)
        if form.is_valid():
            cls_obj = form.save()
            cls_obj.course.title = cls_obj.name
            cls_obj.course.description = cls_obj.description
            cls_obj.course.subject = form.cleaned_data['subject']
            cls_obj.course.grade_level = int(form.cleaned_data['grade_level'])
            cls_obj.course.save(update_fields=['title', 'description', 'subject', 'grade_level', 'updated_at'])
            messages.success(request, f'Đã cập nhật thông tin lớp "{cls_obj.name}".')
            return redirect('lms:classroom_detail', code=cls_obj.code)
    else:
        form = ClassroomEditForm(instance=classroom)
    return render(request, 'lms/catalog_edit.html', {
        'title': f'Sửa thông tin lớp: {classroom.name}',
        'nav_tab': ['lms'],
        'form': form,
        'back_url_resolved': redirect('lms:classroom_detail', code=classroom.code).url,
    })


@login_required
@require_POST
def classroom_archive_toggle(request, code):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_teacher(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên lớp mới được lưu trữ/khôi phục lớp.')
    classroom.is_archived = not classroom.is_archived
    classroom.save(update_fields=['is_archived', 'updated_at'])
    messages.success(request, f'Đã {"lưu trữ" if classroom.is_archived else "khôi phục"} lớp "{classroom.name}".')
    return redirect('lms:classroom_list')


@login_required
def blueprint_edit(request, course_id):
    bp = get_object_or_404(Course, pk=course_id, is_blueprint=True)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or (is_lms_teacher(request.user) and bp.owner_id == profile.id)):
        raise PermissionDenied('Bạn không có quyền sửa khóa học mẫu này.')
    if request.method == 'POST':
        form = CourseBlueprintForm(request.POST, instance=bp)
        if form.is_valid():
            form.save()
            messages.success(request, f'Đã cập nhật khóa học mẫu "{bp.title}".')
            return redirect('lms:blueprint_list')
    else:
        form = CourseBlueprintForm(instance=bp)
    return render(request, 'lms/blueprint_form.html', {
        'title': f'Sửa khóa mẫu: {bp.title}',
        'nav_tab': ['lms'],
        'form': form,
        'is_edit': True,
    })


@login_required
@require_GET
def classroom_reveal_join_code(request, code):
    """Staff-only on-demand endpoint to reveal a classroom's sensitive join_code (prevents projector/DOM leaks)."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Chỉ giáo viên/trợ giảng lớp mới được xem mã tham gia lớp.'}, status=403)
    resp = JsonResponse({
        'ok': True,
        'join_code': classroom.join_code,
        'enabled': classroom.join_code_enabled,
    })
    resp['Cache-Control'] = 'no-store, private'
    return resp


@login_required
@require_POST
def blueprint_archive_toggle(request, course_id):
    bp = get_object_or_404(Course, pk=course_id, is_blueprint=True)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or (is_lms_teacher(request.user) and bp.owner_id == profile.id)):
        raise PermissionDenied('Bạn không có quyền lưu trữ khóa học mẫu này.')
    bp.is_archived = not bp.is_archived
    bp.save(update_fields=['is_archived', 'updated_at'])
    messages.success(request, f'Đã {"lưu trữ" if bp.is_archived else "khôi phục"} khóa mẫu "{bp.title}".')
    return redirect('lms:blueprint_list')
