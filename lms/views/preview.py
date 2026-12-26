"""Unified Student Preview endpoints for CourseItems, Library Resources, Quizzes, and CSOJ Problems/Contests.

All preview endpoints enforce strict teacher RBAC and delegate to the EXACT SAME ResourceHandler.render_player()
used for real students, guaranteeing zero rendering divergence and zero DB/gradebook pollution.
"""

import mimetypes
import os

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from judge.models import Contest, Problem
from lms.models import CourseItem, Quiz, Resource
from lms.permissions import (
    can_view_resource,
    get_profile,
    is_class_staff,
    is_lms_teacher,
    visible_quizzes_queryset,
)
from lms.resources.registry import get_handler
from lms.services.judge_alias import (
    can_teacher_link_contest,
    can_teacher_link_problem,
    can_user_link_resource,
)
from lms.services.preview import (
    build_virtual_item_for_csoj,
    build_virtual_item_for_quiz,
    build_virtual_item_for_resource,
)
from lms.services.storage import build_html_ai_csp, safe_resolve_private_path


def _safe_next_url(request, fallback):
    nxt = (request.GET.get('next') or '').strip()
    if nxt.startswith('/lms/'):
        return nxt
    return fallback


@login_required
@require_GET
def preview_course_item(request, item_id):
    """Open any CourseItem (classroom or blueprint) in unified Student Preview mode."""
    item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    classroom = item.classroom
    profile = get_profile(request.user)
    is_allowed = bool(classroom and is_class_staff(request.user, classroom)) or (
        classroom is None and is_lms_teacher(request.user) and (
            request.user.is_superuser or item.module.course.owner_id == getattr(profile, 'id', None)
        )
    )
    if not is_allowed:
        raise PermissionDenied('Chỉ giáo viên / người biên soạn mới được bật chế độ Xem như học sinh.')

    play_url = reverse('lms:course_item_play', args=[item.id])
    nxt = (request.GET.get('next') or '').strip()
    if nxt.startswith('/lms/'):
        return redirect(f'{play_url}?as_student=1&next={nxt}')
    return redirect(f'{play_url}?as_student=1')


@login_required
@require_GET
def preview_resource(request, resource_id):
    """Preview any Library Resource directly as a student using its exact ResourceHandler."""
    resource = get_object_or_404(
        Resource.objects.select_related('owner__user', 'current_version'),
        pk=resource_id,
    )
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xem học liệu này.')
    if resource.handler_code in ('vnoj_problem', 'vnoj_contest') and not can_user_link_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền xem bài tập/kỳ thi CSOJ gốc của học liệu này.')

    handler = resource.get_handler()
    if not handler:
        raise Http404('Không tìm thấy handler cho loại học liệu này.')

    virtual_item = build_virtual_item_for_resource(resource)
    request._lms_student_preview = True
    request._lms_preview_exit_url = _safe_next_url(request, reverse('lms:library_detail', args=[resource.id]))
    request._lms_preview_label = f'Xem trước học liệu "{resource.title}" với giao diện học sinh'
    return handler.render_player(request, virtual_item)


@login_required
@require_GET
@xframe_options_sameorigin
def preview_resource_html_asset(request, resource_id, asset_path):
    """Serve HTML+JS package assets during Resource Student Preview with strict CSP sandbox."""
    resource = get_object_or_404(Resource.objects.select_related('current_version'), pk=resource_id)
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Không có quyền xem học liệu này.')

    version = resource.current_version
    ver_id = (request.GET.get('ver') or '').strip()
    if ver_id.isdigit():
        specific = resource.versions.filter(pk=int(ver_id)).first()
        if specific:
            version = specific
    if not version or not version.file_path:
        raise Http404('Không tìm thấy gói học liệu.')

    package_root = safe_resolve_private_path(version.file_path)
    try:
        target_abs = safe_resolve_private_path(os.path.join(version.file_path, asset_path))
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')

    if not target_abs.startswith(package_root + os.sep) or not os.path.isfile(target_abs):
        raise Http404('Tệp không tồn tại.')

    content_type, _ = mimetypes.guess_type(target_abs)
    ext = os.path.splitext(target_abs)[1].lower()
    if ext in ('.html', '.htm'):
        from django.http import HttpResponse
        from lms.services.math_export import inject_html_ai_local_mathjax
        with open(target_abs, 'rb') as fh:
            raw_html = fh.read().decode('utf-8', errors='replace')
        origin = f'{request.scheme}://{request.get_host()}'
        processed = inject_html_ai_local_mathjax(raw_html, origin=origin)
        from lms.services.storage import build_private_file_response
        if processed != raw_html:
            response = HttpResponse(processed, content_type='text/html; charset=utf-8')
        else:
            response = build_private_file_response(target_abs, content_type=content_type or 'text/html; charset=utf-8')
    else:
        from lms.services.storage import build_private_file_response
        response = build_private_file_response(target_abs, content_type=content_type or 'application/octet-stream')
    response['Content-Security-Policy'] = build_html_ai_csp(request)
    response['Access-Control-Allow-Origin'] = '*'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
@require_GET
@xframe_options_sameorigin
def preview_resource_doc_file(request, resource_id, kind='pdf'):
    """Serve Interactive SVG, PDF, or original DOCX/PPTX/PDF during Resource Student Preview."""
    resource = get_object_or_404(Resource.objects.select_related('current_version'), pk=resource_id)
    if not can_view_resource(request.user, resource):
        raise PermissionDenied('Không có quyền xem tài liệu này.')

    version = resource.current_version
    if not version:
        raise Http404('Không tìm thấy tài liệu.')

    if kind == 'original':
        rel_path = version.file_path
        as_attachment = True
        filename = version.original_filename or os.path.basename(rel_path)
        content_type = None
    elif kind == 'svg':
        rel_path = (version.payload or {}).get('svg_path') or ''
        as_attachment = False
        filename = os.path.basename(rel_path) or 'slides.svg'
        content_type = 'image/svg+xml'
    else:
        rel_path = (version.payload or {}).get('pdf_path') or ''
        as_attachment = False
        filename = os.path.basename(rel_path) or 'document.pdf'
        content_type = 'application/pdf'

    if not rel_path:
        raise Http404('Tệp xem trước chưa sẵn sàng.')
    try:
        abs_path = safe_resolve_private_path(rel_path)
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Tệp không tồn tại trên đĩa.')

    from lms.services.storage import build_private_file_response
    if content_type is None:
        content_type = mimetypes.guess_type(abs_path)[0] or 'application/octet-stream'
    resp = build_private_file_response(abs_path, as_attachment=as_attachment, filename=filename, content_type=content_type)
    resp['X-Content-Type-Options'] = 'nosniff'
    if kind == 'svg':
        resp['Content-Security-Policy'] = 'sandbox allow-scripts;'
    return resp


@login_required
@require_GET
def preview_quiz(request, quiz_id):
    """Preview any owned/visible Quiz directly as a student using QuizHandler (no Attempt created)."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xem trước đề kiểm tra.')
    quiz = get_object_or_404(visible_quizzes_queryset(request.user), pk=quiz_id)

    handler = get_handler('quiz')
    virtual_item = build_virtual_item_for_quiz(quiz)
    request._lms_student_preview = True
    request._lms_preview_exit_url = _safe_next_url(request, reverse('lms:quiz_builder', args=[quiz.id]))
    request._lms_preview_label = f'Xem trước đề kiểm tra "{quiz.title}" với giao diện học sinh'
    return handler.render_player(request, virtual_item)


@login_required
@require_GET
def preview_csoj_target(request, kind, code):
    """Preview an authorized CSOJ Problem or Contest as a student before linking into a course."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xem trước bài/kỳ thi CSOJ.')

    if kind == 'problem':
        obj = get_object_or_404(Problem, code=code)
        if not can_teacher_link_problem(request.user, obj):
            raise PermissionDenied('Bạn không có quyền truy cập bài tập CSOJ này để xem trước.')
        handler = get_handler('vnoj_problem')
        label = f'Xem trước bài tập CSOJ "{obj.code}" qua giao diện LMS Alias của học sinh'
    elif kind == 'contest':
        obj = get_object_or_404(Contest, key=code)
        if not can_teacher_link_contest(request.user, obj):
            raise PermissionDenied('Bạn không có quyền truy cập Contest CSOJ này để xem trước.')
        handler = get_handler('vnoj_contest')
        label = f'Xem trước kỳ thi CSOJ "{obj.key}" qua giao diện LMS Alias của học sinh'
    else:
        raise Http404('Loại nội dung CSOJ không hợp lệ.')

    virtual_item = build_virtual_item_for_csoj(kind, obj)
    request._lms_student_preview = True
    request._lms_preview_exit_url = _safe_next_url(request, reverse('lms:dashboard'))
    request._lms_preview_label = label
    return handler.render_player(request, virtual_item)
