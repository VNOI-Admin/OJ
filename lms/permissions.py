"""Centralized RBAC helpers for CSOJ LMS (two-tier: global capability + contextual role)."""

from django.conf import settings
from django.db.models import Q


def get_profile(user):
    if not user or not user.is_authenticated:
        return None
    return getattr(user, 'profile', None)


def apply_no_store_headers(response):
    """Enforce strict no-store headers so browser Back/BFCache can never resurrect submitted exam content."""
    if response is not None:
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0, private'
        response['Pragma'] = 'no-cache'
        response['Expires'] = '0'
        vary = response.get('Vary', '')
        if 'Cookie' not in vary:
            response['Vary'] = f'{vary}, Cookie'.strip(', ') if vary else 'Cookie'
    return response


def is_lms_teacher(user):
    """Global teacher capability: strictly requires explicit teacher/staff/admin authority.

    NOTE: DepartmentMembership alone does NOT grant teacher privileges, preventing privilege
    escalation if a student account is accidentally linked to a department.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    if user.has_perm('lms.create_course') or user.has_perm('lms.manage_library'):
        return True
    profile = get_profile(user)
    if profile:
        allowed_ranks = getattr(settings, 'LMS_TEACHER_DISPLAY_RANKS', ('teacher', 'staff', 'admin'))
        if profile.display_rank in allowed_ranks:
            return True
    return False


def is_lms_admin(user):
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or user.has_perm('lms.manage_department')


def get_user_department_ids(user):
    if not is_lms_teacher(user):
        return set()
    profile = get_profile(user)
    if not profile:
        return set()
    from lms.models import DepartmentMembership
    return set(
        DepartmentMembership.objects.filter(profile=profile).values_list('department_id', flat=True)
    )


def is_department_head(user, department):
    if is_lms_admin(user):
        return True
    if not is_lms_teacher(user):
        return False
    profile = get_profile(user)
    if not profile:
        return False
    from lms.models import DepartmentMembership
    return DepartmentMembership.objects.filter(
        department=department, profile=profile, role='head',
    ).exists()


def get_class_enrollment(user, classroom):
    profile = get_profile(user)
    if not profile or not classroom:
        return None
    from lms.models import ClassEnrollment
    return ClassEnrollment.objects.filter(
        classroom=classroom, profile=profile, status='active',
    ).first()


def is_class_teacher(user, classroom):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = get_profile(user)
    if not profile:
        return False
    if classroom.created_by_id == profile.id:
        return True
    enrollment = get_class_enrollment(user, classroom)
    return bool(enrollment and enrollment.role == 'teacher')


def is_class_staff(user, classroom):
    """Teacher or TA of the classroom (or superuser)."""
    if is_class_teacher(user, classroom):
        return True
    enrollment = get_class_enrollment(user, classroom)
    return bool(enrollment and enrollment.role in ('teacher', 'ta'))


def is_class_member(user, classroom):
    if is_class_staff(user, classroom):
        return True
    enrollment = get_class_enrollment(user, classroom)
    return enrollment is not None


def visible_resources_queryset(user):
    """Return Resources visible in the Library to a teacher/staff user (never exposed to students)."""
    from lms.models import Resource
    if not is_lms_teacher(user):
        return Resource.objects.none()
    if user.is_superuser:
        return Resource.objects.all()
    profile = get_profile(user)
    if not profile:
        return Resource.objects.none()

    dept_ids = get_user_department_ids(user)
    org_ids = set(profile.organizations.values_list('id', flat=True))

    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    if org_ids:
        q |= Q(share_scope='school', organization_id__in=org_ids)
    return Resource.objects.filter(q).distinct()


def can_view_resource(user, resource):
    """Library-level access check for teachers."""
    if not is_lms_teacher(user):
        return False
    if user.is_superuser:
        return True
    return visible_resources_queryset(user).filter(pk=resource.pk).exists()


def can_edit_resource(user, resource):
    """Only teacher owner, superuser, or head of a shared department may edit / publish new version."""
    if not is_lms_teacher(user):
        return False
    if user.is_superuser:
        return True
    profile = get_profile(user)
    if not profile:
        return False
    if resource.owner_id == profile.id:
        return True
    if resource.share_scope == 'department':
        from lms.models import DepartmentMembership
        head_dept_ids = DepartmentMembership.objects.filter(
            profile=profile, role='head',
        ).values_list('department_id', flat=True)
        if resource.shared_departments.filter(id__in=head_dept_ids).exists():
            return True
    return False


def visible_blueprints_queryset(user):
    """Blueprint courses visible to a teacher for cloning into new classrooms."""
    from lms.models import Course
    if not is_lms_teacher(user):
        return Course.objects.none()
    qs = Course.objects.filter(is_blueprint=True, is_archived=False)
    if user.is_superuser:
        return qs
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return qs.filter(q).distinct()


def visible_topics_queryset(user, subject=None):
    """Return Topics visible to a teacher: Official (School/Dept) + Teacher's own Personal topics."""
    from lms.models import Topic
    if not is_lms_teacher(user):
        return Topic.objects.none()
    qs = Topic.objects.select_related('subject', 'parent', 'department', 'owner__user')
    if subject is not None:
        qs = qs.filter(subject=subject)
    if user.is_superuser:
        return qs
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    q = Q(scope='official', department__isnull=True) | Q(scope='personal', owner=profile)
    if dept_ids:
        q |= Q(scope='official', department_id__in=dept_ids)
    return qs.filter(q).distinct()


def can_manage_official_catalog(user):
    """Admin or any teacher who is a Department Head can manage official School/Department topics & tags."""
    if is_lms_admin(user):
        return True
    if not is_lms_teacher(user):
        return False
    profile = get_profile(user)
    if not profile:
        return False
    from lms.models import DepartmentMembership
    return DepartmentMembership.objects.filter(profile=profile, role='head').exists()


def visible_questions_queryset(user, *, include_exam_only=False):
    """Return Question Bank items visible to a teacher/staff user (never exposed to students).

    By default only returns questions stored in the Question Bank (`in_question_bank=True`),
    so exam-only questions imported directly into a single Quiz never pollute the Question Bank
    or random CT 2018 matrix draws until the teacher explicitly promotes them.
    """
    from lms.models import Question
    if not is_lms_teacher(user):
        return Question.objects.none()
    base = Question.objects.all() if include_exam_only else Question.objects.filter(in_question_bank=True)
    if user.is_superuser:
        return base
    profile = get_profile(user)
    if not profile:
        return Question.objects.none()
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return base.filter(q).distinct()


def visible_quizzes_queryset(user):
    from lms.models import Quiz
    if not is_lms_teacher(user):
        return Quiz.objects.none()
    if user.is_superuser:
        return Quiz.objects.all()
    profile = get_profile(user)
    if not profile:
        return Quiz.objects.none()
    return Quiz.objects.filter(owner=profile)


def can_access_course_item(user, course_item):
    """Classroom-context access check (prevents cross-class IDOR)."""
    classroom = course_item.classroom
    if not classroom:
        # Blueprint item: only teachers who can view/edit the blueprint
        return is_lms_teacher(user) and (
            user.is_superuser or course_item.module.course.owner_id == getattr(get_profile(user), 'id', None)
        )
    if is_class_staff(user, classroom):
        return True
    enrollment = get_class_enrollment(user, classroom)
    if not enrollment or enrollment.role != 'student':
        return False
    if not course_item.is_visible or not course_item.module.is_visible:
        return False
    return course_item.is_profile_targeted(enrollment.profile)


def check_course_item_entry(user, course_item):
    """Strict unified entry gate: RBAC + open_at + Prerequisites for students.

    Returns (allowed: bool, reason: str, staff_view: bool).
    Raises PermissionDenied when user has no RBAC access to `course_item`.
    """
    from django.core.exceptions import PermissionDenied
    from django.utils import timezone
    from lms.services.prerequisites import check_item_unlocked

    if not can_access_course_item(user, course_item):
        raise PermissionDenied('Bạn không có quyền truy cập nội dung học tập này.')

    classroom = course_item.classroom
    profile = get_profile(user)
    staff_view = bool(classroom and is_class_staff(user, classroom)) or (
        classroom is None and user.is_authenticated and (
            user.is_superuser or course_item.module.course.owner_id == getattr(profile, 'id', None)
        )
    )
    if staff_view:
        return True, '', True

    now = timezone.now()
    if course_item.open_at and now < course_item.open_at:
        return False, 'Bài học này chưa đến thời điểm mở.', False
    unlocked, unmet = check_item_unlocked(profile, course_item)
    if not unlocked:
        reasons = ' '.join(u['reason'] for u in unmet)
        return False, f'Chưa đủ điều kiện mở khóa: {reasons}', False
    return True, '', False


def can_edit_topic(user, topic):
    """Centralized Topic edit/delete check shared by backend views and frontend templates."""
    if not is_lms_teacher(user):
        return False
    if user.is_superuser or is_lms_admin(user):
        return True
    profile = get_profile(user)
    if topic.scope == 'personal':
        return bool(profile and topic.owner_id == profile.id)
    if topic.department_id:
        return is_department_head(user, topic.department)
    return False


def can_manage_organization(user, organization):
    """Verify teacher is allowed to sync students from a CSOJ Organization."""
    if not user or not user.is_authenticated or not organization:
        return False
    if user.is_superuser or is_lms_admin(user):
        return True
    profile = get_profile(user)
    if not profile:
        return False
    return (
        organization.admins.filter(pk=profile.pk).exists()
        or profile.organizations.filter(pk=organization.pk).exists()
    )


def manageable_organizations_queryset(user):
    """Return CSOJ Organizations a teacher is permitted to sync from."""
    from judge.models import Organization
    if not user or not user.is_authenticated:
        return Organization.objects.none()
    if user.is_superuser or is_lms_admin(user):
        return Organization.objects.all().order_by('name')
    profile = get_profile(user)
    if not profile:
        return Organization.objects.none()
    return Organization.objects.filter(
        Q(admins=profile) | Q(id__in=profile.organizations.values_list('id', flat=True))
    ).distinct().order_by('name')
