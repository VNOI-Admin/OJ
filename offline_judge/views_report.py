import json
import re
import unicodedata

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View

from offline_judge.mixins import OfflineJudgeAccessMixin, get_accessible_exam_or_403
from offline_judge.models import OfflineExam
from offline_judge.services.reporting import (
    ReportingError,
    build_exam_matrix_and_stats,
    cleanup_exam_temp_files,
    export_exam_excel,
    generate_student_template_excel,
    get_temp_storage_stats,
    import_student_excel,
)


def _safe_ascii_filename(text: str, fallback: str = 'offline_exam') -> str:
    s = (text or '').replace('đ', 'd').replace('Đ', 'D')
    s = unicodedata.normalize('NFD', s)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = re.sub(r'[^A-Za-z0-9_-]+', '_', s).strip('_')
    return (s or fallback)[:60]


class ExamRankingStatsView(OfflineJudgeAccessMixin, View):
    template_name = 'offline_judge/ranking.html'

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        sort_by = (request.GET.get('sort') or 'score_desc').strip()
        if sort_by not in ('score_desc', 'sbd_asc', 'name_asc'):
            sort_by = 'score_desc'
        search_q = (request.GET.get('q') or '').strip()

        report = build_exam_matrix_and_stats(exam, sort_by=sort_by, search_q=search_q)
        temp_stats = get_temp_storage_stats(exam)

        return render(
            request,
            self.template_name,
            {
                'title': _('Bảng điểm & Thống kê: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'ranking',
                'exam': exam,
                'exam_problems': report['exam_problems'],
                'rows': report['rows'],
                'total_students': report['total_students'],
                'problem_stats': report['problem_stats'],
                'total_max_points': report['total_max_points'],
                'overall_avg_score': report['overall_avg_score'],
                'chart_data_json': json.dumps(report['chart_data'], ensure_ascii=False),
                'sort_by': sort_by,
                'search_q': search_q,
                'temp_stats': temp_stats,
            },
        )


class ExamImportStudentsView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        excel_file = request.FILES.get('excel_file')
        if not excel_file:
            messages.error(request, _('Vui lòng chọn file Excel (.xlsx) danh sách thí sinh.'))
            return redirect('offline_judge:exam_ranking', pk=exam.pk)

        try:
            res = import_student_excel(exam, excel_file)
        except ReportingError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, _('Lỗi khi nhập danh sách Excel: %(err)s') % {'err': exc})
        else:
            msg = _(
                'Ghép phách hoàn tất: đọc %(total)d dòng Excel, ghép thành công %(matched)d thí sinh, '
                '%(unmatched)d dòng không khớp thư mục bài làm.'
            ) % {
                'total': res['total_rows'],
                'matched': res['matched_updated'],
                'unmatched': res['unmatched_excel_rows'],
            }
            if res['unmatched_sample']:
                msg += ' ' + _('Một số dòng chưa khớp: %(sample)s.') % {
                    'sample': ', '.join(res['unmatched_sample'][:5]),
                }
            if res['matched_updated'] > 0:
                messages.success(request, msg)
            else:
                messages.warning(request, msg)
        return redirect('offline_judge:exam_ranking', pk=exam.pk)


class ExamStudentTemplateDownloadView(OfflineJudgeAccessMixin, View):
    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        content = generate_student_template_excel(exam)
        fname = f'Mau_Ghep_Phach_{_safe_ascii_filename(exam.name)}.xlsx'
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="{fname}"'
        return resp


class ExamExportExcelView(OfflineJudgeAccessMixin, View):
    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        sort_by = (request.GET.get('sort') or 'score_desc').strip()
        if sort_by not in ('score_desc', 'sbd_asc', 'name_asc'):
            sort_by = 'score_desc'

        content = export_exam_excel(exam, sort_by=sort_by)
        date_str = timezone.localtime(timezone.now()).strftime('%Y%m%d')
        fname = f'KetQua_{_safe_ascii_filename(exam.name)}_{date_str}.xlsx'
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="{fname}"'
        return resp


class ExamCleanupTempView(OfflineJudgeAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        try:
            stats = cleanup_exam_temp_files(exam)
        except ReportingError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, _('Lỗi khi dọn dẹp file tạm: %(err)s') % {'err': exc})
        else:
            if stats['exists']:
                messages.success(
                    request,
                    _(
                        'Đã dọn dẹp thành công %(files)d file tạm (giải phóng %(size)s). '
                        'Toàn bộ mã nguồn, điểm số và lịch sử chấm trong CSDL vẫn được giữ nguyên.'
                    )
                    % {'files': stats['file_count'], 'size': stats['human_size']},
                )
            else:
                messages.info(request, _('Thư mục file tạm của kỳ thi đã trống.'))
        return redirect('offline_judge:exam_ranking', pk=exam.pk)
