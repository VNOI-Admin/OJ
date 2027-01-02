import json
import os
import shutil

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from judge.models import Judge, Language, Problem
from judge.utils.views import DiggPaginatorMixin, TitleMixin
from offline_judge.forms import OfflineExamForm, OfflineExamProblemCreateFormSet, OfflineExamProblemFormSet
from offline_judge.mixins import OfflineJudgeAccessMixin, get_accessible_exam_or_403
from offline_judge.models import OfflineExam, OfflineExamProblem


def _get_exam_form_extra_context(exam=None):
    enabled_languages = list(
        Language.objects.filter(is_disabled=False)
        .order_by('key')
        .values('id', 'key', 'name', 'extension')
    )
    judges = list(
        Judge.objects.filter(is_blocked=False)
        .annotate(runtime_count=Count('runtimes'))
        .order_by('-online', 'tier', 'name')
    )
    return {
        'enabled_languages': enabled_languages,
        'enabled_languages_json': json.dumps(enabled_languages, ensure_ascii=False),
        'all_judges': judges,
    }


def _describe_problem_io(problem):
    """Return human-readable summary of a CSOJ Problem's configured I/O mode."""
    io_info = problem.io_method
    method = io_info.get('method')
    if method == 'file':
        return f"File: {io_info.get('input', '?')} / {io_info.get('output', '?')}"
    if method == 'standard':
        return 'Standard I/O (stdin/stdout)'
    return 'Không xác định / Thủ công'


class ExamListView(OfflineJudgeAccessMixin, DiggPaginatorMixin, TitleMixin, ListView):
    model = OfflineExam
    template_name = 'offline_judge/exam_list.html'
    context_object_name = 'exams'
    paginate_by = 20
    title = _('Chấm bài Offline')
    content_title = _('Danh sách kỳ thi Offline')

    def get_queryset(self):
        qs = (
            OfflineExam.objects.select_related('created_by')
            .annotate(
                problem_count=Count('exam_problems', distinct=True),
                student_count=Count('students', distinct=True),
                submission_count=Count('submissions', filter=Q(submissions__is_active=True), distinct=True),
            )
            .order_by('-exam_date', '-created_at')
        )
        user = self.request.user
        if not user.is_superuser:
            qs = qs.filter(
                Q(restrict_to_council=False)
                | Q(created_by=user)
                | Q(created_by__isnull=True)
                | Q(collaborators=user)
            ).distinct()
        q = (self.request.GET.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        status = (self.request.GET.get('status') or '').strip()
        if status in dict(OfflineExam.STATUS_CHOICES):
            qs = qs.filter(status=status)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['tab'] = 'list'
        context['search_query'] = (self.request.GET.get('q') or '').strip()
        context['selected_status'] = (self.request.GET.get('status') or '').strip()
        context['status_choices'] = OfflineExam.STATUS_CHOICES
        context['online_judge_count'] = Judge.objects.filter(
            online=True, is_blocked=False, is_disabled=False
        ).count()
        context['total_judge_count'] = Judge.objects.filter(is_blocked=False).count()
        return context


class ExamCreateView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/exam_form.html'

    def _build_context(self, form, problem_formset):
        ctx = _get_exam_form_extra_context()
        ctx.update({
            'title': _('Tạo kỳ thi Offline mới'),
            'content_title': _('Tạo kỳ thi Offline mới'),
            'tab': 'create',
            'is_edit': False,
            'exam': None,
            'form': form,
            'problem_formset': problem_formset,
        })
        return ctx

    def get(self, request):
        form = OfflineExamForm()
        problem_formset = OfflineExamProblemCreateFormSet(prefix='problems')
        return render(request, self.template_name, self._build_context(form, problem_formset))

    def post(self, request):
        form = OfflineExamForm(request.POST)
        problem_formset = OfflineExamProblemCreateFormSet(request.POST, prefix='problems')
        if form.is_valid() and problem_formset.is_valid():
            with transaction.atomic():
                exam = form.save(commit=False)
                exam.created_by = request.user
                exam.save()
                form.save_m2m()
                # Ensure all languages referenced in ext_mapping are also included in allowed_languages
                mapped_keys = set(exam.get_normalized_ext_mapping().values())
                if mapped_keys:
                    mapped_langs = Language.objects.filter(key__in=mapped_keys, is_disabled=False)
                    exam.allowed_languages.add(*mapped_langs)

                problem_formset.instance = exam
                problem_formset.save()

            messages.success(request, _('Đã tạo kỳ thi offline "%(name)s".') % {'name': exam.name})
            return redirect('offline_judge:exam_detail', pk=exam.pk)

        return render(request, self.template_name, self._build_context(form, problem_formset))


class ExamEditView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/exam_form.html'

    def _get_exam(self, request, pk):
        return get_accessible_exam_or_403(request, pk)

    def _build_context(self, exam, form, problem_formset):
        ctx = _get_exam_form_extra_context(exam)
        ctx.update({
            'title': _('Cấu hình: %(name)s') % {'name': exam.name},
            'content_title': exam.name,
            'tab': 'edit',
            'is_edit': True,
            'exam': exam,
            'form': form,
            'problem_formset': problem_formset,
        })
        return ctx

    def get(self, request, pk):
        exam = self._get_exam(request, pk)
        form = OfflineExamForm(instance=exam)
        problem_formset = OfflineExamProblemFormSet(
            instance=exam,
            prefix='problems',
            queryset=exam.exam_problems.select_related('problem', 'problem__data_files').order_by('order', 'id'),
        )
        return render(request, self.template_name, self._build_context(exam, form, problem_formset))

    def post(self, request, pk):
        exam = self._get_exam(request, pk)
        if exam.is_locked:
            messages.error(
                request,
                _('Kỳ thi đang ở trạng thái Đã khóa (LOCKED). Hãy mở khóa trước khi chỉnh sửa cấu hình.'),
            )
            return redirect('offline_judge:exam_detail', pk=exam.pk)

        form = OfflineExamForm(request.POST, instance=exam)
        problem_formset = OfflineExamProblemFormSet(
            request.POST,
            instance=exam,
            prefix='problems',
            queryset=exam.exam_problems.select_related('problem', 'problem__data_files').order_by('order', 'id'),
        )
        if form.is_valid() and problem_formset.is_valid():
            with transaction.atomic():
                exam = form.save()
                mapped_keys = set(exam.get_normalized_ext_mapping().values())
                if mapped_keys:
                    mapped_langs = Language.objects.filter(key__in=mapped_keys, is_disabled=False)
                    exam.allowed_languages.add(*mapped_langs)
                problem_formset.save()

            messages.success(request, _('Đã lưu cấu hình kỳ thi "%(name)s".') % {'name': exam.name})
            return redirect('offline_judge:exam_detail', pk=exam.pk)

        return render(request, self.template_name, self._build_context(exam, form, problem_formset))


class ExamDetailView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/exam_detail.html'

    def get(self, request, pk):
        get_accessible_exam_or_403(request, pk)
        exam = get_object_or_404(
            OfflineExam.objects.select_related('created_by').prefetch_related(
                'allowed_languages',
                'selected_judges',
                'collaborators',
            ),
            pk=pk,
        )
        exam_problems = list(
            exam.exam_problems.select_related('problem', 'problem__data_files')
            .annotate(submission_count=Count('submissions', filter=Q(submissions__is_active=True)))
            .order_by('order', 'id')
        )
        problem_rows = []
        for ep in exam_problems:
            io_info = ep.problem.io_method
            io_mismatch = False
            if ep.input_file or ep.output_file:
                if io_info.get('method') == 'file':
                    if (
                        (ep.input_file and ep.input_file.lower() != (io_info.get('input') or '').lower())
                        or (ep.output_file and ep.output_file.lower() != (io_info.get('output') or '').lower())
                    ):
                        io_mismatch = True
                else:
                    io_mismatch = True
            problem_rows.append({
                'obj': ep,
                'csoj_io_label': _describe_problem_io(ep.problem),
                'csoj_io_method': io_info.get('method'),
                'io_mismatch': io_mismatch,
            })

        selected_judges = list(exam.selected_judges.order_by('-online', 'tier', 'name'))
        effective_judges = selected_judges or list(
            Judge.objects.filter(is_blocked=False, is_disabled=False).order_by('-online', 'tier', 'name')
        )

        ext_mapping_items = sorted(exam.get_normalized_ext_mapping().items())
        student_count = exam.students.count()
        total_submissions = exam.submissions.count()
        active_submissions = exam.submissions.filter(is_active=True).count()
        temp_dir = exam.get_temp_storage_dir()
        temp_dir_exists = os.path.isdir(temp_dir)

        return render(
            request,
            self.template_name,
            {
                'title': exam.name,
                'content_title': exam.name,
                'tab': 'detail',
                'exam': exam,
                'problem_rows': problem_rows,
                'selected_judges': selected_judges,
                'effective_judges': effective_judges,
                'ext_mapping_items': ext_mapping_items,
                'student_count': student_count,
                'total_submissions': total_submissions,
                'active_submissions': active_submissions,
                'temp_dir_exists': temp_dir_exists,
                'status_choices': OfflineExam.STATUS_CHOICES,
            },
        )


class ExamToggleStatusView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        new_status = (request.POST.get('status') or '').strip()
        valid_statuses = dict(OfflineExam.STATUS_CHOICES)
        if new_status not in valid_statuses:
            messages.error(request, _('Trạng thái không hợp lệ.'))
        else:
            exam.status = new_status
            exam.save(update_fields=['status', 'updated_at'])
            messages.success(
                request,
                _('Đã chuyển trạng thái kỳ thi sang "%(status)s".') % {'status': valid_statuses[new_status]},
            )
        next_url = request.POST.get('next') or reverse('offline_judge:exam_detail', args=[exam.pk])
        return redirect(next_url)


class ExamDeleteView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/exam_confirm_delete.html'

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        return render(
            request,
            self.template_name,
            {
                'title': _('Xóa kỳ thi: %(name)s') % {'name': exam.name},
                'content_title': _('Xác nhận xóa kỳ thi Offline'),
                'tab': 'detail',
                'exam': exam,
                'problem_count': exam.exam_problems.count(),
                'student_count': exam.students.count(),
                'submission_count': exam.submissions.count(),
            },
        )

    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        if exam.is_locked:
            messages.error(request, _('Không thể xóa kỳ thi đang bị khóa (LOCKED). Hãy mở khóa trước.'))
            return redirect('offline_judge:exam_detail', pk=exam.pk)

        exam_name = exam.name
        temp_dir = exam.get_temp_storage_dir()
        pkg_dir = exam.get_private_package_dir()
        exam.delete()
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.isdir(pkg_dir):
            shutil.rmtree(pkg_dir, ignore_errors=True)
        messages.success(request, _('Đã xóa kỳ thi offline "%(name)s".') % {'name': exam_name})
        return redirect('offline_judge:exam_list')


class ExamReorderProblemsAjaxView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        if exam.is_locked:
            return JsonResponse({'ok': False, 'error': 'Kỳ thi đang bị khóa.'}, status=400)
        try:
            payload = json.loads(request.body.decode('utf-8'))
            ordered_ids = [int(x) for x in payload.get('order', [])]
        except (ValueError, TypeError, json.JSONDecodeError):
            return JsonResponse({'ok': False, 'error': 'Dữ liệu thứ tự không hợp lệ.'}, status=400)

        ep_map = {ep.pk: ep for ep in exam.exam_problems.all()}
        with transaction.atomic():
            position = 1
            seen = set()
            for ep_id in ordered_ids:
                if ep_id in ep_map and ep_id not in seen:
                    ep = ep_map[ep_id]
                    if ep.order != position:
                        ep.order = position
                        ep.save(update_fields=['order'])
                    seen.add(ep_id)
                    position += 1
            for ep_id, ep in ep_map.items():
                if ep_id not in seen:
                    if ep.order != position:
                        ep.order = position
                        ep.save(update_fields=['order'])
                    position += 1
        return JsonResponse({'ok': True})


class ProblemSearchSelect2View(OfflineJudgeAccessMixin, View):
    """Select2 AJAX search over CSOJ Problem bank (supports private/org problems visible to staff)."""

    paginate_by = 20

    def get(self, request):
        term = (request.GET.get('term') or '').strip()
        try:
            page = max(1, int(request.GET.get('page', 1)))
        except ValueError:
            page = 1

        if request.user.is_superuser or request.user.has_perm('judge.see_private_problem'):
            qs = Problem.available.all()
        else:
            qs = Problem.get_visible_problems(request.user)

        qs = qs.select_related('data_files')
        if term:
            qs = qs.filter(Q(code__icontains=term) | Q(name__icontains=term))
        qs = qs.order_by('code')

        start = (page - 1) * self.paginate_by
        end = start + self.paginate_by
        items = list(qs[start:end + 1])
        has_more = len(items) > self.paginate_by
        items = items[:self.paginate_by]

        results = []
        for p in items:
            io_info = p.io_method
            results.append({
                'id': p.pk,
                'text': f'[{p.code}] {p.name}',
                'code': p.code,
                'name': p.name,
                'points': p.points,
                'io_method': io_info.get('method'),
                'io_input': io_info.get('input', ''),
                'io_output': io_info.get('output', ''),
                'io_label': _describe_problem_io(p),
            })

        return JsonResponse({'results': results, 'more': has_more})
