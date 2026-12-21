"""Unified Classroom Gradebook view, manual override/excuse & Excel (.xlsx) export."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from judge.models import Profile
from lms.models import Classroom, CourseItem, GradeEntry
from lms.permissions import is_class_staff
from lms.services.export_excel import build_gradebook_matrix, export_gradebook_xlsx


@login_required
def classroom_gradebook(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được xem Sổ điểm tổng hợp.')

    group_id = request.GET.get('group', '')
    module_id = request.GET.get('module', '')
    category = request.GET.get('category', '')

    matrix = build_gradebook_matrix(
        classroom, group_id=group_id, module_id=module_id, category=category,
    )

    return render(request, 'lms/gradebook.html', {
        'title': f'Sổ điểm tổng hợp: {classroom.name}',
        'nav_tab': ['lms'],
        'classroom': classroom,
        'matrix': matrix,
        'groups': classroom.groups.all(),
        'modules': classroom.course.modules.all(),
        'category_choices': CourseItem.GRADE_CATEGORY_CHOICES,
        'filters': {'group': group_id, 'module': module_id, 'category': category},
    })


@login_required
@require_POST
def gradebook_override(request, code):
    """Allow teacher to set manual override_score, override_reason, or toggle is_excused on a GradeEntry."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền sửa điểm lớp này.')

    item = get_object_or_404(CourseItem, pk=request.POST.get('course_item_id'), module__course=classroom.course)
    profile = get_object_or_404(Profile, pk=request.POST.get('profile_id'))
    if not classroom.enrollments.filter(profile=profile, role='student', status='active').exists():
        raise PermissionDenied('Học sinh này không thuộc danh sách đang học của lớp này.')

    entry, _ = GradeEntry.objects.get_or_create(
        course_item=item,
        profile=profile,
        defaults={'classroom': classroom, 'source_type': item.resource.handler_code, 'max_score': item.max_score},
    )

    is_excused = request.POST.get('is_excused') == 'on'
    override_raw = (request.POST.get('override_score') or '').strip()
    reason = (request.POST.get('override_reason') or '').strip()[:255]

    entry.is_excused = is_excused
    entry.override_reason = reason
    if override_raw == '':
        entry.override_score = None
    else:
        try:
            val = Decimal(override_raw).quantize(Decimal('0.01'))
            if val < 0 or val > item.max_score:
                messages.error(request, f'Điểm ghi đè phải nằm trong [0, {item.max_score}].')
                return redirect('lms:classroom_gradebook', code=classroom.code)
            entry.override_score = val
            entry.status = 'graded'
            entry.synced_at = timezone.now()
        except Exception:
            messages.error(request, 'Điểm ghi đè không hợp lệ.')
            return redirect('lms:classroom_gradebook', code=classroom.code)

    entry.save()
    messages.success(request, f'Đã cập nhật điểm cho {profile.user.username} ở "{item.display_title}".')
    return redirect('lms:classroom_gradebook', code=classroom.code)


@login_required
@require_GET
def gradebook_export_xlsx(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject', 'organization'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất Sổ điểm lớp này.')

    xlsx_bytes = export_gradebook_xlsx(
        classroom,
        group_id=request.GET.get('group', ''),
        module_id=request.GET.get('module', ''),
        category=request.GET.get('category', ''),
    )
    filename = f'SoDiem_{classroom.code}.xlsx'
    resp = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp['Content-Disposition'] = f'attachment; filename="{filename}"'
    return resp
