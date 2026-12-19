"""Centralized RBAC helpers for CSOJ LMS (two-tier: global capability + contextual role)."""

from django.conf import settings
from django.db.models import Q


def get_profile(user):
    if not user or not user.is_authenticated:
        return None
    return getattr(user, 'profile', None)


def is_lms_teacher(user):
    """Global teacher capability: can create courses, classrooms, and library resources."""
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
        from lms.models import DepartmentMembership
        if DepartmentMembership.objects.filter(profile=profile).exists():
            return True
    return False


def is_lms_admin(user):
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or user.has_perm('lms.manage_department')


def get_user_department_ids(user):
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
    """Only owner, superuser, or head of a shared department may edit / publish new version."""
    if not user or not user.is_authenticated:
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
    """Admin or any Department Head can manage official School/Department topics & tags."""
    if is_lms_admin(user):
        return True
    profile = get_profile(user)
    if not profile:
        return False
    from lms.models import DepartmentMembership
    return DepartmentMembership.objects.filter(profile=profile, role='head').exists()


def visible_questions_queryset(user):
    """Return Question Bank items visible to a teacher/staff user (never exposed to students)."""
    from lms.models import Question
    if not is_lms_teacher(user):
        return Question.objects.none()
    if user.is_superuser:
        return Question.objects.all()
    profile = get_profile(user)
    if not profile:
        return Question.objects.none()
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return Question.objects.filter(q).distinct()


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
