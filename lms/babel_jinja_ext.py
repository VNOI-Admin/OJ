"""Lightweight Jinja2 extension for Babel message extraction on django-jinja templates.

Provides no-op parsers for django-jinja / DMOJ custom tags (such as `{% csrf_token %}`)
so `pybabel extract` with `silent=false` never fails or silently drops strings from
templates that contain Django forms.
"""

from jinja2 import nodes
from jinja2.ext import Extension


class DjangoJinjaCompatExtension(Extension):
    tags = {'csrf_token'}

    def parse(self, parser):
        lineno = next(parser.stream).lineno
        return nodes.Output([], lineno=lineno)
