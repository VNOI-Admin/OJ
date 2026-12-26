"""Unified Gradebook aggregation & styled Vietnamese classroom Excel (.xlsx) export via openpyxl."""

from decimal import Decimal, ROUND_HALF_UP
import io

from django.utils import timezone

from lms.models import ClassGroup, CourseItem, GradeEntry


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def build_gradebook_matrix(classroom, *, group_id=None, module_id=None, category=None):
    """Build unified classroom gradebook aggregating VNOJ Contest/Problem, HTML AI, Quiz, PDF, Assignment & Peer Review."""
    students_qs = classroom.enrollments.filter(role='student', status='active').select_related('profile', 'profile__user')
    selected_group = None
    if group_id and str(group_id).isdigit():
        selected_group = ClassGroup.objects.filter(pk=int(group_id), classroom=classroom).first()
        if selected_group:
            member_ids = selected_group.members.values_list('id', flat=True)
            students_qs = students_qs.filter(profile_id__in=member_ids)
    students = [e.profile for e in students_qs.order_by('profile__user__username')]

    items_qs = CourseItem.objects.filter(module__course=classroom.course).select_related(
        'module', 'resource',
    ).order_by('module__order', 'order', 'id')
    if module_id and str(module_id).isdigit():
        items_qs = items_qs.filter(module_id=int(module_id))
    if category:
        items_qs = items_qs.filter(grade_category=category)
    items = list(items_qs)

    entries_map = {}
    for ge in GradeEntry.objects.filter(classroom=classroom, course_item__in=items):
        entries_map[(ge.profile_id, ge.course_item_id)] = ge

    rows = []
    for prof in students:
        cells = []
        weighted_sum = Decimal('0.00')
        weight_total = Decimal('0.00')
        regular_vals = []
        outlier_count = 0

        for item in items:
            ge = entries_map.get((prof.id, item.id))
            is_attendance_only = (item.resource.handler_code == 'interactive_lesson')
            score = None if is_attendance_only else (ge.final_score if ge else None)
            is_excused = bool(ge and ge.is_excused)
            is_outlier = bool(ge and (ge.detail or {}).get('outlier_flag'))
            if is_outlier:
                outlier_count += 1

            ge_detail = (ge.detail or {}) if ge else {}
            att_detail = ge_detail if is_attendance_only else {}
            cells.append({
                'item': item,
                'entry': ge,
                'score': score,
                'is_excused': is_excused,
                'is_override': bool(ge and ge.override_score is not None),
                'is_outlier': is_outlier,
                'is_attendance_only': is_attendance_only,
                'attendance_completed': bool(att_detail.get('completed')),
                'attendance_seconds': int(att_detail.get('active_seconds') or 0),
                'group_name': ge_detail.get('group_name') or '',
                'pending_group_audit': bool(ge_detail.get('pending_group_audit')),
                'group_contribution_pct': ge_detail.get('contribution_pct'),
            })

            # Attendance-only, practice items and excused items are excluded from weighted final average
            if not is_attendance_only and item.grade_category != 'practice' and not is_excused and score is not None and item.max_score > 0:
                norm10 = (score / item.max_score) * Decimal('10.00')
                w = item.weight or Decimal('1.00')
                weighted_sum += norm10 * w
                weight_total += w
                if item.grade_category == 'regular':
                    regular_vals.append(norm10)

        weighted_avg = _q2(weighted_sum / weight_total) if weight_total > 0 else None
        regular_avg = _q2(sum(regular_vals) / Decimal(len(regular_vals))) if regular_vals else None

        rows.append({
            'profile': prof,
            'cells': cells,
            'regular_avg': regular_avg,
            'weighted_avg': weighted_avg,
            'outlier_count': outlier_count,
        })

    return {
        'students': students,
        'items': items,
        'rows': rows,
        'selected_group': selected_group,
    }


def export_gradebook_xlsx(classroom, *, group_id=None, module_id=None, category=None):
    """Export unified classroom gradebook to styled .xlsx bytes matching Vietnamese school gradebook layout."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from lms.services.data_exchange.exporters import sanitize_spreadsheet_cell

    matrix = build_gradebook_matrix(classroom, group_id=group_id, module_id=module_id, category=category)
    items = matrix['items']
    rows = matrix['rows']

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'SoDiem'

    # Header Metadata Block
    ws['A1'] = sanitize_spreadsheet_cell(f'SỔ ĐIỂM TỔNG HỢP LỚP HỌC: {classroom.name}')
    ws['A1'].font = Font(name='Calibri', size=14, bold=True, color='1E3A8A')
    subj_name = classroom.course.subject.name if classroom.course.subject else 'Chung'
    org_name = classroom.organization.name if classroom.organization else 'CSOJ LMS'
    ws['A2'] = sanitize_spreadsheet_cell(
        f'Đơn vị: {org_name} | Môn: {subj_name} | '
        f'Năm học: {classroom.academic_year or "-"} | '
        f'Xuất lúc: {timezone.localtime(timezone.now()).strftime("%d/%m/%Y %H:%M")}'
    )
    ws['A2'].font = Font(name='Calibri', size=10, italic=True, color='475569')

    header_row = 4
    headers = ['STT', 'Tài khoản', 'Họ và tên']
    for it in items:
        cat_short = {'regular': 'TX', 'midterm': 'GK', 'final': 'CK', 'practice': 'LT'}.get(it.grade_category, 'TX')
        headers.append(sanitize_spreadsheet_cell(f'{it.display_title}\n[{cat_short} · ×{it.weight} · /{it.max_score}]'))
    headers.extend(['ĐTB Thường xuyên', 'ĐTB Tổng kết (hệ 10)', 'Ghi chú'])

    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill(start_color='1D4ED8', end_color='1D4ED8', fill_type='solid')
    header_font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
    excused_fill = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    avg_fill = PatternFill(start_color='EFF6FF', end_color='EFF6FF', fill_type='solid')

    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
    ws.row_dimensions[header_row].height = 34

    for idx, row_data in enumerate(rows, start=1):
        r = header_row + idx
        prof = row_data['profile']
        ws.cell(row=r, column=1, value=idx).alignment = Alignment(horizontal='center')
        ws.cell(row=r, column=2, value=sanitize_spreadsheet_cell(prof.user.username))
        ws.cell(row=r, column=3, value=sanitize_spreadsheet_cell(prof.user.get_full_name() or prof.user.username))

        notes = []
        for c_offset, cell_info in enumerate(row_data['cells']):
            col = 4 + c_offset
            c = ws.cell(row=r, column=col)
            if cell_info.get('is_attendance_only'):
                if cell_info.get('attendance_completed'):
                    c.value = f'Đã học ({cell_info.get("attendance_seconds", 0) // 60}p)'
                elif cell_info.get('attendance_seconds', 0) > 0:
                    c.value = f'Đang học ({cell_info.get("attendance_seconds", 0) // 60}p)'
                else:
                    c.value = 'Chưa học'
            elif cell_info['is_excused']:
                c.value = 'Miễn'
                c.fill = excused_fill
                notes.append(f'Miễn: {cell_info["item"].display_title}')
            elif cell_info['score'] is not None:
                c.value = float(cell_info['score'])
                c.number_format = '0.00'
            else:
                c.value = ''
            c.alignment = Alignment(horizontal='center')
            c.border = border
            if cell_info['is_outlier']:
                notes.append(f'Lệch chấm chéo: {cell_info["item"].display_title}')

        col_reg = 4 + len(items)
        col_avg = col_reg + 1
        col_note = col_reg + 2

        c_reg = ws.cell(row=r, column=col_reg, value=float(row_data['regular_avg']) if row_data['regular_avg'] is not None else '')
        c_reg.number_format = '0.00'
        c_reg.alignment = Alignment(horizontal='center')
        c_reg.border = border

        c_avg = ws.cell(row=r, column=col_avg, value=float(row_data['weighted_avg']) if row_data['weighted_avg'] is not None else '')
        c_avg.number_format = '0.00'
        c_avg.font = Font(bold=True)
        c_avg.fill = avg_fill
        c_avg.alignment = Alignment(horizontal='center')
        c_avg.border = border

        c_note = ws.cell(row=r, column=col_note, value=sanitize_spreadsheet_cell('; '.join(notes)))
        c_note.border = border

        for base_col in (1, 2, 3):
            ws.cell(row=r, column=base_col).border = border

    # Column widths & freeze panes
    ws.column_dimensions['A'].width = 6
    ws.column_dimensions['B'].width = 18
    ws.column_dimensions['C'].width = 24
    for i in range(len(items)):
        ws.column_dimensions[get_column_letter(4 + i)].width = 18
    ws.column_dimensions[get_column_letter(4 + len(items))].width = 16
    ws.column_dimensions[get_column_letter(5 + len(items))].width = 18
    ws.column_dimensions[get_column_letter(6 + len(items))].width = 28
    ws.freeze_panes = 'D5'

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
