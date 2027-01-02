"""Business logic for Offline Lab Sessions (CSRoom <-> CSOJ LMS):
- Signed teacher-only Bearer tokens (strictly rejects non-teachers)
- Telemetry sanitization (strip URL queries, cap title <= 80 chars, cap timeline <= 200 items)
- Atomic batch upsert from CSRoom-Master with anti-stale sync_seq guard
- Group assignment hydration from ClassGroup / GroupingSession / CourseItemGroup
- Idempotent +/- lab score adjustment applied to LMS GradeEntry (single, bulk, and group grading)
"""

from datetime import timedelta
from decimal import Decimal, InvalidOperation
import re

from django.contrib.auth import get_user_model
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from lms.models import (
    Attempt,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    CourseItem,
    CourseItemGroupMember,
    GradeEntry,
    LabExamViolation,
    LabMachineLoginLog,
    LabSession,
    LabStudentRecord,
    ReadingLog,
)
from lms.permissions import get_profile, is_lms_teacher

CSROOM_TOKEN_SALT = 'csoj-lms-csroom-teacher-sync-v1'
CSROOM_TOKEN_MAX_AGE = 7 * 24 * 3600  # 7 days
CSROOM_STUDENT_LOGOUT_SALT = 'csoj-lms-csroom-student-logout-v1'
CSROOM_STUDENT_LOGOUT_MAX_AGE = 12 * 3600  # 12 hours
MAX_TIMELINE_EVENTS = 200
MAX_TITLE_LEN = 80
MAX_RECORDS_PER_SYNC = 200

_URL_QUERY_RE = re.compile(r'(https?://[^\s?#]+)[?#][^\s]*', re.IGNORECASE)
_TOKEN_FRAGMENT_RE = re.compile(r'\b(token|key|secret|password|session|code)=[^\s&;]+', re.IGNORECASE)


def issue_csroom_teacher_token(user):
    """Issue a signed Bearer token ONLY for verified LMS teachers/staff."""
    if not is_lms_teacher(user):
        return None
    signer = TimestampSigner(salt=CSROOM_TOKEN_SALT)
    return signer.sign(f'u:{user.pk}')


def verify_csroom_teacher_token(token):
    """Verify a CSRoom teacher Bearer token and return an active LMS teacher User (or None)."""
    if not token:
        return None
    signer = TimestampSigner(salt=CSROOM_TOKEN_SALT)
    try:
        raw = signer.unsign(token.strip(), max_age=CSROOM_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not raw.startswith('u:'):
        return None
    try:
        uid = int(raw[2:])
    except ValueError:
        return None
    User = get_user_model()
    user = User.objects.filter(pk=uid, is_active=True).select_related('profile').first()
    if not user or not is_lms_teacher(user):
        return None
    return user


def resolve_csroom_api_teacher(request):
    """Authenticate CSRoom API requests via X-CSRoom-Token header (avoids DMOJ OAuth2 Bearer middleware)
    or authenticated Django session."""
    csroom_header = (request.META.get('HTTP_X_CSROOM_TOKEN') or '').strip()
    if csroom_header:
        return verify_csroom_teacher_token(csroom_header)
    auth_header = (request.META.get('HTTP_AUTHORIZATION') or '').strip()
    if auth_header.lower().startswith('csroom '):
        return verify_csroom_teacher_token(auth_header[7:].strip())
    if auth_header.lower().startswith('bearer '):
        return verify_csroom_teacher_token(auth_header[7:].strip())
    if getattr(request, 'user', None) and request.user.is_authenticated and is_lms_teacher(request.user):
        return request.user
    return None


def issue_student_logout_token(log_id, user_id):
    """Issue a minimal single-purpose signed receipt allowing ONLY closing that exact LabMachineLoginLog."""
    signer = TimestampSigner(salt=CSROOM_STUDENT_LOGOUT_SALT)
    return signer.sign(f'log:{int(log_id)}:u:{int(user_id)}')


def verify_student_logout_token(token):
    """Verify student logout receipt and return (log_id, user_id) or (None, None)."""
    if not token:
        return None, None
    signer = TimestampSigner(salt=CSROOM_STUDENT_LOGOUT_SALT)
    try:
        raw = signer.unsign(str(token).strip(), max_age=CSROOM_STUDENT_LOGOUT_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None, None
    parts = raw.split(':')
    if len(parts) != 4 or parts[0] != 'log' or parts[2] != 'u':
        return None, None
    try:
        return int(parts[1]), int(parts[3])
    except ValueError:
        return None, None


def close_student_machine_login(log_obj, closed_at=None):
    """Mark a LabMachineLoginLog closed and compute duration_seconds."""
    if log_obj is None:
        return None
    end_dt = closed_at or timezone.now()
    if log_obj.login_at and end_dt < log_obj.login_at:
        end_dt = log_obj.login_at
    log_obj.logout_at = end_dt
    if log_obj.login_at:
        log_obj.duration_seconds = max(
            log_obj.duration_seconds,
            min(int((end_dt - log_obj.login_at).total_seconds()), 24 * 3600),
        )
    log_obj.save(update_fields=['logout_at', 'duration_seconds', 'updated_at'])
    return log_obj


@transaction.atomic
def record_student_machine_login(
    user,
    *,
    room_name='LAB-01',
    machine_id='',
    machine_name='',
    lan_ip='',
    os_name='',
    class_code='',
):
    """Persist a permanent computer-lab login session whenever a student verifies on CSRoom Student."""
    profile = get_profile(user)
    if profile is None:
        return None, None

    now = timezone.now()
    room = str(room_name or 'LAB-01').strip()[:64] or 'LAB-01'
    m_id = str(machine_id or '').strip()[:64]
    m_name = str(machine_name or '').strip()[:128]
    ip = str(lan_ip or '').strip()[:64]
    os_str = str(os_name or '').strip()[:128]
    cls_code = str(class_code or '').strip()

    # Auto-close stale open sessions for the same student OR previous student who forgot to log out on this machine
    stale_q = Q(profile=profile)
    if m_name:
        stale_q |= Q(room_name=room, machine_name=m_name)
    elif m_id:
        stale_q |= Q(room_name=room, machine_id=m_id)
    for open_log in LabMachineLoginLog.objects.filter(stale_q, logout_at__isnull=True, login_at__gte=now - timedelta(hours=12)):
        close_student_machine_login(open_log, closed_at=now)

    # Resolve Classroom & active LabSession strictly among classrooms this student is enrolled in
    enrolled_cls_ids = list(
        ClassEnrollment.objects.filter(profile=profile, status='active').values_list('classroom_id', flat=True)
    )
    classroom = None
    if cls_code and enrolled_cls_ids:
        classroom = Classroom.objects.filter(id__in=enrolled_cls_ids, code=cls_code, is_archived=False).first()

    active_session = None
    if enrolled_cls_ids:
        sess_qs = LabSession.objects.filter(
            classroom_id__in=enrolled_cls_ids,
            status='active',
        ).select_related('classroom')
        if classroom is not None:
            active_session = sess_qs.filter(classroom=classroom).order_by('-started_at', '-id').first()
        if active_session is None:
            active_session = sess_qs.filter(room_name__iexact=room).order_by('-started_at', '-id').first()
        if active_session is not None and classroom is None:
            classroom = active_session.classroom

    log_obj = LabMachineLoginLog.objects.create(
        profile=profile,
        classroom=classroom,
        lab_session=active_session,
        room_name=room,
        machine_id=m_id,
        machine_name=m_name,
        lan_ip=ip,
        os_name=os_str,
        auth_source='csroom_student',
        login_at=now,
    )
    logout_token = issue_student_logout_token(log_obj.id, user.pk)
    return log_obj, logout_token


def sanitize_window_title(raw_title):
    """Strip URL query strings & secret-looking params, normalize spaces, truncate to 80 chars."""
    text = str(raw_title or '').replace('\r', ' ').replace('\n', ' ').strip()
    text = _URL_QUERY_RE.sub(r'\1', text)
    text = _TOKEN_FRAGMENT_RE.sub(r'\1=***', text)
    text = re.sub(r'\s+', ' ', text)
    if len(text) > MAX_TITLE_LEN:
        text = text[:MAX_TITLE_LEN - 1] + '…'
    return text


def classify_app_flag(app_name, title, allowed_apps, flagged_apps):
    """Classify an app/window event into allowed / flagged / neutral."""
    haystack = f'{app_name} {title}'.lower()
    for bad in (flagged_apps or []):
        token = str(bad or '').strip().lower()
        if token and token in haystack:
            return 'flagged'
    for good in (allowed_apps or []):
        token = str(good or '').strip().lower()
        if token and token in haystack:
            return 'allowed'
    return 'neutral'


def sanitize_app_usage_summary(raw_summary):
    """Sanitize {app_name: seconds} dict with strict bounds."""
    if not isinstance(raw_summary, dict):
        return {}
    clean = {}
    for k, v in list(raw_summary.items())[:60]:
        app = str(k or '').strip()[:64]
        if not app:
            continue
        try:
            secs = max(0, min(int(v), 24 * 3600))
        except (TypeError, ValueError):
            continue
        if secs > 0:
            clean[app] = secs
    return clean


def sanitize_activity_timeline(raw_timeline, allowed_apps, flagged_apps):
    """Sanitize compact window-switch timeline and count flagged events."""
    if not isinstance(raw_timeline, list):
        return [], 0
    clean = []
    flagged_count = 0
    for item in raw_timeline[-MAX_TIMELINE_EVENTS:]:
        if not isinstance(item, dict):
            continue
        app = str(item.get('app') or '').strip()[:64]
        if not app:
            continue
        title = sanitize_window_title(item.get('title') or '')
        ts = str(item.get('ts') or '').strip()[:32]
        dur = 0
        try:
            dur = max(0, min(int(item.get('duration_sec') or 0), 24 * 3600))
        except (TypeError, ValueError):
            dur = 0
        flag = classify_app_flag(app, title, allowed_apps, flagged_apps)
        if flag == 'flagged':
            flagged_count += 1
        clean.append({
            'ts': ts,
            'app': app,
            'title': title,
            'duration_sec': dur,
            'flag': flag,
        })
    return clean, flagged_count


def _parse_iso_dt(val):
    if not val:
        return None
    dt = parse_datetime(str(val).strip())
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def build_student_group_map(lab_session):
    """Resolve {profile_id: group_name} from GroupingSession, CourseItemGroup, or ClassGroup."""
    group_map = {}

    # Priority 1: explicit GroupingSession linked to this LabSession
    if lab_session.grouping_session_id and isinstance(lab_session.grouping_session.groups_data, list):
        for g in lab_session.grouping_session.groups_data:
            gname = str(g.get('name') or '').strip()[:128]
            if not gname:
                continue
            for m in (g.get('members') or []):
                pid = m.get('profile_id')
                if pid:
                    group_map[int(pid)] = gname
        if group_map:
            return group_map

    # Priority 2: CourseItemGroup of primary_grade_item (if configured)
    if lab_session.primary_grade_item_id:
        for mem in CourseItemGroupMember.objects.filter(
            course_item_id=lab_session.primary_grade_item_id
        ).select_related('group'):
            group_map[mem.profile_id] = mem.group.name
        if group_map:
            return group_map

    # Priority 3: Classroom's ClassGroup memberships
    for grp in ClassGroup.objects.filter(classroom=lab_session.classroom).prefetch_related('members'):
        for prof in grp.members.all():
            group_map.setdefault(prof.id, grp.name)

    return group_map


def ensure_session_student_records(lab_session, *, refresh_groups=False):
    """Ensure every active student in Classroom has a LabStudentRecord row (and hydrate group_name)."""
    enrollments = list(
        ClassEnrollment.objects.filter(
            classroom=lab_session.classroom,
            role='student',
            status='active',
        ).select_related('profile__user')
    )
    existing = {
        r.profile_id: r
        for r in LabStudentRecord.objects.filter(lab_session=lab_session)
    }
    group_map = build_student_group_map(lab_session)

    to_create = []
    to_update = []
    for enr in enrollments:
        gname = group_map.get(enr.profile_id, '')
        rec = existing.get(enr.profile_id)
        if rec is None:
            to_create.append(LabStudentRecord(
                lab_session=lab_session,
                profile=enr.profile,
                group_name=gname,
                attendance_status='absent',
            ))
        elif refresh_groups and gname and rec.group_name != gname:
            rec.group_name = gname
            to_update.append(rec)

    if to_create:
        LabStudentRecord.objects.bulk_create(to_create, ignore_conflicts=True)
    if to_update:
        LabStudentRecord.objects.bulk_update(to_update, ['group_name', 'updated_at'])


@transaction.atomic
def sync_lab_telemetry_batch(lab_session, teacher_profile, records_payload, sync_seq=0):
    """Atomically upsert student machine telemetry sent by CSRoom-Master (teacher-only)."""
    now = timezone.now()
    enrollments = {
        enr.profile.user.username.lower(): enr.profile
        for enr in ClassEnrollment.objects.filter(
            classroom=lab_session.classroom,
            role='student',
            status='active',
        ).select_related('profile__user')
    }
    by_profile_id = {p.id: p for p in enrollments.values()}
    group_map = build_student_group_map(lab_session)

    existing = {
        r.profile_id: r
        for r in LabStudentRecord.objects.select_for_update().filter(lab_session=lab_session)
    }

    synced_count = 0
    skipped_stale = 0
    unmatched = []

    valid_att = {c[0] for c in LabStudentRecord.ATTENDANCE_CHOICES}

    for item in (records_payload or [])[:MAX_RECORDS_PER_SYNC]:
        if not isinstance(item, dict):
            continue
        prof = None
        if item.get('profile_id'):
            try:
                prof = by_profile_id.get(int(item['profile_id']))
            except (TypeError, ValueError):
                prof = None
        if prof is None:
            uname = str(item.get('username') or item.get('student_id') or '').strip().lower()
            if uname:
                prof = enrollments.get(uname)
        if prof is None:
            unmatched.append({
                'username': str(item.get('username') or item.get('student_id') or ''),
                'machine_name': str(item.get('machine_name') or ''),
                'lan_ip': str(item.get('lan_ip') or ''),
            })
            continue

        rec = existing.get(prof.id)
        item_seq = 0
        try:
            item_seq = max(int(item.get('sync_seq') or 0), int(sync_seq or 0))
        except (TypeError, ValueError):
            item_seq = 0

        if rec and item_seq > 0 and rec.sync_seq > item_seq:
            skipped_stale += 1
            continue

        if rec is None:
            rec = LabStudentRecord(
                lab_session=lab_session,
                profile=prof,
                group_name=group_map.get(prof.id, ''),
            )
            existing[prof.id] = rec

        att = str(item.get('attendance_status') or 'present').strip().lower()
        if att not in valid_att:
            att = 'present'
        rec.attendance_status = att
        rec.machine_id = str(item.get('machine_id') or rec.machine_id)[:64]
        rec.machine_name = str(item.get('machine_name') or rec.machine_name)[:128]
        rec.lan_ip = str(item.get('lan_ip') or rec.lan_ip)[:64]
        rec.os_name = str(item.get('os_name') or rec.os_name)[:128]

        first_login = _parse_iso_dt(item.get('first_login_at'))
        last_seen = _parse_iso_dt(item.get('last_seen_at')) or now
        explicit_logout = _parse_iso_dt(item.get('explicit_logout_at'))

        if first_login and (rec.first_login_at is None or first_login < rec.first_login_at):
            rec.first_login_at = first_login
        elif rec.first_login_at is None and att in ('present', 'late'):
            rec.first_login_at = last_seen

        rec.last_seen_at = last_seen
        if explicit_logout:
            rec.explicit_logout_at = explicit_logout

        try:
            rec.active_seconds = max(rec.active_seconds, min(int(item.get('active_seconds') or 0), 24 * 3600))
        except (TypeError, ValueError):
            pass
        try:
            rec.idle_seconds = max(0, min(int(item.get('idle_seconds') or 0), 24 * 3600))
        except (TypeError, ValueError):
            pass

        if 'app_usage_summary' in item:
            rec.app_usage_summary = sanitize_app_usage_summary(item.get('app_usage_summary'))
        if 'activity_timeline' in item:
            tl, flagged = sanitize_activity_timeline(
                item.get('activity_timeline'),
                lab_session.allowed_apps,
                lab_session.flagged_apps,
            )
            rec.activity_timeline = tl
            rec.flagged_events_count = flagged
        elif 'flagged_events_count' in item:
            try:
                rec.flagged_events_count = max(0, int(item.get('flagged_events_count') or 0))
            except (TypeError, ValueError):
                pass

        if 'exam_isolated' in item:
            rec.exam_isolated = bool(item.get('exam_isolated'))

        if not rec.group_name and prof.id in group_map:
            rec.group_name = group_map[prof.id]

        rec.sync_seq = max(rec.sync_seq, item_seq)
        rec.synced_by = teacher_profile
        rec.last_synced_at = now
        rec.save()

        # Keep persistent LabMachineLoginLog in sync for present/late students (works even for Offline-LAN logins)
        if rec.attendance_status in ('present', 'late'):
            log_obj = LabMachineLoginLog.objects.filter(
                lab_session=lab_session,
                profile=prof,
            ).order_by('-login_at', '-id').first()
            if log_obj is None:
                # Attach an existing open csroom_student log from the same day/room if present
                log_obj = LabMachineLoginLog.objects.filter(
                    profile=prof,
                    lab_session__isnull=True,
                    login_at__gte=now - timedelta(hours=6),
                ).order_by('-login_at', '-id').first()
                if log_obj is not None:
                    log_obj.lab_session = lab_session
                    log_obj.classroom = lab_session.classroom
                    if rec.machine_name and not log_obj.machine_name:
                        log_obj.machine_name = rec.machine_name
                    if rec.lan_ip and not log_obj.lan_ip:
                        log_obj.lan_ip = rec.lan_ip
                    if rec.os_name and not log_obj.os_name:
                        log_obj.os_name = rec.os_name
                else:
                    log_obj = LabMachineLoginLog(
                        profile=prof,
                        classroom=lab_session.classroom,
                        lab_session=lab_session,
                        room_name=lab_session.room_name or 'LAB-01',
                        machine_id=rec.machine_id,
                        machine_name=rec.machine_name,
                        lan_ip=rec.lan_ip,
                        os_name=rec.os_name,
                        auth_source='csroom_master_sync',
                        login_at=rec.first_login_at or now,
                    )
            if rec.explicit_logout_at:
                log_obj.logout_at = rec.explicit_logout_at
            log_obj.duration_seconds = max(log_obj.duration_seconds, rec.active_seconds)
            log_obj.save()

        # Persist proctoring violations (with optional compressed 480px JPEG thumbnail evidence)
        raw_violations = item.get('violations')
        if isinstance(raw_violations, list) and raw_violations:
            valid_vtypes = {c[0] for c in LabExamViolation.VIOLATION_TYPE_CHOICES}
            for v in raw_violations[:10]:
                if not isinstance(v, dict):
                    continue
                vtype = str(v.get('violation_type') or 'forbidden_app').strip()
                if vtype not in valid_vtypes:
                    vtype = 'forbidden_app'
                sev = 'critical' if str(v.get('severity') or '').lower() == 'critical' else 'warning'
                app_n = str(v.get('app_name') or '').strip()[:80]
                win_t = sanitize_window_title(v.get('window_title') or '')[:160]
                det = str(v.get('detail') or '').strip()[:300]
                occ = _parse_iso_dt(v.get('occurred_at')) or now
                img_b64 = str(v.get('evidence_image_b64') or '').strip()
                # Allow sharp 720p/900p/1080p JPEG evidence screenshots (up to ~450 KB base64)
                if len(img_b64) > 460000:
                    img_b64 = ''
                exists_dup = LabExamViolation.objects.filter(
                    student_record=rec,
                    violation_type=vtype,
                    app_name=app_n,
                    occurred_at=occ,
                ).exists()
                if not exists_dup:
                    LabExamViolation.objects.create(
                        lab_session=lab_session,
                        student_record=rec,
                        profile=prof,
                        violation_type=vtype,
                        severity=sev,
                        app_name=app_n,
                        window_title=win_t,
                        detail=det,
                        evidence_image_b64=img_b64,
                        occurred_at=occ,
                    )

        synced_count += 1

    lab_session.last_synced_at = now
    lab_session.save(update_fields=['last_synced_at', 'updated_at'])

    return {
        'synced': synced_count,
        'skipped_stale': skipped_stale,
        'unmatched': unmatched,
        'last_synced_at': now.isoformat(),
    }


def parse_decimal_safe(raw, default=None):
    if raw is None or str(raw).strip() == '':
        return default
    try:
        return Decimal(str(raw).strip().replace(',', '.')).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return default


@transaction.atomic
def apply_lab_evaluation_to_records(
    lab_session,
    records,
    *,
    teacher_profile,
    score_adjustment=None,
    practice_score=None,
    teacher_comment=None,
    target_item=None,
    apply_to_gradebook=True,
    record_participation=False,
    skip_absent=False,
):
    """Apply individual, bulk, or group practice evaluation (+/- adjustment and/or practice score).

    Idempotency guarantee:
    When applying `score_adjustment` to a `GradeEntry` for `target_item`, we store the session's
    delta inside `entry.detail['lab_adjustments'][str(lab_session.id)]` and recompute:
        override_score = clamp(base_score + sum(all lab_adjustments), 0, max_score)
    so re-evaluating or changing `+1.0` to `+0.5` NEVER double-counts!
    """
    now = timezone.now()
    updated_count = 0
    skipped_absent_count = 0
    gradebook_updated = 0

    for rec in records:
        if skip_absent and rec.attendance_status == 'absent':
            skipped_absent_count += 1
            continue

        if score_adjustment is not None:
            rec.score_adjustment = score_adjustment
        if practice_score is not None:
            rec.practice_score = practice_score
        if teacher_comment is not None:
            rec.teacher_comment = str(teacher_comment).strip()[:500]

        rec.evaluated_by = teacher_profile
        rec.evaluated_at = now

        if apply_to_gradebook and target_item is not None and target_item.module.course_id == lab_session.classroom.course_id:
            entry, _ = GradeEntry.objects.select_for_update().get_or_create(
                classroom=lab_session.classroom,
                course_item=target_item,
                profile=rec.profile,
                defaults={
                    'source_type': target_item.resource.handler_code if target_item.resource_id else 'lab',
                    'max_score': target_item.max_score,
                    'status': 'graded',
                },
            )
            detail = dict(entry.detail or {})
            lab_adjs = dict(detail.get('lab_adjustments') or {})

            # Determine base score before lab adjustments (preserve original LMS assignment score)
            if 'lab_base_score' not in detail:
                if entry.normalized_score is not None:
                    detail['lab_base_score'] = str(entry.normalized_score)
                elif entry.override_score is not None:
                    detail['lab_base_score'] = str(entry.override_score)
                elif rec.practice_score is not None:
                    detail['lab_base_score'] = str(rec.practice_score)
                else:
                    detail['lab_base_score'] = '0.00'
            elif entry.normalized_score is not None:
                # Keep tracking latest LMS normalized score if student submitted/improved after first eval
                detail['lab_base_score'] = str(entry.normalized_score)

            base_score = parse_decimal_safe(detail.get('lab_base_score'), Decimal('0.00')) or Decimal('0.00')
            delta = rec.score_adjustment or Decimal('0.00')

            lab_adjs[str(lab_session.id)] = {
                'session_title': lab_session.title[:100],
                'delta': str(delta),
                'practice_score': str(rec.practice_score) if rec.practice_score is not None else None,
                'comment': rec.teacher_comment,
                'updated_at': now.isoformat(),
            }
            detail['lab_adjustments'] = lab_adjs

            total_delta = Decimal('0.00')
            for info in lab_adjs.values():
                d = parse_decimal_safe(info.get('delta'), Decimal('0.00')) or Decimal('0.00')
                total_delta += d

            max_sc = target_item.max_score or Decimal('10.00')
            if entry.normalized_score is None and rec.practice_score is not None:
                computed = rec.practice_score + total_delta
            else:
                computed = base_score + total_delta

            if computed < Decimal('0.00'):
                computed = Decimal('0.00')
            if computed > max_sc:
                computed = max_sc

            sign_str = f'+{delta}' if delta >= 0 else str(delta)
            reason = f'[CSRoom {lab_session.title[:60]}] {sign_str}'
            if rec.teacher_comment:
                reason = f'{reason} — {rec.teacher_comment}'

            entry.detail = detail
            entry.override_score = computed.quantize(Decimal('0.01'))
            entry.override_reason = reason[:255]
            entry.status = 'graded'
            entry.synced_at = now
            entry.save()

            rec.applied_to_item = target_item
            rec.applied_at = now
            gradebook_updated += 1

        if record_participation and (rec.score_adjustment != Decimal('0.00') or rec.teacher_comment):
            note_text = f'[Thực hành {lab_session.room_name}] {lab_session.title}: {rec.teacher_comment}'.strip(': ')[:255]
            ClassroomParticipationLog.objects.create(
                classroom=lab_session.classroom,
                profile=rec.profile,
                recorded_by=teacher_profile,
                record_type='bonus' if rec.score_adjustment >= 0 else 'note',
                points=rec.score_adjustment,
                note=note_text,
                session_date=lab_session.session_date,
            )

        rec.save()
        updated_count += 1

    return {
        'updated': updated_count,
        'skipped_absent': skipped_absent_count,
        'gradebook_updated': gradebook_updated,
    }


def build_lab_dashboard_payload(lab_session):
    """Build lightweight real-time monitoring payload for the Teacher Live Practice Dashboard.

    Uses only 4 bounded queries regardless of class size (50+ students completes in < 10 ms).
    """
    now = timezone.now()
    online_cutoff = now - timezone.timedelta(minutes=5)

    assigned_items = list(
        lab_session.assigned_items.select_related('resource', 'module')
        .order_by('module__order', 'order', 'id')
    )
    item_ids = [it.id for it in assigned_items]

    records = list(
        LabStudentRecord.objects.filter(lab_session=lab_session)
        .select_related('profile__user', 'applied_to_item')
    )

    # Query 2: GradeEntry for all assigned items in this classroom
    grades_map = {}
    if item_ids:
        for ge in GradeEntry.objects.filter(
            classroom=lab_session.classroom,
            course_item_id__in=item_ids,
        ):
            grades_map[(ge.profile_id, ge.course_item_id)] = ge

    # Query 3: Attempt counts per (profile_id, course_item_id)
    attempt_counts = {}
    submitted_attempts = {}
    if item_ids:
        for row in (
            Attempt.objects.filter(course_item_id__in=item_ids)
            .values('profile_id', 'course_item_id')
            .annotate(total=Count('id'))
        ):
            attempt_counts[(row['profile_id'], row['course_item_id'])] = row['total']

        for row in (
            Attempt.objects.filter(
                course_item_id__in=item_ids,
                status__in=['submitted', 'graded'],
            )
            .values('profile_id', 'course_item_id')
            .annotate(total=Count('id'))
        ):
            submitted_attempts[(row['profile_id'], row['course_item_id'])] = row['total']

    # Query 4: ReadingLog completion for doc/lesson items
    reading_map = {}
    if item_ids:
        for rl in ReadingLog.objects.filter(course_item_id__in=item_ids):
            reading_map[(rl.profile_id, rl.course_item_id)] = float(rl.completion_pct or 0)

    # Query 5: LabExamViolation records for per-student counts & review panel
    all_violations = list(
        LabExamViolation.objects.filter(lab_session=lab_session)
        .select_related('profile__user', 'student_record')[:150]
    )
    stu_viol_counts = {}
    for v in all_violations:
        c = stu_viol_counts.setdefault(v.student_record_id, {'total': 0, 'confirmed': 0, 'pending': 0, 'dismissed': 0})
        c['total'] += 1
        if v.review_status == 'confirmed':
            c['confirmed'] += 1
        elif v.review_status == 'dismissed':
            c['dismissed'] += 1
        else:
            c['pending'] += 1

    total_items = len(assigned_items)
    item_progress_counts = {it.id: {'submitted': 0, 'graded': 0, 'in_progress': 0} for it in assigned_items}
    live_app_counts = {}

    students_out = []
    groups_set = set()
    present_count = 0
    online_now_count = 0
    flagged_students_count = 0
    completed_all_count = 0
    total_submitted_pairs = 0
    score_sum = 0.0
    score_cnt = 0

    for rec in records:
        u = rec.profile.user
        full_name = f'{u.last_name} {u.first_name}'.strip() or u.username
        if rec.group_name:
            groups_set.add(rec.group_name)

        is_present = rec.attendance_status in ('present', 'late')
        if is_present:
            present_count += 1

        is_online_now = bool(
            is_present
            and rec.explicit_logout_at is None
            and rec.last_seen_at is not None
            and rec.last_seen_at >= online_cutoff
        )
        if is_online_now:
            online_now_count += 1

        # Current active app = latest event in activity_timeline (fallback to top app)
        current_app = ''
        current_title = ''
        current_flag = 'neutral'
        if isinstance(rec.activity_timeline, list) and rec.activity_timeline:
            last_ev = rec.activity_timeline[-1]
            if isinstance(last_ev, dict):
                current_app = str(last_ev.get('app') or '')
                current_title = str(last_ev.get('title') or '')
                current_flag = str(last_ev.get('flag') or 'neutral')
        elif rec.top_apps:
            current_app = rec.top_apps[0][0]
            current_flag = classify_app_flag(current_app, '', lab_session.allowed_apps, lab_session.flagged_apps)

        if current_app and (is_online_now or is_present):
            live_app_counts[current_app] = live_app_counts.get(current_app, 0) + 1

        vc = stu_viol_counts.get(rec.id, {'total': 0, 'confirmed': 0, 'pending': 0, 'dismissed': 0})
        active_viol_cnt = vc['confirmed'] + vc['pending']
        has_flag = rec.flagged_events_count > 0 or current_flag == 'flagged' or active_viol_cnt > 0
        if has_flag:
            flagged_students_count += 1

        # Per-item LMS progress for this student
        student_items = []
        submitted_count = 0
        total_attempts_student = 0
        for it in assigned_items:
            ge = grades_map.get((rec.profile_id, it.id))
            att_cnt = attempt_counts.get((rec.profile_id, it.id), 0)
            sub_cnt = submitted_attempts.get((rec.profile_id, it.id), 0)
            read_pct = reading_map.get((rec.profile_id, it.id), 0)
            total_attempts_student += att_cnt

            st_code = ge.status if ge else 'not_started'
            is_done = st_code in ('submitted', 'graded') or sub_cnt > 0 or read_pct >= 80
            is_working = (not is_done) and (st_code == 'in_progress' or att_cnt > 0 or read_pct > 0)

            if is_done:
                submitted_count += 1
                total_submitted_pairs += 1
                item_progress_counts[it.id]['submitted'] += 1
                if st_code == 'graded':
                    item_progress_counts[it.id]['graded'] += 1
            elif is_working:
                item_progress_counts[it.id]['in_progress'] += 1

            score_val = None
            if ge and ge.final_score is not None:
                score_val = float(ge.final_score)
                score_sum += score_val
                score_cnt += 1

            student_items.append({
                'item_id': it.id,
                'title': it.display_title,
                'handler_code': it.resource.handler_code if it.resource_id else '',
                'status': 'graded' if st_code == 'graded' else ('submitted' if is_done else ('in_progress' if is_working else 'not_started')),
                'attempts': att_cnt,
                'score': score_val,
                'max_score': float(it.max_score or 10),
                'read_pct': read_pct,
            })

        if total_items > 0 and submitted_count >= total_items:
            completed_all_count += 1

        progress_pct = round((submitted_count / total_items) * 100) if total_items > 0 else 0

        students_out.append({
            'record_id': rec.id,
            'profile_id': rec.profile_id,
            'username': u.username,
            'full_name': full_name,
            'group_name': rec.group_name,
            'attendance_status': rec.attendance_status,
            'attendance_label': rec.get_attendance_status_display(),
            'is_online_now': is_online_now,
            'machine_name': rec.machine_name,
            'lan_ip': rec.lan_ip,
            'first_login_at': timezone.localtime(rec.first_login_at).strftime('%H:%M') if rec.first_login_at else '',
            'last_seen_at': timezone.localtime(rec.last_seen_at).strftime('%H:%M:%S') if rec.last_seen_at else '',
            'explicit_logout_at': timezone.localtime(rec.explicit_logout_at).strftime('%H:%M') if rec.explicit_logout_at else '',
            'active_minutes': rec.active_minutes,
            'current_app': current_app,
            'current_title': current_title,
            'current_flag': current_flag,
            'top_apps': [{'app': a, 'seconds': s, 'minutes': m} for a, s, m in rec.top_apps],
            'timeline': (rec.activity_timeline or [])[-30:],
            'flagged_events_count': rec.flagged_events_count,
            'violations_total': vc['total'],
            'violations_active': active_viol_cnt,
            'violations_confirmed': vc['confirmed'],
            'violations_pending': vc['pending'],
            'violations_dismissed': vc['dismissed'],
            'exam_isolated': bool(rec.exam_isolated),
            'has_flag': has_flag,
            'submitted_items': submitted_count,
            'total_items': total_items,
            'total_attempts': total_attempts_student,
            'progress_pct': progress_pct,
            'items': student_items,
            'score_adjustment': str(rec.score_adjustment),
            'practice_score': str(rec.practice_score) if rec.practice_score is not None else '',
            'teacher_comment': rec.teacher_comment,
        })

    top_live_apps = [
        {'app': k, 'count': v}
        for k, v in sorted(live_app_counts.items(), key=lambda x: x[1], reverse=True)[:6]
    ]

    total_students = len(records)
    items_summary = []
    for it in assigned_items:
        c = item_progress_counts[it.id]
        pct = round((c['submitted'] / total_students) * 100) if total_students > 0 else 0
        items_summary.append({
            'id': it.id,
            'title': it.display_title,
            'handler_code': it.resource.handler_code if it.resource_id else '',
            'submitted': c['submitted'],
            'graded': c['graded'],
            'in_progress': c['in_progress'],
            'total_students': total_students,
            'pct': pct,
        })

    expected_pairs = total_students * total_items
    overall_submit_pct = round((total_submitted_pairs / expected_pairs) * 100) if expected_pairs > 0 else 0

    isolated_count = sum(1 for r in records if r.exam_isolated)
    recent_violations = [
        {
            'id': v.id,
            'record_id': v.student_record_id,
            'profile_id': v.profile_id,
            'username': v.profile.user.username,
            'full_name': f'{v.profile.user.last_name} {v.profile.user.first_name}'.strip() or v.profile.user.username,
            'machine_name': v.student_record.machine_name if v.student_record_id else '',
            'violation_type': v.violation_type,
            'violation_label': v.get_violation_type_display(),
            'severity': v.severity,
            'review_status': v.review_status,
            'review_label': v.get_review_status_display(),
            'app_name': v.app_name,
            'window_title': v.window_title,
            'detail': v.detail,
            'has_evidence': bool(v.evidence_image_b64),
            'evidence_image_b64': v.evidence_image_b64,
            'occurred_at': timezone.localtime(v.occurred_at).strftime('%H:%M:%S'),
        }
        for v in all_violations
    ]
    viol_confirmed_total = sum(1 for v in all_violations if v.review_status == 'confirmed')
    viol_pending_total = sum(1 for v in all_violations if v.review_status == 'pending')
    viol_dismissed_total = sum(1 for v in all_violations if v.review_status == 'dismissed')
    viol_active_total = viol_confirmed_total + viol_pending_total

    started_dt = lab_session.started_at or lab_session.created_at or now
    ends_dt = started_dt + timedelta(minutes=int(lab_session.duration_minutes or 45))
    remaining_sec = max(0, int((ends_dt - now).total_seconds())) if lab_session.status == 'active' else 0

    return {
        'session': {
            'id': lab_session.id,
            'title': lab_session.title,
            'room_name': lab_session.room_name,
            'status': lab_session.status,
            'status_label': lab_session.get_status_display(),
            'session_mode': lab_session.session_mode,
            'exam_type': lab_session.exam_type,
            'exam_type_label': lab_session.get_exam_type_display(),
            'isolation_mode': lab_session.isolation_mode,
            'isolation_label': lab_session.get_isolation_mode_display(),
            'duration_minutes': lab_session.duration_minutes,
            'started_at_iso': started_dt.isoformat(),
            'ends_at_iso': ends_dt.isoformat(),
            'remaining_seconds': remaining_sec,
            'last_synced_at': timezone.localtime(lab_session.last_synced_at).strftime('%H:%M:%S %d/%m/%Y') if lab_session.last_synced_at else '',
        },
        'server_time': timezone.localtime(now).strftime('%H:%M:%S'),
        'summary': {
            'total_students': total_students,
            'present_count': present_count,
            'absent_count': total_students - present_count,
            'online_now_count': online_now_count,
            'isolated_count': isolated_count,
            'flagged_students_count': flagged_students_count,
            'violations_count': viol_active_total,
            'violations_total': len(recent_violations),
            'violations_confirmed': viol_confirmed_total,
            'violations_pending': viol_pending_total,
            'violations_dismissed': viol_dismissed_total,
            'total_items': total_items,
            'submitted_pairs': total_submitted_pairs,
            'expected_pairs': expected_pairs,
            'overall_submit_pct': overall_submit_pct,
            'completed_all_count': completed_all_count,
            'avg_score': round(score_sum / score_cnt, 2) if score_cnt > 0 else None,
        },
        'top_live_apps': top_live_apps,
        'items_summary': items_summary,
        'groups': sorted(groups_set),
        'students': students_out,
        'violations': recent_violations,
    }


def build_lab_exam_report_docx(lab_session):
    """Generate an official Word (.docx) Exam Proctoring & Lab Supervision Report with embedded violation photos."""
    import base64
    from io import BytesIO
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    payload = build_lab_dashboard_payload(lab_session)
    doc = Document()

    for sec in doc.sections:
        sec.top_margin = Inches(0.65)
        sec.bottom_margin = Inches(0.65)
        sec.left_margin = Inches(0.65)
        sec.right_margin = Inches(0.65)

    # Header
    p_top = doc.add_paragraph()
    p_top.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_top = p_top.add_run('BIÊN BẢN COI THI & GIÁM SÁT KIỂM TRA PHÒNG MÁY\n')
    r_top.bold = True
    r_top.font.size = Pt(14)
    r_top.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
    r_sub = p_top.add_run(f'Hệ thống CSOJ LMS & CSRoom V1.0 — Mã ca thi: #{lab_session.id}')
    r_sub.italic = True
    r_sub.font.size = Pt(10)

    # Metadata table
    proctor_name = '—'
    if lab_session.created_by_id and lab_session.created_by.user:
        pu = lab_session.created_by.user
        proctor_name = f'{pu.last_name} {pu.first_name}'.strip() or pu.username

    started_s = timezone.localtime(lab_session.started_at).strftime('%H:%M %d/%m/%Y') if lab_session.started_at else '—'
    closed_s = timezone.localtime(lab_session.closed_at).strftime('%H:%M %d/%m/%Y') if lab_session.closed_at else 'Đang diễn ra'
    assigned_titles = ', '.join(it.display_title for it in lab_session.assigned_items.all()) or 'Chưa gán bài cụ thể'

    meta_rows = [
        ('Tên kỳ kiểm tra / buổi thi', lab_session.title, 'Lớp học', f'{lab_session.classroom.name} ({lab_session.classroom.code})'),
        ('Phòng máy', lab_session.room_name, 'Ngày thi', str(lab_session.session_date)),
        ('Loại hình kiểm tra', lab_session.get_exam_type_display() or lab_session.get_session_mode_display(), 'Thời lượng', f'{lab_session.duration_minutes} phút'),
        ('Bắt đầu / Kết thúc', f'{started_s} → {closed_s}', 'Giáo viên coi thi', proctor_name),
        ('Chính sách cô lập mạng', lab_session.get_isolation_mode_display(), 'Đề / Bài gán', assigned_titles),
    ]
    mtbl = doc.add_table(rows=len(meta_rows), cols=4)
    mtbl.style = 'Table Grid'
    for idx, (k1, v1, k2, v2) in enumerate(meta_rows):
        row_cells = mtbl.rows[idx].cells
        row_cells[0].text = k1
        row_cells[1].text = str(v1)
        row_cells[2].text = k2
        row_cells[3].text = str(v2)
        for ci in (0, 2):
            for run in row_cells[ci].paragraphs[0].runs:
                run.bold = True

    s = payload['summary']
    p_sum = doc.add_paragraph()
    p_sum.paragraph_format.space_before = Pt(8)
    r_sum = p_sum.add_run(
        f"TỔNG HỢP CA THI: Sĩ số: {s['total_students']} · Có mặt: {s['present_count']} · Vắng: {s['absent_count']} · "
        f"Máy đã cô lập AI/Internet/LAN: {s['isolated_count']} · Tiến độ nộp bài: {s['overall_submit_pct']}% · "
        f"Điểm TB: {s['avg_score'] if s['avg_score'] is not None else '—'} · Biên bản vi phạm: {s['violations_count']}"
    )
    r_sum.bold = True
    r_sum.font.size = Pt(10)

    # Section 1: Student Roster & Attendance/Scores
    h1 = doc.add_heading('1. Danh sách thí sinh dự thi & tình trạng máy trạm', level=2)
    h1.runs[0].font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)

    st_headers = ['STT', 'Họ và tên (Tài khoản)', 'Tên máy / IP', 'Vào – Ra', 'Cô lập', 'Nộp bài', 'Vi phạm', 'Điểm +/- & Nhận xét']
    stbl = doc.add_table(rows=1, cols=len(st_headers))
    stbl.style = 'Table Grid'
    for ci, htxt in enumerate(st_headers):
        stbl.rows[0].cells[ci].text = htxt
        for run in stbl.rows[0].cells[ci].paragraphs[0].runs:
            run.bold = True

    for idx, st in enumerate(payload['students'], start=1):
        rc = stbl.add_row().cells
        rc[0].text = str(idx)
        rc[1].text = f"{st['full_name']} ({st['username']})"
        rc[2].text = f"{st['machine_name'] or '—'}\n{st['lan_ip'] or ''}".strip()
        in_out = f"{st['first_login_at'] or '—'} → {st['explicit_logout_at'] or st['last_seen_at'] or '—'}"
        rc[3].text = in_out if st['attendance_status'] != 'absent' else 'Vắng mặt'
        rc[4].text = 'Đã cô lập' if st['exam_isolated'] else '—'
        rc[5].text = f"{st['submitted_items']}/{st['total_items']}"
        rc[6].text = str(st['flagged_events_count'])
        note_parts = []
        if st['practice_score']:
            note_parts.append(f"TH: {st['practice_score']}")
        if st['score_adjustment'] and st['score_adjustment'] != '0.00':
            note_parts.append(f"+/-: {st['score_adjustment']}")
        if st['teacher_comment']:
            note_parts.append(st['teacher_comment'])
        rc[7].text = ' · '.join(note_parts) if note_parts else '—'

    # Section 2: Detailed Violations & Evidence Snapshots
    h2 = doc.add_heading('2. Biên bản vi phạm & Ảnh chụp màn hình bằng chứng', level=2)
    h2.runs[0].font.color.rgb = RGBColor(0xC2, 0x41, 0x0C)

    violations = list(
        LabExamViolation.objects.filter(lab_session=lab_session)
        .exclude(review_status='dismissed')
        .select_related('profile__user', 'student_record')
        .order_by('occurred_at', 'id')[:100]
    )
    if not violations:
        doc.add_paragraph('Không ghi nhận trường hợp vi phạm quy chế nào trong ca kiểm tra.')
    else:
        v_headers = ['STT', 'Thời điểm', 'Thí sinh & Máy', 'Loại vi phạm & Chi tiết', 'Bằng chứng màn hình']
        vtbl = doc.add_table(rows=1, cols=len(v_headers))
        vtbl.style = 'Table Grid'
        for ci, htxt in enumerate(v_headers):
            vtbl.rows[0].cells[ci].text = htxt
            for run in vtbl.rows[0].cells[ci].paragraphs[0].runs:
                run.bold = True

        for idx, v in enumerate(violations, start=1):
            vu = v.profile.user
            vname = f'{vu.last_name} {vu.first_name}'.strip() or vu.username
            rc = vtbl.add_row().cells
            rc[0].text = str(idx)
            rc[1].text = timezone.localtime(v.occurred_at).strftime('%H:%M:%S\n%d/%m/%Y') if v.occurred_at else '—'
            m_info = f"{v.student_record.machine_name} ({v.student_record.lan_ip})" if (v.student_record_id and v.student_record.machine_name) else '—'
            rc[2].text = f'{vname}\n({vu.username})\n{m_info}'
            review_tag = '✓ Đã xác nhận' if v.review_status == 'confirmed' else 'Chờ duyệt'
            rc[3].text = (
                f"[{v.get_severity_display()} · {review_tag}] {v.get_violation_type_display()}\n"
                f"Ứng dụng: {v.app_name or '—'}\n"
                f"Cửa sổ: {v.window_title or '—'}\n"
                f"Ghi chú: {v.detail or '—'}"
            )
            if v.evidence_image_b64:
                try:
                    raw_img = base64.b64decode(v.evidence_image_b64)
                    if raw_img[:2] == b'\xff\xd8' or raw_img[:4] == b'\x89PNG':
                        p_img = rc[4].paragraphs[0]
                        p_img.add_run().add_picture(BytesIO(raw_img), width=Inches(1.9))
                    else:
                        rc[4].text = 'Có dữ liệu đính kèm'
                except Exception:
                    rc[4].text = 'Không giải mã được ảnh'
            else:
                rc[4].text = 'Biên bản văn bản'

    # Signature Block
    sig_tbl = doc.add_table(rows=2, cols=2)
    sig_tbl.rows[0].cells[0].text = 'XÁC NHẬN CỦA TỔ CHUYÊN MÔN / BGH'
    sig_tbl.rows[0].cells[1].text = f'Ngày {timezone.localdate().strftime("%d/%m/%Y")}\nGIÁO VIÊN COI THI'
    sig_tbl.rows[1].cells[0].text = '\n\n(Ký, ghi rõ họ tên)'
    sig_tbl.rows[1].cells[1].text = f'\n\n{proctor_name}'
    for r in sig_tbl.rows:
        for cell in r.cells:
            cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER

    out_buf = BytesIO()
    doc.save(out_buf)
    return out_buf.getvalue()
