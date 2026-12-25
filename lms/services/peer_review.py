"""Anonymous Peer Assessment engine: derangement assignment, Rubric scoring, Outlier detection & weighted grading."""

from decimal import Decimal, ROUND_HALF_UP
import random

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from lms.models import (
    Attempt,
    GradeEntry,
    PeerReviewAssignment,
    PeerReviewConfig,
    PeerReviewScore,
)
from lms.services.notifications import notify_profiles


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _latest_submitted_attempts_by_student(course_item):
    """Return list of latest submitted/graded Attempt per enrolled student for `course_item`."""
    classroom = course_item.classroom
    if not classroom:
        return []
    student_ids = set(
        classroom.enrollments.filter(role='student', status='active').values_list('profile_id', flat=True)
    )
    attempts = (
        Attempt.objects.filter(
            course_item=course_item,
            profile_id__in=student_ids,
            status__in=('submitted', 'graded'),
        )
        .select_related('profile__user')
        .order_by('profile_id', '-attempt_number', '-id')
    )
    seen = set()
    latest = []
    for att in attempts:
        if att.profile_id not in seen:
            seen.add(att.profile_id)
            latest.append(att)
    return latest


@transaction.atomic
def assign_peer_reviews(course_item):
    """Randomly assign anonymous peer reviewers among submitted students (strictly zero self-review)."""
    cfg, _ = PeerReviewConfig.objects.get_or_create(course_item=course_item)
    if not cfg.is_enabled:
        raise ValidationError('Chế độ đánh giá chéo chưa được bật cho bài tập này.')

    submissions = _latest_submitted_attempts_by_student(course_item)
    n = len(submissions)
    if n < 2:
        raise ValidationError('Cần tối thiểu 2 học sinh đã nộp bài để phân công đánh giá chéo.')

    k = min(max(1, int(cfg.reviews_per_student or 1)), n - 1)
    random.shuffle(submissions)

    created_count = 0
    notified_profiles = []
    rubric_max = cfg.rubric.total_max_points() if cfg.rubric_id else course_item.max_score
    if not rubric_max or rubric_max <= 0:
        rubric_max = course_item.max_score

    # Build teammate lookup for Group Tasks so NO member is ever assigned to review their own group's submission
    from lms.models import CourseItemGroupMember
    group_member_map = {}
    for gid, pid in CourseItemGroupMember.objects.filter(course_item=course_item).values_list('group_id', 'profile_id'):
        group_member_map.setdefault(gid, set()).add(pid)

    for idx, sub_att in enumerate(submissions):
        label = f'Bài ẩn danh #{idx + 1:02d}'
        own_team_pids = group_member_map.get(sub_att.task_group_id, set()) if sub_att.task_group_id else set()
        assigned_for_this = 0
        for offset in range(1, n):
            if assigned_for_this >= k:
                break
            reviewer_profile = submissions[(idx + offset) % n].profile
            if reviewer_profile.id == sub_att.profile_id or reviewer_profile.id in own_team_pids:
                continue
            obj, created = PeerReviewAssignment.objects.get_or_create(
                submission_attempt=sub_att,
                reviewer=reviewer_profile,
                defaults={
                    'course_item': course_item,
                    'status': 'assigned',
                    'anonymous_label': label,
                    'max_score': _q2(rubric_max),
                },
            )
            assigned_for_this += 1
            if created:
                created_count += 1
                notified_profiles.append(reviewer_profile)

    cfg.is_assigned = True
    cfg.assigned_at = timezone.now()
    cfg.save(update_fields=['is_assigned', 'assigned_at'])

    if notified_profiles:
        unique_profs = list({p.id: p for p in notified_profiles}.values())
        notify_profiles(
            unique_profs,
            title=f'Phân công đánh giá chéo: {course_item.display_title}',
            body=f'Bạn được phân công chấm chéo {k} bài ẩn danh trong lớp {course_item.classroom.name}.',
            url=reverse('lms:peer_review_inbox'),
        )

    return {'assigned_created': created_count, 'participants': n, 'reviews_per_student': k}


@transaction.atomic
def reassign_peer_review(assignment, new_reviewer_profile):
    """Reassign a pending peer review to another active student (blocking self-review & duplicates)."""
    if new_reviewer_profile.id == assignment.submission_attempt.profile_id:
        raise ValidationError('Không thể phân công học sinh tự chấm bài của chính mình.')
    if assignment.status == 'completed':
        raise ValidationError('Không thể chuyển người chấm cho bài đã hoàn thành đánh giá.')
    if PeerReviewAssignment.objects.filter(
        submission_attempt=assignment.submission_attempt,
        reviewer=new_reviewer_profile,
    ).exclude(pk=assignment.pk).exists():
        raise ValidationError('Học sinh này đã được phân công chấm bài nộp này rồi.')

    assignment.reviewer = new_reviewer_profile
    assignment.status = 'assigned'
    assignment.save(update_fields=['reviewer', 'status'])
    return assignment


@transaction.atomic
def submit_peer_review(assignment, criterion_scores_map, overall_comment='', direct_score=None):
    """Validate & save peer review scores (Rubric criteria or direct score) and recompute GradeEntry."""
    cfg = PeerReviewConfig.objects.filter(course_item=assignment.course_item).select_related('rubric').first()
    criteria = list(cfg.rubric.criteria.all()) if (cfg and cfg.rubric_id) else []

    if criteria:
        from lms.services.rubric_matrix import resolve_level_score

        total = Decimal('0.00')
        max_total = Decimal('0.00')
        for crit in criteria:
            level_key = (criterion_scores_map.get(f'level_{crit.id}') or '').strip()
            raw_val = criterion_scores_map.get(str(crit.id))
            resolved_pts, resolved_label = resolve_level_score(crit, level_key) if level_key else (None, None)

            if resolved_pts is not None:
                sc = resolved_pts
            elif raw_val not in (None, ''):
                sc = _q2(Decimal(str(raw_val)))
            else:
                raise ValidationError(f'Vui lòng chọn mức độ đánh giá cho tiêu chí "{crit.title}".')

            if sc < 0 or sc > crit.max_points:
                raise ValidationError(f'Điểm tiêu chí "{crit.title}" phải nằm trong [0, {crit.max_points}].')
            cmt = str(criterion_scores_map.get(f'comment_{crit.id}', '')).strip()[:500]
            if resolved_label and not cmt:
                cmt = f'Mức: {resolved_label}'
            PeerReviewScore.objects.update_or_create(
                assignment=assignment,
                criterion=crit,
                defaults={'score': sc, 'comment': cmt},
            )
            total += sc
            max_total += crit.max_points
    else:
        if direct_score in (None, ''):
            raise ValidationError('Vui lòng nhập điểm đánh giá.')
        max_total = assignment.course_item.max_score
        total = _q2(Decimal(str(direct_score)))
        if total < 0 or total > max_total:
            raise ValidationError(f'Điểm phải nằm trong [0, {max_total}].')

    assignment.total_score = _q2(total)
    assignment.max_score = _q2(max_total)
    assignment.overall_comment = (overall_comment or '').strip()
    assignment.status = 'completed'
    assignment.completed_at = timezone.now()
    assignment.save()

    recompute_peer_grade(assignment.submission_attempt)
    return assignment


def recompute_peer_grade(attempt):
    """Combine peer review average + teacher score using configured weights and detect outliers."""
    course_item = attempt.course_item
    classroom = course_item.classroom
    if not classroom:
        return None
    cfg = PeerReviewConfig.objects.filter(course_item=course_item).first()
    if not cfg or not cfg.is_enabled:
        return None

    completed = list(
        PeerReviewAssignment.objects.filter(
            submission_attempt=attempt, status='completed', total_score__isnull=False,
        )
    )

    peer_pcts = []
    for r in completed:
        ms = r.max_score if (r.max_score and r.max_score > 0) else course_item.max_score
        pct = (r.total_score / ms) * Decimal('100') if ms > 0 else Decimal('0')
        peer_pcts.append(pct)

    peer_avg_norm = None
    outlier_flag = False
    spread_pct = Decimal('0.00')
    if peer_pcts:
        avg_pct = sum(peer_pcts) / Decimal(len(peer_pcts))
        peer_avg_norm = _q2((avg_pct / Decimal('100')) * course_item.max_score)
        if len(peer_pcts) >= 2:
            spread_pct = _q2(max(peer_pcts) - min(peer_pcts))
            if spread_pct >= cfg.outlier_threshold_pct:
                outlier_flag = True

    teacher_norm = None
    if attempt.score is not None:
        att_max = attempt.max_score if (attempt.max_score and attempt.max_score > 0) else course_item.max_score
        teacher_norm = _q2((attempt.score / att_max) * course_item.max_score) if att_max > 0 else Decimal('0.00')

    p_w = cfg.peer_weight_pct or Decimal('0')
    t_w = cfg.teacher_weight_pct or Decimal('0')
    total_w = p_w + t_w

    if peer_avg_norm is not None and teacher_norm is not None and total_w > 0:
        combined = _q2((peer_avg_norm * p_w + teacher_norm * t_w) / total_w)
        status = 'graded'
    elif teacher_norm is not None:
        combined = teacher_norm
        status = 'graded'
    elif peer_avg_norm is not None:
        combined = peer_avg_norm
        status = 'graded' if t_w == 0 else 'submitted'
    else:
        return None

    entry, _ = GradeEntry.objects.update_or_create(
        course_item=course_item,
        profile=attempt.profile,
        defaults={
            'classroom': classroom,
            'source_type': f'{course_item.resource.handler_code}+peer',
            'raw_score': combined,
            'max_score': course_item.max_score,
            'normalized_score': combined,
            'status': status,
            'is_late': attempt.is_late,
            'completed_at': attempt.submitted_at or timezone.now(),
            'synced_at': timezone.now(),
            'detail': {
                'attempt_id': attempt.id,
                'peer_review_count': len(completed),
                'peer_avg_score': str(peer_avg_norm) if peer_avg_norm is not None else None,
                'teacher_score': str(teacher_norm) if teacher_norm is not None else None,
                'peer_weight_pct': str(p_w),
                'teacher_weight_pct': str(t_w),
                'outlier_flag': outlier_flag,
                'peer_spread_pct': str(spread_pct),
            },
        },
    )
    return entry
