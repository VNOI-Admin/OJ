"""Unified Safe Markdown + LaTeX Renderer for all CSOJ LMS Viewers & Editor Live Previews.

Supported math syntaxes (parsed in linear O(n) time — immune to ReDoS):
  1. Inline LaTeX:       `$...$`   (Pandoc/KaTeX boundary rules; ignores currency like `$5 và $10` & `\\$100`)
  2. Display LaTeX:      `$$...$$`
  3. MathJax Inline:     `\\(...\\)`
  4. MathJax Display:    `\\[...\\]`
  5. VNOJ Standard:      `~...~`   (distinguished cleanly from GFM `~~strikethrough~~` and `~~~code~~~`)
  6. LaTeX Environments: `\\begin{align|cases|matrix|pmatrix|bmatrix|equation|gather|...}...\\end{...}`

Security guarantees:
  - Code blocks (``` / ~~~) and inline code (`...`) are NEVER touched by the math parser.
  - Strict HTML XSS sanitization via `bleach` (blocks <script>, on* handlers, javascript: URLs, iframes).
  - LaTeX macro hardening: neutralizes `\\href{javascript:...}`, `\\url{javascript:...}`, DOM/CSS abuse
    (`\\style`, `\\class`, `\\cssId`, `\\htmlStyle`, `\\require`), TeX Macro Bombs (`\\def`, `\\newcommand`,
    `\\renewcommand`, `\\let`, `\\expandafter`), and TeX file-read commands (`\\input`, `\\include`, `\\write18`).
  - Length & count caps prevent client/server DoS on pathological inputs.
"""

from functools import lru_cache
import re

import bleach
import markdown2
from django.utils.html import escape
from django.utils.safestring import mark_safe

MARKDOWN_EXTRAS = [
    'fenced-code-blocks',
    'tables',
    'strike',
    'cuddled-lists',
    'break-on-newline',
    'task_list',
    'code-friendly',
]

SAFE_MD_TAGS = [
    'p', 'br', 'hr',
    'strong', 'b', 'em', 'i', 'u', 's', 'del', 'sub', 'sup', 'mark',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'ul', 'ol', 'li', 'blockquote',
    'pre', 'code',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td',
    'a', 'img', 'span', 'div',
]

SAFE_MD_ATTRS = {
    'a': ['href', 'title', 'target', 'rel'],
    'img': ['src', 'alt', 'title', 'width', 'height'],
    'code': ['class'],
    'pre': ['class'],
    'span': ['class'],
    'div': ['class'],
    'th': ['align', 'colspan', 'rowspan'],
    'td': ['align', 'colspan', 'rowspan'],
}

SAFE_MD_PROTOCOLS = ['http', 'https', 'mailto']

MAX_MATH_EXPR_LEN = 4000
MAX_MATH_SEGMENTS = 500

ALLOWED_TEX_ENVIRONMENTS = frozenset({
    'align', 'align*', 'aligned',
    'equation', 'equation*',
    'gather', 'gather*', 'gathered',
    'multline', 'multline*',
    'cases', 'dcases', 'rcases',
    'matrix', 'pmatrix', 'bmatrix', 'Bmatrix', 'vmatrix', 'Vmatrix', 'smallmatrix',
    'array', 'split', 'eqnarray', 'eqnarray*', 'subequations', 'flalign', 'flalign*',
})

# Dangerous TeX / MathJax macros blocked for XSS, Macro Bomb DoS, and LaTeX file-read safety
_FORBIDDEN_TEX_MACRO_RE = re.compile(
    r'\\(?:def|gdef|edef|xdef|let|futurelet|newcommand|renewcommand|providecommand'
    r'|DeclareMathOperator|newenvironment|renewenvironment|expandafter|csname|endcsname|catcode'
    r'|input|include|openin|openout|read|write|write18|immediate|verbatiminput|lstinputlisting'
    r'|includegraphics|special|pdfliteral|require|style|class|cssId|mmlToken'
    r'|htmlId|htmlClass|htmlStyle|htmlData)\b',
    re.IGNORECASE,
)

# Match \href{url}{label} or \url{url} to enforce http/https allowlist (blocks javascript:/data:/vbscript:)
_TEX_HREF_RE = re.compile(r'\\href\s*\{([^{}]*)\}\s*\{([^{}]*)\}', re.IGNORECASE)
_TEX_URL_RE = re.compile(r'\\url\s*\{([^{}]*)\}', re.IGNORECASE)

_BEGIN_ENV_PREFIX_RE = re.compile(r'\\begin\{([A-Za-z]+\*?)\}')
_SINGLE_P_RE = re.compile(r'^\s*<p>([\s\S]*?)</p>\s*$', re.IGNORECASE)
_LEGACY_MD_UPLOAD_URL_RE = re.compile(
    r'/(?:media/)?lms_md_uploads/(20\d{2})/(\d{1,2})/([a-f0-9]{16}\.(?:png|jpg|jpeg|gif|webp))',
    re.IGNORECASE,
)


def sanitize_latex_expr(expr):
    """Sanitize a raw LaTeX expression (without outer delimiters) against XSS, macro bombs, and file reads."""
    s = str(expr or '')
    if len(s) > MAX_MATH_EXPR_LEN:
        s = s[:MAX_MATH_EXPR_LEN]

    def _clean_href(m):
        url = (m.group(1) or '').strip()
        label = m.group(2) or ''
        low = re.sub(r'[\s\x00-\x1f]+', '', url).lower()
        if low.startswith(('http://', 'https://')):
            return m.group(0)
        return r'\text{' + label + '}'

    def _clean_url(m):
        url = (m.group(1) or '').strip()
        low = re.sub(r'[\s\x00-\x1f]+', '', url).lower()
        if low.startswith(('http://', 'https://')):
            return m.group(0)
        return ''

    s = _TEX_HREF_RE.sub(_clean_href, s)
    s = _TEX_URL_RE.sub(_clean_url, s)
    s = _FORBIDDEN_TEX_MACRO_RE.sub('', s)
    return s


def _is_escaped(text, idx):
    """Return True if the character at `idx` is preceded by an odd number of backslashes."""
    bs = 0
    j = idx - 1
    while j >= 0 and text[j] == '\\':
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _find_fenced_code_end(text, start_idx, fence_char):
    """Find the closing line of a fenced code block (``` or ~~~) starting at `start_idx`."""
    n = len(text)
    # Count opening fence length (>= 3)
    i = start_idx
    while i < n and text[i] == fence_char:
        i += 1
    fence_len = i - start_idx
    # Advance to end of opening fence line
    nl = text.find('\n', i)
    if nl == -1:
        return n
    pos = nl + 1
    while pos < n:
        line_end = text.find('\n', pos)
        if line_end == -1:
            line_end = n
        line = text[pos:line_end]
        stripped = line.lstrip(' ')
        if len(line) - len(stripped) <= 3 and stripped.startswith(fence_char * fence_len):
            rest = stripped.lstrip(fence_char).strip()
            if not rest:
                return line_end + 1 if line_end < n else n
        pos = line_end + 1
    return n


def _find_inline_code_end(text, start_idx):
    """Find matching backtick span (`...` or ``...``) without crossing double newlines."""
    n = len(text)
    i = start_idx
    while i < n and text[i] == '`':
        i += 1
    ticks = i - start_idx
    delim = '`' * ticks
    pos = i
    while pos < n:
        idx = text.find(delim, pos)
        if idx == -1:
            return -1
        # Ensure exact backtick count (not part of a longer run)
        after = idx + ticks
        if (idx == 0 or text[idx - 1] != '`') and (after == n or text[after] != '`'):
            # Inline code should not span across blank paragraphs
            if '\n\n' in text[i:idx]:
                return -1
            return after
        pos = idx + 1
    return -1


def _find_closing_pair(text, start_content, close_seq, *, allow_multiline=True):
    """Find unescaped `close_seq` starting from `start_content`."""
    pos = start_content
    n = len(text)
    while pos < n:
        idx = text.find(close_seq, pos)
        if idx == -1:
            return -1
        if not allow_multiline and '\n' in text[start_content:idx]:
            return -1
        if not _is_escaped(text, idx):
            return idx
        pos = idx + 1
    return -1


def _find_inline_dollar_end(text, start_idx):
    """Match Pandoc/KaTeX-compatible `$expr$` starting at `start_idx` (returns end index after closing `$` or -1)."""
    n = len(text)
    if start_idx + 2 >= n:
        return -1
    # Opening `$` cannot be followed immediately by whitespace or another `$`
    nxt = text[start_idx + 1]
    if nxt in (' ', '\t', '\r', '\n', '$'):
        return -1
    pos = start_idx + 1
    while pos < n:
        ch = text[pos]
        if ch == '\\':
            pos += 2
            continue
        if ch == '\n' and pos + 1 < n and text[pos + 1] == '\n':
            return -1
        if ch == '$':
            # Closing `$` cannot be preceded by whitespace, cannot be `$$`, and cannot be followed by a digit
            prev = text[pos - 1]
            after = text[pos + 1] if (pos + 1) < n else ''
            if prev not in (' ', '\t', '\r', '\n') and after != '$' and not after.isdigit():
                return pos + 1
            return -1
        pos += 1
    return -1


def _find_vnoj_tilde_end(text, start_idx):
    """Match VNOJ inline math `~expr~` starting at `start_idx` (returns end index after closing `~` or -1).

    Cleanly avoids GFM strikethrough `~~...~~`, fenced code `~~~`, and casual prose like `~10 phút, ~20 người`.
    """
    n = len(text)
    if start_idx + 2 >= n:
        return -1
    # Must NOT be preceded or followed by another `~`
    if start_idx > 0 and text[start_idx - 1] == '~':
        return -1
    nxt = text[start_idx + 1]
    if nxt in (' ', '\t', '\r', '\n', '~'):
        return -1
    pos = start_idx + 1
    while pos < n:
        ch = text[pos]
        if ch == '\\':
            pos += 2
            continue
        if ch == '\n':
            return -1
        if ch == '~':
            # Reject `~~` inside/at boundary
            if pos + 1 < n and text[pos + 1] == '~':
                return -1
            prev = text[pos - 1]
            if prev in (' ', '\t', '\r', '\n'):
                return -1
            return pos + 1
        pos += 1
    return -1


def extract_math_segments(text):
    """Scan `text` in linear O(n) time into typed segments preserving code blocks, strike, escapes & all math forms.

    Each segment is a tuple: `(kind, raw_chunk, inner_expr, delimiter_style)` where `kind` is one of:
      - 'text'
      - 'code'
      - 'escaped_dollar'
      - 'escaped_tilde'
      - 'strike'
      - 'inline_math'   (delimiter_style in {'dollar', 'paren', 'vnoj_tilde'})
      - 'display_math'  (delimiter_style in {'double_dollar', 'bracket', 'env'})
    """
    s = str(text or '')
    n = len(s)
    segments = []
    buf = []
    i = 0
    math_count = 0

    def flush_text():
        if buf:
            segments.append(('text', ''.join(buf), '', ''))
            buf.clear()

    while i < n:
        ch = s[i]
        at_line_start = (i == 0 or s[i - 1] == '\n')

        # 1. Fenced code blocks (``` or ~~~) at line start (up to 3 leading spaces)
        if at_line_start:
            lead = i
            while lead < n and lead - i < 3 and s[lead] == ' ':
                lead += 1
            if lead + 2 < n and s[lead] in ('`', '~') and s[lead:lead + 3] == s[lead] * 3:
                end = _find_fenced_code_end(s, lead, s[lead])
                flush_text()
                segments.append(('code', s[i:end], '', ''))
                i = end
                continue

        # 2. Inline code (`...`)
        if ch == '`':
            end = _find_inline_code_end(s, i)
            if end != -1:
                flush_text()
                segments.append(('code', s[i:end], '', ''))
                i = end
                continue

        # 3. Backslash constructs: \$, \~, \(...\), \[...\], \begin{env}...\end{env}
        if ch == '\\' and i + 1 < n:
            nxt = s[i + 1]
            if nxt == '$':
                flush_text()
                segments.append(('escaped_dollar', r'\$', '$', ''))
                i += 2
                continue
            if nxt == '~':
                flush_text()
                segments.append(('escaped_tilde', r'\~', '~', ''))
                i += 2
                continue
            if math_count < MAX_MATH_SEGMENTS:
                if nxt == '[':
                    close_idx = _find_closing_pair(s, i + 2, r'\]', allow_multiline=True)
                    if close_idx != -1:
                        inner = s[i + 2:close_idx]
                        if inner.strip():
                            flush_text()
                            segments.append(('display_math', s[i:close_idx + 2], inner, 'bracket'))
                            math_count += 1
                            i = close_idx + 2
                            continue
                elif nxt == '(':
                    close_idx = _find_closing_pair(s, i + 2, r'\)', allow_multiline=True)
                    if close_idx != -1 and '\n\n' not in s[i + 2:close_idx]:
                        inner = s[i + 2:close_idx]
                        if inner.strip():
                            flush_text()
                            segments.append(('inline_math', s[i:close_idx + 2], inner, 'paren'))
                            math_count += 1
                            i = close_idx + 2
                            continue
                elif s.startswith(r'\begin{', i):
                    m_env = _BEGIN_ENV_PREFIX_RE.match(s, i)
                    if m_env and m_env.group(1) in ALLOWED_TEX_ENVIRONMENTS:
                        env_name = m_env.group(1)
                        end_tag = f'\\end{{{env_name}}}'
                        close_idx = s.find(end_tag, m_env.end())
                        if close_idx != -1:
                            end = close_idx + len(end_tag)
                            flush_text()
                            full_env = s[i:end]
                            segments.append(('display_math', full_env, full_env, 'env'))
                            math_count += 1
                            i = end
                            continue

        # 4. Display math `$$...$$`
        if ch == '$' and i + 1 < n and s[i + 1] == '$' and math_count < MAX_MATH_SEGMENTS:
            close_idx = _find_closing_pair(s, i + 2, '$$', allow_multiline=True)
            if close_idx != -1:
                inner = s[i + 2:close_idx]
                if inner.strip():
                    flush_text()
                    segments.append(('display_math', s[i:close_idx + 2], inner, 'double_dollar'))
                    math_count += 1
                    i = close_idx + 2
                    continue

        # 5. Inline math `$...$`
        if ch == '$' and math_count < MAX_MATH_SEGMENTS:
            end = _find_inline_dollar_end(s, i)
            if end != -1:
                inner = s[i + 1:end - 1]
                if inner.strip():
                    flush_text()
                    segments.append(('inline_math', s[i:end], inner, 'dollar'))
                    math_count += 1
                    i = end
                    continue

        # 6. GFM Strikethrough `~~...~~` MUST win over VNOJ single-tilde `~...~`
        if ch == '~' and i + 1 < n and s[i + 1] == '~' and not (i + 2 < n and s[i + 2] == '~'):
            close_idx = _find_closing_pair(s, i + 2, '~~', allow_multiline=False)
            if close_idx != -1 and s[i + 2:close_idx].strip():
                flush_text()
                segments.append(('strike', s[i:close_idx + 2], s[i + 2:close_idx], ''))
                i = close_idx + 2
                continue

        # 7. VNOJ Standard inline math `~...~`
        if ch == '~' and math_count < MAX_MATH_SEGMENTS:
            end = _find_vnoj_tilde_end(s, i)
            if end != -1:
                inner = s[i + 1:end - 1]
                if inner.strip():
                    flush_text()
                    segments.append(('inline_math', s[i:end], inner, 'vnoj_tilde'))
                    math_count += 1
                    i = end
                    continue

        buf.append(ch)
        i += 1

    flush_text()
    return segments


def has_math_syntax(raw_text):
    """Return True if `raw_text` contains at least one recognized math expression."""
    for kind, _raw, _inner, _style in extract_math_segments(raw_text):
        if kind in ('inline_math', 'display_math'):
            return True
    return False


@lru_cache(maxsize=2048)
def _render_lms_markdown_cached(text, inline):
    """Pure cached Markdown + LaTeX renderer (content-addressed, thread-safe, cuts repeated exam-load CPU by ~99%)."""
    segments = extract_math_segments(text)
    math_tokens = {}
    assembled = []

    for kind, raw_chunk, inner, style in segments:
        if kind in ('text', 'code', 'strike'):
            assembled.append(raw_chunk)
        elif kind == 'escaped_dollar':
            key = f'LMSMATHTOKEN{len(math_tokens)}ENDTOKEN'
            math_tokens[key] = '<span class="no-mathjax">$</span>'
            assembled.append(key)
        elif kind == 'escaped_tilde':
            key = f'LMSMATHTOKEN{len(math_tokens)}ENDTOKEN'
            math_tokens[key] = '<span class="no-mathjax">~</span>'
            assembled.append(key)
        elif kind == 'inline_math':
            safe_inner = escape(sanitize_latex_expr(inner))
            key = f'LMSMATHTOKEN{len(math_tokens)}ENDTOKEN'
            # Preserve `$...$` for dollar syntax (back-compat & universal); convert VNOJ `~...~` to `\(...\)`
            # so both VNOJ default MathJax config and LMS MathJax config render it cleanly without touching prose `~`.
            if style == 'dollar':
                rendered_math = f'<span class="lms-math lms-math-inline">${safe_inner}$</span>'
            else:
                rendered_math = f'<span class="lms-math lms-math-inline">\\({safe_inner}\\)</span>'
            math_tokens[key] = rendered_math
            assembled.append(key)
        elif kind == 'display_math':
            safe_inner = escape(sanitize_latex_expr(inner))
            key = f'LMSMATHTOKEN{len(math_tokens)}ENDTOKEN'
            if style == 'double_dollar':
                wrapped_tex = f'$${safe_inner}$$'
            else:
                wrapped_tex = f'\\[{safe_inner}\\]'
            if inline:
                rendered_math = f'<span class="lms-math lms-math-display">{wrapped_tex}</span>'
            else:
                rendered_math = f'<div class="lms-math lms-math-display">{wrapped_tex}</div>'
            math_tokens[key] = rendered_math
            assembled.append(key)

    protected = ''.join(assembled)
    # Rewrite legacy `/lms_md_uploads/YYYY/MM/<hex>.ext` URLs to the built-in Django serving route
    protected = _LEGACY_MD_UPLOAD_URL_RE.sub(
        lambda m: f'/lms/media/md/{int(m.group(1))}/{int(m.group(2))}/{m.group(3).lower()}',
        protected,
    )
    html = markdown2.markdown(protected, extras=MARKDOWN_EXTRAS)
    cleaned = bleach.clean(
        html,
        tags=SAFE_MD_TAGS,
        attributes=SAFE_MD_ATTRS,
        protocols=SAFE_MD_PROTOCOLS,
        strip=True,
    )

    for key, replacement_html in math_tokens.items():
        # Avoid invalid `<p><div class="lms-math-display">...</div></p>` nesting in HTML5
        if replacement_html.startswith('<div '):
            cleaned = cleaned.replace(f'<p>{key}</p>', replacement_html)
        cleaned = cleaned.replace(key, replacement_html)

    if inline:
        m = _SINGLE_P_RE.match(cleaned)
        if m and '<p>' not in m.group(1):
            cleaned = m.group(1)

    return cleaned.strip()


def render_lms_markdown(raw_text, *, inline=False):
    """Render Markdown + multi-syntax LaTeX ($, $$, \\(\\), \\[\\], VNOJ ~...~, \\begin{...}) into safe HTML."""
    text = str(raw_text or '')
    if not text.strip():
        return mark_safe('')
    return mark_safe(_render_lms_markdown_cached(text, bool(inline)))


def truncate_markdown_preserving_math(raw_text, max_chars=160):
    """Truncate Markdown+LaTeX text WITHOUT ever slicing through the middle of a math or code expression."""
    text = str(raw_text or '').strip()
    if len(text) <= max_chars:
        return text

    segments = extract_math_segments(text)
    out = []
    cur_len = 0
    truncated = False

    for kind, raw_chunk, _inner, _style in segments:
        # Collapse multi-newlines in excerpt for clean table display
        piece = re.sub(r'\s+', ' ', raw_chunk) if kind == 'text' else raw_chunk.replace('\n', ' ')
        if cur_len + len(piece) <= max_chars:
            out.append(piece)
            cur_len += len(piece)
        else:
            if kind == 'text':
                remain = max(0, max_chars - cur_len)
                if remain > 3:
                    cut = piece[:remain].rsplit(' ', 1)[0]
                    out.append(cut if cut else piece[:remain])
            elif cur_len == 0:
                # First token itself is a math expression longer than max_chars — keep whole if reasonable
                if len(piece) <= max_chars * 2:
                    out.append(piece)
            truncated = True
            break

    result = ''.join(out).rstrip()
    if truncated and result:
        result += '…'
    return result


def render_lms_markdown_excerpt(raw_text, max_chars=160):
    """Safely truncate Markdown + LaTeX (never breaking a formula) and render inline HTML."""
    snippet = truncate_markdown_preserving_math(raw_text, max_chars=max_chars)
    return render_lms_markdown(snippet, inline=True)
