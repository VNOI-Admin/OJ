"""Unified player entry point delegating to registered ResourceHandlers with strict RBAC & gating."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from lms.models import CourseItem
from lms.permissions import apply_no_store_headers, can_access_course_item, get_profile, is_class_staff
from lms.services.prerequisites import check_item_unlocked


@login_required
def course_item_play(request, item_id):
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    if not can_access_course_item(request.user, course_item):
        raise PermissionDenied('Bạn không có quyền truy cập nội dung học tập này.')

    classroom = course_item.classroom
    staff_view = bool(classroom and is_class_staff(request.user, classroom))
    profile = get_profile(request.user)

    if not staff_view:
        now = timezone.now()
        if course_item.open_at and now < course_item.open_at:
            messages.warning(request, 'Bài học này chưa đến thời điểm mở.')
            return redirect('lms:classroom_detail', code=classroom.code)
        unlocked, unmet = check_item_unlocked(profile, course_item)
        if not unlocked:
            reasons = ' '.join(u['reason'] for u in unmet)
            messages.warning(request, f'Chưa đủ điều kiện mở khóa: {reasons}')
            return redirect('lms:classroom_detail', code=classroom.code)

    handler = course_item.resource.get_handler()
    if not handler:
        messages.error(request, f'Không tìm thấy handler cho loại học liệu "{course_item.resource.handler_code}".')
        if classroom:
            return redirect('lms:classroom_detail', code=classroom.code)
        return redirect('lms:dashboard')

    return apply_no_store_headers(handler.render_player(request, course_item))
