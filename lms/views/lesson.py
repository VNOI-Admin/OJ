"""Secure sandboxed asset serving for Study-Only Interactive Lessons (HTML AI Slides / Algorithm Demos)."""

import mimetypes
import os

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from lms.models import CourseItem, Resource
from lms.permissions import can_view_resource, check_course_item_entry
from lms.services.storage import build_html_ai_csp, safe_resolve_private_path


def _serve_lesson_package_file(request, version, asset_path):
    if not version or not version.file_path:
        raise Http404('Không tìm thấy gói bài giảng HTML.')
    package_root = safe_resolve_private_path(version.file_path)
    try:
        target_abs = safe_resolve_private_path(os.path.join(version.file_path, asset_path))
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')
    if not target_abs.startswith(package_root + os.sep) or not os.path.isfile(target_abs):
        raise Http404('Tệp bài giảng không tồn tại.')

    content_type, _ = mimetypes.guess_type(target_abs)
    ext = os.path.splitext(target_abs)[1].lower()
    if ext in ('.html', '.htm'):
        from django.http import HttpResponse
        from lms.services.math_export import inject_html_ai_local_mathjax
        with open(target_abs, 'rb') as fh:
            raw_html = fh.read().decode('utf-8', errors='replace')
        origin = f'{request.scheme}://{request.get_host()}'
        processed = inject_html_ai_local_mathjax(raw_html, origin=origin)
        if processed != raw_html:
            resp = HttpResponse(processed, content_type='text/html; charset=utf-8')
        else:
            resp = FileResponse(open(target_abs, 'rb'), content_type=content_type or 'text/html; charset=utf-8')
        resp['Content-Security-Policy'] = build_html_ai_csp(request)
    else:
        resp = FileResponse(open(target_abs, 'rb'), content_type=content_type or 'application/octet-stream')
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Referrer-Policy'] = 'no-referrer'
    return resp


@login_required
@require_GET
@xframe_options_sameorigin
def lesson_item_asset(request, item_id, asset_path):
    """Serve HTML/CSS/JS slide/demo assets for an interactive_lesson CourseItem (open revisit for study!)."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)
    return _serve_lesson_package_file(request, course_item.effective_version, asset_path)


@login_required
@require_GET
@xframe_options_sameorigin
def lesson_linked_asset(request, item_id, asset_path):
    """Serve assets of an integrated/linked Resource inside an interactive_lesson CourseItem."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    ver = course_item.effective_version
    linked_id = (ver.payload or {}).get('linked_resource_id') if ver else None
    if not linked_id:
        linked_id = (course_item.resource.config or {}).get('linked_resource_id')
    if not linked_id:
        raise Http404('Bài giảng không có học liệu tích hợp.')
    linked = get_object_or_404(Resource.objects.select_related('current_version'), pk=linked_id, is_archived=False)
    return _serve_lesson_package_file(request, linked.current_version, asset_path)


@login_required
@require_GET
@xframe_options_sameorigin
def lesson_resource_asset(request, resource_id, asset_path):
    """Teacher preview of an interactive_lesson / linked HTML resource directly from Library."""
    resource = get_object_or_404(Resource.objects.select_related('current_version'), pk=resource_id)
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xem trước học liệu này.')
    return _serve_lesson_package_file(request, resource.current_version, asset_path)
