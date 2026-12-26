"""Classical Test Theory (CTT) Psychometric Analysis, Master-Quiz Mapping,
OMR Excel Answer Key Export, Offline Grading Import & Official Ministry Word (.docx) Report Generator.

Supports:
  1. Saving & exporting Paper Exam Answer Keys matching standard Vietnamese OMR Excel template (`Sheet1`: `Câu | 1101 | 1102...`
     + `Sheet2: AnhXaDeGoc` full audit mapping back to the master Quiz).
  2. Exporting & importing Offline Grading Excel workbooks (`MauNapChamOffline.xlsx`), auto-grading per exam code
     (MCQ, True/False 4 statements, Short Answer, Essay/Numeric) and mapping every response back to the master Question & orig_key.
  3. Computing Classical Test Theory (CTT) metrics across Online Classroom, QR Open Access, Offline Paper Batch, or Combined:
     - Per-class score bands (`0-<3.5`, `3.5-<5`, `5-<6.5`, `6.5-<8`, `8-10`, Mean) & TT 22 tiers (`Tốt/Khá/Đạt/Chưa đạt`).
     - Test-level statistics: N, Mean, Median, SD, Min, Max, Cronbach's Alpha (reliability).
     - Item-level diagnostics mapped to Master Quiz: Difficulty (P), Kelley 27% Discrimination (D),
       Point-Biserial Correlation (r_pb), Distractor analysis (mapped to orig_key), and automated pedagogical remarks.
  4. Exporting an official Ministry-style Word (.docx) Analysis Report matching the school template.
"""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import math
import re

from django.db.models import Q
from django.utils import timezone
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from lms.models import (
    Classroom,
    OpenAccessShare,
    OpenSubmission,
    PaperExamBatch,
    QuizSubmission,
)
from lms.permissions import get_profile, visible_quizzes_queryset
from lms.services.math_export import latex_to_readable_unicode
from lms.services.paper_exam import (
    _add_word_field,
    _enable_word_auto_update_fields,
    _set_cell_margins,
    _set_cell_shading,
    _set_table_borders_grid,
    _set_table_borders_none,
)
from lms.services.scoring import (
    get_quiz_tf_scoring_config,
    grade_mcq_question,
    grade_short_answer_question,
    grade_true_false_question,
)

MAX_OFFLINE_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_OFFLINE_ROWS = 5000


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _safe_xlsx_val(val):
    """Prevent Excel formula injection while keeping real numeric values untouched."""
    if isinstance(val, (int, float)):
        return val
    s = '' if val is None else str(val)
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def _strip_md_brief(text, limit=130):
    s = latex_to_readable_unicode(str(text or ''))
    s = re.sub(r'[#*_`>]+', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return (s[:limit] + '…') if len(s) > limit else s


# ===========================================================================
# 1. EXCEL ANSWER KEY EXPORT (EXACT MATCH TO OMR TEMPLATE + MASTER MAPPING)
# ===========================================================================

def _flatten_variant_questions(variant):
    """Flatten a variant's sections into sequential display order (1..N)."""
    out = []
    idx = 0
    for sec in (variant.get('sections') or []):
        sec_roman = sec.get('roman') or ''
        for q in (sec.get('questions') or []):
            idx += 1
            entry = dict(q)
            entry['global_index'] = q.get('global_index') or idx
            entry['section_roman'] = sec_roman
            out.append(entry)
    return out


def export_answer_key_xlsx(variants, *, title=''):
    """Export shuffled exam answer keys matching the exact uploaded Excel template:

    - Sheet 1 (`Sheet1`): Row 1 = `Câu` (#D3D3D3) | `<exam_code_1>` (#F2F4F8) | `<exam_code_2>` ...
                          Rows 2..N+1 = question number `1..N` and answer key per exam code.
    - Sheet 2 (`AnhXaDeGoc`): Full traceability mapping every `(Mã đề, Câu hiển thị)` back to Master Question & orig_key.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = 'Sheet1'

    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill_a1 = PatternFill('solid', fgColor='D3D3D3')
    fill_code = PatternFill('solid', fgColor='F2F4F8')
    font_hdr = Font(name='Arial', size=11, bold=True, color='0F172A')
    font_body = Font(name='Arial', size=11, color='0F172A')
    align_c = Alignment(horizontal='center', vertical='center', wrap_text=True)

    # Row 1: Câu | 1101 | 1102 | ...
    c_a1 = ws.cell(row=1, column=1, value='Câu')
    c_a1.fill = fill_a1
    c_a1.font = font_hdr
    c_a1.alignment = align_c
    c_a1.border = border
    ws.column_dimensions['A'].width = 10

    max_rows = 0
    for v_i, var in enumerate(variants or [], start=2):
        code_str = str(var.get('exam_code', ''))
        # Keep numeric 4-char codes like '1101' clean (preserve leading zero if starts with '0')
        hdr_val = int(code_str) if (code_str.isdigit() and not code_str.startswith('0')) else code_str
        cell = ws.cell(row=1, column=v_i, value=hdr_val)
        cell.fill = fill_code
        cell.font = font_hdr
        cell.alignment = align_c
        cell.border = border
        ws.column_dimensions[get_column_letter(v_i)].width = 13
        ak = var.get('answer_key') or []
        if len(ak) > max_rows:
            max_rows = len(ak)

    for r_idx in range(max_rows):
        excel_row = r_idx + 2
        c_num = ws.cell(row=excel_row, column=1, value=r_idx + 1)
        c_num.font = font_body
        c_num.alignment = align_c
        c_num.border = border
        for v_i, var in enumerate(variants or [], start=2):
            ak = var.get('answer_key') or []
            ans_val = ak[r_idx].get('answer', '') if r_idx < len(ak) else ''
            c_ans = ws.cell(row=excel_row, column=v_i, value=_safe_xlsx_val(ans_val))
            c_ans.font = font_body
            c_ans.alignment = align_c
            c_ans.border = border

    ws.freeze_panes = 'B2'

    # Sheet 2: AnhXaDeGoc (Full Master Mapping Audit Table)
    ws_map = wb.create_sheet(title='AnhXaDeGoc')
    map_headers = [
        'Mã đề', 'Câu trên mã đề', 'Phần', 'Câu đề gốc', 'ID Câu hỏi',
        'Dạng câu', 'Mức độ', 'Chủ đề', 'Đáp án trên mã đề', 'Ánh xạ A–D về gốc', 'Nội dung tóm tắt',
    ]
    fill_map_hdr = PatternFill('solid', fgColor='D9E2F3')
    for ci, h in enumerate(map_headers, start=1):
        hc = ws_map.cell(row=1, column=ci, value=h)
        hc.fill = fill_map_hdr
        hc.font = Font(name='Arial', size=10, bold=True, color='0F172A')
        hc.alignment = align_c
        hc.border = border

    map_row = 2
    for var in (variants or []):
        code_str = str(var.get('exam_code', ''))
        flat_qs = _flatten_variant_questions(var)
        for q in flat_qs:
            choice_map_str = ''
            if q.get('question_type') == 'mcq':
                choice_map_str = ', '.join(
                    f"{ch.get('key')}←{ch.get('orig_key', ch.get('key'))}"
                    for ch in (q.get('choices') or [])
                )
            vals = [
                code_str,
                q.get('global_index', q.get('index', '')),
                f"P.{q.get('section_roman', '')}",
                q.get('master_index', ''),
                q.get('question_id', ''),
                q.get('question_type', ''),
                q.get('cognitive_level', ''),
                q.get('topic_name', ''),
                q.get('answer_display', ''),
                choice_map_str,
                _strip_md_brief(q.get('stem', ''), 120),
            ]
            for ci, v in enumerate(vals, start=1):
                mc = ws_map.cell(row=map_row, column=ci, value=_safe_xlsx_val(v))
                mc.font = Font(name='Arial', size=10)
                mc.border = border
                if ci <= 7 or ci == 9:
                    mc.alignment = align_c
            map_row += 1

    col_widths = [11, 15, 8, 12, 11, 13, 9, 22, 18, 22, 48]
    for ci, w in enumerate(col_widths, start=1):
        ws_map.column_dimensions[get_column_letter(ci)].width = w
    ws_map.freeze_panes = 'A2'

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ===========================================================================
# 2. OFFLINE GRADING EXCEL TEMPLATE & PARSER (AUTO-GRADING + MASTER MAPPING)
# ===========================================================================

def export_offline_import_template_xlsx(batch):
    """Build a ready-to-fill Excel workbook for importing offline paper-exam student responses."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'DuLieuChamOffline'

    variants = batch.variants_snapshot or []
    ref_qs = _flatten_variant_questions(variants[0]) if variants else []
    q_count = len(ref_qs)
    sample_code = str(variants[0].get('exam_code', '1101')) if variants else '1101'

    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill_hdr = PatternFill('solid', fgColor='D9E2F3')
    fill_sample = PatternFill('solid', fgColor='FFFBEB')
    font_hdr = Font(name='Arial', size=10, bold=True, color='0F172A')
    font_sample = Font(name='Arial', size=10, italic=True, color='64748B')
    align_c = Alignment(horizontal='center', vertical='center', wrap_text=True)

    headers = ['STT', 'Họ và tên', 'Lớp', 'SBD', 'Mã đề'] + [f'Câu {i}' for i in range(1, q_count + 1)] + ['Điểm (tùy chọn)']
    for ci, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=ci, value=h)
        cell.fill = fill_hdr
        cell.font = font_hdr
        cell.alignment = align_c
        cell.border = border

    # Row 2: Helpful example row (automatically ignored on import if starts with "VD:")
    sample_vals = [1, 'VD: Nguyễn Văn A (dòng mẫu — hệ thống tự bỏ qua)', '11A1', '11001', sample_code]
    for q in ref_qs:
        qt = q.get('question_type')
        if qt == 'mcq':
            sample_vals.append(q.get('answer_display') or 'A')
        elif qt == 'true_false':
            sample_vals.append('Đ S Đ S')
        elif qt == 'short_answer':
            sample_vals.append((q.get('accepted_answers') or ['10'])[0])
        else:
            sample_vals.append(q.get('points', '1.0'))
    sample_vals.append('')

    for ci, v in enumerate(sample_vals, start=1):
        sc = ws.cell(row=2, column=ci, value=_safe_xlsx_val(v))
        sc.fill = fill_sample
        sc.font = font_sample
        sc.border = border
        if ci != 2:
            sc.alignment = align_c

    ws.column_dimensions['A'].width = 7
    ws.column_dimensions['B'].width = 30
    ws.column_dimensions['C'].width = 11
    ws.column_dimensions['D'].width = 12
    ws.column_dimensions['E'].width = 11
    for i in range(q_count):
        ws.column_dimensions[get_column_letter(6 + i)].width = 11
    ws.column_dimensions[get_column_letter(6 + q_count)].width = 16
    ws.freeze_panes = 'F2'

    # Sheet 2: Instructions
    ws_h = wb.create_sheet(title='HuongDan')
    guide_lines = [
        f'HƯỚNG DẪN NẠP DỮ LIỆU CHẤM GIẤY OFFLINE — {batch.title}',
        f'Các mã đề hợp lệ trong đợt trộn này: {", ".join(str(c) for c in (batch.exam_codes or []))}',
        '',
        '1. Điền danh sách học sinh vào sheet "DuLieuChamOffline" từ dòng 3 trở đi (dòng 2 có chữ "VD:" sẽ tự động bỏ qua).',
        '2. Cột "Mã đề": nhập đúng mã đề thí sinh đã làm (VD: 1101, 1102...). Hệ thống tự ánh xạ ngược từng câu về Đề gốc.',
        '3. Các cột "Câu 1 ... Câu N" (theo thứ tự câu trên Mã đề của thí sinh):',
        '   - Trắc nghiệm nhiều lựa chọn (MCQ): nhập A, B, C hoặc D (hoặc nhập 1 = Đúng, 0 = Sai nếu file đã chấm sẵn).',
        '   - Trắc nghiệm Đúng/Sai 4 ý: nhập 4 ký tự liền hoặc cách nhau bởi dấu cách, VD: "Đ S Đ S", "DSDS", "T F T F", "a:Đ b:S c:Đ d:S".',
        '   - Trả lời ngắn: nhập đáp số học sinh ghi (VD: 32, 3.14, 3,14).',
        '   - Tự luận: nhập số điểm giáo viên đã chấm cho câu đó (VD: 1.5).',
        '4. Cột "Điểm (tùy chọn)": nên để trống để hệ thống TỰ CHẤM CHUẨN CT 2018 theo đúng Mã đề; nếu điền số (hệ 10) hệ thống sẽ ưu tiên dùng điểm đó.',
    ]
    for r_i, line in enumerate(guide_lines, start=1):
        c = ws_h.cell(row=r_i, column=1, value=line)
        c.font = Font(name='Arial', size=11, bold=(r_i == 1))
    ws_h.column_dimensions['A'].width = 115

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_offline_tf_answer(raw_val):
    """Parse flexible offline True/False 4-statement answers: `Đ S Đ S`, `DSDS`, `T F T F`, `a:Đ b:S c:Đ d:S`, `1 0 1 0`."""
    s = str(raw_val or '').strip()
    if not s:
        return {}
    # Format: a:Đ b:S c:Đ d:S
    pair_matches = re.findall(r'([a-dA-D])\s*[:=\-]\s*(đúng|dung|đ|d|true|t|1|sai|s|false|f|0)', s, flags=re.IGNORECASE)
    if pair_matches:
        out = {}
        for k, v in pair_matches:
            vl = v.lower()
            out[k.lower()] = vl in ('đúng', 'dung', 'đ', 'd', 'true', 't', '1')
        return out
    # Tokenized or compact 4-char sequence: Đ S Đ S / DSDS / TFTF / 1010
    tokens = re.findall(r'đúng|dung|sai|true|false|[đdtf10s]', s, flags=re.IGNORECASE)
    if tokens:
        out = {}
        for idx, tok in enumerate(tokens[:4]):
            tl = tok.lower()
            out['abcd'[idx]] = tl in ('đúng', 'dung', 'đ', 'd', 'true', 't', '1')
        return out
    return {}


def _try_parse_decimal(val):
    if val is None:
        return None
    s = str(val).strip().replace(',', '.')
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_and_grade_offline_excel(batch, uploaded_file, *, total_enrolled=0, absent_count=0):
    """Parse an uploaded Offline Grading Excel workbook, auto-grade against `batch.variants_snapshot`,
    map every answer back to the Master Quiz (Question ID + orig_key), and persist onto `batch`."""
    if getattr(uploaded_file, 'size', 0) > MAX_OFFLINE_UPLOAD_BYTES:
        raise ValueError('Tệp Excel vượt quá giới hạn 10 MB.')

    variants = batch.variants_snapshot or []
    if not variants:
        raise ValueError('Đợt trộn đề chưa có dữ liệu mã đề để đối chiếu.')

    var_by_code = {}
    for var in variants:
        code_k = str(var.get('exam_code', '')).strip().upper()
        flat_qs = _flatten_variant_questions(var)
        var_by_code[code_k] = {'variant': var, 'questions': flat_qs}

    raw_bytes = uploaded_file.read()
    wb = load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
    ws = wb['DuLieuChamOffline'] if 'DuLieuChamOffline' in wb.sheetnames else wb.active

    rows_iter = ws.iter_rows(values_only=True)
    header_row = next(rows_iter, None)
    if not header_row:
        raise ValueError('Tệp Excel trống, không tìm thấy dòng tiêu đề.')

    # Flexible column index discovery
    col_name = col_class = col_sbd = col_code = col_score = None
    q_cols = {}  # {1-based question num: col_idx}

    for idx, raw_h in enumerate(header_row):
        h = str(raw_h or '').strip()
        hl = h.lower()
        if not h:
            continue
        if any(k in hl for k in ('họ và tên', 'họ tên', 'ho ten', 'student', 'thí sinh')):
            col_name = idx
        elif hl in ('lớp', 'lop', 'class', 'lớp học'):
            col_class = idx
        elif any(k in hl for k in ('sbd', 'mã hs', 'ma hs', 'số báo danh')):
            col_sbd = idx
        elif any(k in hl for k in ('mã đề', 'ma de', 'exam_code', 'made')):
            col_code = idx
        elif any(k in hl for k in ('điểm', 'diem', 'score', 'tổng điểm')):
            col_score = idx
        else:
            m_q = re.match(r'^(?:câu|cau|c|q)?\s*(\d+)$', hl)
            if m_q:
                q_num = int(m_q.group(1))
                if q_num >= 1:
                    q_cols[q_num] = idx

    if not q_cols and col_score is None:
        raise ValueError('Không tìm thấy cột câu hỏi ("Câu 1", "Câu 2"...) hoặc cột "Điểm" trong file Excel.')

    quiz = batch.quiz
    tf_mode = quiz.tf_scoring_mode if quiz else 'progressive'
    tf_cfg = get_quiz_tf_scoring_config(quiz) if quiz else {}

    parsed_results = []
    warnings = []
    classes_seen = set()
    codes_used = Counter()

    for r_no, row in enumerate(rows_iter, start=2):
        if r_no > MAX_OFFLINE_ROWS + 2:
            warnings.append(f'Đã đạt giới hạn {MAX_OFFLINE_ROWS} dòng — bỏ qua các dòng phía sau.')
            break
        if not row or all(v is None or str(v).strip() == '' for v in row):
            continue

        stu_name = str(row[col_name]).strip() if (col_name is not None and col_name < len(row) and row[col_name] is not None) else ''
        if stu_name.upper().startswith('VD:') or stu_name.upper().startswith('MẪU:'):
            continue

        cls_name = str(row[col_class]).strip() if (col_class is not None and col_class < len(row) and row[col_class] is not None) else ''
        if not cls_name:
            cls_name = '(Chưa phân lớp)'
        sbd = str(row[col_sbd]).strip() if (col_sbd is not None and col_sbd < len(row) and row[col_sbd] is not None) else ''
        if not stu_name:
            stu_name = sbd or f'Thí sinh #{len(parsed_results) + 1}'

        raw_code = row[col_code] if (col_code is not None and col_code < len(row)) else None
        if isinstance(raw_code, float) and raw_code.is_integer():
            code_str = str(int(raw_code))
        else:
            code_str = str(raw_code or '').strip().upper()

        v_pack = var_by_code.get(code_str)
        if not v_pack and code_str.isdigit():
            # Try matching zero-padded exam code (e.g., Excel stripped leading 0 in '0101' -> '101')
            for ck, vp in var_by_code.items():
                if ck.isdigit() and int(ck) == int(code_str):
                    code_str = ck
                    v_pack = vp
                    break
        if not v_pack:
            if len(var_by_code) == 1:
                code_str, v_pack = next(iter(var_by_code.items()))
            else:
                warnings.append(f'Dòng {r_no} ({stu_name}): Mã đề "{code_str}" không khớp danh sách mã đề của đợt này — đã bỏ qua.')
                continue

        flat_qs = v_pack['questions']
        raw_total_earned = Decimal('0.00')
        raw_total_max = Decimal('0.00')
        master_items = {}

        for q in flat_qs:
            g_idx = int(q.get('global_index') or q.get('index') or 0)
            qid_str = str(q['question_id'])
            qtype = q.get('question_type', 'mcq')
            q_pts = _q2(q.get('points', '1.00'))
            raw_total_max += q_pts

            c_idx = q_cols.get(g_idx)
            cell_val = row[c_idx] if (c_idx is not None and c_idx < len(row)) else None
            cell_str = '' if cell_val is None else str(cell_val).strip()

            earned = Decimal('0.00')
            is_correct = False
            orig_choice = ''

            if qtype == 'mcq':
                up = cell_str.upper()
                if up in ('1', '1.0', 'TRUE', 'ĐÚNG', 'DUNG'):
                    earned = q_pts
                    is_correct = True
                    orig_choice = str(q.get('correct', ''))
                elif up in ('0', '0.0', 'FALSE', 'SAI'):
                    earned = Decimal('0.00')
                    is_correct = False
                    orig_choice = ''
                else:
                    res = grade_mcq_question(q, up)
                    earned = Decimal(res['earned'])
                    is_correct = bool(res['is_correct'])
                    # Map display letter back to canonical orig_key + text!
                    orig_choice = up
                    for ch in (q.get('choices') or []):
                        if str(ch.get('key', '')).upper() == up:
                            ok = str(ch.get('orig_key') or up).upper()
                            txt = _strip_md_brief(ch.get('text', ''), 28)
                            orig_choice = f'{ok}: {txt}' if txt else ok
                            break
            elif qtype == 'true_false':
                dec_v = _try_parse_decimal(cell_str)
                # If cell contains a single numeric score (not a 4-digit 1010 bitmask), treat as pre-graded score
                if dec_v is not None and not re.fullmatch(r'[01]{4}', cell_str):
                    earned = _q2(max(Decimal('0.00'), min(q_pts, dec_v)))
                    is_correct = earned >= q_pts - Decimal('0.001')
                    orig_choice = cell_str
                else:
                    tf_map = _parse_offline_tf_answer(cell_str)
                    res = grade_true_false_question(q, tf_map, tf_scoring_mode=tf_mode, tf_scoring_config=tf_cfg)
                    earned = Decimal(res['earned'])
                    is_correct = bool(res['is_correct'])
                    orig_choice = cell_str
            elif qtype == 'short_answer':
                res = grade_short_answer_question(q, cell_str)
                earned = Decimal(res['earned'])
                is_correct = bool(res['is_correct'])
                orig_choice = cell_str[:40]
            else:
                dec_v = _try_parse_decimal(cell_str)
                if dec_v is not None:
                    earned = _q2(max(Decimal('0.00'), min(q_pts, dec_v)))
                    is_correct = q_pts > 0 and earned >= q_pts - Decimal('0.001')
                orig_choice = cell_str[:40]

            raw_total_earned += earned
            master_items[qid_str] = {
                'earned': float(earned),
                'max_points': float(q_pts),
                'is_correct': is_correct,
                'orig_choice': orig_choice,
                'display_choice': cell_str[:40],
            }

        # Normalize score to 10-point scale (allow explicit override column if teacher provided one)
        override_sc = None
        if col_score is not None and col_score < len(row):
            override_sc = _try_parse_decimal(row[col_score])
        if override_sc is not None:
            score_10 = float(_q2(max(Decimal('0.00'), min(Decimal('10.00'), override_sc))))
        elif raw_total_max > Decimal('0.00'):
            score_10 = float(_q2((raw_total_earned / raw_total_max) * Decimal('10.00')))
        else:
            score_10 = 0.0

        classes_seen.add(cls_name)
        codes_used[code_str] += 1
        parsed_results.append({
            'student_name': stu_name,
            'class_name': cls_name,
            'student_code': sbd,
            'exam_code': code_str,
            'score_10': score_10,
            'raw_score': float(_q2(raw_total_earned)),
            'max_score': float(_q2(raw_total_max)),
            'master_items': master_items,
        })

    if not parsed_results:
        raise ValueError('Không đọc được dòng kết quả hợp lệ nào từ file Excel.')

    batch.offline_results = parsed_results
    batch.offline_meta = {
        'imported_at': timezone.now().isoformat(),
        'filename': getattr(uploaded_file, 'name', 'offline.xlsx')[:160],
        'imported_count': len(parsed_results),
        'total_enrolled': max(int(total_enrolled or 0), len(parsed_results)),
        'absent_count': max(0, int(absent_count or 0)),
        'classes': sorted(classes_seen),
        'codes_used': dict(codes_used),
        'warnings': warnings[:20],
    }
    batch.save(update_fields=['offline_results', 'offline_meta', 'updated_at'])
    return {
        'imported_count': len(parsed_results),
        'classes': sorted(classes_seen),
        'codes_used': dict(codes_used),
        'warnings': warnings,
    }


# ===========================================================================
# 3. CLASSICAL TEST THEORY (CTT) PSYCHOMETRIC ENGINE (ONLINE + QR + OFFLINE)
# ===========================================================================

def _classify_difficulty_p(p_val):
    if p_val > 0.85:
        return 'Quá dễ', 'lms-badge-success'
    if p_val > 0.70:
        return 'Dễ', 'lms-badge-success'
    if p_val >= 0.30:
        return 'Trung bình (tối ưu)', 'lms-badge-primary'
    if p_val >= 0.15:
        return 'Khó', 'lms-badge-warning'
    return 'Quá khó — cần chữa kỹ', 'lms-badge-danger'


def _classify_discrimination_d(d_val):
    if d_val is None:
        return 'Chưa đủ mẫu (N<4)', 'lms-badge'
    if d_val >= 0.40:
        return 'Phân hóa rất tốt', 'lms-badge-success'
    if d_val >= 0.30:
        return 'Phân hóa tốt', 'lms-badge-primary'
    if d_val >= 0.20:
        return 'Phân hóa TB', 'lms-badge-info'
    if d_val >= 0.0:
        return 'Phân hóa kém', 'lms-badge-warning'
    return 'Cảnh báo: Phân biệt âm!', 'lms-badge-danger'


def _classify_cronbach_alpha(alpha):
    if alpha is None:
        return 'Chưa đủ dữ liệu tính (cần ≥ 2 bài & ≥ 2 câu có phương sai)'
    if alpha >= 0.80:
        return 'Độ tin cậy rất cao (chuẩn đề kiểm tra định kì)'
    if alpha >= 0.70:
        return 'Độ tin cậy tốt'
    if alpha >= 0.60:
        return 'Độ tin cậy chấp nhận được (nên rà soát câu phân hóa kém)'
    return 'Độ tin cậy thấp — cần rà soát lại độ khó/phân hóa & đáp án câu hỏi'


def _pearson_corr(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 1e-12 or dy <= 1e-12:
        return None
    return round(num / (dx * dy), 3)


def _compute_cronbach_alpha(student_item_scores):
    """Compute Cronbach's Alpha across N students × K items (works for binary MCQ & polytomous TF/Essay!)."""
    n = len(student_item_scores)
    if n < 2:
        return None
    k = len(student_item_scores[0])
    if k < 2:
        return None
    # Sample variance (ddof=1)
    totals = [sum(row) for row in student_item_scores]
    mean_t = sum(totals) / n
    var_t = sum((t - mean_t) ** 2 for t in totals) / (n - 1)
    if var_t <= 1e-12:
        return None
    sum_item_vars = 0.0
    for j in range(k):
        col = [row[j] for row in student_item_scores]
        mj = sum(col) / n
        sum_item_vars += sum((v - mj) ** 2 for v in col) / (n - 1)
    alpha = (k / (k - 1.0)) * (1.0 - (sum_item_vars / var_t))
    return round(max(-1.0, min(1.0, alpha)), 3)


def _resolve_online_wrong_choice(q_snap, ans_val):
    raw = str(ans_val or '').strip()
    if not raw:
        return ''
    if q_snap.get('question_type') == 'mcq':
        up = raw.upper()
        for ch in (q_snap.get('choices') or []):
            if str(ch.get('key', '')).upper() == up:
                ok = str(ch.get('orig_key') or up).upper()
                txt = _strip_md_brief(ch.get('text', ''), 28)
                return f'{ok}: {txt}' if txt else ok
    return raw[:36]


def count_batch_online_submissions(batches):
    """Return `{batch_id: online_plus_qr_count}` for all submitted/graded attempts linked to each PaperExamBatch."""
    batch_list = list(batches or [])
    if not batch_list:
        return {}
    batch_ids = {b.id for b in batch_list}
    quiz_ids = {b.quiz_id for b in batch_list if b.quiz_id}
    counts = {bid: 0 for bid in batch_ids}

    for qs in QuizSubmission.objects.filter(quiz_id__in=quiz_ids).select_related('attempt').only(
        'id', 'attempt__score', 'attempt__max_score', 'attempt__attempt_snapshot'
    ):
        att = qs.attempt
        if att.score is None or not att.max_score or att.max_score <= 0:
            continue
        pbid = (att.attempt_snapshot or {}).get('paper_batch_id')
        if pbid in counts:
            counts[pbid] += 1

    open_qs = OpenSubmission.objects.filter(
        Q(share__quiz_id__in=quiz_ids) | Q(share__resource__handler_code='quiz', share__resource__object_id__in=quiz_ids),
        status__in=('submitted', 'graded', 'expired', 'locked'),
    ).only('id', 'score', 'max_score', 'attempt_snapshot').distinct()
    for osb in open_qs:
        if osb.score is None or not osb.max_score or osb.max_score <= 0:
            continue
        pbid = (osb.attempt_snapshot or {}).get('paper_batch_id')
        if pbid in counts:
            counts[pbid] += 1

    return counts


def compute_ctt_psychometric_report(
    user,
    *,
    quiz_id=None,
    share_id=None,
    batch_id=None,
    classroom_id=None,
    include_offline=True,
    batch_source='all',
):
    """Compute a complete Classical Test Theory (CTT) & TT 22 report across Online, QR, and/or Offline Batch."""
    profile = get_profile(user)
    quiz = None
    batch = None
    share = None
    source_title = ''
    source_mode = ''
    subject_name = 'TIN HỌC'
    grade_label = ''
    duration_minutes = 45
    school_name = 'TRƯỜNG THPT CHUYÊN / CSOJ LMS'
    department_name = 'SỞ GD&ĐT TP. CẦN THƠ'
    total_enrolled_hint = 0
    if batch_source not in ('all', 'offline', 'online'):
        batch_source = 'all'
    batch_offline_total = 0
    batch_online_total = 0
    batch_exam_codes = []

    # Standardized student rows:
    # {'student_name', 'class_name', 'score_10', 'items': {qid_str: {'earned', 'max', 'is_correct', 'wrong_choice'}}}
    student_rows = []
    master_meta = {}  # qid_str -> {master_index, stem, question_type, cognitive_level, topic_name, max_points}

    def _seed_master_from_quiz(qz):
        for idx, qq in enumerate(qz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id'), start=1):
            q = qq.question
            master_meta[str(q.id)] = {
                'master_index': idx,
                'question_id': q.id,
                'stem': _strip_md_brief(q.stem, 150),
                'question_type': q.question_type,
                'cognitive_level': q.cognitive_level or 'NB',
                'topic_name': q.topic.name if q.topic_id else '(Chung)',
                'max_points': float(qq.points),
            }

    def _collect_quiz_online_rows(qz, cls_filter_id=None, paper_batch_id=None):
        added = 0
        qsubs = QuizSubmission.objects.filter(quiz=qz).select_related(
            'attempt__profile__user',
            'attempt__course_item__module__course__classroom',
        )
        if cls_filter_id:
            qsubs = qsubs.filter(attempt__course_item__module__course__classroom_id=cls_filter_id)
        for qs in qsubs:
            att = qs.attempt
            if att.score is None or not att.max_score or att.max_score <= 0:
                continue
            snap = att.attempt_snapshot or {}
            if paper_batch_id is not None and snap.get('paper_batch_id') != paper_batch_id:
                continue
            cls = att.course_item.classroom if att.course_item_id else None
            cls_name = cls.name if cls else '(Lớp online)'
            stu_name = att.profile.user.get_full_name() or att.profile.user.username
            sc10 = float(_q2((att.score / att.max_score) * Decimal('10.00')))
            bd = qs.grading_breakdown or {}
            items_m = {}
            for q_snap in (snap.get('questions') or []):
                qid = str(q_snap['question_id'])
                if qid not in master_meta:
                    master_meta[qid] = {
                        'master_index': len(master_meta) + 1,
                        'question_id': q_snap['question_id'],
                        'stem': _strip_md_brief(q_snap.get('stem', ''), 150),
                        'question_type': q_snap.get('question_type', ''),
                        'cognitive_level': q_snap.get('cognitive_level') or 'NB',
                        'topic_name': q_snap.get('topic_name') or '(Chung)',
                        'max_points': float(q_snap.get('points', 1)),
                    }
                det = bd.get(qid) or {}
                earned = float(det.get('earned', 0) or 0)
                mx = float(det.get('max_points', q_snap.get('points', 1)) or 1)
                is_ok = bool(det.get('is_correct'))
                wc = '' if is_ok else _resolve_online_wrong_choice(q_snap, det.get('student_answer'))
                items_m[qid] = {'earned': earned, 'max': mx, 'is_correct': is_ok, 'wrong_choice': wc}
            student_rows.append({
                'student_name': stu_name,
                'class_name': cls_name,
                'score_10': sc10,
                'source': 'online',
                'exam_code': str(snap.get('exam_code') or ''),
                'items': items_m,
            })
            added += 1
        return added

    def _collect_open_rows(osubs_qs, paper_batch_id=None):
        added = 0
        for osb in osubs_qs:
            if osb.score is None or not osb.max_score or osb.max_score <= 0:
                continue
            snap = osb.attempt_snapshot or {}
            if paper_batch_id is not None and snap.get('paper_batch_id') != paper_batch_id:
                continue
            sc10 = float(_q2((osb.score / osb.max_score) * Decimal('10.00')))
            cls_name = (osb.class_name or '').strip() or '(QR Mở)'
            bd = (osb.result_detail or {}).get('breakdown') or {}
            snap_qs = snap.get('questions') or []
            items_m = {}
            if snap_qs:
                for q_snap in snap_qs:
                    qid = str(q_snap['question_id'])
                    if qid not in master_meta:
                        master_meta[qid] = {
                            'master_index': len(master_meta) + 1,
                            'question_id': q_snap['question_id'],
                            'stem': _strip_md_brief(q_snap.get('stem', ''), 150),
                            'question_type': q_snap.get('question_type', ''),
                            'cognitive_level': q_snap.get('cognitive_level') or 'NB',
                            'topic_name': q_snap.get('topic_name') or '(Chung)',
                            'max_points': float(q_snap.get('points', 1)),
                        }
                    det = bd.get(qid) or {}
                    earned = float(det.get('earned', 0) or 0)
                    mx = float(det.get('max_points', q_snap.get('points', 1)) or 1)
                    is_ok = bool(det.get('is_correct'))
                    wc = '' if is_ok else _resolve_online_wrong_choice(q_snap, det.get('student_answer'))
                    items_m[qid] = {'earned': earned, 'max': mx, 'is_correct': is_ok, 'wrong_choice': wc}
            else:
                for idx, it in enumerate((osb.result_detail or {}).get('items') or [], start=1):
                    if not isinstance(it, dict):
                        continue
                    qid = str(it.get('id') or it.get('label') or idx)
                    if qid not in master_meta:
                        master_meta[qid] = {
                            'master_index': len(master_meta) + 1,
                            'question_id': qid,
                            'stem': _strip_md_brief(it.get('stem') or it.get('label') or f'Câu {idx}', 150),
                            'question_type': 'html_ai',
                            'cognitive_level': str(it.get('level') or 'Chung'),
                            'topic_name': str(it.get('topic') or '(Chung)'),
                            'max_points': float(it.get('max_score', 1) or 1),
                        }
                    is_ok = bool(it.get('is_correct'))
                    wc = '' if is_ok else str(it.get('student_answer') or '')[:36]
                    items_m[qid] = {
                        'earned': float(it.get('score', 0) or 0),
                        'max': float(it.get('max_score', 1) or 1),
                        'is_correct': is_ok,
                        'wrong_choice': wc,
                    }
            student_rows.append({
                'student_name': osb.full_name,
                'class_name': cls_name,
                'score_10': sc10,
                'source': 'qr',
                'exam_code': str(snap.get('exam_code') or ''),
                'items': items_m,
            })
            added += 1
        return added

    def _collect_batch_offline_rows(pb):
        for var in (pb.variants_snapshot or []):
            for q in _flatten_variant_questions(var):
                qid = str(q['question_id'])
                if qid not in master_meta:
                    master_meta[qid] = {
                        'master_index': q.get('master_index') or (len(master_meta) + 1),
                        'question_id': q['question_id'],
                        'stem': _strip_md_brief(q.get('stem', ''), 150),
                        'question_type': q.get('question_type', ''),
                        'cognitive_level': q.get('cognitive_level') or 'NB',
                        'topic_name': q.get('topic_name') or '(Chung)',
                        'max_points': float(q.get('points', 1) or 1),
                    }
        for rec in (pb.offline_results or []):
            items_m = {}
            for qid, det in (rec.get('master_items') or {}).items():
                is_ok = bool(det.get('is_correct'))
                wc = '' if is_ok else str(det.get('orig_choice') or det.get('display_choice') or '')[:36]
                items_m[str(qid)] = {
                    'earned': float(det.get('earned', 0) or 0),
                    'max': float(det.get('max_points', 1) or 1),
                    'is_correct': is_ok,
                    'wrong_choice': wc,
                }
            student_rows.append({
                'student_name': rec.get('student_name', ''),
                'class_name': rec.get('class_name') or '(Chấm giấy)',
                'score_10': float(rec.get('score_10', 0) or 0),
                'source': 'offline',
                'items': items_m,
            })

    if batch_id:
        batches_qs = PaperExamBatch.objects.select_related('quiz__subject')
        if not user.is_superuser:
            batches_qs = batches_qs.filter(Q(owner=profile) | Q(quiz__in=visible_quizzes_queryset(user))).distinct()
        batch = batches_qs.filter(pk=batch_id).first()
        if not batch:
            return None
        quiz = batch.quiz
        batch_exam_codes = [str(c) for c in (batch.exam_codes or [])]
        batch_offline_total = len(batch.offline_results or [])
        batch_online_total = count_batch_online_submissions([batch]).get(batch.id, 0)
        source_mode = 'offline_batch'
        subject_name = (quiz.subject.name if quiz.subject_id else 'Tin học').upper()
        grade_label = quiz.get_grade_level_display() if quiz.grade_level else ''
        duration_minutes = batch.duration_minutes or 45
        school_name = batch.school_name or school_name
        department_name = batch.department_name or department_name
        total_enrolled_hint = int((batch.offline_meta or {}).get('total_enrolled') or 0)
        _seed_master_from_quiz(quiz)

        if batch_source in ('all', 'offline'):
            _collect_batch_offline_rows(batch)
        if batch_source in ('all', 'online'):
            _collect_quiz_online_rows(quiz, paper_batch_id=batch.id)
            open_qs = OpenSubmission.objects.filter(
                Q(share__quiz=quiz) | Q(share__resource__handler_code='quiz', share__resource__object_id=quiz.id),
                status__in=('submitted', 'graded', 'expired', 'locked'),
            ).distinct()
            _collect_open_rows(open_qs, paper_batch_id=batch.id)

        if batch_source == 'offline':
            source_title = f'Đợt trộn đề (Chỉ chấm giấy Offline): {batch.title}'
        elif batch_source == 'online':
            source_title = f'Đợt trộn đề (Chỉ thi Online / QR): {batch.title}'
        elif batch_offline_total > 0 and batch_online_total > 0:
            source_title = f'Đợt trộn đề (Gộp {batch_offline_total} Offline + {batch_online_total} Online/QR): {batch.title}'
        elif batch_online_total > 0:
            source_title = f'Đợt trộn đề (Đồng bộ Online/QR): {batch.title}'
        else:
            source_title = f'Đợt chấm giấy Offline: {batch.title}'
    elif quiz_id:
        quiz = visible_quizzes_queryset(user).select_related('subject').filter(pk=quiz_id).first()
        if not quiz:
            return None
        source_title = f'Đề kiểm tra: {quiz.title}'
        source_mode = 'quiz'
        subject_name = (quiz.subject.name if quiz.subject_id else 'Tin học').upper()
        grade_label = quiz.get_grade_level_display() if quiz.grade_level else ''
        _seed_master_from_quiz(quiz)
        _collect_quiz_online_rows(quiz, cls_filter_id=classroom_id)
        if not classroom_id:
            open_qs = OpenSubmission.objects.filter(
                Q(share__quiz=quiz) | Q(share__resource__handler_code='quiz', share__resource__object_id=quiz.id),
                status__in=('submitted', 'graded', 'expired', 'locked'),
            ).distinct()
            _collect_open_rows(open_qs)
            if include_offline:
                for pb in PaperExamBatch.objects.filter(quiz=quiz):
                    if pb.offline_results:
                        _collect_batch_offline_rows(pb)
        if classroom_id:
            cls_obj = Classroom.objects.filter(pk=classroom_id).first()
            if cls_obj:
                total_enrolled_hint = cls_obj.enrollments.filter(role='student', status='active').count()
    elif share_id:
        shares_qs = OpenAccessShare.objects.all() if user.is_superuser else OpenAccessShare.objects.filter(owner=profile)
        share = shares_qs.select_related('quiz__subject', 'resource__subject').filter(pk=share_id).first()
        if not share:
            return None
        source_title = f'Học liệu mở [{share.access_code}]: {share.display_title}'
        source_mode = 'open_share'
        subj = (share.quiz.subject if share.quiz_id else None) or (share.resource.subject if share.resource_id else None)
        subject_name = (subj.name if subj else 'Tin học').upper()
        if share.quiz_id:
            quiz = share.quiz
            grade_label = quiz.get_grade_level_display() if quiz.grade_level else ''
            _seed_master_from_quiz(quiz)
        _collect_open_rows(share.submissions.filter(status__in=('submitted', 'graded', 'expired', 'locked')))
    else:
        return None

    # --- 1. Per-Class Score Bands & TT 22 Tiers ---
    class_buckets = defaultdict(list)
    all_scores = []
    for sr in student_rows:
        sc = float(sr['score_10'])
        class_buckets[sr['class_name']].append(sc)
        all_scores.append(sc)

    n_total = len(all_scores)
    class_rows = []
    tot_b = [0, 0, 0, 0, 0]  # 0-<3.5, 3.5-<5, 5-<6.5, 6.5-<8, 8-10

    for cls_name in sorted(class_buckets.keys()):
        scs = class_buckets[cls_name]
        cnt = len(scs)
        b0 = sum(1 for x in scs if x < 3.5)
        b1 = sum(1 for x in scs if 3.5 <= x < 5.0)
        b2 = sum(1 for x in scs if 5.0 <= x < 6.5)
        b3 = sum(1 for x in scs if 6.5 <= x < 8.0)
        b4 = sum(1 for x in scs if x >= 8.0)
        avg_c = round(sum(scs) / cnt, 2) if cnt else 0.0
        tot_b[0] += b0
        tot_b[1] += b1
        tot_b[2] += b2
        tot_b[3] += b3
        tot_b[4] += b4
        class_rows.append({
            'class_name': cls_name,
            'count': cnt,
            'b_0_35': b0,
            'b_35_5': b1,
            'b_5_65': b2,
            'b_65_8': b3,
            'b_8_10': b4,
            'avg_score': avg_c,
        })

    def _pct(c):
        return round((c / n_total) * 100.0, 1) if n_total else 0.0

    # TT 22 tiers
    cnt_tot = tot_b[4]
    cnt_kha = tot_b[3]
    cnt_dat = tot_b[2]
    cnt_chuadat = tot_b[0] + tot_b[1]
    tt22_tiers = {
        'tot': {'count': cnt_tot, 'pct': _pct(cnt_tot)},
        'kha': {'count': cnt_kha, 'pct': _pct(cnt_kha)},
        'dat': {'count': cnt_dat, 'pct': _pct(cnt_dat)},
        'chuadat': {'count': cnt_chuadat, 'pct': _pct(cnt_chuadat)},
    }

    # Test-level CTT statistics
    if n_total:
        sorted_sc = sorted(all_scores)
        mean_sc = round(sum(all_scores) / n_total, 2)
        mid = n_total // 2
        median_sc = round((sorted_sc[mid] if n_total % 2 == 1 else (sorted_sc[mid - 1] + sorted_sc[mid]) / 2.0), 2)
        std_sc = round(math.sqrt(sum((x - mean_sc) ** 2 for x in all_scores) / (n_total - 1)), 2) if n_total >= 2 else 0.0
        min_sc = round(sorted_sc[0], 2)
        max_sc = round(sorted_sc[-1], 2)
    else:
        mean_sc = median_sc = std_sc = min_sc = max_sc = None

    # --- 2. Item-Level CTT Metrics (Difficulty P, Kelley 27% D, Point-Biserial r_pb, Cronbach Alpha) ---
    ordered_qids = [
        qid for qid, _ in sorted(master_meta.items(), key=lambda kv: (kv[1].get('master_index', 9999), str(kv[0])))
    ]

    # Sort students by total score descending for Kelley 27% Upper/Lower groups
    ranked_rows = sorted(student_rows, key=lambda r: r['score_10'], reverse=True)
    k27 = max(1, int(round(n_total * 0.27))) if n_total >= 4 else 0
    upper_rows = ranked_rows[:k27] if k27 else []
    lower_rows = ranked_rows[-k27:] if k27 else []

    # Build N x K matrix for Cronbach's Alpha (students who have all ordered_qids or fill missing with 0)
    alpha_val = None
    if n_total >= 2 and len(ordered_qids) >= 2:
        score_matrix = [
            [float((sr['items'].get(qid) or {}).get('earned', 0.0)) for qid in ordered_qids]
            for sr in student_rows
        ]
        alpha_val = _compute_cronbach_alpha(score_matrix)

    level_buckets = defaultdict(lambda: {'total': 0, 'correct': 0})
    topic_buckets = defaultdict(lambda: {'total': 0, 'correct': 0})
    item_rows = []

    for qid in ordered_qids:
        meta = master_meta[qid]
        tot_q = 0
        cor_q = 0
        earned_ratio_sum = 0.0
        wrong_counter = Counter()
        xs_item = []
        ys_total = []

        for sr in student_rows:
            det = sr['items'].get(qid)
            if not det:
                continue
            tot_q += 1
            mx = det['max'] if det['max'] > 0 else 1.0
            ratio = max(0.0, min(1.0, det['earned'] / mx))
            earned_ratio_sum += ratio
            if det['is_correct']:
                cor_q += 1
            elif det.get('wrong_choice'):
                wrong_counter[det['wrong_choice']] += 1
            xs_item.append(ratio)
            ys_total.append(sr['score_10'])

        acc_pct = round((cor_q / tot_q) * 100.0, 1) if tot_q else 0.0
        p_val = round(earned_ratio_sum / tot_q, 2) if tot_q else 0.0
        diff_lbl, diff_badge = _classify_difficulty_p(p_val)

        # Kelley 27% Discrimination D = P_upper - P_lower
        d_val = None
        if k27 > 0:
            up_vals = [
                (sr['items'][qid]['earned'] / (sr['items'][qid]['max'] or 1.0))
                for sr in upper_rows if qid in sr['items']
            ]
            lo_vals = [
                (sr['items'][qid]['earned'] / (sr['items'][qid]['max'] or 1.0))
                for sr in lower_rows if qid in sr['items']
            ]
            if up_vals and lo_vals:
                d_val = round((sum(up_vals) / len(up_vals)) - (sum(lo_vals) / len(lo_vals)), 2)

        disc_lbl, disc_badge = _classify_discrimination_d(d_val)
        r_pb = _pearson_corr(xs_item, ys_total)
        top_wrong = ', '.join(f'{ans} ({cnt})' for ans, cnt in wrong_counter.most_common(2))

        # Concise Vietnamese pedagogical remark combining P, D & distractors
        remark_parts = [diff_lbl]
        if d_val is not None:
            if d_val < 0:
                remark_parts.append('Phân biệt âm — kiểm tra lại đề/đáp án!')
            elif d_val >= 0.30:
                remark_parts.append('phân hóa tốt')
            elif d_val < 0.20 and p_val < 0.85:
                remark_parts.append('phân hóa thấp')
        if top_wrong and p_val < 0.70:
            remark_parts.append(f'hay nhầm: {wrong_counter.most_common(1)[0][0]}')
        remark_str = '; '.join(remark_parts)

        lvl = meta['cognitive_level'] or 'NB'
        tp = meta['topic_name'] or '(Chung)'
        level_buckets[lvl]['total'] += tot_q
        level_buckets[lvl]['correct'] += cor_q
        topic_buckets[tp]['total'] += tot_q
        topic_buckets[tp]['correct'] += cor_q

        item_rows.append({
            'key': qid,
            'master_index': meta['master_index'],
            'label': f'Câu {meta["master_index"]}',
            'stem': meta['stem'],
            'question_type': meta['question_type'],
            'cognitive_level': lvl,
            'topic_name': tp,
            'total': tot_q,
            'correct': cor_q,
            'accuracy_pct': acc_pct,
            'difficulty_p': p_val,
            'difficulty_label': diff_lbl,
            'difficulty_badge': diff_badge,
            'discrimination_d': d_val,
            'discrimination_label': disc_lbl,
            'discrimination_badge': disc_badge,
            'point_biserial_r': r_pb,
            'top_wrong': top_wrong or '—',
            'remark': remark_str,
        })

    level_rows = [
        {'name': lv, 'total': v['total'], 'correct': v['correct'], 'accuracy_pct': round((v['correct'] / (v['total'] or 1)) * 100, 1)}
        for lv, v in level_buckets.items()
    ]
    topic_rows = [
        {'name': tp, 'total': v['total'], 'correct': v['correct'], 'accuracy_pct': round((v['correct'] / (v['total'] or 1)) * 100, 1)}
        for tp, v in topic_buckets.items()
    ]
    topic_rows.sort(key=lambda r: r['accuracy_pct'])

    # Auto-drafted Section IV narrative from real psychometric data
    pass_pct = round(((cnt_tot + cnt_kha + cnt_dat) / n_total) * 100.0, 1) if n_total else 0.0
    hard_items = [r for r in item_rows if r['total'] > 0 and r['difficulty_p'] < 0.40]
    neg_disc_items = [r for r in item_rows if r['discrimination_d'] is not None and r['discrimination_d'] < 0]
    weak_topics = [t['name'] for t in topic_rows if t['accuracy_pct'] < 60.0][:3]
    strong_topics = [t['name'] for t in topic_rows if t['accuracy_pct'] >= 75.0][:3]

    strengths_txt = (
        f'Tỉ lệ học sinh đạt từ Trung bình (≥5,0) đạt {pass_pct}% '
        f'(Tốt: {tt22_tiers["tot"]["pct"]}%, Khá: {tt22_tiers["kha"]["pct"]}%).'
        + (f' Học sinh nắm chắc các nội dung: {", ".join(strong_topics)}.' if strong_topics else '')
        if n_total else ''
    )
    weak_parts = []
    if cnt_chuadat > 0:
        weak_parts.append(f'Còn {cnt_chuadat} học sinh ({tt22_tiers["chuadat"]["pct"]}%) ở mức Chưa đạt (<5,0).')
    if hard_items:
        weak_parts.append(f'Các câu tỉ lệ đúng thấp (<40%): {", ".join(r["label"] for r in hard_items[:6])}.')
    if weak_topics:
        weak_parts.append(f'Chủ đề cần củng cố: {", ".join(weak_topics)}.')
    if neg_disc_items:
        weak_parts.append(f'Lưu ý khảo thí: {", ".join(r["label"] for r in neg_disc_items[:4])} có chỉ số phân biệt âm (D<0), cần rà soát lại diễn đạt hoặc phương án nhiễu.')
    weaknesses_txt = ' '.join(weak_parts)

    remedies_txt = (
        'Tổ chức chữa chi tiết các câu có tỉ lệ đúng dưới 40% ngay trên lớp; '
        'phân nhóm ôn tập tăng cường cho học sinh chưa đạt và bổ sung bài tập luyện tập tương tác trên CSOJ LMS.'
        if n_total else ''
    )

    total_enrolled = max(total_enrolled_hint, n_total)
    absent_cnt = max(0, total_enrolled - n_total)

    source_breakdown = {
        'offline': sum(1 for sr in student_rows if sr.get('source') == 'offline'),
        'online': sum(1 for sr in student_rows if sr.get('source') == 'online'),
        'qr': sum(1 for sr in student_rows if sr.get('source') == 'qr'),
    }

    return {
        'source_title': source_title,
        'source_mode': source_mode,
        'batch_source': batch_source,
        'batch_offline_total': batch_offline_total,
        'batch_online_total': batch_online_total,
        'batch_exam_codes': batch_exam_codes,
        'source_breakdown': source_breakdown,
        'subject_name': subject_name,
        'grade_label': grade_label,
        'duration_minutes': duration_minutes,
        'school_name': school_name,
        'department_name': department_name,
        'classes_list': [c['class_name'] for c in class_rows],
        'total_enrolled': total_enrolled,
        'submission_count': n_total,
        'absent_count': absent_cnt,
        'avg_score': mean_sc,
        'median_score': median_sc,
        'std_dev': std_sc,
        'min_score': min_sc,
        'max_score': max_sc,
        'cronbach_alpha': alpha_val,
        'cronbach_label': _classify_cronbach_alpha(alpha_val),
        'pass_pct': pass_pct,
        'class_rows': class_rows,
        'class_totals': {
            'count': n_total,
            'b_0_35': tot_b[0], 'b_35_5': tot_b[1], 'b_5_65': tot_b[2], 'b_65_8': tot_b[3], 'b_8_10': tot_b[4],
            'avg_score': mean_sc if mean_sc is not None else 0.0,
        },
        'class_pcts': {
            'b_0_35': _pct(tot_b[0]), 'b_35_5': _pct(tot_b[1]), 'b_5_65': _pct(tot_b[2]),
            'b_65_8': _pct(tot_b[3]), 'b_8_10': _pct(tot_b[4]),
        },
        'tt22_tiers': tt22_tiers,
        'dist': {'gte8': cnt_tot, 'b65_8': cnt_kha, 'b5_65': cnt_dat, 'lt5': cnt_chuadat},
        'item_rows': item_rows,
        'item_rows_hardest_first': sorted(item_rows, key=lambda r: (r['accuracy_pct'], -r['total'])),
        'level_rows': level_rows,
        'topic_rows': topic_rows,
        'auto_narrative': {
            'strengths': strengths_txt,
            'weaknesses': weaknesses_txt,
            'causes': 'Một số học sinh chưa đọc kỹ yêu cầu câu hỏi vận dụng/đúng-sai nhiều ý và phân bổ thời gian làm bài chưa hợp lý.',
            'remedies': remedies_txt,
            'recommendations': 'Tiếp tục duy trì hệ thống kiểm tra định kì kết hợp phản hồi trực tiếp trên CSOJ LMS.',
        },
    }


# ===========================================================================
# 4. OFFICIAL WORD (.DOCX) EXAM ANALYSIS REPORT GENERATOR (EXACT TEMPLATE)
# ===========================================================================

def export_analysis_report_docx(report, *, meta=None):
    """Export the CTT & TT 22 Exam Analysis Report as an official Ministry-format Word (.docx)
    matching the school report template (Sở GD&ĐT TP. Cần Thơ)."""
    m = meta or {}
    now = timezone.localtime(timezone.now())

    dept_name = (m.get('department_name') or report.get('department_name') or 'SỞ GD&ĐT TP. CẦN THƠ').strip().upper()
    school_name = (m.get('school_name') or report.get('school_name') or 'TRƯỜNG ................................').strip().upper()
    exam_period = (m.get('exam_period') or 'KIỂM TRA GIỮA HỌC KÌ II').strip().upper()
    school_year = (m.get('school_year') or '2026 – 2027').strip()
    subject_str = (m.get('subject_name') or report.get('subject_name') or 'TIN HỌC').strip().upper()
    grade_str = (m.get('grade_label') or report.get('grade_label') or '').strip()
    duration_min = int(m.get('duration_minutes') or report.get('duration_minutes') or 45)
    teacher_name = (m.get('teacher_name') or '.............................................').strip()
    location_name = (m.get('location_name') or 'Cần Thơ').strip()

    classes_str = ', '.join(report.get('classes_list') or []) or '................................'
    total_enrolled = int(m.get('total_enrolled') or report.get('total_enrolled') or report.get('submission_count') or 0)
    tested_cnt = int(report.get('submission_count') or 0)
    absent_cnt = int(m.get('absent_count')) if (m.get('absent_count') not in (None, '')) else max(0, total_enrolled - tested_cnt)

    narr = report.get('auto_narrative') or {}
    s1 = (m.get('strengths') if m.get('strengths') is not None else narr.get('strengths', '')).strip()
    s2 = (m.get('weaknesses') if m.get('weaknesses') is not None else narr.get('weaknesses', '')).strip()
    s3 = (m.get('causes') if m.get('causes') is not None else narr.get('causes', '')).strip()
    s4 = (m.get('remedies') if m.get('remedies') is not None else narr.get('remedies', '')).strip()
    s5 = (m.get('recommendations') if m.get('recommendations') is not None else narr.get('recommendations', '')).strip()

    doc = Document()
    for sec in doc.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.5)
        sec.bottom_margin = Cm(1.6)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.6)
        sec.footer_distance = Cm(0.9)

    normal = doc.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(11.5)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.15

    # --- Official 2-Column Borderless Header ---
    htbl = doc.add_table(rows=1, cols=2)
    _set_table_borders_none(htbl)
    htbl.autofit = False
    htbl.cell(0, 0).width = Cm(7.6)
    htbl.cell(0, 1).width = Cm(9.8)

    pl = htbl.cell(0, 0).paragraphs[0]
    pl.alignment = WD_ALIGN_PARAGRAPH.LEFT
    rl1 = pl.add_run(f'{dept_name}\n')
    rl1.bold = True
    rl1.font.size = Pt(11)
    rl2 = pl.add_run(school_name)
    rl2.bold = True
    rl2.font.size = Pt(11)

    pr = htbl.cell(0, 1).paragraphs[0]
    pr.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rr1 = pr.add_run('BÁO CÁO PHÂN TÍCH KẾT QUẢ\n')
    rr1.bold = True
    rr1.font.size = Pt(11.5)
    rr2 = pr.add_run(f'{exam_period}\n')
    rr2.bold = True
    rr2.font.size = Pt(11.5)
    rr3 = pr.add_run(f'NĂM HỌC {school_year}\n')
    rr3.bold = True
    rr3.font.size = Pt(11)
    subj_line = f'Môn: {subject_str}' + (f' – {grade_str}' if grade_str else '') + '\n'
    rr4 = pr.add_run(subj_line)
    rr4.italic = True
    rr4.font.size = Pt(11)
    rr5 = pr.add_run(f'Thời gian làm bài: {duration_min} phút')
    rr5.italic = True
    rr5.font.size = Pt(11)

    def _add_heading(text):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(3)
        r = p.add_run(text)
        r.bold = True
        r.font.size = Pt(11.5)
        return p

    # --- I. THÔNG TIN CHUNG ---
    _add_heading('I. THÔNG TIN CHUNG')
    p_info1 = doc.add_paragraph()
    p_info1.add_run(f'Giáo viên bộ môn: {teacher_name}        Các lớp: {classes_str}')
    p_info2 = doc.add_paragraph()
    p_info2.add_run(
        f'Tổng số học sinh: {total_enrolled}        Số học sinh dự kiểm tra: {tested_cnt}        Vắng: {absent_cnt}'
    )

    # --- II. THỐNG KÊ KẾT QUẢ ĐIỂM SỐ ---
    _add_heading('II. THỐNG KÊ KẾT QUẢ ĐIỂM SỐ')

    # Table 1: Per-class score bands (EXACT template columns!)
    c_headers = ['Lớp', 'Số bài', '0 – dưới 3,5', '3,5 – dưới 5', '5 – dưới 6,5', '6,5 – dưới 8', '8 – 10', 'Điểm TB']
    c_rows = report.get('class_rows') or []
    t1 = doc.add_table(rows=len(c_rows) + 3, cols=8)
    _set_table_borders_grid(t1, color='475569', sz='4')
    t1.alignment = WD_TABLE_ALIGNMENT.CENTER
    t1_widths = [Cm(2.5), Cm(1.6), Cm(2.2), Cm(2.2), Cm(2.2), Cm(2.2), Cm(2.0), Cm(2.3)]

    def _fill_row(tbl, r_i, values, *, bold=False, fill_hex=None, alignments=None):
        for ci, val in enumerate(values):
            cell = tbl.cell(r_i, ci)
            if ci < len(t1_widths) and tbl is t1:
                cell.width = t1_widths[ci]
            _set_cell_margins(cell, top=40, bottom=40, left=45, right=45)
            if fill_hex:
                _set_cell_shading(cell, fill_hex)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.alignment = alignments[ci] if (alignments and ci < len(alignments)) else WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(str(val))
            r.bold = bold
            r.font.name = 'Times New Roman'
            r.font.size = Pt(10.5)

    _fill_row(t1, 0, c_headers, bold=True, fill_hex='D9E2F3')
    for idx, cr in enumerate(c_rows, start=1):
        _fill_row(t1, idx, [
            cr['class_name'], cr['count'], cr['b_0_35'], cr['b_35_5'],
            cr['b_5_65'], cr['b_65_8'], cr['b_8_10'], f"{cr['avg_score']:.2f}".replace('.', ','),
        ])
    ctot = report.get('class_totals') or {}
    cpct = report.get('class_pcts') or {}
    _fill_row(t1, len(c_rows) + 1, [
        'Cộng', ctot.get('count', 0), ctot.get('b_0_35', 0), ctot.get('b_35_5', 0),
        ctot.get('b_5_65', 0), ctot.get('b_65_8', 0), ctot.get('b_8_10', 0),
        f"{ctot.get('avg_score', 0):.2f}".replace('.', ','),
    ], bold=True, fill_hex='E2E8F0')
    _fill_row(t1, len(c_rows) + 2, [
        'Tỉ lệ %', '100%' if tested_cnt else '0%',
        f"{cpct.get('b_0_35', 0)}%", f"{cpct.get('b_35_5', 0)}%", f"{cpct.get('b_5_65', 0)}%",
        f"{cpct.get('b_65_8', 0)}%", f"{cpct.get('b_8_10', 0)}%", '—',
    ], bold=True, fill_hex='F1F5F9')

    p_tt = doc.add_paragraph()
    p_tt.paragraph_format.space_before = Pt(5)
    p_tt.paragraph_format.space_after = Pt(4)
    rtt = p_tt.add_run('Xếp loại theo mức kết quả: Tốt (từ 8,0 trở lên); Khá (từ 6,5 đến dưới 8,0); Đạt (từ 5,0 đến dưới 6,5); Chưa đạt (dưới 5,0).')
    rtt.italic = True
    rtt.font.size = Pt(10.5)

    # Table 2: TT 22 Performance Tiers (EXACT template!)
    tiers = report.get('tt22_tiers') or {}
    t2 = doc.add_table(rows=3, cols=5)
    _set_table_borders_grid(t2, color='475569', sz='4')
    t2.alignment = WD_TABLE_ALIGNMENT.CENTER
    _fill_row(t2, 0, ['', 'Tốt', 'Khá', 'Đạt', 'Chưa đạt'], bold=True, fill_hex='D9E2F3')
    _fill_row(t2, 1, [
        'Số học sinh',
        tiers.get('tot', {}).get('count', 0),
        tiers.get('kha', {}).get('count', 0),
        tiers.get('dat', {}).get('count', 0),
        tiers.get('chuadat', {}).get('count', 0),
    ], bold=False)
    t2.cell(1, 0).paragraphs[0].runs[0].bold = True
    _fill_row(t2, 2, [
        'Tỉ lệ %',
        f"{tiers.get('tot', {}).get('pct', 0)}%",
        f"{tiers.get('kha', {}).get('pct', 0)}%",
        f"{tiers.get('dat', {}).get('pct', 0)}%",
        f"{tiers.get('chuadat', {}).get('pct', 0)}%",
    ], bold=False)
    t2.cell(2, 0).paragraphs[0].runs[0].bold = True

    # Compact CTT Psychometric Summary Line
    alpha_str = f"{report['cronbach_alpha']:.3f}" if report.get('cronbach_alpha') is not None else '—'
    p_ctt = doc.add_paragraph()
    p_ctt.paragraph_format.space_before = Pt(5)
    p_ctt.paragraph_format.space_after = Pt(3)
    rc1 = p_ctt.add_run('Chỉ số khảo thí toàn đề (CTT): ')
    rc1.bold = True
    rc1.font.size = Pt(10.5)
    rc2 = p_ctt.add_run(
        f"Điểm TB = {report.get('avg_score') if report.get('avg_score') is not None else '—'} | "
        f"Trung vị = {report.get('median_score') if report.get('median_score') is not None else '—'} | "
        f"Độ lệch chuẩn (SD) = {report.get('std_dev') if report.get('std_dev') is not None else '—'} | "
        f"Min–Max = {report.get('min_score') if report.get('min_score') is not None else '—'}–{report.get('max_score') if report.get('max_score') is not None else '—'} | "
        f"Độ tin cậy Cronbach's Alpha (α) = {alpha_str} ({report.get('cronbach_label', '')})."
    )
    rc2.font.size = Pt(10.5)

    # --- III. PHÂN TÍCH KẾT QUẢ THEO TỪNG CÂU HỎI ---
    _add_heading('III. PHÂN TÍCH KẾT QUẢ THEO TỪNG CÂU HỎI')
    p_i3 = doc.add_paragraph()
    ri3 = p_i3.add_run('(Ánh xạ thống nhất theo Đề gốc — Độ khó P = tỉ lệ đúng; Độ phân biệt D theo nhóm 27% trên/dưới; r = tương quan câu–tổng điểm)')
    ri3.italic = True
    ri3.font.size = Pt(10)

    items = report.get('item_rows') or []
    t3 = doc.add_table(rows=max(1, len(items)) + 1, cols=7)
    _set_table_borders_grid(t3, color='475569', sz='4')
    t3.alignment = WD_TABLE_ALIGNMENT.CENTER
    t3_widths = [Cm(1.3), Cm(5.3), Cm(1.4), Cm(1.6), Cm(1.9), Cm(2.0), Cm(3.7)]
    t3_hdrs = ['Câu', 'Nội dung', 'Mức độ', 'Số HS đúng', 'Tỉ lệ % (P)', 'Phân biệt (D/r)', 'Nhận xét']

    for ci, h in enumerate(t3_hdrs):
        c = t3.cell(0, ci)
        c.width = t3_widths[ci]
        _set_cell_shading(c, 'D9E2F3')
        _set_cell_margins(c, top=40, bottom=40, left=40, right=40)
        p = c.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(h)
        r.bold = True
        r.font.size = Pt(10)

    for idx, it in enumerate(items, start=1):
        d_txt = f"{it['discrimination_d']:.2f}" if it['discrimination_d'] is not None else '—'
        r_txt = f"{it['point_biserial_r']:.2f}" if it['point_biserial_r'] is not None else '—'
        vals = [
            it['master_index'],
            it['stem'],
            it['cognitive_level'],
            f"{it['correct']}/{it['total']}",
            f"{it['accuracy_pct']}% ({it['difficulty_p']:.2f})",
            f"D={d_txt}\nr={r_txt}",
            it['remark'],
        ]
        warn_bg = 'FEF2F2' if (it['difficulty_p'] < 0.30 or (it['discrimination_d'] is not None and it['discrimination_d'] < 0)) else None
        for ci, val in enumerate(vals):
            c = t3.cell(idx, ci)
            c.width = t3_widths[ci]
            if warn_bg:
                _set_cell_shading(c, warn_bg)
            _set_cell_margins(c, top=32, bottom=32, left=40, right=40)
            p = c.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT if ci in (1, 6) else WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(str(val))
            r.font.size = Pt(9.8)

    # --- IV. NGUYÊN NHÂN, BIỆN PHÁP VÀ KẾT LUẬN ---
    _add_heading('IV. NGUYÊN NHÂN, BIỆN PHÁP VÀ KẾT LUẬN')
    for lbl, body_txt in (
        ('1. Ưu điểm: ', s1 or '......................................................................................'),
        ('2. Hạn chế, sai sót phổ biến của học sinh: ', s2 or '....................................................................'),
        ('3. Nguyên nhân: ', s3 or '....................................................................................'),
        ('4. Biện pháp khắc phục, điều chỉnh dạy học: ', s4 or '................................................................'),
        ('5. Kiến nghị, đề xuất (nếu có): ', s5 or '.......................................................................'),
    ):
        pn = doc.add_paragraph()
        pn.paragraph_format.space_before = Pt(2)
        pn.paragraph_format.space_after = Pt(2)
        pn.add_run(lbl).bold = True
        pn.add_run(body_txt)

    # --- Date & 2-Column Signature Block ---
    p_date = doc.add_paragraph()
    p_date.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_date.paragraph_format.space_before = Pt(10)
    p_date.paragraph_format.space_after = Pt(4)
    rd = p_date.add_run(f'{location_name}, ngày {now.day:02d} tháng {now.month:02d} năm {now.year}')
    rd.italic = True

    stbl = doc.add_table(rows=1, cols=2)
    _set_table_borders_none(stbl)
    stbl.autofit = False
    stbl.cell(0, 0).width = Cm(8.6)
    stbl.cell(0, 1).width = Cm(8.6)
    for ci, role_title in enumerate(('Tổ trưởng chuyên môn', 'Giáo viên bộ môn')):
        ps = stbl.cell(0, ci).paragraphs[0]
        ps.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_role = ps.add_run(f'{role_title}\n')
        r_role.bold = True
        r_sig = ps.add_run('(Ký, ghi rõ họ tên)')
        r_sig.italic = True
        r_sig.font.size = Pt(10.5)

    # --- Footer matching template: `Phân tích kết quả Môn Khối – Kỳ KT – Trang 1/2` ---
    short_footer_lbl = f'Phân tích kết quả {subject_str.title()}' + (f' {grade_str}' if grade_str else '') + f' – {exam_period.title()} – Trang '
    for sec in doc.sections:
        sec.footer.is_linked_to_previous = False
        fp = sec.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        rf1 = fp.add_run(short_footer_lbl)
        rf1.font.name = 'Times New Roman'
        rf1.font.size = Pt(9.5)
        _add_word_field(fp, 'PAGE')
        rf2 = fp.add_run('/')
        rf2.font.name = 'Times New Roman'
        rf2.font.size = Pt(9.5)
        _add_word_field(fp, 'NUMPAGES')
    _enable_word_auto_update_fields(doc)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
