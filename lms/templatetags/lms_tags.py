"""Django/Jinja2 template helpers exposing canonical LMS RBAC checks to frontend templates."""

from django import template
from django_jinja import library

from lms.permissions import is_lms_admin, is_lms_teacher

register = template.Library()


@library.global_function
def lms_is_teacher(user):
    return is_lms_teacher(user)


@library.global_function
def lms_is_admin(user):
    return is_lms_admin(user)
