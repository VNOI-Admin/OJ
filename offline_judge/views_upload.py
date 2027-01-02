from collections import Counter

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from judge.highlight_code import highlight_code
from judge.models import Language
from offline_judge.mixins import OfflineJudgeAccessMixin, get_accessible_exam_or_403
from offline_judge.models import OfflineExam, OfflineExamProblem, OfflineSubmission
from offline_judge.services.zip_import import (
    ZipImportError,
    batch_remap_submissions,
    delete_offline_submissions,
    extract_file_stem_and_ext,
    import_exam_zip,
    remap_single_submission,
    rematch_exam_submissions,
    select_primary_submission,
)


def _get_exam_review_counts(exam: OfflineExam):
    raw_counts = dict(
        OfflineSubmission.objects.filter(exam=exam)
        .values_list('match_status')
        .annotate(c=Count('id'))
    )
    matched = raw_counts.get(OfflineSubmission.MATCH_MATCHED, 0)
    unmatched = raw_counts.get(OfflineSubmission.MATCH_UNMATCHED, 0)
    duplicate = raw_counts.get(OfflineSubmission.MATCH_DUPLICATE, 0)
    error = raw_counts.get(OfflineSubmission.MATCH_EMPTY_OR_ERROR, 0)
    total = matched + unmatched + duplicate + error
    return {
        'total': total,
        'matched': matched,
        'unmatched': unmatched,
        'duplicate': duplicate,
        'error': error,
        'issues': unmatched + duplicate + error,
        'students': exam.students.count(),
    }


def _redirect_back_to_review(request, exam_pk):
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER')
    base_url = reverse('offline_judge:exam_upload_review', args=[exam_pk])
    if next_url and base_url in next_url:
        return redirect(next_url)
    return redirect(base_url)


class ExamUploadReviewView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/upload_review.html'
    paginate_by = 50

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        exam_problems = list(
            exam.exam_problems.select_related('problem').order_by('order', 'id')
        )
        enabled_languages = list(
            Language.objects.filter(is_disabled=False).order_by('key')
        )

        qs = (
            OfflineSubmission.objects.filter(exam=exam)
            .select_related('student', 'exam_problem', 'exam_problem__problem', 'language', 'dmoj_submission')
            .order_by('student__folder_name', 'exam_problem__order', 'original_filename', 'id')
        )

        status_filter = (request.GET.get('status') or '').strip()
        if status_filter == 'ISSUES':
            qs = qs.exclude(match_status=OfflineSubmission.MATCH_MATCHED)
        elif status_filter in dict(OfflineSubmission.MATCH_STATUS_CHOICES):
            qs = qs.filter(match_status=status_filter)

        problem_filter = (request.GET.get('exam_problem') or '').strip()
        if problem_filter == 'NONE':
            qs = qs.filter(exam_problem__isnull=True)
        elif problem_filter.isdigit():
            qs = qs.filter(exam_problem_id=int(problem_filter))

        lang_filter = (request.GET.get('language') or '').strip()
        if lang_filter == 'NONE':
            qs = qs.filter(language__isnull=True)
        elif lang_filter.isdigit():
            qs = qs.filter(language_id=int(lang_filter))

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
        page_number = request.GET.get('page') or 1
        page_obj = paginator.get_page(page_number)

        # Collect distinct unmatched stems with counts for Batch Remap quick suggestions
        unmatched_filenames = OfflineSubmission.objects.filter(
            exam=exam,
            match_status=OfflineSubmission.MATCH_UNMATCHED,
        ).values_list('original_filename', flat=True)
        stem_counter = Counter()
        for fname in unmatched_filenames:
            stem, _ext = extract_file_stem_and_ext(fname)
            if stem:
                stem_counter[stem.upper()] += 1
        unmatched_stems = stem_counter.most_common(50)

        counts = _get_exam_review_counts(exam)

        # Build query string without page for pagination links
        query_params = request.GET.copy()
        query_params.pop('page', None)
        query_string = query_params.urlencode()

        return render(
            request,
            self.template_name,
            {
                'title': _('Upload & Rà soát: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'upload',
                'exam': exam,
                'exam_problems': exam_problems,
                'enabled_languages': enabled_languages,
                'submissions': page_obj.object_list,
                'page_obj': page_obj,
                'paginator': paginator,
                'is_paginated': page_obj.has_other_pages(),
                'counts': counts,
                'unmatched_stems': unmatched_stems,
                'status_filter': status_filter,
                'problem_filter': problem_filter,
                'lang_filter': lang_filter,
                'search_q': search_q,
                'query_string': query_string,
                'match_status_choices': OfflineSubmission.MATCH_STATUS_CHOICES,
            },
        )

    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        if exam.is_locked:
            messages.error(request, _('Kỳ thi đang bị khóa (LOCKED), không thể tải lên file ZIP.'))
            return redirect('offline_judge:exam_upload_review', pk=exam.pk)

        zip_file = request.FILES.get('zip_file')
        if not zip_file:
            messages.error(request, _('Vui lòng chọn một file .zip để tải lên.'))
            return redirect('offline_judge:exam_upload_review', pk=exam.pk)

        skip_judged = request.POST.get('skip_judged', '1') == '1'
        try:
            stats = import_exam_zip(exam, zip_file, skip_judged=skip_judged)
        except ZipImportError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, _('Lỗi khi giải nén file ZIP: %(err)s') % {'err': exc})
        else:
            extra_root = f" (đã tự động bỏ thư mục bọc ngoài '{stats['stripped_root']}')" if stats['stripped_root'] else ''
            messages.success(
                request,
                _(
                    'Giải nén thành công%(root)s: thêm %(stu)d thí sinh mới, %(new)d bài nộp mới, '
                    'cập nhật %(upd)d bài, bỏ qua %(skip)d bài đã có/đã chấm, lọc %(junk)d file rác. '
                    'Hiện có: %(matched)d khớp hợp lệ, %(unmatched)d sai tên, %(dup)d trùng, %(err)d rỗng/lỗi.'
                )
                % {
                    'root': extra_root,
                    'stu': stats['students_created'],
                    'new': stats['submissions_created'],
                    'upd': stats['submissions_updated'],
                    'skip': stats['skipped_existing'],
                    'junk': stats['junk_filtered'],
                    'matched': stats['matched'],
                    'unmatched': stats['unmatched'],
                    'dup': stats['duplicates'],
                    'err': stats['errors'],
                },
            )
        return redirect('offline_judge:exam_upload_review', pk=exam.pk)


class SubmissionInlineRemapView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk, sub_pk):
        exam = get_accessible_exam_or_403(request, pk)
        sub = get_object_or_404(OfflineSubmission, pk=sub_pk, exam=exam)
        had_dmoj = sub.dmoj_submission_id is not None
        ep_id = request.POST.get('exam_problem')
        lang_id = request.POST.get('language')

        try:
            updated_sub = remap_single_submission(sub, exam_problem_id=ep_id, language_id=lang_id)
        except (ZipImportError, OfflineExamProblem.DoesNotExist, Language.DoesNotExist, ValueError) as exc:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
            messages.error(request, str(exc))
            return _redirect_back_to_review(request, exam.pk)

        result_cleared = had_dmoj and updated_sub.dmoj_submission_id is None
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({
                'ok': True,
                'id': updated_sub.pk,
                'match_status': updated_sub.match_status,
                'match_status_label': updated_sub.get_match_status_display(),
                'is_active': updated_sub.is_active,
                'error_note': updated_sub.error_note,
                'exam_problem_id': updated_sub.exam_problem_id,
                'language_id': updated_sub.language_id,
                'result_cleared': result_cleared,
                'counts': _get_exam_review_counts(exam),
            })

        msg = _('Đã cập nhật ánh xạ cho file "%(name)s".') % {'name': updated_sub.original_filename}
        if result_cleared:
            msg += ' ' + _('Đã gỡ kết quả chấm cũ để chờ chấm lại theo cấu hình mới.')
        messages.success(request, msg)
        return _redirect_back_to_review(request, exam.pk)


class SubmissionSelectPrimaryView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk, sub_pk):
        exam = get_accessible_exam_or_403(request, pk)
        sub = get_object_or_404(OfflineSubmission, pk=sub_pk, exam=exam)
        try:
            select_primary_submission(sub)
        except ZipImportError as exc:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
            messages.error(request, str(exc))
            return _redirect_back_to_review(request, exam.pk)

        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'ok': True, 'counts': _get_exam_review_counts(exam)})

        messages.success(
            request,
            _('Đã chọn "%(file)s" làm file chính cho thí sinh %(stu)s.')
            % {'file': sub.original_filename, 'stu': sub.student.folder_name},
        )
        return _redirect_back_to_review(request, exam.pk)


class ExamBatchRemapView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        source_stem = (request.POST.get('source_stem') or '').strip()
        target_ep_id = (request.POST.get('target_exam_problem') or '').strip()
        include_matched = request.POST.get('include_matched') == '1'

        if not source_stem or not target_ep_id.isdigit():
            messages.error(request, _('Vui lòng nhập tên bài nguồn và chọn bài thi đích.'))
            return _redirect_back_to_review(request, exam.pk)

        target_ep = get_object_or_404(OfflineExamProblem, pk=int(target_ep_id), exam=exam)
        try:
            count = batch_remap_submissions(exam, source_stem, target_ep, include_matched=include_matched)
        except ZipImportError as exc:
            messages.error(request, str(exc))
        else:
            if count:
                messages.success(
                    request,
                    _('Batch Remap thành công: đã ánh xạ %(count)d bài có tên "%(src)s" sang bài %(dst)s.')
                    % {'count': count, 'src': source_stem.upper(), 'dst': target_ep.effective_code},
                )
            else:
                messages.warning(
                    request,
                    _('Không tìm thấy bài nộp phù hợp nào có tên file "%(src)s" để ánh xạ.')
                    % {'src': source_stem.upper()},
                )
        return _redirect_back_to_review(request, exam.pk)


class ExamRematchView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        try:
            count = rematch_exam_submissions(exam)
        except ZipImportError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                _('Đã chạy khớp tự động lại: cập nhật %(count)d bài nộp chưa chấm.') % {'count': count},
            )
        return _redirect_back_to_review(request, exam.pk)


class SubmissionDeleteView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        delete_all_errors = request.POST.get('delete_all_errors') == '1'

        if delete_all_errors:
            ids = list(
                OfflineSubmission.objects.filter(
                    exam=exam,
                    match_status=OfflineSubmission.MATCH_EMPTY_OR_ERROR,
                    dmoj_submission__isnull=True,
                ).values_list('pk', flat=True)
            )
        else:
            raw_ids = request.POST.getlist('submission_ids')
            single_id = request.POST.get('submission_id')
            if single_id:
                raw_ids.append(single_id)
            ids = [int(x) for x in raw_ids if str(x).isdigit()]

        if not ids:
            messages.warning(request, _('Chưa có bài nộp nào được chọn để xóa.'))
            return _redirect_back_to_review(request, exam.pk)

        try:
            deleted_count = delete_offline_submissions(exam, ids)
        except ZipImportError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _('Đã xóa %(count)d file bài nộp.') % {'count': deleted_count})
        return _redirect_back_to_review(request, exam.pk)


class SubmissionSourcePreviewView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/source_preview_fragment.html'

    def get(self, request, pk, sub_pk):
        exam = get_accessible_exam_or_403(request, pk)
        sub = get_object_or_404(
            OfflineSubmission.objects.select_related('student', 'exam_problem', 'exam_problem__problem', 'language'),
            pk=sub_pk,
            exam=exam,
        )
        lexer = sub.language.pygments if sub.language else 'text'
        highlighted = highlight_code(sub.source_code or '', lexer) if sub.source_code else ''
        return render(
            request,
            self.template_name,
            {
                'exam': exam,
                'sub': sub,
                'highlighted_source': highlighted,
                'source_len': len(sub.source_code or ''),
                'line_count': (sub.source_code or '').count('\n') + (1 if sub.source_code else 0),
            },
        )
