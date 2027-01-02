from collections import defaultdict

from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View

from offline_judge.mixins import (
    OfflineJudgeAccessMixin,
    get_accessible_exam_or_403,
    log_exam_package_event,
)
from offline_judge.models import (
    OfflineExamMossResult,
    OfflineExamPackageLog,
    OfflineSubmission,
)
from offline_judge.services.moss_check import (
    clear_moss_progress,
    get_moss_progress,
    resolve_moss_language_group,
    run_offline_moss,
    set_moss_progress,
)
from offline_judge.tasks import run_offline_moss_task


class ExamMossView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/moss.html'

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        has_moss_api_key = bool(getattr(settings, 'MOSS_API_KEY', None))
        languages = [lg for lg, _ in OfflineExamMossResult.LANG_MAPPING]

        exam_problems = list(exam.exam_problems.select_related('problem').order_by('order', 'id'))

        # Count currently available active matched submissions per (ep_id, lang_group)
        avail_counts = defaultdict(int)
        seen_pairs = set()
        active_subs = (
            OfflineSubmission.objects.filter(
                exam=exam,
                is_active=True,
                match_status=OfflineSubmission.MATCH_MATCHED,
                exam_problem__isnull=False,
                language__isnull=False,
            )
            .exclude(source_code='')
            .select_related('language')
            .only('id', 'student_id', 'exam_problem_id', 'language__common_name', 'language__key')
        )
        for sub in active_subs:
            lg = resolve_moss_language_group(sub.language)
            if not lg:
                continue
            key = (sub.exam_problem_id, lg, sub.student_id)
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            avail_counts[(sub.exam_problem_id, lg)] += 1

        # Load existing MOSS results
        results_qs = (
            OfflineExamMossResult.objects.filter(exam=exam)
            .select_related('exam_problem__problem', 'triggered_by')
            .order_by('exam_problem__order', 'id')
        )
        result_map = {}
        latest_run = None
        for r in results_qs:
            result_map[(r.exam_problem_id, r.language_group)] = r
            if latest_run is None or r.created_at > latest_run.created_at:
                latest_run = r

        matrix_rows = []
        total_eligible_pairs = 0
        for ep in exam_problems:
            cells = []
            for lg in languages:
                avail = avail_counts.get((ep.pk, lg), 0)
                if avail >= 2:
                    total_eligible_pairs += 1
                cells.append({
                    'lang': lg,
                    'available': avail,
                    'result': result_map.get((ep.pk, lg)),
                })
            matrix_rows.append({
                'ep': ep,
                'cells': cells,
            })

        prog = get_moss_progress(exam.pk)
        is_running = bool(prog and prog.get('status') == 'RUNNING')

        return render(
            request,
            self.template_name,
            {
                'title': _('Kiểm tra đạo văn MOSS: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'moss',
                'exam': exam,
                'has_moss_api_key': has_moss_api_key,
                'languages': languages,
                'exam_problems': exam_problems,
                'matrix_rows': matrix_rows,
                'has_results': bool(result_map),
                'latest_run': latest_run,
                'total_eligible_pairs': total_eligible_pairs,
                'progress': prog,
                'is_running': is_running,
            },
        )


class ExamMossRunView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        if not getattr(settings, 'MOSS_API_KEY', None):
            messages.error(request, _('Hệ thống chưa cấu hình MOSS_API_KEY trong local_settings.py.'))
            return redirect('offline_judge:exam_moss', pk=exam.pk)

        if not exam.exam_problems.exists():
            messages.error(request, _('Kỳ thi chưa có bài tập nào để quét MOSS.'))
            return redirect('offline_judge:exam_moss', pk=exam.pk)

        raw_m = (request.POST.get('sensitivity') or '10').strip()
        try:
            sensitivity = max(2, min(500, int(raw_m)))
        except ValueError:
            sensitivity = 10

        only_positive_score = request.POST.get('only_positive_score') == '1'
        anonymize_names = request.POST.get('anonymize_names') == '1'

        raw_ep = (request.POST.get('exam_problem_id') or '').strip()
        exam_problem_id = int(raw_ep) if raw_ep.isdigit() else None
        if exam_problem_id and not exam.exam_problems.filter(pk=exam_problem_id).exists():
            messages.error(request, _('Bài thi được chọn không hợp lệ.'))
            return redirect('offline_judge:exam_moss', pk=exam.pk)

        run_sync = request.POST.get('run_sync') == '1'
        set_moss_progress(exam.pk, 2, 'Đang gửi yêu cầu kiểm tra MOSS vào hàng đợi...')

        if run_sync:
            try:
                res = run_offline_moss(
                    exam_id=exam.pk,
                    actor_id=request.user.pk,
                    sensitivity=sensitivity,
                    only_positive_score=only_positive_score,
                    anonymize_names=anonymize_names,
                    exam_problem_id=exam_problem_id,
                )
                messages.success(request, res.get('summary') or _('Đã chạy xong MOSS.'))
            except Exception as exc:
                messages.error(request, _('Chạy MOSS thất bại: %(err)s') % {'err': exc})
            return redirect('offline_judge:exam_moss', pk=exam.pk)

        try:
            run_offline_moss_task.delay(
                exam_id=exam.pk,
                actor_id=request.user.pk,
                sensitivity=sensitivity,
                only_positive_score=only_positive_score,
                anonymize_names=anonymize_names,
                exam_problem_id=exam_problem_id,
            )
            messages.info(request, _('Đã gửi tác vụ quét MOSS chạy ngầm qua Celery. Tiến độ sẽ tự động cập nhật ngay bên dưới...'))
        except Exception:
            try:
                res = run_offline_moss(
                    exam_id=exam.pk,
                    actor_id=request.user.pk,
                    sensitivity=sensitivity,
                    only_positive_score=only_positive_score,
                    anonymize_names=anonymize_names,
                    exam_problem_id=exam_problem_id,
                )
                messages.success(request, res.get('summary') or _('Đã chạy xong MOSS.'))
            except Exception as exc:
                messages.error(request, _('Chạy MOSS thất bại: %(err)s') % {'err': exc})

        return redirect('offline_judge:exam_moss', pk=exam.pk)


class ExamMossProgressAjaxView(OfflineJudgeAccessMixin, View):
    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        prog = get_moss_progress(exam.pk) or {'status': 'IDLE', 'percent': 0, 'stage': '', 'message': ''}
        resp = JsonResponse({
            'ok': True,
            'status': prog.get('status', 'IDLE'),
            'percent': prog.get('percent', 0),
            'stage': prog.get('stage', ''),
            'message': prog.get('message', ''),
        })
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        resp['Pragma'] = 'no-cache'
        return resp


class ExamMossDeleteView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        deleted_count, _details = OfflineExamMossResult.objects.filter(exam=exam).delete()
        clear_moss_progress(exam.pk)
        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_DELETE_MOSS,
            actor=request.user,
            request=request,
            detail=f'Đã xóa {deleted_count} bản ghi kết quả MOSS của kỳ thi.',
        )
        messages.success(request, _('Đã xóa toàn bộ kết quả MOSS của kỳ thi.'))
        return redirect('offline_judge:exam_moss', pk=exam.pk)
