import logging
import re
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from judge.judgeapi import judge_submission
from judge.models import Judge, Submission, SubmissionSource
from offline_judge.bot import get_offline_bot_profile
from offline_judge.models import OfflineExam, OfflineExamProblem, OfflineJudgeHistory, OfflineSubmission

logger = logging.getLogger('offline_judge.grading')

# Patterns for neutralizing file I/O redirects when CSOJ problem uses Standard I/O
CPP_FREOPEN_STDIN_RE = re.compile(
    r'(?:std\s*::\s*)?freopen\s*\([^;{}]*?,\s*stdin\s*\)',
    re.IGNORECASE,
)
CPP_FREOPEN_STDOUT_RE = re.compile(
    r'(?:std\s*::\s*)?freopen\s*\([^;{}]*?,\s*stdout\s*\)',
    re.IGNORECASE,
)
PASCAL_FILE_IO_RE = re.compile(
    r'(?i)(\bassign\s*\(\s*(?:input|output)\s*,[^)]+\)\s*;|'
    r'\b(?:reset|rewrite)\s*\(\s*(?:input|output)\s*\)\s*;|'
    r'\bclose\s*\(\s*(?:input|output)\s*\)\s*;)'
)
PYTHON_SYS_IO_RE = re.compile(
    r'^([ \t]*)(sys\.(?:stdin|stdout)\s*=\s*open\s*\(.*\)\s*)$',
    re.MULTILINE,
)

SYNC_DISPATCH_THRESHOLD = 30


class GradingError(Exception):
    """Raised when an offline grading action cannot proceed."""


def prepare_source_for_judging(off_sub: OfflineSubmission):
    """
    Prepare a copy of `off_sub.source_code` for sending to `bridged` without modifying
    the original student source code stored in `OfflineSubmission.source_code`.
    Returns (prepared_source, preprocess_note).
    """
    source = off_sub.source_code or ''
    if not off_sub.exam_problem or not off_sub.language:
        return source, ''

    exam = off_sub.exam
    ep = off_sub.exam_problem
    problem = ep.problem
    lang = off_sub.language
    io_info = problem.io_method
    io_method = io_info.get('method', 'standard')

    notes = []
    lang_key = (lang.key or '').upper()
    common_name = (lang.common_name or '').upper()

    # Case 1: Problem on CSOJ uses Standard I/O and auto_strip_freopen is enabled
    if io_method == 'standard' and exam.auto_strip_freopen:
        if common_name in ('C++', 'C') or lang_key.startswith('C'):
            new_src, c1 = CPP_FREOPEN_STDIN_RE.subn('((FILE*)stdin)', source)
            new_src, c2 = CPP_FREOPEN_STDOUT_RE.subn('((FILE*)stdout)', new_src)
            if c1 + c2 > 0:
                source = new_src
                notes.append(f'Đã vô hiệu hóa {c1 + c2} lệnh freopen (Standard I/O).')
        elif lang_key.startswith('PAS') or common_name == 'PASCAL':
            new_src, cnt = PASCAL_FILE_IO_RE.subn(r'{ offline_judge stripped: \1 }', source)
            if cnt > 0:
                source = new_src
                notes.append(f'Đã vô hiệu hóa {cnt} lệnh File I/O Pascal (Standard I/O).')
        elif lang_key.startswith('PY') or common_name == 'PYTHON':
            new_src, cnt = PYTHON_SYS_IO_RE.subn(r'\1pass  # offline_judge stripped: \2', source)
            if cnt > 0:
                source = new_src
                notes.append(f'Đã vô hiệu hóa {cnt} lệnh chuyển hướng sys.stdin/stdout (Standard I/O).')

    # Case 2: Problem on CSOJ uses File I/O and exam has custom input_file / output_file
    elif io_method == 'file':
        csoj_in = (io_info.get('input') or '').strip()
        csoj_out = (io_info.get('output') or '').strip()
        custom_in = (ep.input_file or '').strip()
        custom_out = (ep.output_file or '').strip()

        if custom_in and csoj_in and custom_in.lower() != csoj_in.lower():
            pat = re.compile(r'(["\'])' + re.escape(custom_in) + r'\1', re.IGNORECASE)
            new_src, cnt = pat.subn(lambda m: f'{m.group(1)}{csoj_in}{m.group(1)}', source)
            if cnt > 0:
                source = new_src
                notes.append(f'Đổi tên file input {custom_in} -> {csoj_in}.')

        if custom_out and csoj_out and custom_out.lower() != csoj_out.lower():
            pat = re.compile(r'(["\'])' + re.escape(custom_out) + r'\1', re.IGNORECASE)
            new_src, cnt = pat.subn(lambda m: f'{m.group(1)}{csoj_out}{m.group(1)}', source)
            if cnt > 0:
                source = new_src
                notes.append(f'Đổi tên file output {custom_out} -> {csoj_out}.')

    return source, ' '.join(notes)[:255]


def get_exam_judge_routing(exam: OfflineExam):
    """
    Compute (judge_id, extra_banned_judges, online_count, unavailable_reason) for routing
    submissions to `exam.selected_judges` using bridged's native `judge-id` & `banned-judges`.
    Never routes to blocked or disabled judges.
    """
    all_selected = list(exam.selected_judges.all())
    if all_selected:
        eligible = [j for j in all_selected if not j.is_blocked and not j.is_disabled]
        online_eligible = [j for j in eligible if j.online]
        eligible_names = [j.name for j in eligible]

        if not online_eligible:
            details = []
            for j in all_selected:
                if j.is_blocked:
                    details.append(f'{j.name} (Blocked)')
                elif j.is_disabled:
                    details.append(f'{j.name} (Disabled)')
                elif not j.online:
                    details.append(f'{j.name} (Offline)')
            reason = (
                'Không thể đẩy chấm: không có máy chấm được chỉ định nào đang khả dụng (Online & chưa bị tắt). '
                f'Trạng thái hiện tại: {", ".join(details)}. '
                'Vui lòng bật lại máy chấm hoặc chọn máy chấm khác trong Cấu hình kỳ thi.'
            )
            return None, None, 0, reason

        extra_banned = list(
            Judge.objects.exclude(name__in=eligible_names).values_list('name', flat=True)
        )
        # Only pin judge_id when exactly 1 eligible (non-disabled, non-blocked) judge is active
        judge_id = eligible_names[0] if len(eligible_names) == 1 else None
        return judge_id, extra_banned, len(online_eligible), ''

    online_count = Judge.objects.filter(online=True, is_blocked=False, is_disabled=False).count()
    if online_count == 0:
        return (
            None,
            None,
            0,
            'Không thể đẩy chấm: hiện không có máy chấm nào trên hệ thống đang Online và hoạt động.',
        )
    return None, None, online_count, ''


def _dispatch_submission_ids_to_bridged(submission_ids, judge_id=None, extra_banned_judges=None):
    """Send Submission packets to bridged sequentially; safe to call in a worker thread."""
    try:
        close_old_connections()
        subs = Submission.objects.filter(id__in=submission_ids).select_related('problem', 'language', 'source')
        sub_map = {s.id: s for s in subs}
        sent = 0
        failed = 0
        for sid in submission_ids:
            sub = sub_map.get(sid)
            if not sub:
                continue
            ok = judge_submission(
                sub,
                rejudge=False,
                batch_rejudge=True,
                judge_id=judge_id,
                extra_banned_judges=extra_banned_judges,
            )
            if ok:
                sent += 1
            else:
                failed += 1
        return sent, failed
    except Exception:
        logger.exception('Unexpected error dispatching offline submissions to bridged')
        return 0, len(submission_ids)
    finally:
        close_old_connections()


def enqueue_offline_submissions(
    exam: OfflineExam,
    offline_submissions,
    action: str,
    triggered_by=None,
    sync_override=None,
):
    """
    Create fresh judge.Submission + SubmissionSource + OfflineJudgeHistory entries
    for each valid OfflineSubmission, and dispatch them to bridged.
    Returns dict {queued, skipped, dispatched_async, online_judges}.
    """
    if exam.is_locked:
        raise GradingError('Kỳ thi đang bị khóa (LOCKED), không thể đẩy chấm bài.')

    valid_subs = [s for s in offline_submissions if s.can_be_judged]
    skipped = len(offline_submissions) - len(valid_subs)
    if not valid_subs:
        return {'queued': 0, 'skipped': skipped, 'dispatched_async': False, 'online_judges': 0}

    bot_profile = get_offline_bot_profile()
    judge_id, extra_banned, online_count, unavailable_reason = get_exam_judge_routing(exam)
    if online_count == 0:
        raise GradingError(unavailable_reason)

    created_dmoj_ids = []
    with transaction.atomic():
        if exam.status == OfflineExam.STATUS_DRAFT:
            exam.status = OfflineExam.STATUS_GRADING
            exam.save(update_fields=['status', 'updated_at'])

        for off_sub in valid_subs:
            old_score = off_sub.score if off_sub.dmoj_submission_id else None
            prepared_source, preprocess_note = prepare_source_for_judging(off_sub)

            dmoj_sub = Submission.objects.create(
                user=bot_profile,
                problem=off_sub.exam_problem.problem,
                language=off_sub.language,
                status='QU',
            )
            SubmissionSource.objects.create(
                submission=dmoj_sub,
                source=prepared_source,
            )

            off_sub.dmoj_submission = dmoj_sub
            off_sub.score = 0.0
            off_sub.save(update_fields=['dmoj_submission', 'score', 'updated_at'])

            OfflineJudgeHistory.objects.create(
                offline_submission=off_sub,
                dmoj_submission=dmoj_sub,
                action=action,
                old_score=old_score,
                new_score=None,
                status_result='QU',
                note=preprocess_note,
                triggered_by=triggered_by,
            )
            created_dmoj_ids.append(dmoj_sub.id)

    run_sync = sync_override if sync_override is not None else (len(created_dmoj_ids) <= SYNC_DISPATCH_THRESHOLD)
    dispatch_mode = 'sync'
    if run_sync:
        _dispatch_submission_ids_to_bridged(created_dmoj_ids, judge_id=judge_id, extra_banned_judges=extra_banned)
        dispatched_async = False
    else:
        dispatched_async = True
        try:
            from offline_judge.tasks import dispatch_offline_submissions_task
            dispatch_offline_submissions_task.delay(
                created_dmoj_ids,
                judge_id=judge_id,
                extra_banned_judges=extra_banned,
            )
            dispatch_mode = 'celery'
        except Exception:
            logger.warning(
                'Celery dispatch unavailable for exam %s, falling back to background thread',
                exam.pk,
                exc_info=True,
            )
            t = threading.Thread(
                target=_dispatch_submission_ids_to_bridged,
                args=(created_dmoj_ids, judge_id, extra_banned),
                daemon=True,
                name=f'offline-judge-exam-{exam.pk}',
            )
            t.start()
            dispatch_mode = 'thread_fallback'

    return {
        'queued': len(created_dmoj_ids),
        'skipped': skipped,
        'dispatched_async': dispatched_async,
        'dispatch_mode': dispatch_mode,
        'online_judges': online_count,
    }


def recover_stuck_queued_submissions(exam: OfflineExam, triggered_by=None):
    """
    Abort and re-enqueue all OfflineSubmissions in `exam` currently stuck in `QU`
    (e.g. after a web worker/bridged restart or judge routing change).
    """
    if exam.is_locked:
        raise GradingError('Kỳ thi đang bị khóa (LOCKED), không thể đẩy lại bài kẹt.')

    # Verify eligible online judges exist before aborting anything
    _jid, _banned, online_count, unavailable_reason = get_exam_judge_routing(exam)
    if online_count == 0:
        raise GradingError(unavailable_reason)

    stuck_subs = list(
        OfflineSubmission.objects.filter(
            exam=exam,
            is_active=True,
            match_status=OfflineSubmission.MATCH_MATCHED,
            exam_problem__isnull=False,
            language__isnull=False,
            dmoj_submission__status='QU',
        ).select_related(
            'exam', 'exam_problem', 'exam_problem__problem',
            'exam_problem__problem__data_files', 'language', 'dmoj_submission',
        )
    )
    if not stuck_subs:
        return {'queued': 0, 'skipped': 0, 'dispatched_async': False, 'dispatch_mode': 'sync', 'online_judges': online_count}

    # Best-effort abort old QU submissions on bridged so they don't remain orphaned in bridged's queue
    for off_sub in stuck_subs:
        old_dmoj = off_sub.dmoj_submission
        if old_dmoj and old_dmoj.status == 'QU':
            try:
                old_dmoj.abort()
            except Exception:
                Submission.objects.filter(pk=old_dmoj.pk, status='QU').update(status='AB', result='AB', points=0)

    return enqueue_offline_submissions(
        exam,
        stuck_subs,
        action=OfflineJudgeHistory.ACTION_REJUDGE_PROBLEM,
        triggered_by=triggered_by,
    )


def sync_exam_results(exam: OfflineExam):
    """
    Synchronize `OfflineSubmission.score` and open `OfflineJudgeHistory` rows
    from their linked `judge.Submission` records once graded by bridged.
    """
    subs = list(
        OfflineSubmission.objects.filter(exam=exam, dmoj_submission__isnull=False)
        .select_related('dmoj_submission', 'dmoj_submission__judged_on', 'exam_problem', 'exam_problem__problem')
    )
    if not subs:
        return 0

    updated_count = 0
    sub_by_dmoj_id = {}
    to_update_subs = []
    now = timezone.now()

    for off_sub in subs:
        dmoj_sub = off_sub.dmoj_submission
        sub_by_dmoj_id[dmoj_sub.id] = (off_sub, dmoj_sub)
        if not dmoj_sub.is_graded:
            continue
        computed = off_sub.compute_score_from_dmoj(dmoj_sub)
        if off_sub.score != computed:
            off_sub.score = computed
            off_sub.updated_at = now
            to_update_subs.append(off_sub)
            updated_count += 1

    if to_update_subs:
        OfflineSubmission.objects.bulk_update(to_update_subs, ['score', 'updated_at'])

    # Update pending history entries whose dmoj_submission has finished grading
    pending_histories = list(
        OfflineJudgeHistory.objects.filter(
            offline_submission__exam=exam,
            dmoj_submission_id__in=list(sub_by_dmoj_id.keys()),
            status_result__in=['', 'QU', 'P', 'G'],
        )
    )
    to_update_hist = []
    for hist in pending_histories:
        pair = sub_by_dmoj_id.get(hist.dmoj_submission_id)
        if not pair:
            continue
        off_sub, dmoj_sub = pair
        new_status = dmoj_sub.short_status or ''
        if dmoj_sub.is_graded:
            hist.status_result = new_status
            hist.new_score = off_sub.compute_score_from_dmoj(dmoj_sub)
            if dmoj_sub.judged_on and dmoj_sub.judged_on.name not in (hist.note or ''):
                prefix = f'[{dmoj_sub.judged_on.name}] '
                hist.note = (prefix + (hist.note or ''))[:255]
            to_update_hist.append(hist)
        elif new_status != hist.status_result:
            hist.status_result = new_status
            to_update_hist.append(hist)

    if to_update_hist:
        OfflineJudgeHistory.objects.bulk_update(to_update_hist, ['status_result', 'new_score', 'note'])

    return updated_count


def recalculate_exam_scores(exam: OfflineExam, triggered_by=None, exam_problem_id=None):
    """
    Recalculate scores for all graded OfflineSubmissions (e.g. after changing max_points)
    without rejudging source code on bridged, recording OfflineJudgeHistory entries.
    """
    if exam.is_locked:
        raise GradingError('Kỳ thi đang bị khóa (LOCKED), không thể tính lại điểm.')

    qs = OfflineSubmission.objects.filter(
        exam=exam,
        dmoj_submission__isnull=False,
        exam_problem__isnull=False,
    ).select_related('dmoj_submission', 'exam_problem', 'exam_problem__problem')

    if exam_problem_id:
        qs = qs.filter(exam_problem_id=exam_problem_id)

    checked = 0
    changed = 0
    histories_to_create = []
    subs_to_update = []
    now = timezone.now()

    with transaction.atomic():
        for off_sub in qs:
            dmoj_sub = off_sub.dmoj_submission
            if not dmoj_sub.is_graded:
                continue
            checked += 1
            old_score = off_sub.score
            new_score = off_sub.compute_score_from_dmoj(dmoj_sub)
            if old_score != new_score:
                off_sub.score = new_score
                off_sub.updated_at = now
                subs_to_update.append(off_sub)
                histories_to_create.append(
                    OfflineJudgeHistory(
                        offline_submission=off_sub,
                        dmoj_submission=dmoj_sub,
                        action=OfflineJudgeHistory.ACTION_RECALCULATE,
                        old_score=old_score,
                        new_score=new_score,
                        status_result=dmoj_sub.short_status or '',
                        note=f'Tính lại theo thang điểm {off_sub.exam_problem.max_points}',
                        triggered_by=triggered_by,
                    )
                )
                changed += 1

        if subs_to_update:
            OfflineSubmission.objects.bulk_update(subs_to_update, ['score', 'updated_at'])
        if histories_to_create:
            OfflineJudgeHistory.objects.bulk_create(histories_to_create)

    return {'checked': checked, 'changed': changed}


def get_exam_grading_summary(exam: OfflineExam):
    """Return aggregate progress metrics for the grading dashboard & AJAX polling."""
    qs = OfflineSubmission.objects.filter(
        exam=exam,
        is_active=True,
        match_status=OfflineSubmission.MATCH_MATCHED,
        exam_problem__isnull=False,
        language__isnull=False,
    ).select_related('dmoj_submission')

    summary = {
        'total': 0,
        'not_judged': 0,
        'queued': 0,
        'processing': 0,
        'grading': 0,
        'in_progress': 0,
        'completed': 0,
        'ac': 0,
        'pac': 0,
        'wa': 0,
        'tle_mle': 0,
        'ce': 0,
        'ie': 0,
        'other': 0,
        'percent': 0,
    }

    for sub in qs:
        summary['total'] += 1
        dmoj_sub = sub.dmoj_submission
        if dmoj_sub is None:
            summary['not_judged'] += 1
            continue
        st = dmoj_sub.status
        if st == 'QU':
            summary['queued'] += 1
            summary['in_progress'] += 1
        elif st == 'P':
            summary['processing'] += 1
            summary['in_progress'] += 1
        elif st == 'G':
            summary['grading'] += 1
            summary['in_progress'] += 1
        else:
            summary['completed'] += 1
            code = dmoj_sub.short_status
            if code == 'AC':
                summary['ac'] += 1
            elif code == 'PAC':
                summary['pac'] += 1
            elif code == 'WA':
                summary['wa'] += 1
            elif code in ('TLE', 'MLE'):
                summary['tle_mle'] += 1
            elif code == 'CE':
                summary['ce'] += 1
            elif code == 'IE':
                summary['ie'] += 1
            else:
                summary['other'] += 1

    if summary['total'] > 0:
        summary['percent'] = round((summary['completed'] / summary['total']) * 100.0, 1)
    return summary
