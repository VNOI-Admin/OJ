"""Views & CSRoom Teacher Sync API for Offline Computer-Lab Sessions (Phase 22)."""

from collections import OrderedDict
import gzip
from io import BytesIO
import json

from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from lms.models import (
    ClassEnrollment,
    Classroom,
    CourseItem,
    DEFAULT_ALLOWED_APPS,
    DEFAULT_EXAM_ALLOWED_APPS_CODE,
    DEFAULT_EXAM_ALLOWED_APPS_WEB,
    DEFAULT_EXAM_FLAGGED_APPS,
    DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY,
    DEFAULT_FLAGGED_APPS,
    GradeEntry,
    GroupingSession,
    LabExamViolation,
    LabMachineLoginLog,
    LabSession,
    LabStudentRecord,
    Module,
)
from lms.permissions import (
    apply_no_store_headers,
    get_profile,
    is_class_staff,
    is_lms_teacher,
)
from lms.services.lab_sessions import (
    apply_lab_evaluation_to_records,
    build_lab_dashboard_payload,
    build_lab_exam_report_docx,
    close_student_machine_login,
    ensure_session_student_records,
    issue_csroom_teacher_token,
    parse_decimal_safe,
    record_student_machine_login,
    resolve_csroom_api_teacher,
    sync_lab_telemetry_batch,
    verify_student_logout_token,
)


def _safe_excel_cell(val):
    s = '' if val is None else str(val)
    if s and s[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + s
    return s


def _parse_app_csv(raw_text, default_list):
    if raw_text is None:
        return list(default_list)
    items = [p.strip().lower() for p in str(raw_text).replace('\n', ',').split(',') if p.strip()]
    return items or list(default_list)


def _read_json_body(request):
    raw = request.body or b''
    if len(raw) > 2 * 1024 * 1024:
        return None, 'Payload vượt quá 2MB'
    if (request.META.get('HTTP_CONTENT_ENCODING') or '').lower() == 'gzip':
        try:
            raw = gzip.decompress(raw)
        except OSError:
            return None, 'Dữ liệu gzip không hợp lệ'
    try:
        data = json.loads(raw.decode('utf-8') or '{}')
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, 'JSON không hợp lệ'
    if not isinstance(data, dict):
        return None, 'JSON phải là object'
    return data, None


# ---------------------------------------------------------------------------
# Teacher Web Views inside Classroom (/lms/classes/<code>/labs/...)
# ---------------------------------------------------------------------------

@login_required
def lab_session_list(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền quản lý buổi thực hành phòng máy.')

    sessions = list(
        LabSession.objects.filter(classroom=classroom)
        .select_related('module', 'primary_grade_item', 'grouping_session', 'created_by__user')
        .prefetch_related('assigned_items')
        .annotate(
            total_records=Count('student_records'),
            present_records=Count('student_records', filter=Q(student_records__attendance_status__in=['present', 'late'])),
            flagged_students=Count('student_records', filter=Q(student_records__flagged_events_count__gt=0)),
        )
    )
    modules = list(Module.objects.filter(course=classroom.course).order_by('order', 'id'))
    course_items = list(
        CourseItem.objects.filter(module__course=classroom.course)
        .select_related('module', 'resource')
        .order_by('module__order', 'order', 'id')
    )
    modules_with_items = OrderedDict()
    for it in course_items:
        m = modules_with_items.setdefault(it.module_id, {'id': it.module_id, 'title': it.module.title, 'course_items': []})
        m['course_items'].append(it)
    grouping_sessions = list(
        GroupingSession.objects.filter(
            Q(classroom=classroom) | Q(owner=get_profile(request.user))
        ).order_by('-created_at')[:20]
    )

    return render(request, 'lms/labs/lab_session_list.html', {
        'classroom': classroom,
        'sessions': sessions,
        'modules': modules,
        'course_items': course_items,
        'modules_with_items': list(modules_with_items.values()),
        'grouping_sessions': grouping_sessions,
        'default_allowed_apps': ', '.join(DEFAULT_ALLOWED_APPS),
        'default_flagged_apps': ', '.join(DEFAULT_FLAGGED_APPS),
        'today_iso': timezone.localdate().isoformat(),
    })


def _classify_item_category(handler_code):
    code = (handler_code or '').strip().lower()
    if 'quiz' in code:
        return 'quiz', 'Trắc nghiệm'
    if any(k in code for k in ('html', 'interactive', 'ai', 'web_project', 'prompt', 'speak', 'listen', 'flashcard')):
        return 'html_ai', 'Tương tác HTML / AI'
    if any(k in code for k in ('problem', 'contest', 'code', 'ide', 'dmoj', 'judge', 'csoj')):
        return 'programming', 'Lập trình CSOJ'
    return 'lesson', 'Bài học / Học liệu'


@login_required
def lab_exam_hub(request, code):
    """Dedicated Proctored Lab Exam Management Hub inside Classroom (Quiz / Interactive HTML-AI / Programming)."""
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền quản lý kiểm tra phòng máy.')

    exam_sessions = list(
        LabSession.objects.filter(classroom=classroom, session_mode='exam')
        .select_related('module', 'primary_grade_item', 'created_by__user')
        .prefetch_related('assigned_items__resource')
        .annotate(
            total_records=Count('student_records', distinct=True),
            present_records=Count('student_records', filter=Q(student_records__attendance_status__in=['present', 'late']), distinct=True),
            isolated_records=Count('student_records', filter=Q(student_records__exam_isolated=True), distinct=True),
            violations_total=Count('exam_violations', distinct=True),
        )
    )
    course_items = list(
        CourseItem.objects.filter(module__course=classroom.course, is_visible=True)
        .select_related('module', 'resource')
        .order_by('module__order', 'order', 'id')
    )
    categorized_items = {'quiz': [], 'html_ai': [], 'programming': [], 'lesson': []}
    for it in course_items:
        cat_key, cat_label = _classify_item_category(it.resource.handler_code if it.resource_id else '')
        categorized_items[cat_key].append({
            'item': it,
            'category_key': cat_key,
            'category_label': cat_label,
            'handler_code': it.resource.handler_code if it.resource_id else '',
        })

    return render(request, 'lms/labs/lab_exam_hub.html', {
        'classroom': classroom,
        'exam_sessions': exam_sessions,
        'categorized_items': categorized_items,
        'all_items': course_items,
        'default_exam_allowed_web': ', '.join(DEFAULT_EXAM_ALLOWED_APPS_WEB),
        'default_exam_allowed_code': ', '.join(DEFAULT_EXAM_ALLOWED_APPS_CODE),
        'default_exam_flagged': ', '.join(DEFAULT_EXAM_FLAGGED_APPS),
        'default_exam_flagged_chat_only': ', '.join(DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY),
        'today_iso': timezone.localdate().isoformat(),
    })


@login_required
@require_POST
def lab_session_create(request, code):
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền tạo buổi thực hành.')

    title = (request.POST.get('title') or '').strip()
    session_mode = (request.POST.get('session_mode') or 'practice').strip()
    if session_mode not in ('practice', 'exam'):
        session_mode = 'practice'

    if not title:
        messages.error(request, 'Vui lòng nhập tên buổi học / bài kiểm tra.')
        return redirect('lms:lab_exam_hub' if session_mode == 'exam' else 'lms:lab_session_list', code=classroom.code)

    room_name = (request.POST.get('room_name') or 'LAB-01').strip()[:64] or 'LAB-01'
    session_date = (request.POST.get('session_date') or '').strip() or timezone.localdate()

    exam_type = (request.POST.get('exam_type') or '').strip() if session_mode == 'exam' else ''
    if exam_type not in ('', 'quiz', 'html_ai', 'programming'):
        exam_type = 'quiz' if session_mode == 'exam' else ''

    isolation_mode = (request.POST.get('isolation_mode') or ('strict_csoj_only' if session_mode == 'exam' else 'open_monitored')).strip()
    if isolation_mode not in ('none', 'open_monitored', 'allow_ai_block_lan', 'block_ai_lan', 'strict_csoj_only'):
        isolation_mode = 'strict_csoj_only' if session_mode == 'exam' else 'open_monitored'

    try:
        duration_minutes = max(5, min(int(request.POST.get('duration_minutes') or 45), 240))
    except (TypeError, ValueError):
        duration_minutes = 45

    try:
        monitor_interval_sec = max(2, min(int(request.POST.get('monitor_interval_sec') or (2 if session_mode == 'exam' else 5)), 60))
    except (TypeError, ValueError):
        monitor_interval_sec = 2 if session_mode == 'exam' else 5

    try:
        sync_interval_sec = max(5, min(int(request.POST.get('sync_interval_sec') or (10 if session_mode == 'exam' else 20)), 120))
    except (TypeError, ValueError):
        sync_interval_sec = 10 if session_mode == 'exam' else 20

    try:
        snapshot_max_width = int(request.POST.get('snapshot_max_width') or 1280)
        if snapshot_max_width not in (800, 1280, 1600, 1920):
            snapshot_max_width = 1280
    except (TypeError, ValueError):
        snapshot_max_width = 1280

    enforce_app_blocking = request.POST.get('enforce_app_blocking', '1' if session_mode == 'exam' else '0') in ('1', 'true', 'on', 'yes')
    block_clipboard = request.POST.get('block_clipboard', '1') in ('1', 'true', 'on', 'yes')
    auto_snapshot = request.POST.get('auto_snapshot_on_violation', '1') in ('1', 'true', 'on', 'yes')

    default_allowed = (
        DEFAULT_EXAM_ALLOWED_APPS_CODE if (session_mode == 'exam' and exam_type == 'programming')
        else (DEFAULT_EXAM_ALLOWED_APPS_WEB if session_mode == 'exam' else DEFAULT_ALLOWED_APPS)
    )
    default_flagged = (
        DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY
        if isolation_mode in ('open_monitored', 'allow_ai_block_lan')
        else (DEFAULT_EXAM_FLAGGED_APPS if isolation_mode in ('block_ai_lan', 'strict_csoj_only') else DEFAULT_FLAGGED_APPS)
    )

    module = None
    mod_id = request.POST.get('module_id')
    if mod_id:
        module = Module.objects.filter(pk=mod_id, course=classroom.course).first()

    primary_item = None
    prim_id = request.POST.get('primary_grade_item_id')
    if prim_id:
        primary_item = CourseItem.objects.filter(pk=prim_id, module__course=classroom.course).first()

    grouping_session = None
    grp_sid = request.POST.get('grouping_session_id')
    if grp_sid:
        grouping_session = GroupingSession.objects.filter(
            pk=grp_sid
        ).filter(Q(classroom=classroom) | Q(owner=get_profile(request.user))).first()

    session = LabSession.objects.create(
        classroom=classroom,
        module=module,
        created_by=get_profile(request.user),
        title=title[:255],
        room_name=room_name,
        session_date=session_date,
        status='active',
        session_mode=session_mode,
        exam_type=exam_type,
        isolation_mode=isolation_mode,
        duration_minutes=duration_minutes,
        monitor_interval_sec=monitor_interval_sec,
        sync_interval_sec=sync_interval_sec,
        enforce_app_blocking=enforce_app_blocking,
        block_clipboard=block_clipboard,
        auto_snapshot_on_violation=auto_snapshot,
        snapshot_max_width=snapshot_max_width,
        primary_grade_item=primary_item,
        grouping_session=grouping_session,
        allowed_apps=_parse_app_csv(request.POST.get('allowed_apps'), default_allowed),
        flagged_apps=_parse_app_csv(request.POST.get('flagged_apps'), default_flagged),
        notes=(request.POST.get('notes') or '').strip(),
    )

    assigned_ids = [x for x in request.POST.getlist('assigned_item_ids') if str(x).isdigit()]
    if assigned_ids:
        valid_items = CourseItem.objects.filter(module__course=classroom.course, pk__in=assigned_ids)
        session.assigned_items.set(valid_items)
        if primary_item is None:
            first_item = valid_items.first()
            if first_item:
                session.primary_grade_item = first_item
                session.save(update_fields=['primary_grade_item'])

    ensure_session_student_records(session, refresh_groups=True)
    if session_mode == 'exam':
        messages.success(request, f'Đã tạo phiên Kiểm tra phòng máy cô lập "{session.title}" ({duration_minutes} phút). Mở CSRoom Master để bật Cô lập AI/Internet/LAN!')
        return redirect('lms:lab_session_dashboard', code=classroom.code, session_id=session.id)
    messages.success(request, f'Đã tạo buổi thực hành "{session.title}" tại phòng {session.room_name}.')
    return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)


@login_required
def lab_session_detail(request, code, session_id):
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền xem & đánh giá buổi thực hành.')

    session = get_object_or_404(
        LabSession.objects.select_related('classroom', 'module', 'primary_grade_item', 'grouping_session')
        .prefetch_related('assigned_items__resource'),
        pk=session_id,
        classroom=classroom,
    )
    ensure_session_student_records(session, refresh_groups=False)

    records = list(
        LabStudentRecord.objects.filter(lab_session=session)
        .select_related('profile__user', 'applied_to_item', 'evaluated_by__user')
    )
    assigned_items = list(session.assigned_items.all().order_by('module__order', 'order', 'id'))
    all_course_items = list(
        CourseItem.objects.filter(module__course=classroom.course)
        .select_related('module', 'resource')
        .order_by('module__order', 'order', 'id')
    )
    assigned_item_id_set = {it.id for it in assigned_items}
    modules_with_items = OrderedDict()
    for it in all_course_items:
        mod = modules_with_items.setdefault(it.module_id, {
            'id': it.module_id,
            'title': it.module.title,
            'course_items': [],
        })
        mod['course_items'].append(it)

    # Fetch LMS GradeEntries for all assigned items + primary_grade_item in 1 single query
    item_ids = {it.id for it in assigned_items}
    if session.primary_grade_item_id:
        item_ids.add(session.primary_grade_item_id)

    grades_by_profile = {}
    if item_ids:
        for ge in GradeEntry.objects.filter(classroom=classroom, course_item_id__in=item_ids):
            grades_by_profile.setdefault(ge.profile_id, {})[ge.course_item_id] = ge

    # Attach LMS scores & build group summaries for Group Practice Grading panel
    groups_map = OrderedDict()
    present_count = 0
    late_count = 0
    flagged_total = 0
    evaluated_count = 0

    for rec in records:
        if rec.attendance_status == 'present':
            present_count += 1
        elif rec.attendance_status == 'late':
            late_count += 1
        if rec.flagged_events_count > 0:
            flagged_total += rec.flagged_events_count
        if rec.evaluated_at is not None:
            evaluated_count += 1

        rec.lms_item_grades = [
            {
                'item': it,
                'entry': grades_by_profile.get(rec.profile_id, {}).get(it.id),
            }
            for it in assigned_items
        ]
        rec.primary_grade_entry = (
            grades_by_profile.get(rec.profile_id, {}).get(session.primary_grade_item_id)
            if session.primary_grade_item_id else None
        )

        gkey = rec.group_name or 'Chưa phân nhóm'
        g = groups_map.setdefault(gkey, {
            'name': gkey,
            'is_grouped': bool(rec.group_name),
            'members': [],
            'present_count': 0,
            'absent_count': 0,
            'flagged_count': 0,
        })
        g['members'].append(rec)
        if rec.attendance_status in ('present', 'late'):
            g['present_count'] += 1
        else:
            g['absent_count'] += 1
        g['flagged_count'] += rec.flagged_events_count

    grouped_only = [g for g in groups_map.values() if g['is_grouped']]
    violations = list(
        LabExamViolation.objects.filter(lab_session=session)
        .select_related('profile__user', 'student_record')[:100]
    )

    response = render(request, 'lms/labs/lab_session_detail.html', {
        'classroom': classroom,
        'session': session,
        'records': records,
        'violations': violations,
        'assigned_items': assigned_items,
        'assigned_item_ids': assigned_item_id_set,
        'modules_with_items': list(modules_with_items.values()),
        'all_course_items': all_course_items,
        'groups': grouped_only,
        'stats': {
            'total': len(records),
            'present': present_count,
            'late': late_count,
            'absent': len(records) - present_count - late_count,
            'flagged_total': flagged_total,
            'evaluated': evaluated_count,
        },
        'sync_endpoint': request.build_absolute_uri(reverse('lms:api_csroom_session_sync', args=[session.id])),
    })
    return apply_no_store_headers(response)


@login_required
@require_GET
def lab_session_dashboard(request, code, session_id):
    """Real-time Practice Monitoring Dashboard for teachers (live apps, submissions, progress, alerts)."""
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền xem Dashboard theo dõi thực hành.')

    session = get_object_or_404(
        LabSession.objects.select_related('classroom', 'primary_grade_item')
        .prefetch_related('assigned_items__resource'),
        pk=session_id,
        classroom=classroom,
    )
    ensure_session_student_records(session, refresh_groups=False)
    initial_payload = build_lab_dashboard_payload(session)
    all_course_items = list(
        CourseItem.objects.filter(module__course=classroom.course)
        .select_related('module', 'resource')
        .order_by('module__order', 'order', 'id')
    )
    assigned_item_ids = set(session.assigned_items.values_list('id', flat=True))
    modules_with_items = OrderedDict()
    for it in all_course_items:
        mod = modules_with_items.setdefault(it.module_id, {
            'id': it.module_id,
            'title': it.module.title,
            'course_items': [],
        })
        mod['course_items'].append(it)

    resp = render(request, 'lms/labs/lab_session_dashboard.html', {
        'classroom': classroom,
        'session': session,
        'all_course_items': all_course_items,
        'assigned_item_ids': assigned_item_ids,
        'modules_with_items': list(modules_with_items.values()),
        'initial_json': json.dumps(initial_payload, ensure_ascii=False, cls=DjangoJSONEncoder),
        'data_url': reverse('lms:lab_session_dashboard_data', args=[classroom.code, session.id]),
        'can_delete_violations': bool(request.user.is_superuser),
    })
    return apply_no_store_headers(resp)



@login_required
@require_GET
def lab_session_dashboard_data(request, code, session_id):
    """Lightweight JSON polling endpoint for Live Practice Monitoring Dashboard."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền truy cập.'}, status=403)

    session = get_object_or_404(LabSession.objects.select_related('classroom'), pk=session_id, classroom=classroom)
    ensure_session_student_records(session, refresh_groups=False)
    payload = build_lab_dashboard_payload(session)
    return apply_no_store_headers(JsonResponse({'ok': True, **payload}))


@login_required
@require_POST
def lab_session_evaluate(request, code, session_id):
    """Unified POST handler for single-student, bulk-selected, and group-based lab evaluation."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền đánh giá.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    mode = (request.POST.get('mode') or 'bulk').strip()

    target_item = None
    target_item_id = (request.POST.get('target_item_id') or '').strip()
    if target_item_id.isdigit():
        target_item = CourseItem.objects.filter(pk=int(target_item_id), module__course=classroom.course).first()
    elif session.primary_grade_item_id and request.POST.get('apply_to_gradebook') == '1':
        target_item = session.primary_grade_item

    apply_to_gradebook = request.POST.get('apply_to_gradebook') == '1' and target_item is not None
    record_participation = request.POST.get('record_participation') == '1'
    skip_absent = request.POST.get('skip_absent') == '1'

    score_adj = parse_decimal_safe(request.POST.get('score_adjustment'), None)
    practice_score = parse_decimal_safe(request.POST.get('practice_score'), None)
    comment = request.POST.get('teacher_comment')
    if comment is not None:
        comment = comment.strip()

    if mode == 'single':
        rec_id = request.POST.get('record_id')
        qs = LabStudentRecord.objects.filter(lab_session=session, pk=rec_id).select_related('profile__user')
        # Also allow updating attendance_status or group_name inline on single evaluation
        rec_list = list(qs)
        if rec_list:
            new_att = (request.POST.get('attendance_status') or '').strip()
            valid_att = {c[0] for c in LabStudentRecord.ATTENDANCE_CHOICES}
            if new_att in valid_att:
                rec_list[0].attendance_status = new_att
            if 'group_name' in request.POST:
                rec_list[0].group_name = (request.POST.get('group_name') or '').strip()[:128]
    elif mode == 'group':
        gname = (request.POST.get('group_name') or '').strip()
        if not gname:
            messages.error(request, 'Vui lòng chọn tên nhóm cần chấm điểm.')
            return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)
        rec_list = list(
            LabStudentRecord.objects.filter(lab_session=session, group_name=gname)
            .select_related('profile__user')
        )
    else:
        raw_ids = [int(x) for x in request.POST.getlist('record_ids') if str(x).isdigit()]
        if not raw_ids:
            messages.warning(request, 'Vui lòng tick chọn ít nhất 1 học sinh để đánh giá hàng loạt.')
            return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)
        rec_list = list(
            LabStudentRecord.objects.filter(lab_session=session, pk__in=raw_ids)
            .select_related('profile__user')
        )

    if not rec_list:
        messages.warning(request, 'Không tìm thấy bản ghi học sinh phù hợp.')
        return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)

    res = apply_lab_evaluation_to_records(
        session,
        rec_list,
        teacher_profile=get_profile(request.user),
        score_adjustment=score_adj,
        practice_score=practice_score,
        teacher_comment=comment if (comment != '' or mode == 'single') else None,
        target_item=target_item,
        apply_to_gradebook=apply_to_gradebook,
        record_participation=record_participation,
        skip_absent=skip_absent,
    )

    msg = f'Đã cập nhật đánh giá cho {res["updated"]} học sinh'
    if res['gradebook_updated']:
        msg += f' và cộng/trừ điểm vào bài "{target_item.display_title}" ({res["gradebook_updated"]} cột sổ điểm)'
    if res['skipped_absent']:
        msg += f' (bỏ qua {res["skipped_absent"]} HS vắng mặt)'
    messages.success(request, msg + '.')
    next_url = (request.POST.get('next') or '').strip()
    if next_url.startswith('/lms/'):
        return redirect(next_url)
    return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)


@login_required
@require_POST
def lab_session_update_items(request, code, session_id):
    """Update multiple assigned lessons/resources/exercises & primary grade item for a LabSession."""
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền cập nhật học liệu buổi thực hành.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)

    raw_ids = [int(x) for x in request.POST.getlist('assigned_item_ids') if str(x).isdigit()]
    valid_items = list(
        CourseItem.objects.filter(module__course=classroom.course, pk__in=raw_ids)
        .order_by('module__order', 'order', 'id')
    )
    session.assigned_items.set(valid_items)

    prim_id = (request.POST.get('primary_grade_item_id') or '').strip()
    if prim_id.isdigit():
        prim = CourseItem.objects.filter(module__course=classroom.course, pk=int(prim_id)).first()
        session.primary_grade_item = prim
    elif prim_id == '' and valid_items:
        if session.primary_grade_item_id not in {it.id for it in valid_items}:
            session.primary_grade_item = valid_items[0]
    else:
        session.primary_grade_item = None

    if 'allowed_apps' in request.POST:
        session.allowed_apps = _parse_app_csv(request.POST.get('allowed_apps'), DEFAULT_ALLOWED_APPS)
    if 'flagged_apps' in request.POST:
        session.flagged_apps = _parse_app_csv(request.POST.get('flagged_apps'), DEFAULT_FLAGGED_APPS)

    session.save(update_fields=['primary_grade_item', 'allowed_apps', 'flagged_apps', 'updated_at'])
    messages.success(request, f'Đã cập nhật {len(valid_items)} học liệu / bài tập cho buổi thực hành "{session.title}".')
    next_url = (request.POST.get('next') or '').strip()
    if next_url.startswith('/lms/'):
        return redirect(next_url)
    return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)


@login_required
@require_POST
def lab_session_toggle_status(request, code, session_id):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền thao tác.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    now = timezone.now()
    if session.status == 'closed':
        session.status = 'active'
        session.closed_at = None
        messages.success(request, 'Đã mở lại buổi thực hành để tiếp tục đồng bộ từ CSRoom-Master.')
    else:
        session.status = 'closed'
        session.closed_at = now
        # Auto-close open student sessions at their last_seen_at
        for rec in LabStudentRecord.objects.filter(
            lab_session=session,
            attendance_status__in=['present', 'late'],
            explicit_logout_at__isnull=True,
        ):
            rec.explicit_logout_at = rec.last_seen_at or now
            rec.save(update_fields=['explicit_logout_at', 'updated_at'])
        messages.success(request, 'Đã kết thúc buổi thực hành và chốt thời gian ra của các máy đang mở.')
    session.save(update_fields=['status', 'closed_at', 'updated_at'])
    return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)


@login_required
@require_POST
def lab_session_sync_groups(request, code, session_id):
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền thao tác.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    ensure_session_student_records(session, refresh_groups=True)
    messages.success(request, 'Đã đồng bộ lại danh sách học sinh và phân nhóm thực hành từ lớp học.')
    return redirect('lms:lab_session_detail', code=classroom.code, session_id=session.id)


@login_required
@require_GET
def lab_session_export_xlsx(request, code, session_id):
    from openpyxl import Workbook

    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất báo cáo.')

    session = get_object_or_404(
        LabSession.objects.prefetch_related('assigned_items'),
        pk=session_id,
        classroom=classroom,
    )
    records = list(
        LabStudentRecord.objects.filter(lab_session=session)
        .select_related('profile__user', 'applied_to_item')
    )
    assigned_items = list(session.assigned_items.all().order_by('module__order', 'order', 'id'))
    grades_by_profile = {}
    if assigned_items:
        for ge in GradeEntry.objects.filter(classroom=classroom, course_item__in=assigned_items):
            grades_by_profile.setdefault(ge.profile_id, {})[ge.course_item_id] = ge

    wb = Workbook()
    ws = wb.active
    ws.title = 'ThucHanh_CSRoom'

    headers = [
        'STT', 'Username', 'Họ và tên', 'Nhóm', 'Điểm danh',
        'Tên máy', 'IP LAN', 'Giờ đăng nhập', 'Giờ ra / Cuối cùng',
        'Thời gian hoạt động (phút)', 'Ứng dụng đã dùng', 'Số cảnh báo',
    ] + [f'LMS: {it.display_title}' for it in assigned_items] + [
        'Cộng/Trừ điểm (+/-)', 'Điểm thực hành riêng', 'Bài LMS đã áp dụng', 'Nhận xét GV',
    ]
    ws.append([_safe_excel_cell(h) for h in headers])

    for idx, rec in enumerate(records, start=1):
        u = rec.profile.user
        full_name = f'{u.last_name} {u.first_name}'.strip() or u.username
        apps_str = ', '.join(f'{app} ({mins}p)' for app, _s, mins in rec.top_apps)
        login_s = timezone.localtime(rec.first_login_at).strftime('%H:%M:%S') if rec.first_login_at else ''
        out_dt = rec.explicit_logout_at or rec.last_seen_at
        out_s = timezone.localtime(out_dt).strftime('%H:%M:%S') if out_dt else ''
        item_scores = []
        for it in assigned_items:
            ge = grades_by_profile.get(rec.profile_id, {}).get(it.id)
            item_scores.append(str(ge.final_score) if (ge and ge.final_score is not None) else '')

        row = [
            idx, u.username, full_name, rec.group_name, rec.get_attendance_status_display(),
            rec.machine_name, rec.lan_ip, login_s, out_s,
            rec.active_minutes, apps_str, rec.flagged_events_count,
        ] + item_scores + [
            str(rec.score_adjustment),
            str(rec.practice_score) if rec.practice_score is not None else '',
            rec.applied_to_item.display_title if rec.applied_to_item_id else '',
            rec.teacher_comment,
        ]
        ws.append([_safe_excel_cell(c) for c in row])

    # Sheet 2: Detailed Exam / Lab Violations Audit Log
    violations = list(
        LabExamViolation.objects.filter(lab_session=session)
        .select_related('profile__user', 'student_record')[:500]
    )
    ws_v = wb.create_sheet(title='BienBan_ViPham')
    ws_v.append([
        'STT', 'Thời điểm', 'Username', 'Họ và tên', 'Tên máy', 'IP LAN',
        'Loại vi phạm', 'Mức độ', 'Ứng dụng', 'Tiêu đề cửa sổ', 'Chi tiết', 'Ảnh bằng chứng',
    ])
    for vidx, v in enumerate(violations, start=1):
        vu = v.profile.user
        vname = f'{vu.last_name} {vu.first_name}'.strip() or vu.username
        ws_v.append([_safe_excel_cell(x) for x in [
            vidx,
            timezone.localtime(v.occurred_at).strftime('%H:%M:%S %d/%m/%Y') if v.occurred_at else '',
            vu.username,
            vname,
            v.student_record.machine_name if v.student_record_id else '',
            v.student_record.lan_ip if v.student_record_id else '',
            v.get_violation_type_display(),
            v.get_severity_display(),
            v.app_name,
            v.window_title,
            v.detail,
            'Có ảnh' if v.evidence_image_b64 else 'Không',
        ]])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp['Content-Disposition'] = f'attachment; filename="CSRoom_Lab_{classroom.code}_{session.id}.xlsx"'
    return apply_no_store_headers(resp)



@login_required
@require_POST
def lab_session_delete(request, code, session_id):
    """Permanently delete a LabSession (exam or practice) and its student telemetry/violation records."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền xoá ca học hoặc kỳ thi này.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    title = session.title
    mode = session.session_mode
    sid = session.id
    session.delete()
    messages.success(
        request,
        f'Đã xoá {"kỳ thi" if mode == "exam" else "buổi thực hành"} #{sid}: "{title}".',
    )

    next_target = (request.POST.get('next') or '').strip()
    if next_target == 'global_exam':
        return redirect('lms:lab_exam_global_hub')
    if mode == 'exam':
        return redirect('lms:lab_exam_hub', code=classroom.code)
    return redirect('lms:lab_session_list', code=classroom.code)


@login_required
@require_POST
def lab_exam_violation_action(request, code, session_id):
    """Mark one or more LabExamViolation items as confirmed/dismissed/pending, or permanently delete them."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền duyệt hoặc xoá vi phạm.'}, status=403)

    session = get_object_or_404(LabSession.objects.select_related('classroom'), pk=session_id, classroom=classroom)
    data = {}
    if request.content_type and 'application/json' in request.content_type:
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            data = {}
    else:
        data = request.POST

    action = str(data.get('action') or '').strip().lower()
    if action not in ('confirm', 'dismiss', 'pending', 'delete'):
        return JsonResponse({'ok': False, 'error': 'Hành động không hợp lệ.'}, status=400)
    if action == 'delete' and not request.user.is_superuser:
        return JsonResponse(
            {'ok': False, 'error': 'Chỉ tài khoản Super Admin mới có quyền xoá minh chứng vi phạm.'},
            status=403,
        )

    raw_ids = data.get('violation_ids')
    if isinstance(raw_ids, list):
        ids = [int(x) for x in raw_ids if str(x).isdigit()]
    elif isinstance(raw_ids, str):
        ids = [int(x.strip()) for x in raw_ids.split(',') if x.strip().isdigit()]
    else:
        single = str(data.get('violation_id') or '').strip()
        ids = [int(single)] if single.isdigit() else []

    if not ids:
        return JsonResponse({'ok': False, 'error': 'Chưa chọn biên bản vi phạm nào.'}, status=400)

    qs = LabExamViolation.objects.filter(lab_session=session, pk__in=ids)
    if action == 'delete':
        affected, _ = qs.delete()
    else:
        status_map = {'confirm': 'confirmed', 'dismiss': 'dismissed', 'pending': 'pending'}
        affected = qs.update(review_status=status_map[action])

    payload = build_lab_dashboard_payload(session)
    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'action': action,
        'affected': affected,
        'payload': payload,
    }))


# ---------------------------------------------------------------------------
# CSRoom-Master Teacher-Only Sync APIs (/lms/api/csroom/...)
# ---------------------------------------------------------------------------

def _resolve_user_full_name(user):
    """Return (display_name, has_real_full_name) consistent with CSOJ LMS views."""
    name = (user.get_full_name() or '').strip()
    if not name:
        prof = getattr(user, 'profile', None)
        if prof is not None:
            name = (getattr(prof, 'username_display_override', '') or '').strip()
    if name and name.lower() != (user.username or '').lower():
        return name, True
    return name or user.username, False


@csrf_exempt
@require_POST
def api_csroom_auth_token(request):
    """Issue a signed Teacher Sync Bearer Token strictly to verified LMS teachers."""
    data, err = _read_json_body(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)

    username = str(data.get('username') or '').strip()
    password = str(data.get('password') or '')
    if not username or not password:
        return JsonResponse({'ok': False, 'error': 'Vui lòng nhập tài khoản và mật khẩu.'}, status=400)

    user = authenticate(request, username=username, password=password)
    if user is None or not user.is_active:
        return JsonResponse({'ok': False, 'error': 'Sai tài khoản hoặc mật khẩu CSOJ.'}, status=401)

    if not is_lms_teacher(user):
        return JsonResponse({
            'ok': False,
            'error': 'Chỉ tài khoản Giáo viên LMS mới có quyền đồng bộ dữ liệu CSRoom-Master.',
        }, status=403)

    token = issue_csroom_teacher_token(user)
    profile = get_profile(user)
    classrooms = []
    if user.is_superuser:
        cls_qs = Classroom.objects.filter(is_archived=False).order_by('-created_at')[:50]
    elif profile:
        cls_qs = Classroom.objects.filter(
            is_archived=False
        ).filter(
            Q(created_by=profile) | Q(enrollments__profile=profile, enrollments__role__in=['teacher', 'ta'], enrollments__status='active')
        ).distinct().order_by('-created_at')[:50]
    else:
        cls_qs = Classroom.objects.none()

    for c in cls_qs:
        classrooms.append({'id': c.id, 'code': c.code, 'name': c.name})

    full_name, _ = _resolve_user_full_name(user)
    resp = JsonResponse({
        'ok': True,
        'username': user.username,
        'full_name': full_name,
        'role': 'admin' if user.is_superuser else 'teacher',
        'token': token,
        'classrooms': classrooms,
    })
    return apply_no_store_headers(resp)



@csrf_exempt
@require_POST
def api_csroom_auth_refresh(request):
    """Safely rotate a still-valid Teacher Sync Token after re-verifying active status & teacher RBAC in DB."""
    user = resolve_csroom_api_teacher(request)
    if not user:
        return apply_no_store_headers(JsonResponse({
            'ok': False,
            'error': 'Phiên xác thực giáo viên đã hết hạn hoặc không hợp lệ. Vui lòng đăng nhập lại.',
        }, status=401))

    new_token = issue_csroom_teacher_token(user)
    if not new_token:
        return apply_no_store_headers(JsonResponse({
            'ok': False,
            'error': 'Tài khoản không còn quyền Giáo viên LMS.',
        }, status=403))

    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'username': user.username,
        'role': 'admin' if user.is_superuser else 'teacher',
        'token': new_token,
    }))


@csrf_exempt
@require_POST
def api_csroom_student_verify(request):
    """Verify a student's CSOJ credentials for CSRoom Student check-in and log persistent LabMachineLoginLog.

    Security: NEVER issues a Teacher Sync Token and grants ZERO write access to LMS APIs;
    only returns verified identity + a minimal signed logout_token bound solely to closing this login log.
    """
    data, err = _read_json_body(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)

    username = str(data.get('username') or '').strip()
    password = str(data.get('password') or '')
    if not username or not password:
        return JsonResponse({'ok': False, 'error': 'Vui lòng nhập tài khoản và mật khẩu CSOJ.'}, status=400)

    user = authenticate(request, username=username, password=password)
    if user is None or not user.is_active:
        return JsonResponse({'ok': False, 'error': 'Sai tài khoản hoặc mật khẩu CSOJ.'}, status=401)

    full_name, has_full_name = _resolve_user_full_name(user)

    # Allow a student whose CSOJ profile has no full name yet to complete it once on check-in
    supplied_name = str(data.get('full_name') or '').strip()
    if not has_full_name and 2 <= len(supplied_name) <= 120 and supplied_name.lower() != user.username.lower():
        user.first_name = supplied_name[:150]
        user.save(update_fields=['first_name'])
        full_name = user.first_name
        has_full_name = True

    if data.get('update_name_only'):
        return apply_no_store_headers(JsonResponse({
            'ok': True,
            'username': user.username,
            'full_name': full_name,
            'has_full_name': has_full_name,
            'verified': True,
        }))

    log_obj, logout_token = record_student_machine_login(
        user,
        room_name=data.get('room_name') or 'LAB-01',
        machine_id=data.get('machine_id') or '',
        machine_name=data.get('machine_name') or '',
        lan_ip=data.get('lan_ip') or '',
        os_name=data.get('os_name') or '',
        class_code=data.get('class_code') or data.get('class_id') or '',
    )

    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'username': user.username,
        'full_name': full_name,
        'has_full_name': has_full_name,
        'verified': True,
        'login_log_id': log_obj.id if log_obj else None,
        'logout_token': logout_token or '',
        'room_name': log_obj.room_name if log_obj else '',
        'classroom_code': log_obj.classroom.code if (log_obj and log_obj.classroom_id) else '',
        'session_id': log_obj.lab_session_id if log_obj else None,
    }))


@csrf_exempt
@require_POST
def api_csroom_student_logout(request):
    """Close a student's LabMachineLoginLog using the signed logout_token issued at login (or teacher token)."""
    data, err = _read_json_body(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)

    log_obj = None
    logout_token = str(data.get('logout_token') or '').strip()
    if logout_token:
        log_id, user_id = verify_student_logout_token(logout_token)
        if not log_id or not user_id:
            return JsonResponse({'ok': False, 'error': 'Token đăng xuất không hợp lệ hoặc đã hết hạn.'}, status=401)
        log_obj = LabMachineLoginLog.objects.filter(pk=log_id, profile__user_id=user_id).select_related('lab_session').first()
    else:
        teacher = resolve_csroom_api_teacher(request)
        if not teacher:
            return JsonResponse({'ok': False, 'error': 'Thiếu logout_token hợp lệ.'}, status=401)
        raw_id = data.get('login_log_id')
        if str(raw_id or '').isdigit():
            log_obj = LabMachineLoginLog.objects.filter(pk=int(raw_id)).select_related('lab_session', 'classroom').first()
            if log_obj and log_obj.classroom_id and not is_class_staff(teacher, log_obj.classroom):
                return JsonResponse({'ok': False, 'error': 'Không có quyền đóng phiên của lớp khác.'}, status=403)

    if log_obj is None:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy phiên đăng nhập cần đóng.'}, status=404)

    now = timezone.now()
    close_student_machine_login(log_obj, closed_at=now)
    if log_obj.lab_session_id:
        LabStudentRecord.objects.filter(
            lab_session_id=log_obj.lab_session_id,
            profile_id=log_obj.profile_id,
            explicit_logout_at__isnull=True,
        ).update(explicit_logout_at=now, updated_at=now)

    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'login_log_id': log_obj.id,
        'logout_at': log_obj.logout_at.isoformat() if log_obj.logout_at else '',
        'duration_seconds': log_obj.duration_seconds,
    }))


@csrf_exempt
@require_GET
def api_csroom_teacher_catalog(request):
    """Return ONLY classrooms, student rosters, open items & active sessions owned by or authorized for this teacher.

    Used by CSRoom Master V1.0 dropdowns so teachers never type class codes or LMS URLs manually.
    Strictly enforces teacher RBAC (zero cross-teacher data exposure).
    """
    user = resolve_csroom_api_teacher(request)
    if not user:
        return JsonResponse({'ok': False, 'error': 'Yêu cầu Teacher Bearer token hợp lệ.'}, status=401)

    profile = get_profile(user)
    cls_qs = Classroom.objects.filter(is_archived=False).select_related('course')
    if not user.is_superuser:
        if not profile:
            return apply_no_store_headers(JsonResponse({'ok': True, 'classrooms': []}))
        cls_qs = cls_qs.filter(
            Q(created_by=profile)
            | Q(enrollments__profile=profile, enrollments__role__in=['teacher', 'ta'], enrollments__status='active')
        ).distinct()

    now = timezone.now()
    classrooms_out = []
    for cls in cls_qs.order_by('-created_at', 'name')[:50]:
        enrs = ClassEnrollment.objects.filter(
            classroom=cls, role='student', status='active',
        ).select_related('profile__user').order_by('profile__user__last_name', 'profile__user__first_name', 'profile__user__username')
        students = [
            {
                'profile_id': e.profile_id,
                'username': e.profile.user.username,
                'full_name': f'{e.profile.user.last_name} {e.profile.user.first_name}'.strip() or e.profile.user.username,
            }
            for e in enrs
        ]

        items_qs = CourseItem.objects.filter(
            module__course=cls.course,
            module__is_visible=True,
            is_visible=True,
        ).select_related('module', 'resource').order_by('module__order', 'order', 'id')

        open_items = []
        for it in items_qs[:120]:
            is_open_now = True
            if it.open_at and it.open_at > now:
                is_open_now = False
            if it.due_at and it.due_at < now:
                is_open_now = False
            hcode = it.resource.handler_code if it.resource_id else ''
            cat_key, cat_label = _classify_item_category(hcode)
            open_items.append({
                'id': it.id,
                'title': it.display_title,
                'module_title': it.module.title,
                'handler_code': hcode,
                'category': cat_key,
                'category_label': cat_label,
                'is_open_now': is_open_now,
                'play_url': request.build_absolute_uri(reverse('lms:course_item_play', args=[it.id])),
            })

        active_sessions = [
            {
                'id': s.id,
                'title': s.title,
                'room_name': s.room_name,
                'session_mode': s.session_mode,
                'exam_type': s.exam_type,
                'isolation_mode': s.isolation_mode,
                'duration_minutes': s.duration_minutes,
            }
            for s in LabSession.objects.filter(classroom=cls, status__in=['draft', 'active']).order_by('-id')[:15]
        ]

        classrooms_out.append({
            'code': cls.code,
            'name': cls.name,
            'academic_year': cls.academic_year,
            'semester': cls.semester,
            'is_owner': bool(profile and cls.created_by_id == profile.id),
            'student_count': len(students),
            'students': students,
            'open_items': open_items,
            'active_sessions': active_sessions,
        })

    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'teacher': user.username,
        'count': len(classrooms_out),
        'classrooms': classrooms_out,
    }))


@csrf_exempt
@require_GET
def api_csroom_sessions(request):
    """List active/draft LabSessions manageable by the authenticated teacher, with rosters & assigned items."""
    user = resolve_csroom_api_teacher(request)
    if not user:
        return JsonResponse({'ok': False, 'error': 'Yêu cầu Teacher Bearer token hợp lệ.'}, status=401)

    profile = get_profile(user)
    cls_code = (request.GET.get('classroom_code') or '').strip()
    include_history = (request.GET.get('include_history') == '1') or (request.GET.get('include_closed') == '1')

    qs = LabSession.objects.select_related('classroom', 'primary_grade_item').prefetch_related('assigned_items__resource')
    if not include_history:
        qs = qs.filter(status__in=['draft', 'active'])
    if cls_code:
        qs = qs.filter(classroom__code=cls_code)

    if not user.is_superuser:
        if not profile:
            return JsonResponse({'ok': True, 'sessions': []})
        qs = qs.filter(
            Q(classroom__created_by=profile)
            | Q(classroom__enrollments__profile=profile, classroom__enrollments__role__in=['teacher', 'ta'], classroom__enrollments__status='active')
        ).distinct()

    out = []
    for s in qs.order_by('-session_date', '-id')[:40]:
        enrs = ClassEnrollment.objects.filter(
            classroom=s.classroom, role='student', status='active'
        ).select_related('profile__user')
        rec_groups = dict(
            LabStudentRecord.objects.filter(lab_session=s).values_list('profile_id', 'group_name')
        )
        students = [
            {
                'profile_id': e.profile_id,
                'username': e.profile.user.username,
                'full_name': f'{e.profile.user.last_name} {e.profile.user.first_name}'.strip() or e.profile.user.username,
                'group_name': rec_groups.get(e.profile_id, ''),
            }
            for e in enrs
        ]
        items = [
            {
                'id': it.id,
                'title': it.display_title,
                'handler_code': it.resource.handler_code if it.resource_id else '',
                'play_url': request.build_absolute_uri(reverse('lms:course_item_play', args=[it.id])),
            }
            for it in s.assigned_items.all()
        ]
        from datetime import timedelta
        now_dt = timezone.now()
        started_dt = s.started_at or s.created_at or now_dt
        ends_dt = started_dt + timedelta(minutes=int(s.duration_minutes or 45))
        is_expired = (s.status == 'closed') or (s.status == 'active' and now_dt > ends_dt)
        if not include_history and is_expired:
            continue
        rem_sec = max(0, int((ends_dt - now_dt).total_seconds())) if (s.status == 'active' and now_dt <= ends_dt) else 0
        out.append({
            'id': s.id,
            'title': s.title,
            'room_name': s.room_name,
            'session_date': s.session_date.isoformat(),
            'status': s.status,
            'is_past': is_expired,
            'session_mode': s.session_mode,
            'exam_type': s.exam_type,
            'exam_type_label': s.get_exam_type_display(),
            'isolation_mode': s.isolation_mode if s.isolation_mode != 'none' else 'open_monitored',
            'duration_minutes': s.duration_minutes,
            'started_at_iso': started_dt.isoformat(),
            'ends_at_iso': ends_dt.isoformat(),
            'remaining_seconds': rem_sec,
            'monitor_interval_sec': s.monitor_interval_sec,
            'sync_interval_sec': s.sync_interval_sec,
            'enforce_app_blocking': bool(s.enforce_app_blocking),
            'block_clipboard': s.block_clipboard,
            'auto_snapshot_on_violation': s.auto_snapshot_on_violation,
            'snapshot_max_width': int(s.snapshot_max_width or 1280),
            'classroom_code': s.classroom.code,
            'classroom_name': s.classroom.name,
            'dashboard_url': request.build_absolute_uri(reverse('lms:lab_session_dashboard', args=[s.classroom.code, s.id])),
            'allowed_apps': s.allowed_apps,
            'flagged_apps': s.flagged_apps,
            'students': students,
            'assigned_items': items,
        })

    return apply_no_store_headers(JsonResponse({'ok': True, 'count': len(out), 'sessions': out}))


@csrf_exempt
@require_POST
def api_csroom_session_sync(request, session_id):
    """Receive batched (optionally gzip-compressed) student lab telemetry ONLY from classroom teacher."""
    user = resolve_csroom_api_teacher(request)
    if not user:
        return JsonResponse({'ok': False, 'error': 'Yêu cầu Teacher Bearer token hợp lệ.'}, status=401)

    session = get_object_or_404(LabSession.objects.select_related('classroom'), pk=session_id)
    if not is_class_staff(user, session.classroom):
        return JsonResponse({
            'ok': False,
            'error': 'Bạn không phải giáo viên phụ trách lớp học này — từ chối đồng bộ.',
        }, status=403)

    data, err = _read_json_body(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)

    records_payload = data.get('records')
    if not isinstance(records_payload, list):
        return JsonResponse({'ok': False, 'error': 'Trường records phải là mảng JSON.'}, status=400)

    result = sync_lab_telemetry_batch(
        session,
        teacher_profile=get_profile(user),
        records_payload=records_payload,
        sync_seq=data.get('sync_seq') or 0,
    )
    return apply_no_store_headers(JsonResponse({'ok': True, 'session_id': session.id, **result}))


@csrf_exempt
@require_POST
def api_csroom_session_close(request, session_id):
    """Close an active LabSession from CSRoom-Master (teacher-only)."""
    user = resolve_csroom_api_teacher(request)
    if not user:
        return JsonResponse({'ok': False, 'error': 'Yêu cầu Teacher Bearer token hợp lệ.'}, status=401)

    session = get_object_or_404(LabSession.objects.select_related('classroom'), pk=session_id)
    if not is_class_staff(user, session.classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền đóng buổi học của lớp này.'}, status=403)

    now = timezone.now()
    session.status = 'closed'
    session.closed_at = now
    session.save(update_fields=['status', 'closed_at', 'updated_at'])

    closed_records = 0
    for rec in LabStudentRecord.objects.filter(
        lab_session=session,
        attendance_status__in=['present', 'late'],
        explicit_logout_at__isnull=True,
    ):
        rec.explicit_logout_at = rec.last_seen_at or now
        rec.save(update_fields=['explicit_logout_at', 'updated_at'])
        closed_records += 1

    for open_log in LabMachineLoginLog.objects.filter(lab_session=session, logout_at__isnull=True):
        close_student_machine_login(open_log, closed_at=now)

    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'session_id': session.id,
        'status': session.status,
        'closed_records': closed_records,
    }))


@csrf_exempt
@require_POST
def api_csroom_session_policy(request, session_id):
    """Update real-time monitoring/sync intervals & hard-block policy from CSRoom Master (teacher-only)."""
    user = resolve_csroom_api_teacher(request)
    if not user:
        return JsonResponse({'ok': False, 'error': 'Yêu cầu Teacher Bearer token hợp lệ.'}, status=401)

    session = get_object_or_404(LabSession.objects.select_related('classroom'), pk=session_id)
    if not is_class_staff(user, session.classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền cập nhật chính sách ca học này.'}, status=403)

    data, err = _read_json_body(request)
    if err:
        return JsonResponse({'ok': False, 'error': err}, status=400)

    updated_fields = ['updated_at']
    if 'monitor_interval_sec' in data:
        try:
            session.monitor_interval_sec = max(2, min(int(data['monitor_interval_sec']), 60))
            updated_fields.append('monitor_interval_sec')
        except (TypeError, ValueError):
            pass
    if 'sync_interval_sec' in data:
        try:
            session.sync_interval_sec = max(5, min(int(data['sync_interval_sec']), 120))
            updated_fields.append('sync_interval_sec')
        except (TypeError, ValueError):
            pass
    if 'enforce_app_blocking' in data:
        session.enforce_app_blocking = bool(data['enforce_app_blocking'])
        updated_fields.append('enforce_app_blocking')
    if 'isolation_mode' in data:
        im = str(data['isolation_mode'] or '').strip()
        if im in ('none', 'open_monitored', 'allow_ai_block_lan', 'block_ai_lan', 'strict_csoj_only'):
            session.isolation_mode = im
            updated_fields.append('isolation_mode')
    if 'flagged_apps' in data and isinstance(data['flagged_apps'], list):
        session.flagged_apps = [str(x).strip().lower()[:64] for x in data['flagged_apps'][:80] if str(x).strip()]
        updated_fields.append('flagged_apps')
    if 'snapshot_max_width' in data:
        try:
            sw = int(data['snapshot_max_width'])
            if sw in (800, 1280, 1600, 1920):
                session.snapshot_max_width = sw
                updated_fields.append('snapshot_max_width')
        except (TypeError, ValueError):
            pass
    if 'extend_minutes' in data:
        try:
            delta = max(1, min(int(data['extend_minutes']), 60))
            session.duration_minutes = min(240, int(session.duration_minutes or 45) + delta)
            updated_fields.append('duration_minutes')
        except (TypeError, ValueError):
            pass

    session.save(update_fields=updated_fields)
    from datetime import timedelta
    started_dt = session.started_at or session.created_at or timezone.now()
    ends_dt = started_dt + timedelta(minutes=int(session.duration_minutes or 45))
    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'session_id': session.id,
        'isolation_mode': session.isolation_mode,
        'monitor_interval_sec': session.monitor_interval_sec,
        'sync_interval_sec': session.sync_interval_sec,
        'enforce_app_blocking': bool(session.enforce_app_blocking),
        'snapshot_max_width': int(session.snapshot_max_width or 1280),
        'duration_minutes': session.duration_minutes,
        'ends_at_iso': ends_dt.isoformat(),
        'flagged_apps': session.flagged_apps,
    }))


# ---------------------------------------------------------------------------
# Phase 24: Cross-Session Computer-Lab Logbook & Practice History (Teacher + Student)
# ---------------------------------------------------------------------------

def _get_teacher_authorized_classroom_ids(user):
    if user.is_superuser:
        return list(Classroom.objects.values_list('id', flat=True))
    profile = get_profile(user)
    if not profile:
        return []
    return list(
        Classroom.objects.filter(
            Q(created_by=profile)
            | Q(enrollments__profile=profile, enrollments__role__in=['teacher', 'ta'], enrollments__status='active')
        ).distinct().values_list('id', flat=True)
    )


def _build_lab_history_querysets(request, *, classroom=None):
    """Build RBAC-scoped filtered querysets for practice records, machine login logs & exam violations."""
    if classroom is not None:
        if not is_class_staff(request.user, classroom):
            raise PermissionDenied('Chỉ giáo viên / trợ giảng của lớp mới có quyền xem nhật ký phòng máy.')
        allowed_cls_ids = [classroom.id]
        is_global_admin = False
    else:
        if not is_lms_teacher(request.user):
            raise PermissionDenied('Chỉ giáo viên / quản trị LMS mới có quyền xem sổ nhật ký phòng máy.')
        allowed_cls_ids = _get_teacher_authorized_classroom_ids(request.user)
        is_global_admin = bool(request.user.is_superuser)

    date_from = (request.GET.get('date_from') or '').strip()
    date_to = (request.GET.get('date_to') or '').strip()
    room_q = (request.GET.get('room') or '').strip()
    machine_q = (request.GET.get('machine') or '').strip()
    student_q = (request.GET.get('student') or '').strip()
    cls_code_q = (request.GET.get('classroom_code') or '').strip()
    mode_q = (request.GET.get('mode') or '').strip()
    only_flagged = request.GET.get('flagged') == '1'

    rec_qs = LabStudentRecord.objects.select_related(
        'lab_session__classroom', 'profile__user', 'applied_to_item'
    ).prefetch_related('lab_session__assigned_items').filter(
        lab_session__classroom_id__in=allowed_cls_ids
    ).exclude(attendance_status='absent')

    viol_qs = LabExamViolation.objects.select_related(
        'lab_session__classroom', 'profile__user', 'student_record'
    ).filter(lab_session__classroom_id__in=allowed_cls_ids)

    log_qs = LabMachineLoginLog.objects.select_related(
        'profile__user', 'classroom', 'lab_session'
    )
    if not is_global_admin:
        # Strict RBAC: teacher sees logs for their authorized classrooms OR students enrolled in their classrooms
        enrolled_student_ids = list(
            ClassEnrollment.objects.filter(
                classroom_id__in=allowed_cls_ids,
                role='student',
                status='active',
            ).values_list('profile_id', flat=True).distinct()
        )
        if classroom is not None:
            log_qs = log_qs.filter(
                Q(classroom_id=classroom.id)
                | Q(lab_session__classroom_id=classroom.id)
                | Q(classroom__isnull=True, profile_id__in=enrolled_student_ids)
            )
        else:
            log_qs = log_qs.filter(
                Q(classroom_id__in=allowed_cls_ids)
                | Q(lab_session__classroom_id__in=allowed_cls_ids)
                | Q(classroom__isnull=True, profile_id__in=enrolled_student_ids)
            )

    if cls_code_q and classroom is None:
        rec_qs = rec_qs.filter(lab_session__classroom__code=cls_code_q)
        viol_qs = viol_qs.filter(lab_session__classroom__code=cls_code_q)
        log_qs = log_qs.filter(Q(classroom__code=cls_code_q) | Q(lab_session__classroom__code=cls_code_q))

    if date_from:
        rec_qs = rec_qs.filter(lab_session__session_date__gte=date_from)
        viol_qs = viol_qs.filter(occurred_at__date__gte=date_from)
        log_qs = log_qs.filter(login_at__date__gte=date_from)
    if date_to:
        rec_qs = rec_qs.filter(lab_session__session_date__lte=date_to)
        viol_qs = viol_qs.filter(occurred_at__date__lte=date_to)
        log_qs = log_qs.filter(login_at__date__lte=date_to)
    if room_q:
        rec_qs = rec_qs.filter(lab_session__room_name__icontains=room_q)
        viol_qs = viol_qs.filter(lab_session__room_name__icontains=room_q)
        log_qs = log_qs.filter(room_name__icontains=room_q)
    if machine_q:
        rec_qs = rec_qs.filter(Q(machine_name__icontains=machine_q) | Q(lan_ip__icontains=machine_q))
        viol_qs = viol_qs.filter(Q(student_record__machine_name__icontains=machine_q) | Q(student_record__lan_ip__icontains=machine_q))
        log_qs = log_qs.filter(Q(machine_name__icontains=machine_q) | Q(lan_ip__icontains=machine_q))
    if student_q:
        sq = (
            Q(profile__user__username__icontains=student_q)
            | Q(profile__user__first_name__icontains=student_q)
            | Q(profile__user__last_name__icontains=student_q)
        )
        rec_qs = rec_qs.filter(sq)
        viol_qs = viol_qs.filter(sq)
        log_qs = log_qs.filter(sq)
    if mode_q in ('practice', 'exam'):
        rec_qs = rec_qs.filter(lab_session__session_mode=mode_q)
        viol_qs = viol_qs.filter(lab_session__session_mode=mode_q)
    if only_flagged:
        rec_qs = rec_qs.filter(flagged_events_count__gt=0)

    filters = {
        'date_from': date_from,
        'date_to': date_to,
        'room': room_q,
        'machine': machine_q,
        'student': student_q,
        'classroom_code': cls_code_q,
        'mode': mode_q,
        'flagged': '1' if only_flagged else '',
        'tab': (request.GET.get('tab') or 'practice').strip(),
    }
    return rec_qs.order_by('-lab_session__session_date', '-first_login_at', '-id'), log_qs.order_by('-login_at', '-id'), viol_qs.order_by('-occurred_at', '-id'), allowed_cls_ids, filters


def _render_lab_history(request, *, classroom=None):
    rec_qs, log_qs, viol_qs, allowed_cls_ids, filters = _build_lab_history_querysets(request, classroom=classroom)
    practice_records = list(rec_qs[:250])
    login_logs = list(log_qs[:300])
    violations = list(viol_qs[:200])

    rooms = sorted({
        r for r in (
            list(LabMachineLoginLog.objects.filter(
                Q(classroom_id__in=allowed_cls_ids) | Q(classroom__isnull=True)
            ).values_list('room_name', flat=True).distinct()[:50])
            + list(LabSession.objects.filter(classroom_id__in=allowed_cls_ids).values_list('room_name', flat=True).distinct()[:50])
        ) if r
    })
    teacher_classrooms = list(Classroom.objects.filter(id__in=allowed_cls_ids).order_by('-created_at', 'name')[:60])

    export_url = (
        reverse('lms:lab_history_classroom_export_xlsx', args=[classroom.code])
        if classroom is not None
        else reverse('lms:lab_history_global_export_xlsx')
    )
    qs_str = request.META.get('QUERY_STRING') or ''
    if qs_str:
        export_url = f'{export_url}?{qs_str}'

    resp = render(request, 'lms/labs/lab_history.html', {
        'classroom': classroom,
        'teacher_classrooms': teacher_classrooms,
        'rooms': rooms,
        'filters': filters,
        'practice_records': practice_records,
        'login_logs': login_logs,
        'violations': violations,
        'export_url': export_url,
        'summary': {
            'practice_count': rec_qs.count(),
            'login_count': log_qs.count(),
            'violation_count': viol_qs.count(),
            'active_now_count': log_qs.filter(logout_at__isnull=True).count(),
        },
    })
    return apply_no_store_headers(resp)



@login_required
@require_GET
def lab_history_global(request):
    return _render_lab_history(request, classroom=None)


@login_required
@require_GET
def lab_history_classroom(request, code):
    classroom = get_object_or_404(Classroom, code=code)
    return _render_lab_history(request, classroom=classroom)


def _export_lab_history_xlsx(request, *, classroom=None):
    from openpyxl import Workbook

    rec_qs, log_qs, viol_qs, _allowed, _filters = _build_lab_history_querysets(request, classroom=classroom)
    wb = Workbook()

    # Sheet 1: Practice & Exam History
    ws1 = wb.active
    ws1.title = 'LichSu_ThucHanh'
    ws1.append([
        'STT', 'Ngày', 'Lớp', 'Phòng máy', 'Chế độ', 'Nội dung buổi học',
        'Username', 'Họ và tên', 'Tên máy', 'IP LAN',
        'Giờ vào', 'Giờ ra', 'Hoạt động (phút)', 'Phần mềm đã dùng',
        'Số vi phạm', 'Cô lập thi', 'Cộng/Trừ (+/-)', 'Điểm TH riêng', 'Nhận xét GV',
    ])
    for idx, r in enumerate(rec_qs[:1000], start=1):
        u = r.profile.user
        fname = f'{u.last_name} {u.first_name}'.strip() or u.username
        apps = ', '.join(f'{a} ({m}p)' for a, _s, m in r.top_apps)
        in_s = timezone.localtime(r.first_login_at).strftime('%H:%M:%S') if r.first_login_at else ''
        out_dt = r.explicit_logout_at or r.last_seen_at
        out_s = timezone.localtime(out_dt).strftime('%H:%M:%S') if out_dt else ''
        ws1.append([_safe_excel_cell(x) for x in [
            idx, r.lab_session.session_date.isoformat(), r.lab_session.classroom.code,
            r.lab_session.room_name, r.lab_session.get_session_mode_display(),
            r.lab_session.title, u.username, fname, r.machine_name, r.lan_ip,
            in_s, out_s, r.active_minutes, apps, r.flagged_events_count,
            'Có' if r.exam_isolated else 'Không', str(r.score_adjustment),
            str(r.practice_score) if r.practice_score is not None else '', r.teacher_comment,
        ]])

    # Sheet 2: Machine Login Sessions Audit Log
    ws2 = wb.create_sheet(title='Phien_DangNhap_May')
    ws2.append([
        'STT', 'Giờ đăng nhập', 'Giờ đăng xuất', 'Thời lượng (phút)',
        'Phòng máy', 'Tên máy', 'IP LAN', 'Hệ điều hành',
        'Username', 'Họ và tên', 'Lớp', 'Buổi gắn kèm', 'Nguồn ghi nhận',
    ])
    for idx, lg in enumerate(log_qs[:1500], start=1):
        u = lg.profile.user
        fname = f'{u.last_name} {u.first_name}'.strip() or u.username
        ws2.append([_safe_excel_cell(x) for x in [
            idx,
            timezone.localtime(lg.login_at).strftime('%H:%M:%S %d/%m/%Y') if lg.login_at else '',
            timezone.localtime(lg.logout_at).strftime('%H:%M:%S %d/%m/%Y') if lg.logout_at else 'Đang mở / Chưa thoát',
            lg.duration_minutes if lg.duration_minutes is not None else '',
            lg.room_name, lg.machine_name, lg.lan_ip, lg.os_name,
            u.username, fname,
            lg.classroom.code if lg.classroom_id else '',
            lg.lab_session.title if lg.lab_session_id else '',
            lg.get_auth_source_display(),
        ]])

    # Sheet 3: Violations Log
    ws3 = wb.create_sheet(title='Loi_ViPham')
    ws3.append([
        'STT', 'Thời điểm', 'Lớp', 'Phòng máy', 'Buổi học / Ca thi',
        'Username', 'Họ và tên', 'Tên máy', 'Loại vi phạm', 'Mức độ',
        'Ứng dụng', 'Tiêu đề cửa sổ', 'Chi tiết',
    ])
    for idx, v in enumerate(viol_qs[:1000], start=1):
        u = v.profile.user
        fname = f'{u.last_name} {u.first_name}'.strip() or u.username
        ws3.append([_safe_excel_cell(x) for x in [
            idx,
            timezone.localtime(v.occurred_at).strftime('%H:%M:%S %d/%m/%Y') if v.occurred_at else '',
            v.lab_session.classroom.code, v.lab_session.room_name, v.lab_session.title,
            u.username, fname,
            v.student_record.machine_name if v.student_record_id else '',
            v.get_violation_type_display(), v.get_severity_display(),
            v.app_name, v.window_title, v.detail,
        ]])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    suffix = classroom.code if classroom is not None else 'AllRooms'
    resp = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp['Content-Disposition'] = f'attachment; filename="CSRoom_NhatKy_PhongMay_{suffix}.xlsx"'
    return apply_no_store_headers(resp)



@login_required
@require_GET
def lab_history_global_export_xlsx(request):
    return _export_lab_history_xlsx(request, classroom=None)


@login_required
@require_GET
def lab_history_classroom_export_xlsx(request, code):
    classroom = get_object_or_404(Classroom, code=code)
    return _export_lab_history_xlsx(request, classroom=classroom)


@login_required
@require_GET
def student_lab_history(request):
    """Self-service practice & lab-login history for the currently logged-in student (strictly own records)."""
    profile = get_profile(request.user)
    if profile is None:
        raise PermissionDenied('Không tìm thấy hồ sơ người dùng.')

    records = list(
        LabStudentRecord.objects.filter(profile=profile)
        .exclude(attendance_status='absent')
        .select_related('lab_session__classroom', 'applied_to_item')
        .prefetch_related('lab_session__assigned_items')
        .order_by('-lab_session__session_date', '-first_login_at', '-id')[:120]
    )
    login_logs = list(
        LabMachineLoginLog.objects.filter(profile=profile)
        .select_related('classroom', 'lab_session')
        .order_by('-login_at', '-id')[:120]
    )
    violations = list(
        LabExamViolation.objects.filter(profile=profile)
        .select_related('lab_session__classroom')
        .order_by('-occurred_at', '-id')[:50]
    )
    total_minutes = round(sum(r.active_seconds for r in records) / 60.0, 1)

    resp = render(request, 'lms/labs/student_lab_history.html', {
        'records': records,
        'login_logs': login_logs,
        'violations': violations,
        'stats': {
            'session_count': len(records),
            'login_count': len(login_logs),
            'total_minutes': total_minutes,
            'violation_count': len(violations),
        },
    })
    return apply_no_store_headers(resp)


# ---------------------------------------------------------------------------
# Phase 25: Global Proctored Lab Exam Hub, Live Exam Controls & Official Word Report (.docx)
# ---------------------------------------------------------------------------

@login_required
@require_GET
def lab_exam_global_hub(request):
    """Cross-classroom Proctored Offline Lab Exam Control Center for teachers & admins."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên / quản trị LMS mới có quyền quản lý kiểm tra phòng máy.')

    allowed_cls_ids = _get_teacher_authorized_classroom_ids(request.user)
    teacher_classrooms = list(
        Classroom.objects.filter(id__in=allowed_cls_ids, is_archived=False)
        .select_related('course')
        .order_by('-created_at', 'name')[:60]
    )

    cls_code_q = (request.GET.get('classroom_code') or '').strip()
    exam_type_q = (request.GET.get('exam_type') or '').strip()
    status_q = (request.GET.get('status') or '').strip()
    room_q = (request.GET.get('room') or '').strip()

    qs = (
        LabSession.objects.filter(classroom_id__in=allowed_cls_ids, session_mode='exam')
        .select_related('classroom', 'created_by__user', 'primary_grade_item')
        .prefetch_related('assigned_items__resource')
        .annotate(
            total_records=Count('student_records', distinct=True),
            present_records=Count('student_records', filter=Q(student_records__attendance_status__in=['present', 'late']), distinct=True),
            isolated_records=Count('student_records', filter=Q(student_records__exam_isolated=True), distinct=True),
            violations_total=Count('exam_violations', distinct=True),
        )
    )
    if cls_code_q:
        qs = qs.filter(classroom__code=cls_code_q)
    if exam_type_q in ('quiz', 'html_ai', 'programming'):
        qs = qs.filter(exam_type=exam_type_q)
    if status_q in ('active', 'closed', 'draft'):
        qs = qs.filter(status=status_q)
    if room_q:
        qs = qs.filter(room_name__icontains=room_q)

    exam_sessions = list(qs.order_by('-session_date', '-id')[:100])
    all_exam_qs = LabSession.objects.filter(classroom_id__in=allowed_cls_ids, session_mode='exam')

    resp = render(request, 'lms/labs/lab_exam_global_hub.html', {
        'teacher_classrooms': teacher_classrooms,
        'exam_sessions': exam_sessions,
        'filters': {
            'classroom_code': cls_code_q,
            'exam_type': exam_type_q,
            'status': status_q,
            'room': room_q,
        },
        'summary': {
            'total_exams': all_exam_qs.count(),
            'active_exams': all_exam_qs.filter(status='active').count(),
            'total_violations': LabExamViolation.objects.filter(lab_session__in=all_exam_qs).count(),
            'total_classrooms': len(teacher_classrooms),
        },
        'default_exam_allowed_web': ', '.join(DEFAULT_EXAM_ALLOWED_APPS_WEB),
        'default_exam_allowed_code': ', '.join(DEFAULT_EXAM_ALLOWED_APPS_CODE),
        'default_exam_flagged': ', '.join(DEFAULT_EXAM_FLAGGED_APPS),
        'default_exam_flagged_chat_only': ', '.join(DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY),
        'today_iso': timezone.localdate().isoformat(),
    })
    return apply_no_store_headers(resp)


@login_required
@require_GET
def api_classroom_exam_items(request, code):
    """Return categorized visible items for a classroom so Global Exam Hub populates dynamically."""
    classroom = get_object_or_404(Classroom.objects.select_related('course'), code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền truy cập lớp này.'}, status=403)

    items = list(
        CourseItem.objects.filter(module__course=classroom.course, is_visible=True)
        .select_related('module', 'resource')
        .order_by('module__order', 'order', 'id')[:150]
    )
    out = []
    for it in items:
        hcode = it.resource.handler_code if it.resource_id else ''
        cat_key, cat_label = _classify_item_category(hcode)
        out.append({
            'id': it.id,
            'title': it.display_title,
            'module_title': it.module.title,
            'category': cat_key,
            'category_label': cat_label,
            'max_score': float(it.max_score or 10),
        })
    return apply_no_store_headers(JsonResponse({
        'ok': True,
        'classroom_code': classroom.code,
        'create_url': reverse('lms:lab_session_create', args=[classroom.code]),
        'items': out,
    }))


@login_required
@require_POST
def lab_exam_extend_time(request, code, session_id):
    """Extend exam duration by +1..+60 minutes during a live proctored lab exam."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        return JsonResponse({'ok': False, 'error': 'Không có quyền gia hạn ca thi.'}, status=403)

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    try:
        delta = int(request.POST.get('delta_minutes') or 5)
    except (TypeError, ValueError):
        delta = 5
    delta = max(1, min(delta, 60))

    session.duration_minutes = min(240, int(session.duration_minutes or 45) + delta)
    session.save(update_fields=['duration_minutes', 'updated_at'])

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.POST.get('ajax') == '1':
        payload = build_lab_dashboard_payload(session)
        return apply_no_store_headers(JsonResponse({
            'ok': True,
            'duration_minutes': session.duration_minutes,
            'remaining_seconds': payload['session']['remaining_seconds'],
            'ends_at_iso': payload['session']['ends_at_iso'],
        }))

    messages.success(request, f'Đã gia hạn thêm {delta} phút (tổng thời lượng mới: {session.duration_minutes} phút).')
    return redirect('lms:lab_session_dashboard', code=classroom.code, session_id=session.id)


@login_required
@require_POST
def lab_exam_record_violation(request, code, session_id):
    """Allow proctor teacher to manually log a room violation (phone, talking, cheating, etc.) into official report."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền lập biên bản vi phạm.')

    session = get_object_or_404(LabSession, pk=session_id, classroom=classroom)
    rec_id = (request.POST.get('record_id') or '').strip()
    if not rec_id.isdigit():
        messages.error(request, 'Vui lòng chọn học sinh cần ghi nhận vi phạm.')
        return redirect('lms:lab_session_dashboard', code=classroom.code, session_id=session.id)

    rec = get_object_or_404(LabStudentRecord.objects.select_related('profile__user'), pk=int(rec_id), lab_session=session)
    valid_vtypes = {c[0] for c in LabExamViolation.VIOLATION_TYPE_CHOICES}
    vtype = (request.POST.get('violation_type') or 'forbidden_app').strip()
    if vtype not in valid_vtypes:
        vtype = 'forbidden_app'
    severity = 'critical' if (request.POST.get('severity') or '').strip() == 'critical' else 'warning'
    app_name = (request.POST.get('app_name') or 'Giám thị ghi nhận trực tiếp').strip()[:80]
    detail = (request.POST.get('detail') or '').strip()[:300]

    LabExamViolation.objects.create(
        lab_session=session,
        student_record=rec,
        profile=rec.profile,
        violation_type=vtype,
        severity=severity,
        app_name=app_name,
        window_title='Biên bản trực tiếp từ GV coi thi',
        detail=detail or 'Vi phạm quy chế phòng máy do giáo viên coi thi lập biên bản.',
        occurred_at=timezone.now(),
    )
    rec.flagged_events_count = int(rec.flagged_events_count or 0) + 1
    rec.save(update_fields=['flagged_events_count', 'updated_at'])

    messages.warning(request, f'Đã lập biên bản vi phạm cho học sinh {rec.profile.user.get_full_name() or rec.profile.user.username}.')
    next_url = (request.POST.get('next') or '').strip()
    if next_url.startswith('/lms/'):
        return redirect(next_url)
    return redirect('lms:lab_session_dashboard', code=classroom.code, session_id=session.id)


@login_required
@require_GET
def lab_exam_export_docx(request, code, session_id):
    """Download formal Word (.docx) Exam Proctoring Report with embedded violation evidence screenshots."""
    classroom = get_object_or_404(Classroom, code=code)
    if not is_class_staff(request.user, classroom):
        raise PermissionDenied('Không có quyền xuất biên bản coi thi.')

    session = get_object_or_404(
        LabSession.objects.select_related('classroom', 'created_by__user').prefetch_related('assigned_items'),
        pk=session_id,
        classroom=classroom,
    )
    docx_bytes = build_lab_exam_report_docx(session)
    resp = HttpResponse(
        docx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    resp['Content-Disposition'] = f'attachment; filename="BienBan_ThiPhongMay_{classroom.code}_{session.id}.docx"'
    return apply_no_store_headers(resp)
