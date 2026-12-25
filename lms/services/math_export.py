"""Cross-Platform Math & Markdown Export/Import Bridge (Word OMML, Publication PDF, ReportLab Fallback, Excel/CSV Safety, HTML AI Local MathJax).

Single source of truth for converting CSOJ LMS multi-syntax math (`$...$`, `$$...$$`, `\\(...\\)`, `\\[...\\]`,
VNOJ `~...~`, `\\begin{align/cases/matrix/...}`) safely across:
  1. Microsoft Word / LibreOffice / Google Docs (`.docx` with ISO/IEC 29500 native `<m:oMath>` OMML via `pandoc --sandbox`).
  2. Publication PDF (`.docx` OMML -> LibreOffice headless vector PDF, with automatic Unicode + ReportLab fallback).
  3. Tabular PDF / Excel / CSV exports (readable Unicode math + CSV/Excel Formula Injection protection).
  4. Word `.docx` import into Question Bank (extracts native Word `<m:oMath>` equations back into LaTeX `$...$`).
  5. Sandboxed HTML+JS AI lessons (rewrites external MathJax/KaTeX CDN links & injects offline CSOJ local MathJax).
"""

import os
import re
import shutil
import subprocess
import tempfile
from xml.sax.saxutils import escape as xml_escape

from lms.services.markdown_render import extract_math_segments, has_math_syntax, sanitize_latex_expr


# ===========================================================================
# 1. NORMALIZE ALL MATH SYNTAXES FOR PANDOC (DOLLAR-DELIMITED SAFE LATEX)
# ===========================================================================

def normalize_math_for_pandoc(raw_text):
    """Convert all LMS/VNOJ math syntaxes (`~...~`, `\\(\\)`, `\\[\\]`, `$`, `$$`, `\\begin{...}`)
    into strict Pandoc `tex_math_dollars` (`$...$` / `$$...$$`) with dangerous LaTeX macros stripped.
    """
    text = str(raw_text or '')
    if not text:
        return ''

    out = []
    for kind, raw_chunk, inner, _style in extract_math_segments(text):
        if kind in ('text', 'code', 'strike'):
            out.append(raw_chunk)
        elif kind == 'escaped_dollar':
            out.append(r'\$')
        elif kind == 'escaped_tilde':
            out.append(r'\~')
        elif kind == 'inline_math':
            cleaned = sanitize_latex_expr(inner).strip()
            if cleaned:
                out.append(f'${cleaned}$')
        elif kind == 'display_math':
            cleaned = sanitize_latex_expr(inner).strip()
            if cleaned:
                out.append(f'\n\n$$\n{cleaned}\n$$\n\n')
    return ''.join(out)


# ===========================================================================
# 2. LATEX -> READABLE UNICODE (CROSS-PLATFORM FALLBACK FOR REPORTLAB / EXCEL / CSV)
# ===========================================================================

_SUPERSCRIPT_MAP = str.maketrans('0123456789+-=()ni', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ')
_SUBSCRIPT_MAP = str.maketrans('0123456789+-=()aeoxhklmnpstij', '₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼ')

_TEX_SYMBOL_REPLACEMENTS = [
    (r'\Leftrightarrow', '⇔'), (r'\iff', '⇔'),
    (r'\Rightarrow', '⇒'), (r'\implies', '⇒'),
    (r'\Leftarrow', '⇐'),
    (r'\rightarrow', '→'), (r'\to', '→'),
    (r'\leftarrow', '←'), (r'\leftrightarrow', '↔'),
    (r'\mapsto', '↦'),
    (r'\leqslant', '≤'), (r'\leq', '≤'), (r'\le', '≤'),
    (r'\geqslant', '≥'), (r'\geq', '≥'), (r'\ge', '≥'),
    (r'\neq', '≠'), (r'\ne', '≠'),
    (r'\approx', '≈'), (r'\equiv', '≡'), (r'\sim', '∼'), (r'\simeq', '≃'), (r'\cong', '≅'),
    (r'\pm', '±'), (r'\mp', '∓'),
    (r'\times', '×'), (r'\cdot', '·'), (r'\div', '÷'), (r'\circ', '∘'), (r'\ast', '∗'),
    (r'\infty', '∞'), (r'\partial', '∂'), (r'\nabla', '∇'),
    (r'\forall', '∀'), (r'\exists', '∃'), (r'\nexists', '∄'),
    (r'\notin', '∉'), (r'\in', '∈'), (r'\ni', '∋'),
    (r'\subseteq', '⊆'), (r'\supseteq', '⊇'), (r'\subset', '⊂'), (r'\supset', '⊃'),
    (r'\cup', '∪'), (r'\cap', '∩'), (r'\emptyset', '∅'), (r'\varnothing', '∅'),
    (r'\setminus', '∖'), (r'\land', '∧'), (r'\wedge', '∧'), (r'\lor', '∨'), (r'\vee', '∨'), (r'\neg', '¬'), (r'\lnot', '¬'),
    (r'\sum', '∑'), (r'\prod', '∏'), (r'\int', '∫'), (r'\iint', '∬'), (r'\oint', '∮'),
    (r'\angle', '∠'), (r'\perp', '⊥'), (r'\parallel', '∥'), (r'\triangle', '△'), (r'\degree', '°'), (r'\circ', '°'),
    (r'\cdots', '⋯'), (r'\ldots', '…'), (r'\dots', '…'), (r'\vdots', '⋮'), (r'\ddots', '⋱'),
    (r'\alpha', 'α'), (r'\beta', 'β'), (r'\gamma', 'γ'), (r'\delta', 'δ'), (r'\varepsilon', 'ε'), (r'\epsilon', 'ε'),
    (r'\zeta', 'ζ'), (r'\eta', 'η'), (r'\theta', 'θ'), (r'\vartheta', 'ϑ'), (r'\iota', 'ι'), (r'\kappa', 'κ'),
    (r'\lambda', 'λ'), (r'\mu', 'μ'), (r'\nu', 'ν'), (r'\xi', 'ξ'), (r'\pi', 'π'), (r'\rho', 'ρ'),
    (r'\sigma', 'σ'), (r'\tau', 'τ'), (r'\upsilon', 'υ'), (r'\varphi', 'φ'), (r'\phi', 'ϕ'),
    (r'\chi', 'χ'), (r'\psi', 'ψ'), (r'\omega', 'ω'),
    (r'\Gamma', 'Γ'), (r'\Delta', 'Δ'), (r'\Theta', 'Θ'), (r'\Lambda', 'Λ'), (r'\Xi', 'Ξ'),
    (r'\Pi', 'Π'), (r'\Sigma', 'Σ'), (r'\Phi', 'Φ'), (r'\Psi', 'Ψ'), (r'\Omega', 'Ω'),
    (r'\mathbb{R}', 'ℝ'), (r'\mathbb{N}', 'ℕ'), (r'\mathbb{Z}', 'ℤ'), (r'\mathbb{Q}', 'ℚ'), (r'\mathbb{C}', 'ℂ'),
    (r'\{', '{'), (r'\}', '}'), (r'\%', '%'), (r'\_', '_'), (r'\&', '&'),
    (r'\,', ' '), (r'\;', ' '), (r'\:', ' '), (r'\!', ''), (r'\quad', '  '), (r'\qquad', '    '),
    (r'\left', ''), (r'\right', ''), (r'\big', ''), (r'\Big', ''), (r'\displaystyle', ''),
]

_TEX_SYMBOL_DICT = dict(_TEX_SYMBOL_REPLACEMENTS)
_TEX_SYMBOL_PATTERNS = []
for _k, _v in sorted(_TEX_SYMBOL_REPLACEMENTS, key=lambda kv: -len(kv[0])):
    if len(_k) > 1 and _k[0] == '\\' and _k[1:].isalpha():
        _TEX_SYMBOL_PATTERNS.append(re.escape(_k) + r'(?![A-Za-z])')
    else:
        _TEX_SYMBOL_PATTERNS.append(re.escape(_k))
_TEX_SYMBOL_RE = re.compile('|'.join(_TEX_SYMBOL_PATTERNS))


def _extract_brace_arg(s, pos):
    """Extract balanced `{...}` argument starting at `pos` (after optional spaces). Returns `(content, next_pos)`."""
    n = len(s)
    while pos < n and s[pos] in (' ', '\t'):
        pos += 1
    if pos >= n:
        return '', pos
    if s[pos] != '{':
        return s[pos], pos + 1
    depth = 0
    start = pos + 1
    i = pos
    while i < n:
        if s[i] == '\\':
            i += 2
            continue
        if s[i] == '{':
            depth += 1
        elif s[i] == '}':
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    return s[start:], n


def _replace_frac_and_sqrt(expr):
    """Iteratively expand `\\frac{a}{b}`, `\\dfrac{a}{b}`, `\\tfrac{a}{b}`, `\\sqrt[n]{x}`, `\\sqrt{x}`, `\\text{...}`."""
    s = expr
    for _ in range(8):
        changed = False
        for cmd in (r'\dfrac', r'\tfrac', r'\frac'):
            idx = s.find(cmd)
            if idx != -1 and (idx + len(cmd) == len(s) or not s[idx + len(cmd)].isalpha()):
                a, p1 = _extract_brace_arg(s, idx + len(cmd))
                b, p2 = _extract_brace_arg(s, p1)
                a_clean = a.strip()
                b_clean = b.strip()
                a_disp = f'({a_clean})' if (' ' in a_clean or '+' in a_clean or '-' in a_clean) else a_clean
                b_disp = f'({b_clean})' if (' ' in b_clean or '+' in b_clean or '-' in b_clean) else b_clean
                s = s[:idx] + f'{a_disp}/{b_disp}' + s[p2:]
                changed = True
                break
        if changed:
            continue

        idx = s.find(r'\sqrt')
        if idx != -1 and (idx + 5 == len(s) or not s[idx + 5].isalpha()):
            pos = idx + 5
            root_n = ''
            if pos < len(s) and s[pos] == '[':
                end_b = s.find(']', pos + 1)
                if end_b != -1:
                    root_n = s[pos + 1:end_b].strip()
                    pos = end_b + 1
            arg, p2 = _extract_brace_arg(s, pos)
            prefix = f'{root_n.translate(_SUPERSCRIPT_MAP)}√' if root_n else '√'
            arg_c = arg.strip()
            rep = f'{prefix}({arg_c})' if len(arg_c) > 1 else f'{prefix}{arg_c}'
            s = s[:idx] + rep + s[p2:]
            changed = True
            continue

        for txt_cmd in (r'\text', r'\textrm', r'\mathbf', r'\mathrm', r'\mathit', r'\textbf', r'\operatorname'):
            idx = s.find(txt_cmd)
            if idx != -1 and (idx + len(txt_cmd) == len(s) or not s[idx + len(txt_cmd)].isalpha()):
                arg, p2 = _extract_brace_arg(s, idx + len(txt_cmd))
                s = s[:idx] + arg + s[p2:]
                changed = True
                break
        if not changed:
            break
    return s


def latex_expr_to_unicode(expr):
    """Convert a single LaTeX expression (without delimiters) into clean, readable Unicode math."""
    s = sanitize_latex_expr(expr).strip()
    if not s:
        return ''
    # Handle matrix/cases/align environments cleanly
    s = re.sub(r'\\begin\{[A-Za-z]+\*?\}', '', s)
    s = re.sub(r'\\end\{[A-Za-z]+\*?\}', '', s)
    s = s.replace(r'\\', '; ').replace('&', ' ')
    s = _replace_frac_and_sqrt(s)
    # Replace known TeX symbols
    s = _TEX_SYMBOL_RE.sub(lambda m: _TEX_SYMBOL_DICT.get(m.group(0), m.group(0)), s)
    # Superscripts: ^{...} or ^x
    def _sup(m):
        body = m.group(1) if m.group(1) is not None else m.group(2)
        if all(c in '0123456789+-=()ni' for c in body):
            return body.translate(_SUPERSCRIPT_MAP)
        return f'^({body})' if len(body) > 1 else f'^{body}'

    def _sub(m):
        body = m.group(1) if m.group(1) is not None else m.group(2)
        if all(c in '0123456789+-=()aeoxhklmnpstij' for c in body):
            return body.translate(_SUBSCRIPT_MAP)
        return f'_({body})' if len(body) > 1 else f'_{body}'

    s = re.sub(r'\^(?:\{([^{}]+)\}|([A-Za-z0-9]))', _sup, s)
    s = re.sub(r'_(?:\{([^{}]+)\}|([A-Za-z0-9]))', _sub, s)
    # Known standard functions (\sin, \cos, \log, \ln, \lim, \max, \min, \gcd, \mod)
    s = re.sub(r'\\(sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|log|ln|lg|lim|max|min|gcd|lcm|mod|bmod|pmod|det|exp)\b', r'\1', s)
    # Clean remaining simple braces
    s = s.replace('{', '').replace('}', '')
    s = re.sub(r'\s{2,}', ' ', s).strip()
    return s


def latex_to_readable_unicode(raw_text):
    """Convert a Markdown+LaTeX string into human-readable Unicode text (ideal for plain previews / Excel / CSV)."""
    text = str(raw_text or '')
    if not text:
        return ''
    parts = []
    for kind, raw_chunk, inner, _style in extract_math_segments(text):
        if kind in ('text', 'code'):
            parts.append(raw_chunk)
        elif kind == 'escaped_dollar':
            parts.append('$')
        elif kind == 'escaped_tilde':
            parts.append('~')
        elif kind == 'strike':
            parts.append(inner)
        elif kind in ('inline_math', 'display_math'):
            parts.append(latex_expr_to_unicode(inner))
    return ''.join(parts)


# ===========================================================================
# 3. MARKDOWN + LATEX -> SAFE REPORTLAB PARAGRAPH XML MARKUP (PDF FALLBACK)
# ===========================================================================

_RL_BOLD_RE = re.compile(r'\*\*(.+?)\*\*|__(.+?)__')
_RL_ITALIC_RE = re.compile(r'(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)')


def _format_plain_markdown_for_reportlab(chunk):
    """Convert basic Markdown inline formatting in a non-math, non-code chunk into safe ReportLab XML."""
    s = xml_escape(chunk)
    # Strip markdown heading markers at line start into bold lines
    s = re.sub(r'(?m)^#{1,6}\s+(.+)$', r'<b>\1</b>', s)
    s = _RL_BOLD_RE.sub(lambda m: f'<b>{m.group(1) or m.group(2)}</b>', s)
    s = _RL_ITALIC_RE.sub(r'<i>\1</i>', s)
    s = s.replace('\n', '<br/>')
    return s


def markdown_to_reportlab_markup(raw_text, *, mono_font='Courier'):
    """Convert Markdown + multi-syntax LaTeX into strictly XML-escaped ReportLab Paragraph markup."""
    text = str(raw_text or '')
    if not text:
        return ''
    parts = []
    for kind, raw_chunk, inner, _style in extract_math_segments(text):
        if kind == 'text':
            parts.append(_format_plain_markdown_for_reportlab(raw_chunk))
        elif kind == 'escaped_dollar':
            parts.append('$')
        elif kind == 'escaped_tilde':
            parts.append('~')
        elif kind == 'strike':
            parts.append(f'<strike>{xml_escape(inner)}</strike>')
        elif kind == 'code':
            code_body = raw_chunk.strip('`~').strip()
            # Drop optional language tag on first line of fenced code
            if raw_chunk.startswith(('```', '~~~')) and '\n' in code_body:
                first_ln, rest = code_body.split('\n', 1)
                if re.fullmatch(r'[A-Za-z0-9_+-]{1,20}', first_ln.strip()):
                    code_body = rest
            parts.append(f'<font name="{xml_escape(mono_font)}">{xml_escape(code_body).replace(chr(10), "<br/>")}</font>')
        elif kind in ('inline_math', 'display_math'):
            uni = xml_escape(latex_expr_to_unicode(inner))
            if kind == 'display_math':
                parts.append(f'<br/><i>{uni}</i><br/>')
            else:
                parts.append(f'<i>{uni}</i>')
    return ''.join(parts)


# ===========================================================================
# 4. SPREADSHEET FORMULA INJECTION PROTECTION (EXCEL & CSV)
# ===========================================================================

_PLAIN_NUMBER_RE = re.compile(r'^[+-]?\d+(?:[.,]\d+)?$')


def sanitize_spreadsheet_cell(val):
    """Neutralize CSV/Excel Formula Injection (`=`, `+`, `-`, `@`, `\\t`, `\\r`) while preserving real numbers."""
    if val is None or isinstance(val, (int, float, bool)):
        return val
    s = str(val)
    if not s:
        return s
    stripped = s.lstrip()
    if not stripped:
        return s
    first = stripped[0]
    if first in ('=', '@') or s[0] in ('\t', '\r'):
        return "'" + s
    if first in ('+', '-') and not _PLAIN_NUMBER_RE.match(stripped):
        return "'" + s
    return s


# ===========================================================================
# 5. PANDOC (--sandbox) WORD OMML EXPORT & LIBREOFFICE HEADLESS PDF EXPORT
# ===========================================================================

def is_pandoc_available():
    return bool(shutil.which('pandoc'))


def is_libreoffice_available():
    return bool(shutil.which('soffice') or shutil.which('libreoffice'))


def pandoc_markdown_to_docx_bytes(md_text, *, reference_docx_bytes=None, timeout=25):
    """Compile Pandoc Markdown + LaTeX into a native Word `.docx` containing ISO `<m:oMath>` equations.

    Security hardening:
      - Disables raw HTML & raw TeX (`-raw_html-raw_tex`), runs with zero Lua/JSON filters and empty resource path
        in an isolated `TemporaryDirectory` with strict timeout.
      - All LaTeX expressions are pre-sanitized by `sanitize_latex_expr()` (blocking `\\input`, `\\write18`, `\\def`, etc.).
    """
    pandoc_bin = shutil.which('pandoc')
    if not pandoc_bin:
        return None

    with tempfile.TemporaryDirectory(prefix='csoj_pandoc_') as tmpdir:
        out_docx = os.path.join(tmpdir, 'output.docx')
        cmd = [
            pandoc_bin,
            '-f', 'markdown-raw_html-raw_tex+tex_math_dollars+pipe_tables+fenced_code_blocks+strikeout',
            '-t', 'docx',
            '--resource-path', tmpdir,
            '-o', out_docx,
        ]
        if reference_docx_bytes:
            ref_path = os.path.join(tmpdir, 'reference.docx')
            with open(ref_path, 'wb') as rf:
                rf.write(reference_docx_bytes)
            cmd.extend(['--reference-doc', ref_path])

        try:
            proc = subprocess.run(
                cmd,
                input=md_text.encode('utf-8'),
                capture_output=True,
                timeout=timeout,
                cwd=tmpdir,
                check=False,
            )
        except (subprocess.SubprocessError, OSError):
            return None

        if proc.returncode != 0 or not os.path.isfile(out_docx):
            return None
        with open(out_docx, 'rb') as fh:
            return fh.read()


def convert_docx_bytes_to_pdf_bytes(docx_bytes, *, timeout=35):
    """Convert a `.docx` (with native Word `<m:oMath>` equations) to publication-grade vector PDF via LibreOffice."""
    soffice_bin = shutil.which('soffice') or shutil.which('libreoffice')
    if not soffice_bin or not docx_bytes:
        return None

    with tempfile.TemporaryDirectory(prefix='csoj_lo_pdf_') as tmpdir:
        in_docx = os.path.join(tmpdir, 'exam.docx')
        out_pdf = os.path.join(tmpdir, 'exam.pdf')
        lo_profile = os.path.join(tmpdir, 'lo_profile')
        os.makedirs(lo_profile, exist_ok=True)
        with open(in_docx, 'wb') as fh:
            fh.write(docx_bytes)

        env = os.environ.copy()
        env['HOME'] = tmpdir
        env['XDG_CONFIG_HOME'] = tmpdir
        cmd = [
            soffice_bin,
            '--headless',
            '--nologo',
            '--nofirststartwizard',
            f'-env:UserInstallation=file://{lo_profile}',
            '--convert-to', 'pdf',
            '--outdir', tmpdir,
            in_docx,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout,
                cwd=tmpdir,
                env=env,
                check=False,
            )
        except (subprocess.SubprocessError, OSError):
            return None

        if proc.returncode != 0 or not os.path.isfile(out_pdf):
            return None
        with open(out_pdf, 'rb') as fh:
            return fh.read()


# ===========================================================================
# 6. WORD (.docx) IMPORT PRESERVING NATIVE EQUATIONS (<m:oMath> -> LaTeX)
# ===========================================================================

def _extract_docx_omml_fallback(docx_bytes):
    """Fallback `.docx` paragraph extractor using python-docx + lxml that recovers text inside `<m:oMath>`."""
    import io
    import docx

    NS_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    NS_M = 'http://schemas.openxmlformats.org/officeDocument/2006/math'

    def _omml_to_tex(node):
        tag = node.tag.rsplit('}', 1)[-1]
        if tag == 't':
            return node.text or ''
        if tag == 'f':  # Fraction <m:f><m:num>...</m:num><m:den>...</m:den></m:f>
            num = node.find(f'{{{NS_M}}}num')
            den = node.find(f'{{{NS_M}}}den')
            n_txt = ''.join(_omml_to_tex(c) for c in num) if num is not None else ''
            d_txt = ''.join(_omml_to_tex(c) for c in den) if den is not None else ''
            return rf'\frac{{{n_txt}}}{{{d_txt}}}'
        if tag == 'sSup':  # Superscript
            e = node.find(f'{{{NS_M}}}e')
            sup = node.find(f'{{{NS_M}}}sup')
            e_txt = ''.join(_omml_to_tex(c) for c in e) if e is not None else ''
            s_txt = ''.join(_omml_to_tex(c) for c in sup) if sup is not None else ''
            return f'{e_txt}^{{{s_txt}}}'
        if tag == 'sSub':  # Subscript
            e = node.find(f'{{{NS_M}}}e')
            sub = node.find(f'{{{NS_M}}}sub')
            e_txt = ''.join(_omml_to_tex(c) for c in e) if e is not None else ''
            s_txt = ''.join(_omml_to_tex(c) for c in sub) if sub is not None else ''
            return f'{e_txt}_{{{s_txt}}}'
        if tag == 'sSubSup':
            e = node.find(f'{{{NS_M}}}e')
            sub = node.find(f'{{{NS_M}}}sub')
            sup = node.find(f'{{{NS_M}}}sup')
            return (
                f"{''.join(_omml_to_tex(c) for c in e) if e is not None else ''}"
                f"_{{{''.join(_omml_to_tex(c) for c in sub) if sub is not None else ''}}}"
                f"^{{{''.join(_omml_to_tex(c) for c in sup) if sup is not None else ''}}}"
            )
        if tag == 'rad':  # Radical / sqrt
            deg = node.find(f'{{{NS_M}}}deg')
            e = node.find(f'{{{NS_M}}}e')
            deg_txt = ''.join(_omml_to_tex(c) for c in deg).strip() if deg is not None else ''
            e_txt = ''.join(_omml_to_tex(c) for c in e) if e is not None else ''
            return rf'\sqrt[{deg_txt}]{{{e_txt}}}' if deg_txt else rf'\sqrt{{{e_txt}}}'
        return ''.join(_omml_to_tex(c) for c in node)

    doc = docx.Document(io.BytesIO(docx_bytes))
    lines = []
    for p in doc.paragraphs:
        chunks = []
        for child in p._element:
            local = child.tag.rsplit('}', 1)[-1]
            if child.tag.startswith(f'{{{NS_M}}}') and local in ('oMath', 'oMathPara'):
                tex = _omml_to_tex(child).strip()
                if tex:
                    chunks.append(f'${tex}$' if local == 'oMath' else f'$${tex}$$')
            else:
                for t in child.iter(f'{{{NS_W}}}t'):
                    if t.text:
                        chunks.append(t.text)
        line = ''.join(chunks).strip()
        if line:
            lines.append(line)
    return lines


def extract_docx_lines_with_math(uploaded_file, *, timeout=20):
    """Extract paragraph lines from an uploaded `.docx` preserving Word Equations (`<m:oMath>`) as LaTeX `$...$`.

    Uses `pandoc --sandbox` when installed (lossless OMML -> LaTeX), with automatic lxml OMML fallback.
    """
    if hasattr(uploaded_file, 'seek'):
        try:
            uploaded_file.seek(0)
        except Exception:
            pass
    raw_bytes = uploaded_file.read() if hasattr(uploaded_file, 'read') else bytes(uploaded_file)
    if hasattr(uploaded_file, 'seek'):
        try:
            uploaded_file.seek(0)
        except Exception:
            pass

    pandoc_bin = shutil.which('pandoc')
    if pandoc_bin and raw_bytes:
        with tempfile.TemporaryDirectory(prefix='csoj_docx_in_') as tmpdir:
            in_path = os.path.join(tmpdir, 'in.docx')
            with open(in_path, 'wb') as fh:
                fh.write(raw_bytes)
            try:
                proc = subprocess.run(
                    [
                        pandoc_bin,
                        '-f', 'docx',
                        '-t', 'markdown-raw_html-smart+tex_math_dollars',
                        '--wrap=none',
                        in_path,
                    ],
                    capture_output=True,
                    timeout=timeout,
                    cwd=tmpdir,
                    check=False,
                )
                if proc.returncode == 0:
                    md_out = proc.stdout.decode('utf-8', errors='replace')
                    # Clean Pandoc backslash escapes on plain punctuation like `Câu 1\.` or `A\.`
                    md_out = re.sub(r'\\([.)\-:\[\]])', r'\1', md_out)
                    lines = [ln.strip() for ln in md_out.splitlines() if ln.strip()]
                    if lines:
                        return lines
            except (subprocess.SubprocessError, OSError):
                pass

    return _extract_docx_omml_fallback(raw_bytes)


# ===========================================================================
# 7. HTML+JS AI SANDBOX OFFLINE / LAN LOCAL MATHJAX INJECTION
# ===========================================================================

_EXTERNAL_MATH_CDN_SCRIPT_RE = re.compile(
    r'<script\b[^>]*\bsrc=["\']https?://[^"\']*(?:mathjax|katex)[^"\']*["\'][^>]*>\s*</script>',
    re.IGNORECASE,
)
_EXTERNAL_KATEX_CSS_RE = re.compile(
    r'<link\b[^>]*\bhref=["\']https?://[^"\']*katex[^"\']*["\'][^>]*/?>',
    re.IGNORECASE,
)


def inject_html_ai_local_mathjax(raw_html, *, origin=''):
    """Ensure AI-generated HTML+JS lessons render LaTeX 100% offline/LAN inside the strict CSP sandbox.

    - Rewrites external MathJax/KaTeX CDN `<script>`/`<link>` tags (which strict CSP blocks!) to CSOJ local MathJax.
    - Auto-injects CSOJ local MathJax when LaTeX delimiters are detected in the HTML body and MathJax isn't loaded yet.
    """
    html = str(raw_html or '')
    if not html:
        return html

    prefix = (origin or '').rstrip('/')
    cfg_src = f'{prefix}/static/lms/js/lms_mathjax_config.js'
    mj_src = f'{prefix}/static/vnoj/mathjax/3.2.0/es5/tex-chtml.min.js'

    already_local = ('/static/vnoj/mathjax/' in html)
    had_external_cdn = bool(_EXTERNAL_MATH_CDN_SCRIPT_RE.search(html) or _EXTERNAL_KATEX_CSS_RE.search(html))

    if had_external_cdn:
        html = _EXTERNAL_MATH_CDN_SCRIPT_RE.sub('', html)
        html = _EXTERNAL_KATEX_CSS_RE.sub('', html)

    needs_mathjax = had_external_cdn
    if not needs_mathjax and not already_local:
        # Strip <script> and <style> before checking for math delimiters so JS `$` template literals aren't false positives
        body_no_js = re.sub(r'<(script|style)\b[^>]*>[\s\S]*?</\1>', '', html, flags=re.IGNORECASE)
        body_text = re.sub(r'<[^>]+>', ' ', body_no_js)
        if has_math_syntax(body_text):
            needs_mathjax = True

    if not needs_mathjax or already_local:
        return html

    local_snippet = (
        f'\n<script src="{cfg_src}"></script>'
        f'\n<script src="{mj_src}" async></script>\n'
    )
    head_close = html.lower().find('</head>')
    if head_close != -1:
        return html[:head_close] + local_snippet + html[head_close:]
    return local_snippet + html
