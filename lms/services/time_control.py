"""Unified Server-Authoritative Time Priority & Live Extension Engine for CSOJ LMS.

Applies uniformly to:
  - CT 2018 Official Online Exams (`quiz`) in Classrooms & Open QR
  - Interactive HTML+JS AI Assessments (`html_ai`) in Classrooms & Open QR
  - English Listening / Timed Exercises (`english_listening`, `vnoj_contest`, `vnoj_problem`)

5-Tier Strict Time Priority (highest -> lowest):
  Tier 1: Live Session Override (`Attempt.expires_at` / `OpenSubmission.expires_at` after teacher extension)
  Tier 2: Classroom Assignment / Open QR Setting (`CourseItem.config['time_limit_minutes']` / `OpenAccessShare.time_limit_minutes`,
          including explicit `time_limit_unlimited=True` on CourseItem)
  Tier 3: Root Resource Default (`ResourceVersion.config_snapshot` -> `Resource.config` `time_limit_minutes` / `suggested_minutes`)
  Tier 4: HTML `csoj-manifest` metadata (import-time suggestion only -> populates Tier 3; never overrides runtime)
  Tier 5: In-HTML JavaScript timers (0% authority; synced via `CSOJ_LMS_INIT`, `CSOJ_LMS_TIME_UPDATE`, `CSOJ_LMS_FORCE_SUBMIT`)
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone


MAX_SINGLE_EXTENSION_MINUTES = 180


def _to_nonneg_int(val):
    try:
        v = int(val)
        return max(0, v)
    except (TypeError, ValueError):
        return 0


def resolve_effective_time_limit(*, course_item=None, resource=None, share=None):
    """Resolve canonical effective time limit (minutes) + origin metadata following the 5-tier priority hierarchy."""
    # Tier 2A: Open Access QR Share
    if share is not None:
        resource = resource or (share.resource if share.resource_id else None)
        sh_mins = _to_nonneg_int(getattr(share, 'time_limit_minutes', 0))
        if sh_mins > 0:
            return {
                'minutes': sh_mins,
                'source': 'open_share',
                'source_label': f'Cấu hình phiên QR ({sh_mins} phút)',
            }
        # Fallback to Tier 3 (Root Resource)
        src_mins = _resolve_resource_default_minutes(resource=resource, version=share.effective_version)
        if src_mins > 0:
            return {
                'minutes': src_mins,
                'source': 'resource',
                'source_label': f'Kế thừa từ Học liệu gốc ({src_mins} phút)',
            }
        return {'minutes': 0, 'source': 'unlimited', 'source_label': 'Không giới hạn thời gian'}

    # Tier 2B: Classroom CourseItem
    if course_item is not None:
        resource = resource or (course_item.resource if course_item.resource_id else None)
        item_cfg = course_item.config if isinstance(course_item.config, dict) else {}

        # Explicit teacher choice: Unlimited for THIS classroom (overrides root resource default!)
        if item_cfg.get('time_limit_unlimited') is True:
            return {
                'minutes': 0,
                'source': 'course_item_unlimited',
                'source_label': 'Lớp học đặt Không giới hạn (ghi đè Học liệu gốc)',
            }

        item_mins = _to_nonneg_int(item_cfg.get('time_limit_minutes'))
        if item_mins > 0:
            return {
                'minutes': item_mins,
                'source': 'course_item',
                'source_label': f'Cấu hình bài giao trong Lớp ({item_mins} phút)',
            }

        # Fallback to Tier 3 (Root Resource / Pinned Version)
        src_mins = _resolve_resource_default_minutes(resource=resource, version=course_item.effective_version)
        if src_mins > 0:
            return {
                'minutes': src_mins,
                'source': 'resource',
                'source_label': f'Kế thừa từ Học liệu gốc ({src_mins} phút)',
            }
        return {'minutes': 0, 'source': 'unlimited', 'source_label': 'Không giới hạn thời gian'}

    # Tier 3: Standalone Resource
    src_mins = _resolve_resource_default_minutes(resource=resource, version=(resource.current_version if resource else None))
    if src_mins > 0:
        return {
            'minutes': src_mins,
            'source': 'resource',
            'source_label': f'Mặc định Học liệu gốc ({src_mins} phút)',
        }
    return {'minutes': 0, 'source': 'unlimited', 'source_label': 'Không giới hạn thời gian'}


def _resolve_resource_default_minutes(*, resource=None, version=None):
    snap = (version.config_snapshot if (version and isinstance(version.config_snapshot, dict)) else {})
    res_cfg = (resource.config if (resource and isinstance(resource.config, dict)) else {})
    for src in (res_cfg, snap):
        for key in ('time_limit_minutes', 'suggested_minutes'):
            mins = _to_nonneg_int(src.get(key))
            if mins > 0:
                return mins
    return 0


def _append_extension_audit(session_obj, *, added_minutes, acting_user=None, reason='', new_expires=None, kind='extend'):
    detail = dict(session_obj.result_detail or {})
    history = list(detail.get('time_extensions') or [])
    prev_total = int(detail.get('total_extra_minutes') or 0)
    new_total = prev_total + int(added_minutes) if kind == 'extend' else prev_total
    entry = {
        'kind': kind,
        'added_minutes': int(added_minutes),
        'total_extra_minutes': new_total,
        'by': getattr(acting_user, 'username', '') or 'system',
        'at': timezone.now().isoformat(),
        'reason': (reason or '').strip()[:200],
        'expires_at': new_expires.isoformat() if new_expires else None,
    }
    history.append(entry)
    detail['time_extensions'] = history[-30:]
    detail['total_extra_minutes'] = new_total
    detail['last_time_update_at'] = entry['at']
    detail['allow_after_due'] = True
    session_obj.result_detail = detail
    return entry


def build_clock_sync_payload(session_obj, *, server_now=None):
    """Build lightweight authoritative clock JSON for live polling from student browsers (Classroom & Open QR)."""
    now = server_now or timezone.now()
    detail = session_obj.result_detail if isinstance(session_obj.result_detail, dict) else {}
    exts = detail.get('time_extensions') or []
    last_ext = exts[-1] if exts else None

    expires_at = session_obj.expires_at
    if expires_at is not None:
        rem = max(0, int((expires_at - now).total_seconds()))
        is_unlimited = False
    else:
        rem = None
        is_unlimited = True

    return {
        'ok': True,
        'status': session_obj.status,
        'server_now': now.isoformat(),
        'expires_at': expires_at.isoformat() if expires_at else None,
        'remaining_seconds': rem,
        'is_unlimited': is_unlimited,
        'total_extra_minutes': int(detail.get('total_extra_minutes') or 0),
        'extension_count': len(exts),
        'last_extension': last_ext,
        'is_locked': session_obj.status in ('locked', 'submitted', 'graded', 'expired'),
    }


# ===========================================================================
# CLASSROOM ATTEMPT LIVE EXTENSION & AUTO-SYNC
# ===========================================================================

@transaction.atomic
def extend_attempt_time(attempt, add_minutes, *, acting_user=None, reason='', reopen_expired=True):
    """Extend a single student's Attempt deadline live (+X minutes), optionally reopening an expired attempt."""
    mins = max(1, min(MAX_SINGLE_EXTENSION_MINUTES, int(add_minutes or 0)))
    now = timezone.now()

    if attempt.status in ('submitted', 'graded', 'locked'):
        return False, f'Lượt #{attempt.attempt_number} đã ở trạng thái "{attempt.get_status_display()}", không thể cộng thêm giờ.'

    reopened = False
    if attempt.status == 'expired':
        if not reopen_expired:
            return False, 'Lượt làm bài đã hết giờ.'
        attempt.status = 'in_progress'
        attempt.submitted_at = None
        attempt.expires_at = now + timedelta(minutes=mins)
        reopened = True
    else:
        # Active in_progress
        if attempt.expires_at is None:
            # Was unlimited; keep unlimited (don't accidentally impose a limit)
            _append_extension_audit(
                attempt,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or 'Bài không giới hạn giờ',
                new_expires=None,
                kind='extend',
            )
            attempt.save(update_fields=['result_detail', 'updated_at'])
            return True, 'Bài này đang ở chế độ không giới hạn thời gian.'
        base = max(attempt.expires_at, now)
        attempt.expires_at = base + timedelta(minutes=mins)

    _append_extension_audit(
        attempt,
        added_minutes=mins,
        acting_user=acting_user,
        reason=reason or (f'Mở lại & gia hạn +{mins} phút' if reopened else f'Gia hạn +{mins} phút'),
        new_expires=attempt.expires_at,
        kind='extend',
    )
    attempt.save(update_fields=['status', 'submitted_at', 'expires_at', 'result_detail', 'updated_at'])
    return True, (
        f'Đã mở lại và cấp thêm +{mins} phút cho lượt #{attempt.attempt_number}.'
        if reopened else
        f'Đã cộng thêm +{mins} phút cho lượt #{attempt.attempt_number} (tự động đồng bộ sang máy học sinh).'
    )


@transaction.atomic
def extend_course_item_time(
    course_item,
    add_minutes,
    *,
    acting_user=None,
    reason='',
    reopen_expired_within_minutes=0,
    update_item_default=False,
):
    """Extend time for ALL active students in a Classroom CourseItem (+ optional recently-expired & future entrants)."""
    from lms.models import Attempt

    mins = max(1, min(MAX_SINGLE_EXTENSION_MINUTES, int(add_minutes or 0)))
    now = timezone.now()

    active_qs = list(
        Attempt.objects.select_for_update().filter(course_item=course_item, status='in_progress')
    )
    updated_active = 0
    max_new_expires = None

    for att in active_qs:
        if att.expires_at is not None:
            base = max(att.expires_at, now)
            att.expires_at = base + timedelta(minutes=mins)
            if max_new_expires is None or att.expires_at > max_new_expires:
                max_new_expires = att.expires_at
            _append_extension_audit(
                att,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or f'Giáo viên gia hạn cả lớp +{mins} phút',
                new_expires=att.expires_at,
                kind='extend',
            )
            att.save(update_fields=['expires_at', 'result_detail', 'updated_at'])
            updated_active += 1

    reopened_count = 0
    if reopen_expired_within_minutes and int(reopen_expired_within_minutes) > 0:
        cutoff = now - timedelta(minutes=int(reopen_expired_within_minutes))
        exp_qs = list(
            Attempt.objects.select_for_update().filter(
                course_item=course_item,
                status='expired',
                updated_at__gte=cutoff,
            )
        )
        for att in exp_qs:
            att.status = 'in_progress'
            att.submitted_at = None
            att.expires_at = now + timedelta(minutes=mins)
            if max_new_expires is None or att.expires_at > max_new_expires:
                max_new_expires = att.expires_at
            _append_extension_audit(
                att,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or f'Giáo viên mở lại & gia hạn +{mins} phút',
                new_expires=att.expires_at,
                kind='extend',
            )
            att.save(update_fields=['status', 'submitted_at', 'expires_at', 'result_detail', 'updated_at'])
            reopened_count += 1

    # Keep CourseItem.due_at from blocking extended students if due_at is earlier than new expires_at
    item_fields = []
    if max_new_expires and course_item.due_at and course_item.due_at < max_new_expires:
        course_item.due_at = max_new_expires
        item_fields.append('due_at')

    if update_item_default:
        eff = resolve_effective_time_limit(course_item=course_item)
        cur_mins = eff['minutes']
        cfg = dict(course_item.config or {})
        if cur_mins > 0:
            cfg['time_limit_minutes'] = cur_mins + mins
            cfg.pop('time_limit_unlimited', None)
            course_item.config = cfg
            item_fields.append('config')

    if item_fields:
        item_fields.append('updated_at')
        course_item.save(update_fields=item_fields)

    return {
        'updated_active': updated_active,
        'reopened_count': reopened_count,
        'added_minutes': mins,
        'due_at_extended': 'due_at' in item_fields,
        'default_updated': 'config' in item_fields,
    }


@transaction.atomic
def sync_course_item_time_to_active_attempts(course_item, *, acting_user=None):
    """Automatically sync active `in_progress` Attempts whenever a teacher edits CourseItem time settings.

    Guarantees zero mismatch between the teacher's CourseItem configuration and students' live clocks:
      - Computes new effective limit via the 5-tier priority resolver.
      - For every active `in_progress` Attempt, recalculates `expires_at = started_at + new_limit + manual_extra_minutes`
        (or `None` if unlimited), never cutting below `now + 15s` so no student loses work mid-click.
      - Student browsers pick up the change automatically via `/clock/` polling with zero page reload.
    """
    from lms.models import Attempt

    eff = resolve_effective_time_limit(course_item=course_item)
    new_mins = eff['minutes']
    now = timezone.now()
    active_qs = list(
        Attempt.objects.select_for_update().filter(course_item=course_item, status='in_progress')
    )
    synced = 0
    max_exp = None

    for att in active_qs:
        detail = dict(att.result_detail or {})
        manual_extra = int(detail.get('total_extra_minutes') or 0)
        old_exp = att.expires_at

        if new_mins <= 0:
            new_exp = None
        else:
            candidate = att.started_at + timedelta(minutes=new_mins + manual_extra)
            # Never abruptly expire a student who is actively typing; give at least 15s buffer
            min_safe = now + timedelta(seconds=15)
            new_exp = candidate if candidate > min_safe else min_safe

        if new_exp != old_exp:
            delta_mins = 0
            if old_exp and new_exp:
                delta_mins = int(round((new_exp - old_exp).total_seconds() / 60.0))
            att.expires_at = new_exp
            snap = dict(att.attempt_snapshot or {})
            snap['time_limit_minutes'] = new_mins
            att.attempt_snapshot = snap
            _append_extension_audit(
                att,
                added_minutes=delta_mins,
                acting_user=acting_user,
                reason=f'Đồng bộ cấu hình bài ({eff["source_label"]})',
                new_expires=new_exp,
                kind='config_sync',
            )
            att.save(update_fields=['expires_at', 'attempt_snapshot', 'result_detail', 'updated_at'])
            synced += 1
            if new_exp and (max_exp is None or new_exp > max_exp):
                max_exp = new_exp

    if max_exp and course_item.due_at and course_item.due_at < max_exp:
        course_item.due_at = max_exp
        course_item.save(update_fields=['due_at', 'updated_at'])

    return {'synced': synced, 'effective_minutes': new_mins, 'source': eff['source']}


# ===========================================================================
# OPEN ACCESS QR / LINK LIVE EXTENSION & AUTO-SYNC
# ===========================================================================

@transaction.atomic
def extend_open_submission_time(sub, add_minutes, *, acting_user=None, reason='', reopen_expired=True):
    """Extend a single Open Access QR student submission live (+X minutes)."""
    mins = max(1, min(MAX_SINGLE_EXTENSION_MINUTES, int(add_minutes or 0)))
    now = timezone.now()

    if sub.status in ('submitted', 'graded', 'locked'):
        return False, f'Bài nộp [{sub.receipt_code}] đã ở trạng thái "{sub.get_status_display()}", không thể cộng thêm giờ.'

    reopened = False
    if sub.status == 'expired':
        if not reopen_expired:
            return False, 'Phiên làm bài đã hết giờ.'
        sub.status = 'in_progress'
        sub.submitted_at = None
        sub.expires_at = now + timedelta(minutes=mins)
        reopened = True
    else:
        if sub.expires_at is None:
            _append_extension_audit(
                sub,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or 'Phiên không giới hạn giờ',
                new_expires=None,
                kind='extend',
            )
            sub.save(update_fields=['result_detail', 'updated_at'])
            return True, 'Phiên này đang không giới hạn thời gian.'
        base = max(sub.expires_at, now)
        sub.expires_at = base + timedelta(minutes=mins)

    _append_extension_audit(
        sub,
        added_minutes=mins,
        acting_user=acting_user,
        reason=reason or (f'Mở lại & gia hạn +{mins} phút' if reopened else f'Gia hạn +{mins} phút'),
        new_expires=sub.expires_at,
        kind='extend',
    )
    sub.save(update_fields=['status', 'submitted_at', 'expires_at', 'result_detail', 'updated_at'])
    if sub.expires_at and sub.share_id and sub.share.close_at and sub.share.close_at < sub.expires_at:
        sub.share.close_at = sub.expires_at
        sub.share.save(update_fields=['close_at', 'updated_at'])
    return True, (
        f'Đã mở lại và cấp thêm +{mins} phút cho {sub.full_name} ({sub.receipt_code}).'
        if reopened else
        f'Đã cộng thêm +{mins} phút cho {sub.full_name} ({sub.receipt_code}) — tự động đồng bộ sang máy học sinh.'
    )


@transaction.atomic
def extend_open_share_time(
    share,
    add_minutes,
    *,
    acting_user=None,
    reason='',
    reopen_expired_within_minutes=0,
    update_share_default=False,
):
    """Extend time for ALL active students in an OpenAccessShare (QR/Link)."""
    from lms.models import OpenSubmission

    mins = max(1, min(MAX_SINGLE_EXTENSION_MINUTES, int(add_minutes or 0)))
    now = timezone.now()

    active_qs = list(
        OpenSubmission.objects.select_for_update().filter(share=share, status='in_progress')
    )
    updated_active = 0
    max_new_expires = None

    for sub in active_qs:
        if sub.expires_at is not None:
            base = max(sub.expires_at, now)
            sub.expires_at = base + timedelta(minutes=mins)
            if max_new_expires is None or sub.expires_at > max_new_expires:
                max_new_expires = sub.expires_at
            _append_extension_audit(
                sub,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or f'Giáo viên gia hạn phiên QR +{mins} phút',
                new_expires=sub.expires_at,
                kind='extend',
            )
            sub.save(update_fields=['expires_at', 'result_detail', 'updated_at'])
            updated_active += 1

    reopened_count = 0
    if reopen_expired_within_minutes and int(reopen_expired_within_minutes) > 0:
        cutoff = now - timedelta(minutes=int(reopen_expired_within_minutes))
        exp_qs = list(
            OpenSubmission.objects.select_for_update().filter(
                share=share,
                status='expired',
                updated_at__gte=cutoff,
            )
        )
        for sub in exp_qs:
            sub.status = 'in_progress'
            sub.submitted_at = None
            sub.expires_at = now + timedelta(minutes=mins)
            if max_new_expires is None or sub.expires_at > max_new_expires:
                max_new_expires = sub.expires_at
            _append_extension_audit(
                sub,
                added_minutes=mins,
                acting_user=acting_user,
                reason=reason or f'Giáo viên mở lại & gia hạn phiên QR +{mins} phút',
                new_expires=sub.expires_at,
                kind='extend',
            )
            sub.save(update_fields=['status', 'submitted_at', 'expires_at', 'result_detail', 'updated_at'])
            reopened_count += 1

    share_fields = []
    if max_new_expires and share.close_at and share.close_at < max_new_expires:
        share.close_at = max_new_expires
        share_fields.append('close_at')

    if update_share_default:
        eff = resolve_effective_time_limit(share=share)
        cur_mins = eff['minutes']
        if cur_mins > 0:
            share.time_limit_minutes = cur_mins + mins
            share_fields.append('time_limit_minutes')

    if share_fields:
        share_fields.append('updated_at')
        share.save(update_fields=share_fields)

    return {
        'updated_active': updated_active,
        'reopened_count': reopened_count,
        'added_minutes': mins,
        'close_at_extended': 'close_at' in share_fields,
        'default_updated': 'time_limit_minutes' in share_fields,
    }


@transaction.atomic
def sync_open_share_time_to_active_submissions(share, *, acting_user=None):
    """Automatically sync active `in_progress` OpenSubmissions whenever a teacher updates OpenAccessShare time."""
    from lms.models import OpenSubmission

    eff = resolve_effective_time_limit(share=share)
    new_mins = eff['minutes']
    now = timezone.now()
    active_qs = list(
        OpenSubmission.objects.select_for_update().filter(share=share, status='in_progress')
    )
    synced = 0
    max_exp = None

    for sub in active_qs:
        detail = dict(sub.result_detail or {})
        manual_extra = int(detail.get('total_extra_minutes') or 0)
        old_exp = sub.expires_at

        if new_mins <= 0:
            new_exp = None
        else:
            candidate = sub.started_at + timedelta(minutes=new_mins + manual_extra)
            min_safe = now + timedelta(seconds=15)
            new_exp = candidate if candidate > min_safe else min_safe

        if new_exp != old_exp:
            delta_mins = 0
            if old_exp and new_exp:
                delta_mins = int(round((new_exp - old_exp).total_seconds() / 60.0))
            sub.expires_at = new_exp
            _append_extension_audit(
                sub,
                added_minutes=delta_mins,
                acting_user=acting_user,
                reason=f'Đồng bộ cấu hình phiên QR ({eff["source_label"]})',
                new_expires=new_exp,
                kind='config_sync',
            )
            sub.save(update_fields=['expires_at', 'result_detail', 'updated_at'])
            synced += 1
            if new_exp and (max_exp is None or new_exp > max_exp):
                max_exp = new_exp

    if max_exp and share.close_at and share.close_at < max_exp:
        share.close_at = max_exp
        share.save(update_fields=['close_at', 'updated_at'])

    return {'synced': synced, 'effective_minutes': new_mins, 'source': eff['source']}
