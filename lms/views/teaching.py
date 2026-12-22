"""Live In-Class Teaching Toolkit: Smart Random Picker, Timer, Instant Grouping, Attendance/Bonus & Live QR Quick Polls."""

from decimal import Decimal
import json
import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from judge.models import Profile
from lms.models import (
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    QuickPoll,
    QuickPollVote,
)
from lms.permissions import get_profile, is_class_staff, is_lms_teacher
from lms.services.assessment_tools import (
    compute_classroom_participation_summary,
    compute_poll_results,
    suggest_tt22_comment,
)
from lms.services.data_exchange.exporters import (
    export_tabular_csv,
    export_tabular_pdf,
    export_tabular_xlsx,
)
from lms.services.open_access import generate_qr_svg


def _poll_cookie_name(poll):
    return f'lms_poll_voter_{poll.id}'


@login_required
def live_teach_board(request, code):
    """Interactive Live Classroom Teaching Dashboard (Projector & Mobile-friendly)."""
    classroom = get_object_or_404(Classroom.objects.select_related('course', 'course__subject'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được mở Bảng Dạy học trực tiếp.')

    student_rows = compute_classroom_participation_summary(classroom)
    recent_logs = list(
        ClassroomParticipationLog.objects.filter(classroom=classroom)
        .select_related('profile__user', 'recorded_by__user')
        .order_by('-created_at')[:30]
    )
    active_polls = list(classroom.quick_polls.order_by('-is_active', '-created_at')[:10])
    groups = list(classroom.groups.prefetch_related('members__user'))

    students_json = json.dumps([
        {
            'id': r['profile_id'],
            'username': r['username'],
            'full_name': r['full_name'],
            'bonus_total': float(r['bonus_total']),
            'oral_avg': float(r['oral_avg']) if r['oral_avg'] is not None else None,
            'total_calls': r['total_calls'],
            'absent_count': r['absent_count'],
        }
        for r in student_rows
    ], ensure_ascii=False)

    return render(request, 'lms/teaching/live_board.html', {
        'title': f'Dạy học trực tiếp: {classroom.name}',
        'nav_tab': ['lms'],
        'classroom': classroom,
        'student_rows': student_rows,
        'students_json': students_json,
        'recent_logs': recent_logs,
        'active_polls': active_polls,
        'groups': groups,
        'today': timezone.localdate(),
    })


@login_required
@require_POST
def live_record_participation(request, code):
    """1-tap AJAX or form endpoint recording bonus points, oral checks, attendance, or notes."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or 'application/json' in (request.content_type or ''):
            return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được ghi nhận đánh giá thường xuyên.')

    if request.content_type and 'application/json' in request.content_type:
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except ValueError:
            return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)
        is_json = True
    else:
        data = request.POST
        is_json = False

    prof_id = data.get('profile_id')
    profile = get_object_or_404(Profile, pk=prof_id)
    if not classroom.enrollments.filter(profile=profile, role='student', status='active').exists():
        if is_json:
            return JsonResponse({'ok': False, 'error': 'Học sinh không thuộc lớp này.'}, status=403)
        raise PermissionDenied('Học sinh này không thuộc lớp.')

    rec_type = (data.get('record_type') or 'bonus').strip()
    valid_types = {c[0] for c in ClassroomParticipationLog.RECORD_TYPE_CHOICES}
    if rec_type not in valid_types:
        rec_type = 'bonus'

    try:
        raw_pts = data.get('points')
        if raw_pts in (None, ''):
            pts = Decimal('1.00') if rec_type == 'bonus' else Decimal('0.00')
        else:
            pts = Decimal(str(raw_pts)).quantize(Decimal('0.01'))
    except Exception:
        pts = Decimal('0.00')

    note = (data.get('note') or '').strip()[:255]
    log = ClassroomParticipationLog.objects.create(
        classroom=classroom,
        profile=profile,
        recorded_by=get_profile(request.user),
        record_type=rec_type,
        points=pts,
        note=note,
        session_date=timezone.localdate(),
    )

    if is_json:
        return JsonResponse({
            'ok': True,
            'log_id': log.id,
            'student': profile.user.get_full_name() or profile.user.username,
            'record_type': log.get_record_type_display(),
            'points': str(log.points),
        })

    messages.success(request, f'Đã ghi nhận {log.get_record_type_display()} ({pts}) cho {profile.user.get_full_name() or profile.user.username}.')
    return redirect('lms:live_teach_board', code=classroom.code)


@login_required
@require_POST
def live_delete_participation(request, code, log_id):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xóa bản ghi này.')
    log = get_object_or_404(ClassroomParticipationLog, pk=log_id, classroom=classroom)
    log.delete()
    messages.info(request, 'Đã xóa ghi nhận đánh giá thường xuyên.')
    return redirect('lms:live_teach_board', code=classroom.code)


@login_required
@require_POST
def live_save_random_groups(request, code):
    """Persist randomly generated classroom groups directly into ClassGroup for differentiated assignments."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    groups_data = payload.get('groups') or []
    active_ids = set(
        classroom.enrollments.filter(role='student', status='active').values_list('profile_id', flat=True)
    )
    saved_count = 0
    for g in groups_data:
        name = (g.get('name') or '').strip()[:100]
        member_ids = [int(i) for i in (g.get('member_ids') or []) if str(i).isdigit() and int(i) in active_ids]
        if not name or not member_ids:
            continue
        grp, _ = ClassGroup.objects.get_or_create(classroom=classroom, name=name)
        grp.members.set(member_ids)
        saved_count += 1
    return JsonResponse({'ok': True, 'saved_count': saved_count})


@login_required
@require_GET
def live_export_participation(request, code, fmt):
    """Export Classroom Participation, Bonus Points, Oral Checks & TT22 comments to Excel / CSV / PDF."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất dữ liệu lớp này.')
    fmt = fmt.lower()
    if fmt not in ('xlsx', 'csv', 'pdf'):
        raise Http404('Định dạng không hỗ trợ.')

    summary = compute_classroom_participation_summary(classroom)
    headers = ['STT', 'Tài khoản', 'Họ và tên', 'Tổng điểm cộng', 'Lượt phát biểu', 'ĐTB Miệng', 'Vắng', 'Đi muộn', 'Gợi ý nhận xét TT 22']
    rows = [
        [
            idx, r['username'], r['full_name'], str(r['bonus_total']), r['bonus_count'],
            str(r['oral_avg']) if r['oral_avg'] is not None else '—',
            r['absent_count'], r['late_count'],
            suggest_tt22_comment(r['oral_avg'], bonus_points=r['bonus_total'], absent_count=r['absent_count']),
        ]
        for idx, r in enumerate(summary, start=1)
    ]
    if fmt == 'csv':
        data = export_tabular_csv(headers, rows)
        resp = HttpResponse(data, content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="ThuongXuyen_{classroom.code}.csv"'
        return resp
    if fmt == 'pdf':
        data = export_tabular_pdf(f'ĐÁNH GIÁ THƯỜNG XUYÊN LỚP {classroom.name}', headers, rows, force_landscape=True)
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="ThuongXuyen_{classroom.code}.pdf"'
        return resp
    data = export_tabular_xlsx(f'ĐÁNH GIÁ THƯỜNG XUYÊN LỚP {classroom.name}', headers, rows, sheet_name='ThuongXuyen')
    resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="ThuongXuyen_{classroom.code}.xlsx"'
    return resp


# ===========================================================================
# LIVE CLASSROOM QUICK POLL / EXIT TICKET (QR + HTMX LIVE BAR CHART)
# ===========================================================================

@login_required
@require_POST
def quick_poll_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được tạo Khảo sát nhanh.')
    profile = get_profile(request.user)

    cls_code = (request.POST.get('classroom_code') or '').strip()
    classroom = None
    if cls_code:
        classroom = get_object_or_404(Classroom, code=cls_code)
        if not is_class_staff(request.user, classroom):
            raise PermissionDenied('Bạn không thuộc giáo viên của lớp này.')

    qtext = (request.POST.get('question_text') or '').strip()
    if not qtext:
        messages.error(request, 'Vui lòng nhập nội dung câu hỏi khảo sát nhanh.')
        return redirect('lms:live_teach_board', code=classroom.code) if classroom else redirect('lms:assessment_hub')

    poll_type = request.POST.get('poll_type', 'understanding')
    options = []
    if poll_type == 'mcq':
        for key in ('A', 'B', 'C', 'D'):
            lbl = (request.POST.get(f'opt_{key}') or '').strip()
            if lbl:
                options.append({'key': key, 'label': lbl})
        if len(options) < 2:
            options = [{'key': 'A', 'label': 'Phương án A'}, {'key': 'B', 'label': 'Phương án B'}]
    elif poll_type == 'understanding':
        options = [
            {'key': 'A', 'label': 'Hiểu rõ, làm bài được ngay'},
            {'key': 'B', 'label': 'Hiểu cơ bản, cần luyện thêm'},
            {'key': 'C', 'label': 'Còn vướng, cần thầy/cô giảng lại'},
        ]

    poll = QuickPoll.objects.create(
        classroom=classroom,
        owner=profile,
        question_text=qtext[:400],
        poll_type=poll_type,
        options=options,
        correct_key=(request.POST.get('correct_key') or '').strip().upper()[:8],
        allow_anonymous=request.POST.get('allow_anonymous', '1') in ('1', 'on', 'true'),
        is_active=True,
    )
    messages.success(request, f'Đã mở Khảo sát nhanh [{poll.code}]!')
    return redirect('lms:quick_poll_projector', poll_id=poll.id)


@login_required
def quick_poll_projector(request, poll_id):
    """Fullscreen Projector view for a Live Quick Poll (offline SVG QR + 3s HTMX live bar chart)."""
    poll = get_object_or_404(QuickPoll.objects.select_related('classroom', 'owner__user'), pk=poll_id)
    profile = get_profile(request.user)
    allowed = request.user.is_superuser or poll.owner_id == getattr(profile, 'id', None) or (
        poll.classroom_id and is_class_staff(request.user, poll.classroom)
    )
    if not allowed:
        raise PermissionDenied('Bạn không có quyền điều khiển khảo sát này.')

    vote_url = request.build_absolute_uri(reverse('lms:quick_poll_vote', args=[poll.code]))
    qr_svg = generate_qr_svg(vote_url)
    results = compute_poll_results(poll)
    return render(request, 'lms/teaching/poll_projector.html', {
        'title': f'Khảo sát nhanh [{poll.code}]',
        'poll': poll,
        'classroom': poll.classroom,
        'vote_url': vote_url,
        'qr_svg': qr_svg,
        'results': results,
    })


@login_required
@require_GET
def quick_poll_live_results(request, poll_id):
    poll = get_object_or_404(QuickPoll.objects.select_related('classroom'), pk=poll_id)
    profile = get_profile(request.user)
    allowed = request.user.is_superuser or poll.owner_id == getattr(profile, 'id', None) or (
        poll.classroom_id and is_class_staff(request.user, poll.classroom)
    )
    if not allowed:
        raise PermissionDenied('Forbidden')
    results = compute_poll_results(poll)
    return render(request, 'lms/teaching/partials/poll_results.html', {
        'poll': poll,
        'results': results,
    })


@login_required
@require_POST
def quick_poll_toggle(request, poll_id):
    poll = get_object_or_404(QuickPoll, pk=poll_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or poll.owner_id == getattr(profile, 'id', None)):
        raise PermissionDenied('Forbidden')
    poll.is_active = not poll.is_active
    poll.save(update_fields=['is_active'])
    messages.success(request, f'Đã {"MỞ" if poll.is_active else "ĐÓNG"} khảo sát [{poll.code}].')
    return redirect('lms:quick_poll_projector', poll_id=poll.id)


def quick_poll_vote(request, code):
    """Ultra-fast 1-tap student/guest voting screen via QR or Classroom banner."""
    poll = get_object_or_404(QuickPoll.objects.select_related('classroom', 'owner__user'), code__iexact=code.strip().upper())
    if not poll.allow_anonymous and not request.user.is_authenticated:
        return redirect(f'/accounts/login/?next={request.path}')

    profile = get_profile(request.user) if request.user.is_authenticated else None
    cookie_name = _poll_cookie_name(poll)
    voter_token = f'p:{profile.id}' if profile else (request.COOKIES.get(cookie_name) or '')
    existing_vote = QuickPollVote.objects.filter(poll=poll, voter_token=voter_token).first() if voter_token else None

    if request.method == 'POST' and poll.is_active:
        if not voter_token:
            voter_token = f'g:{secrets.token_hex(12)}'
        selected_key = (request.POST.get('selected_key') or '').strip().upper()[:16]
        text_resp = (request.POST.get('text_response') or '').strip()[:400]
        voter_name = (
            request.user.get_full_name().strip() or request.user.username
            if request.user.is_authenticated
            else (request.POST.get('voter_name') or '').strip()[:120]
        )
        if poll.poll_type == 'open_text' and not text_resp:
            messages.error(request, 'Vui lòng nhập câu trả lời của bạn.')
        elif poll.poll_type != 'open_text' and not selected_key:
            messages.error(request, 'Vui lòng chọn một phương án.')
        else:
            existing_vote, _ = QuickPollVote.objects.update_or_create(
                poll=poll,
                voter_token=voter_token,
                defaults={
                    'profile': profile,
                    'voter_name': voter_name,
                    'selected_key': selected_key,
                    'text_response': text_resp,
                },
            )
            resp = redirect('lms:quick_poll_vote', code=poll.code)
            if not profile:
                resp.set_cookie(cookie_name, voter_token, max_age=86400, httponly=True, samesite='Lax')
            return resp

    results = compute_poll_results(poll) if (existing_vote and poll.show_results_to_students) else None
    return render(request, 'lms/teaching/poll_vote.html', {
        'title': f'Khảo sát nhanh [{poll.code}]',
        'nav_tab': ['lms'],
        'poll': poll,
        'classroom': poll.classroom,
        'existing_vote': existing_vote,
        'results': results,
        'is_open_minimal': not request.user.is_authenticated,
    })
