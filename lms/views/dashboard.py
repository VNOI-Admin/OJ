"""Role-aware LMS Dashboard (Student progress/deadlines + Teacher management/alerts)."""

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from lms.models import AntiCheatLog, ClassEnrollment, Classroom, CourseItem, GradeEntry
from lms.permissions import (
    get_profile,
    is_lms_admin,
    is_lms_teacher,
    visible_blueprints_queryset,
    visible_resources_queryset,
)


@login_required
def dashboard_view(request):
    profile = get_profile(request.user)
    teacher_mode = is_lms_teacher(request.user)
    now = timezone.now()

    # Student classrooms
    student_enrollments = (
        ClassEnrollment.objects.filter(
            profile=profile, role='student', status='active', classroom__is_archived=False,
        )
        .select_related('classroom', 'classroom__course', 'classroom__course__subject')
        .order_by('-classroom__created_at')
    )
    student_classrooms = [e.classroom for e in student_enrollments]
    student_course_ids = [c.course_id for c in student_classrooms]

    # Upcoming deadlines for student
    upcoming_items = []
    if student_course_ids:
        raw_items = (
            CourseItem.objects.filter(
                module__course_id__in=student_course_ids,
                module__is_visible=True,
                is_visible=True,
                due_at__isnull=False,
            )
            .select_related('module__course__classroom', 'resource')
            .order_by('due_at')[:12]
        )
        grade_map = {
            g.course_item_id: g
            for g in GradeEntry.objects.filter(
                profile=profile, course_item_id__in=[i.id for i in raw_items],
            )
        }
        for item in raw_items:
            if not item.is_profile_targeted(profile):
                continue
            g = grade_map.get(item.id)
            upcoming_items.append({
                'item': item,
                'classroom': item.module.course.classroom,
                'grade': g,
                'is_overdue': bool(item.due_at and item.due_at < now and (not g or g.status in ('not_started', 'in_progress'))),
            })

    # Teacher classrooms & quick alerts
    teaching_classrooms = []
    recent_alerts = []
    blueprint_count = 0
    library_count = 0
    if teacher_mode:
        if request.user.is_superuser:
            teaching_qs = Classroom.objects.filter(is_archived=False)
        else:
            teaching_qs = Classroom.objects.filter(
                Q(created_by=profile)
                | Q(enrollments__profile=profile, enrollments__role__in=('teacher', 'ta'), enrollments__status='active'),
                is_archived=False,
            ).distinct()
        teaching_classrooms = list(
            teaching_qs.select_related('course', 'course__subject', 'department')
            .annotate(
                student_count=Count(
                    'enrollments',
                    filter=Q(enrollments__role='student', enrollments__status='active'),
                    distinct=True,
                )
            )
            .order_by('-created_at')[:20]
        )
        blueprint_count = visible_blueprints_queryset(request.user).count()
        library_count = visible_resources_queryset(request.user).filter(is_archived=False).count()

    return render(request, 'lms/dashboard.html', {
        'title': 'Hệ thống học tập CSOJ LMS',
        'nav_tab': ['lms'],
        'is_teacher': teacher_mode,
        'is_lms_admin': is_lms_admin(request.user),
        'student_classrooms': student_classrooms,
        'upcoming_items': upcoming_items,
        'teaching_classrooms': teaching_classrooms,
        'recent_alerts': recent_alerts,
        'blueprint_count': blueprint_count,
        'library_count': library_count,
    })
