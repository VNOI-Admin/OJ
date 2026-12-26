"""Attempt lifecycle management, server-side validation, and GradeEntry aggregation."""

from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from lms.models import AntiCheatLog, Attempt, GradeEntry
from lms.services.time_control import resolve_effective_time_limit


def _q2(value):
    return Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def effective_item_config(course_item):
    cfg = dict(course_item.resource.config or {})
    cfg.update(course_item.config or {})
    # Resolve authoritative effective time limit according to the 5-tier priority hierarchy
    eff_time = resolve_effective_time_limit(course_item=course_item)
    cfg['time_limit_minutes'] = eff_time['minutes']
    cfg['time_limit_source'] = eff_time['source']
    cfg['time_limit_source_label'] = eff_time['source_label']
    return cfg


def get_or_create_attempt(course_item, profile, *, force_new=False):
    """Resume active in-progress Attempt or create a new version-pinned Attempt with server clock."""
    cfg = effective_item_config(course_item)
    max_attempts = int(cfg.get('max_attempts') or 0)
    time_limit_minutes = int(cfg.get('time_limit_minutes') or 0)

    if not force_new:
        active = Attempt.objects.filter(
            course_item=course_item, profile=profile, status='in_progress',
        ).order_by('-started_at').first()
        if active:
            if active.is_expired_server_side(grace_seconds=5):
                active.status = 'expired'
                active.submitted_at = active.expires_at
                active.save(update_fields=['status', 'submitted_at', 'updated_at'])
            else:
                return active, None

    existing_count = Attempt.objects.filter(course_item=course_item, profile=profile).count()
    if max_attempts > 0 and existing_count >= max_attempts:
        return None, f'Bạn đã hết số lần làm bài cho phép ({max_attempts} lần).'

    now = timezone.now()
    expires_at = (now + timezone.timedelta(minutes=time_limit_minutes)) if time_limit_minutes > 0 else None
    version = course_item.effective_version

    from lms.services.group_tasks import get_student_task_group
    task_group = get_student_task_group(course_item, profile)

    attempt = Attempt.objects.create(
        course_item=course_item,
        profile=profile,
        resource_version=version,
        task_group=task_group,
        attempt_number=existing_count + 1,
        status='in_progress',
        started_at=now,
        expires_at=expires_at,
        max_score=course_item.max_score,
        is_late=bool(course_item.due_at and now > course_item.due_at),
        attempt_snapshot={
            'resource_id': course_item.resource_id,
            'version_number': version.version_number if version else None,
            'handler_code': course_item.resource.handler_code,
            'max_score': str(course_item.max_score),
            'time_limit_minutes': time_limit_minutes,
        },
    )
    return attempt, None


@transaction.atomic
def sync_attempts_to_grade_entry(course_item, profile):
    """Aggregate completed/graded Attempts into GradeEntry respecting CourseItem.scoring_mode."""
    classroom = course_item.classroom
    if not classroom:
        return None

    attempts = list(
        Attempt.objects.filter(
            course_item=course_item,
            profile=profile,
            status__in=('submitted', 'graded', 'locked', 'expired'),
        ).order_by('attempt_number', 'id')
    )
    if not attempts:
        existing_ge = GradeEntry.objects.filter(course_item=course_item, profile=profile).first()
        if existing_ge and existing_ge.override_score is None and not existing_ge.is_excused:
            existing_ge.delete()
        return None

    # Mandatory post-submission teacher audit gate for Group Tasks:
    # NEVER auto-publish scores to GradeEntry before teacher explicitly approves group audit!
    group_pending = [
        a for a in attempts
        if a.task_group_id and not (a.result_detail or {}).get('group_approved')
    ]
    if group_pending and not any(a.task_group_id and (a.result_detail or {}).get('group_approved') for a in attempts):
        latest = group_pending[-1]
        entry, _ = GradeEntry.objects.update_or_create(
            course_item=course_item,
            profile=profile,
            defaults={
                'classroom': classroom,
                'source_type': course_item.resource.handler_code,
                'status': 'submitted',
                'is_late': latest.is_late,
                'completed_at': latest.submitted_at or timezone.now(),
                'synced_at': timezone.now(),
                'detail': {
                    'attempt_id': latest.id,
                    'group_id': latest.task_group_id,
                    'group_name': latest.task_group.name if latest.task_group_id else '',
                    'group_approved': False,
                    'pending_group_audit': True,
                },
            },
        )
        return entry

    scored = [a for a in attempts if a.score is not None and (not a.task_group_id or (a.result_detail or {}).get('group_approved'))]
    if not scored:
        latest = attempts[-1]
        entry, _ = GradeEntry.objects.update_or_create(
            course_item=course_item,
            profile=profile,
            defaults={
                'classroom': classroom,
                'source_type': course_item.resource.handler_code,
                'status': 'submitted' if latest.status == 'submitted' else latest.status,
                'is_late': latest.is_late,
                'completed_at': latest.submitted_at or timezone.now(),
                'synced_at': timezone.now(),
                'detail': {'attempt_id': latest.id, 'attempt_count': len(attempts)},
            },
        )
        return entry

    def norm_score(att):
        ms = att.max_score if (att.max_score and att.max_score > 0) else course_item.max_score
        ratio = min(Decimal('1'), max(Decimal('0'), att.score / ms)) if ms > 0 else Decimal('0')
        return _q2(ratio * course_item.max_score)

    mode = course_item.scoring_mode or 'highest'
    if mode == 'latest':
        chosen = scored[-1]
        chosen_norm = norm_score(chosen)
    elif mode == 'first':
        chosen = scored[0]
        chosen_norm = norm_score(chosen)
    elif mode == 'average':
        chosen = scored[-1]
        chosen_norm = _q2(sum(norm_score(a) for a in scored) / Decimal(len(scored)))
    else:  # highest
        chosen = max(scored, key=lambda a: (norm_score(a), a.id))
        chosen_norm = norm_score(chosen)

    entry, _ = GradeEntry.objects.update_or_create(
        course_item=course_item,
        profile=profile,
        defaults={
            'classroom': classroom,
            'source_type': course_item.resource.handler_code,
            'raw_score': _q2(chosen.score),
            'max_score': _q2(chosen.max_score or course_item.max_score),
            'normalized_score': chosen_norm,
            'status': 'graded',
            'is_late': chosen.is_late,
            'completed_at': chosen.submitted_at or timezone.now(),
            'synced_at': timezone.now(),
            'detail': {
                'attempt_id': chosen.id,
                'attempt_count': len(attempts),
                'scoring_mode': mode,
                'cheat_flag': any(a.cheat_flag for a in attempts),
            },
        },
    )
    return entry


def submit_attempt_score(attempt, *, raw_score, raw_max_score, answers=None, detail=None, grace_seconds=15):
    """Server-side validation & finalization of an Attempt (used by HTML AI postMessage & Embed)."""
    if attempt.status == 'locked':
        return False, 'Bài làm đã bị khóa do vi phạm quy chế.'
    if attempt.status in ('submitted', 'graded', 'expired'):
        return False, 'Lần làm bài này đã kết thúc trước đó.'
    if attempt.is_expired_server_side(grace_seconds=grace_seconds):
        attempt.status = 'expired'
        attempt.submitted_at = attempt.expires_at
        attempt.save(update_fields=['status', 'submitted_at', 'updated_at'])
        return False, 'Đã quá thời gian làm bài theo đồng hồ máy chủ.'

    try:
        score_dec = Decimal(str(raw_score))
        max_dec = Decimal(str(raw_max_score))
    except Exception:
        return False, 'Điểm số không hợp lệ.'

    if max_dec <= 0 or score_dec < 0 or score_dec > max_dec:
        return False, f'Điểm không hợp lệ (phải nằm trong [0, {max_dec}]).'

    now = timezone.now()
    elapsed = max(0, int((now - attempt.started_at).total_seconds()))
    suspicious = bool(elapsed < 3 and score_dec > 0)

    # Normalize rich telemetry detail (supports both simple {summary} and full structured breakdown)
    norm_detail = dict(detail) if isinstance(detail, dict) else {'detail': detail}
    items_list = norm_detail.get('items')
    score_mismatch = False
    if isinstance(items_list, list) and items_list:
        if 'total_questions' not in norm_detail:
            norm_detail['total_questions'] = len(items_list)
        if 'correct_count' not in norm_detail:
            norm_detail['correct_count'] = sum(1 for it in items_list if isinstance(it, dict) and it.get('is_correct'))
        if 'wrong_count' not in norm_detail:
            norm_detail['wrong_count'] = norm_detail['total_questions'] - norm_detail['correct_count']
        if 'accuracy_pct' not in norm_detail and norm_detail['total_questions'] > 0:
            norm_detail['accuracy_pct'] = round((norm_detail['correct_count'] / norm_detail['total_questions']) * 100, 1)
        # MEDIUM-02: Cross-check sum of per-item scores against reported raw score
        try:
            dict_items = [it for it in items_list if isinstance(it, dict) and it.get('score') is not None]
            if dict_items and len(dict_items) == len(items_list):
                sum_item_scores = sum((Decimal(str(it.get('score'))) for it in dict_items), Decimal('0'))
                has_all_max = all(it.get('max_score') is not None for it in dict_items)
                max_matches = True
                if has_all_max:
                    sum_item_max = sum((Decimal(str(it.get('max_score'))) for it in dict_items), Decimal('0'))
                    max_matches = abs(sum_item_max - max_dec) <= Decimal('0.15')
                if max_matches and abs(sum_item_scores - score_dec) > Decimal('0.15'):
                    score_mismatch = True
                    norm_detail['score_mismatch_flag'] = True
                    norm_detail['sum_item_scores'] = str(_q2(sum_item_scores))
        except Exception:
            pass
    norm_detail['server_elapsed_seconds'] = elapsed
    norm_detail['violation_count'] = attempt.anti_cheat_logs.count()

    attempt.score = _q2(score_dec)
    attempt.max_score = _q2(max_dec)
    attempt.progress_pct = _q2((score_dec / max_dec) * Decimal('100'))
    attempt.answers = answers if isinstance(answers, dict) else {'raw': answers}
    attempt.result_detail = norm_detail
    attempt.elapsed_seconds = elapsed
    attempt.submitted_at = now
    attempt.is_late = bool(attempt.course_item.due_at and now > attempt.course_item.due_at)
    attempt.status = 'graded'
    if suspicious or score_mismatch:
        attempt.cheat_flag = True
    attempt.save()

    if suspicious:
        AntiCheatLog.objects.create(
            attempt=attempt,
            profile=attempt.profile,
            course_item=attempt.course_item,
            event_type='suspicious_speed',
            detail=f'Nộp bài đạt {score_dec}/{max_dec} chỉ sau {elapsed} giây.',
        )
    if score_mismatch:
        AntiCheatLog.objects.create(
            attempt=attempt,
            profile=attempt.profile,
            course_item=attempt.course_item,
            event_type='suspicious_speed',
            detail=f'Điểm tổng không khớp tổng điểm từng câu trong detail.items ({score_dec} vs {norm_detail.get("sum_item_scores")}).',
        )

    sync_attempts_to_grade_entry(attempt.course_item, attempt.profile)
    return True, 'Đã ghi nhận kết quả làm bài.'


@transaction.atomic
def delete_attempt_for_retry(attempt, *, acting_user=None):
    """Delete a student's Attempt (and its AntiCheatLogs) and re-sync GradeEntry so they can redo the item."""
    course_item = attempt.course_item
    profile = attempt.profile
    attempt_num = attempt.attempt_number
    # Also remove any orphaned AntiCheatLogs on this item for the student if no other attempts remain
    attempt.delete()
    if not Attempt.objects.filter(course_item=course_item, profile=profile).exists():
        AntiCheatLog.objects.filter(course_item=course_item, profile=profile, attempt__isnull=True).delete()
    sync_attempts_to_grade_entry(course_item, profile)
    return attempt_num


@transaction.atomic
def clear_attempt_violations_and_unlock(attempt, *, acting_user=None, reopen_if_locked=True):
    """Clear AntiCheatLogs + cheat_flag on an Attempt (technical error confirmation) and unlock if locked."""
    from lms.models.assessment import generate_attempt_token

    course_item = attempt.course_item
    profile = attempt.profile
    was_locked = (attempt.status == 'locked')

    deleted_logs, _ = AntiCheatLog.objects.filter(attempt=attempt).delete()
    AntiCheatLog.objects.filter(course_item=course_item, profile=profile, attempt__isnull=True).delete()

    now = timezone.now()
    detail = dict(attempt.result_detail or {})
    detail['violation_count'] = 0
    detail['violations_cleared_at'] = now.isoformat()
    if acting_user is not None:
        detail['violations_cleared_by'] = getattr(acting_user, 'username', str(acting_user))

    attempt.cheat_flag = False
    attempt.result_detail = detail
    update_fields = ['cheat_flag', 'result_detail', 'updated_at']

    if was_locked and reopen_if_locked:
        cfg = effective_item_config(course_item)
        time_limit_minutes = int(cfg.get('time_limit_minutes') or 0)
        attempt.status = 'in_progress'
        attempt.submitted_at = None
        attempt.score = None
        attempt.progress_pct = Decimal('0.00')
        attempt.elapsed_seconds = 0
        attempt.started_at = now
        attempt.expires_at = (now + timezone.timedelta(minutes=time_limit_minutes)) if time_limit_minutes > 0 else None
        attempt.attempt_token = generate_attempt_token()
        update_fields.extend([
            'status', 'submitted_at', 'score', 'progress_pct',
            'elapsed_seconds', 'started_at', 'expires_at', 'attempt_token',
        ])

    attempt.save(update_fields=update_fields)
    sync_attempts_to_grade_entry(course_item, profile)
    return {'deleted_logs': deleted_logs, 'was_locked': was_locked}


def sync_reading_to_grade_entry(course_item, profile, reading_log):
    """Update GradeEntry based on ReadingLog active_seconds and pages_visited completion.

    For `interactive_lesson` (study-only slides/demos/Markdown), records ATTENDANCE ONLY
    (`raw_score=None`, `normalized_score=None`, `max_score=0`) — NEVER assigns a numeric grade!
    """
    classroom = course_item.classroom
    if not classroom:
        return None
    cfg = effective_item_config(course_item)

    if course_item.resource.handler_code == 'interactive_lesson' or cfg.get('attendance_only'):
        min_minutes = int(cfg.get('min_study_minutes', cfg.get('min_reading_minutes', 0)) or 0)
        studied = (
            reading_log.active_seconds >= min_minutes * 60
            if min_minutes > 0
            else reading_log.active_seconds > 0
        )
        status = 'graded' if studied else 'in_progress'
        entry, _ = GradeEntry.objects.update_or_create(
            course_item=course_item,
            profile=profile,
            defaults={
                'classroom': classroom,
                'source_type': 'interactive_lesson',
                'raw_score': None,
                'max_score': Decimal('0.00'),
                'normalized_score': None,
                'status': status,
                'completed_at': timezone.now() if studied else None,
                'synced_at': timezone.now(),
                'detail': {
                    'attendance_only': True,
                    'completed': studied,
                    'active_seconds': reading_log.active_seconds,
                    'study_minutes': round(reading_log.active_seconds / 60.0, 1),
                    'min_study_minutes': min_minutes,
                },
            },
        )
        return entry

    min_minutes = int(cfg.get('min_reading_minutes') or 0)
    min_pages_pct = Decimal(str(cfg.get('min_pages_pct') or 0))

    time_ok = (reading_log.active_seconds >= min_minutes * 60) if min_minutes > 0 else True
    pages_ok = (reading_log.completion_pct >= min_pages_pct) if min_pages_pct > 0 else True

    if time_ok and pages_ok:
        normalized = _q2(course_item.max_score)
        status = 'graded'
    else:
        pct = reading_log.completion_pct
        if min_minutes > 0:
            time_pct = min(Decimal('100'), (Decimal(reading_log.active_seconds) / Decimal(min_minutes * 60)) * Decimal('100'))
            pct = min(pct, time_pct) if min_pages_pct > 0 else time_pct
        normalized = _q2((pct / Decimal('100')) * course_item.max_score)
        status = 'in_progress'

    entry, _ = GradeEntry.objects.update_or_create(
        course_item=course_item,
        profile=profile,
        defaults={
            'classroom': classroom,
            'source_type': 'doc_pdf',
            'raw_score': reading_log.completion_pct,
            'max_score': Decimal('100.00'),
            'normalized_score': normalized,
            'status': status,
            'completed_at': timezone.now() if status == 'graded' else None,
            'synced_at': timezone.now(),
            'detail': {
                'active_seconds': reading_log.active_seconds,
                'max_page_reached': reading_log.max_page_reached,
                'total_pages': reading_log.total_pages,
                'completion_pct': str(reading_log.completion_pct),
            },
        },
    )
    return entry
