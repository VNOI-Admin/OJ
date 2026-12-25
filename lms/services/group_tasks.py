"""Group Assignment Lifecycle Engine: Auto-Split (Excluding Absent Students), Snapshot Per-Item Groups,
Team Read Access, Member Check-In, and Mandatory Teacher Post-Submission Audit -> GradeEntry Sync.
"""

from decimal import Decimal, ROUND_HALF_UP
import math
import random

from django.db import transaction
from django.utils import timezone

from lms.models import (
    Attempt,
    ClassEnrollment,
    ClassGroup,
    ClassroomParticipationLog,
    CourseItemGroup,
    CourseItemGroupMember,
    GradeEntry,
    GroupingSession,
)

GROUP_TASK_SUPPORTED_HANDLERS = frozenset({
    'assignment',
    'web_project',
    'code_exercise',
    'html_ai',
    'quiz',
    'english_listening',
    'english_speaking',
})


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def is_group_task(course_item):
    """Return True if `course_item` has Group Assignment mode enabled."""
    if not course_item:
        return False
    return bool((course_item.config or {}).get('is_group_task', False))


def get_group_task_settings(course_item):
    cfg = (course_item.config or {}) if course_item else {}
    raw_absent = cfg.get('group_absent_ids')
    absent_ids = []
    if isinstance(raw_absent, list):
        for x in raw_absent:
            try:
                absent_ids.append(int(x))
            except (TypeError, ValueError):
                pass
    policy = str(cfg.get('group_submit_policy') or 'any_member').strip()
    if policy not in ('any_member', 'leader_only'):
        policy = 'any_member'
    return {
        'is_group_task': bool(cfg.get('is_group_task', False)),
        'submit_policy': policy,
        'allow_solo_fallback': bool(cfg.get('group_allow_solo_fallback', False)),
        'absent_ids_explicit': raw_absent is not None,
        'absent_profile_ids': sorted(set(absent_ids)),
    }


def get_classroom_today_absent_ids(classroom):
    """Fetch profile IDs already marked `absent` today on the Classroom Live Teaching board."""
    if not classroom:
        return []
    today = timezone.localdate()
    return sorted(set(
        ClassroomParticipationLog.objects.filter(
            classroom=classroom,
            session_date=today,
            record_type='absent',
        ).values_list('profile_id', flat=True)
    ))


def get_effective_absent_ids(course_item):
    """Return effective absent profile IDs for `course_item` (item override if saved, else today's attendance)."""
    st = get_group_task_settings(course_item)
    if st['absent_ids_explicit']:
        return st['absent_profile_ids']
    classroom = course_item.classroom if course_item else None
    return get_classroom_today_absent_ids(classroom)


def _active_classroom_students(course_item):
    classroom = course_item.classroom if course_item else None
    if not classroom:
        return []
    return list(
        ClassEnrollment.objects.filter(
            classroom=classroom,
            role='student',
            status='active',
        ).select_related('profile__user').order_by('profile__user__last_name', 'profile__user__first_name', 'profile__user__username')
    )


@transaction.atomic
def save_item_absent_ids(course_item, absent_profile_ids):
    """Persist absent student IDs for `course_item` and IMMEDIATELY remove any absent student from task groups."""
    clean_ids = sorted({int(x) for x in (absent_profile_ids or []) if str(x).isdigit()})
    cfg = dict(course_item.config or {})
    cfg['group_absent_ids'] = clean_ids
    course_item.config = cfg
    course_item.save(update_fields=['config', 'updated_at'])

    removed_count = 0
    if clean_ids:
        memberships = list(
            CourseItemGroupMember.objects.select_related('group').filter(
                course_item=course_item,
                profile_id__in=clean_ids,
            )
        )
        affected_groups = set()
        for mem in memberships:
            grp = mem.group
            affected_groups.add(grp)
            mem.delete()
            removed_count += 1
        for grp in affected_groups:
            if grp.leader_id in clean_ids:
                first_left = grp.memberships.order_by('role', 'id').first()
                grp.leader = first_left.profile if first_left else None
                if first_left and first_left.role != 'leader':
                    first_left.role = 'leader'
                    first_left.save(update_fields=['role', 'updated_at'])
            if grp.attempts.filter(status='graded').exists():
                grp.membership_changed_after_approval = True
            grp.save(update_fields=['leader', 'membership_changed_after_approval', 'updated_at'])

    return {'absent_ids': clean_ids, 'removed_from_groups': removed_count}


@transaction.atomic
def auto_split_item_groups(
    course_item,
    *,
    mode='by_group_count',
    value=4,
    prefix='Nhóm',
    absent_profile_ids=None,
    acting_user=None,
    save_history=True,
):
    """Auto-split ONLY present (non-absent) classroom students into balanced CourseItemGroups.

    Absent students are STRICTLY excluded from all groups so no group is left short-handed.
    """
    if absent_profile_ids is not None:
        res_abs = save_item_absent_ids(course_item, absent_profile_ids)
        absent_set = set(res_abs['absent_ids'])
    else:
        absent_set = set(get_effective_absent_ids(course_item))

    enrollments = _active_classroom_students(course_item)
    present_profiles = [e.profile for e in enrollments if e.profile_id not in absent_set]
    absent_profiles = [e.profile for e in enrollments if e.profile_id in absent_set]

    if not present_profiles:
        return {
            'ok': False,
            'error': 'Không có học sinh nào có mặt để chia nhóm (tất cả đều đang đánh dấu vắng hoặc lớp chưa có học sinh).',
            'groups_created': 0,
            'present_count': 0,
            'absent_count': len(absent_profiles),
        }

    # Enable group task mode automatically on the CourseItem
    cfg = dict(course_item.config or {})
    cfg['is_group_task'] = True
    cfg['group_absent_ids'] = sorted(absent_set)
    course_item.config = cfg
    course_item.save(update_fields=['config', 'updated_at'])

    # Replace existing groups cleanly (preserve any historical Attempt rows via SET_NULL)
    course_item.task_groups.all().delete()

    shuffled = list(present_profiles)
    random.shuffle(shuffled)
    n = len(shuffled)
    val = max(1, int(value or 1))
    if mode == 'by_group_size':
        num_groups = max(1, math.ceil(n / val))
    else:
        num_groups = max(1, min(val, n))

    buckets = [[] for _ in range(num_groups)]
    for idx, prof in enumerate(shuffled):
        buckets[idx % num_groups].append(prof)

    clean_prefix = (prefix or 'Nhóm').strip()[:40] or 'Nhóm'
    session_obj = None
    classroom = course_item.classroom

    if save_history and acting_user and getattr(acting_user, 'profile', None):
        groups_payload = []
        for g_idx, members in enumerate(buckets, start=1):
            groups_payload.append({
                'name': f'{clean_prefix} {g_idx}',
                'members': [
                    {
                        'name': (p.user.get_full_name() or p.user.username),
                        'username': p.user.username,
                        'profile_id': p.id,
                    }
                    for p in members
                ],
            })
        session_obj = GroupingSession.objects.create(
            owner=acting_user.profile,
            classroom=classroom,
            title=f'Chia nhóm bài: {course_item.display_title}'[:200],
            source_label=(classroom.name if classroom else 'Lớp học')[:120],
            split_mode='by_group_size' if mode == 'by_group_size' else 'by_group_count',
            split_value=val,
            total_students=n,
            groups_data=groups_payload,
            note=f'Loại trừ {len(absent_profiles)} HS vắng' if absent_profiles else '',
        )

    created_groups = []
    for g_idx, members in enumerate(buckets, start=1):
        if not members:
            continue
        leader_prof = members[0]
        grp = CourseItemGroup.objects.create(
            course_item=course_item,
            name=f'{clean_prefix} {g_idx}',
            leader=leader_prof,
            source_session=session_obj,
            order=g_idx,
        )
        for m_idx, prof in enumerate(members):
            CourseItemGroupMember.objects.create(
                group=grp,
                course_item=course_item,
                profile=prof,
                role='leader' if m_idx == 0 else 'member',
                participation_status='present',
                contribution_pct=100,
                approval_status='pending',
            )
        created_groups.append(grp)

    return {
        'ok': True,
        'groups_created': len(created_groups),
        'present_count': n,
        'absent_count': len(absent_profiles),
        'session_id': session_obj.id if session_obj else None,
    }


@transaction.atomic
def import_groups_from_session(course_item, session, *, absent_profile_ids=None):
    """Apply a saved GroupingSession onto `course_item`, strictly skipping absent students."""
    if absent_profile_ids is not None:
        res_abs = save_item_absent_ids(course_item, absent_profile_ids)
        absent_set = set(res_abs['absent_ids'])
    else:
        absent_set = set(get_effective_absent_ids(course_item))

    enrollments = _active_classroom_students(course_item)
    by_pid = {e.profile_id: e.profile for e in enrollments}
    by_uname = {e.profile.user.username.lower(): e.profile for e in enrollments}
    by_name = {(e.profile.user.get_full_name() or '').strip().lower(): e.profile for e in enrollments if (e.profile.user.get_full_name() or '').strip()}

    cfg = dict(course_item.config or {})
    cfg['is_group_task'] = True
    cfg['group_absent_ids'] = sorted(absent_set)
    course_item.config = cfg
    course_item.save(update_fields=['config', 'updated_at'])

    course_item.task_groups.all().delete()
    used_pids = set()
    created_groups = 0
    assigned_students = 0
    skipped_absent = 0

    for g_idx, g_data in enumerate((session.groups_data or []), start=1):
        if not isinstance(g_data, dict):
            continue
        g_name = str(g_data.get('name') or f'Nhóm {g_idx}').strip()[:120]
        matched_profiles = []
        for m in (g_data.get('members') or []):
            prof = None
            if isinstance(m, dict):
                pid = m.get('profile_id')
                uname = str(m.get('username') or '').strip().lower()
                nm = str(m.get('name') or '').strip().lower()
                if pid and int(pid) in by_pid:
                    prof = by_pid[int(pid)]
                elif uname and uname in by_uname:
                    prof = by_uname[uname]
                elif nm and nm in by_name:
                    prof = by_name[nm]
            elif isinstance(m, str):
                nm = m.strip().lower()
                prof = by_uname.get(nm) or by_name.get(nm)

            if not prof or prof.id in used_pids:
                continue
            if prof.id in absent_set:
                skipped_absent += 1
                continue
            used_pids.add(prof.id)
            matched_profiles.append(prof)

        if not matched_profiles:
            continue
        grp = CourseItemGroup.objects.create(
            course_item=course_item,
            name=g_name,
            leader=matched_profiles[0],
            source_session=session,
            order=g_idx,
        )
        for m_idx, prof in enumerate(matched_profiles):
            CourseItemGroupMember.objects.create(
                group=grp,
                course_item=course_item,
                profile=prof,
                role='leader' if m_idx == 0 else 'member',
                participation_status='present',
                contribution_pct=100,
                approval_status='pending',
            )
            assigned_students += 1
        created_groups += 1

    return {
        'ok': created_groups > 0,
        'groups_created': created_groups,
        'assigned_students': assigned_students,
        'skipped_absent': skipped_absent,
    }


@transaction.atomic
def import_groups_from_class_groups(course_item, *, absent_profile_ids=None):
    """Clone existing Classroom `ClassGroup` definitions into `CourseItemGroup`, excluding absent students."""
    classroom = course_item.classroom
    if not classroom:
        return {'ok': False, 'groups_created': 0, 'assigned_students': 0, 'skipped_absent': 0}

    if absent_profile_ids is not None:
        res_abs = save_item_absent_ids(course_item, absent_profile_ids)
        absent_set = set(res_abs['absent_ids'])
    else:
        absent_set = set(get_effective_absent_ids(course_item))

    active_pids = {e.profile_id for e in _active_classroom_students(course_item)}
    cfg = dict(course_item.config or {})
    cfg['is_group_task'] = True
    cfg['group_absent_ids'] = sorted(absent_set)
    course_item.config = cfg
    course_item.save(update_fields=['config', 'updated_at'])

    course_item.task_groups.all().delete()
    used_pids = set()
    created_groups = 0
    assigned_students = 0
    skipped_absent = 0

    for g_idx, cg in enumerate(ClassGroup.objects.filter(classroom=classroom).prefetch_related('members__user').order_by('name', 'id'), start=1):
        members = []
        for prof in cg.members.all():
            if prof.id not in active_pids or prof.id in used_pids:
                continue
            if prof.id in absent_set:
                skipped_absent += 1
                continue
            used_pids.add(prof.id)
            members.append(prof)
        if not members:
            continue
        grp = CourseItemGroup.objects.create(
            course_item=course_item,
            name=cg.name[:120],
            leader=members[0],
            order=g_idx,
        )
        for m_idx, prof in enumerate(members):
            CourseItemGroupMember.objects.create(
                group=grp,
                course_item=course_item,
                profile=prof,
                role='leader' if m_idx == 0 else 'member',
                participation_status='present',
                contribution_pct=100,
                approval_status='pending',
            )
            assigned_students += 1
        created_groups += 1

    return {
        'ok': created_groups > 0,
        'groups_created': created_groups,
        'assigned_students': assigned_students,
        'skipped_absent': skipped_absent,
    }


@transaction.atomic
def move_student_to_item_group(course_item, profile, target_group=None, *, set_as_leader=False):
    """Move a student into `target_group` (or unassign if None), automatically clearing absent mark if assigned."""
    existing = CourseItemGroupMember.objects.select_related('group').filter(
        course_item=course_item, profile=profile,
    ).first()
    old_group = existing.group if existing else None

    if target_group is None:
        if existing:
            existing.delete()
            if old_group:
                if old_group.leader_id == profile.id:
                    nxt = old_group.memberships.order_by('role', 'id').first()
                    old_group.leader = nxt.profile if nxt else None
                    if nxt and nxt.role != 'leader':
                        nxt.role = 'leader'
                        nxt.save(update_fields=['role', 'updated_at'])
                if old_group.attempts.filter(status='graded').exists():
                    old_group.membership_changed_after_approval = True
                old_group.save(update_fields=['leader', 'membership_changed_after_approval', 'updated_at'])
        return None

    # Remove from absent list if student is being explicitly placed into a group (e.g. arrived late!)
    cfg = dict(course_item.config or {})
    abs_ids = [int(x) for x in (cfg.get('group_absent_ids') or []) if str(x).isdigit() and int(x) != profile.id]
    if 'group_absent_ids' in cfg:
        cfg['group_absent_ids'] = abs_ids
        course_item.config = cfg
        course_item.save(update_fields=['config', 'updated_at'])

    if existing:
        if existing.group_id != target_group.id:
            if old_group and old_group.attempts.filter(status='graded').exists():
                old_group.membership_changed_after_approval = True
                old_group.save(update_fields=['membership_changed_after_approval', 'updated_at'])
            existing.group = target_group
            existing.role = 'leader' if set_as_leader else 'member'
            existing.approval_status = 'pending'
            existing.save(update_fields=['group', 'role', 'approval_status', 'updated_at'])
            if old_group and old_group.leader_id == profile.id:
                nxt = old_group.memberships.order_by('role', 'id').first()
                old_group.leader = nxt.profile if nxt else None
                old_group.save(update_fields=['leader', 'updated_at'])
        elif set_as_leader:
            existing.role = 'leader'
            existing.save(update_fields=['role', 'updated_at'])
        mem = existing
    else:
        mem = CourseItemGroupMember.objects.create(
            group=target_group,
            course_item=course_item,
            profile=profile,
            role='leader' if (set_as_leader or not target_group.leader_id) else 'member',
            participation_status='present',
            contribution_pct=100,
            approval_status='pending',
        )

    if set_as_leader or not target_group.leader_id:
        target_group.memberships.exclude(pk=mem.pk).filter(role='leader').update(role='member')
        mem.role = 'leader'
        mem.save(update_fields=['role', 'updated_at'])
        target_group.leader = profile

    if target_group.attempts.filter(status='graded').exists():
        target_group.membership_changed_after_approval = True
    target_group.save(update_fields=['leader', 'membership_changed_after_approval', 'updated_at'])
    return mem


def get_student_task_group(course_item, profile):
    """Return the CourseItemGroup that `profile` belongs to for `course_item`, or None."""
    if not course_item or not profile or not is_group_task(course_item):
        return None
    mem = CourseItemGroupMember.objects.select_related('group', 'group__leader__user').filter(
        course_item=course_item,
        profile=profile,
    ).first()
    return mem.group if mem else None


def check_student_can_submit_group_task(course_item, profile):
    """Return `(can_submit: bool, task_group_or_none, block_reason: str)` for a student submitting `course_item`."""
    if not is_group_task(course_item):
        return True, None, ''

    st = get_group_task_settings(course_item)
    absent_ids = set(get_effective_absent_ids(course_item))
    if profile and profile.id in absent_ids:
        return (
            False,
            None,
            'Bạn đang được đánh dấu Vắng ở bài tập nhóm này nên chưa được xếp nhóm. '
            'Hãy báo giáo viên nếu bạn đã có mặt để được xếp nhóm bổ sung.',
        )

    mem = CourseItemGroupMember.objects.select_related('group', 'group__leader__user').filter(
        course_item=course_item, profile=profile,
    ).first() if profile else None

    if not mem:
        if st['allow_solo_fallback']:
            return True, None, ''
        return (
            False,
            None,
            'Bài tập này thực hiện theo nhóm và bạn chưa được xếp vào nhóm nào. '
            'Vui lòng báo giáo viên xếp nhóm trước khi nộp bài.',
        )

    grp = mem.group
    if st['submit_policy'] == 'leader_only' and mem.role != 'leader':
        leader_lbl = (
            (grp.leader.user.get_full_name() or grp.leader.user.username)
            if grp.leader_id else 'Nhóm trưởng'
        )
        return (
            False,
            grp,
            f'Chế độ bài nhóm chỉ cho phép Nhóm trưởng ({leader_lbl}) đại diện nộp bài cho {grp.name}. '
            f'Bạn vẫn có thể xem toàn bộ bài nộp & kết quả của nhóm ngay bên dưới.',
        )

    return True, grp, ''


def get_group_task_student_context(course_item, profile):
    """Build complete UI context for a student viewing a Group Task (teammates, group attempts, submit rights)."""
    if not course_item or not is_group_task(course_item):
        return {'is_group_task': False}

    can_sub, grp, block_reason = check_student_can_submit_group_task(course_item, profile)
    absent_ids = set(get_effective_absent_ids(course_item))
    is_marked_absent = bool(profile and profile.id in absent_ids)

    members = []
    group_attempts = []
    my_membership = None
    if grp:
        members = list(grp.memberships.select_related('profile__user').order_by('role', 'profile__user__username'))
        my_membership = next((m for m in members if profile and m.profile_id == profile.id), None)
        group_attempts = list(
            Attempt.objects.filter(course_item=course_item, task_group=grp)
            .select_related('profile__user')
            .order_by('-attempt_number', '-id')
        )

    return {
        'is_group_task': True,
        'task_group': grp,
        'group_members': members,
        'my_membership': my_membership,
        'group_attempts': group_attempts,
        'latest_group_attempt': group_attempts[0] if group_attempts else None,
        'group_can_submit': can_sub,
        'group_block_reason': block_reason,
        'is_marked_absent': is_marked_absent,
        'submit_policy': get_group_task_settings(course_item)['submit_policy'],
    }


def parse_member_checkin_from_post(post_data, task_group):
    """Parse student representative's optional member participation self-report (for teacher audit reference ONLY)."""
    if not task_group:
        return []
    entries = []
    for mem in task_group.memberships.select_related('profile__user').order_by('role', 'profile__user__username'):
        pid = str(mem.profile_id)
        present = post_data.get(f'grp_checkin_present_{pid}') in ('1', 'on', 'true', None)
        # Only treat as explicit unchecked if form actually sent the checkin marker
        if post_data.get('grp_checkin_submitted') == '1':
            present = post_data.get(f'grp_checkin_present_{pid}') in ('1', 'on', 'true')
        role_note = (post_data.get(f'grp_checkin_note_{pid}') or '').strip()[:150]
        entries.append({
            'profile_id': mem.profile_id,
            'username': mem.profile.user.username,
            'full_name': mem.profile.user.get_full_name() or mem.profile.user.username,
            'reported_present': present,
            'role_note': role_note,
        })
    return entries


def get_group_audit_summary(course_item):
    """Summary counters for teacher dashboard (groups, absent students, unassigned students, pending audit)."""
    enrollments = _active_classroom_students(course_item)
    absent_set = set(get_effective_absent_ids(course_item))
    assigned_pids = set(
        CourseItemGroupMember.objects.filter(course_item=course_item).values_list('profile_id', flat=True)
    )
    unassigned_students = [
        e.profile for e in enrollments
        if e.profile_id not in absent_set and e.profile_id not in assigned_pids
    ]
    absent_students = [e.profile for e in enrollments if e.profile_id in absent_set]
    group_count = course_item.task_groups.count()
    pending_audit_attempts = Attempt.objects.filter(
        course_item=course_item,
        task_group__isnull=False,
        status__in=('submitted', 'graded'),
    ).exclude(result_detail__group_approved=True).count()
    return {
        'group_count': group_count,
        'absent_students': absent_students,
        'absent_count': len(absent_students),
        'unassigned_students': unassigned_students,
        'unassigned_count': len(unassigned_students),
        'pending_audit_count': pending_audit_attempts,
    }


@transaction.atomic
def approve_group_attempt_grades(
    attempt,
    *,
    group_score,
    group_feedback='',
    member_decisions=None,
    acting_user=None,
):
    """Mandatory Teacher Post-Submission Audit: approve group score & distribute to verified group members.

    `member_decisions` maps `profile_id (int)` -> dict:
      {
        'participation_status': 'present' | 'partial' | 'absent',
        'contribution_pct': 0..100,
        'individual_score': Decimal or None,
        'excuse_if_absent': bool,
        'member_note': str,
      }
    If `member_decisions` is None (e.g. 1-click approve 100%), all current group members default to present @ 100%.
    """
    course_item = attempt.course_item
    classroom = course_item.classroom
    task_group = attempt.task_group
    if not task_group:
        return False, 'Bài nộp này không gắn với nhóm nào.'

    max_sc = course_item.max_score if (course_item.max_score and course_item.max_score > 0) else Decimal('10.00')
    g_score = max(Decimal('0.00'), min(max_sc, _q2(group_score)))
    now = timezone.now()
    approver_profile = getattr(acting_user, 'profile', None) if acting_user else None

    detail = dict(attempt.result_detail or {})
    detail['teacher_feedback'] = (group_feedback or '').strip()
    detail['graded_by'] = getattr(acting_user, 'username', '') or 'teacher'
    detail['group_approved'] = True
    detail['group_approved_at'] = now.isoformat()
    detail['group_name'] = task_group.name
    detail['group_score'] = str(g_score)

    attempt.score = g_score
    attempt.max_score = max_sc
    attempt.status = 'graded'
    attempt.result_detail = detail
    attempt.save(update_fields=['score', 'max_score', 'status', 'result_detail', 'updated_at'])

    decisions = member_decisions or {}
    members = list(task_group.memberships.select_related('profile__user').order_by('role', 'profile__user__username'))
    approved_count = 0
    excluded_count = 0

    for mem in members:
        dec = decisions.get(mem.profile_id) or decisions.get(str(mem.profile_id)) or {}
        part_st = str(dec.get('participation_status') or 'present').strip()
        if part_st not in ('present', 'partial', 'absent'):
            part_st = 'present'
        try:
            pct = max(0, min(100, int(dec.get('contribution_pct', 100 if part_st == 'present' else (0 if part_st == 'absent' else 50)))))
        except (TypeError, ValueError):
            pct = 100 if part_st == 'present' else 0
        excuse_if_absent = bool(dec.get('excuse_if_absent', False))
        member_note = str(dec.get('member_note') or '').strip()[:255]

        indiv_raw = dec.get('individual_score')
        indiv_val = None
        if indiv_raw not in (None, ''):
            try:
                indiv_val = max(Decimal('0.00'), min(max_sc, _q2(indiv_raw)))
            except Exception:
                indiv_val = None

        mem.participation_status = part_st
        mem.contribution_pct = 0 if part_st == 'absent' else pct
        mem.individual_score = indiv_val
        mem.member_note = member_note
        mem.approved_by = approver_profile
        mem.approved_at = now

        if part_st == 'absent' and excuse_if_absent:
            mem.approval_status = 'excluded'
            mem.approved_score = None
            mem.save()
            excluded_count += 1
            if classroom:
                GradeEntry.objects.update_or_create(
                    course_item=course_item,
                    profile=mem.profile,
                    defaults={
                        'classroom': classroom,
                        'source_type': course_item.resource.handler_code,
                        'raw_score': None,
                        'max_score': max_sc,
                        'normalized_score': None,
                        'is_excused': True,
                        'status': 'graded',
                        'is_late': attempt.is_late,
                        'completed_at': attempt.submitted_at or now,
                        'synced_at': now,
                        'detail': {
                            'group_id': task_group.id,
                            'group_name': task_group.name,
                            'group_attempt_id': attempt.id,
                            'group_score': str(g_score),
                            'participation_status': 'absent',
                            'contribution_pct': 0,
                            'group_approved': True,
                            'approved_by': detail['graded_by'],
                            'member_note': member_note,
                        },
                    },
                )
            continue

        if part_st == 'absent':
            final_pts = Decimal('0.00')
            mem.approval_status = 'excluded'
            excluded_count += 1
        elif indiv_val is not None:
            final_pts = indiv_val
            mem.approval_status = 'approved'
            approved_count += 1
        else:
            final_pts = _q2(g_score * Decimal(pct) / Decimal('100'))
            mem.approval_status = 'approved'
            approved_count += 1

        mem.approved_score = final_pts
        mem.save()

        if classroom:
            GradeEntry.objects.update_or_create(
                course_item=course_item,
                profile=mem.profile,
                defaults={
                    'classroom': classroom,
                    'source_type': course_item.resource.handler_code,
                    'raw_score': final_pts,
                    'max_score': max_sc,
                    'normalized_score': final_pts,
                    'is_excused': False,
                    'status': 'graded',
                    'is_late': attempt.is_late,
                    'completed_at': attempt.submitted_at or now,
                    'synced_at': now,
                    'detail': {
                        'group_id': task_group.id,
                        'group_name': task_group.name,
                        'group_attempt_id': attempt.id,
                        'group_score': str(g_score),
                        'participation_status': part_st,
                        'contribution_pct': mem.contribution_pct,
                        'group_approved': True,
                        'approved_by': detail['graded_by'],
                        'member_note': member_note,
                    },
                },
            )

    if task_group.membership_changed_after_approval:
        task_group.membership_changed_after_approval = False
        task_group.save(update_fields=['membership_changed_after_approval', 'updated_at'])

    return True, (
        f'Đã hậu kiểm & duyệt điểm {task_group.name} ({g_score}/{max_sc}đ): '
        f'gán điểm cho {approved_count} thành viên'
        + (f', loại trừ/miễn {excluded_count} em vắng.' if excluded_count else '.')
    )
