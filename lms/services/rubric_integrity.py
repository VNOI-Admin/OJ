"""
Rubric Integrity, Auto-Lock & Reset Service.

Enforces strict assessment integrity whenever:
1. A Rubric that has already been used to grade attempts (manual score, rubric selections,
   AI Speaking evaluation, or completed peer reviews) is modified structurally (criteria/levels/points).
2. A teacher switches or removes the Rubric attached to a CourseItem (Speaking / Peer Review)
   or a Resource that already has graded/AI-evaluated attempts.

When confirmed through the mandatory multi-step safety gate, all affected attempts are reset
cleanly (scores cleared, AI speaking evaluation cleared so Run #1 re-recognizes from scratch,
rubric selections cleared, GradeEntry synced/cleared) with an audit trail.
"""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from lms.models import (
    Attempt,
    CourseItem,
    GradeEntry,
    PeerReviewAssignment,
    PeerReviewConfig,
    PeerReviewScore,
    Resource,
)


def is_rubric_reset_double_confirmed(request):
    """Server-side check for the mandatory 2-step confirmation gate."""
    return (
        request.POST.get('rubric_reset_ack') == '1'
        and request.POST.get('rubric_reset_confirm1') == '1'
        and request.POST.get('rubric_reset_confirm2') == '1'
    )


def _attempt_has_grading_data(attempt):
    """Return (is_graded_or_selected, has_ai_eval) for a single Attempt."""
    detail = attempt.result_detail or {}
    has_ai = isinstance(detail.get('ai_speaking_eval'), dict) and bool(detail['ai_speaking_eval'])
    has_rubric_sel = isinstance(detail.get('rubric_selections'), dict) and bool(detail['rubric_selections'])
    is_graded = (
        attempt.score is not None
        or attempt.status == 'graded'
        or has_rubric_sel
        or bool(detail.get('group_approved'))
    )
    return is_graded, has_ai


def get_course_items_using_rubric(rubric):
    """Return list of CourseItem objects currently resolving to `rubric`."""
    if not rubric or not getattr(rubric, 'pk', None):
        return []
    rid = rubric.pk

    # 1) CourseItems explicitly attached via PeerReviewConfig.rubric = rubric
    direct_item_ids = set(
        PeerReviewConfig.objects.filter(rubric_id=rid).values_list('course_item_id', flat=True)
    )

    # 2) CourseItems whose Resource.config['rubric_id'] == rid AND not overridden by a different PeerReviewConfig.rubric
    res_ids = []
    for r in Resource.objects.filter(
        handler_code__in=('english_speaking', 'web_project', 'assignment', 'code_exercise')
    ).only('id', 'config'):
        cfg = r.config or {}
        if cfg.get('rubric_id') is not None:
            try:
                if int(cfg.get('rubric_id')) == rid:
                    res_ids.append(r.id)
            except (TypeError, ValueError):
                pass

    fallback_item_ids = set()
    if res_ids:
        overridden_ids = set(
            PeerReviewConfig.objects.filter(
                course_item__resource_id__in=res_ids,
                rubric_id__isnull=False,
            ).exclude(rubric_id=rid).values_list('course_item_id', flat=True)
        )
        for cid in CourseItem.objects.filter(resource_id__in=res_ids).values_list('id', flat=True):
            if cid not in overridden_ids:
                fallback_item_ids.add(cid)

    all_ids = direct_item_ids | fallback_item_ids
    if not all_ids:
        return []
    return list(
        CourseItem.objects.filter(id__in=all_ids)
        .select_related('module__course__classroom', 'resource')
        .order_by('id')
    )


def get_course_items_impact(course_items):
    """Compute grading/AI/peer-review impact across a list of CourseItem objects."""
    item_ids = [ci.id for ci in course_items if ci and getattr(ci, 'id', None)]
    if not item_ids:
        return {
            'is_locked': False,
            'has_graded_data': False,
            'affected_item_ids': [],
            'affected_items_count': 0,
            'graded_attempts_count': 0,
            'ai_evaluated_count': 0,
            'peer_completed_count': 0,
            'total_affected_attempts': 0,
        }

    graded_cnt = 0
    ai_cnt = 0
    affected_att_ids = set()
    affected_ci_ids = set()

    for att in Attempt.objects.filter(course_item_id__in=item_ids).only(
        'id', 'course_item_id', 'score', 'status', 'result_detail'
    ):
        is_g, has_ai = _attempt_has_grading_data(att)
        if is_g:
            graded_cnt += 1
            affected_att_ids.add(att.id)
            affected_ci_ids.add(att.course_item_id)
        if has_ai:
            ai_cnt += 1
            affected_att_ids.add(att.id)
            affected_ci_ids.add(att.course_item_id)

    peer_qs = PeerReviewAssignment.objects.filter(course_item_id__in=item_ids, status='completed')
    peer_cnt = peer_qs.count()
    if peer_cnt:
        for cid in peer_qs.values_list('course_item_id', flat=True).distinct():
            affected_ci_ids.add(cid)

    has_data = bool(graded_cnt or ai_cnt or peer_cnt)
    return {
        'is_locked': has_data,
        'has_graded_data': has_data,
        'affected_item_ids': sorted(affected_ci_ids),
        'affected_items_count': len(affected_ci_ids) if affected_ci_ids else len(item_ids),
        'graded_attempts_count': graded_cnt,
        'ai_evaluated_count': ai_cnt,
        'peer_completed_count': peer_cnt,
        'total_affected_attempts': len(affected_att_ids),
    }


def get_rubric_usage_impact(rubric):
    """Return auto-lock status & affected counts for a Rubric."""
    items = get_course_items_using_rubric(rubric)
    impact = get_course_items_impact(items)
    impact['attached_items_count'] = len(items)
    return impact


def get_course_item_rubric_impact(course_item):
    """Return impact summary if the Rubric attached to a single CourseItem is changed/removed."""
    if not course_item or not getattr(course_item, 'pk', None):
        return get_course_items_impact([])
    return get_course_items_impact([course_item])


def get_resource_fallback_course_items(resource):
    """Return CourseItems of `resource` that rely on Resource.config['rubric_id'] (no item-level override)."""
    if not resource or not getattr(resource, 'pk', None):
        return []
    overridden_ids = set(
        PeerReviewConfig.objects.filter(
            course_item__resource_id=resource.pk,
            rubric_id__isnull=False,
        ).values_list('course_item_id', flat=True)
    )
    return list(
        CourseItem.objects.filter(resource_id=resource.pk)
        .exclude(id__in=overridden_ids)
        .select_related('module__course__classroom', 'resource')
        .order_by('id')
    )


@transaction.atomic
def reset_course_items_for_rubric_change(course_items, *, actor_user=None, reason=''):
    """
    Reset all graded/AI-evaluated attempts, completed peer reviews, and GradeEntry scores
    for `course_items` when their Rubric is changed or structurally modified.

    Clears:
    - attempt.score -> None
    - attempt.status -> 'submitted' (if 'graded')
    - attempt.result_detail['ai_speaking_eval'] (forces fresh AI Run #1 recognition)
    - attempt.result_detail['rubric_selections']
    - attempt.result_detail['teacher_feedback'], 'graded_by', 'group_approved*'
    - PeerReviewAssignment completed scores -> reset to 'assigned' & delete criterion scores
    - GradeEntry.score -> None (for non-excused entries on affected CourseItems)
    """
    item_ids = [ci.id for ci in course_items if ci and getattr(ci, 'id', None)]
    if not item_ids:
        return {
            'reset_attempts': 0,
            'reset_ai': 0,
            'reset_peer': 0,
            'reset_grades': 0,
        }

    now_iso = timezone.now().isoformat()
    actor_name = getattr(actor_user, 'username', '') if actor_user else ''
    reset_attempts = 0
    reset_ai = 0

    for att in Attempt.objects.filter(course_item_id__in=item_ids).select_for_update():
        is_g, has_ai = _attempt_has_grading_data(att)
        if not is_g and not has_ai:
            continue

        detail = dict(att.result_detail or {})
        prev_score = str(att.score) if att.score is not None else None
        if has_ai:
            reset_ai += 1

        for key in (
            'ai_speaking_eval',
            'rubric_selections',
            'teacher_feedback',
            'graded_by',
            'group_approved',
            'group_approved_by',
            'group_approved_at',
        ):
            detail.pop(key, None)

        hist = list(detail.get('rubric_reset_history') or [])
        hist.append({
            'at': now_iso,
            'by': actor_name,
            'reason': (reason or 'Thay đổi cấu trúc Rubric')[:200],
            'prev_score': prev_score,
            'had_ai_eval': has_ai,
        })
        detail['rubric_reset_history'] = hist[-20:]

        att.score = None
        if att.status == 'graded':
            att.status = 'submitted'
        att.result_detail = detail
        att.save(update_fields=['score', 'status', 'result_detail', 'updated_at'])
        reset_attempts += 1

    # Reset completed peer reviews on these items so peer scores don't linger from old Rubric
    peer_qs = PeerReviewAssignment.objects.filter(course_item_id__in=item_ids, status='completed')
    peer_ids = list(peer_qs.values_list('id', flat=True))
    reset_peer = len(peer_ids)
    if peer_ids:
        PeerReviewScore.objects.filter(assignment_id__in=peer_ids).delete()
        peer_qs.update(status='assigned', total_score=None, overall_comment='', submitted_at=None)

    # Reset GradeEntry scores (preserve excused flags)
    reset_grades = GradeEntry.objects.filter(
        course_item_id__in=item_ids,
        is_excused=False,
    ).filter(
        Q(raw_score__isnull=False)
        | Q(final_score__isnull=False)
        | Q(override_score__isnull=False)
        | Q(status='graded')
    ).update(
        raw_score=None,
        final_score=None,
        normalized_score=None,
        override_score=None,
        override_reason='Đã reset điểm do thay đổi Rubric — chờ chấm lại.',
        status='submitted',
    )

    return {
        'reset_attempts': reset_attempts,
        'reset_ai': reset_ai,
        'reset_peer': reset_peer,
        'reset_grades': reset_grades,
    }
