"""Reusable searchable select widgets & grouped choice fields for all CSOJ LMS forms.

Any form (built-in or future handler plugin) can use `LmsSearchableSelect` or
`LmsSearchableSelectMultiple` to automatically get:
  - Vietnamese diacritic-insensitive live search
  - <optgroup> preservation (e.g. Official School/Dept vs Personal topics)
  - Optional remote AJAX lookup (`remote_url`)
  - Optional cascading reload when parent fields change (`depends_on`)
"""

from django import forms


def _merge_searchable_attrs(attrs, *, placeholder, remote_url, depends_on, allow_clear, multiple=False):
    merged = dict(attrs or {})
    merged['data-lms-select'] = '1'
    if placeholder:
        merged['data-placeholder'] = placeholder
    if remote_url:
        merged['data-remote-url'] = remote_url
    if depends_on:
        merged['data-depends-on'] = depends_on
    if allow_clear and not multiple:
        merged['data-allow-clear'] = '1'
    existing_cls = merged.get('class', '')
    if 'lms-searchable' not in existing_cls:
        merged['class'] = f'{existing_cls} lms-searchable'.strip()
    return merged


class LmsSearchableSelect(forms.Select):
    """Reusable single-value searchable combobox widget."""

    def __init__(
        self,
        attrs=None,
        choices=(),
        *,
        placeholder='-- Chọn hoặc gõ để tìm... --',
        remote_url='',
        depends_on='',
        allow_clear=True,
    ):
        merged = _merge_searchable_attrs(
            attrs,
            placeholder=placeholder,
            remote_url=remote_url,
            depends_on=depends_on,
            allow_clear=allow_clear,
            multiple=False,
        )
        super().__init__(attrs=merged, choices=choices)


class LmsSearchableSelectMultiple(forms.SelectMultiple):
    """Reusable multi-value searchable combobox widget with removable chips."""

    def __init__(
        self,
        attrs=None,
        choices=(),
        *,
        placeholder='Gõ để tìm và chọn nhiều mục...',
        remote_url='',
        depends_on='',
    ):
        merged = _merge_searchable_attrs(
            attrs,
            placeholder=placeholder,
            remote_url=remote_url,
            depends_on=depends_on,
            allow_clear=False,
            multiple=True,
        )
        super().__init__(attrs=merged, choices=choices)


class _GroupedTopicChoiceIterator(forms.models.ModelChoiceIterator):
    """Lazy iterator grouping Topics into Official (School/Dept) & Personal <optgroup> sections."""

    def __iter__(self):
        if self.field.empty_label is not None:
            yield ('', self.field.empty_label)
        official = []
        personal = []
        for obj in self.queryset.all():
            pair = self.choice(obj)
            if getattr(obj, 'scope', 'official') == 'personal':
                personal.append(pair)
            else:
                official.append(pair)
        if official:
            yield ('Chuẩn Trường / Tổ chuyên môn', official)
        if personal:
            yield ('Chủ đề cá nhân của tôi', personal)


class LmsGroupedTopicChoiceField(forms.ModelChoiceField):
    """ModelChoiceField rendering Topics into Official (School/Dept) & Personal <optgroup> sections."""

    iterator = _GroupedTopicChoiceIterator

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('empty_label', '-- Không chọn chủ đề --')
        kwargs.setdefault(
            'widget',
            LmsSearchableSelect(
                placeholder='-- Chọn hoặc tìm chủ đề... --',
                remote_url='/lms/api/lookup/topics/',
                depends_on='select[name="subject"],select[name="grade_level"]',
            ),
        )
        super().__init__(*args, **kwargs)


class LmsMonacoEditorWidget(forms.Textarea):
    """Plug-and-play Django Form Widget powered by local offline Monaco Editor IDE.

    Usage in any Django Form:
        code = forms.CharField(widget=LmsMonacoEditorWidget(language='python', height=460))
    """

    def __init__(
        self,
        attrs=None,
        *,
        language='plaintext',
        height=420,
        read_only=False,
        show_lang_picker=False,
        lang_select='',
        storage_key='',
        filename='',
        minimap=False,
        compact=False,
    ):
        merged = dict(attrs or {})
        merged.setdefault('rows', 14)
        merged['data-lms-monaco'] = '1'
        merged['data-monaco-lang'] = language
        merged['data-monaco-height'] = str(int(height))
        if read_only:
            merged['readonly'] = 'readonly'
            merged['data-monaco-readonly'] = '1'
        if show_lang_picker:
            merged['data-monaco-lang-picker'] = '1'
        if lang_select:
            merged['data-monaco-lang-select'] = lang_select
        if storage_key:
            merged['data-monaco-storage-key'] = storage_key
        if filename:
            merged['data-monaco-filename'] = filename
        if minimap:
            merged['data-monaco-minimap'] = '1'
        if compact:
            merged['data-monaco-compact'] = '1'
        super().__init__(attrs=merged)


class LmsMarkdownWidget(forms.Textarea):
    """Reusable CSOJ Martor-style Markdown + LaTeX Editor widget with live Preview & Image Upload."""

    def __init__(self, attrs=None, *, compact=False, rows=None, placeholder=''):
        merged = dict(attrs or {})
        merged['data-lms-md'] = 'compact' if compact else '1'
        if rows is not None:
            merged['rows'] = int(rows)
        else:
            merged.setdefault('rows', 3 if compact else 6)
        if placeholder:
            merged.setdefault('placeholder', placeholder)
        super().__init__(attrs=merged)
