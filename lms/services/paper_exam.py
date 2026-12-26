"""Paper Exam Generator: shuffle CT 2018 Quiz into N fixed exam codes (default 4 chars, customizable 2..8 chars)
and export official Ministry-style Word (.docx OMML) or PDF + consolidated Answer Key.

Features:
  - Deterministic PRNG seeded by `(quiz.id, exam_code)` matching `build_quiz_attempt_snapshot(quiz, exam_code=...)`
    so Online LMS and Printed Word/PDF exam codes match 1-to-1!
  - Dynamic Roman section numbering (`PHẦN I`, `PHẦN II`, `PHẦN III`, `PHẦN IV`...) with official CT 2018 instructions.
  - Smart automatic row-packing (`_choose_mcq_layout_cols`): packs short MCQ choices into 4 columns (1 row) or
    2 columns (2 rows) in borderless equal-width tables (plus compact 2-column True/False & compact Short Answer).
  - Primary Word (.docx) pipeline: `pandoc --sandbox` -> native ISO/IEC 29500 Word Equations (`<m:oMath>`).
  - Primary PDF (.pdf) pipeline: native OMML `.docx` -> isolated LibreOffice headless vector PDF.
  - Automatic Fallback pipeline: `python-docx` + `ReportLab` Unicode math & Markdown so exports NEVER fail.
"""

import copy
from decimal import Decimal
import io
import random
import re
from xml.sax.saxutils import escape as xml_escape

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from lms.models.quiz import COMPOSITE_QUESTION_TYPES
from lms.services.data_exchange.exporters import _ensure_vietnamese_pdf_fonts
from lms.services.math_export import (
    convert_docx_bytes_to_pdf_bytes,
    latex_to_readable_unicode,
    markdown_to_reportlab_markup,
    normalize_math_for_pandoc,
    pandoc_markdown_to_docx_bytes,
)
from lms.services.scoring import (
    QUIZ_SECTION_SPECS,
    _ROMAN_NUMERALS,
    _relabel_mcq_choices,
    normalize_composite_payload,
    resolve_exam_codes,
)

SECTION_META = [(code, f'{title}') for code, title, _ in QUIZ_SECTION_SPECS]

_PAGE_BREAK_MARKER = 'CSOJLMSPAGEBREAKMARKER'
_PAPER_OMIT_ITEM_POINTS_TYPES = {'mcq', 'true_false', 'short_answer'}
_SECTION_INSTRUCTIONS = {
    'mcq': 'Thí sinh trả lời từ câu 1 đến câu {n}. Mỗi câu hỏi thí sinh chỉ chọn một phương án.',
    'true_false': 'Thí sinh trả lời từ câu 1 đến câu {n}. Trong mỗi ý a), b), c), d) ở mỗi câu, thí sinh chọn đúng hoặc sai.',
    'short_answer': 'Thí sinh trả lời từ câu 1 đến câu {n}.',
    'reading_passage': 'Đọc kỹ ngữ liệu và trả lời các câu hỏi kèm theo.',
    'cluster': 'Dựa vào dữ kiện chung để trả lời các câu hỏi kèm theo.',
    'essay': 'Thí sinh trình bày lời giải chi tiết vào giấy thi.',
}


def _fmt_points(val):
    """Format Decimal/numeric points cleanly without trailing zeros (e.g., 6.00 -> '6', 0.25 -> '0.25')."""
    try:
        d = Decimal(str(val))
    except Exception:
        return str(val or '0')
    s = format(d, 'f')
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s or '0'


def _paper_section_title(sec_data):
    """Return section heading with computed total/per-question points (also backfills saved legacy batches)."""
    title = sec_data.get('title') or ''
    if 'điểm' in title:
        return title
    qs = sec_data.get('questions') or []
    if not qs:
        return title
    pts_list = [Decimal(str(q.get('points') or 0)) for q in qs]
    total = sum(pts_list, Decimal('0'))
    if total <= 0:
        return title
    uniq = set(pts_list)
    if len(uniq) == 1 and len(qs) > 1:
        return f'{title} ({_fmt_points(total)} điểm — {len(qs)} câu × {_fmt_points(next(iter(uniq)))} điểm)'
    if len(uniq) == 1:
        return f'{title} ({_fmt_points(total)} điểm)'
    return f'{title} ({_fmt_points(total)} điểm — {len(qs)} câu)'


def _paper_question_label(q):
    """Build printed question label: omit per-question points for CT 2018 objective types (I/II/III)."""
    qtype = q.get('question_type', '')
    show_pts = q.get('show_points', qtype not in _PAPER_OMIT_ITEM_POINTS_TYPES)
    if show_pts and q.get('points') not in (None, ''):
        return f'Câu {q["index"]} ({_fmt_points(q["points"])}đ)'
    return f'Câu {q["index"]}'


def _visual_choice_len(text):
    """Estimate compact visual character width of a choice/statement (discounting raw LaTeX command boilerplate)."""
    s = str(text or '').strip()
    if not s:
        return 0
    s = re.sub(r'\\(?:frac|sqrt|text|mathrm|mathbf|left|right|cdot|times|div|leq|geq|neq|approx|infty|pi|alpha|beta|Delta)\b', 'xx', s)
    s = re.sub(r'[$~{}\\]+', '', s)
    s = re.sub(r'\*\*|__|`|~~', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return len(s)


def _has_block_content(text):
    s = str(text or '')
    return ('\n' in s) or ('$$' in s) or ('```' in s) or ('|' in s) or ('\\begin{' in s)


def _choose_mcq_layout_cols(choices, compact=True):
    """Decide whether MCQ choices pack into 4 columns (1 row), 2 columns (2 rows), or 1 column (4 rows)."""
    if not compact or not choices:
        return 1
    if any(_has_block_content(c.get('text', '')) for c in choices):
        return 1
    max_len = max((_visual_choice_len(c.get('text', '')) for c in choices), default=999)
    if len(choices) <= 4 and max_len <= 18:
        return 4
    if max_len <= 42:
        return 2
    return 1


def _choose_tf_layout_cols(statements, compact=True):
    """Pack ultra-short True/False statements into 2 columns when clearly concise."""
    if not compact or not statements:
        return 1
    if any(_has_block_content(st.get('text', '')) for st in statements):
        return 1
    max_len = max((_visual_choice_len(st.get('text', '')) for st in statements), default=999)
    return 2 if max_len <= 32 else 1


def generate_shuffled_exam_variants(
    quiz,
    *,
    num_variants=4,
    start_code='1001',
    code_length=None,
    custom_codes='',
    shuffle_questions=True,
    shuffle_choices=True,
):
    """Build shuffled CT 2018 exam variants with customizable exam code length (default 4 chars, e.g. 1001..1004).

    Uses the EXACT same deterministic RNG seed `csoj_quiz:{quiz.id}:code:{exam_code}` as
    `build_quiz_attempt_snapshot(quiz, exam_code=...)` so Online & Word/PDF exam codes match 1-to-1.
    """
    if code_length is None:
        raw_s = str(start_code or '').strip()
        inferred_len = len(raw_s) if raw_s else 4
        eff_code_len = max(2, min(8, inferred_len))
    else:
        eff_code_len = max(2, min(8, int(code_length or 4)))

    exam_codes = resolve_exam_codes(
        num_variants=num_variants,
        start_code=start_code,
        code_length=eff_code_len,
        custom_codes=custom_codes,
    )

    qqs = list(quiz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id'))
    master_index_map = {qq.question_id: m_i for m_i, qq in enumerate(qqs, start=1)}
    grouped = {code: [] for code, _, _ in QUIZ_SECTION_SPECS}
    for qq in qqs:
        qtype = qq.question.question_type
        if qtype in grouped:
            grouped[qtype].append(qq)

    variants = []
    for exam_code in exam_codes:
        rng = random.Random(f'csoj_quiz:{quiz.id}:code:{exam_code}')
        sections = []
        answer_key = []
        sec_pos = 0
        total_q_count = 0

        for qtype, sec_base_title, _sec_sub in QUIZ_SECTION_SPECS:
            items = list(grouped[qtype])
            if not items:
                continue
            if shuffle_questions and len(items) > 1:
                rng.shuffle(items)

            roman = _ROMAN_NUMERALS[sec_pos] if sec_pos < len(_ROMAN_NUMERALS) else str(sec_pos + 1)
            sec_pos += 1
            sec_q_count = len(items)
            item_pts = [Decimal(str(qq.points or 0)) for qq in items]
            sec_total_pts = sum(item_pts, Decimal('0'))
            unique_pts = set(item_pts)
            is_uniform_pts = (len(unique_pts) == 1 and sec_q_count > 0)
            per_q_pts = next(iter(unique_pts)) if is_uniform_pts else None

            if sec_total_pts > 0:
                if is_uniform_pts and sec_q_count > 1:
                    sec_title = (
                        f'PHẦN {roman}. {sec_base_title} '
                        f'({_fmt_points(sec_total_pts)} điểm — {sec_q_count} câu × {_fmt_points(per_q_pts)} điểm)'
                    )
                elif is_uniform_pts:
                    sec_title = f'PHẦN {roman}. {sec_base_title} ({_fmt_points(sec_total_pts)} điểm)'
                else:
                    sec_title = f'PHẦN {roman}. {sec_base_title} ({_fmt_points(sec_total_pts)} điểm — {sec_q_count} câu)'
            else:
                sec_title = f'PHẦN {roman}. {sec_base_title}'

            sec_instr = _SECTION_INSTRUCTIONS.get(qtype, '').format(n=sec_q_count)
            omit_item_pts = qtype in _PAPER_OMIT_ITEM_POINTS_TYPES

            rendered_qs = []
            for local_i, qq in enumerate(items, start=1):
                total_q_count += 1
                q = qq.question
                payload = dict(q.payload or {})
                m_idx = master_index_map.get(q.id, total_q_count)
                q_entry = {
                    'index': local_i,
                    'global_index': total_q_count,
                    'master_index': m_idx,
                    'question_id': q.id,
                    'question_type': qtype,
                    'stem': q.stem,
                    'points': str(qq.points),
                    'show_points': not omit_item_pts,
                    'cognitive_level': q.cognitive_level,
                    'topic_name': q.topic.name if q.topic_id else '',
                }

                if qtype == 'mcq':
                    relabeled, new_correct = _relabel_mcq_choices(
                        payload.get('choices') or [],
                        payload.get('correct', ''),
                        do_shuffle=bool(shuffle_choices),
                        rng=rng,
                    )
                    q_entry['choices'] = [
                        {'key': c['key'], 'orig_key': c.get('orig_key', c['key']), 'text': c['text']}
                        for c in relabeled
                    ]
                    q_entry['correct'] = new_correct
                    q_entry['answer_display'] = new_correct
                    answer_key.append({
                        'global_num': total_q_count,
                        'question_id': q.id,
                        'master_index': m_idx,
                        'question_type': qtype,
                        'section': roman,
                        'num': local_i,
                        'answer': new_correct or '-',
                    })

                elif qtype == 'true_false':
                    stmts = list(payload.get('statements') or [])
                    new_stmts = []
                    ans_parts = []
                    for st in stmts:
                        sk = str(st.get('key', '')).lower()
                        is_t = bool(st.get('is_true', False))
                        st_item = {'key': sk, 'text': str(st.get('text', '')), 'is_true': is_t}
                        if st.get('points') is not None:
                            st_item['points'] = str(st.get('points'))
                        new_stmts.append(st_item)
                        ans_parts.append(f'{sk}:{"Đ" if is_t else "S"}')
                    q_entry['statements'] = new_stmts
                    ans_str = ' '.join(ans_parts)
                    q_entry['answer_display'] = ans_str
                    answer_key.append({
                        'global_num': total_q_count,
                        'question_id': q.id,
                        'master_index': m_idx,
                        'question_type': qtype,
                        'section': roman,
                        'num': local_i,
                        'answer': ans_str,
                    })

                elif qtype == 'short_answer':
                    acc = [str(a) for a in (payload.get('accepted_answers') or [])]
                    ans_str = ' / '.join(acc) or '-'
                    q_entry['accepted_answers'] = acc
                    q_entry['numeric_tolerance'] = payload.get('numeric_tolerance')
                    q_entry['case_sensitive'] = bool(payload.get('case_sensitive', False))
                    q_entry['answer_display'] = ans_str
                    answer_key.append({
                        'global_num': total_q_count,
                        'question_id': q.id,
                        'master_index': m_idx,
                        'question_type': qtype,
                        'section': roman,
                        'num': local_i,
                        'answer': ans_str,
                    })

                elif qtype == 'essay':
                    guide = str(payload.get('model_answer') or payload.get('grading_guide') or 'Chấm theo biểu điểm')
                    q_entry['model_answer'] = str(payload.get('model_answer') or '')
                    q_entry['grading_guide'] = str(payload.get('grading_guide') or '')
                    q_entry['allow_attachment'] = bool(payload.get('allow_attachment', True))
                    q_entry['answer_display'] = guide[:120]
                    answer_key.append({
                        'global_num': total_q_count,
                        'question_id': q.id,
                        'master_index': m_idx,
                        'question_type': qtype,
                        'section': roman,
                        'num': local_i,
                        'answer': guide[:80],
                    })

                elif qtype in COMPOSITE_QUESTION_TYPES:
                    norm = normalize_composite_payload(payload)
                    sub_list = list(norm.get('sub_questions') or [])
                    if norm.get('shuffle_sub_questions') and len(sub_list) > 1:
                        rng.shuffle(sub_list)
                    do_shuf_ch = bool(shuffle_choices and norm.get('shuffle_sub_choices', True))
                    rendered_subs = []
                    for s_idx, sq in enumerate(sub_list, start=1):
                        sqt = sq['question_type']
                        sq_entry = {
                            'id': sq.get('id') or f'sq{s_idx}',
                            'sub_index': s_idx,
                            'question_type': sqt,
                            'stem': sq['stem'],
                            'points': sq['points'],
                            'explanation': sq.get('explanation', ''),
                        }
                        if sqt == 'mcq':
                            rel_sub, new_corr = _relabel_mcq_choices(
                                sq.get('choices') or [],
                                sq.get('correct', ''),
                                do_shuffle=do_shuf_ch,
                                rng=rng,
                            )
                            sq_entry['choices'] = [
                                {'key': c['key'], 'orig_key': c.get('orig_key', c['key']), 'text': c['text']}
                                for c in rel_sub
                            ]
                            sq_entry['correct'] = new_corr
                            sq_entry['answer_display'] = new_corr or '-'
                        elif sqt == 'true_false':
                            new_st, parts = [], []
                            for st in (sq.get('statements') or []):
                                sk = str(st.get('key', '')).lower()
                                is_t = bool(st.get('is_true', False))
                                new_st.append({'key': sk, 'text': str(st.get('text', '')), 'is_true': is_t})
                                parts.append(f'{sk}:{"Đ" if is_t else "S"}')
                            sq_entry['statements'] = new_st
                            sq_entry['answer_display'] = ' '.join(parts)
                        elif sqt == 'short_answer':
                            acc_sub = [str(a) for a in (sq.get('accepted_answers') or [])]
                            sq_entry['accepted_answers'] = acc_sub
                            sq_entry['numeric_tolerance'] = sq.get('numeric_tolerance')
                            sq_entry['case_sensitive'] = bool(sq.get('case_sensitive', False))
                            sq_entry['answer_display'] = ' / '.join(acc_sub) or '-'
                        else:
                            sq_entry['model_answer'] = str(sq.get('model_answer') or '')
                            sq_entry['grading_guide'] = str(sq.get('grading_guide') or '')
                            sq_entry['allow_attachment'] = bool(sq.get('allow_attachment', False))
                            sq_entry['answer_display'] = str(sq.get('model_answer') or 'Tự luận')[:60]
                        rendered_subs.append(sq_entry)
                        answer_key.append({
                            'section': roman,
                            'num': f'{local_i}.{s_idx}',
                            'answer': sq_entry['answer_display'],
                        })
                    q_entry['passage_title'] = norm.get('passage_title', '')
                    q_entry['shuffle_sub_questions'] = bool(norm.get('shuffle_sub_questions', False))
                    q_entry['shuffle_sub_choices'] = bool(norm.get('shuffle_sub_choices', True))
                    q_entry['sub_questions'] = rendered_subs

                rendered_qs.append(q_entry)

            sections.append({
                'type': qtype,
                'roman': roman,
                'title': sec_title,
                'instruction': sec_instr,
                'question_count': sec_q_count,
                'total_points': _fmt_points(sec_total_pts),
                'per_question_points': _fmt_points(per_q_pts) if is_uniform_pts else '',
                'uniform_points': is_uniform_pts,
                'omit_item_points': omit_item_pts,
                'questions': rendered_qs,
            })

        variants.append({
            'exam_code': exam_code,
            'sections': sections,
            'answer_key': answer_key,
            'total_questions': total_q_count,
            'total_points': str(quiz.total_points()),
        })
    return variants


# ===========================================================================
# SHARED DOCX XML TABLE HELPERS (BORDERLESS LAYOUT TABLES + BOXED EXAM CODE)
# ===========================================================================

def _set_table_borders_none(table):
    """Remove all borders on a python-docx table (for clean Ministry header & packed MCQ choice columns)."""
    tblPr = table._tbl.tblPr
    if tblPr is None:
        tblPr = OxmlElement('w:tblPr')
        table._tbl.insert(0, tblPr)
    for old in tblPr.findall(qn('w:tblBorders')):
        tblPr.remove(old)
    borders = OxmlElement('w:tblBorders')
    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        el = OxmlElement(f'w:{edge}')
        el.set(qn('w:val'), 'none')
        el.set(qn('w:sz'), '0')
        el.set(qn('w:space'), '0')
        el.set(qn('w:color'), 'auto')
        borders.append(el)
    tblPr.append(borders)


def _set_table_borders_grid(table, color='94A3B8', sz='4'):
    """Apply crisp thin grid borders (used strictly for Answer Key & data tables)."""
    tblPr = table._tbl.tblPr
    if tblPr is None:
        tblPr = OxmlElement('w:tblPr')
        table._tbl.insert(0, tblPr)
    for old in tblPr.findall(qn('w:tblBorders')):
        tblPr.remove(old)
    borders = OxmlElement('w:tblBorders')
    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        el = OxmlElement(f'w:{edge}')
        el.set(qn('w:val'), 'single')
        el.set(qn('w:sz'), sz)
        el.set(qn('w:space'), '0')
        el.set(qn('w:color'), color)
        borders.append(el)
    tblPr.append(borders)


def _set_cell_margins(cell, top=28, bottom=28, left=60, right=60):
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn('w:tcMar')):
        tcPr.remove(old)
    tcMar = OxmlElement('w:tcMar')
    for edge, val in (('top', top), ('bottom', bottom), ('left', left), ('right', right)):
        el = OxmlElement(f'w:{edge}')
        el.set(qn('w:w'), str(val))
        el.set(qn('w:type'), 'dxa')
        tcMar.append(el)
    tcPr.append(tcMar)


def _set_cell_shading(cell, fill_hex='E2E8F0'):
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn('w:shd')):
        tcPr.remove(old)
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:color'), 'auto')
    shd.set(qn('w:fill'), fill_hex)
    tcPr.append(shd)


def _set_cell_box_border(cell, color='1E293B', sz='8'):
    """Draw a clean official box around a specific cell (e.g., Mã đề thi)."""
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn('w:tcBorders')):
        tcPr.remove(old)
    borders = OxmlElement('w:tcBorders')
    for edge in ('top', 'left', 'bottom', 'right'):
        el = OxmlElement(f'w:{edge}')
        el.set(qn('w:val'), 'single')
        el.set(qn('w:sz'), sz)
        el.set(qn('w:space'), '0')
        el.set(qn('w:color'), color)
        borders.append(el)
    tcPr.append(borders)


def _set_equal_col_widths(table, total_cm=17.2):
    """Distribute equal column widths across a table so 4-col or 2-col choices align cleanly."""
    if not table.rows:
        return
    ncols = len(table.rows[0].cells)
    if ncols <= 0:
        return
    col_w = Cm(total_cm / ncols)
    table.autofit = False
    for row in table.rows:
        for cell in row.cells:
            cell.width = col_w
            _set_cell_margins(cell, top=22, bottom=22, left=45, right=45)
            for p in cell.paragraphs:
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(1)


def _add_word_field(paragraph, instr):
    """Insert an OOXML complex field (`PAGE`, `PAGEREF ...`) evaluated natively by Word & LibreOffice."""
    run = paragraph.add_run()
    run.font.name = 'Times New Roman'
    run.font.size = Pt(10)
    fld1 = OxmlElement('w:fldChar')
    fld1.set(qn('w:fldCharType'), 'begin')
    it = OxmlElement('w:instrText')
    it.set(qn('xml:space'), 'preserve')
    it.text = f' {instr} '
    fld2 = OxmlElement('w:fldChar')
    fld2.set(qn('w:fldCharType'), 'separate')
    fld3 = OxmlElement('w:fldChar')
    fld3.set(qn('w:fldCharType'), 'end')
    run._r.extend([fld1, it, fld2, fld3])


def _add_word_bookmark(paragraph, bm_id, bm_name):
    """Attach an invisible bookmark at the end of a section so `PAGEREF` computes exact per-section page count."""
    s = OxmlElement('w:bookmarkStart')
    s.set(qn('w:id'), str(bm_id))
    s.set(qn('w:name'), bm_name)
    e = OxmlElement('w:bookmarkEnd')
    e.set(qn('w:id'), str(bm_id))
    paragraph._p.append(s)
    paragraph._p.append(e)


def _enable_word_auto_update_fields(doc):
    """Tell Microsoft Word to auto-refresh `PAGE`/`PAGEREF` fields immediately on open."""
    try:
        settings_el = doc.settings.element
        if settings_el.find(qn('w:updateFields')) is None:
            uf = OxmlElement('w:updateFields')
            uf.set(qn('w:val'), 'true')
            settings_el.append(uf)
    except Exception:
        pass


def _apply_exam_section_footer(section, *, label, bm_name):
    """Configure a crisp official right-aligned footer: `Trang X/Y - Mã đề 1201` with hairline top border."""
    section.footer.is_linked_to_previous = False
    section.footer_distance = Cm(0.9)
    for old_pg in section._sectPr.findall(qn('w:pgNumType')):
        section._sectPr.remove(old_pg)
    pg_num = OxmlElement('w:pgNumType')
    pg_num.set(qn('w:start'), '1')
    section._sectPr.append(pg_num)

    fp = section.footer.paragraphs[0]
    fp.text = ''
    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fp.paragraph_format.space_before = Pt(3)
    fp.paragraph_format.space_after = Pt(0)

    # Subtle hairline top border on footer
    pPr = fp._p.get_or_add_pPr()
    for old_bdr in pPr.findall(qn('w:pBdr')):
        pPr.remove(old_bdr)
    pBdr = OxmlElement('w:pBdr')
    top_el = OxmlElement('w:top')
    top_el.set(qn('w:val'), 'single')
    top_el.set(qn('w:sz'), '4')
    top_el.set(qn('w:space'), '4')
    top_el.set(qn('w:color'), '94A3B8')
    pBdr.append(top_el)
    pPr.append(pBdr)

    r_pre = fp.add_run('Trang ')
    r_pre.font.name = 'Times New Roman'
    r_pre.font.size = Pt(10)
    r_pre.italic = True
    _add_word_field(fp, 'PAGE')
    r_sl = fp.add_run('/')
    r_sl.font.name = 'Times New Roman'
    r_sl.font.size = Pt(10)
    r_sl.italic = True
    _add_word_field(fp, f'PAGEREF {bm_name}')
    r_post = fp.add_run(f' - {label}')
    r_post.font.name = 'Times New Roman'
    r_post.font.size = Pt(10)
    r_post.italic = True
    r_post.bold = True


# ===========================================================================
# PANDOC + OMML WORD PIPELINE (PRIMARY — NATIVE WORD EQUATIONS <m:oMath>)
# ===========================================================================

def _md_inline_safe(text):
    """Normalize inline Markdown+LaTeX for single-paragraph Pandoc blocks (choices, statements, table cells)."""
    return normalize_math_for_pandoc(text).strip()


def _md_table_cell(text):
    """Escape pipe characters for Pandoc pipe table cells while preserving normalized math."""
    return normalize_math_for_pandoc(text).replace('|', r'\|').replace('\n', ' ').strip()


def _append_packed_pandoc_choices(lines, choices, *, compact=True):
    """Append MCQ choices as 4-column (1 row), 2-column (2 rows), or 1-column list in Pandoc Markdown."""
    cols = _choose_mcq_layout_cols(choices, compact=compact)
    if cols in (4, 2):
        # Empty header row is cleanly stripped by `_postprocess_pandoc_docx()` so body cells keep normal weight
        # and native `<m:oMath>` equations stay 100% intact inside borderless equal-width columns!
        lines.append('| ' + ' | '.join([' '] * cols) + ' |')
        lines.append('|' + '|'.join([':---'] * cols) + '|')
        for start in range(0, len(choices), cols):
            chunk = choices[start:start + cols]
            cells = [f'**{ch["key"]}.** {_md_table_cell(ch["text"])}' for ch in chunk]
            while len(cells) < cols:
                cells.append('')
            lines.append('| ' + ' | '.join(cells) + ' |')
        lines.append('')
    else:
        for ch in choices:
            lines.append(f'**{ch["key"]}.** {_md_inline_safe(ch["text"])}  ')
        lines.append('')


def _append_packed_pandoc_statements(lines, statements, *, compact=True):
    """Append True/False statements packed into 2 columns when ultra-short, or 1 per line."""
    cols = _choose_tf_layout_cols(statements, compact=compact)
    if cols == 2:
        lines.append('|   |   |')
        lines.append('|:---|:---|')
        for start in range(0, len(statements), 2):
            chunk = statements[start:start + 2]
            cells = [f'**{st["key"]})** {_md_table_cell(st["text"])}' for st in chunk]
            while len(cells) < 2:
                cells.append('')
            lines.append('| ' + ' | '.join(cells) + ' |')
        lines.append('')
    else:
        for st in statements:
            lines.append(f'**{st["key"]})** {_md_inline_safe(st["text"])}  ')
        lines.append('')


def _build_reference_docx_bytes():
    """Create an in-memory A4 reference .docx with standard Vietnamese Ministry exam margins & Times New Roman 12pt."""
    ref = Document()
    for sec in ref.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.6)
        sec.bottom_margin = Cm(1.6)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)
    normal = ref.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(12)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.15
    buf = io.BytesIO()
    ref.save(buf)
    return buf.getvalue()


def _build_exam_pandoc_markdown(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    compact_choices=True,
):
    """Assemble official Ministry-style Pandoc Markdown for all shuffled variants + consolidated Answer Key table."""
    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'
    lines = []

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            lines.append(_PAGE_BREAK_MARKER)
            lines.append('')

        # Official Ministry 2-column Exam Header (post-processed into borderless header + boxed Mã đề)
        lines.append('|   |   |')
        lines.append('|:---:|:---:|')
        lines.append(f'| **{school_name.upper()}** | **{title_str}** |')
        lines.append(
            f'| **ĐỀ KIỂM TRA CHÍNH THỨC** *(Gồm {var.get("total_questions", 0)} câu)* | Môn: **{subj_str}** · Thời gian: **{duration_minutes} phút** |'
        )
        lines.append(
            f'| *(Không kể thời gian phát đề)* | **MÃ ĐỀ: {var["exam_code"]}** |'
        )
        lines.append('')
        lines.append('*Họ và tên thí sinh: .........................................................  Lớp: ............  Số báo danh: ................*')
        lines.append('')

        for sec_data in var['sections']:
            lines.append(f'### {_paper_section_title(sec_data)}')
            if sec_data.get('instruction'):
                lines.append(f'*{sec_data["instruction"]}*')
            lines.append('')

            for q in sec_data['questions']:
                stem_md = normalize_math_for_pandoc(q['stem']).strip()
                is_short_inline_sa = (
                    q['question_type'] == 'short_answer'
                    and compact_choices
                    and not _has_block_content(stem_md)
                    and len(stem_md) <= 130
                )
                q_lbl = _paper_question_label(q)
                if q['question_type'] in COMPOSITE_QUESTION_TYPES and q.get('passage_title'):
                    lines.append(f'**{q_lbl} — {q["passage_title"]}:**')
                    lines.append('')
                    lines.append(stem_md)
                elif is_short_inline_sa:
                    lines.append(f'**{q_lbl}:** {stem_md}  *Đáp số: .......................*')
                elif '\n' in stem_md or '$$' in stem_md or '```' in stem_md or '|' in stem_md:
                    lines.append(f'**{q_lbl}:**')
                    lines.append('')
                    lines.append(stem_md)
                else:
                    lines.append(f'**{q_lbl}:** {stem_md}')
                lines.append('')

                if q['question_type'] == 'mcq':
                    _append_packed_pandoc_choices(lines, q.get('choices', []), compact=compact_choices)
                elif q['question_type'] == 'true_false':
                    _append_packed_pandoc_statements(lines, q.get('statements', []), compact=compact_choices)
                elif q['question_type'] == 'short_answer' and not is_short_inline_sa:
                    lines.append('*Đáp số: ...........................................*')
                    lines.append('')
                elif q['question_type'] == 'essay':
                    lines.append('*(Thí sinh làm bài tự luận vào giấy thi)*')
                    lines.append('')
                elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
                    for sq in q.get('sub_questions', []):
                        sq_stem = normalize_math_for_pandoc(sq['stem']).strip()
                        lines.append(f'**Câu {q["index"]}.{sq["sub_index"]} ({sq["points"]}đ):** {sq_stem}')
                        lines.append('')
                        if sq['question_type'] == 'mcq':
                            _append_packed_pandoc_choices(lines, sq.get('choices', []), compact=compact_choices)
                        elif sq['question_type'] == 'true_false':
                            _append_packed_pandoc_statements(lines, sq.get('statements', []), compact=compact_choices)
                        elif sq['question_type'] == 'short_answer':
                            lines.append('*Đáp số: ...........................................*')
                            lines.append('')

        lines.append('**—————— HẾT ——————**')
        lines.append('')
        lines.append(r'*\- Thí sinh không được sử dụng tài liệu.*')
        lines.append('')
        lines.append(r'*\- Cán bộ coi thi không giải thích gì thêm.*')
        lines.append('')

    # Consolidated Answer Key page
    lines.append(_PAGE_BREAK_MARKER)
    lines.append('')
    lines.append(f'## BẢNG ĐÁP ÁN TỔNG HỢP — {title_str}')
    lines.append('')

    if variants and variants[0]['answer_key']:
        hdr_cells = ['Câu'] + [f'Mã {v["exam_code"]}' for v in variants]
        lines.append('| ' + ' | '.join(hdr_cells) + ' |')
        lines.append('|' + '|'.join([':---:'] * len(hdr_cells)) + '|')
        for r_i, ref in enumerate(variants[0]['answer_key']):
            row_cells = [f'P.{ref["section"]} - C.{ref["num"]}']
            for v in variants:
                entry = v['answer_key'][r_i] if r_i < len(v['answer_key']) else {}
                row_cells.append(_md_table_cell(str(entry.get('answer', '-'))))
            lines.append('| ' + ' | '.join(row_cells) + ' |')
        lines.append('')

    return '\n'.join(lines)


def _postprocess_pandoc_docx(raw_docx_bytes, *, section_labels=None):
    """Apply official Ministry exam paper styling, per-variant section footers (`Trang X/Y - Mã đề XXXX`)
    and right-aligned hyphenated end-of-exam notes without touching `<m:oMath>` equations."""
    doc = Document(io.BytesIO(raw_docx_bytes))
    for sec in doc.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.6)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)

    base_sectPr = copy.deepcopy(doc._body._body.sectPr)
    all_paras = list(doc.paragraphs)
    sec_idx = 0
    last_content_p = None

    for p in all_paras:
        txt = (p.text or '').strip()
        if txt == _PAGE_BREAK_MARKER:
            # Attach end-of-section bookmark on the last paragraph BEFORE the section break
            if last_content_p is not None:
                _add_word_bookmark(last_content_p, 500 + sec_idx, f'csoj_sec_end_{sec_idx}')
            else:
                _add_word_bookmark(p, 500 + sec_idx, f'csoj_sec_end_{sec_idx}')
            sec_idx += 1
            p.text = ''
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            new_sectPr = copy.deepcopy(base_sectPr)
            for old_t in new_sectPr.findall(qn('w:type')):
                new_sectPr.remove(old_t)
            tp = OxmlElement('w:type')
            tp.set(qn('w:val'), 'nextPage')
            new_sectPr.append(tp)
            p._p.get_or_add_pPr().append(new_sectPr)
            last_content_p = None
        else:
            if 'HẾT' in txt and len(txt) <= 40 and txt.replace('-', '').replace('—', '').replace('–', '').strip() == 'HẾT':
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.space_before = Pt(10)
                p.paragraph_format.space_after = Pt(4)
            elif txt.startswith('- Thí sinh không được sử dụng tài liệu') or txt.startswith('- Cán bộ coi thi không giải thích gì thêm'):
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.space_before = Pt(1)
                p.paragraph_format.space_after = Pt(1)
            if txt:
                last_content_p = p

    # Bookmark the final section (Answer Key) on the last paragraph of the document
    end_p = doc.add_paragraph()
    end_p.paragraph_format.space_before = Pt(0)
    end_p.paragraph_format.space_after = Pt(0)
    _add_word_bookmark(end_p, 500 + sec_idx, f'csoj_sec_end_{sec_idx}')

    # Apply per-section margins + `Trang X/Y - Mã đề XXXX` footer
    labels = list(section_labels or [])
    for s_i, sec in enumerate(doc.sections):
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.6)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)
        lbl = labels[s_i] if s_i < len(labels) else f'Phần {s_i + 1}'
        _apply_exam_section_footer(sec, label=lbl, bm_name=f'csoj_sec_end_{s_i}')
    _enable_word_auto_update_fields(doc)

    for tbl in doc.tables:
        if not tbl.rows:
            continue
        # Strip empty synthetic Pandoc header row (`| | | | |`) used for borderless layout tables
        first_row_empty = all(not (c.text or '').strip() for c in tbl.rows[0].cells)
        if first_row_empty and len(tbl.rows) > 1:
            tbl._tbl.remove(tbl.rows[0]._tr)

        if not tbl.rows:
            continue
        first_cell_txt = (tbl.rows[0].cells[0].text or '').strip()
        all_tbl_txt = ' '.join((c.text or '') for r in tbl.rows for c in r.cells)

        if first_cell_txt == 'Câu':
            # Consolidated Answer Key table -> crisp thin grid + shaded header
            _set_table_borders_grid(tbl, color='94A3B8', sz='4')
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            for cell in tbl.rows[0].cells:
                _set_cell_shading(cell, 'E2E8F0')
                _set_cell_margins(cell, top=45, bottom=45, left=60, right=60)
            for row in tbl.rows[1:]:
                for cell in row.cells:
                    _set_cell_margins(cell, top=32, bottom=32, left=60, right=60)
        elif 'MÃ ĐỀ:' in all_tbl_txt:
            # Official Ministry Exam Header -> borderless 2-column + boxed Mã đề cell!
            _set_table_borders_none(tbl)
            _set_equal_col_widths(tbl, total_cm=17.2)
            for row in tbl.rows:
                for cell in row.cells:
                    if 'MÃ ĐỀ:' in (cell.text or ''):
                        _set_cell_box_border(cell, color='1E293B', sz='8')
                        _set_cell_shading(cell, 'F8FAFC')
        else:
            # Choice-packing / statement-packing layout table -> zero borders + equal column widths
            _set_table_borders_none(tbl)
            _set_equal_col_widths(tbl, total_cm=17.2)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ===========================================================================
# FALLBACK PURE PYTHON-DOCX RENDERER (UNICODE MATH + INLINE MARKDOWN)
# ===========================================================================

_DOCX_INLINE_MD_RE = re.compile(r'(\*\*.+?\*\*|__.+?__|`.+?`|\*[^\s*](?:.*?[^\s*])?\*)')


def _add_formatted_runs(paragraph, raw_text):
    """Add formatted runs (bold/italic/code + clean Unicode math) to a python-docx paragraph."""
    uni_text = latex_to_readable_unicode(raw_text)
    pos = 0
    for m in _DOCX_INLINE_MD_RE.finditer(uni_text):
        if m.start() > pos:
            paragraph.add_run(uni_text[pos:m.start()])
        tok = m.group(0)
        if (tok.startswith('**') and tok.endswith('**')) or (tok.startswith('__') and tok.endswith('__')):
            r = paragraph.add_run(tok[2:-2])
            r.bold = True
        elif tok.startswith('`') and tok.endswith('`'):
            r = paragraph.add_run(tok[1:-1])
            r.font.name = 'Courier New'
        elif tok.startswith('*') and tok.endswith('*'):
            r = paragraph.add_run(tok[1:-1])
            r.italic = True
        else:
            paragraph.add_run(tok)
        pos = m.end()
    if pos < len(uni_text):
        paragraph.add_run(uni_text[pos:])


def _render_docx_choices(doc, choices, *, compact=True, indent_cm=0.6):
    cols = _choose_mcq_layout_cols(choices, compact=compact)
    if cols in (4, 2):
        nrows = (len(choices) + cols - 1) // cols
        tbl = doc.add_table(rows=nrows, cols=cols)
        _set_table_borders_none(tbl)
        _set_equal_col_widths(tbl, total_cm=17.2)
        for idx, ch in enumerate(choices):
            r_i, c_i = divmod(idx, cols)
            p = tbl.cell(r_i, c_i).paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(1)
            rc = p.add_run(f'{ch["key"]}. ')
            rc.bold = True
            _add_formatted_runs(p, ch['text'])
    else:
        for ch in choices:
            pc = doc.add_paragraph()
            pc.paragraph_format.left_indent = Cm(indent_cm)
            pc.paragraph_format.space_before = Pt(0)
            pc.paragraph_format.space_after = Pt(1)
            rc = pc.add_run(f'{ch["key"]}. ')
            rc.bold = True
            _add_formatted_runs(pc, ch['text'])


def _render_docx_statements(doc, statements, *, compact=True, indent_cm=0.6):
    cols = _choose_tf_layout_cols(statements, compact=compact)
    if cols == 2:
        nrows = (len(statements) + 1) // 2
        tbl = doc.add_table(rows=nrows, cols=2)
        _set_table_borders_none(tbl)
        _set_equal_col_widths(tbl, total_cm=17.2)
        for idx, st in enumerate(statements):
            r_i, c_i = divmod(idx, 2)
            p = tbl.cell(r_i, c_i).paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(1)
            p.add_run(f'{st["key"]}) ').bold = True
            _add_formatted_runs(p, st['text'])
    else:
        for st in statements:
            ps = doc.add_paragraph()
            ps.paragraph_format.left_indent = Cm(indent_cm)
            ps.paragraph_format.space_before = Pt(0)
            ps.paragraph_format.space_after = Pt(1)
            ps.add_run(f'{st["key"]}) ').bold = True
            _add_formatted_runs(ps, st['text'])


def _export_paper_exam_docx_fallback(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    compact_choices=True,
):
    """Fallback python-docx exporter with official Ministry layout, packed MCQ columns & Unicode math."""
    doc = Document()
    for sec in doc.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.6)
        sec.bottom_margin = Cm(1.6)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)

    normal_style = doc.styles['Normal']
    normal_style.font.name = 'Times New Roman'
    normal_style.font.size = Pt(12)

    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            doc.add_section(WD_SECTION.NEW_PAGE)

        htbl = doc.add_table(rows=2, cols=2)
        _set_table_borders_none(htbl)
        _set_equal_col_widths(htbl, total_cm=17.2)

        c_left = htbl.cell(0, 0).paragraphs[0]
        c_left.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r1 = c_left.add_run(f'{school_name.upper()}\n')
        r1.bold = True
        r1.font.size = Pt(11)
        r1b = c_left.add_run('ĐỀ KIỂM TRA CHÍNH THỨC\n')
        r1b.bold = True
        r1b.font.size = Pt(10.5)
        c_left.add_run(f'(Đề gồm {var.get("total_questions", 0)} câu)').italic = True

        c_right = htbl.cell(0, 1).paragraphs[0]
        c_right.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r2 = c_right.add_run(f'{title_str}\n')
        r2.bold = True
        r2.font.size = Pt(11.5)
        r2b = c_right.add_run(f'Môn: {subj_str} — Thời gian: {duration_minutes} phút\n')
        r2b.font.size = Pt(10.5)
        c_right.add_run('(Không kể thời gian phát đề)').italic = True

        c_l2 = htbl.cell(1, 0).paragraphs[0]
        c_l2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        c_l2.add_run('——————————')

        c_r2 = htbl.cell(1, 1).paragraphs[0]
        c_r2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r_code = c_r2.add_run(f'MÃ ĐỀ: {var["exam_code"]}')
        r_code.bold = True
        r_code.font.size = Pt(11.5)
        _set_cell_box_border(htbl.cell(1, 1), color='1E293B', sz='8')
        _set_cell_shading(htbl.cell(1, 1), 'F8FAFC')

        p_stu = doc.add_paragraph()
        p_stu.paragraph_format.space_before = Pt(6)
        p_stu.paragraph_format.space_after = Pt(6)
        p_stu.add_run('Họ và tên thí sinh: .........................................................  Lớp: ............  Số báo danh: ................').italic = True

        for sec_data in var['sections']:
            p_sec = doc.add_paragraph()
            p_sec.paragraph_format.space_before = Pt(6)
            p_sec.paragraph_format.space_after = Pt(2)
            rs = p_sec.add_run(_paper_section_title(sec_data))
            rs.bold = True
            rs.font.size = Pt(12)
            if sec_data.get('instruction'):
                p_ins = doc.add_paragraph()
                p_ins.paragraph_format.space_before = Pt(0)
                p_ins.paragraph_format.space_after = Pt(4)
                ri = p_ins.add_run(sec_data['instruction'])
                ri.italic = True
                ri.font.size = Pt(10.5)

            for q in sec_data['questions']:
                pq = doc.add_paragraph()
                pq.paragraph_format.space_before = Pt(3)
                pq.paragraph_format.space_after = Pt(2)
                r_num = pq.add_run(f'{_paper_question_label(q)}: ')
                r_num.bold = True
                _add_formatted_runs(pq, q['stem'])

                if q['question_type'] == 'mcq':
                    _render_docx_choices(doc, q.get('choices', []), compact=compact_choices)
                elif q['question_type'] == 'true_false':
                    _render_docx_statements(doc, q.get('statements', []), compact=compact_choices)
                elif q['question_type'] == 'short_answer':
                    if compact_choices and not _has_block_content(q['stem']) and len(q['stem']) <= 130:
                        pq.add_run('   Đáp số: .......................').italic = True
                    else:
                        pa = doc.add_paragraph()
                        pa.paragraph_format.left_indent = Cm(0.6)
                        pa.add_run('Đáp số: ...........................................').italic = True
                elif q['question_type'] == 'essay':
                    pa = doc.add_paragraph()
                    pa.paragraph_format.left_indent = Cm(0.6)
                    pa.add_run('(Thí sinh làm bài tự luận vào giấy thi)').italic = True
                elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
                    for sq in q.get('sub_questions', []):
                        psq = doc.add_paragraph()
                        psq.paragraph_format.left_indent = Cm(0.4)
                        psq.paragraph_format.space_before = Pt(2)
                        psq.paragraph_format.space_after = Pt(1)
                        psq.add_run(f'Câu {q["index"]}.{sq["sub_index"]} ({sq["points"]}đ): ').bold = True
                        _add_formatted_runs(psq, sq['stem'])
                        if sq['question_type'] == 'mcq':
                            _render_docx_choices(doc, sq.get('choices', []), compact=compact_choices, indent_cm=1.0)
                        elif sq['question_type'] == 'true_false':
                            _render_docx_statements(doc, sq.get('statements', []), compact=compact_choices, indent_cm=1.0)
                        elif sq['question_type'] == 'short_answer':
                            pa = doc.add_paragraph()
                            pa.paragraph_format.left_indent = Cm(1.0)
                            pa.add_run('Đáp số: ...........................................').italic = True

        p_end = doc.add_paragraph()
        p_end.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_end.paragraph_format.space_before = Pt(10)
        p_end.paragraph_format.space_after = Pt(4)
        p_end.add_run('—————— HẾT ——————').bold = True

        p_note1 = doc.add_paragraph()
        p_note1.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_note1.paragraph_format.space_before = Pt(1)
        p_note1.paragraph_format.space_after = Pt(1)
        r_n1 = p_note1.add_run('- Thí sinh không được sử dụng tài liệu.')
        r_n1.italic = True
        r_n1.font.size = Pt(10.5)

        p_note2 = doc.add_paragraph()
        p_note2.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_note2.paragraph_format.space_before = Pt(0)
        p_note2.paragraph_format.space_after = Pt(2)
        r_n2 = p_note2.add_run('- Cán bộ coi thi không giải thích gì thêm.')
        r_n2.italic = True
        r_n2.font.size = Pt(10.5)
        _add_word_bookmark(p_note2, 500 + v_idx, f'csoj_sec_end_{v_idx}')

    doc.add_section(WD_SECTION.NEW_PAGE)
    p_ans_title = doc.add_paragraph()
    p_ans_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rt = p_ans_title.add_run(f'BẢNG ĐÁP ÁN TỔNG HỢP — {title_str}')
    rt.bold = True
    rt.font.size = Pt(13)

    if variants and variants[0]['answer_key']:
        key_rows = len(variants[0]['answer_key'])
        tbl = doc.add_table(rows=key_rows + 1, cols=len(variants) + 1)
        _set_table_borders_grid(tbl, color='94A3B8', sz='4')
        tbl.cell(0, 0).text = 'Câu'
        _set_cell_shading(tbl.cell(0, 0), 'E2E8F0')
        for c_i, var in enumerate(variants, start=1):
            tbl.cell(0, c_i).text = f'Mã {var["exam_code"]}'
            _set_cell_shading(tbl.cell(0, c_i), 'E2E8F0')
        for r_i in range(key_rows):
            ref = variants[0]['answer_key'][r_i]
            tbl.cell(r_i + 1, 0).text = f'P.{ref["section"]} - C.{ref["num"]}'
            for c_i, var in enumerate(variants, start=1):
                entry = var['answer_key'][r_i] if r_i < len(var['answer_key']) else {}
                tbl.cell(r_i + 1, c_i).text = latex_to_readable_unicode(str(entry.get('answer', '-')))

    end_ans_p = doc.add_paragraph()
    end_ans_p.paragraph_format.space_before = Pt(0)
    end_ans_p.paragraph_format.space_after = Pt(0)
    _add_word_bookmark(end_ans_p, 500 + len(variants), f'csoj_sec_end_{len(variants)}')

    section_labels = [f'Mã đề {v["exam_code"]}' for v in variants] + ['Bảng đáp án tổng hợp']
    for s_i, sec in enumerate(doc.sections):
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.6)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)
        lbl = section_labels[s_i] if s_i < len(section_labels) else f'Phần {s_i + 1}'
        _apply_exam_section_footer(sec, label=lbl, bm_name=f'csoj_sec_end_{s_i}')
    _enable_word_auto_update_fields(doc)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def export_paper_exam_docx(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    compact_choices=True,
    use_pandoc=True,
):
    """Export shuffled exam variants + consolidated Answer Key into a native-equation Word (.docx).

    Prefers Pandoc (`--sandbox`) so LaTeX formulas become true editable Word Equations (`<m:oMath>`),
    and falls back automatically to Unicode-formatted `python-docx` if Pandoc is unavailable.
    """
    if use_pandoc:
        md_doc = _build_exam_pandoc_markdown(
            quiz,
            variants,
            school_name=school_name,
            exam_title=exam_title,
            duration_minutes=duration_minutes,
            compact_choices=compact_choices,
        )
        ref_bytes = _build_reference_docx_bytes()
        pandoc_bytes = pandoc_markdown_to_docx_bytes(md_doc, reference_docx_bytes=ref_bytes)
        if pandoc_bytes:
            section_labels = [f'Mã đề {v["exam_code"]}' for v in variants] + ['Bảng đáp án tổng hợp']
            try:
                return _postprocess_pandoc_docx(pandoc_bytes, section_labels=section_labels)
            except Exception:
                return pandoc_bytes

    return _export_paper_exam_docx_fallback(
        quiz,
        variants,
        school_name=school_name,
        exam_title=exam_title,
        duration_minutes=duration_minutes,
        compact_choices=compact_choices,
    )


def _append_reportlab_choices(story, choices, st_opt, usable_w, *, compact=True):
    cols = _choose_mcq_layout_cols(choices, compact=compact)
    if cols in (4, 2):
        st_cell = ParagraphStyle('PEOptGrid', parent=st_opt, leftIndent=0, spaceAfter=0, spaceBefore=0)
        rows = []
        for start in range(0, len(choices), cols):
            chunk = choices[start:start + cols]
            row = [
                Paragraph(f'<b>{xml_escape(ch["key"])}.</b> {markdown_to_reportlab_markup(ch["text"])}', st_cell)
                for ch in chunk
            ]
            while len(row) < cols:
                row.append(Paragraph('', st_cell))
            rows.append(row)
        t = Table(rows, colWidths=[usable_w / cols] * cols)
        t.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 1.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        story.append(t)
    else:
        for ch in choices:
            story.append(Paragraph(f'<b>{xml_escape(ch["key"])}.</b> {markdown_to_reportlab_markup(ch["text"])}', st_opt))


def _append_reportlab_statements(story, statements, st_opt, usable_w, *, compact=True):
    cols = _choose_tf_layout_cols(statements, compact=compact)
    if cols == 2:
        st_cell = ParagraphStyle('PETfGrid', parent=st_opt, leftIndent=0, spaceAfter=0, spaceBefore=0)
        rows = []
        for start in range(0, len(statements), 2):
            chunk = statements[start:start + 2]
            row = [
                Paragraph(f'<b>{xml_escape(st["key"])})</b> {markdown_to_reportlab_markup(st["text"])}', st_cell)
                for st in chunk
            ]
            while len(row) < 2:
                row.append(Paragraph('', st_cell))
            rows.append(row)
        t = Table(rows, colWidths=[usable_w / 2] * 2)
        t.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 1.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        story.append(t)
    else:
        for st in statements:
            story.append(Paragraph(f'<b>{xml_escape(st["key"])})</b> {markdown_to_reportlab_markup(st["text"])}', st_opt))


class _PdfSectionMarker(Flowable):
    """Zero-height ReportLab flowable tagging the active exam code/section for per-variant `Trang X/Y - Mã đề` footers."""

    def __init__(self, label):
        super().__init__()
        self.label = label
        self.width = 0
        self.height = 0

    def draw(self):
        if hasattr(self.canv, 'set_section_label'):
            self.canv.set_section_label(self.label)


def _make_exam_numbered_canvas(font_name):
    class _ExamNumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []
            self._current_label = ''

        def set_section_label(self, label):
            self._current_label = label

        def showPage(self):
            state = dict(self.__dict__)
            state['_exam_section_label'] = self._current_label
            self._saved_page_states.append(state)
            self._startPage()

        def save(self):
            # Compute per-section local page number & total pages for every saved page
            sec_totals = {}
            sec_idx = -1
            prev_lbl = None
            page_meta = []
            for st in self._saved_page_states:
                lbl = st.get('_exam_section_label') or ''
                if lbl != prev_lbl:
                    sec_idx += 1
                    prev_lbl = lbl
                    sec_totals[sec_idx] = 0
                sec_totals[sec_idx] += 1
                page_meta.append((sec_idx, sec_totals[sec_idx], lbl))

            for st, (s_i, local_pg, lbl) in zip(self._saved_page_states, page_meta):
                self.__dict__.update(st)
                tot_pg = sec_totals[s_i]
                footer_txt = f'Trang {local_pg}/{tot_pg} - {lbl}' if lbl else f'Trang {local_pg}/{tot_pg}'
                self.saveState()
                self.setStrokeColor(colors.HexColor('#94A3B8'))
                self.setLineWidth(0.5)
                self.line(16 * mm, 13 * mm, A4[0] - 16 * mm, 13 * mm)
                self.setFont(font_name, 9)
                self.setFillColor(colors.HexColor('#334155'))
                self.drawRightString(A4[0] - 16 * mm, 9 * mm, footer_txt)
                self.restoreState()
                super().showPage()
            super().save()

    return _ExamNumberedCanvas


def _export_paper_exam_pdf_reportlab(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    compact_choices=True,
):
    """Fallback ReportLab PDF exporter with official Ministry layout, packed MCQ columns,
    per-variant `Trang X/Y - Mã đề XXXX` footer & right-aligned hyphenated notes."""
    font_reg, font_bold = _ensure_vietnamese_pdf_fonts()
    buf = io.BytesIO()
    margin = 16 * mm
    usable_w = A4[0] - (2 * margin)
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=14 * mm,
        bottomMargin=17 * mm,
        title=exam_title or quiz.title,
    )

    styles = getSampleStyleSheet()
    st_h = ParagraphStyle('PEHdr', parent=styles['Normal'], fontName=font_bold, fontSize=10.5, leading=13.5, alignment=1)
    st_h_sub = ParagraphStyle('PEHdrSub', parent=styles['Normal'], fontName=font_reg, fontSize=9.2, leading=12, alignment=1)
    st_note_l = ParagraphStyle('PENoteL', parent=styles['Normal'], fontName=font_reg, fontSize=9.2, leading=12.5, alignment=0)
    st_sec = ParagraphStyle('PESec', parent=styles['Normal'], fontName=font_bold, fontSize=10.5, leading=14, spaceBefore=6, spaceAfter=1)
    st_ins = ParagraphStyle('PEIns', parent=styles['Normal'], fontName=font_reg, fontSize=8.8, leading=11.5, spaceAfter=3, textColor=colors.HexColor('#334155'))
    st_q = ParagraphStyle('PEQ', parent=styles['Normal'], fontName=font_reg, fontSize=9.8, leading=13, spaceBefore=3, spaceAfter=2)
    st_opt = ParagraphStyle('PEOpt', parent=styles['Normal'], fontName=font_reg, fontSize=9.5, leading=12.5, leftIndent=12, spaceAfter=1)
    st_cell = ParagraphStyle('PECell', parent=styles['Normal'], fontName=font_reg, fontSize=8.5, leading=10.5)
    st_chdr = ParagraphStyle('PECHdr', parent=styles['Normal'], fontName=font_bold, fontSize=8.5, leading=10.5, textColor=colors.white)

    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'
    story = []

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            story.append(PageBreak())
        story.append(_PdfSectionMarker(f'Mã đề {var["exam_code"]}'))

        # Official 2-column Ministry header table with boxed Mã đề
        hdr_tbl = Table(
            [
                [
                    Paragraph(f'<b>{xml_escape(school_name.upper())}</b><br/><b>ĐỀ KIỂM TRA CHÍNH THỨC</b><br/><i>(Đề gồm {var.get("total_questions", 0)} câu)</i>', st_h_sub),
                    Paragraph(f'<b>{xml_escape(title_str)}</b><br/>Môn: <b>{xml_escape(subj_str)}</b> · Thời gian: <b>{duration_minutes} phút</b><br/><i>(Không kể thời gian phát đề)</i>', st_h_sub),
                ],
                [
                    Paragraph('——————————', st_h_sub),
                    Paragraph(f'<b>MÃ ĐỀ: {xml_escape(str(var["exam_code"]))}</b>', st_h),
                ],
            ],
            colWidths=[usable_w * 0.45, usable_w * 0.55],
        )
        hdr_tbl.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('BOX', (1, 1), (1, 1), 0.9, colors.HexColor('#1E293B')),
            ('BACKGROUND', (1, 1), (1, 1), colors.HexColor('#F8FAFC')),
        ]))
        story.append(hdr_tbl)
        story.append(Spacer(1, 4))
        story.append(Paragraph('<i>Họ và tên thí sinh: .........................................................  Lớp: ............  Số báo danh: ................</i>', st_q))
        story.append(Spacer(1, 3))

        for sec_data in var['sections']:
            story.append(Paragraph(xml_escape(_paper_section_title(sec_data)), st_sec))
            if sec_data.get('instruction'):
                story.append(Paragraph(f'<i>{xml_escape(sec_data["instruction"])}</i>', st_ins))
            for q in sec_data['questions']:
                is_short_sa = (
                    q['question_type'] == 'short_answer'
                    and compact_choices
                    and not _has_block_content(q['stem'])
                    and len(q['stem']) <= 130
                )
                sa_suffix = '&nbsp;&nbsp;&nbsp;<i>Đáp số: .......................</i>' if is_short_sa else ''
                q_html = f'<b>{xml_escape(_paper_question_label(q))}:</b> {markdown_to_reportlab_markup(q["stem"])}{sa_suffix}'
                story.append(Paragraph(q_html, st_q))
                if q['question_type'] == 'mcq':
                    _append_reportlab_choices(story, q.get('choices', []), st_opt, usable_w, compact=compact_choices)
                elif q['question_type'] == 'true_false':
                    _append_reportlab_statements(story, q.get('statements', []), st_opt, usable_w, compact=compact_choices)
                elif q['question_type'] == 'short_answer' and not is_short_sa:
                    story.append(Paragraph('<i>Đáp số: .......................................</i>', st_opt))
                elif q['question_type'] == 'essay':
                    story.append(Paragraph('<i>(Thí sinh làm bài tự luận vào giấy thi)</i>', st_opt))
                elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
                    for sq in q.get('sub_questions', []):
                        sq_html = f'<b>Câu {q["index"]}.{sq["sub_index"]} ({xml_escape(sq["points"])}đ):</b> {markdown_to_reportlab_markup(sq["stem"])}'
                        story.append(Paragraph(sq_html, st_opt))
                        if sq['question_type'] == 'mcq':
                            _append_reportlab_choices(story, sq.get('choices', []), st_opt, usable_w - 10, compact=compact_choices)
                        elif sq['question_type'] == 'true_false':
                            _append_reportlab_statements(story, sq.get('statements', []), st_opt, usable_w - 10, compact=compact_choices)
                        elif sq['question_type'] == 'short_answer':
                            story.append(Paragraph('&nbsp;&nbsp;<i>Đáp số: .......................................</i>', st_opt))

        story.append(Spacer(1, 8))
        story.append(Paragraph('<b>—————— HẾT ——————</b>', st_h))
        story.append(Spacer(1, 3))
        story.append(Paragraph('<i>- Thí sinh không được sử dụng tài liệu.</i>', st_note_l))
        story.append(Paragraph('<i>- Cán bộ coi thi không giải thích gì thêm.</i>', st_note_l))

    story.append(PageBreak())
    story.append(_PdfSectionMarker('Bảng đáp án tổng hợp'))
    story.append(Paragraph(xml_escape(f'BẢNG ĐÁP ÁN TỔNG HỢP — {title_str}'), st_h))
    story.append(Spacer(1, 6))

    if variants and variants[0]['answer_key']:
        tbl_data = [[Paragraph('Câu', st_chdr)] + [Paragraph(f'Mã {v["exam_code"]}', st_chdr) for v in variants]]
        for r_i, ref in enumerate(variants[0]['answer_key']):
            row = [Paragraph(f'P.{ref["section"]}-C.{ref["num"]}', st_cell)]
            for v in variants:
                ans = v['answer_key'][r_i]['answer'] if r_i < len(v['answer_key']) else '-'
                row.append(Paragraph(markdown_to_reportlab_markup(str(ans)), st_cell))
            tbl_data.append(row)
        t = Table(tbl_data, repeatRows=1)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A8A')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(t)

    doc.build(story, canvasmaker=_make_exam_numbered_canvas(font_reg))
    return buf.getvalue()


def export_paper_exam_pdf(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    compact_choices=True,
    use_office_pipeline=True,
):
    """Export shuffled exam variants + consolidated Answer Key into a crisp publication-grade PDF.

    Primary pipeline: Pandoc OMML `.docx` -> LibreOffice headless vector PDF (renders true fractions,
    roots, integrals, matrices, borderless packed choices, boxed Mã đề, and Vietnamese Unicode).
    Fallback pipeline: Unicode-math + Markdown ReportLab PDF if Pandoc or LibreOffice is unavailable.
    """
    if use_office_pipeline:
        docx_bytes = export_paper_exam_docx(
            quiz,
            variants,
            school_name=school_name,
            exam_title=exam_title,
            duration_minutes=duration_minutes,
            compact_choices=compact_choices,
            use_pandoc=True,
        )
        pdf_bytes = convert_docx_bytes_to_pdf_bytes(docx_bytes)
        if pdf_bytes and pdf_bytes.startswith(b'%PDF-'):
            return pdf_bytes

    return _export_paper_exam_pdf_reportlab(
        quiz,
        variants,
        school_name=school_name,
        exam_title=exam_title,
        duration_minutes=duration_minutes,
        compact_choices=compact_choices,
    )
