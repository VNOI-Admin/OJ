import io
import os
import re
import shutil
import unicodedata

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from offline_judge.models import OfflineExam, OfflineStudent, OfflineSubmission
from offline_judge.services.grading import sync_exam_results


class ReportingError(Exception):
    """Raised when Excel import/export or cleanup fails validation."""


def natural_sort_key(text: str):
    """Sort strings containing numbers naturally (e.g. SBD2 before SBD10)."""
    s = (text or '').strip().lower()
    return [int(tok) if tok.isdigit() else tok for tok in re.split(r'(\d+)', s)]


def _normalize_header(text: str) -> str:
    """Lowercase, strip Vietnamese diacritics and non-alphanumeric chars for flexible Excel header matching."""
    if text is None:
        return ''
    s = str(text).strip().lower()
    s = s.replace('đ', 'd')
    s = unicodedata.normalize('NFD', s)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    return s


HEADER_ALIASES = {
    'folder_name': {'folder', 'folder_name', 'thu_muc', 'ten_thu_muc', 'ten_thu_muc_goc', 'ma_thu_muc'},
    'student_code': {'sbd', 'so_bao_danh', 'student_code', 'ma_thi_sinh', 'ma_hs', 'ma_sv', 'mssv'},
    'exam_code': {'ma_phach', 'phach', 'so_phach', 'exam_code', 'code'},
    'full_name': {'ho_ten', 'ho_va_ten', 'ten', 'ten_thi_sinh', 'full_name', 'fullname', 'name'},
    'class_school': {'lop_truong', 'lop', 'truong', 'don_vi', 'truong_lop', 'class_school', 'school', 'class', 'unit'},
}


def _match_header_field(raw_header: str):
    norm = _normalize_header(raw_header)
    if not norm:
        return None
    for field, aliases in HEADER_ALIASES.items():
        if norm in aliases:
            return field
    # Partial heuristic fallback
    if 'phach' in norm:
        return 'exam_code'
    if 'bao_danh' in norm or norm == 'sbd':
        return 'student_code'
    if 'ho' in norm and 'ten' in norm:
        return 'full_name'
    if 'truong' in norm or 'lop' in norm or 'don_vi' in norm:
        return 'class_school'
    if 'thu_muc' in norm or 'folder' in norm:
        return 'folder_name'
    return None


def _clean_cell_str(val) -> str:
    if val is None:
        return ''
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def build_exam_matrix_and_stats(exam: OfflineExam, sort_by: str = 'score_desc', search_q: str = ''):
    """
    Synchronize grading results, then compute:
    - Matrix leaderboard rows (with competition rank, per-problem cells, total_score, total_time)
    - Per-problem statistics & Chart.js stacked bar data
    """
    sync_exam_results(exam)

    exam_problems = list(
        exam.exam_problems.select_related('problem').order_by('order', 'id')
    )
    students = list(exam.students.all())
    active_subs = list(
        OfflineSubmission.objects.filter(
            exam=exam,
            is_active=True,
            match_status=OfflineSubmission.MATCH_MATCHED,
            exam_problem__isnull=False,
        )
        .select_related('dmoj_submission', 'language', 'exam_problem')
    )

    # Index active submission by (student_id, exam_problem_id)
    sub_map = {}
    for sub in active_subs:
        sub_map[(sub.student_id, sub.exam_problem_id)] = sub

    # Initialize per-problem stats accumulators
    p_acc = {}
    for ep in exam_problems:
        p_acc[ep.pk] = {
            'exam_problem': ep,
            'submitted': 0,
            'graded': 0,
            'scores': [],
            'dist': {
                'AC': 0,
                'PAC': 0,
                'WA': 0,
                'TLE': 0,
                'MLE': 0,
                'RTE': 0,
                'CE': 0,
                'IE': 0,
                'OTHER': 0,
                'NOT_JUDGED': 0,
            },
        }

    all_rows = []
    for stu in students:
        cells = []
        total_score = 0.0
        total_time = 0.0
        ac_count = 0
        submitted_count = 0

        for ep in exam_problems:
            sub = sub_map.get((stu.pk, ep.pk))
            if sub is None:
                cells.append({
                    'sub': None,
                    'dmoj': None,
                    'dmoj_id': None,
                    'score': None,
                    'status_code': '',
                    'result_class': '',
                    'time': None,
                    'language_key': '',
                })
                continue

            submitted_count += 1
            p_acc[ep.pk]['submitted'] += 1
            dmoj = sub.dmoj_submission
            lang_key = sub.language.short_display_name if sub.language else ''

            if dmoj is None:
                p_acc[ep.pk]['dist']['NOT_JUDGED'] += 1
                cells.append({
                    'sub': sub,
                    'dmoj': None,
                    'dmoj_id': None,
                    'score': None,
                    'status_code': 'Chưa chấm',
                    'result_class': '',
                    'time': None,
                    'language_key': lang_key,
                })
                continue

            if not dmoj.is_graded:
                p_acc[ep.pk]['dist']['NOT_JUDGED'] += 1
                cells.append({
                    'sub': sub,
                    'dmoj': dmoj,
                    'dmoj_id': dmoj.pk,
                    'score': None,
                    'status_code': dmoj.short_status or dmoj.status,
                    'result_class': dmoj.status,
                    'time': None,
                    'language_key': lang_key,
                })
                continue

            score = round(sub.score or 0.0, 3)
            st_code = dmoj.short_status or dmoj.status
            res_cls = dmoj.result_class or dmoj.status
            exec_time = dmoj.time if dmoj.time is not None else 0.0

            total_score += score
            if dmoj.time is not None:
                total_time += exec_time
            if st_code == 'AC':
                ac_count += 1

            p_acc[ep.pk]['graded'] += 1
            p_acc[ep.pk]['scores'].append(score)
            if st_code in p_acc[ep.pk]['dist']:
                p_acc[ep.pk]['dist'][st_code] += 1
            elif st_code in ('IR', 'OLE'):
                p_acc[ep.pk]['dist']['RTE'] += 1
            else:
                p_acc[ep.pk]['dist']['OTHER'] += 1

            cells.append({
                'sub': sub,
                'dmoj': dmoj,
                'dmoj_id': dmoj.pk,
                'score': score,
                'status_code': st_code,
                'result_class': res_cls,
                'time': round(dmoj.time, 3) if dmoj.time is not None else None,
                'language_key': lang_key,
            })

        all_rows.append({
            'student': stu,
            'cells': cells,
            'total_score': round(total_score, 3),
            'total_time': round(total_time, 3),
            'ac_count': ac_count,
            'submitted_count': submitted_count,
            'rank': 0,
        })

    # Assign true competition rank based on (-total_score, total_time)
    score_sorted = sorted(
        all_rows,
        key=lambda r: (
            -r['total_score'],
            r['total_time'],
            natural_sort_key(r['student'].display_code),
        ),
    )
    prev_score = None
    prev_rank = 0
    for idx, row in enumerate(score_sorted, start=1):
        if prev_score is not None and abs(row['total_score'] - prev_score) < 1e-9:
            row['rank'] = prev_rank
        else:
            row['rank'] = idx
            prev_rank = idx
            prev_score = row['total_score']

    # Apply requested ordering
    if sort_by == 'sbd_asc':
        ordered_rows = sorted(
            score_sorted,
            key=lambda r: (
                natural_sort_key(r['student'].student_code or r['student'].exam_code or r['student'].folder_name),
                natural_sort_key(r['student'].folder_name),
            ),
        )
    elif sort_by == 'name_asc':
        ordered_rows = sorted(
            score_sorted,
            key=lambda r: (
                (r['student'].full_name or '').strip().lower() == '',
                (r['student'].full_name or '').strip().lower(),
                natural_sort_key(r['student'].folder_name),
            ),
        )
    else:
        ordered_rows = score_sorted

    # Apply optional search filter (keeping true competition ranks!)
    if search_q:
        q_low = search_q.strip().lower()
        filtered_rows = [
            r for r in ordered_rows
            if q_low in (r['student'].folder_name or '').lower()
            or q_low in (r['student'].student_code or '').lower()
            or q_low in (r['student'].exam_code or '').lower()
            or q_low in (r['student'].full_name or '').lower()
            or q_low in (r['student'].class_school or '').lower()
        ]
    else:
        filtered_rows = ordered_rows

    # Finalize per-problem stats
    problem_stats = []
    for ep in exam_problems:
        acc = p_acc[ep.pk]
        scores = acc['scores']
        graded = acc['graded']
        ac = acc['dist']['AC']
        problem_stats.append({
            'exam_problem': ep,
            'submitted': acc['submitted'],
            'graded': graded,
            'ac': ac,
            'ac_rate': round((ac / graded) * 100.0, 1) if graded > 0 else 0.0,
            'avg_score': round(sum(scores) / graded, 2) if graded > 0 else 0.0,
            'max_score': round(max(scores), 3) if scores else 0.0,
            'min_score': round(min(scores), 3) if scores else 0.0,
            'dist': acc['dist'],
        })

    total_max_points = round(sum(ep.max_points for ep in exam_problems), 3)
    overall_avg_score = (
        round(sum(r['total_score'] for r in score_sorted) / len(score_sorted), 2)
        if score_sorted
        else 0.0
    )

    chart_data = {
        'labels': [ps['exam_problem'].effective_code for ps in problem_stats],
        'datasets': [
            {'label': 'AC', 'backgroundColor': '#00a92a', 'data': [ps['dist']['AC'] for ps in problem_stats]},
            {'label': 'PAC', 'backgroundColor': '#c0e000', 'data': [ps['dist']['PAC'] for ps in problem_stats]},
            {'label': 'WA', 'backgroundColor': '#ed4420', 'data': [ps['dist']['WA'] for ps in problem_stats]},
            {'label': 'TLE/MLE', 'backgroundColor': '#a3bcbd', 'data': [ps['dist']['TLE'] + ps['dist']['MLE'] for ps in problem_stats]},
            {'label': 'RTE/ERR', 'backgroundColor': '#ffa71c', 'data': [ps['dist']['RTE'] + ps['dist']['OTHER'] for ps in problem_stats]},
            {'label': 'CE', 'backgroundColor': '#42586d', 'data': [ps['dist']['CE'] for ps in problem_stats]},
            {'label': 'IE', 'backgroundColor': '#c0392b', 'data': [ps['dist']['IE'] for ps in problem_stats]},
        ],
    }

    return {
        'exam_problems': exam_problems,
        'rows': filtered_rows,
        'total_students': len(score_sorted),
        'problem_stats': problem_stats,
        'total_max_points': total_max_points,
        'overall_avg_score': overall_avg_score,
        'chart_data': chart_data,
    }


def import_student_excel(exam: OfflineExam, uploaded_file):
    """
    Import student roster (SBD, Mã phách, Họ tên, Lớp/Trường, optional Thư mục) from an .xlsx file
    and match it to existing OfflineStudent records in `exam`.
    """
    if exam.is_locked:
        raise ReportingError('Kỳ thi đang bị khóa (LOCKED). Hãy mở khóa trước khi nhập danh sách ghép phách.')

    try:
        wb = load_workbook(uploaded_file, data_only=True, read_only=True)
    except Exception as exc:
        raise ReportingError(f'Không thể đọc file Excel (.xlsx): {exc}')

    try:
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        header_row = None
        col_map = {}

        # Scan first 10 rows to find the header row (handles Excel files with title banners at top)
        for _ in range(10):
            try:
                candidate = next(rows_iter)
            except StopIteration:
                break
            detected = {}
            for idx, val in enumerate(candidate):
                field = _match_header_field(val)
                if field and field not in detected:
                    detected[field] = idx
            if any(k in detected for k in ('folder_name', 'student_code', 'exam_code')) and len(detected) >= 2:
                header_row = candidate
                col_map = detected
                break

        if not header_row or not col_map:
            raise ReportingError(
                'Không nhận diện được dòng tiêu đề trong file Excel. '
                'Cần ít nhất 2 cột trong các cột: Thư mục, SBD, Mã phách, Họ tên, Lớp/Trường.'
            )

        students = list(OfflineStudent.objects.filter(exam=exam))
        by_folder = {s.folder_name.strip().lower(): s for s in students if s.folder_name}
        by_exam_code = {s.exam_code.strip().lower(): s for s in students if s.exam_code}
        by_sbd = {s.student_code.strip().lower(): s for s in students if s.student_code}

        total_rows = 0
        matched_ids = set()
        unmatched_keys = []

        def get_val(row, field):
            idx = col_map.get(field)
            if idx is None or idx >= len(row):
                return ''
            return _clean_cell_str(row[idx])

        with transaction.atomic():
            for row in rows_iter:
                if not row or all(v is None or str(v).strip() == '' for v in row):
                    continue
                total_rows += 1

                folder_val = get_val(row, 'folder_name')
                sbd_val = get_val(row, 'student_code')
                phach_val = get_val(row, 'exam_code')
                name_val = get_val(row, 'full_name')
                school_val = get_val(row, 'class_school')

                # Match priority: explicit folder_name -> exam_code against folder -> student_code against folder -> saved codes
                student = None
                if folder_val:
                    student = by_folder.get(folder_val.lower())
                if student is None and phach_val:
                    student = by_folder.get(phach_val.lower()) or by_exam_code.get(phach_val.lower())
                if student is None and sbd_val:
                    student = by_folder.get(sbd_val.lower()) or by_sbd.get(sbd_val.lower())

                if student is None:
                    key_label = folder_val or phach_val or sbd_val or name_val or f'Dòng #{total_rows}'
                    if len(unmatched_keys) < 10:
                        unmatched_keys.append(key_label)
                    continue

                update_fields = []
                if sbd_val and student.student_code != sbd_val[:64]:
                    student.student_code = sbd_val[:64]
                    update_fields.append('student_code')
                if phach_val and student.exam_code != phach_val[:64]:
                    student.exam_code = phach_val[:64]
                    update_fields.append('exam_code')
                if name_val and student.full_name != name_val[:255]:
                    student.full_name = name_val[:255]
                    update_fields.append('full_name')
                if school_val and student.class_school != school_val[:255]:
                    student.class_school = school_val[:255]
                    update_fields.append('class_school')

                if update_fields:
                    update_fields.append('updated_at')
                    student.save(update_fields=update_fields)
                matched_ids.add(student.pk)
    finally:
        wb.close()

    unmatched_count = total_rows - len(matched_ids)
    students_without_name = OfflineStudent.objects.filter(exam=exam, full_name='').count()
    return {
        'total_rows': total_rows,
        'matched_updated': len(matched_ids),
        'unmatched_excel_rows': max(0, unmatched_count),
        'unmatched_sample': unmatched_keys,
        'students_without_name': students_without_name,
    }


def generate_student_template_excel(exam: OfflineExam) -> bytes:
    """Generate a pre-filled Excel template for student roster / ghép phách."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'Danh_sach_thi_sinh'

    headers = ['Thư mục', 'SBD', 'Mã phách', 'Họ tên', 'Lớp/Trường']
    header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')
    thin_border = Border(
        left=Side(style='thin', color='CCCCCC'),
        right=Side(style='thin', color='CCCCCC'),
        top=Side(style='thin', color='CCCCCC'),
        bottom=Side(style='thin', color='CCCCCC'),
    )

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = thin_border

    students = sorted(exam.students.all(), key=lambda s: natural_sort_key(s.folder_name))
    for stu in students:
        ws.append([stu.folder_name, stu.student_code, stu.exam_code, stu.full_name, stu.class_school])

    if not students:
        ws.append(['SBD001', 'SBD001', 'PH001', 'Nguyễn Văn A', '12A1 - THPT Chuyên'])

    widths = [22, 16, 16, 28, 28]
    for col_idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_exam_excel(exam: OfflineExam, sort_by: str = 'score_desc') -> bytes:
    """
    Export a 2-sheet Excel (.xlsx) report using openpyxl:
    - Sheet 1: Bang_diem_tong_hop (Matrix scoreboard)
    - Sheet 2: Chi_tiet_trang_thai (Per-problem stats + per-submission verdict matrix)
    """
    data = build_exam_matrix_and_stats(exam, sort_by=sort_by)
    exam_problems = data['exam_problems']
    rows = data['rows']
    problem_stats = data['problem_stats']

    wb = Workbook()

    # Reusable styles
    title_font = Font(bold=True, size=14, color='1F2937')
    subtitle_font = Font(italic=True, size=10, color='4B5563')
    section_font = Font(bold=True, size=11, color='1F2937')
    header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF', size=10)
    summary_fill = PatternFill(start_color='E5E7EB', end_color='E5E7EB', fill_type='solid')
    summary_font = Font(bold=True, size=10)
    bold_font = Font(bold=True, size=10)
    center_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='center')
    right_align = Alignment(horizontal='right', vertical='center')
    thin_side = Side(style='thin', color='D1D5DB')
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    fill_ac = PatternFill(start_color='D1FAE5', end_color='D1FAE5', fill_type='solid')
    fill_pac = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    fill_err = PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid')
    fill_ce = PatternFill(start_color='E5E7EB', end_color='E5E7EB', fill_type='solid')

    # ==========================================================
    # SHEET 1: Bảng điểm tổng hợp
    # ==========================================================
    ws1 = wb.active
    ws1.title = 'Bang_diem_tong_hop'

    total_cols = 8 + len(exam_problems)
    ws1.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    ws1.cell(row=1, column=1, value=f'BẢNG ĐIỂM TỔNG HỢP - {exam.name}').font = title_font
    ws1.cell(row=1, column=1).alignment = center_align
    ws1.row_dimensions[1].height = 26

    exam_date_str = exam.exam_date.strftime('%Y-%m-%d') if exam.exam_date else '—'
    exported_at = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')
    ws1.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
    ws1.cell(
        row=2,
        column=1,
        value=f'Ngày thi: {exam_date_str} | Số thí sinh: {len(rows)} | Tổng điểm tối đa: {data["total_max_points"]} | Xuất lúc: {exported_at}',
    ).font = subtitle_font
    ws1.cell(row=2, column=1).alignment = center_align

    headers1 = ['Hạng', 'Thư mục', 'SBD', 'Mã phách', 'Họ và tên', 'Lớp / Trường']
    for ep in exam_problems:
        headers1.append(f'{ep.effective_code}\n({ep.max_points:g})')
    headers1.extend(['Tổng điểm', 'Tổng TG (s)'])

    header_row_idx = 4
    ws1.row_dimensions[header_row_idx].height = 28
    for c_idx, title in enumerate(headers1, start=1):
        cell = ws1.cell(row=header_row_idx, column=c_idx, value=title)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center_align
        cell.border = thin_border

    for r_offset, row in enumerate(rows, start=1):
        r_idx = header_row_idx + r_offset
        stu = row['student']
        values = [
            row['rank'],
            stu.folder_name,
            stu.student_code,
            stu.exam_code,
            stu.full_name,
            stu.class_school,
        ]
        for cell_info in row['cells']:
            values.append(cell_info['score'] if cell_info['score'] is not None else 0.0)
        values.append(row['total_score'])
        values.append(row['total_time'])

        for c_idx, val in enumerate(values, start=1):
            c = ws1.cell(row=r_idx, column=c_idx, value=val)
            c.border = thin_border
            if c_idx == 1:
                c.alignment = center_align
            elif c_idx in (2, 3, 4, 5, 6):
                c.alignment = left_align
            else:
                c.alignment = right_align
                if isinstance(val, (int, float)):
                    c.number_format = '0.###'
            # Highlight total score column
            if c_idx == total_cols - 1:
                c.font = bold_font

        # Color-code problem cells softly
        for p_idx, cell_info in enumerate(row['cells']):
            p_cell = ws1.cell(row=r_idx, column=7 + p_idx)
            st = cell_info['status_code']
            if st == 'AC':
                p_cell.fill = fill_ac
            elif st == 'PAC':
                p_cell.fill = fill_pac

    # Average summary row at bottom of Sheet 1
    avg_row_idx = header_row_idx + len(rows) + 1
    ws1.cell(row=avg_row_idx, column=1, value='').border = thin_border
    ws1.merge_cells(start_row=avg_row_idx, start_column=1, end_row=avg_row_idx, end_column=6)
    avg_label = ws1.cell(row=avg_row_idx, column=1, value='Điểm trung bình')
    avg_label.font = summary_font
    avg_label.alignment = right_align
    for c_idx in range(1, total_cols + 1):
        cell = ws1.cell(row=avg_row_idx, column=c_idx)
        cell.fill = summary_fill
        cell.border = thin_border
        cell.font = summary_font
    for p_idx, ps in enumerate(problem_stats):
        c = ws1.cell(row=avg_row_idx, column=7 + p_idx, value=ps['avg_score'])
        c.alignment = right_align
        c.number_format = '0.##'
    c_tot_avg = ws1.cell(row=avg_row_idx, column=total_cols - 1, value=data['overall_avg_score'])
    c_tot_avg.alignment = right_align
    c_tot_avg.number_format = '0.##'
    ws1.cell(row=avg_row_idx, column=total_cols, value='—').alignment = center_align

    ws1.freeze_panes = 'G5'
    col_widths_1 = [8, 18, 14, 14, 24, 22] + [13] * len(exam_problems) + [13, 13]
    for c_idx, w in enumerate(col_widths_1, start=1):
        ws1.column_dimensions[get_column_letter(c_idx)].width = w

    # ==========================================================
    # SHEET 2: Chi tiết trạng thái từng bài
    # ==========================================================
    ws2 = wb.create_sheet(title='Chi_tiet_trang_thai')

    ws2.cell(row=1, column=1, value=f'THỐNG KÊ & CHI TIẾT TRẠNG THÁI TỪNG BÀI - {exam.name}').font = title_font
    ws2.row_dimensions[1].height = 24

    # Part A: Per-problem stats table
    ws2.cell(row=3, column=1, value='1. Thống kê tổng hợp theo bài thi').font = section_font
    stat_headers = [
        'Bài thi', 'Mã CSOJ', 'Điểm tối đa', 'Số bài nộp', 'Đã chấm',
        'AC', 'Tỷ lệ AC (%)', 'Điểm TB', 'Cao nhất',
        'PAC', 'WA', 'TLE', 'MLE', 'RTE/Khác', 'CE', 'IE', 'Chưa chấm',
    ]
    for c_idx, title in enumerate(stat_headers, start=1):
        c = ws2.cell(row=4, column=c_idx, value=title)
        c.fill = header_fill
        c.font = header_font
        c.alignment = center_align
        c.border = thin_border
    ws2.row_dimensions[4].height = 24

    for idx, ps in enumerate(problem_stats, start=1):
        r_idx = 4 + idx
        ep = ps['exam_problem']
        d = ps['dist']
        vals = [
            ep.effective_code,
            ep.problem.code,
            ep.max_points,
            ps['submitted'],
            ps['graded'],
            ps['ac'],
            ps['ac_rate'],
            ps['avg_score'],
            ps['max_score'],
            d['PAC'],
            d['WA'],
            d['TLE'],
            d['MLE'],
            d['RTE'] + d['OTHER'],
            d['CE'],
            d['IE'],
            d['NOT_JUDGED'],
        ]
        for c_idx, val in enumerate(vals, start=1):
            c = ws2.cell(row=r_idx, column=c_idx, value=val)
            c.border = thin_border
            c.alignment = left_align if c_idx in (1, 2) else center_align

    # Part B: Per-student per-problem detailed status matrix
    detail_title_row = 4 + len(problem_stats) + 3
    ws2.cell(row=detail_title_row, column=1, value='2. Chi tiết trạng thái bài nộp của từng thí sinh').font = section_font

    detail_header_row = detail_title_row + 1
    headers2 = ['Hạng', 'Thư mục', 'SBD', 'Mã phách', 'Họ và tên']
    for ep in exam_problems:
        headers2.append(ep.effective_code)
    headers2.append('Tổng điểm')

    ws2.row_dimensions[detail_header_row].height = 24
    for c_idx, title in enumerate(headers2, start=1):
        c = ws2.cell(row=detail_header_row, column=c_idx, value=title)
        c.fill = header_fill
        c.font = header_font
        c.alignment = center_align
        c.border = thin_border

    for r_offset, row in enumerate(rows, start=1):
        r_idx = detail_header_row + r_offset
        stu = row['student']
        base_vals = [row['rank'], stu.folder_name, stu.student_code, stu.exam_code, stu.full_name]
        for c_idx, val in enumerate(base_vals, start=1):
            c = ws2.cell(row=r_idx, column=c_idx, value=val)
            c.border = thin_border
            c.alignment = center_align if c_idx == 1 else left_align

        for p_idx, cell_info in enumerate(row['cells']):
            c_idx = 6 + p_idx
            st = cell_info['status_code']
            if not cell_info['sub']:
                txt = '—'
            elif cell_info['score'] is not None:
                t_str = f' | {cell_info["time"]:.3f}s' if cell_info['time'] is not None else ''
                l_str = f' | {cell_info["language_key"]}' if cell_info['language_key'] else ''
                txt = f'{st} ({cell_info["score"]:g}{t_str}{l_str})'
            else:
                txt = st or 'Chưa chấm'

            c = ws2.cell(row=r_idx, column=c_idx, value=txt)
            c.border = thin_border
            c.alignment = center_align
            if st == 'AC':
                c.fill = fill_ac
            elif st == 'PAC':
                c.fill = fill_pac
            elif st in ('WA', 'TLE', 'MLE', 'RTE', 'IR', 'OLE', 'IE'):
                c.fill = fill_err
            elif st == 'CE':
                c.fill = fill_ce

        c_tot = ws2.cell(row=r_idx, column=6 + len(exam_problems), value=row['total_score'])
        c_tot.border = thin_border
        c_tot.alignment = right_align
        c_tot.font = bold_font
        c_tot.number_format = '0.###'

    # Auto-size Sheet 2 columns cleanly
    for col_idx in range(1, max(len(stat_headers), len(headers2)) + 1):
        ws2.column_dimensions[get_column_letter(col_idx)].width = 16 if col_idx <= 5 else 18
    ws2.column_dimensions['A'].width = 12
    ws2.column_dimensions['E'].width = 24

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def get_temp_storage_stats(exam: OfflineExam):
    """Return {exists, file_count, total_bytes, human_size} for the exam's temp storage dir."""
    temp_dir = exam.get_temp_storage_dir()
    if not os.path.isdir(temp_dir):
        return {'exists': False, 'file_count': 0, 'total_bytes': 0, 'human_size': '0 B'}

    file_count = 0
    total_bytes = 0
    for root, _dirs, files in os.walk(temp_dir):
        for fname in files:
            fpath = os.path.join(root, fname)
            try:
                total_bytes += os.path.getsize(fpath)
                file_count += 1
            except OSError:
                pass

    size = float(total_bytes)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024.0 or unit == 'GB':
            human = f'{size:.1f} {unit}' if unit != 'B' else f'{int(size)} B'
            break
        size /= 1024.0

    return {
        'exists': file_count > 0 or os.path.isdir(temp_dir),
        'file_count': file_count,
        'total_bytes': total_bytes,
        'human_size': human,
    }


def cleanup_exam_temp_files(exam: OfflineExam):
    """
    Safely delete uploaded ZIP archives and extracted folders for `exam` on disk,
    while keeping all source_code, scores, dmoj_submission links, and history intact in DB.
    """
    media_root = getattr(settings, 'MEDIA_ROOT', '') or os.path.join(settings.BASE_DIR, 'media')
    allowed_parent = os.path.realpath(os.path.join(media_root, 'offline_judge'))
    target_dir = os.path.realpath(exam.get_temp_storage_dir())

    if not target_dir.startswith(allowed_parent + os.sep):
        raise ReportingError('Đường dẫn thư mục tạm không hợp lệ, đã hủy thao tác dọn dẹp.')

    stats_before = get_temp_storage_stats(exam)
    if os.path.isdir(target_dir):
        shutil.rmtree(target_dir)

    OfflineSubmission.objects.filter(exam=exam).exclude(file_path='').update(file_path='')
    return stats_before
