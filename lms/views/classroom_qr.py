"""Classroom & CourseItem Quick-Access QR views (instant modal, fullscreen projector, PNG card, live stats & scan entry)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from lms.models import Attempt, Classroom, CourseItem, GradeEntry, ReadingLog
from lms.permissions import (
    can_access_course_item,
    get_profile,
    is_class_member,
    is_class_staff,
)
from lms.services.enrollment import join_classroom_by_code
from lms.services.open_access import generate_qr_card_png, generate_qr_svg
from lms.templatetags.lms_tags import format_vn_datetime


def _item_live_counts(course_item):
    """Compute live classroom participation stats for a CourseItem on the projector."""
    classroom = course_item.classroom
    if not classroom:
        return {'total_students': 0, 'entered_count': 0, 'submitted_count': 0}

    student_ids = set(
        classroom.enrollments.filter(role='student', status='active')
        .values_list('profile_id', flat=True)
    )
    if not student_ids:
        return {'total_students': 0, 'entered_count': 0, 'submitted_count': 0}

    att_all = set(
        Attempt.objects.filter(course_item=course_item, profile_id__in=student_ids)
        .values_list('profile_id', flat=True)
    )
    att_done = set(
        Attempt.objects.filter(
            course_item=course_item,
            profile_id__in=student_ids,
            status__in=('submitted', 'graded', 'expired'),
        ).values_list('profile_id', flat=True)
    )
    read_all = set(
        ReadingLog.objects.filter(course_item=course_item, profile_id__in=student_ids)
        .values_list('profile_id', flat=True)
    )
    ge_done = set(
        GradeEntry.objects.filter(
            course_item=course_item,
            profile_id__in=student_ids,
            status__in=('submitted', 'graded'),
        ).values_list('profile_id', flat=True)
    )
    entered = att_all | read_all | ge_done
    submitted = att_done | ge_done
    return {
        'total_students': len(student_ids),
        'entered_count': len(entered),
        'submitted_count': len(submitted),
    }


@login_required
@require_GET
def course_item_quick_enter(request, item_id):
    """Short QR scan landing URL (/lms/q/<item_id>/): forces login if needed, then enters CourseItem directly."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    if can_access_course_item(request.user, course_item):
        return redirect('lms:course_item_play', item_id=course_item.id)

    classroom = course_item.classroom
    if classroom and not is_class_member(request.user, classroom):
        messages.warning(
            request,
            f'Bạn chưa tham gia lớp "{classroom.name}". Vui lòng nhập mã tham gia lớp do giáo viên cung cấp để mở bài "{course_item.display_title}".',
        )
        return redirect('lms:dashboard')

    raise PermissionDenied('Bạn không có quyền truy cập nội dung học tập này.')


@login_required
@require_GET
def classroom_quick_join(request, join_code):
    """Short QR scan URL (/lms/join/<code>/): logs in if needed, joins classroom & opens classroom_detail."""
    profile = get_profile(request.user)
    classroom, msg = join_classroom_by_code(profile, join_code)
    if classroom:
        messages.success(request, msg)
        if is_class_member(request.user, classroom):
            return redirect('lms:classroom_detail', code=classroom.code)
        return redirect('lms:dashboard')
    messages.error(request, msg)
    return redirect('lms:dashboard')


@login_required
@require_GET
def course_item_qr_json(request, item_id):
    """Return offline SVG QR + metadata for instant popup modal on Teacher's Classroom view."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được mở mã QR bài học.')

    short_url = request.build_absolute_uri(reverse('lms:course_item_quick_enter', args=[course_item.id]))
    handler = course_item.resource.get_handler()
    stats = _item_live_counts(course_item)

    return JsonResponse({
        'ok': True,
        'item_id': course_item.id,
        'title': course_item.display_title,
        'classroom_name': classroom.name,
        'join_code': classroom.join_code,
        'module_title': course_item.module.title,
        'handler_label': handler.label if handler else course_item.resource.handler_code,
        'due_text': format_vn_datetime(course_item.due_at) if course_item.due_at else '',
        'short_url': short_url,
        'projector_url': reverse('lms:course_item_qr_projector', args=[course_item.id]),
        'png_url': reverse('lms:course_item_qr_png', args=[course_item.id]),
        'svg': generate_qr_svg(short_url),
        'stats': stats,
    })


@login_required
@require_GET
def course_item_qr_projector(request, item_id):
    """High-contrast Fullscreen Projector view for scanning into a Classroom CourseItem."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được trình chiếu mã QR.')

    short_url = request.build_absolute_uri(reverse('lms:course_item_quick_enter', args=[course_item.id]))
    handler = course_item.resource.get_handler()
    stats = _item_live_counts(course_item)

    return render(request, 'lms/classroom_qr_projector.html', {
        'mode': 'item',
        'title': f'Chiếu QR: {course_item.display_title}',
        'heading': course_item.display_title,
        'subtitle': f'{classroom.name} · {course_item.module.title}',
        'badge_label': handler.label if handler else course_item.resource.handler_code,
        'badge_color': handler.color if handler else '#2563eb',
        'short_url': short_url,
        'qr_svg': generate_qr_svg(short_url),
        'png_url': reverse('lms:course_item_qr_png', args=[course_item.id]),
        'back_url': reverse('lms:classroom_detail', args=[classroom.code]),
        'play_url': reverse('lms:course_item_play', args=[course_item.id]),
        'live_stats_url': reverse('lms:course_item_qr_live_stats', args=[course_item.id]),
        'classroom': classroom,
        'course_item': course_item,
        'stats': stats,
    })


@login_required
@require_GET
def course_item_qr_png(request, item_id):
    """Downloadable high-contrast PNG QR card for a CourseItem."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được tải thẻ QR.')

    short_url = request.build_absolute_uri(reverse('lms:course_item_quick_enter', args=[course_item.id]))
    png_bytes = generate_qr_card_png(short_url, course_item.display_title, f'#{course_item.id}')
    resp = HttpResponse(png_bytes, content_type='image/png')
    resp['Content-Disposition'] = f'attachment; filename="qr_item_{course_item.id}.png"'
    return resp


@login_required
@require_GET
def course_item_qr_live_stats(request, item_id):
    """Live student participation stats JSON polled every 5s on the QR Projector screen."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom'),
        pk=item_id,
    )
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    return JsonResponse({'ok': True, **_item_live_counts(course_item)})


@login_required
@require_GET
def classroom_qr_projector(request, code):
    """High-contrast Fullscreen Projector view for students to scan & join the Classroom quickly."""
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được chiếu mã QR vào lớp.')

    join_url = request.build_absolute_uri(reverse('lms:classroom_quick_join', args=[classroom.join_code]))
    total_students = classroom.enrollments.filter(role='student', status='active').count()

    return render(request, 'lms/classroom_qr_projector.html', {
        'mode': 'classroom_join',
        'title': f'Chiếu QR vào lớp: {classroom.name}',
        'heading': f'Tham gia lớp: {classroom.name}',
        'subtitle': (f'Môn {classroom.course.subject.name}' if classroom.course.subject else f'Lớp {classroom.name}'),
        'badge_label': 'Quét để vào lớp học',
        'badge_color': '#059669',
        'short_url': join_url,
        'qr_svg': generate_qr_svg(join_url),
        'png_url': reverse('lms:classroom_qr_png', args=[classroom.code]),
        'back_url': reverse('lms:classroom_detail', args=[classroom.code]),
        'play_url': '',
        'live_stats_url': '',
        'classroom': classroom,
        'course_item': None,
        'stats': {'total_students': total_students, 'entered_count': total_students, 'submitted_count': 0},
    })


@login_required
@require_GET
def classroom_qr_png(request, code):
    """Downloadable high-contrast PNG QR card for joining a Classroom."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được tải thẻ QR vào lớp.')

    join_url = request.build_absolute_uri(reverse('lms:classroom_quick_join', args=[classroom.join_code]))
    png_bytes = generate_qr_card_png(join_url, classroom.name, classroom.join_code)
    resp = HttpResponse(png_bytes, content_type='image/png')
    resp['Content-Disposition'] = f'attachment; filename="qr_class_{classroom.code}.png"'
    return resp
