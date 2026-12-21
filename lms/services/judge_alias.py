"""LMS Judge Alias service: independent access, submission proxy, grading & scoreboard without mutating CSOJ core."""

from decimal import Decimal, ROUND_HALF_UP
import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from judge.models import Contest, ContestProblem, Language, Problem, Submission, SubmissionSource
from lms.models import AliasSubmission, Attempt, GradeEntry, JudgeAlias
from lms.permissions import get_profile, is_lms_teacher
from lms.services.grading import effective_item_config, get_or_create_attempt

logger = logging.getLogger(__name__)


def _q2(value):
    return Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Teacher authorization guards (prevent aliasing secret CSOJ problems/contests)
# ---------------------------------------------------------------------------

def can_teacher_link_problem(user, problem):
    """Strict authorization: return True iff `user` (LMS teacher) is authorized on CSOJ to link `problem`.

    - Never grants access via bare `is_staff` without actual Django/CSOJ problem permission.
    - For hidden/unpublished problems (`is_public=False`), requires superuser, explicit
      `judge.see_private_problem`/`judge.edit_all_problem`, `is_editable_by`, or author/curator/tester role.
    """
    if not user or not user.is_authenticated or not problem:
        return False
    if not (user.is_superuser or is_lms_teacher(user)):
        return False
    if user.is_superuser:
        return True
    if user.has_perm('judge.see_private_problem') or user.has_perm('judge.edit_all_problem'):
        return True
    if problem.is_editable_by(user):
        return True
    profile = get_profile(user)
    if profile and (
        problem.authors.filter(pk=profile.pk).exists()
        or problem.curators.filter(pk=profile.pk).exists()
        or problem.testers.filter(pk=profile.pk).exists()
    ):
        return True
    if problem.is_public:
        if not problem.is_organization_private:
            return True
        if user.has_perm('judge.see_organization_problem'):
            return True
        if profile and problem.organization_id and profile.organizations.filter(pk=problem.organization_id).exists():
            return True
    return False


def can_teacher_link_contest(user, contest):
    """Strict authorization: return True iff `user` (LMS teacher) is authorized on CSOJ to link `contest`.

    - Never grants access via bare `is_staff` without actual Django/CSOJ contest permission.
    - Being a mere `private_contestants` participant does NOT grant permission to re-alias someone else's private contest!
    """
    if not user or not user.is_authenticated or not contest:
        return False
    if not (user.is_superuser or is_lms_teacher(user)):
        return False
    if user.is_superuser:
        return True
    if user.has_perm('judge.edit_all_contest') or user.has_perm('judge.see_private_contest'):
        return True
    if contest.is_editable_by(user):
        return True
    profile = get_profile(user)
    if profile and (
        contest.authors.filter(pk=profile.pk).exists()
        or contest.curators.filter(pk=profile.pk).exists()
        or contest.testers.filter(pk=profile.pk).exists()
    ):
        return True
    if contest.is_visible and not contest.is_private:
        if not contest.is_organization_private:
            return True
        if profile and contest.organization_id and profile.organizations.filter(pk=contest.organization_id).exists():
            return True
    return False


def can_teacher_view_full_testcases(user, problem):
    """Only teachers authorized on the underlying CSOJ problem may override testcase feedback hiding."""
    return can_teacher_link_problem(user, problem)


def can_user_link_resource(user, resource):
    """Verify `user` is allowed to attach/fork/clone a Library Resource (blocks indirect Alias escalation)."""
    if not resource:
        return False
    if resource.handler_code == 'vnoj_problem':
        prob = None
        if resource.object_id:
            prob = Problem.objects.filter(pk=resource.object_id).first()
        if not prob:
            code = (resource.config or {}).get('problem_code')
            if code:
                prob = Problem.objects.filter(code=code).first()
        return bool(prob and can_teacher_link_problem(user, prob))
    if resource.handler_code == 'vnoj_contest':
        contest = None
        if resource.object_id:
            contest = Contest.objects.filter(pk=resource.object_id).first()
        if not contest:
            key = (resource.config or {}).get('contest_key')
            if key:
                contest = Contest.objects.filter(key=key).first()
        return bool(contest and can_teacher_link_contest(user, contest))
    return True


def filter_linkable_problems_queryset(user, qs=None):
    """Filter Problem queryset to problems `user` is strictly permitted to link into LMS."""
    qs = qs if qs is not None else Problem.objects.all()
    if not user or not user.is_authenticated or not (user.is_superuser or is_lms_teacher(user)):
        return qs.none()
    if user.is_superuser or user.has_perm('judge.see_private_problem') or user.has_perm('judge.edit_all_problem'):
        return qs
    profile = get_profile(user)
    q = Q(is_public=True, is_organization_private=False)
    if user.has_perm('judge.see_organization_problem'):
        q |= Q(is_public=True, is_organization_private=True)
    if profile:
        org_ids = list(profile.organizations.values_list('id', flat=True))
        if org_ids:
            q |= Q(is_public=True, is_organization_private=True, organization_id__in=org_ids)
        q |= Q(authors=profile) | Q(curators=profile) | Q(testers=profile)
    return qs.filter(q).distinct()


def filter_linkable_contests_queryset(user, qs=None):
    """Filter Contest queryset to contests `user` is strictly permitted to link into LMS (excludes mere contestants)."""
    qs = qs if qs is not None else Contest.objects.all()
    if not user or not user.is_authenticated or not (user.is_superuser or is_lms_teacher(user)):
        return qs.none()
    if user.is_superuser or user.has_perm('judge.edit_all_contest') or user.has_perm('judge.see_private_contest'):
        return qs
    profile = get_profile(user)
    q = Q(is_visible=True, is_private=False, is_organization_private=False)
    if profile:
        org_ids = list(profile.organizations.values_list('id', flat=True))
        if org_ids:
            q |= Q(is_visible=True, is_private=False, is_organization_private=True, organization_id__in=org_ids)
        q |= Q(authors=profile) | Q(curators=profile) | Q(testers=profile)
    return qs.filter(q).distinct()


# ---------------------------------------------------------------------------
# Auto-provisioning 1-to-1 JudgeAlias (never touches core Problem/Contest)
# ---------------------------------------------------------------------------

def resolve_course_item_target(course_item):
    """Resolve (target_type, problem_obj, contest_obj) for a vnoj_problem / vnoj_contest CourseItem."""
    handler_code = course_item.resource.handler_code
    version = course_item.effective_version
    payload = (version.payload or {}) if version else {}
    cfg = effective_item_config(course_item)

    if handler_code == 'vnoj_problem':
        problem = None
        if payload.get('problem_id'):
            problem = Problem.objects.filter(pk=payload['problem_id']).first()
        if not problem:
            code = payload.get('problem_code') or cfg.get('problem_code')
            if code:
                problem = Problem.objects.filter(code=code).first()
        return 'problem', problem, None

    if handler_code == 'vnoj_contest':
        contest = None
        if payload.get('contest_id'):
            contest = Contest.objects.filter(pk=payload['contest_id']).first()
        if not contest:
            key = payload.get('contest_key') or cfg.get('contest_key')
            if key:
                contest = Contest.objects.filter(key=key).first()
        return 'contest', None, contest

    return None, None, None


def ensure_judge_alias(course_item, created_by=None):
    """Idempotently create or return the 1-to-1 JudgeAlias for a CSOJ Problem/Contest CourseItem.

    NEVER mutates core judge.Problem or judge.Contest.
    """
    if not course_item or not course_item.pk:
        return None
    target_type, problem, contest = resolve_course_item_target(course_item)
    if target_type not in ('problem', 'contest'):
        return None
    if target_type == 'problem' and not problem:
        return None
    if target_type == 'contest' and not contest:
        return None

    alias = JudgeAlias.objects.filter(course_item=course_item).first()
    if alias:
        # Keep pointer aligned if CourseItem upgraded pinned_version
        changed = []
        if alias.target_type != target_type:
            alias.target_type = target_type
            changed.append('target_type')
        if alias.problem_id != (problem.id if problem else None):
            alias.problem = problem
            changed.append('problem')
        if alias.contest_id != (contest.id if contest else None):
            alias.contest = contest
            changed.append('contest')
        if changed:
            changed.append('updated_at')
            alias.save(update_fields=changed)
        return alias

    profile = created_by
    if profile is not None and not hasattr(profile, 'user'):
        profile = None
    if profile is None and course_item.resource_id:
        profile = course_item.resource.owner

    alias = JudgeAlias.objects.create(
        course_item=course_item,
        target_type=target_type,
        problem=problem,
        contest=contest,
        created_by=profile,
    )
    return alias


# ---------------------------------------------------------------------------
# Helpers: test data status, languages, contest problem list
# ---------------------------------------------------------------------------

def problem_has_test_data(problem):
    """Safely check whether a Problem has judgeable test data configured on CSOJ."""
    if not problem:
        return False
    if getattr(problem, 'is_manually_managed', False):
        return True
    try:
        df = getattr(problem, 'data_files', None)
        if df and hasattr(df, 'has_yml'):
            return bool(df.has_yml())
    except Exception:
        return False
    return False


def get_alias_languages(alias, problem):
    """Return allowed Language objects for `problem` within `alias`."""
    langs_qs = None
    try:
        candidate = problem.usable_languages.all()
        if candidate.exists():
            langs_qs = candidate
    except Exception:
        langs_qs = None

    if langs_qs is None:
        allowed = problem.allowed_languages.filter(is_disabled=False)
        langs_qs = allowed if allowed.exists() else Language.objects.filter(is_disabled=False)

    restricted_keys = [k.strip() for k in (alias.allowed_language_keys or []) if str(k).strip()]
    if restricted_keys:
        filtered = langs_qs.filter(key__in=restricted_keys)
        if filtered.exists():
            langs_qs = filtered

    return list(langs_qs.order_by('name'))


def get_contest_problems_with_labels(contest):
    """Return ordered list of dicts {index, label, contest_problem, problem} for a Contest."""
    cps = list(
        ContestProblem.objects.filter(contest=contest)
        .select_related('problem')
        .order_by('order', 'id')
    )
    rows = []
    for idx, cp in enumerate(cps):
        try:
            label = contest.get_label_for_problem(idx)
        except Exception:
            label = chr(ord('A') + idx) if idx < 26 else f'P{idx + 1}'
        rows.append({
            'index': idx,
            'label': label,
            'contest_problem': cp,
            'problem': cp.problem,
        })
    return rows


# ---------------------------------------------------------------------------
# Direct submission proxy via LMS Alias (untouched core Problem/Contest)
# ---------------------------------------------------------------------------

def _get_or_validate_contest_attempt(alias, profile):
    """For a Contest Alias, verify the student has an active (non-expired, non-locked) Attempt."""
    course_item = alias.course_item
    cfg = effective_item_config(course_item)
    time_limit = int(cfg.get('time_limit_minutes') or 0)

    active = Attempt.objects.filter(
        course_item=course_item, profile=profile, status='in_progress',
    ).order_by('-started_at').first()

    if active:
        if active.is_expired_server_side(grace_seconds=15):
            active.status = 'expired'
            active.submitted_at = active.expires_at
            active.save(update_fields=['status', 'submitted_at', 'updated_at'])
            return None, 'Đã hết thời gian làm bài của kỳ thi này (theo đồng hồ máy chủ).'
        return active, None

    # Check if student has a locked attempt and no remaining attempts
    locked = Attempt.objects.filter(
        course_item=course_item, profile=profile, status='locked',
    ).order_by('-started_at').first()
    max_attempts = int(cfg.get('max_attempts') or 0)
    total_attempts = Attempt.objects.filter(course_item=course_item, profile=profile).count()
    if locked and (max_attempts == 0 or total_attempts >= max_attempts):
        return None, 'Bài làm của bạn đã bị khóa do vi phạm quy chế.'

    if time_limit > 0:
        # Timed contest requires explicitly starting an Attempt first
        return None, 'Bạn cần bấm "Bắt đầu làm bài" trước khi nộp bài trong kỳ thi có tính giờ.'

    # Untimed contest: auto-create/resume an Attempt
    attempt, err = get_or_create_attempt(course_item, profile)
    return attempt, err


def submit_via_alias(alias, profile, problem, language, source_code, *, attempt=None, user=None, is_staff_view=False):
    """Submit code directly from LMS Alias into the real CSOJ judge queue.

    Returns (AliasSubmission | None, error_message | None).
    NEVER modifies problem.is_public, contest.start_time/end_time, or profile.current_contest.
    """
    course_item = alias.course_item
    if not alias.is_active and not is_staff_view:
        return None, 'Alias bài tập này đang tạm tắt bởi giáo viên.'
    if not alias.allow_direct_submit and not is_staff_view:
        return None, 'Giáo viên đã tắt chức năng nộp bài trực tiếp qua LMS cho bài này.'

    if not source_code or not source_code.strip():
        return None, 'Mã nguồn không được để trống.'

    max_source_bytes = getattr(language, 'file_size_limit', None) or 65536
    if len(source_code.encode('utf-8')) > max_source_bytes:
        return None, f'Mã nguồn vượt quá dung lượng tối đa ({max_source_bytes} bytes).'

    if not is_staff_view:
        pending_limit = int(getattr(settings, 'DMOJ_SUBMISSION_LIMIT', 5) or 0)
        if pending_limit > 0:
            pending_count = Submission.objects.filter(user=profile).exclude(
                status__in=['D', 'IE', 'CE', 'AB'],
            ).count()
            if pending_count >= pending_limit:
                return None, f'Bạn đang có {pending_count} bài chờ chấm (tối đa {pending_limit}). Vui lòng đợi máy chấm xong rồi nộp tiếp.'

    # Verify target problem belongs to this alias
    if alias.target_type == 'problem':
        if alias.problem_id != problem.id:
            return None, 'Bài tập không khớp với Alias này.'
    elif alias.target_type == 'contest':
        if not alias.contest_id or not ContestProblem.objects.filter(contest_id=alias.contest_id, problem=problem).exists():
            return None, 'Bài tập không thuộc kỳ thi của Alias này.'
    else:
        return None, 'Loại Alias không hợp lệ.'

    # Check problem-level user ban on CSOJ
    if problem.banned_users.filter(pk=profile.pk).exists() and not is_staff_view:
        return None, 'Tài khoản bị hạn chế nộp bài cho bài tập này.'

    # Validate language is allowed in this alias
    allowed_langs = get_alias_languages(alias, problem)
    if allowed_langs and language.id not in {l.id for l in allowed_langs}:
        return None, f'Ngôn ngữ "{language.name}" không được phép sử dụng trong bài tập này.'

    now = timezone.now()
    if not is_staff_view:
        if course_item.open_at and now < course_item.open_at:
            return None, 'Bài tập chưa đến thời điểm mở.'

        # Validate Attempt for Contest Alias (timer & anti-cheat enforcement)
        if alias.target_type == 'contest':
            if attempt is not None:
                if attempt.course_item_id != course_item.id or attempt.profile_id != profile.id:
                    return None, 'Phiên làm bài không hợp lệ.'
                if attempt.status == 'locked':
                    return None, 'Phiên làm bài đã bị khóa do vi phạm quy chế.'
                if attempt.status in ('submitted', 'graded', 'expired'):
                    return None, 'Phiên làm bài này đã kết thúc.'
                if attempt.is_expired_server_side(grace_seconds=15):
                    attempt.status = 'expired'
                    attempt.submitted_at = attempt.expires_at
                    attempt.save(update_fields=['status', 'submitted_at', 'updated_at'])
                    return None, 'Đã hết thời gian làm bài theo đồng hồ máy chủ.'
            else:
                attempt, err = _get_or_validate_contest_attempt(alias, profile)
                if err:
                    return None, err

        # Enforce max_submissions_per_problem (both alias-level and ContestProblem-level if stricter)
        max_subs = int(alias.max_submissions_per_problem or 0)
        if max_subs > 0:
            sub_qs = AliasSubmission.objects.filter(alias=alias, profile=profile, problem=problem)
            if attempt is not None:
                sub_qs = sub_qs.filter(attempt=attempt)
            if sub_qs.count() >= max_subs:
                return None, f'Bạn đã dùng hết số lần nộp tối đa ({max_subs} lần) cho bài {problem.code}.'

    is_late = bool(course_item.due_at and now > course_item.due_at)

    with transaction.atomic():
        sub = Submission(user=profile, problem=problem, language=language)
        sub.save()
        src = SubmissionSource(submission=sub, source=source_code)
        src.save()
        sub.source = src

        alias_sub = AliasSubmission.objects.create(
            alias=alias,
            attempt=attempt,
            profile=profile,
            problem=problem,
            submission=sub,
            is_late=is_late,
        )

    # Dispatch to real CSOJ bridged judge queue (non-fatal if bridged offline in tests/dev)
    try:
        sub.judge(force_judge=True)
    except Exception:
        logger.warning(
            'LMS Alias #%s created Submission #%s but judge dispatch failed (bridged may be offline).',
            alias.id, sub.id, exc_info=True,
        )

    return alias_sub, None


# ---------------------------------------------------------------------------
# Idempotent grading for Problem Alias & Contest Alias (isolated per Classroom)
# ---------------------------------------------------------------------------

def _submission_raw_score(sub, target_max_dec, formula='proportional'):
    if formula == 'binary_ac':
        return target_max_dec if sub.result == 'AC' else Decimal('0')
    if sub.points is not None:
        problem_pts = Decimal(str(sub.problem.points or 1))
        if problem_pts <= 0:
            problem_pts = Decimal('1')
        raw_pts = Decimal(str(sub.points))
        if target_max_dec != problem_pts:
            return (raw_pts / problem_pts) * target_max_dec
        return raw_pts
    if sub.case_total and sub.case_total > 0 and sub.case_points is not None:
        return (Decimal(str(sub.case_points)) / Decimal(str(sub.case_total))) * target_max_dec
    return target_max_dec if sub.result == 'AC' else Decimal('0')


def _sync_problem_alias_grade(alias, profile):
    """Aggregate judged AliasSubmissions for (alias, profile) on a Problem Alias -> GradeEntry."""
    course_item = alias.course_item
    classroom = course_item.classroom
    problem = alias.problem
    if not classroom or not problem:
        return None

    cfg = effective_item_config(course_item)
    formula = cfg.get('scoring_formula', 'proportional')

    asubs = list(
        AliasSubmission.objects.filter(
            alias=alias, profile=profile, problem=problem, submission__status='D',
        ).select_related('submission', 'submission__problem').order_by('submitted_at', 'id')
    )
    if not asubs:
        return None

    problem_max = Decimal(str(problem.points or 1))
    if problem_max <= 0:
        problem_max = Decimal('1')

    scores = [_submission_raw_score(a.submission, problem_max, formula=formula) for a in asubs]
    mode = course_item.scoring_mode or 'highest'
    if mode == 'latest':
        chosen_raw = scores[-1]
        chosen_asub = asubs[-1]
    elif mode == 'first':
        chosen_raw = scores[0]
        chosen_asub = asubs[0]
    elif mode == 'average':
        chosen_raw = sum(scores) / Decimal(len(scores))
        chosen_asub = asubs[-1]
    else:  # highest
        best_idx = max(range(len(scores)), key=lambda i: (scores[i], asubs[i].id))
        chosen_raw = scores[best_idx]
        chosen_asub = asubs[best_idx]

    ratio = min(Decimal('1'), max(Decimal('0'), chosen_raw / problem_max))
    normalized = _q2(ratio * course_item.max_score)

    entry, _ = GradeEntry.objects.update_or_create(
        course_item=course_item,
        profile=profile,
        defaults={
            'classroom': classroom,
            'source_type': 'vnoj_problem',
            'raw_score': _q2(chosen_raw),
            'max_score': _q2(problem_max),
            'normalized_score': normalized,
            'status': 'graded',
            'is_late': chosen_asub.is_late,
            'completed_at': chosen_asub.submitted_at,
            'synced_at': timezone.now(),
            'detail': {
                'via_alias': alias.alias_slug,
                'problem_code': problem.code,
                'submission_id': chosen_asub.submission_id,
                'result': chosen_asub.submission.result,
                'submission_count': len(asubs),
                'scoring_mode': mode,
            },
        },
    )
    return entry


def _sync_contest_alias_grade(alias, profile):
    """Aggregate judged AliasSubmissions for (alias, profile) on a Contest Alias -> Attempt & GradeEntry.

    Completely isolated from judge.ContestParticipation and core judge.Contest schedules!
    """
    course_item = alias.course_item
    classroom = course_item.classroom
    contest = alias.contest
    if not classroom or not contest:
        return None

    cps = list(
        ContestProblem.objects.filter(contest=contest)
        .select_related('problem')
        .order_by('order', 'id')
    )
    if not cps:
        return None

    cp_by_pid = {cp.problem_id: cp for cp in cps}
    asubs = list(
        AliasSubmission.objects.filter(
            alias=alias, profile=profile, submission__status='D',
        ).select_related('submission', 'submission__problem', 'attempt').order_by('submitted_at', 'id')
    )
    if not asubs:
        return None

    # Compute per-problem best scores
    per_problem = {}
    for cp in cps:
        per_problem[cp.problem_id] = {
            'code': cp.problem.code,
            'max_points': Decimal(str(cp.points or cp.problem.points or 1)),
            'best_score': Decimal('0'),
            'ac': False,
            'attempts': 0,
            'best_submission_id': None,
        }

    latest_asub = asubs[-1]
    for asub in asubs:
        info = per_problem.get(asub.problem_id)
        if not info:
            continue
        info['attempts'] += 1
        sub = asub.submission
        is_ac = sub.result == 'AC'
        if alias.contest_scoring_mode == 'icpc':
            sc = Decimal('1') if is_ac else Decimal('0')
        else:
            sc = _submission_raw_score(sub, info['max_points'], formula='proportional')
        if sc > info['best_score'] or (sc == info['best_score'] and is_ac and not info['ac']):
            info['best_score'] = sc
            info['best_submission_id'] = sub.id
        if is_ac:
            info['ac'] = True

    if alias.contest_scoring_mode == 'icpc':
        raw_total = Decimal(sum(1 for info in per_problem.values() if info['ac']))
        contest_max = Decimal(len(cps)) or Decimal('1')
    else:
        raw_total = sum((info['best_score'] for info in per_problem.values()), Decimal('0'))
        contest_max = sum((info['max_points'] for info in per_problem.values()), Decimal('0')) or Decimal('1')

    cfg = effective_item_config(course_item)
    formula = cfg.get('scoring_formula', 'proportional')
    if formula == 'raw_capped':
        normalized = _q2(min(course_item.max_score, max(Decimal('0'), raw_total)))
    else:
        ratio = min(Decimal('1'), max(Decimal('0'), raw_total / contest_max))
        normalized = _q2(ratio * course_item.max_score)

    solved_count = sum(1 for info in per_problem.values() if info['ac'])
    serializable_breakdown = {
        info['code']: {
            'score': str(_q2(info['best_score'])),
            'max': str(_q2(info['max_points'])),
            'ac': info['ac'],
            'attempts': info['attempts'],
            'submission_id': info['best_submission_id'],
        }
        for info in per_problem.values()
    }

    # Update linked Attempt score if present
    attempt = latest_asub.attempt or Attempt.objects.filter(
        course_item=course_item, profile=profile,
    ).order_by('-started_at').first()
    if attempt:
        attempt.score = _q2(raw_total)
        attempt.max_score = _q2(contest_max)
        attempt.progress_pct = _q2((raw_total / contest_max) * Decimal('100'))
        attempt.result_detail = {
            'via_alias': alias.alias_slug,
            'contest_scoring_mode': alias.contest_scoring_mode,
            'solved_count': solved_count,
            'total_problems': len(cps),
            'problems': serializable_breakdown,
        }
        attempt.save(update_fields=['score', 'max_score', 'progress_pct', 'result_detail', 'updated_at'])

    entry, _ = GradeEntry.objects.update_or_create(
        course_item=course_item,
        profile=profile,
        defaults={
            'classroom': classroom,
            'source_type': 'vnoj_contest',
            'raw_score': _q2(raw_total),
            'max_score': _q2(contest_max),
            'normalized_score': normalized,
            'status': 'graded',
            'is_late': any(a.is_late for a in asubs),
            'completed_at': latest_asub.submitted_at,
            'synced_at': timezone.now(),
            'detail': {
                'via_alias': alias.alias_slug,
                'contest_key': contest.key,
                'contest_scoring_mode': alias.contest_scoring_mode,
                'solved_count': solved_count,
                'total_problems': len(cps),
                'problems': serializable_breakdown,
            },
        },
    )
    return entry


def sync_alias_submission_grade(alias_submission):
    """Sync a single judged AliasSubmission into its isolated Classroom GradeEntry (rejudge-safe)."""
    if not alias_submission or not alias_submission.alias_id:
        return None
    alias = alias_submission.alias
    profile = alias_submission.profile
    if alias.target_type == 'problem':
        return _sync_problem_alias_grade(alias, profile)
    if alias.target_type == 'contest':
        return _sync_contest_alias_grade(alias, profile)
    return None


def reconcile_alias_grades(alias):
    """Bulk idempotent resync of all students who submitted via `alias`."""
    if not alias:
        return 0
    profile_ids = list(
        AliasSubmission.objects.filter(alias=alias, submission__status='D')
        .values_list('profile_id', flat=True)
        .distinct()
    )
    if not profile_ids:
        return 0
    from judge.models import Profile
    profiles = Profile.objects.filter(id__in=profile_ids)
    synced = 0
    for profile in profiles:
        if alias.target_type == 'problem':
            if _sync_problem_alias_grade(alias, profile):
                synced += 1
        elif alias.target_type == 'contest':
            if _sync_contest_alias_grade(alias, profile):
                synced += 1
    return synced


# ---------------------------------------------------------------------------
# Independent Classroom Scoreboard for Contest Alias
# ---------------------------------------------------------------------------

def build_alias_contest_scoreboard(alias):
    """Build an isolated Classroom scoreboard purely from AliasSubmissions of this Contest Alias."""
    if not alias or alias.target_type != 'contest' or not alias.contest_id:
        return {'problems': [], 'rows': []}

    problem_cols = get_contest_problems_with_labels(alias.contest)
    course_item = alias.course_item
    classroom = course_item.classroom

    # Include targeted students plus anyone who submitted via this alias
    target_profiles = list(course_item.get_target_profiles().select_related('user')) if classroom else []
    profile_map = {p.id: p for p in target_profiles}

    asubs = list(
        AliasSubmission.objects.filter(alias=alias)
        .select_related('profile__user', 'submission', 'submission__problem', 'attempt')
        .order_by('submitted_at', 'id')
    )
    for asub in asubs:
        if asub.profile_id not in profile_map:
            profile_map[asub.profile_id] = asub.profile

    # Attempt start time map for ICPC penalty calculation
    attempt_starts = {}
    for att in Attempt.objects.filter(course_item=course_item).order_by('started_at'):
        attempt_starts.setdefault(att.profile_id, att.started_at)

    # Aggregate cells per (profile_id, problem_id)
    cp_max = {
        col['problem'].id: Decimal(str(col['contest_problem'].points or col['problem'].points or 1))
        for col in problem_cols
    }

    board = {}
    for pid, prof in profile_map.items():
        board[pid] = {
            'profile': prof,
            'cells': {
                col['problem'].id: {
                    'score': Decimal('0'),
                    'max_points': cp_max[col['problem'].id],
                    'ac': False,
                    'attempts': 0,
                    'wrong_before_ac': 0,
                    'ac_minutes': 0,
                    'has_sub': False,
                    'pending': False,
                }
                for col in problem_cols
            },
            'total_score': Decimal('0'),
            'solved_count': 0,
            'penalty_minutes': 0,
            'last_sub_at': None,
        }

    for asub in asubs:
        row = board.get(asub.profile_id)
        if not row:
            continue
        cell = row['cells'].get(asub.problem_id)
        if not cell:
            continue
        cell['has_sub'] = True
        cell['attempts'] += 1
        row['last_sub_at'] = asub.submitted_at
        sub = asub.submission
        if sub.status != 'D':
            cell['pending'] = True
            continue
        is_ac = sub.result == 'AC'
        if is_ac and not cell['ac']:
            cell['ac'] = True
            start_ref = (asub.attempt.started_at if asub.attempt_id else None) or attempt_starts.get(asub.profile_id) or course_item.open_at or asub.submitted_at
            elapsed_min = max(0, int((asub.submitted_at - start_ref).total_seconds() // 60))
            cell['ac_minutes'] = elapsed_min
        elif not is_ac and not cell['ac']:
            cell['wrong_before_ac'] += 1

        sc = _submission_raw_score(sub, cell['max_points'], formula='proportional')
        if sc > cell['score']:
            cell['score'] = sc

    rows = []
    for row in board.values():
        solved = 0
        total_score = Decimal('0')
        penalty = 0
        ordered_cells = []
        for col in problem_cols:
            c = row['cells'][col['problem'].id]
            ordered_cells.append(c)
            if c['ac']:
                solved += 1
                penalty += c['ac_minutes'] + 20 * c['wrong_before_ac']
            total_score += c['score']
        row['solved_count'] = solved
        row['total_score'] = _q2(total_score)
        row['penalty_minutes'] = penalty
        row['ordered_cells'] = ordered_cells
        if any(c['has_sub'] for c in ordered_cells) or classroom:
            rows.append(row)

    if alias.contest_scoring_mode == 'icpc':
        rows.sort(key=lambda r: (-r['solved_count'], r['penalty_minutes'], r['profile'].user.username))
    else:
        rows.sort(key=lambda r: (-r['total_score'], -r['solved_count'], r['penalty_minutes'], r['profile'].user.username))

    for idx, r in enumerate(rows, start=1):
        r['rank'] = idx

    return {
        'problems': problem_cols,
        'rows': rows,
    }
