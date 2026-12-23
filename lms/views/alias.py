"""LMS Judge Alias views: independent Problem/Contest access, direct submit, polling, detail & scoreboard."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from judge.models import ContestProblem, Language, Problem, SubmissionTestCase
from lms.models import AliasSubmission, Attempt, GradeEntry, JudgeAlias
from lms.permissions import apply_no_store_headers, can_access_course_item, get_profile, is_class_staff
from lms.services.grading import effective_item_config, get_or_create_attempt
from lms.services.judge_alias import (
    build_alias_contest_scoreboard,
    can_teacher_view_full_testcases,
    get_alias_languages,
    get_contest_problems_with_labels,
    problem_has_test_data,
    reconcile_alias_grades,
    submit_via_alias,
)
from lms.services.prerequisites import check_item_unlocked


def _get_alias_context_or_redirect(request, alias_slug, *, require_staff=False):
    """Fetch JudgeAlias and enforce LMS RBAC, open_at, Prerequisites, and alias.is_active.

    Returns (alias, staff_view, redirect_response_or_none).
    """
    alias = get_object_or_404(
        JudgeAlias.objects.select_related(
            'course_item__module__course__classroom',
            'course_item__resource',
            'course_item__pinned_version',
            'problem',
            'contest',
        ),
        alias_slug=alias_slug,
    )
    course_item = alias.course_item
    if not can_access_course_item(request.user, course_item):
        raise PermissionDenied('Bạn không có quyền truy cập bài tập/kỳ thi LMS này.')

    classroom = course_item.classroom
    staff_view = bool(classroom and is_class_staff(request.user, classroom)) or (
        classroom is None and request.user.is_authenticated and (
            request.user.is_superuser
            or course_item.module.course.owner_id == getattr(get_profile(request.user), 'id', None)
        )
    )
    if require_staff and not staff_view:
        raise PermissionDenied('Chỉ giáo viên hoặc trợ giảng lớp mới có quyền thao tác này.')

    if not staff_view:
        if not alias.is_active:
            raise PermissionDenied('Alias bài tập này đang tạm tắt bởi giáo viên.')
        now = timezone.now()
        if course_item.open_at and now < course_item.open_at:
            messages.warning(request, 'Bài học này chưa đến thời điểm mở.')
            return alias, staff_view, redirect('lms:classroom_detail', code=classroom.code)
        profile = get_profile(request.user)
        unlocked, unmet = check_item_unlocked(profile, course_item)
        if not unlocked:
            reasons = ' '.join(u['reason'] for u in unmet)
            messages.warning(request, f'Chưa đủ điều kiện mở khóa: {reasons}')
            return alias, staff_view, redirect('lms:classroom_detail', code=classroom.code)

    return alias, staff_view, None


def _get_active_contest_attempt(course_item, profile):
    """Return currently active in-progress Attempt (expiring it if past server clock), or latest Attempt."""
    if not profile:
        return None
    active = Attempt.objects.filter(
        course_item=course_item, profile=profile, status='in_progress',
    ).order_by('-started_at').first()
    if active:
        if active.is_expired_server_side(grace_seconds=5):
            active.status = 'expired'
            active.submitted_at = active.expires_at
            active.save(update_fields=['status', 'submitted_at', 'updated_at'])
        else:
            return active
    return Attempt.objects.filter(
        course_item=course_item, profile=profile,
    ).order_by('-started_at').first()


@login_required
def alias_entry(request, alias_slug):
    """Direct URL entry point /lms/a/<alias_slug>/ delegating to the CourseItem's handler player."""
    alias, _staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir
    course_item = alias.course_item
    handler = course_item.resource.get_handler()
    if not handler:
        messages.error(request, 'Không tìm thấy handler cho học liệu này.')
        return redirect('lms:dashboard')
    return apply_no_store_headers(handler.render_player(request, course_item))


@login_required
@require_POST
def alias_contest_start(request, alias_slug):
    """Start or resume a timed/untimed Attempt for a Contest Alias."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir
    if alias.target_type != 'contest':
        return redirect('lms:alias_entry', alias_slug=alias.alias_slug)

    profile = get_profile(request.user)
    if not profile:
        raise PermissionDenied('Tài khoản chưa có hồ sơ CSOJ.')

    attempt, err = get_or_create_attempt(alias.course_item, profile)
    if err:
        messages.error(request, err)
    else:
        messages.success(request, f'Đã bắt đầu lượt làm bài #{attempt.attempt_number}. Chúc bạn làm bài tốt!')
    return redirect('lms:alias_entry', alias_slug=alias.alias_slug)


@login_required
@require_POST
def alias_contest_finish(request, alias_slug):
    """Student finishes active Contest Alias attempt early."""
    alias, _staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir
    profile = get_profile(request.user)
    active = Attempt.objects.filter(
        course_item=alias.course_item, profile=profile, status='in_progress',
    ).order_by('-started_at').first()
    if active:
        now = timezone.now()
        active.status = 'submitted'
        active.submitted_at = now
        active.elapsed_seconds = max(0, int((now - active.started_at).total_seconds()))
        active.save(update_fields=['status', 'submitted_at', 'elapsed_seconds', 'updated_at'])
        reconcile_alias_grades(alias)
        messages.success(request, 'Đã kết thúc phiên làm bài kỳ thi.')
    return redirect('lms:alias_entry', alias_slug=alias.alias_slug)


@login_required
def alias_contest_problem(request, alias_slug, problem_code):
    """View a specific problem statement & submit code inside a Contest Alias (with live timer & anti-cheat)."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir
    if alias.target_type != 'contest' or not alias.contest_id:
        return redirect('lms:alias_entry', alias_slug=alias.alias_slug)

    course_item = alias.course_item
    contest = alias.contest
    cp = get_object_or_404(
        ContestProblem.objects.select_related('problem'),
        contest=contest,
        problem__code=problem_code,
    )
    problem = cp.problem
    profile = get_profile(request.user)
    cfg = effective_item_config(course_item)
    time_limit = int(cfg.get('time_limit_minutes') or 0)
    attempt = _get_active_contest_attempt(course_item, profile)

    from lms.services.preview import resolve_player_preview_state
    pstate = resolve_player_preview_state(request, course_item)
    preview_mode = pstate['preview_mode']

    if not pstate['real_staff_view'] and time_limit > 0:
        if not attempt or attempt.status != 'in_progress':
            messages.warning(request, 'Bạn cần bấm "Bắt đầu làm bài" để mở đề thi có tính giờ.')
            return redirect('lms:alias_entry', alias_slug=alias.alias_slug)

    if preview_mode:
        attempt = None
        alias_subs = []
    else:
        alias_subs = list(
            AliasSubmission.objects.filter(alias=alias, profile=profile, problem=problem)
            .select_related('submission', 'submission__language', 'problem', 'profile__user')
            .order_by('-submitted_at', '-id')[:20]
        ) if profile else []

    problem_cols = get_contest_problems_with_labels(contest)
    current_label = next((c['label'] for c in problem_cols if c['problem'].id == problem.id), problem.code)
    languages = get_alias_languages(alias, problem)
    default_lang_key = ''
    if profile and getattr(profile, 'language', None):
        if any(l.key == profile.language.key for l in languages):
            default_lang_key = profile.language.key
    if not default_lang_key and languages:
        default_lang_key = languages[0].key

    has_pending = any(a.submission.status in ('QU', 'P', 'G') for a in alias_subs)

    can_submit = (
        (alias.allow_direct_submit and alias.is_active) or staff_view or preview_mode
    ) and (
        staff_view or preview_mode or not attempt or attempt.status == 'in_progress' or time_limit == 0
    )

    from lms.services.code_runner import extract_problem_samples
    import json as _json
    ide_samples, ide_io = extract_problem_samples(problem)

    ctx = {
        'title': f'{current_label}. {problem.name} — {course_item.display_title}',
        'nav_tab': ['lms'],
        'alias': alias,
        'course_item': course_item,
        'classroom': course_item.classroom,
        'contest': contest,
        'contest_problem': cp,
        'current_label': current_label,
        'problem': problem,
        'ide_samples_json': _json.dumps(ide_samples, ensure_ascii=False),
        'ide_io': ide_io,
        'problem_cols': problem_cols,
        'attempt': attempt,
        'item_config': cfg,
        'handler': course_item.resource.get_handler(),
        'version': course_item.effective_version,
        'languages': languages,
        'default_lang_key': default_lang_key,
        'has_test_data': problem_has_test_data(problem),
        'alias_subs': alias_subs,
        'has_pending': has_pending,
        'can_submit': can_submit,
        'ace_url': getattr(settings, 'ACE_URL', '/static/vnoj/ace/1.4.14'),
        'show_problem_col': False,
        'show_student_col': False,
        'poll_url': f'/lms/a/{alias.alias_slug}/submissions/partial/?problem={problem.code}' if not preview_mode else '',
    }
    ctx.update(pstate)
    return apply_no_store_headers(render(request, 'lms/alias/contest_problem.html', ctx))


@login_required
@require_POST
def alias_submit(request, alias_slug, problem_code=None):
    """Submit code via LMS Judge Alias (works for unpublished Problems and private/ended Contests)."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir

    profile = get_profile(request.user)
    if not profile:
        raise PermissionDenied('Tài khoản chưa có hồ sơ CSOJ.')

    if alias.target_type == 'problem':
        problem = alias.problem
        back_url = redirect('lms:alias_entry', alias_slug=alias.alias_slug)
    elif alias.target_type == 'contest':
        code = problem_code or (request.POST.get('problem_code') or '').strip()
        cp = get_object_or_404(ContestProblem.objects.select_related('problem'), contest=alias.contest, problem__code=code)
        problem = cp.problem
        back_url = redirect('lms:alias_contest_problem', alias_slug=alias.alias_slug, problem_code=problem.code)
    else:
        messages.error(request, 'Loại Alias không hợp lệ.')
        return redirect('lms:dashboard')

    lang_val = (request.POST.get('language') or '').strip()
    language = Language.objects.filter(key=lang_val).first()
    if not language and lang_val.isdigit():
        language = Language.objects.filter(pk=int(lang_val)).first()
    if not language:
        messages.error(request, 'Vui lòng chọn ngôn ngữ lập trình hợp lệ.')
        return back_url

    source_code = request.POST.get('source', '')
    attempt = None
    if alias.target_type == 'contest':
        attempt = Attempt.objects.filter(
            course_item=alias.course_item, profile=profile, status='in_progress',
        ).order_by('-started_at').first()

    alias_sub, err = submit_via_alias(
        alias,
        profile,
        problem,
        language,
        source_code,
        attempt=attempt,
        user=request.user,
        is_staff_view=staff_view,
    )
    if err:
        messages.error(request, err)
        return back_url

    messages.success(
        request,
        f'Đã nộp bài #{alias_sub.submission_id} ({problem.code} - {language.name}). Hệ thống đang chấm tự động...',
    )
    return back_url


@login_required
@require_GET
def alias_submissions_partial(request, alias_slug):
    """HTMX polling partial returning recent AliasSubmissions (stops polling once none pending)."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir

    profile = get_profile(request.user)
    problem_code = (request.GET.get('problem') or '').strip()
    scope = (request.GET.get('scope') or 'mine').strip()

    qs = AliasSubmission.objects.filter(alias=alias).select_related(
        'submission', 'submission__language', 'problem', 'profile__user',
    )
    if scope == 'all' and staff_view:
        show_student_col = True
    else:
        qs = qs.filter(profile=profile)
        show_student_col = False

    if problem_code:
        qs = qs.filter(problem__code=problem_code)

    alias_subs = list(qs.order_by('-submitted_at', '-id')[:30])
    has_pending = any(a.submission.status in ('QU', 'P', 'G') for a in alias_subs)

    params = []
    if problem_code:
        params.append(f'problem={problem_code}')
    if show_student_col:
        params.append('scope=all')
    qs_str = ('?' + '&'.join(params)) if params else ''

    return render(request, 'lms/partials/alias_submissions_table.html', {
        'alias': alias,
        'alias_subs': alias_subs,
        'has_pending': has_pending,
        'show_problem_col': alias.target_type == 'contest' and not problem_code,
        'show_student_col': show_student_col,
        'poll_url': f'/lms/a/{alias.alias_slug}/submissions/partial/{qs_str}',
    })


@login_required
@require_GET
def alias_submission_detail(request, alias_slug, sub_id):
    """View a submission made via LMS Alias respecting alias.show_testcase_details (works for private problems!)."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir

    alias_sub = get_object_or_404(
        AliasSubmission.objects.select_related(
            'submission', 'submission__language', 'submission__source', 'problem', 'profile__user',
        ),
        alias=alias,
        submission_id=sub_id,
    )
    profile = get_profile(request.user)
    if not staff_view and (not profile or alias_sub.profile_id != profile.id):
        raise PermissionDenied('Bạn chỉ được xem bài nộp của chính mình trong lớp học này.')

    sub = alias_sub.submission
    source_text = ''
    try:
        source_text = sub.source.source
    except Exception:
        source_text = ''

    if staff_view and can_teacher_view_full_testcases(request.user, alias_sub.problem):
        visibility = 'full'
    elif staff_view:
        # Classroom co-teacher/TA without CSOJ problem ownership sees verdicts, never hidden judge feedback
        visibility = 'verdict_only' if alias.show_testcase_details != 'none' else 'none'
    else:
        visibility = alias.show_testcase_details
    test_cases = []
    if visibility in ('verdict_only', 'full'):
        test_cases = list(SubmissionTestCase.objects.filter(submission=sub).order_by('batch', 'case', 'id'))

    return render(request, 'lms/alias/submission_detail.html', {
        'title': f'Bài nộp #{sub.id} — {alias_sub.problem.code}',
        'nav_tab': ['lms'],
        'alias': alias,
        'course_item': alias.course_item,
        'classroom': alias.course_item.classroom,
        'alias_sub': alias_sub,
        'sub': sub,
        'source_text': source_text,
        'visibility': visibility,
        'test_cases': test_cases,
        'is_staff_view': staff_view,
    })


@login_required
@require_GET
def alias_scoreboard(request, alias_slug):
    """Isolated classroom scoreboard for a Contest Alias (does not leak or mutate CSOJ Contest rankings)."""
    alias, staff_view, redir = _get_alias_context_or_redirect(request, alias_slug)
    if redir:
        return redir
    if alias.target_type != 'contest' or not alias.contest_id:
        return redirect('lms:alias_entry', alias_slug=alias.alias_slug)
    if not alias.show_scoreboard and not staff_view:
        raise PermissionDenied('Giáo viên đã ẩn bảng xếp hạng cho kỳ thi này.')

    data = build_alias_contest_scoreboard(alias)
    return render(request, 'lms/alias/scoreboard.html', {
        'title': f'Bảng xếp hạng lớp — {alias.course_item.display_title}',
        'nav_tab': ['lms'],
        'alias': alias,
        'course_item': alias.course_item,
        'classroom': alias.course_item.classroom,
        'contest': alias.contest,
        'problem_cols': data['problems'],
        'rows': data['rows'],
        'is_staff_view': staff_view,
    })


@login_required
@require_POST
def alias_config_update(request, alias_slug):
    """Teacher configures LMS JudgeAlias settings directly inside LMS (never touches CSOJ core)."""
    alias, _staff_view, redir = _get_alias_context_or_redirect(request, alias_slug, require_staff=True)
    if redir:
        return redir

    alias.is_active = request.POST.get('is_active') in ('1', 'on', 'true')
    alias.allow_direct_submit = request.POST.get('allow_direct_submit') in ('1', 'on', 'true')

    vis = (request.POST.get('show_testcase_details') or alias.show_testcase_details).strip()
    if vis in ('none', 'verdict_only', 'full'):
        alias.show_testcase_details = vis

    if alias.target_type == 'contest':
        alias.show_scoreboard = request.POST.get('show_scoreboard') in ('1', 'on', 'true')
        mode = (request.POST.get('contest_scoring_mode') or alias.contest_scoring_mode).strip()
        if mode in ('ioi', 'icpc'):
            alias.contest_scoring_mode = mode

    max_subs_raw = (request.POST.get('max_submissions_per_problem') or '0').strip()
    if max_subs_raw.isdigit():
        alias.max_submissions_per_problem = int(max_subs_raw)

    lang_keys = [k.strip() for k in request.POST.getlist('allowed_language_keys') if k.strip()]
    alias.allowed_language_keys = lang_keys

    alias.save()
    messages.success(request, 'Đã lưu cấu hình LMS Alias (không làm thay đổi bài/kỳ thi gốc trên CSOJ).')

    next_url = request.POST.get('next')
    if next_url and next_url.startswith('/lms/'):
        return redirect(next_url)
    return redirect('lms:alias_entry', alias_slug=alias.alias_slug)
