import io
import os
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse

from django.conf import settings
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Dangerous HTML tags to strip before Pandoc/PDF conversion
DANGEROUS_HTML_RE = re.compile(
    r'<\s*(script|iframe|object|embed|style|form|input|meta|link)\b[^>]*>.*?<\s*/\s*\1\s*>',
    re.IGNORECASE | re.DOTALL,
)
DANGEROUS_SINGLE_TAG_RE = re.compile(
    r'<\s*(script|iframe|object|embed|meta|link|base)\b[^>]*?/?>',
    re.IGNORECASE,
)

# Markdown image & HTML img regexes for SSRF/LFI sanitization
MD_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\(([^)]+)\)')
HTML_IMAGE_RE = re.compile(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\'][^>]*>', re.IGNORECASE)

# DMOJ/VNOJ single-tilde inline math: ~expr~ (not ~~strikethrough~~); tolerates leading/trailing spaces inside ~...~
TILDE_MATH_RE = re.compile(r'(?<!~)~(?!~)([^~\n]+?)(?<!~)~(?!~)')
# Markdown headings missing space after #: e.g. ##Sample input 1 -> ## Sample input 1
MISSING_HEADING_SPACE_RE = re.compile(r'^(#{1,6})([^#\s])')
SAFE_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg'}

# Section header patterns for VOI File I/O normalization & Sample table extraction
INPUT_SECTION_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(?:dữ\s*liệu(?:\s*vào)?|input)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*(.*)$',
    re.IGNORECASE,
)
OUTPUT_SECTION_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(?:kết\s*quả|dữ\s*liệu\s*ra|output)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*(.*)$',
    re.IGNORECASE,
)
REQUIREMENT_LINE_RE = re.compile(
    r'^(?:\*\*)?(yêu\s*cầu)\s*:?(?:\*\*)?\s*:?\s*(.+)$',
    re.IGNORECASE,
)
CONSTRAINTS_HEADER_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(ràng\s*buộc|chấm\s*điểm|giới\s*hạn|subtasks?)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*$',
    re.IGNORECASE,
)
SAMPLE_IN_HEADER_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(?:sample\s*input|ví\s*dụ\s*vào|dữ\s*liệu\s*mẫu|input\s*mẫu|sample\s*in)\s*(\d*)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*$',
    re.IGNORECASE,
)
SAMPLE_OUT_HEADER_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(?:sample\s*output|ví\s*dụ\s*ra|kết\s*quả\s*mẫu|output\s*mẫu|sample\s*out)\s*(\d*)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*$',
    re.IGNORECASE,
)
EXPLANATION_HEADER_RE = re.compile(
    r'^(?:#{1,6}\s*|\*\*)?(?:giải\s*thích|explanation|chú\s*thích(?:\s*ví\s*dụ)?)\s*(?:\*\*)?\s*:?\s*(?:\*\*)?\s*(.*)$',
    re.IGNORECASE,
)
SAMPLE_TABLE_TOKEN_RE = re.compile(r'CSOJ_SAMPLE_TABLE_TOKEN_(\d+)')

# ReportLab Unicode fonts (full Vietnamese + math symbols)
DEJAVU_FONT_DIR = '/usr/share/fonts/truetype/dejavu'
_REPORTLAB_FONTS_REGISTERED = False


def format_vn_points(val) -> str:
    """Format float points using Vietnamese decimal comma, e.g. 7.0 -> '7,0', 6.5 -> '6,5'."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return '0,0'
    if abs(num - round(num)) < 1e-6:
        return f'{int(round(num))},0'
    s = f'{num:.2f}'.rstrip('0').rstrip('.')
    return s.replace('.', ',')


def format_vn_time(seconds) -> str:
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return '1 giây'
    if abs(s - round(s)) < 1e-6:
        return f'{int(round(s))} giây'
    return f'{s:g} giây'.replace('.', ',')


def _resolve_safe_local_image(raw_src: str):
    """
    Resolve an image src ONLY if it maps safely inside MEDIA_ROOT or STATIC_ROOT.
    Blocks file://, SSRF internal IPs, and directory traversal (..).
    Returns local filesystem path or None.
    """
    src = (raw_src or '').strip().strip('"\'')
    if not src:
        return None
    # Split optional markdown title: path "title"
    src = src.split()[0]

    parsed = urlparse(src)
    scheme = (parsed.scheme or '').lower()
    if scheme in ('file', 'ftp', 'gopher', 'javascript', 'data'):
        return None
    if scheme in ('http', 'https'):
        # Allow only if it points to this site's own /media/ or /static/ path
        host = (parsed.hostname or '').lower()
        canonical = (getattr(settings, 'DMOJ_CANONICAL', '') or '').lower()
        allowed_hosts = {h.lower() for h in (getattr(settings, 'ALLOWED_HOSTS', []) or []) if h and h != '*'}
        if canonical:
            allowed_hosts.add(canonical)
        if host not in allowed_hosts:
            return None
        path_part = parsed.path or ''
    else:
        path_part = parsed.path or src

    media_url = (getattr(settings, 'MEDIA_URL', '/media/') or '').rstrip('/')
    static_url = (getattr(settings, 'STATIC_URL', '/static/') or '/static/').rstrip('/')
    media_root = os.path.realpath(getattr(settings, 'MEDIA_ROOT', '') or '')
    static_root = os.path.realpath(getattr(settings, 'STATIC_ROOT', '') or '')

    candidate = None
    allowed_root = None

    # 1. Explicit STATIC_URL prefix (e.g. /static/...)
    if static_url and path_part.startswith(static_url + '/') and static_root:
        rel = path_part[len(static_url) + 1:].lstrip('/')
        candidate = os.path.realpath(os.path.join(static_root, rel))
        allowed_root = static_root
    # 2. Explicit non-root MEDIA_URL prefix (e.g. /media/...)
    elif media_url and path_part.startswith(media_url + '/') and media_root:
        rel = path_part[len(media_url) + 1:].lstrip('/')
        candidate = os.path.realpath(os.path.join(media_root, rel))
        allowed_root = media_root
    # 3. Root MEDIA_URL == '/' (CSOJ Martor uploads at /martor/<uuid>.png -> /var/tmp/media/martor/<uuid>.png)
    elif media_root and (
        media_url == ''
        or path_part.startswith('/martor/')
        or path_part.startswith('/static-upload/')
        or path_part.startswith('/media/')
    ):
        rel = path_part[7:] if path_part.startswith('/media/') else path_part.lstrip('/')
        candidate = os.path.realpath(os.path.join(media_root, rel))
        allowed_root = media_root

    if not candidate or not allowed_root:
        return None
    if not (candidate == allowed_root or candidate.startswith(allowed_root + os.sep)):
        return None
    ext = os.path.splitext(candidate)[1].lower()
    if ext not in SAFE_IMAGE_EXTENSIONS:
        return None
    if os.path.isfile(candidate):
        return candidate
    return None


def _clean_latex_math_expr(expr: str) -> str:
    """Normalize Unicode math symbols and common operators inside LaTeX math for Pandoc OMML."""
    s = (expr or '').strip()
    if not s:
        return ''
    unicode_map = (
        ('≠', r' \neq '),
        ('≤', r' \leq '),
        ('≥', r' \geq '),
        ('×', r' \times '),
        ('±', r' \pm '),
        ('∞', r' \infty '),
        ('·', r' \cdot '),
    )
    for src, dst in unicode_map:
        s = s.replace(src, dst)
    # Normalize bare min(/max(/gcd( -> \min(/\max(/\gcd(
    s = re.sub(r'(?<!\\)\b(min|max|gcd|lcm|log)\s*\(', r'\\\1(', s)
    return s.strip()


def _sanitize_images_in_markdown(text: str) -> str:
    def repl_md(m):
        alt, url = m.group(1), m.group(2)
        local_path = _resolve_safe_local_image(url)
        if local_path:
            return f'![{alt}]({local_path})'
        return f'*[Hình minh họa: {alt or "xem trên hệ thống"}]*'

    def repl_html(m):
        url = m.group(1)
        local_path = _resolve_safe_local_image(url)
        if local_path:
            return f'![]({local_path})'
        return '*[Hình minh họa]*'

    text = MD_IMAGE_RE.sub(repl_md, text)
    text = HTML_IMAGE_RE.sub(repl_html, text)
    return text


def normalize_csoj_markdown(raw_text: str) -> str:
    """
    Convert CSOJ/DMOJ Markdown (including ~inline math~) to clean Pandoc Markdown
    with $...$ math while protecting fenced/inline code blocks and neutralizing XSS/SSRF/LFI.
    """
    if not raw_text:
        return ''
    text = raw_text.replace('\r\n', '\n').replace('\r', '\n')
    text = DANGEROUS_HTML_RE.sub('', text)
    text = DANGEROUS_SINGLE_TAG_RE.sub('', text)
    text = _sanitize_images_in_markdown(text)

    # Process line-by-line to avoid touching fenced code blocks ```...```
    lines = text.split('\n')
    out_lines = []
    in_fence = False
    fence_marker = ''

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith('```') or stripped.startswith('~~~'):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ''
            out_lines.append(line)
            continue

        if in_fence:
            out_lines.append(line)
            continue

        # Normalize whitespace-only lines (e.g. tab-only lines) to true blank lines for Pandoc
        if not line.strip():
            out_lines.append('')
            continue

        # Normalize headings missing a space after '#' (e.g. "##Sample input 1" -> "## Sample input 1")
        line = MISSING_HEADING_SPACE_RE.sub(r'\1 \2', line)

        # Convert ~...~ outside inline backticks `...`
        parts = re.split(r'(`[^`]+`)', line)
        converted = []
        for idx, seg in enumerate(parts):
            if idx % 2 == 1:
                converted.append(seg)
            else:
                # Convert \( ... \) -> $...$ and \[ ... \] -> $$...$$
                seg = re.sub(r'\\\((.+?)\\\)', lambda m: f'${_clean_latex_math_expr(m.group(1))}$', seg)
                seg = re.sub(r'\\\[(.+?)\\\]', lambda m: f'$${_clean_latex_math_expr(m.group(1))}$$', seg)

                def _repl_tilde(m):
                    inner = _clean_latex_math_expr(m.group(1))
                    return f'${inner}$' if inner else m.group(0)

                seg = TILDE_MATH_RE.sub(_repl_tilde, seg)
                converted.append(seg)
        out_lines.append(''.join(converted))

    return '\n'.join(out_lines)


def _apply_voi_file_io_descriptions(md_text: str, input_file: str, output_file: str) -> str:
    """
    When an exam problem uses file I/O (e.g. LIGHT.INP / LIGHT.OUT), rewrite Input/Output
    sections into the official VOI National Exam phrasing:
      ## Dữ liệu
      Vào từ file văn bản LIGHT.INP:
      ...
      ## Kết quả
      Ghi ra file văn bản LIGHT.OUT:
    """
    lines = md_text.split('\n')
    out = []
    in_fence = False
    fence_marker = ''
    i = 0
    n = len(lines)

    def next_nonempty_idx(start_idx):
        j = start_idx
        while j < n and not lines[j].strip():
            j += 1
        return j if j < n else None

    while i < n:
        line = lines[i]
        stripped = line.lstrip()
        if stripped.startswith('```') or stripped.startswith('~~~'):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ''
            out.append(line)
            i += 1
            continue

        if in_fence:
            out.append(line)
            i += 1
            continue

        s = line.strip()

        # Check Input heading ("Dữ liệu:", "## Input", "**Dữ liệu vào:**", etc.)
        m_in = INPUT_SECTION_RE.match(s)
        if m_in and not SAMPLE_IN_HEADER_RE.match(s) and not s.startswith(('*', '-', '+')):
            rest = (m_in.group(1) or '').strip()
            # Ensure we didn't match a long narrative sentence starting with "Dữ liệu đảm bảo..."
            is_heading_like = (
                s.startswith('#')
                or s.startswith('**')
                or ':' in s.split()[0:4][-1]
                or re.match(r'^(?:dữ\s*liệu(?:\s*vào)?|input)\s*:', s, re.IGNORECASE)
                or rest == ''
            )
            if is_heading_like:
                out.append('## Dữ liệu')
                out.append('')
                if rest and re.search(r'vào\s*từ\s*file|đọc\s*từ\s*file|từ\s*tệp', rest, re.IGNORECASE):
                    updated = re.sub(r'[A-Za-z0-9_.-]+\.(?:inp|in)\b', input_file, rest, flags=re.IGNORECASE)
                    out.append(updated)
                else:
                    nxt = next_nonempty_idx(i + 1)
                    if nxt is not None and re.search(r'vào\s*từ\s*file|đọc\s*từ\s*file|từ\s*tệp', lines[nxt], re.IGNORECASE):
                        lines[nxt] = re.sub(r'[A-Za-z0-9_.-]+\.(?:inp|in)\b', input_file, lines[nxt], flags=re.IGNORECASE)
                    else:
                        out.append(f'Vào từ file văn bản {input_file}:')
                    if rest:
                        out.append('')
                        cap_rest = rest[0].upper() + rest[1:] if len(rest) > 1 else rest.upper()
                        out.append(cap_rest)
                out.append('')
                i += 1
                continue

        # Check Output heading ("Kết quả:", "## Output", "**Kết quả:**", etc.)
        m_out = OUTPUT_SECTION_RE.match(s)
        if m_out and not SAMPLE_OUT_HEADER_RE.match(s) and not s.startswith(('*', '-', '+')):
            rest = (m_out.group(1) or '').strip()
            is_heading_like = (
                s.startswith('#')
                or s.startswith('**')
                or re.match(r'^(?:kết\s*quả|dữ\s*liệu\s*ra|output)\s*:', s, re.IGNORECASE)
                or rest == ''
            )
            if is_heading_like:
                out.append('## Kết quả')
                out.append('')
                if rest and re.search(r'ghi\s*ra\s*file|xuất\s*ra\s*file|ra\s*tệp', rest, re.IGNORECASE):
                    updated = re.sub(r'[A-Za-z0-9_.-]+\.(?:out)\b', output_file, rest, flags=re.IGNORECASE)
                    out.append(updated)
                else:
                    nxt = next_nonempty_idx(i + 1)
                    if nxt is not None and re.search(r'ghi\s*ra\s*file|xuất\s*ra\s*file|ra\s*tệp', lines[nxt], re.IGNORECASE):
                        lines[nxt] = re.sub(r'[A-Za-z0-9_.-]+\.(?:out)\b', output_file, lines[nxt], flags=re.IGNORECASE)
                    else:
                        out.append(f'Ghi ra file văn bản {output_file}:')
                    if rest:
                        out.append('')
                        cap_rest = rest[0].upper() + rest[1:] if len(rest) > 1 else rest.upper()
                        out.append(f'* {cap_rest}')
                out.append('')
                i += 1
                continue

        # Bold "Yêu cầu:" inline label matching VOI style
        m_req = REQUIREMENT_LINE_RE.match(s)
        if m_req and not s.startswith('**Yêu cầu'):
            out.append(f'**{m_req.group(1)}:** {m_req.group(2)}')
            i += 1
            continue

        # Normalize standalone "Ràng buộc:" / "Chấm điểm:" to VOI heading
        m_con = CONSTRAINTS_HEADER_RE.match(s)
        if m_con:
            label = m_con.group(1).strip()
            label = label[0].upper() + label[1:] if label else label
            out.append(f'## {label}')
            out.append('')
            i += 1
            continue

        out.append(line)
        i += 1

    return '\n'.join(out)


def _read_code_block_at(lines, start_idx):
    """
    Read a fenced (``` or ~~~) OR 4-space/tab indented code block starting at `start_idx`
    (skipping leading blank lines). Returns (code_str, next_idx) or (None, start_idx).
    """
    n = len(lines)
    j = start_idx
    while j < n and not lines[j].strip():
        j += 1
    if j >= n:
        return None, start_idx

    stripped = lines[j].lstrip()
    if stripped.startswith('```') or stripped.startswith('~~~'):
        marker = stripped[:3]
        j += 1
        code_lines = []
        while j < n and not lines[j].lstrip().startswith(marker):
            code_lines.append(lines[j])
            j += 1
        if j < n:
            j += 1  # consume closing fence
        return '\n'.join(code_lines).rstrip('\n'), j

    if lines[j].startswith('    ') or lines[j].startswith('\t'):
        code_lines = []
        while j < n:
            ln = lines[j]
            if not ln.strip():
                # Peek ahead: keep blank line inside indented block only if another indented line follows
                k = j + 1
                while k < n and not lines[k].strip():
                    k += 1
                if k < n and (lines[k].startswith('    ') or lines[k].startswith('\t')):
                    code_lines.append('')
                    j += 1
                    continue
                break
            if ln.startswith('    '):
                code_lines.append(ln[4:])
                j += 1
            elif ln.startswith('\t'):
                code_lines.append(ln[1:])
                j += 1
            else:
                break
        return '\n'.join(code_lines).rstrip('\n'), j

    return None, start_idx


def _extract_sample_tables(md_text: str, input_header: str, output_header: str, sample_tables: list) -> str:
    """
    Detect consecutive (Sample Input + code block + Sample Output + code block [+ Giải thích])
    blocks and replace them with a VOI-style table token `CSOJ_SAMPLE_TABLE_TOKEN_<idx>`.
    """
    lines = md_text.split('\n')
    n = len(lines)
    out = []
    i = 0

    def _is_boundary_line(s: str) -> bool:
        if not s:
            return False
        return bool(
            s.startswith('#')
            or SAMPLE_IN_HEADER_RE.match(s)
            or SAMPLE_OUT_HEADER_RE.match(s)
            or CONSTRAINTS_HEADER_RE.match(s)
            or INPUT_SECTION_RE.match(s)
            or OUTPUT_SECTION_RE.match(s)
        )

    while i < n:
        s = lines[i].strip()
        if not SAMPLE_IN_HEADER_RE.match(s):
            out.append(lines[i])
            i += 1
            continue

        # Try to consume one or more consecutive sample pairs into one VOI table
        table_rows = []
        cursor = i
        while cursor < n:
            while cursor < n and not lines[cursor].strip():
                cursor += 1
            if cursor >= n or not SAMPLE_IN_HEADER_RE.match(lines[cursor].strip()):
                break

            inp_code, after_in = _read_code_block_at(lines, cursor + 1)
            if inp_code is None:
                break

            j = after_in
            while j < n and not lines[j].strip():
                j += 1
            if j >= n or not SAMPLE_OUT_HEADER_RE.match(lines[j].strip()):
                break

            out_code, after_out = _read_code_block_at(lines, j + 1)
            if out_code is None:
                break

            # Optional Giải thích / Explanation immediately following Sample output
            exp_lines = []
            k = after_out
            while k < n and not lines[k].strip():
                k += 1
            if k < n:
                m_exp = EXPLANATION_HEADER_RE.match(lines[k].strip())
                if m_exp:
                    first_inline = (m_exp.group(1) or '').strip()
                    if first_inline:
                        exp_lines.append(first_inline)
                    k += 1
                    while k < n:
                        ln_s = lines[k].strip()
                        if _is_boundary_line(ln_s):
                            break
                        if ln_s:
                            exp_lines.append(ln_s)
                        k += 1
                    after_out = k

            table_rows.append({
                'input': inp_code,
                'output': out_code,
                'explanation': '\n'.join(exp_lines).strip(),
            })
            cursor = after_out

        if table_rows:
            tok_idx = len(sample_tables)
            sample_tables.append({
                'input_header': input_header,
                'output_header': output_header,
                'rows': table_rows,
            })
            out.append('')
            out.append('## Ví dụ')
            out.append('')
            out.append(f'CSOJ_SAMPLE_TABLE_TOKEN_{tok_idx}')
            out.append('')
            i = cursor
        else:
            out.append(lines[i])
            i += 1

    return '\n'.join(out)


def _set_rfonts(rPr, font_name: str = 'Times New Roman'):
    """Explicitly set ascii/hAnsi/cs/eastAsia font and strip Word theme font overrides (Calibri)."""
    existing = rPr.find(qn('w:rFonts'))
    if existing is not None:
        rPr.remove(existing)
    rfonts = parse_xml(
        f'<w:rFonts {nsdecls("w")} '
        f'w:ascii="{font_name}" w:hAnsi="{font_name}" '
        f'w:cs="{font_name}" w:eastAsia="{font_name}"/>'
    )
    rPr.insert(0, rfonts)


def _force_style_font(style, font_name: str = 'Times New Roman', size_pt=None, bold=None, color_rgb=None):
    style.font.name = font_name
    if size_pt is not None:
        style.font.size = Pt(size_pt)
    if bold is not None:
        style.font.bold = bold
    if color_rgb is not None:
        style.font.color.rgb = color_rgb
    rPr = style.element.get_or_add_rPr()
    _set_rfonts(rPr, font_name)


def _force_run_font(run, font_name: str = 'Times New Roman'):
    run.font.name = font_name
    rPr = run._r.get_or_add_rPr()
    _set_rfonts(rPr, font_name)


def _add_xml_field(paragraph, field_name: str, font_name='Times New Roman', font_size=10.5, bold=False, italic=False):
    """Insert a native Word dynamic field such as PAGE or NUMPAGES."""
    run = paragraph.add_run()
    run.font.name = font_name
    run.font.size = Pt(font_size)
    run.bold = bold
    run.italic = italic

    fld_begin = OxmlElement('w:fldChar')
    fld_begin.set(qn('w:fldCharType'), 'begin')
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = f' {field_name} '
    fld_sep = OxmlElement('w:fldChar')
    fld_sep.set(qn('w:fldCharType'), 'separate')
    fld_end = OxmlElement('w:fldChar')
    fld_end.set(qn('w:fldCharType'), 'end')

    r = run._r
    r.append(fld_begin)
    r.append(instr)
    r.append(fld_sep)
    r.append(fld_end)
    return run


def _set_cell_borders(cell, color='000000', sz='4', val='single'):
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = parse_xml(
        f'<w:tcBorders {nsdecls("w")}>'
        f'<w:top w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'</w:tcBorders>'
    )
    existing = tcPr.find(qn('w:tcBorders'))
    if existing is not None:
        tcPr.remove(existing)
    tcPr.append(tcBorders)


def _set_table_no_borders(table):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:left w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '</w:tblBorders>'
    )
    existing = tblPr.find(qn('w:tblBorders'))
    if existing is not None:
        tblPr.remove(existing)
    tblPr.append(borders)


def _set_table_grid_borders(table, color='000000', sz='4'):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        '</w:tblBorders>'
    )
    existing = tblPr.find(qn('w:tblBorders'))
    if existing is not None:
        tblPr.remove(existing)
    tblPr.append(borders)


def _set_cell_margins(cell, top=60, bottom=60, left=100, right=100):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        '</w:tcMar>'
    )
    existing = tcPr.find(qn('w:tcMar'))
    if existing is not None:
        tcPr.remove(existing)
    tcPr.append(tcMar)


def _set_cell_shading(cell, fill_hex: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    existing = tcPr.find(qn('w:shd'))
    if existing is not None:
        tcPr.remove(existing)
    tcPr.append(shd)


def _create_voi_reference_docx(ref_path: str):
    """Build a clean A4 VOI reference .docx for Pandoc so all body styles & page footers match."""
    doc = Document()
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(1.8)
        section.bottom_margin = Cm(1.8)
        section.left_margin = Cm(2.0)
        section.right_margin = Cm(1.8)
        section.footer_distance = Cm(1.0)

        # Page footer: right-aligned "1 / 5"
        footer = section.footer
        fp = footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        fp.paragraph_format.space_before = Pt(0)
        fp.paragraph_format.space_after = Pt(0)
        _add_xml_field(fp, 'PAGE', font_size=10.5)
        sep_run = fp.add_run(' / ')
        sep_run.font.name = 'Times New Roman'
        sep_run.font.size = Pt(10.5)
        _add_xml_field(fp, 'NUMPAGES', font_size=10.5)

    # Normal & Heading styles: enforce true Times New Roman (strip Calibri theme overrides!)
    normal = doc.styles['Normal']
    _force_style_font(normal, 'Times New Roman', size_pt=11.5, color_rgb=RGBColor(0, 0, 0))
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.space_after = Pt(4)

    for level, size in [(1, 14), (2, 12), (3, 11.5), (4, 11.5)]:
        h_name = f'Heading {level}'
        if h_name in doc.styles:
            h = doc.styles[h_name]
            _force_style_font(h, 'Times New Roman', size_pt=size, bold=True, color_rgb=RGBColor(0, 0, 0))
            h.paragraph_format.space_before = Pt(10 if level == 1 else 6)
            h.paragraph_format.space_after = Pt(4)

    for extra_style in ('Title', 'Subtitle', 'List Paragraph', 'Body Text', 'First Paragraph', 'Compact'):
        if extra_style in doc.styles:
            _force_style_font(doc.styles[extra_style], 'Times New Roman', color_rgb=RGBColor(0, 0, 0))

    doc.save(ref_path)


def _insert_voi_front_matter(doc: Document, paper, exam_problems, is_editorial: bool = False):
    """
    Prepend the official VOI 2-column header, TỔNG QUAN ĐỀ THI table, and general notes
    at the very beginning of the Pandoc-generated Document while preserving all OMML math & images.
    """
    body = doc.element.body
    first_body_elem = body[0] if len(body) > 0 else None

    # Helper to create elements at end of doc then move them before `first_body_elem`
    new_elems = []

    def track(obj):
        new_elems.append(obj._element)
        return obj

    # 1. Two-column official VOI header table
    hdr_table = track(doc.add_table(rows=1, cols=2))
    hdr_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    hdr_table.autofit = False
    _set_table_no_borders(hdr_table)

    left_cell = hdr_table.cell(0, 0)
    right_cell = hdr_table.cell(0, 1)
    left_cell.width = Cm(7.2)
    right_cell.width = Cm(10.0)
    left_cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    right_cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    _set_cell_margins(left_cell, top=20, bottom=40, left=40, right=80)
    _set_cell_margins(right_cell, top=20, bottom=40, left=80, right=40)

    # Left column: Governing Org + Subordinate Org / Label
    lp1 = left_cell.paragraphs[0]
    lp1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    lp1.paragraph_format.space_after = Pt(2)
    r = lp1.add_run((paper.governing_org or 'SỞ GIÁO DỤC VÀ ĐÀO TẠO').strip().upper())
    r.font.name = 'Times New Roman'
    r.font.size = Pt(11)

    lp2 = left_cell.add_paragraph()
    lp2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    lp2.paragraph_format.space_before = Pt(4)
    lp2.paragraph_format.space_after = Pt(2)
    label_txt = (paper.subordinate_org or 'ĐỀ THI CHÍNH THỨC').strip().upper()
    if is_editorial:
        label_txt = f'ĐÁP ÁN - {label_txt}'
    r2 = lp2.add_run(label_txt)
    r2.font.name = 'Times New Roman'
    r2.font.size = Pt(11)
    r2.bold = True

    lp3 = left_cell.add_paragraph()
    lp3.alignment = WD_ALIGN_PARAGRAPH.CENTER
    lp3.paragraph_format.space_before = Pt(0)
    lp3.paragraph_format.space_after = Pt(0)
    r3 = lp3.add_run('─────────────')
    r3.font.name = 'Times New Roman'
    r3.font.size = Pt(9)

    # Right column: Exam Title, Subtitle, Subject, Duration, Date, Page/Problem Count
    rp1 = right_cell.paragraphs[0]
    rp1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rp1.paragraph_format.space_after = Pt(2)
    rt1 = rp1.add_run(paper.effective_exam_title.upper())
    rt1.font.name = 'Times New Roman'
    rt1.font.size = Pt(11.5)
    rt1.bold = True

    if paper.exam_subtitle and paper.exam_subtitle.strip():
        rp2 = right_cell.add_paragraph()
        rp2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        rp2.paragraph_format.space_after = Pt(4)
        rt2 = rp2.add_run(paper.exam_subtitle.strip().upper())
        rt2.font.name = 'Times New Roman'
        rt2.font.size = Pt(11)
        rt2.bold = True

    # Meta lines inside right cell
    meta_p = right_cell.add_paragraph()
    meta_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    meta_p.paragraph_format.left_indent = Cm(0.8)
    meta_p.paragraph_format.space_before = Pt(4)
    meta_p.paragraph_format.space_after = Pt(2)
    meta_p.paragraph_format.line_spacing = 1.15

    r_sub = meta_p.add_run(f'Môn: {(paper.subject_name or "TIN HỌC").strip().upper()}\n')
    r_sub.font.name = 'Times New Roman'
    r_sub.font.size = Pt(11)
    r_sub.bold = True

    if not is_editorial and paper.duration_text:
        dur_txt = paper.duration_text.strip()
        r_d1 = meta_p.add_run('Thời gian: ')
        r_d1.font.name = 'Times New Roman'
        r_d1.font.size = Pt(11)
        if '(' in dur_txt and ')' in dur_txt:
            before_p, rest_p = dur_txt.split('(', 1)
            r_d2 = meta_p.add_run(before_p)
            r_d2.font.name = 'Times New Roman'
            r_d2.font.size = Pt(11)
            r_d3 = meta_p.add_run('(' + rest_p + '\n')
            r_d3.font.name = 'Times New Roman'
            r_d3.font.size = Pt(11)
            r_d3.italic = True
        else:
            r_d2 = meta_p.add_run(dur_txt + '\n')
            r_d2.font.name = 'Times New Roman'
            r_d2.font.size = Pt(11)

    if paper.effective_date_label:
        r_dt = meta_p.add_run(paper.effective_date_label + '\n')
        r_dt.font.name = 'Times New Roman'
        r_dt.font.size = Pt(11)

    prefix_count = 'Đáp án gồm ' if is_editorial else 'Đề thi gồm '
    r_c1 = meta_p.add_run(prefix_count)
    r_c1.font.name = 'Times New Roman'
    r_c1.font.size = Pt(11)
    r_c1.italic = True
    _add_xml_field(meta_p, 'NUMPAGES', font_size=11, italic=True)
    r_c2 = meta_p.add_run(f' trang, {len(exam_problems):02d} bài')
    r_c2.font.name = 'Times New Roman'
    r_c2.font.size = Pt(11)
    r_c2.italic = True

    # 2. Section Title: TỔNG QUAN ĐỀ THI
    p_ov_title = track(doc.add_paragraph())
    p_ov_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_ov_title.paragraph_format.space_before = Pt(10)
    p_ov_title.paragraph_format.space_after = Pt(6)
    r_ov = p_ov_title.add_run('TỔNG QUAN ĐỀ THI')
    r_ov.font.name = 'Times New Roman'
    r_ov.font.size = Pt(12.5)
    r_ov.bold = True

    # 3. Overview Table (matching exact VOI columns)
    ov_table = track(doc.add_table(rows=1 + len(exam_problems), cols=7))
    ov_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    ov_table.autofit = False
    _set_table_grid_borders(ov_table, color='000000', sz='4')

    col_widths = [Cm(1.4), Cm(3.5), Cm(2.5), Cm(2.9), Cm(3.0), Cm(1.9), Cm(2.0)]
    headers = ['', 'Tiêu đề', 'File nộp', 'File dữ liệu', 'File kết quả', 'Thời gian', 'Bộ nhớ']

    for c_idx, h_text in enumerate(headers):
        cell = ov_table.cell(0, c_idx)
        cell.width = col_widths[c_idx]
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(cell, top=55, bottom=55, left=60, right=60)
        _set_cell_shading(cell, 'F2F4F7')
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(h_text)
        run.font.name = 'Times New Roman'
        run.font.size = Pt(10.5)
        run.bold = True

    for idx, ep in enumerate(exam_problems, start=1):
        code_upper = ep.effective_code_upper
        row_vals = [
            (f'Bài {idx}', 'Times New Roman', True, WD_ALIGN_PARAGRAPH.CENTER),
            (ep.effective_title, 'Times New Roman', False, WD_ALIGN_PARAGRAPH.LEFT),
            (f'{code_upper}.*', 'Courier New', True, WD_ALIGN_PARAGRAPH.CENTER),
            (ep.effective_input_file, 'Courier New', True, WD_ALIGN_PARAGRAPH.CENTER),
            (ep.effective_output_file, 'Courier New', True, WD_ALIGN_PARAGRAPH.CENTER),
            (format_vn_time(ep.effective_time_limit), 'Times New Roman', False, WD_ALIGN_PARAGRAPH.CENTER),
            (f'{ep.effective_memory_mb} MB', 'Times New Roman', False, WD_ALIGN_PARAGRAPH.CENTER),
        ]
        for c_idx, (val, fname, is_bold, align) in enumerate(row_vals):
            cell = ov_table.cell(idx, c_idx)
            cell.width = col_widths[c_idx]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_margins(cell, top=45, bottom=45, left=60, right=60)
            p = cell.paragraphs[0]
            p.alignment = align
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(val)
            run.font.name = fname
            run.font.size = Pt(10 if fname == 'Courier New' else 10.5)
            run.bold = is_bold

    # 4. General notes (bullet list)
    notes_lines = [ln.strip().lstrip('•-*').strip() for ln in (paper.general_notes or '').splitlines() if ln.strip()]
    if notes_lines:
        sp = track(doc.add_paragraph())
        sp.paragraph_format.space_before = Pt(4)
        sp.paragraph_format.space_after = Pt(0)
        for ln in notes_lines:
            bp = track(doc.add_paragraph())
            bp.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            bp.paragraph_format.left_indent = Cm(0.7)
            bp.paragraph_format.first_line_indent = Cm(-0.35)
            bp.paragraph_format.space_before = Pt(2)
            bp.paragraph_format.space_after = Pt(2)
            bp.paragraph_format.line_spacing = 1.15
            rb = bp.add_run('•  ')
            rb.font.name = 'Times New Roman'
            rb.font.size = Pt(11)
            rb.bold = True
            rt = bp.add_run(ln)
            rt.font.name = 'Times New Roman'
            rt.font.size = Pt(11)

    if not is_editorial:
        intro_p = track(doc.add_paragraph())
        intro_p.paragraph_format.space_before = Pt(8)
        intro_p.paragraph_format.space_after = Pt(6)
        r_in = intro_p.add_run('Hãy lập trình giải các bài toán sau:')
        r_in.font.name = 'Times New Roman'
        r_in.font.size = Pt(11.5)
        r_in.italic = True

    # Move all prepended elements before the original first element of body
    if first_body_elem is not None:
        for elem in new_elems:
            first_body_elem.addprevious(elem)


def _append_voi_ending(doc: Document, paper, is_editorial: bool = False):
    """Append '---------- HẾT ----------' and exam footer notes to the end of the Document."""
    p_end = doc.add_paragraph()
    p_end.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_end.paragraph_format.space_before = Pt(14)
    p_end.paragraph_format.space_after = Pt(6)
    r = p_end.add_run('- - - - - - - - - - - -  HẾT  - - - - - - - - - - - -')
    r.font.name = 'Times New Roman'
    r.font.size = Pt(11)
    r.bold = True

    if not is_editorial and paper.footer_notes:
        for ln in paper.footer_notes.splitlines():
            s = ln.strip()
            if not s:
                continue
            fp = doc.add_paragraph()
            fp.alignment = WD_ALIGN_PARAGRAPH.LEFT
            fp.paragraph_format.space_before = Pt(1)
            fp.paragraph_format.space_after = Pt(2)
            rf = fp.add_run(s)
            rf.font.name = 'Times New Roman'
            rf.font.size = Pt(11)
            rf.italic = True


def _style_code_paragraph(paragraph):
    """Apply crisp VOI monospace box styling (Courier New + subtle fill + border) to code paragraphs."""
    pPr = paragraph._p.get_or_add_pPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="F6F8FA"/>')
    existing_shd = pPr.find(qn('w:shd'))
    if existing_shd is not None:
        pPr.remove(existing_shd)
    pPr.append(shd)

    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        '<w:top w:val="single" w:sz="4" w:space="3" w:color="D0D7DE"/>'
        '<w:left w:val="single" w:sz="4" w:space="6" w:color="D0D7DE"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="3" w:color="D0D7DE"/>'
        '<w:right w:val="single" w:sz="4" w:space="6" w:color="D0D7DE"/>'
        '</w:pBdr>'
    )
    existing_bdr = pPr.find(qn('w:pBdr'))
    if existing_bdr is not None:
        pPr.remove(existing_bdr)
    pPr.append(pBdr)

    paragraph.paragraph_format.space_before = Pt(1)
    paragraph.paragraph_format.space_after = Pt(2)
    paragraph.paragraph_format.line_spacing = 1.05
    paragraph.paragraph_format.left_indent = Cm(0.3)
    paragraph.paragraph_format.right_indent = Cm(0.3)
    for run in paragraph.runs:
        run.font.name = 'Courier New'
        run.font.size = Pt(10)


def _constrain_paragraph_images(paragraph, max_width_cm: float = 15.0):
    """Center images embedded by Pandoc and cap oversized images to fit A4 margins cleanly."""
    drawings = paragraph._p.findall('.//' + qn('w:drawing'))
    if not drawings:
        return
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(4)
    max_emu = int(max_width_cm * 360000)
    for drw in drawings:
        for extent in drw.findall('.//' + qn('wp:extent')):
            try:
                cx = int(extent.get('cx', '0'))
                cy = int(extent.get('cy', '0'))
            except ValueError:
                continue
            if cx > max_emu and cx > 0:
                ratio = max_emu / float(cx)
                new_cx = str(max_emu)
                new_cy = str(max(1, int(cy * ratio)))
                extent.set('cx', new_cx)
                extent.set('cy', new_cy)
                for ext2 in drw.findall('.//' + qn('a:ext')):
                    ext2.set('cx', new_cx)
                    ext2.set('cy', new_cy)


def _replace_sample_table_tokens_in_docx(doc: Document, sample_tables: list):
    """Replace CSOJ_SAMPLE_TABLE_TOKEN_k placeholder paragraphs with native VOI Sample Tables."""
    if not sample_tables:
        return

    for p in list(doc.paragraphs):
        m = SAMPLE_TABLE_TOKEN_RE.search(p.text or '')
        if not m:
            continue
        idx = int(m.group(1))
        if idx < 0 or idx >= len(sample_tables):
            continue
        spec = sample_tables[idx]
        rows_data = spec.get('rows') or []
        if not rows_data:
            continue

        has_exp = any(bool((r.get('explanation') or '').strip()) for r in rows_data)
        ncols = 3 if has_exp else 2
        col_widths = [Cm(3.6), Cm(3.1), Cm(10.5)] if has_exp else [Cm(8.6), Cm(8.6)]
        headers = (
            [spec['input_header'], spec['output_header'], 'Giải thích']
            if has_exp
            else [spec['input_header'], spec['output_header']]
        )

        tbl = doc.add_table(rows=1 + len(rows_data), cols=ncols)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.autofit = False
        _set_table_grid_borders(tbl, color='000000', sz='4')

        # Header row
        for c_idx, h_txt in enumerate(headers):
            cell = tbl.cell(0, c_idx)
            cell.width = col_widths[c_idx]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_margins(cell, top=50, bottom=50, left=80, right=80)
            _set_cell_shading(cell, 'F4F6F8')
            hp = cell.paragraphs[0]
            hp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            hp.paragraph_format.space_before = Pt(0)
            hp.paragraph_format.space_after = Pt(0)
            hr = hp.add_run(h_txt)
            is_io_hdr = (c_idx < 2 and '.' in h_txt)
            _force_run_font(hr, 'Courier New' if is_io_hdr else 'Times New Roman')
            hr.font.size = Pt(10 if is_io_hdr else 10.5)
            hr.bold = True

        # Data rows
        for r_idx, row_item in enumerate(rows_data, start=1):
            # Col 0: Input, Col 1: Output (Courier New 10pt, preserving exact lines)
            for c_idx, key in ((0, 'input'), (1, 'output')):
                cell = tbl.cell(r_idx, c_idx)
                cell.width = col_widths[c_idx]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                _set_cell_margins(cell, top=50, bottom=50, left=80, right=80)
                cp = cell.paragraphs[0]
                cp.alignment = WD_ALIGN_PARAGRAPH.LEFT
                cp.paragraph_format.space_before = Pt(0)
                cp.paragraph_format.space_after = Pt(0)
                cp.paragraph_format.line_spacing = 1.05
                val = row_item.get(key) or ''
                cr = cp.add_run(val)
                _force_run_font(cr, 'Courier New')
                cr.font.size = Pt(10)

            # Optional Col 2: Giải thích (Times New Roman 11pt)
            if has_exp:
                cell = tbl.cell(r_idx, 2)
                cell.width = col_widths[2]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                _set_cell_margins(cell, top=50, bottom=50, left=90, right=90)
                exp_text = _latex_to_readable_unicode(row_item.get('explanation') or '')
                exp_lines = [ln.strip() for ln in exp_text.splitlines() if ln.strip()]
                if not exp_lines:
                    exp_lines = ['']
                for l_i, ln in enumerate(exp_lines):
                    ep_p = cell.paragraphs[0] if l_i == 0 else cell.add_paragraph()
                    ep_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                    ep_p.paragraph_format.space_before = Pt(0)
                    ep_p.paragraph_format.space_after = Pt(2)
                    ep_p.paragraph_format.line_spacing = 1.15
                    er = ep_p.add_run(ln)
                    _force_run_font(er, 'Times New Roman')
                    er.font.size = Pt(11)

        # Move table right before placeholder paragraph and delete placeholder
        p._element.addprevious(tbl._element)
        p._element.getparent().remove(p._element)


def _style_pandoc_body_tables(doc: Document, sample_tables: list = None):
    """
    Post-process Pandoc-generated body:
      - Replace sample table tokens with native VOI Sample Tables
      - Crisp black/gray borders on sample/subtask tables
      - Enforce true Times New Roman on ALL headings & body runs (strip Calibri theme font)
      - VOI styling on problem title headings ("Bài 1. Tên bài" bold + "(7,0 điểm)" regular)
      - Boxed monospace styling on remaining code blocks
      - Centered & margin-constrained embedded images
      - Compact Vietnamese bullet list indentation
    """
    _replace_sample_table_tokens_in_docx(doc, sample_tables or [])

    # Enforce true Times New Roman on all document styles too (Pandoc may inject styles from its template)
    for st in doc.styles:
        try:
            st_name = st.name or ''
            if st_name in ('Source Code', 'Code', 'Verbatim Char', 'Preformatted Text'):
                _force_style_font(st, 'Courier New')
            elif st.type in (1, 2):  # PARAGRAPH or CHARACTER style
                _force_style_font(st, 'Times New Roman')
        except Exception:
            continue

    # Skip first 2 tables (header table + overview table)
    for tbl in doc.tables[2:]:
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_grid_borders(tbl, color='000000', sz='4')
        for row_idx, row in enumerate(tbl.rows):
            for cell in row.cells:
                _set_cell_margins(cell, top=45, bottom=45, left=80, right=80)
                if row_idx == 0:
                    _set_cell_shading(cell, 'F4F6F8')

    for p in doc.paragraphs:
        style_name = (p.style.name if p.style else '') or ''
        is_code_p = style_name in ('Source Code', 'Code', 'Preformatted Text')
        if is_code_p:
            _style_code_paragraph(p)
        else:
            # Format VOI problem title heading: "Bài 1. Tên bài" bold + " (7,0 điểm)" regular Times New Roman
            if style_name == 'Heading 1' and re.match(r'^Bài\s+\d+\..+\(.+điểm\)\s*$', (p.text or '').strip()):
                full_t = p.text.strip()
                m_pts = re.match(r'^(Bài\s+\d+\.\s+.+?)(\s*\([^)]+điểm\))\s*$', full_t)
                if m_pts:
                    for r in list(p.runs):
                        r._r.getparent().remove(r._r)
                    r_title = p.add_run(m_pts.group(1))
                    _force_run_font(r_title, 'Times New Roman')
                    r_title.font.size = Pt(14)
                    r_title.bold = True
                    r_title.font.color.rgb = RGBColor(0, 0, 0)

                    r_pts = p.add_run(m_pts.group(2))
                    _force_run_font(r_pts, 'Times New Roman')
                    r_pts.font.size = Pt(13.5)
                    r_pts.bold = False
                    r_pts.font.color.rgb = RGBColor(0, 0, 0)
            else:
                for run in p.runs:
                    r_style = (run.style.name if run.style else '') or ''
                    if r_style in ('Verbatim Char', 'Code Char') or (run.font.name or '').lower() in ('courier new', 'consolas', 'monospace'):
                        _force_run_font(run, 'Courier New')
                    else:
                        _force_run_font(run, 'Times New Roman')

        _constrain_paragraph_images(p, max_width_cm=15.0)

        # Tighten Pandoc bullet/numbered list indent (avoid huge gap after bullet)
        pPr = p._p.find(qn('w:pPr'))
        if pPr is not None and pPr.find(qn('w:numPr')) is not None:
            p.paragraph_format.left_indent = Cm(0.85)
            p.paragraph_format.first_line_indent = Cm(-0.35)
            p.paragraph_format.space_before = Pt(1.5)
            p.paragraph_format.space_after = Pt(2)


def _build_problems_markdown(exam_problems, is_editorial: bool = False):
    """
    Assemble clean VOI Markdown for all problems (or their CSOJ solutions/editorials).
    Returns (markdown_text, sample_tables_list).
    """
    blocks = []
    sample_tables = []

    for idx, ep in enumerate(exam_problems, start=1):
        pts_str = format_vn_points(ep.max_points)
        heading = f'# Bài {idx}. {ep.effective_title} ({pts_str} điểm)'
        blocks.append(heading)

        if is_editorial:
            sol = getattr(ep.problem, 'solution', None)
            if sol and (sol.content or '').strip():
                blocks.append(normalize_csoj_markdown(sol.content))
            else:
                blocks.append(
                    f'*Bài `{ep.effective_code_upper}` chưa có hướng dẫn giải (Editorial) trên CSOJ. '
                    f'Vui lòng tham khảo mã nguồn chuẩn trong thư mục `02_Code_Chuan/`.*'
                )
        else:
            desc = normalize_csoj_markdown(ep.problem.description or '')
            if not desc.strip():
                desc = '*Nội dung đề bài trống.*'
            else:
                uses_file_io = bool(getattr(ep, 'uses_file_io', False))
                if uses_file_io:
                    desc = _apply_voi_file_io_descriptions(
                        desc,
                        input_file=ep.effective_input_file,
                        output_file=ep.effective_output_file,
                    )
                    inp_hdr = ep.effective_input_file
                    out_hdr = ep.effective_output_file
                else:
                    inp_hdr = 'Sample Input'
                    out_hdr = 'Sample Output'
                desc = _extract_sample_tables(desc, inp_hdr, out_hdr, sample_tables)
            blocks.append(desc)
        blocks.append('')  # clean blank line between problems

    return '\n\n'.join(blocks), sample_tables


def build_voi_docx(paper, exam_problems, output_docx_path: str, is_editorial: bool = False) -> str:
    """
    Generate a VOI-formatted Microsoft Word (.docx) exam paper or editorial using:
      1. Pandoc 3.x for native OMML Word Equations + Markdown/Tables/Images
      2. python-docx for exact VOI 2-column header, overview table, sample tables, Times New Roman, and ending
    """
    pandoc_bin = shutil.which('pandoc')
    md_content, sample_tables = _build_problems_markdown(exam_problems, is_editorial=is_editorial)

    with tempfile.TemporaryDirectory(prefix='csoj_docx_') as tmpdir:
        ref_docx = os.path.join(tmpdir, 'voi_ref.docx')
        _create_voi_reference_docx(ref_docx)

        if pandoc_bin:
            md_path = os.path.join(tmpdir, 'body.md')
            body_docx = os.path.join(tmpdir, 'body.docx')
            with open(md_path, 'w', encoding='utf-8') as f:
                f.write(md_content)

            cmd = [
                pandoc_bin,
                md_path,
                '--from=markdown+tex_math_dollars+pipe_tables+grid_tables+fenced_code_blocks+raw_html',
                '--to=docx',
                f'--reference-doc={ref_docx}',
                '-o',
                body_docx,
            ]
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode != 0 or not os.path.isfile(body_docx):
                raise RuntimeError(f'Pandoc chuyển đổi DOCX thất bại: {proc.stderr[:500]}')
            doc = Document(body_docx)
        else:
            # Pure python-docx fallback if pandoc is unavailable
            doc = Document(ref_docx)
            for line in md_content.splitlines():
                p = doc.add_paragraph(line)
                p.paragraph_format.space_after = Pt(3)

        _insert_voi_front_matter(doc, paper, exam_problems, is_editorial=is_editorial)
        _style_pandoc_body_tables(doc, sample_tables=sample_tables)
        _append_voi_ending(doc, paper, is_editorial=is_editorial)

        os.makedirs(os.path.dirname(output_docx_path), exist_ok=True)
        doc.save(output_docx_path)

    return output_docx_path


def _register_reportlab_fonts():
    global _REPORTLAB_FONTS_REGISTERED
    if _REPORTLAB_FONTS_REGISTERED:
        return
    mapping = [
        ('DejaVuSerif', 'DejaVuSerif.ttf'),
        ('DejaVuSerif-Bold', 'DejaVuSerif-Bold.ttf'),
        ('DejaVuSans', 'DejaVuSans.ttf'),
        ('DejaVuSans-Bold', 'DejaVuSans-Bold.ttf'),
        ('DejaVuSansMono', 'DejaVuSansMono.ttf'),
        ('DejaVuSansMono-Bold', 'DejaVuSansMono-Bold.ttf'),
    ]
    for name, fname in mapping:
        fpath = os.path.join(DEJAVU_FONT_DIR, fname)
        if os.path.isfile(fpath):
            pdfmetrics.registerFont(TTFont(name, fpath))
    _REPORTLAB_FONTS_REGISTERED = True


def _latex_to_readable_unicode(text: str) -> str:
    """Best-effort conversion of common LaTeX math macros to crisp Unicode for ReportLab fallback."""
    replacements = [
        (r'\leq', '≤'), (r'\le', '≤'), (r'\geq', '≥'), (r'\ge', '≥'),
        (r'\neq', '≠'), (r'\ne', '≠'), (r'\times', '×'), (r'\cdot', '·'),
        (r'\ldots', '…'), (r'\dots', '…'), (r'\infty', '∞'), (r'\pm', '±'),
        (r'\forall', '∀'), (r'\exists', '∃'), (r'\in', '∈'), (r'\notin', '∉'),
        (r'\subseteq', '⊆'), (r'\subset', '⊂'), (r'\cup', '∪'), (r'\cap', '∩'),
        (r'\sum', '∑'), (r'\prod', '∏'), (r'\sqrt', '√'), (r'\rightarrow', '→'),
        (r'\to', '→'), (r'\leftarrow', '←'), (r'\leftrightarrow', '↔'),
        (r'\alpha', 'α'), (r'\beta', 'β'), (r'\gamma', 'γ'), (r'\delta', 'δ'),
        (r'\pi', 'π'), (r'\equiv', '≡'), (r'\approx', '≈'), (r'\bmod', ' mod '),
        (r'\mod', ' mod '), (r'\left', ''), (r'\right', ''),
    ]
    # Remove $$ and $ wrappers after replacing macros
    def clean_math(m):
        expr = m.group(1)
        for src, dst in replacements:
            expr = expr.replace(src, dst)
        expr = re.sub(r'\\text\{([^}]*)\}', r'\1', expr)
        expr = re.sub(r'\\mathrm\{([^}]*)\}', r'\1', expr)
        expr = re.sub(r'\\frac\{([^}]*)\}\{([^}]*)\}', r'(\1)/(\2)', expr)
        expr = expr.replace('{', '').replace('}', '')
        return expr

    text = re.sub(r'\$\$(.+?)\$\$', clean_math, text, flags=re.DOTALL)
    text = re.sub(r'\$([^$\n]+?)\$', clean_math, text)
    return text


def _escape_rl_xml(text: str) -> str:
    return (
        (text or '')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
    )


def _inline_md_to_rl(text: str) -> str:
    """Convert basic inline Markdown (**bold**, *italic*, `code`) into ReportLab Paragraph XML."""
    text = _latex_to_readable_unicode(text)
    escaped = _escape_rl_xml(text)
    escaped = re.sub(r'`([^`]+)`', r'<font name="DejaVuSansMono" size="9.5">\1</font>', escaped)
    escaped = re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', escaped)
    escaped = re.sub(r'(?<!\*)\*([^*]+)\*(?!\*)', r'<i>\1</i>', escaped)
    return escaped


def _build_pdf_with_reportlab(paper, exam_problems, output_pdf_path: str, is_editorial: bool = False):
    """
    Pure-Python Vietnamese VOI-style PDF fallback using ReportLab + DejaVu Serif/Mono
    so PDF generation works cleanly even before LibreOffice is installed on the host.
    """
    _register_reportlab_fonts()
    serif = 'DejaVuSerif' if 'DejaVuSerif' in pdfmetrics.getRegisteredFontNames() else 'Helvetica'
    serif_b = 'DejaVuSerif-Bold' if 'DejaVuSerif-Bold' in pdfmetrics.getRegisteredFontNames() else 'Helvetica-Bold'
    mono = 'DejaVuSansMono' if 'DejaVuSansMono' in pdfmetrics.getRegisteredFontNames() else 'Courier'
    mono_b = 'DejaVuSansMono-Bold' if 'DejaVuSansMono-Bold' in pdfmetrics.getRegisteredFontNames() else 'Courier-Bold'

    s_norm = ParagraphStyle('VoiNorm', fontName=serif, fontSize=10.5, leading=14.5, alignment=TA_JUSTIFY, spaceAfter=4)
    s_center = ParagraphStyle('VoiCenter', fontName=serif, fontSize=10.5, leading=13.5, alignment=TA_CENTER, spaceAfter=2)
    s_center_b = ParagraphStyle('VoiCenterB', fontName=serif_b, fontSize=10.5, leading=13.5, alignment=TA_CENTER, spaceAfter=2)
    s_meta = ParagraphStyle('VoiMeta', fontName=serif, fontSize=10, leading=13.5, alignment=TA_LEFT, leftIndent=16, spaceAfter=2)
    s_ov_title = ParagraphStyle('VoiOv', fontName=serif_b, fontSize=12, leading=16, alignment=TA_CENTER, spaceBefore=10, spaceAfter=6)
    s_h1 = ParagraphStyle('VoiH1', fontName=serif_b, fontSize=12.5, leading=16, spaceBefore=10, spaceAfter=4)
    s_h2 = ParagraphStyle('VoiH2', fontName=serif_b, fontSize=11, leading=15, spaceBefore=6, spaceAfter=3)
    s_bullet = ParagraphStyle('VoiBul', fontName=serif, fontSize=10, leading=14, alignment=TA_JUSTIFY, leftIndent=14, firstLineIndent=-10, spaceAfter=2)
    s_code = ParagraphStyle('VoiCode', fontName=mono, fontSize=9, leading=12, leftIndent=10, backColor=colors.HexColor('#F6F8FA'), spaceAfter=4)
    s_cell = ParagraphStyle('VoiCell', fontName=serif, fontSize=9.5, leading=12, alignment=TA_LEFT)
    s_cell_c = ParagraphStyle('VoiCellC', fontName=serif, fontSize=9.5, leading=12, alignment=TA_CENTER)
    s_cell_cb = ParagraphStyle('VoiCellCB', fontName=serif_b, fontSize=9.5, leading=12, alignment=TA_CENTER)
    s_cell_m = ParagraphStyle('VoiCellM', fontName=mono_b, fontSize=9, leading=12, alignment=TA_CENTER)

    story = []

    # 1. Two-column header
    left_label = (paper.subordinate_org or 'ĐỀ THI CHÍNH THỨC').strip().upper()
    if is_editorial:
        left_label = f'ĐÁP ÁN - {left_label}'
    left_block = [
        Paragraph(_escape_rl_xml((paper.governing_org or 'SỞ GIÁO DỤC VÀ ĐÀO TẠO').strip().upper()), s_center),
        Paragraph(_escape_rl_xml(left_label), s_center_b),
        Paragraph('───────────', s_center),
    ]
    right_block = [
        Paragraph(_escape_rl_xml(paper.effective_exam_title.upper()), s_center_b),
    ]
    if paper.exam_subtitle and paper.exam_subtitle.strip():
        right_block.append(Paragraph(_escape_rl_xml(paper.exam_subtitle.strip().upper()), s_center_b))
    right_block.append(Spacer(1, 3))
    right_block.append(Paragraph(f'<b>Môn: {_escape_rl_xml((paper.subject_name or "TIN HỌC").strip().upper())}</b>', s_meta))
    if not is_editorial and paper.duration_text:
        right_block.append(Paragraph(f'Thời gian: {_escape_rl_xml(paper.duration_text.strip())}', s_meta))
    if paper.effective_date_label:
        right_block.append(Paragraph(_escape_rl_xml(paper.effective_date_label), s_meta))
    lbl_cnt = 'Đáp án' if is_editorial else 'Đề thi'
    right_block.append(Paragraph(f'{lbl_cnt} gồm {len(exam_problems):02d} bài', s_meta))

    hdr_tbl = Table([[left_block, right_block]], colWidths=[7.2 * cm, 10.0 * cm])
    hdr_tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(hdr_tbl)
    story.append(Paragraph('TỔNG QUAN ĐỀ THI', s_ov_title))

    # 2. Overview table
    ov_rows = [[
        Paragraph('', s_cell_cb),
        Paragraph('Tiêu đề', s_cell_cb),
        Paragraph('File nộp', s_cell_cb),
        Paragraph('File dữ liệu', s_cell_cb),
        Paragraph('File kết quả', s_cell_cb),
        Paragraph('Thời gian', s_cell_cb),
        Paragraph('Bộ nhớ', s_cell_cb),
    ]]
    for idx, ep in enumerate(exam_problems, start=1):
        ov_rows.append([
            Paragraph(f'Bài {idx}', s_cell_cb),
            Paragraph(_escape_rl_xml(ep.effective_title), s_cell),
            Paragraph(_escape_rl_xml(f'{ep.effective_code_upper}.*'), s_cell_m),
            Paragraph(_escape_rl_xml(ep.effective_input_file), s_cell_m),
            Paragraph(_escape_rl_xml(ep.effective_output_file), s_cell_m),
            Paragraph(_escape_rl_xml(format_vn_time(ep.effective_time_limit)), s_cell_c),
            Paragraph(f'{ep.effective_memory_mb} MB', s_cell_c),
        ])
    ov_tbl = Table(ov_rows, colWidths=[1.4 * cm, 3.6 * cm, 2.5 * cm, 2.9 * cm, 2.9 * cm, 1.9 * cm, 2.0 * cm])
    ov_tbl.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.6, colors.black),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F2F4F7')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    story.append(ov_tbl)
    story.append(Spacer(1, 6))

    # 3. General notes
    for ln in (paper.general_notes or '').splitlines():
        s = ln.strip().lstrip('•-*').strip()
        if s:
            story.append(Paragraph(f'•  {_escape_rl_xml(s)}', s_bullet))
    if not is_editorial:
        story.append(Spacer(1, 4))
        story.append(Paragraph('Hãy lập trình giải các bài toán sau:', s_norm))

    # 4. Problem contents
    md_text, sample_tables = _build_problems_markdown(exam_problems, is_editorial=is_editorial)
    lines = md_text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue
        m_st = SAMPLE_TABLE_TOKEN_RE.search(stripped)
        if m_st:
            t_idx = int(m_st.group(1))
            if 0 <= t_idx < len(sample_tables):
                spec = sample_tables[t_idx]
                rows_data = spec.get('rows') or []
                has_exp = any(bool((r.get('explanation') or '').strip()) for r in rows_data)
                hdrs = [
                    Paragraph(_escape_rl_xml(spec['input_header']), s_cell_m if '.' in spec['input_header'] else s_cell_cb),
                    Paragraph(_escape_rl_xml(spec['output_header']), s_cell_m if '.' in spec['output_header'] else s_cell_cb),
                ]
                if has_exp:
                    hdrs.append(Paragraph('Giải thích', s_cell_cb))
                rl_rows = [hdrs]
                for r_item in rows_data:
                    row_cells = [
                        Preformatted(r_item.get('input') or '', s_code),
                        Preformatted(r_item.get('output') or '', s_code),
                    ]
                    if has_exp:
                        row_cells.append(Paragraph(_inline_md_to_rl(r_item.get('explanation') or ''), s_cell))
                    rl_rows.append(row_cells)
                c_widths = [3.6 * cm, 3.1 * cm, 10.5 * cm] if has_exp else [8.6 * cm, 8.6 * cm]
                st_tbl = Table(rl_rows, colWidths=c_widths)
                st_tbl.setStyle(TableStyle([
                    ('GRID', (0, 0), (-1, -1), 0.6, colors.black),
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F4F6F8')),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ]))
                story.append(st_tbl)
                story.append(Spacer(1, 4))
            i += 1
            continue
        if stripped.startswith('```'):
            code_lines = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith('```'):
                code_lines.append(lines[i])
                i += 1
            i += 1
            story.append(Preformatted('\n'.join(code_lines), s_code))
            continue
        if stripped.startswith('# '):
            story.append(Paragraph(_inline_md_to_rl(stripped[2:].strip()), s_h1))
            i += 1
            continue
        if stripped.startswith('## ') or stripped.startswith('### '):
            story.append(Paragraph(_inline_md_to_rl(stripped.lstrip('#').strip()), s_h2))
            i += 1
            continue
        if stripped.startswith(('- ', '* ', '+ ')):
            story.append(Paragraph(f'•  {_inline_md_to_rl(stripped[2:].strip())}', s_bullet))
            i += 1
            continue
        # Basic Markdown pipe table
        if stripped.startswith('|') and stripped.endswith('|') and i + 1 < len(lines) and '---' in lines[i + 1]:
            tbl_lines = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                tbl_lines.append(lines[i].strip())
                i += 1
            parsed_rows = []
            for r_i, tl in enumerate(tbl_lines):
                if r_i == 1 and re.match(r'^\|[\s:|-]+\|$', tl):
                    continue
                cols = [c.strip() for c in tl.strip('|').split('|')]
                parsed_rows.append([
                    Paragraph(_inline_md_to_rl(c), s_cell_cb if r_i == 0 else s_cell)
                    for c in cols
                ])
            if parsed_rows:
                ncols = max(len(r) for r in parsed_rows)
                for r in parsed_rows:
                    while len(r) < ncols:
                        r.append(Paragraph('', s_cell))
                t = Table(parsed_rows, colWidths=[17.0 * cm / ncols] * ncols)
                t.setStyle(TableStyle([
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#444444')),
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F4F6F8')),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ]))
                story.append(t)
                story.append(Spacer(1, 4))
            continue

        story.append(Paragraph(_inline_md_to_rl(stripped), s_norm))
        i += 1

    # 5. Ending
    story.append(Spacer(1, 10))
    story.append(Paragraph('- - - - - - - - - - - -  HẾT  - - - - - - - - - - - -', s_center_b))
    if not is_editorial and paper.footer_notes:
        s_footer_left = ParagraphStyle('VoiFooterLeft', fontName=serif, fontSize=10.5, leading=14, alignment=TA_LEFT, spaceAfter=2)
        for ln in paper.footer_notes.splitlines():
            if ln.strip():
                story.append(Paragraph(f'<i>{_escape_rl_xml(ln.strip())}</i>', s_footer_left))

    os.makedirs(os.path.dirname(output_pdf_path), exist_ok=True)

    # First pass to count pages cleanly via custom Canvas
    from reportlab.pdfgen import canvas as rl_canvas

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self.setFont(serif, 9.5)
                self.setFillColor(colors.black)
                self.drawRightString(A4[0] - 1.8 * cm, 1.1 * cm, f'{self._pageNumber} / {total_pages}')
                super().showPage()
            super().save()

    pdf_doc = SimpleDocTemplate(
        output_pdf_path,
        pagesize=A4,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        leftMargin=2.0 * cm,
        rightMargin=1.8 * cm,
    )
    pdf_doc.build(story, canvasmaker=NumberedCanvas)


def stamp_pdf_watermark(pdf_path: str, watermark_text: str):
    """Stamp a translucent diagonal watermark onto every page of a PDF file in-place."""
    wm = (watermark_text or '').strip()
    if not wm or not os.path.isfile(pdf_path):
        return
    _register_reportlab_fonts()
    font_name = 'DejaVuSans-Bold' if 'DejaVuSans-Bold' in pdfmetrics.getRegisteredFontNames() else 'Helvetica-Bold'

    writer = PdfWriter(clone_from=pdf_path)

    for page in writer.pages:
        w = float(page.mediabox.width)
        h = float(page.mediabox.height)
        overlay_buf = io.BytesIO()
        from reportlab.pdfgen import canvas as rl_canvas

        c = rl_canvas.Canvas(overlay_buf, pagesize=(w, h))
        c.saveState()
        c.translate(w / 2.0, h / 2.0)
        c.rotate(42)
        c.setFillColorRGB(0.65, 0.65, 0.65, alpha=0.20)
        font_size = 34 if len(wm) <= 28 else 24
        c.setFont(font_name, font_size)
        c.drawCentredString(0, 0, wm)
        c.restoreState()
        c.save()
        overlay_buf.seek(0)

        overlay_page = PdfReader(overlay_buf).pages[0]
        page.merge_page(overlay_page)

    tmp_out = pdf_path + '.wm.tmp'
    with open(tmp_out, 'wb') as f:
        writer.write(f)
    os.replace(tmp_out, pdf_path)


def build_voi_pdf(paper, exam_problems, docx_path: str, output_pdf_path: str, is_editorial: bool = False) -> str:
    """
    Convert the generated VOI .docx to .pdf via LibreOffice headless when installed
    (guaranteeing 100% Word=PDF layout & OMML math fidelity), with automatic ReportLab
    Unicode fallback if LibreOffice is not installed. Applies optional PDF watermark.
    Returns engine name: 'libreoffice' or 'reportlab'.
    """
    soffice_bin = shutil.which('libreoffice') or shutil.which('soffice')
    engine_used = 'reportlab'

    if soffice_bin and docx_path and os.path.isfile(docx_path):
        with tempfile.TemporaryDirectory(prefix='csoj_lo_') as lo_dir:
            profile_dir = os.path.join(lo_dir, 'profile')
            out_dir = os.path.join(lo_dir, 'out')
            os.makedirs(profile_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            cmd = [
                soffice_bin,
                '--headless',
                '--nologo',
                '--nofirststartwizard',
                f'-env:UserInstallation=file://{profile_dir}',
                '--convert-to',
                'pdf',
                '--outdir',
                out_dir,
                docx_path,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    env={**os.environ, 'HOME': lo_dir},
                )
                expected_pdf = os.path.join(
                    out_dir,
                    os.path.splitext(os.path.basename(docx_path))[0] + '.pdf',
                )
                if proc.returncode == 0 and os.path.isfile(expected_pdf) and os.path.getsize(expected_pdf) > 0:
                    os.makedirs(os.path.dirname(output_pdf_path), exist_ok=True)
                    shutil.copy2(expected_pdf, output_pdf_path)
                    engine_used = 'libreoffice'
            except Exception:
                engine_used = 'reportlab'

    if engine_used != 'libreoffice':
        _build_pdf_with_reportlab(paper, exam_problems, output_pdf_path, is_editorial=is_editorial)

    if paper.pdf_watermark_text and paper.pdf_watermark_text.strip():
        stamp_pdf_watermark(output_pdf_path, paper.pdf_watermark_text)

    return engine_used


def encrypt_pdf_file(pdf_path: str, password: str):
    """Encrypt a PDF file in-place using standard AES-256 user password protection."""
    pwd = (password or '').strip()
    if not pwd or not pdf_path or not os.path.isfile(pdf_path):
        return False
    writer = PdfWriter(clone_from=pdf_path)
    writer.encrypt(user_password=pwd, algorithm='AES-256')
    tmp_out = pdf_path + '.enc.tmp'
    with open(tmp_out, 'wb') as f:
        writer.write(f)
    os.replace(tmp_out, pdf_path)
    return True


def encrypt_docx_file(docx_path: str, password: str):
    """
    Encrypt a Microsoft Word (.docx) file in-place using standard Office Open XML
    Agile Encryption (AES-256 via msoffcrypto-tool), natively supported by Word & LibreOffice.
    """
    pwd = (password or '').strip()
    if not pwd or not docx_path or not os.path.isfile(docx_path):
        return False
    import msoffcrypto

    tmp_out = docx_path + '.enc.tmp'
    with open(docx_path, 'rb') as in_f, open(tmp_out, 'wb') as out_f:
        office_file = msoffcrypto.OfficeFile(in_f)
        office_file.encrypt(pwd, out_f)
    os.replace(tmp_out, docx_path)
    return True
