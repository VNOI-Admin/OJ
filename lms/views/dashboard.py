"""Role-aware Executive LMS Dashboard (Analytics, Charts, Student Progress & Teacher Workspace)."""

from datetime import timedelta
from decimal import Decimal
import json

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    CourseItem,
    GradeEntry,
    OpenAccessShare,
    OpenSubmission,
    QuizSubmission,
)
from lms.permissions import (
    get_profile,
    is_lms_admin,
    is_lms_teacher,
    visible_blueprints_queryset,
    visible_questions_queryset,
    visible_quizzes_queryset,
    visible_resources_queryset,
)
from lms.templatetags.lms_tags import VN_TZ, to_vn_datetime
from lms.views.classroom import enrich_classrooms_with_teachers, get_teacher_filter_choices


_WEEKDAY_VN = {
    0: 'Thứ Hai',
    1: 'Thứ Ba',
    2: 'Thứ Tư',
    3: 'Thứ Năm',
    4: 'Thứ Sáu',
    5: 'Thứ Bảy',
    6: 'Chủ Nhật',
}

_RESOURCE_GROUP_META = [
    ('quiz', 'Đề kiểm tra CT 2018', '#4f46e5', {'quiz'}),
    ('html_ai', 'HTML+JS AI & Bài giảng', '#0ea5e9', {'html_ai', 'interactive_lesson'}),
    ('doc_pdf', 'Tài liệu PDF / PPTX', '#10b981', {'doc_pdf', 'embed_url'}),
    ('coding', 'Lập trình & Dự án Web', '#8b5cf6', {'vnoj_problem', 'vnoj_contest', 'code_exercise', 'web_project'}),
    ('english', 'Tiếng Anh (Nghe / Nói)', '#f59e0b', {'english_speaking', 'english_listening'}),
    ('assignment', 'Bài tập nộp tệp', '#64748b', {'assignment'}),
]


def _vn_greeting(now_vn):
    hour = now_vn.hour
    if hour < 12:
        return 'Chào buổi sáng'
    if hour < 18:
        return 'Chào buổi chiều'
    return 'Chào buổi tối'


def _normalize_to_10(score, max_score):
    if score is None:
        return None
    try:
        sc = float(score)
        mx = float(max_score or 10)
        if mx <= 0:
            return None
        val = (sc / mx) * 10.0
        return max(0.0, min(10.0, val))
    except (TypeError, ValueError):
        return None


def _build_score_bands(scores_10):
    tot = kha = dat = chuadat = 0
    for s in scores_10:
        if s >= 8.0:
            tot += 1
        elif s >= 6.5:
            kha += 1
        elif s >= 5.0:
            dat += 1
        else:
            chuadat += 1
    total = len(scores_10) or 1
    return [
        {'key': 'tot', 'label': 'Tốt (8–10)', 'short': 'Tốt', 'count': tot, 'pct': round(tot * 100 / total, 1) if scores_10 else 0, 'color': '#10b981'},
        {'key': 'kha', 'label': 'Khá (6.5–<8)', 'short': 'Khá', 'count': kha, 'pct': round(kha * 100 / total, 1) if scores_10 else 0, 'color': '#3b82f6'},
        {'key': 'dat', 'label': 'Đạt (5–<6.5)', 'short': 'Đạt', 'count': dat, 'pct': round(dat * 100 / total, 1) if scores_10 else 0, 'color': '#f59e0b'},
        {'key': 'chuadat', 'label': 'Chưa đạt (<5)', 'short': 'Chưa đạt', 'count': chuadat, 'pct': round(chuadat * 100 / total, 1) if scores_10 else 0, 'color': '#f43f5e'},
    ]


@login_required
def dashboard_view(request):
    profile = get_profile(request.user)
    teacher_mode = is_lms_teacher(request.user)
    admin_mode = is_lms_admin(request.user)
    now = timezone.now()
    now_vn = to_vn_datetime(now)
    today_vn = now_vn.date()

    greeting_text = _vn_greeting(now_vn)
    date_label_vn = f'{_WEEKDAY_VN[today_vn.weekday()]}, ngày {today_vn.strftime("%d/%m/%Y")}'

    # ------------------------------------------------------------------
    # 1. Student Classrooms, Deadlines & Personal Progress Analytics
    # ------------------------------------------------------------------
    selected_teacher_id = (request.GET.get('teacher') or '').strip()
    student_enrollments = (
        ClassEnrollment.objects.filter(
            profile=profile, role='student', status='active', classroom__is_archived=False,
        )
        .select_related('classroom', 'classroom__course', 'classroom__course__subject', 'classroom__organization', 'classroom__created_by__user')
        .order_by('-classroom__created_at')
    )
    all_student_classrooms = [e.classroom for e in student_enrollments]
    student_cls_base_qs = Classroom.objects.filter(id__in=[c.id for c in all_student_classrooms])
    student_teacher_choices = get_teacher_filter_choices(student_cls_base_qs)
    if selected_teacher_id.isdigit() and not teacher_mode:
        tid_s = int(selected_teacher_id)
        allowed_stu_ids = set(
            student_cls_base_qs.filter(
                Q(created_by_id=tid_s)
                | Q(enrollments__profile_id=tid_s, enrollments__role='teacher', enrollments__status='active')
            ).values_list('id', flat=True)
        )
        student_classrooms = [c for c in all_student_classrooms if c.id in allowed_stu_ids]
    else:
        student_classrooms = all_student_classrooms
    enrich_classrooms_with_teachers(student_classrooms)
    student_course_ids = [c.course_id for c in all_student_classrooms]

    upcoming_items = []
    student_analytics = None
    student_chart_json = '{}'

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

    if not teacher_mode and profile:
        total_assigned = CourseItem.objects.filter(
            module__course_id__in=student_course_ids,
            module__is_visible=True,
            is_visible=True,
        ).count() if student_course_ids else 0
        my_grades = list(
            GradeEntry.objects.filter(
                profile=profile,
                classroom_id__in=[c.id for c in student_classrooms],
            ).select_related('course_item')
        ) if student_classrooms else []
        completed_cnt = sum(1 for g in my_grades if g.status in ('submitted', 'graded'))
        pub_scores_10 = []
        for g in my_grades:
            if g.status == 'graded' and g.final_score is not None and g.course_item.scores_published:
                s10 = _normalize_to_10(g.final_score, g.course_item.max_score)
                if s10 is not None:
                    pub_scores_10.append(s10)
        completion_pct = round((completed_cnt / total_assigned) * 100) if total_assigned > 0 else 0
        avg_stu_score = round(sum(pub_scores_10) / len(pub_scores_10), 2) if pub_scores_10 else None

        # 7-day personal activity sparkline (Asia/Ho_Chi_Minh)
        days_7 = [today_vn - timedelta(days=i) for i in range(6, -1, -1)]
        day_counts_7 = {d: 0 for d in days_7}
        since_7 = now - timedelta(days=7)
        for dt_val in Attempt.objects.filter(
            profile=profile, started_at__gte=since_7,
        ).values_list('started_at', flat=True):
            d_vn = to_vn_datetime(dt_val).date()
            if d_vn in day_counts_7:
                day_counts_7[d_vn] += 1

        student_analytics = {
            'class_count': len(student_classrooms),
            'completed_count': completed_cnt,
            'total_assigned': total_assigned,
            'completion_pct': completion_pct,
            'avg_score': avg_stu_score,
            'upcoming_count': len(upcoming_items),
        }
        student_chart_json = json.dumps({
            'activity_7d': {
                'labels': [d.strftime('%d/%m') for d in days_7],
                'values': [day_counts_7[d] for d in days_7],
            },
            'completion_pct': completion_pct,
        }, ensure_ascii=False)

    # ------------------------------------------------------------------
    # 2. Teacher / Admin Executive Analytics & Charts
    # ------------------------------------------------------------------
    teaching_classrooms = []
    teacher_filter_choices = []
    blueprint_count = 0
    library_count = 0
    teacher_kpis = None
    teacher_charts_json = '{}'

    if teacher_mode:
        if request.user.is_superuser:
            teaching_base_qs = Classroom.objects.filter(is_archived=False)
            shares_qs = OpenAccessShare.objects.all()
        else:
            teaching_base_qs = Classroom.objects.filter(
                Q(created_by=profile)
                | Q(enrollments__profile=profile, enrollments__role__in=('teacher', 'ta'), enrollments__status='active'),
                is_archived=False,
            ).distinct()
            shares_qs = OpenAccessShare.objects.filter(owner=profile)

        teacher_filter_choices = get_teacher_filter_choices(teaching_base_qs)
        teaching_qs = teaching_base_qs
        if selected_teacher_id.isdigit():
            tid_t = int(selected_teacher_id)
            teaching_qs = teaching_qs.filter(
                Q(created_by_id=tid_t)
                | Q(enrollments__profile_id=tid_t, enrollments__role='teacher', enrollments__status='active')
            ).distinct()

        teaching_classrooms = enrich_classrooms_with_teachers(
            teaching_qs.select_related('course', 'course__subject', 'department', 'organization', 'created_by__user')
            .annotate(
                student_count=Count(
                    'enrollments',
                    filter=Q(enrollments__role='student', enrollments__status='active'),
                    distinct=True,
                )
            )
            .order_by('-created_at')[:24]
        )
        all_class_ids = list(teaching_qs.values_list('id', flat=True))
        all_course_ids = list(teaching_qs.values_list('course_id', flat=True))
        all_share_ids = list(shares_qs.values_list('id', flat=True))

        blueprint_count = visible_blueprints_queryset(request.user).count()
        resources_qs = visible_resources_queryset(request.user).filter(is_archived=False)
        library_count = resources_qs.count()
        question_count = visible_questions_queryset(request.user).filter(is_archived=False).count()
        quiz_count = visible_quizzes_queryset(request.user).count()

        unique_students = (
            ClassEnrollment.objects.filter(
                classroom_id__in=all_class_ids, role='student', status='active',
            ).values('profile_id').distinct().count()
            if all_class_ids else 0
        )
        active_qr_count = shares_qs.filter(is_active=True).count()

        # Pending manual grading count (Quiz essay + submitted assignments + Open QR pending)
        pending_quiz_manual = (
            QuizSubmission.objects.filter(
                needs_manual_grading=True,
                attempt__course_item__module__course_id__in=all_course_ids,
            ).count()
            if all_course_ids else 0
        )
        pending_assign_manual = (
            Attempt.objects.filter(
                course_item__module__course_id__in=all_course_ids,
                status='submitted',
                course_item__resource__handler_code__in=('assignment', 'web_project', 'english_speaking', 'code_exercise'),
            ).count()
            if all_course_ids else 0
        )
        pending_open_manual = (
            OpenSubmission.objects.filter(
                share_id__in=all_share_ids,
                needs_manual_grading=True,
                status='submitted',
            ).count()
            if all_share_ids else 0
        )
        pending_grading_count = pending_quiz_manual + pending_assign_manual + pending_open_manual

        # Chart 1: 14-Day Activity Trend (Classroom Attempts vs Open QR Submissions) in Asia/Ho_Chi_Minh
        days_14 = [today_vn - timedelta(days=i) for i in range(13, -1, -1)]
        cls_day_map = {d: 0 for d in days_14}
        qr_day_map = {d: 0 for d in days_14}
        since_14 = now - timedelta(days=14)

        if all_course_ids:
            for dt_val in Attempt.objects.filter(
                course_item__module__course_id__in=all_course_ids,
                started_at__gte=since_14,
            ).values_list('started_at', flat=True):
                d_vn = to_vn_datetime(dt_val).date()
                if d_vn in cls_day_map:
                    cls_day_map[d_vn] += 1

        if all_share_ids:
            for dt_val in OpenSubmission.objects.filter(
                share_id__in=all_share_ids,
                started_at__gte=since_14,
            ).values_list('started_at', flat=True):
                d_vn = to_vn_datetime(dt_val).date()
                if d_vn in qr_day_map:
                    qr_day_map[d_vn] += 1

        recent_submissions_14d = sum(cls_day_map.values()) + sum(qr_day_map.values())

        # Chart 2: TT 22 Score Distribution (Normalized to 10-point scale from Classroom GradeEntries + OpenSubmissions)
        scores_10 = []
        class_score_buckets = {}
        if all_class_ids:
            for cid, norm_sc, ov_sc, mx_sc in GradeEntry.objects.filter(
                classroom_id__in=all_class_ids,
                status='graded',
            ).values_list('classroom_id', 'normalized_score', 'override_score', 'course_item__max_score'):
                raw_s = ov_sc if ov_sc is not None else norm_sc
                s10 = _normalize_to_10(raw_s, mx_sc)
                if s10 is not None:
                    scores_10.append(s10)
                    class_score_buckets.setdefault(cid, []).append(s10)

        if all_share_ids:
            for sc, mx in OpenSubmission.objects.filter(
                share_id__in=all_share_ids,
                status__in=('graded', 'expired'),
                score__isnull=False,
            ).values_list('score', 'max_score'):
                s10 = _normalize_to_10(sc, mx)
                if s10 is not None:
                    scores_10.append(s10)

        avg_score_10 = round(sum(scores_10) / len(scores_10), 2) if scores_10 else None
        score_bands = _build_score_bands(scores_10)

        # Chart 3: Resource Library Composition (Donut Chart)
        raw_res_counts = dict(
            resources_qs.values('handler_code').annotate(c=Count('id')).values_list('handler_code', 'c')
        )
        resource_mix = []
        used_codes = set()
        for key, label, color, codes in _RESOURCE_GROUP_META:
            cnt = sum(raw_res_counts.get(hc, 0) for hc in codes)
            used_codes |= codes
            if cnt > 0:
                resource_mix.append({'key': key, 'label': label, 'count': cnt, 'color': color})
        other_cnt = sum(c for hc, c in raw_res_counts.items() if hc not in used_codes)
        if other_cnt > 0:
            resource_mix.append({'key': 'other', 'label': 'Khác', 'count': other_cnt, 'color': '#94a3b8'})

        # Chart 4: Top Classrooms Engagement (Students & Graded/Submitted Activity)
        cls_att_counts = dict(
            Attempt.objects.filter(
                course_item__module__course_id__in=all_course_ids,
            ).exclude(status='in_progress')
            .values('course_item__module__course_id')
            .annotate(c=Count('id'))
            .values_list('course_item__module__course_id', 'c')
        ) if all_course_ids else {}

        class_stats = []
        for cls in teaching_classrooms[:8]:
            sc_list = class_score_buckets.get(cls.id, [])
            class_stats.append({
                'name': cls.name,
                'code': cls.code,
                'subject': cls.course.subject.name if cls.course.subject_id else 'Chung',
                'students': int(cls.student_count or 0),
                'submissions': int(cls_att_counts.get(cls.course_id, 0)),
                'avg_score': round(sum(sc_list) / len(sc_list), 2) if sc_list else None,
            })

        teacher_kpis = {
            'classroom_count': len(all_class_ids),
            'unique_students': unique_students,
            'library_count': library_count,
            'blueprint_count': blueprint_count,
            'question_count': question_count,
            'quiz_count': quiz_count,
            'recent_submissions_14d': recent_submissions_14d,
            'avg_score_10': avg_score_10,
            'graded_total': len(scores_10),
            'pending_grading_count': pending_grading_count,
            'active_qr_count': active_qr_count,
        }
        teacher_charts_json = json.dumps({
            'activity_14d': {
                'labels': [d.strftime('%d/%m') for d in days_14],
                'classroom': [cls_day_map[d] for d in days_14],
                'open_qr': [qr_day_map[d] for d in days_14],
            },
            'score_bands': score_bands,
            'score_total': len(scores_10),
            'resource_mix': resource_mix,
            'resource_total': library_count,
            'class_stats': class_stats,
        }, ensure_ascii=False)

    return render(request, 'lms/dashboard.html', {
        'title': 'Hệ thống học tập CSOJ LMS',
        'nav_tab': ['lms'],
        'is_teacher': teacher_mode,
        'is_lms_admin': admin_mode,
        'greeting_text': greeting_text,
        'date_label_vn': date_label_vn,
        'student_classrooms': student_classrooms,
        'upcoming_items': upcoming_items,
        'student_analytics': student_analytics,
        'student_chart_json': student_chart_json,
        'teaching_classrooms': teaching_classrooms,
        'teacher_filter_choices': teacher_filter_choices if teacher_mode else student_teacher_choices,
        'selected_teacher_id': selected_teacher_id,
        'blueprint_count': blueprint_count,
        'library_count': library_count,
        'teacher_kpis': teacher_kpis,
        'teacher_charts_json': teacher_charts_json,
    })
