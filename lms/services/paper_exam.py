"""Paper Exam Generator: shuffle CT 2018 Quiz into N exam codes (101, 102...) & export Word (.docx OMML) or PDF + Answer Key.

Cross-platform Math & Markdown fidelity:
  - Primary Word (.docx) pipeline: compiles normalized Markdown + LaTeX (supporting $, $$, \\(\\), \\[\\],
    VNOJ ~...~, \\begin{align/cases/matrix/...}) via `pandoc --sandbox` into ISO/IEC 29500 native Word
    Equations (`<m:oMath>` / `<m:oMathPara>`), editable in Microsoft Word, LibreOffice Writer & Google Docs.
  - Primary PDF (.pdf) pipeline: converts the native OMML `.docx` via isolated LibreOffice headless into
    publication-grade vector PDF with crisp fractions, roots, integrals, matrices, tables, and Vietnamese fonts.
  - Automatic Fallback pipeline (when Pandoc/LibreOffice is absent): rich `python-docx` & `ReportLab`
    formatting using `latex_to_readable_unicode` / `markdown_to_reportlab_markup` so exports NEVER fail.
"""

import io
import random
import re
from xml.sax.saxutils import escape as xml_escape

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from lms.models.quiz import COMPOSITE_QUESTION_TYPES
from lms.services.data_exchange.exporters import _ensure_vietnamese_pdf_fonts
from lms.services.math_export import (
    convert_docx_bytes_to_pdf_bytes,
    latex_to_readable_unicode,
    markdown_to_reportlab_markup,
    normalize_math_for_pandoc,
    pandoc_markdown_to_docx_bytes,
)
from lms.services.scoring import normalize_composite_payload

SECTION_META = [
    ('mcq', 'PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn'),
    ('true_false', 'PHẦN II. Câu trắc nghiệm đúng sai'),
    ('short_answer', 'PHẦN III. Câu trắc nghiệm trả lời ngắn'),
    ('reading_passage', 'PHẦN ĐỌC HIỂU (Reading Comprehension)'),
    ('cluster', 'PHẦN CÂU HỎI CHÙM (1 dữ kiện — nhiều câu hỏi)'),
    ('essay', 'PHẦN IV. Tự luận'),
]

_PAGE_BREAK_MARKER = 'CSOJLMSPAGEBREAKMARKER'


def generate_shuffled_exam_variants(
    quiz,
    *,
    num_variants=4,
    start_code=101,
    shuffle_questions=True,
    shuffle_choices=True,
):
    """Build `num_variants` shuffled CT 2018 exam papers preserving section grouping (I-IV) + answer keys."""
    num_variants = max(1, min(10, int(num_variants or 1)))
    qqs = list(quiz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id'))

    grouped = {k: [] for k, _ in SECTION_META}
    for qq in qqs:
        qtype = qq.question.question_type
        if qtype in grouped:
            grouped[qtype].append(qq)

    variants = []
    for v_idx in range(num_variants):
        exam_code = str(int(start_code) + v_idx)
        rng = random.Random(f'{quiz.id}:{exam_code}:{v_idx}')
        sections = []
        answer_key = []

        for qtype, sec_title in SECTION_META:
            items = list(grouped[qtype])
            if not items:
                continue
            if shuffle_questions and len(items) > 1:
                rng.shuffle(items)

            rendered_qs = []
            for local_i, qq in enumerate(items, start=1):
                q = qq.question
                payload = dict(q.payload or {})
                q_entry = {
                    'index': local_i,
                    'question_id': q.id,
                    'question_type': qtype,
                    'stem': q.stem,
                    'points': str(qq.points),
                    'cognitive_level': q.cognitive_level,
                }

                if qtype == 'mcq':
                    orig_choices = list(payload.get('choices') or [])
                    correct_orig = str(payload.get('correct', '')).strip().upper()
                    tagged = [
                        {
                            'text': str(c.get('text', '')),
                            'is_correct': str(c.get('key', '')).strip().upper() == correct_orig,
                        }
                        for c in orig_choices
                    ]
                    if shuffle_choices and len(tagged) > 1:
                        rng.shuffle(tagged)
                    letters = ['A', 'B', 'C', 'D', 'E', 'F']
                    new_choices = []
                    new_correct = ''
                    for ci, ch in enumerate(tagged):
                        key = letters[ci] if ci < len(letters) else str(ci + 1)
                        new_choices.append({'key': key, 'text': ch['text']})
                        if ch['is_correct']:
                            new_correct = key
                    q_entry['choices'] = new_choices
                    q_entry['answer_display'] = new_correct
                    answer_key.append({'section': 'I', 'num': local_i, 'answer': new_correct or '-'})

                elif qtype == 'true_false':
                    stmts = list(payload.get('statements') or [])
                    new_stmts = []
                    ans_parts = []
                    for st in stmts:
                        sk = str(st.get('key', '')).lower()
                        is_t = bool(st.get('is_true', False))
                        new_stmts.append({'key': sk, 'text': str(st.get('text', '')), 'is_true': is_t})
                        ans_parts.append(f'{sk}:{"Đ" if is_t else "S"}')
                    q_entry['statements'] = new_stmts
                    ans_str = ' '.join(ans_parts)
                    q_entry['answer_display'] = ans_str
                    answer_key.append({'section': 'II', 'num': local_i, 'answer': ans_str})

                elif qtype == 'short_answer':
                    acc = [str(a) for a in (payload.get('accepted_answers') or [])]
                    ans_str = ' / '.join(acc) or '-'
                    q_entry['answer_display'] = ans_str
                    answer_key.append({'section': 'III', 'num': local_i, 'answer': ans_str})

                elif qtype == 'essay':
                    guide = str(payload.get('model_answer') or payload.get('grading_guide') or 'Chấm theo biểu điểm')
                    q_entry['answer_display'] = guide[:120]
                    answer_key.append({'section': 'IV', 'num': local_i, 'answer': guide[:80]})

                elif qtype in COMPOSITE_QUESTION_TYPES:
                    norm = normalize_composite_payload(payload)
                    sub_list = list(norm.get('sub_questions') or [])
                    if norm.get('shuffle_sub_questions') and len(sub_list) > 1:
                        rng.shuffle(sub_list)
                    do_shuf_ch = bool(shuffle_choices and norm.get('shuffle_sub_choices', True))
                    sec_tag = 'ĐH' if qtype == 'reading_passage' else 'CH'
                    rendered_subs = []
                    for s_idx, sq in enumerate(sub_list, start=1):
                        sqt = sq['question_type']
                        sq_entry = {
                            'sub_index': s_idx,
                            'question_type': sqt,
                            'stem': sq['stem'],
                            'points': sq['points'],
                        }
                        if sqt == 'mcq':
                            orig_c = list(sq.get('choices') or [])
                            corr_o = str(sq.get('correct', '')).strip().upper()
                            tagged = [
                                {'text': str(c.get('text', '')), 'is_correct': str(c.get('key', '')).strip().upper() == corr_o}
                                for c in orig_c
                            ]
                            if do_shuf_ch and len(tagged) > 1:
                                rng.shuffle(tagged)
                            letters = ['A', 'B', 'C', 'D', 'E', 'F']
                            new_c, new_corr = [], ''
                            for ci, ch in enumerate(tagged):
                                k = letters[ci] if ci < len(letters) else str(ci + 1)
                                new_c.append({'key': k, 'text': ch['text']})
                                if ch['is_correct']:
                                    new_corr = k
                            sq_entry['choices'] = new_c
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
                            sq_entry['answer_display'] = ' / '.join(str(a) for a in (sq.get('accepted_answers') or [])) or '-'
                        else:
                            sq_entry['answer_display'] = str(sq.get('model_answer') or 'Tự luận')[:60]
                        rendered_subs.append(sq_entry)
                        answer_key.append({
                            'section': sec_tag,
                            'num': f'{local_i}.{s_idx}',
                            'answer': sq_entry['answer_display'],
                        })
                    q_entry['passage_title'] = norm.get('passage_title', '')
                    q_entry['sub_questions'] = rendered_subs

                rendered_qs.append(q_entry)

            sections.append({'type': qtype, 'title': sec_title, 'questions': rendered_qs})

        variants.append({
            'exam_code': exam_code,
            'sections': sections,
            'answer_key': answer_key,
            'total_points': str(quiz.total_points()),
        })
    return variants


# ===========================================================================
# PANDOC + OMML WORD PIPELINE (PRIMARY — NATIVE WORD EQUATIONS <m:oMath>)
# ===========================================================================

def _md_inline_safe(text):
    """Normalize inline Markdown+LaTeX for single-paragraph Pandoc blocks (choices, statements, table cells)."""
    s = normalize_math_for_pandoc(text).strip()
    # Keep display math blocks valid while collapsing accidental leading/trailing blanks
    return s


def _md_table_cell(text):
    """Escape pipe characters for Pandoc pipe table cells while preserving normalized math."""
    return normalize_math_for_pandoc(text).replace('|', r'\|').replace('\n', ' ').strip()


def _build_reference_docx_bytes():
    """Create an in-memory A4 reference .docx with standard Vietnamese exam margins & Times/Liberation Serif font."""
    ref = Document()
    for sec in ref.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.8)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)
    normal = ref.styles['Normal']
    normal.font.name = 'Times New Roman'
    normal.font.size = Pt(12)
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
):
    """Assemble clean Pandoc Markdown for all shuffled variants + consolidated Answer Key table."""
    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'
    lines = []

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            lines.append(_PAGE_BREAK_MARKER)
            lines.append('')

        # 2-column exam header table (standard Vietnamese Ministry of Education layout)
        lines.append(f'| **{school_name.upper()}** | **{title_str}** |')
        lines.append('|:---:|:---:|')
        lines.append(
            f'| Môn: **{subj_str}** — Đề kiểm tra chính thức | Thời gian làm bài: **{duration_minutes} phút** — **MÃ ĐỀ: {var["exam_code"]}** |'
        )
        lines.append('')
        lines.append('*Họ và tên thí sinh: .........................................................  Lớp: ..............  SBD: ..................*')
        lines.append('')

        for sec_data in var['sections']:
            lines.append(f'### {sec_data["title"]}')
            lines.append('')

            for q in sec_data['questions']:
                stem_md = normalize_math_for_pandoc(q['stem']).strip()
                if q['question_type'] in COMPOSITE_QUESTION_TYPES and q.get('passage_title'):
                    lines.append(f'**Câu {q["index"]} ({q["points"]}đ) — {q["passage_title"]}:**')
                    lines.append('')
                    lines.append(stem_md)
                elif '\n' in stem_md or '$$' in stem_md or '```' in stem_md or '|' in stem_md:
                    lines.append(f'**Câu {q["index"]} ({q["points"]}đ):**')
                    lines.append('')
                    lines.append(stem_md)
                else:
                    lines.append(f'**Câu {q["index"]} ({q["points"]}đ):** {stem_md}')
                lines.append('')

                if q['question_type'] == 'mcq':
                    for ch in q.get('choices', []):
                        lines.append(f'- **{ch["key"]}.** {_md_inline_safe(ch["text"])}')
                    lines.append('')
                elif q['question_type'] == 'true_false':
                    for st in q.get('statements', []):
                        lines.append(f'- **{st["key"]})** {_md_inline_safe(st["text"])}')
                    lines.append('')
                elif q['question_type'] == 'short_answer':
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
                            for ch in sq.get('choices', []):
                                lines.append(f'- **{ch["key"]}.** {_md_inline_safe(ch["text"])}')
                            lines.append('')
                        elif sq['question_type'] == 'true_false':
                            for st in sq.get('statements', []):
                                lines.append(f'- **{st["key"]})** {_md_inline_safe(st["text"])}')
                            lines.append('')
                        elif sq['question_type'] == 'short_answer':
                            lines.append('*Đáp số: ...........................................*')
                            lines.append('')

        lines.append('**--- HẾT ---**')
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


def _postprocess_pandoc_docx(raw_docx_bytes):
    """Replace page-break markers with real Word page breaks and apply clean table borders without touching `<m:oMath>`."""
    doc = Document(io.BytesIO(raw_docx_bytes))
    for sec in doc.sections:
        sec.page_width = Cm(21.0)
        sec.page_height = Cm(29.7)
        sec.top_margin = Cm(1.8)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)

    for p in list(doc.paragraphs):
        txt = (p.text or '').strip()
        if txt == _PAGE_BREAK_MARKER:
            p.text = ''
            p.add_run().add_break()
            # Convert soft line break to explicit page break
            for br in p._element.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br'):
                br.set('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}type', 'page')
        elif txt == '--- HẾT ---':
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    for tbl in doc.tables:
        try:
            tbl.style = 'Table Grid'
        except Exception:
            pass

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


def _export_paper_exam_docx_fallback(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
):
    """Fallback python-docx exporter with clean Unicode math + bold/italic/code formatting."""
    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Cm(1.8)
        sec.bottom_margin = Cm(1.8)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.8)

    normal_style = doc.styles['Normal']
    normal_style.font.name = 'Times New Roman'
    normal_style.font.size = Pt(12)

    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            doc.add_page_break()

        htbl = doc.add_table(rows=1, cols=2)
        htbl.autofit = True
        c_left = htbl.cell(0, 0).paragraphs[0]
        c_left.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r1 = c_left.add_run(f'{school_name.upper()}\n')
        r1.bold = True
        r1.font.size = Pt(11)
        c_left.add_run(f'Môn: {subj_str}\nĐề kiểm tra chính thức').font.size = Pt(10.5)

        c_right = htbl.cell(0, 1).paragraphs[0]
        c_right.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r2 = c_right.add_run(f'{title_str}\n')
        r2.bold = True
        r2.font.size = Pt(11.5)
        r3 = c_right.add_run(f'Thời gian làm bài: {duration_minutes} phút\nMÃ ĐỀ: {var["exam_code"]}')
        r3.bold = True
        r3.font.size = Pt(11)

        p_stu = doc.add_paragraph()
        p_stu.paragraph_format.space_before = Pt(6)
        p_stu.paragraph_format.space_after = Pt(8)
        p_stu.add_run('Họ và tên thí sinh: .........................................................  Lớp: ..............  SBD: ..................').italic = True

        for sec_data in var['sections']:
            p_sec = doc.add_paragraph()
            p_sec.paragraph_format.space_before = Pt(6)
            p_sec.paragraph_format.space_after = Pt(4)
            rs = p_sec.add_run(sec_data['title'])
            rs.bold = True
            rs.font.size = Pt(12)

            for q in sec_data['questions']:
                pq = doc.add_paragraph()
                pq.paragraph_format.space_before = Pt(3)
                pq.paragraph_format.space_after = Pt(2)
                r_num = pq.add_run(f'Câu {q["index"]} ({q["points"]}đ): ')
                r_num.bold = True
                _add_formatted_runs(pq, q['stem'])

                if q['question_type'] == 'mcq':
                    for ch in q.get('choices', []):
                        pc = doc.add_paragraph()
                        pc.paragraph_format.left_indent = Cm(0.7)
                        pc.paragraph_format.space_before = Pt(0)
                        pc.paragraph_format.space_after = Pt(1)
                        rc = pc.add_run(f'{ch["key"]}. ')
                        rc.bold = True
                        _add_formatted_runs(pc, ch['text'])
                elif q['question_type'] == 'true_false':
                    for st in q.get('statements', []):
                        ps = doc.add_paragraph()
                        ps.paragraph_format.left_indent = Cm(0.7)
                        ps.paragraph_format.space_before = Pt(0)
                        ps.paragraph_format.space_after = Pt(1)
                        rs_k = ps.add_run(f'{st["key"]}) ')
                        rs_k.bold = True
                        _add_formatted_runs(ps, st['text'])
                elif q['question_type'] == 'short_answer':
                    pa = doc.add_paragraph()
                    pa.paragraph_format.left_indent = Cm(0.7)
                    pa.add_run('Đáp số: ...........................................').italic = True
                elif q['question_type'] == 'essay':
                    pa = doc.add_paragraph()
                    pa.paragraph_format.left_indent = Cm(0.7)
                    pa.add_run('(Thí sinh làm bài tự luận vào giấy thi)').italic = True
                elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
                    for sq in q.get('sub_questions', []):
                        psq = doc.add_paragraph()
                        psq.paragraph_format.left_indent = Cm(0.5)
                        psq.paragraph_format.space_before = Pt(2)
                        psq.paragraph_format.space_after = Pt(1)
                        rsq = psq.add_run(f'Câu {q["index"]}.{sq["sub_index"]} ({sq["points"]}đ): ')
                        rsq.bold = True
                        _add_formatted_runs(psq, sq['stem'])
                        if sq['question_type'] == 'mcq':
                            for ch in sq.get('choices', []):
                                pc = doc.add_paragraph()
                                pc.paragraph_format.left_indent = Cm(1.1)
                                pc.paragraph_format.space_before = Pt(0)
                                pc.paragraph_format.space_after = Pt(1)
                                pc.add_run(f'{ch["key"]}. ').bold = True
                                _add_formatted_runs(pc, ch['text'])
                        elif sq['question_type'] == 'true_false':
                            for st in sq.get('statements', []):
                                ps = doc.add_paragraph()
                                ps.paragraph_format.left_indent = Cm(1.1)
                                ps.paragraph_format.space_before = Pt(0)
                                ps.paragraph_format.space_after = Pt(1)
                                ps.add_run(f'{st["key"]}) ').bold = True
                                _add_formatted_runs(ps, st['text'])
                        elif sq['question_type'] == 'short_answer':
                            pa = doc.add_paragraph()
                            pa.paragraph_format.left_indent = Cm(1.1)
                            pa.add_run('Đáp số: ...........................................').italic = True

        p_end = doc.add_paragraph()
        p_end.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_end.paragraph_format.space_before = Pt(10)
        p_end.add_run('--- HẾT ---').bold = True

    doc.add_page_break()
    p_ans_title = doc.add_paragraph()
    p_ans_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rt = p_ans_title.add_run(f'BẢNG ĐÁP ÁN TỔNG HỢP — {title_str}')
    rt.bold = True
    rt.font.size = Pt(13)

    if variants and variants[0]['answer_key']:
        key_rows = len(variants[0]['answer_key'])
        tbl = doc.add_table(rows=key_rows + 1, cols=len(variants) + 1)
        tbl.style = 'Table Grid'
        tbl.cell(0, 0).text = 'Câu'
        for c_i, var in enumerate(variants, start=1):
            tbl.cell(0, c_i).text = f'Mã {var["exam_code"]}'
        for r_i in range(key_rows):
            ref = variants[0]['answer_key'][r_i]
            tbl.cell(r_i + 1, 0).text = f'P.{ref["section"]} - C.{ref["num"]}'
            for c_i, var in enumerate(variants, start=1):
                entry = var['answer_key'][r_i] if r_i < len(var['answer_key']) else {}
                tbl.cell(r_i + 1, c_i).text = latex_to_readable_unicode(str(entry.get('answer', '-')))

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
        )
        ref_bytes = _build_reference_docx_bytes()
        pandoc_bytes = pandoc_markdown_to_docx_bytes(md_doc, reference_docx_bytes=ref_bytes)
        if pandoc_bytes:
            try:
                return _postprocess_pandoc_docx(pandoc_bytes)
            except Exception:
                return pandoc_bytes

    return _export_paper_exam_docx_fallback(
        quiz,
        variants,
        school_name=school_name,
        exam_title=exam_title,
        duration_minutes=duration_minutes,
    )


def _export_paper_exam_pdf_reportlab(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
):
    """Fallback ReportLab PDF exporter with Unicode math & safe inline Markdown rendering."""
    font_reg, font_bold = _ensure_vietnamese_pdf_fonts()
    buf = io.BytesIO()
    margin = 16 * mm
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=exam_title or quiz.title,
    )

    styles = getSampleStyleSheet()
    st_h = ParagraphStyle('PEHdr', parent=styles['Normal'], fontName=font_bold, fontSize=11, leading=14, alignment=1)
    st_sec = ParagraphStyle('PESec', parent=styles['Normal'], fontName=font_bold, fontSize=10.5, leading=14, spaceBefore=6, spaceAfter=3)
    st_q = ParagraphStyle('PEQ', parent=styles['Normal'], fontName=font_reg, fontSize=9.8, leading=13, spaceBefore=3, spaceAfter=2)
    st_opt = ParagraphStyle('PEOpt', parent=styles['Normal'], fontName=font_reg, fontSize=9.5, leading=12.5, leftIndent=14, spaceAfter=1)
    st_cell = ParagraphStyle('PECell', parent=styles['Normal'], fontName=font_reg, fontSize=8.5, leading=10.5)
    st_chdr = ParagraphStyle('PECHdr', parent=styles['Normal'], fontName=font_bold, fontSize=8.5, leading=10.5, textColor=colors.white)

    title_str = (exam_title or quiz.title).upper()
    subj_str = quiz.subject.name if quiz.subject_id else 'Tin học'
    story = []

    for v_idx, var in enumerate(variants):
        if v_idx > 0:
            story.append(PageBreak())

        story.append(Paragraph(xml_escape(f'{school_name.upper()} — {title_str}'), st_h))
        story.append(Paragraph(
            xml_escape(f'Môn: {subj_str}  |  Thời gian: {duration_minutes} phút  |  MÃ ĐỀ: {var["exam_code"]}'),
            st_h,
        ))
        story.append(Spacer(1, 5))
        story.append(Paragraph('Họ tên thí sinh: .........................................................  Lớp: ............  SBD: ...............', st_q))
        story.append(Spacer(1, 4))

        for sec_data in var['sections']:
            story.append(Paragraph(xml_escape(sec_data['title']), st_sec))
            for q in sec_data['questions']:
                q_html = f'<b>Câu {q["index"]} ({xml_escape(q["points"])}đ):</b> {markdown_to_reportlab_markup(q["stem"])}'
                story.append(Paragraph(q_html, st_q))
                if q['question_type'] == 'mcq':
                    for ch in q.get('choices', []):
                        story.append(Paragraph(f'<b>{xml_escape(ch["key"])}.</b> {markdown_to_reportlab_markup(ch["text"])}', st_opt))
                elif q['question_type'] == 'true_false':
                    for st in q.get('statements', []):
                        story.append(Paragraph(f'<b>{xml_escape(st["key"])})</b> {markdown_to_reportlab_markup(st["text"])}', st_opt))
                elif q['question_type'] == 'short_answer':
                    story.append(Paragraph('<i>Đáp số: .......................................</i>', st_opt))
                elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
                    for sq in q.get('sub_questions', []):
                        sq_html = f'<b>Câu {q["index"]}.{sq["sub_index"]} ({xml_escape(sq["points"])}đ):</b> {markdown_to_reportlab_markup(sq["stem"])}'
                        story.append(Paragraph(sq_html, st_opt))
                        if sq['question_type'] == 'mcq':
                            for ch in sq.get('choices', []):
                                story.append(Paragraph(f'&nbsp;&nbsp;<b>{xml_escape(ch["key"])}.</b> {markdown_to_reportlab_markup(ch["text"])}', st_opt))
                        elif sq['question_type'] == 'true_false':
                            for st in sq.get('statements', []):
                                story.append(Paragraph(f'&nbsp;&nbsp;<b>{xml_escape(st["key"])})</b> {markdown_to_reportlab_markup(st["text"])}', st_opt))
                        elif sq['question_type'] == 'short_answer':
                            story.append(Paragraph('&nbsp;&nbsp;<i>Đáp số: .......................................</i>', st_opt))

        story.append(Spacer(1, 8))
        story.append(Paragraph('--- HẾT ---', st_h))

    story.append(PageBreak())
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

    doc.build(story)
    return buf.getvalue()


def export_paper_exam_pdf(
    quiz,
    variants,
    *,
    school_name='TRƯỜNG THPT CHUYÊN / CSOJ LMS',
    exam_title='',
    duration_minutes=45,
    use_office_pipeline=True,
):
    """Export shuffled exam variants + consolidated Answer Key into a crisp publication-grade PDF.

    Primary pipeline: Pandoc OMML `.docx` -> LibreOffice headless vector PDF (renders true fractions,
    roots, integrals, matrices, tables, bold/italic, Vietnamese Unicode).
    Fallback pipeline: Unicode-math + Markdown ReportLab PDF if Pandoc or LibreOffice is unavailable.
    """
    if use_office_pipeline:
        docx_bytes = export_paper_exam_docx(
            quiz,
            variants,
            school_name=school_name,
            exam_title=exam_title,
            duration_minutes=duration_minutes,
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
    )
