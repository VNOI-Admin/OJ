from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from judge.models import Judge, Submission
from offline_judge.mixins import OfflineJudgeAccessMixin, get_accessible_exam_or_403
from offline_judge.models import OfflineExam, OfflineExamProblem, OfflineJudgeHistory, OfflineSubmission
from offline_judge.services.grading import (
    GradingError,
    enqueue_offline_submissions,
    get_exam_grading_summary,
    recalculate_exam_scores,
    recover_stuck_queued_submissions,
    sync_exam_results,
)


def _redirect_back_to_grading(request, exam_pk):
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER')
    base_url = reverse('offline_judge:exam_grading', args=[exam_pk])
    if next_url and base_url in next_url:
        return redirect(next_url)
    return redirect(base_url)


def _format_submission_row_payload(sub: OfflineSubmission):
    dmoj = sub.dmoj_submission
    if dmoj is None:
        return {
            'id': sub.pk,
            'has_dmoj': False,
            'dmoj_id': None,
            'is_graded': True,
            'in_progress': False,
            'status': 'NONE',
            'short_status': 'Chưa chấm',
            'long_status': 'Chưa gửi chấm',
            'result_class': '',
            'score': 0.0,
            'max_points': sub.exam_problem.max_points if sub.exam_problem else 0.0,
            'case_points': 0,
            'case_total': 0,
            'time': None,
            'memory': None,
            'judged_on': '—',
            'current_testcase': 0,
            'status_url': '',
            'source_url': '',
        }

    return {
        'id': sub.pk,
        'has_dmoj': True,
        'dmoj_id': dmoj.pk,
        'is_graded': dmoj.is_graded,
        'in_progress': dmoj.status in Submission.IN_PROGRESS_GRADING_STATUS,
        'status': dmoj.status,
        'short_status': dmoj.short_status or dmoj.status,
        'long_status': str(dmoj.long_status or ''),
        'result_class': dmoj.result_class or dmoj.status,
        'score': round(sub.score, 3),
        'max_points': sub.exam_problem.max_points if sub.exam_problem else 0.0,
        'case_points': dmoj.case_points,
        'case_total': dmoj.case_total,
        'time': round(dmoj.time, 3) if dmoj.time is not None else None,
        'memory': round(dmoj.memory / 1024.0, 2) if dmoj.memory is not None else None,
        'judged_on': dmoj.judged_on.name if dmoj.judged_on else '—',
        'current_testcase': dmoj.current_testcase or 0,
        'status_url': reverse('submission_status', args=[dmoj.pk]),
        'source_url': reverse('submission_source', args=[dmoj.pk]),
    }


class ExamGradingDashboardView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/grading.html'
    paginate_by = 50

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        sync_exam_results(exam)

        exam_problems = list(exam.exam_problems.select_related('problem').order_by('order', 'id'))
        summary = get_exam_grading_summary(exam)

        qs = (
            OfflineSubmission.objects.filter(
                exam=exam,
                is_active=True,
                match_status=OfflineSubmission.MATCH_MATCHED,
                exam_problem__isnull=False,
                language__isnull=False,
            )
            .select_related(
                'student',
                'exam_problem',
                'exam_problem__problem',
                'language',
                'dmoj_submission',
                'dmoj_submission__judged_on',
            )
            .order_by('student__folder_name', 'exam_problem__order', 'id')
        )

        problem_filter = (request.GET.get('exam_problem') or '').strip()
        if problem_filter.isdigit():
            qs = qs.filter(exam_problem_id=int(problem_filter))

        verdict_filter = (request.GET.get('verdict') or '').strip()
        if verdict_filter == 'NOT_JUDGED':
            qs = qs.filter(dmoj_submission__isnull=True)
        elif verdict_filter == 'IN_PROGRESS':
            qs = qs.filter(dmoj_submission__status__in=Submission.IN_PROGRESS_GRADING_STATUS)
        elif verdict_filter == 'CE':
            qs = qs.filter(dmoj_submission__status='CE')
        elif verdict_filter == 'IE':
            qs = qs.filter(dmoj_submission__status='IE')
        elif verdict_filter == 'ERRORS':
            qs = qs.filter(dmoj_submission__status__in=('CE', 'IE', 'AB'))
        elif verdict_filter in ('AC', 'PAC', 'WA', 'TLE', 'MLE', 'RTE', 'OLE', 'IR'):
            qs = qs.filter(dmoj_submission__result=verdict_filter)

        search_q = (request.GET.get('q') or '').strip()
        if search_q:
            qs = qs.filter(
                Q(student__folder_name__icontains=search_q)
                | Q(student__student_code__icontains=search_q)
                | Q(student__exam_code__icontains=search_q)
                | Q(student__full_name__icontains=search_q)
                | Q(original_filename__icontains=search_q)
            )

        paginator = Paginator(qs, self.paginate_by)
        page_obj = paginator.get_page(request.GET.get('page') or 1)
        page_subs = list(page_obj.object_list)

        selected_judges = list(exam.selected_judges.filter(is_blocked=False).order_by('-online', 'tier', 'name'))
        effective_judges = selected_judges or list(
            Judge.objects.filter(is_blocked=False, is_disabled=False).order_by('-online', 'tier', 'name')
        )

        unmatched_issues_count = OfflineSubmission.objects.filter(exam=exam).exclude(
            match_status=OfflineSubmission.MATCH_MATCHED
        ).count()
        history_count = OfflineJudgeHistory.objects.filter(offline_submission__exam=exam).count()

        query_params = request.GET.copy()
        query_params.pop('page', None)
        query_string = query_params.urlencode()

        return render(
            request,
            self.template_name,
            {
                'title': _('Chấm bài: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'grading',
                'exam': exam,
                'exam_problems': exam_problems,
                'summary': summary,
                'submissions': page_subs,
                'visible_sub_ids': ','.join(str(s.pk) for s in page_subs),
                'page_obj': page_obj,
                'paginator': paginator,
                'is_paginated': page_obj.has_other_pages(),
                'effective_judges': effective_judges,
                'has_selected_judges': bool(selected_judges),
                'unmatched_issues_count': unmatched_issues_count,
                'history_count': history_count,
                'problem_filter': problem_filter,
                'verdict_filter': verdict_filter,
                'search_q': search_q,
                'query_string': query_string,
            },
        )


class ExamGradingProgressAjaxView(OfflineJudgeAccessMixin, View):
    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        sync_exam_results(exam)
        summary = get_exam_grading_summary(exam)

        raw_ids = (request.GET.get('ids') or '').strip()
        sub_ids = [int(x) for x in raw_ids.split(',') if x.strip().isdigit()][:100]

        rows = []
        if sub_ids:
            subs = (
                OfflineSubmission.objects.filter(exam=exam, pk__in=sub_ids)
                .select_related('exam_problem', 'dmoj_submission', 'dmoj_submission__judged_on')
            )
            for s in subs:
                rows.append(_format_submission_row_payload(s))

        selected_judges = list(exam.selected_judges.filter(is_blocked=False).order_by('-online', 'tier', 'name'))
        effective_judges = selected_judges or list(
            Judge.objects.filter(is_blocked=False, is_disabled=False).order_by('-online', 'tier', 'name')
        )
        judges_data = [
            {
                'name': j.name,
                'online': j.online and not j.is_disabled,
                'load': round(j.load, 2) if j.load is not None else None,
            }
            for j in effective_judges
        ]

        return JsonResponse({
            'ok': True,
            'summary': summary,
            'rows': rows,
            'judges': judges_data,
        })


class ExamJudgeAllView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        mode = (request.POST.get('mode') or 'unjudged').strip()

        qs = OfflineSubmission.objects.filter(
            exam=exam,
            is_active=True,
            match_status=OfflineSubmission.MATCH_MATCHED,
            exam_problem__isnull=False,
            language__isnull=False,
        ).select_related('exam', 'exam_problem', 'exam_problem__problem', 'exam_problem__problem__data_files', 'language', 'dmoj_submission')

        if mode == 'unjudged':
            qs = qs.filter(Q(dmoj_submission__isnull=True) | Q(dmoj_submission__status__in=('IE', 'AB')))
            action = OfflineJudgeHistory.ACTION_INITIAL_JUDGE
        else:
            # Exclude ones currently mid-grading to avoid duplicate queue races
            qs = qs.exclude(dmoj_submission__status__in=Submission.IN_PROGRESS_GRADING_STATUS)
            action = OfflineJudgeHistory.ACTION_INITIAL_JUDGE

        target_subs = list(qs)
        if not target_subs:
            messages.info(request, _('Không có bài nộp hợp lệ nào cần đẩy chấm.'))
            return _redirect_back_to_grading(request, exam.pk)

        try:
            result = enqueue_offline_submissions(exam, target_subs, action=action, triggered_by=request.user)
        except GradingError as exc:
            messages.error(request, str(exc))
        else:
            msg = _('Đã đưa %(cnt)d bài nộp vào hàng đợi chấm CSOJ.') % {'cnt': result['queued']}
            if result.get('dispatch_mode') == 'celery':
                msg += ' ' + _('(Đang đẩy qua Celery worker, tiến độ sẽ tự cập nhật bên dưới.)')
            elif result['dispatched_async']:
                msg += ' ' + _('(Đang đẩy theo nền, tiến độ sẽ tự cập nhật bên dưới.)')
            messages.success(request, msg)
        return _redirect_back_to_grading(request, exam.pk)


class ExamRecoverQueuedView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        try:
            result = recover_stuck_queued_submissions(exam, triggered_by=request.user)
        except GradingError as exc:
            messages.error(request, str(exc))
        else:
            if result['queued'] == 0:
                messages.info(request, _('Hiện không có bài nộp nào đang ở trạng thái chờ (QU).'))
            else:
                messages.success(
                    request,
                    _('Đã hủy và đẩy chấm lại %(cnt)d bài bị kẹt ở trạng thái chờ (QU).') % {'cnt': result['queued']},
                )
        return _redirect_back_to_grading(request, exam.pk)


class ExamRejudgeProblemView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        ep_id = (request.POST.get('exam_problem') or '').strip()
        if not ep_id.isdigit():
            messages.error(request, _('Vui lòng chọn bài thi cần chấm lại.'))
            return _redirect_back_to_grading(request, exam.pk)

        ep = get_object_or_404(OfflineExamProblem, pk=int(ep_id), exam=exam)
        target_subs = list(
            OfflineSubmission.objects.filter(
                exam=exam,
                exam_problem=ep,
                is_active=True,
                match_status=OfflineSubmission.MATCH_MATCHED,
                language__isnull=False,
            )
            .exclude(dmoj_submission__status__in=Submission.IN_PROGRESS_GRADING_STATUS)
            .select_related('exam', 'exam_problem', 'exam_problem__problem', 'exam_problem__problem__data_files', 'language', 'dmoj_submission')
        )
        if not target_subs:
            messages.info(request, _('Không có bài nộp hợp lệ nào của bài %(code)s cần chấm lại.') % {'code': ep.effective_code})
            return _redirect_back_to_grading(request, exam.pk)

        try:
            result = enqueue_offline_submissions(
                exam,
                target_subs,
                action=OfflineJudgeHistory.ACTION_REJUDGE_PROBLEM,
                triggered_by=request.user,
            )
        except GradingError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                _('Đã đẩy chấm lại %(cnt)d bài nộp cho bài %(code)s.') % {'cnt': result['queued'], 'code': ep.effective_code},
            )
        return _redirect_back_to_grading(request, exam.pk)


class SubmissionRejudgeSingleView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk, sub_pk):
        exam = get_accessible_exam_or_403(request, pk)
        sub = get_object_or_404(
            OfflineSubmission.objects.select_related(
                'exam', 'student', 'exam_problem', 'exam_problem__problem',
                'exam_problem__problem__data_files', 'language', 'dmoj_submission',
            ),
            pk=sub_pk,
            exam=exam,
        )
        if sub.dmoj_submission and sub.dmoj_submission.status in Submission.IN_PROGRESS_GRADING_STATUS:
            messages.warning(request, _('Bài nộp này đang trong hàng đợi hoặc đang được chấm.'))
            return _redirect_back_to_grading(request, exam.pk)

        action = (
            OfflineJudgeHistory.ACTION_REJUDGE_SINGLE
            if sub.dmoj_submission_id
            else OfflineJudgeHistory.ACTION_INITIAL_JUDGE
        )
        try:
            result = enqueue_offline_submissions(
                exam,
                [sub],
                action=action,
                triggered_by=request.user,
                sync_override=True,
            )
        except GradingError as exc:
            messages.error(request, str(exc))
        else:
            if result['queued']:
                messages.success(
                    request,
                    _('Đã đẩy chấm bài %(file)s của thí sinh %(stu)s.')
                    % {'file': sub.original_filename, 'stu': sub.student.folder_name},
                )
            else:
                messages.error(request, _('Bài nộp này chưa đủ điều kiện chấm (cần ở trạng thái Khớp hợp lệ & File chính).'))
        return _redirect_back_to_grading(request, exam.pk)


class SubmissionAbortView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk, sub_pk):
        exam = get_accessible_exam_or_403(request, pk)
        sub = get_object_or_404(OfflineSubmission.objects.select_related('dmoj_submission'), pk=sub_pk, exam=exam)
        if not sub.dmoj_submission or sub.dmoj_submission.is_graded:
            messages.info(request, _('Bài nộp này đã chấm xong hoặc chưa gửi chấm.'))
            return _redirect_back_to_grading(request, exam.pk)
        try:
            sub.dmoj_submission.abort()
            messages.success(request, _('Đã gửi yêu cầu hủy chấm cho bài nộp #%(id)d.') % {'id': sub.dmoj_submission_id})
        except Exception as exc:
            messages.error(request, _('Không thể gửi lệnh hủy chấm tới bridged: %(err)s') % {'err': exc})
        return _redirect_back_to_grading(request, exam.pk)


class ExamRecalculateScoresView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        ep_id_raw = (request.POST.get('exam_problem') or '').strip()
        ep_id = int(ep_id_raw) if ep_id_raw.isdigit() else None
        try:
            res = recalculate_exam_scores(exam, triggered_by=request.user, exam_problem_id=ep_id)
        except GradingError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                _('Đã tính lại điểm trên %(checked)d bài đã chấm: cập nhật %(changed)d bài có thay đổi điểm (không cần chấm lại code).')
                % res,
            )
        return _redirect_back_to_grading(request, exam.pk)


class ExamHistoryView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/history.html'
    paginate_by = 50

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        sync_exam_results(exam)

        exam_problems = list(exam.exam_problems.select_related('problem').order_by('order', 'id'))
        qs = (
            OfflineJudgeHistory.objects.filter(offline_submission__exam=exam)
            .select_related(
                'offline_submission',
                'offline_submission__student',
                'offline_submission__exam_problem',
                'dmoj_submission',
                'triggered_by',
            )
            .order_by('-created_at', '-id')
        )

        action_filter = (request.GET.get('action') or '').strip()
        if action_filter in dict(OfflineJudgeHistory.ACTION_CHOICES):
            qs = qs.filter(action=action_filter)

        problem_filter = (request.GET.get('exam_problem') or '').strip()
        if problem_filter.isdigit():
            qs = qs.filter(offline_submission__exam_problem_id=int(problem_filter))

        search_q = (request.GET.get('q') or '').strip()
        if search_q:
            qs = qs.filter(
                Q(offline_submission__student__folder_name__icontains=search_q)
                | Q(offline_submission__student__student_code__icontains=search_q)
                | Q(offline_submission__original_filename__icontains=search_q)
                | Q(note__icontains=search_q)
            )

        paginator = Paginator(qs, self.paginate_by)
        page_obj = paginator.get_page(request.GET.get('page') or 1)

        query_params = request.GET.copy()
        query_params.pop('page', None)
        query_string = query_params.urlencode()

        return render(
            request,
            self.template_name,
            {
                'title': _('Lịch sử chấm bài: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'grading',
                'exam': exam,
                'exam_problems': exam_problems,
                'histories': page_obj.object_list,
                'page_obj': page_obj,
                'paginator': paginator,
                'is_paginated': page_obj.has_other_pages(),
                'action_choices': OfflineJudgeHistory.ACTION_CHOICES,
                'action_filter': action_filter,
                'problem_filter': problem_filter,
                'search_q': search_q,
                'query_string': query_string,
            },
        )
