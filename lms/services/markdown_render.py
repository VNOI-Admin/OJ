"""Unified Safe Markdown + LaTeX Renderer for all CSOJ LMS Viewers & Editor Live Previews.

Features:
  - Full GitHub-flavored Markdown via `markdown2` (headings, bold, italic, strike, lists, task lists,
    blockquotes, tables, fenced code blocks, inline code, links, images, horizontal rules).
  - Preserves LaTeX math (`$$...$$`, `\\[...\\]`, `\\(...\\)`, `$...$`) untouched through Markdown parsing
    so underscores, backslashes, and comparison operators render cleanly in MathJax 3.
  - Strict XSS sanitization via `bleach` (blocks <script>, on* handlers, javascript: URLs, iframes).
  - Supports `inline=True` for MCQ choices / True-False statements / short labels (strips single <p> wrapper).
"""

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

# Match fenced code, inline code, OR LaTeX math delimiters in a single pass so `$` inside code is ignored!
_CODE_OR_MATH_RE = re.compile(
    r'(```[\s\S]*?```'
    r'|~~~[\s\S]*?~~~'
    r'|`[^`\n]+`'
    r'|\$\$[\s\S]+?\$\$'
    r'|\\\[[\s\S]+?\\\]'
    r'|\\\([\s\S]+?\\\)'
    r'|(?<!\\)\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$)',
    re.MULTILINE,
)

_SINGLE_P_RE = re.compile(r'^\s*<p>([\s\S]*?)</p>\s*$', re.IGNORECASE)


def render_lms_markdown(raw_text, *, inline=False):
    """Render Markdown + LaTeX into strictly bleach-sanitized HTML."""
    text = str(raw_text or '')
    if not text.strip():
        return mark_safe('')

    math_tokens = {}

    def _protect(match):
        chunk = match.group(0)
        # Keep code spans/blocks untouched for markdown2 to format
        if chunk.startswith('```') or chunk.startswith('~~~') or chunk.startswith('`'):
            return chunk
        key = f'LMSMATHTOKEN{len(math_tokens)}ENDTOKEN'
        math_tokens[key] = chunk
        return key

    protected = _CODE_OR_MATH_RE.sub(_protect, text)

    html = markdown2.markdown(protected, extras=MARKDOWN_EXTRAS)
    cleaned = bleach.clean(
        html,
        tags=SAFE_MD_TAGS,
        attributes=SAFE_MD_ATTRS,
        protocols=SAFE_MD_PROTOCOLS,
        strip=True,
    )

    # Restore protected LaTeX expressions with HTML entities escaped so `<` / `>` / `&` never break DOM
    for key, math_src in math_tokens.items():
        cleaned = cleaned.replace(key, escape(math_src))

    if inline:
        m = _SINGLE_P_RE.match(cleaned)
        if m and '<p>' not in m.group(1):
            cleaned = m.group(1)

    return mark_safe(cleaned.strip())
