"""Phase 2 API endpoints and permission-checked secure asset serving views."""

from decimal import Decimal, ROUND_HALF_UP
import json
import mimetypes
import os
from urllib.parse import urlparse

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from lms.models import AntiCheatLog, Attempt, CourseItem, GradeEntry, ReadingLog
from lms.permissions import (
    apply_no_store_headers,
    can_access_course_item,
    check_course_item_entry,
    get_profile,
    is_class_staff,
)
from lms.services.anti_cheat import (
    COUNTED_VIOLATION_EVENTS,
    inject_html_anti_inspect_guard,
    inject_html_mobile_gesture_guard,
)
from lms.services.grading import (
    clear_attempt_violations_and_unlock,
    delete_attempt_for_retry,
    effective_item_config,
    submit_attempt_score,
    sync_attempts_to_grade_entry,
    sync_reading_to_grade_entry,
)
from lms.services.storage import (
    ASSIGNMENT_ALLOWED_EXTS,
    MAX_ASSIGNMENT_UPLOAD_BYTES,
    build_html_ai_csp,
    safe_resolve_private_path,
    save_uploaded_private_file,
    save_web_project_zip,
)
from lms.tasks import enqueue_office_conversion


MIN_PING_GAP_SECONDS = 8
MAX_PING_DELTA_SECONDS = 35


def _parse_json_body(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return None


@login_required
@require_POST
@transaction.atomic
def api_attempt_submit(request, attempt_id):
    """Receive & strictly validate score submission from HTML AI postMessage (ONLY for `html_ai` resources)."""
    profile = get_profile(request.user)
    try:
        attempt = (
            Attempt.objects.select_for_update()
            .select_related('course_item__resource', 'course_item__module__course')
            .get(pk=attempt_id)
        )
    except Attempt.DoesNotExist:
        raise Http404('Phiên làm bài không tồn tại.')
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền nộp bài cho phiên này.'}, status=403)
    if not can_access_course_item(request.user, attempt.course_item):
        return JsonResponse({'ok': False, 'error': 'Bạn không còn quyền truy cập bài học này.'}, status=403)
    # CRITICAL-01: Block client-reported scores for server-graded exam types (Quiz CT 2018, Listening, Speaking, Essay, etc.)
    if attempt.course_item.resource.handler_code != 'html_ai':
        return JsonResponse(
            {'ok': False, 'error': 'Loại bài này không hỗ trợ nộp điểm trực tiếp từ trình duyệt.'},
            status=400,
        )

    data = _parse_json_body(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'Payload JSON không hợp lệ.'}, status=400)
    if len(request.body) > 262144:
        return JsonResponse({'ok': False, 'error': 'Dữ liệu bài nộp vượt quá 256KB.'}, status=400)

    token = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
    if token != attempt.attempt_token:
        return JsonResponse({'ok': False, 'error': 'Mã phiên làm bài (attemptToken) không hợp lệ.'}, status=403)

    raw_score = data.get('score')
    raw_max = data.get('maxScore', data.get('max_score', float(attempt.max_score)))
    if raw_score is None:
        return JsonResponse({'ok': False, 'error': 'Thiếu trường score.'}, status=400)

    # Merge any top-level rich telemetry keys (items, hints_used, time_spent_sec, events, summary) into detail
    detail_payload = dict(data.get('detail') or {}) if isinstance(data.get('detail'), dict) else {'detail': data.get('detail')}
    for extra_key in ('summary', 'items', 'hints_used', 'time_spent_sec', 'events', 'correct_count', 'wrong_count', 'total_questions', 'accuracy_pct', 'auto_submitted'):
        if extra_key in data and extra_key not in detail_payload:
            detail_payload[extra_key] = data[extra_key]

    ok, msg = submit_attempt_score(
        attempt,
        raw_score=raw_score,
        raw_max_score=raw_max,
        answers=data.get('answers', {}),
        detail=detail_payload,
    )
    if not ok:
        return JsonResponse({'ok': False, 'error': msg, 'status': attempt.status}, status=400)

    published = attempt.course_item.scores_published
    cfg = effective_item_config(attempt.course_item)
    review_url = ''
    if published and cfg.get('review_after_submit') in ('show_summary', 'keep_html_review'):
        review_url = f"{reverse('lms:course_item_play', args=[attempt.course_item_id])}?review={attempt.id}"
    is_group_pending = bool(attempt.task_group_id and not (attempt.result_detail or {}).get('group_approved'))
    if is_group_pending:
        out_msg = f'Đã nộp bài đại diện cho {attempt.task_group.name}! Điểm đang chờ giáo viên hậu kiểm để gán cho các thành viên.'
    elif published:
        out_msg = msg
    else:
        out_msg = 'Đã nộp bài thành công! Điểm sẽ hiển thị khi giáo viên công bố.'
    return JsonResponse({
        'ok': True,
        'scores_published': published,
        'review_url': review_url,
        'message': out_msg,
        'score': str(attempt.score) if (published and not is_group_pending) else None,
        'max_score': str(attempt.max_score),
        'status': attempt.status,
        'cheat_flag': attempt.cheat_flag,
        'pending_group_audit': is_group_pending,
    })


@login_required
@require_POST
def api_attempt_progress(request, attempt_id):
    """Save intermediate progress or client state (CSOJ_LMS_PROGRESS / CSOJ_LMS_SAVE_STATE)."""
    profile = get_profile(request.user)
    attempt = get_object_or_404(Attempt.objects.select_related('course_item__module__course', 'course_item__resource'), pk=attempt_id)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if not can_access_course_item(request.user, attempt.course_item):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không còn mở.'}, status=400)

    data = _parse_json_body(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)
    token = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
    if token != attempt.attempt_token:
        return JsonResponse({'ok': False, 'error': 'Invalid attemptToken'}, status=403)

    updated_fields = ['updated_at']
    if 'progressPct' in data or 'progress_pct' in data:
        try:
            pct = Decimal(str(data.get('progressPct', data.get('progress_pct', 0))))
            pct = max(Decimal('0'), min(Decimal('100'), pct)).quantize(Decimal('0.01'))
            attempt.progress_pct = pct
            updated_fields.append('progress_pct')
        except Exception:
            pass
    if 'state' in data:
        ans = dict(attempt.answers or {})
        ans['saved_state'] = data['state']
        attempt.answers = ans
        updated_fields.append('answers')

    attempt.save(update_fields=updated_fields)
    return JsonResponse({'ok': True, 'progress_pct': str(attempt.progress_pct)})


@login_required
@require_POST
def api_anti_cheat(request):
    """Record AntiCheatLog events and auto-lock attempt when exceeding max_tab_switches."""
    profile = get_profile(request.user)
    if not profile:
        return JsonResponse({'ok': False, 'error': 'Unauthorized'}, status=403)

    data = _parse_json_body(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    item_id = data.get('course_item_id')
    attempt_id = data.get('attempt_id')
    event_type = data.get('event_type', 'tab_switch')
    detail = str(data.get('detail', ''))[:500]

    valid_types = {c[0] for c in AntiCheatLog.EVENT_TYPE_CHOICES}
    if event_type not in valid_types:
        event_type = 'tab_switch'

    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    try:
        allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    except PermissionDenied:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if not allowed:
        return JsonResponse({'ok': False, 'error': reason}, status=403)

    attempt = None
    if attempt_id:
        attempt = Attempt.objects.filter(pk=attempt_id, course_item=course_item, profile=profile).first()
        req_tok = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
        if attempt and req_tok and req_tok != attempt.attempt_token:
            return JsonResponse({'ok': False, 'error': 'Invalid attemptToken'}, status=403)

    AntiCheatLog.objects.create(
        attempt=attempt,
        profile=profile,
        course_item=course_item,
        event_type=event_type,
        detail=detail,
    )

    cfg = effective_item_config(course_item)
    max_switches = int(cfg.get('max_tab_switches') or 0)
    violation_count = AntiCheatLog.objects.filter(
        course_item=course_item,
        profile=profile,
        attempt=attempt,
        event_type__in=('tab_switch', 'window_blur', 'exit_fullscreen'),
    ).count()

    locked = False
    if attempt and attempt.status == 'in_progress' and max_switches > 0 and violation_count >= max_switches:
        attempt.status = 'locked'
        attempt.cheat_flag = True
        attempt.submitted_at = timezone.now()
        attempt.save(update_fields=['status', 'cheat_flag', 'submitted_at', 'updated_at'])
        AntiCheatLog.objects.create(
            attempt=attempt,
            profile=profile,
            course_item=course_item,
            event_type='auto_locked',
            detail=f'Tự động khóa sau {violation_count}/{max_switches} lần vi phạm.',
        )
        sync_attempts_to_grade_entry(course_item, profile)
        locked = True

    return JsonResponse({
        'ok': True,
        'violation_count': violation_count,
        'max_tab_switches': max_switches,
        'locked': locked,
    })


@login_required
@require_POST
def api_reading_ping(request):
    """Active Reading Heartbeat endpoint with server-side anti-spam delta clamping and pages_visited tracking."""
    profile = get_profile(request.user)
    if not profile:
        return JsonResponse({'ok': False, 'error': 'Unauthorized'}, status=403)

    data = _parse_json_body(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    item_id = data.get('course_item_id')
    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    try:
        allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    except PermissionDenied:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if not allowed:
        return JsonResponse({'ok': False, 'error': reason}, status=403)

    try:
        current_page = max(1, int(data.get('current_page', 1)))
        total_pages = max(1, int(data.get('total_pages', 1)))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Số trang không hợp lệ.'}, status=400)
    current_page = min(current_page, total_pages)

    now = timezone.now()
    log, created = ReadingLog.objects.get_or_create(
        course_item=course_item,
        profile=profile,
        defaults={
            'resource_version': course_item.effective_version,
            'total_pages': total_pages,
            'max_page_reached': current_page,
            'pages_visited': {str(current_page): 0},
        },
    )

    delta_added = 0
    throttled = False
    if created or not log.last_ping_at:
        # Initial ping credits a modest baseline (15s) or 0 if rapid
        delta_added = 15
    else:
        elapsed = (now - log.last_ping_at).total_seconds()
        if elapsed < MIN_PING_GAP_SECONDS:
            throttled = True
            delta_added = 0
        else:
            delta_added = int(min(elapsed, MAX_PING_DELTA_SECONDS))

    if not throttled:
        log.active_seconds += delta_added
        log.last_ping_at = now

    log.total_pages = max(log.total_pages, total_pages)
    log.max_page_reached = max(log.max_page_reached, current_page)

    pages_visited = dict(log.pages_visited or {})
    page_key = str(current_page)
    pages_visited[page_key] = int(pages_visited.get(page_key, 0)) + delta_added
    log.pages_visited = pages_visited

    # Completion % based on distinct visited pages (not just jumping to last page!)
    visited_count = sum(1 for _k, secs in pages_visited.items() if secs >= 5)
    if visited_count == 0 and len(pages_visited) > 0:
        visited_count = len(pages_visited)
    pct = (Decimal(visited_count) / Decimal(log.total_pages)) * Decimal('100')
    log.completion_pct = min(Decimal('100.00'), pct).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    log.save()

    sync_reading_to_grade_entry(course_item, profile, log)

    cfg = effective_item_config(course_item)
    min_study_minutes = int(cfg.get('min_study_minutes', cfg.get('min_reading_minutes', 0)) or 0)
    is_studied = (
        log.active_seconds >= min_study_minutes * 60
        if min_study_minutes > 0
        else log.active_seconds > 0
    )

    return JsonResponse({
        'ok': True,
        'throttled': throttled,
        'delta_added': delta_added,
        'active_seconds': log.active_seconds,
        'max_page_reached': log.max_page_reached,
        'total_pages': log.total_pages,
        'visited_pages_count': visited_count,
        'completion_pct': str(log.completion_pct),
        'is_studied': is_studied,
        'min_study_minutes': min_study_minutes,
    })


@login_required
@require_POST
def api_embed_self_complete(request, item_id):
    """Allow student to self-confirm completion on an embed_url CourseItem when enabled."""
    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    cfg = effective_item_config(course_item)
    if not cfg.get('allow_self_complete', True):
        messages.error(request, 'Giáo viên đã tắt tự xác nhận hoàn thành cho bài này.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    profile = get_profile(request.user)
    classroom = course_item.classroom
    if classroom and profile:
        now = timezone.now()
        GradeEntry.objects.update_or_create(
            course_item=course_item,
            profile=profile,
            defaults={
                'classroom': classroom,
                'source_type': 'embed_url',
                'raw_score': course_item.max_score,
                'max_score': course_item.max_score,
                'normalized_score': course_item.max_score,
                'status': 'graded',
                'is_late': bool(course_item.due_at and now > course_item.due_at),
                'completed_at': now,
                'synced_at': now,
                'detail': {'self_completed': True},
            },
        )
        messages.success(request, 'Đã xác nhận hoàn thành bài học.')
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
@require_POST
def assignment_submit_view(request, item_id):
    """Student submission for free-form Assignment (text, link, and/or file attachment)."""
    from lms.services.group_tasks import check_student_can_submit_group_task, parse_member_checkin_from_post

    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    profile = get_profile(request.user)
    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        messages.error(request, grp_block)
        return redirect('lms:course_item_play', item_id=course_item.id)

    cfg = effective_item_config(course_item)
    max_attempts = int(cfg.get('max_attempts') or 0)
    if task_grp:
        used_count = Attempt.objects.filter(course_item=course_item, task_group=task_grp).count()
    else:
        used_count = Attempt.objects.filter(course_item=course_item, profile=profile).count()
    if max_attempts > 0 and used_count >= max_attempts:
        messages.error(request, f'Đã hết số lần nộp bài cho phép ({max_attempts} lần).')
        return redirect('lms:course_item_play', item_id=course_item.id)

    text_answer = (request.POST.get('text_answer') or '').strip() if cfg.get('allow_text_answer', True) else ''
    link_url = (request.POST.get('link_url') or '').strip() if cfg.get('allow_link_url', True) else ''
    uploaded = request.FILES.get('attachment') if cfg.get('allow_file_upload', True) else None
    web_project_raw = (request.POST.get('web_project_json') or '').strip() if cfg.get('allow_text_answer', True) else ''
    web_project_files = None
    if web_project_raw:
        try:
            parsed_wp = json.loads(web_project_raw)
            if isinstance(parsed_wp, dict):
                non_empty_wp = {k: str(v) for k, v in parsed_wp.items() if str(v or '').strip()}
                if non_empty_wp:
                    web_project_files = non_empty_wp
                    if not text_answer and non_empty_wp.get('index.html'):
                        text_answer = non_empty_wp['index.html'].strip()
        except Exception:
            web_project_files = None

    if link_url:
        parsed = urlparse(link_url)
        if parsed.scheme not in ('http', 'https'):
            messages.error(request, 'Liên kết nộp bài phải bắt đầu bằng http:// hoặc https://.')
            return redirect('lms:course_item_play', item_id=course_item.id)

    if not text_answer and not link_url and not uploaded and not web_project_files:
        messages.error(request, 'Vui lòng nhập nội dung, dán liên kết hoặc đính kèm tệp trước khi nộp.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    file_rel = ''
    orig_name = ''
    saved_web_file_list = []
    if uploaded:
        try:
            file_rel, orig_name = save_uploaded_private_file(
                uploaded,
                subdir=os.path.join('assignments', f'item_{course_item.id}', f'u_{profile.id}'),
                allowed_exts=ASSIGNMENT_ALLOWED_EXTS,
                max_bytes=MAX_ASSIGNMENT_UPLOAD_BYTES,
            )
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
            return redirect('lms:course_item_play', item_id=course_item.id)
    elif web_project_files:
        # When student wrote external CSS/JS files alongside index.html, automatically package as a clean .zip
        # so Teacher Split-Screen Review renders the exact live website (with <link href="style.css">) + file tree!
        extra_files = [k for k in web_project_files.keys() if k != 'index.html']
        if extra_files:
            try:
                file_rel, orig_name, saved_web_file_list = save_web_project_zip(
                    web_project_files,
                    subdir=os.path.join('assignments', f'item_{course_item.id}', f'u_{profile.id}'),
                )
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
                return redirect('lms:course_item_play', item_id=course_item.id)

    now = timezone.now()
    next_num = used_count + 1
    ans_payload = {
        'text_answer': text_answer,
        'link_url': link_url,
        'file_path': file_rel,
        'original_filename': orig_name,
        'web_project_files': saved_web_file_list,
    }
    if task_grp:
        ans_payload['group_checkin'] = parse_member_checkin_from_post(request.POST, task_grp)

    Attempt.objects.create(
        course_item=course_item,
        profile=profile,
        task_group=task_grp,
        resource_version=course_item.effective_version,
        attempt_number=next_num,
        status='submitted',
        started_at=now,
        submitted_at=now,
        max_score=course_item.max_score,
        is_late=bool(course_item.due_at and now > course_item.due_at),
        answers=ans_payload,
    )
    sync_attempts_to_grade_entry(course_item, profile)
    if task_grp:
        messages.success(
            request,
            f'Đã nộp bài đại diện cho {task_grp.name} (lần nộp #{next_num}). '
            'Cả nhóm có thể xem bài nộp này; điểm sẽ được gán cho từng thành viên sau khi giáo viên hậu kiểm.',
        )
    else:
        messages.success(request, f'Đã nộp bài tập thành công (lần nộp #{next_num}).')
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
@require_POST
def code_exercise_submit_view(request, item_id):
    """Student submission endpoint for `code_exercise` (stores code directly in LMS Attempt; zero CSOJ judge calls)."""
    from lms.resources.handlers.code_exercise import VALID_CODE_LANGS, get_code_lang_meta
    from lms.services.group_tasks import check_student_can_submit_group_task, parse_member_checkin_from_post

    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    profile = get_profile(request.user)
    if not profile:
        raise PermissionDenied('Tài khoản chưa có hồ sơ.')

    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        messages.error(request, grp_block)
        return redirect('lms:course_item_play', item_id=course_item.id)

    cfg = effective_item_config(course_item)
    version = course_item.effective_version
    payload = (version.payload or {}) if version else {}

    max_attempts = int(cfg.get('max_attempts') or 0)
    if task_grp:
        submitted_count = Attempt.objects.filter(
            course_item=course_item, task_group=task_grp,
        ).exclude(status='in_progress').count()
    else:
        submitted_count = Attempt.objects.filter(
            course_item=course_item, profile=profile,
        ).exclude(status='in_progress').count()
    if max_attempts > 0 and submitted_count >= max_attempts:
        messages.error(request, f'Đã hết số lần nộp bài cho phép ({max_attempts} lần).')
        return redirect('lms:course_item_play', item_id=course_item.id)

    source_code = (request.POST.get('source') or '').rstrip()
    if not source_code.strip():
        messages.error(request, 'Vui lòng gõ mã nguồn trước khi nộp bài.')
        return redirect('lms:course_item_play', item_id=course_item.id)
    if len(source_code.encode('utf-8')) > 256 * 1024:
        messages.error(request, 'Mã nguồn vượt quá giới hạn 256KB.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    configured_lang = payload.get('programming_language') or cfg.get('programming_language') or 'python'
    lock_language = bool(cfg.get('lock_language', True))
    req_lang = (request.POST.get('code_language') or configured_lang).strip().lower()
    final_lang = configured_lang if lock_language else (req_lang if req_lang in VALID_CODE_LANGS else configured_lang)
    lang_meta = get_code_lang_meta(final_lang)
    student_note = (request.POST.get('student_note') or '').strip()[:1000]

    now = timezone.now()
    active = Attempt.objects.filter(
        course_item=course_item, profile=profile, status='in_progress',
    ).order_by('-started_at').first()

    if active and active.is_expired_server_side(grace_seconds=15):
        active.status = 'expired'
        active.submitted_at = active.expires_at
        active.save(update_fields=['status', 'submitted_at', 'updated_at'])
        messages.error(request, 'Đã quá thời gian làm bài theo đồng hồ máy chủ.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    ans_data = {
        'text_answer': source_code,
        'code_language': lang_meta['code'],
        'code_language_label': lang_meta['label'],
        'code_ext': lang_meta['ext'],
        'line_count': len(source_code.splitlines()),
        'student_note': student_note,
    }
    if task_grp:
        ans_data['group_checkin'] = parse_member_checkin_from_post(request.POST, task_grp)

    if active:
        active.task_group = task_grp
        active.status = 'submitted'
        active.submitted_at = now
        active.elapsed_seconds = max(0, int((now - active.started_at).total_seconds()))
        active.progress_pct = Decimal('100.00')
        active.answers = ans_data
        active.save(update_fields=['task_group', 'status', 'submitted_at', 'elapsed_seconds', 'progress_pct', 'answers', 'updated_at'])
        att_num = active.attempt_number
    else:
        att_num = (
            Attempt.objects.filter(course_item=course_item, task_group=task_grp).count() + 1
            if task_grp
            else Attempt.objects.filter(course_item=course_item, profile=profile).count() + 1
        )
        Attempt.objects.create(
            course_item=course_item,
            profile=profile,
            task_group=task_grp,
            resource_version=version,
            attempt_number=att_num,
            status='submitted',
            started_at=now,
            submitted_at=now,
            max_score=course_item.max_score,
            progress_pct=Decimal('100.00'),
            is_late=bool(course_item.due_at and now > course_item.due_at),
            answers=ans_data,
        )

    sync_attempts_to_grade_entry(course_item, profile)
    if task_grp:
        messages.success(
            request,
            f'Đã nộp bài lập trình ({lang_meta["label"]}) đại diện cho {task_grp.name} (lần #{att_num}). '
            'Đang chờ giáo viên hậu kiểm để gán điểm cho từng thành viên.',
        )
    else:
        messages.success(request, f'Đã nộp bài lập trình ({lang_meta["label"]}) vào LMS thành công (lần nộp #{att_num}).')
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
@require_POST
def assignment_grade_view(request, attempt_id):
    """Teacher manual grading for an Assignment attempt."""
    attempt = get_object_or_404(Attempt.objects.select_related('course_item__module__course', 'profile', 'task_group'), pk=attempt_id)
    classroom = attempt.course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được chấm bài.')

    if attempt.task_group_id:
        messages.info(
            request,
            f'Bài nộp của {attempt.task_group.name} cần được hậu kiểm thành viên trước khi gán điểm. '
            'Đã mở giao diện Chấm bài 2 khung & Hậu kiểm nhóm.',
        )
        return redirect('lms:assignment_grade_split', attempt_id=attempt.id)

    try:
        score = Decimal(str(request.POST.get('score', ''))).quantize(Decimal('0.01'))
    except Exception:
        messages.error(request, 'Điểm số không hợp lệ.')
        return redirect('lms:course_item_play', item_id=attempt.course_item_id)

    if score < 0 or score > attempt.course_item.max_score:
        messages.error(request, f'Điểm phải nằm trong [0, {attempt.course_item.max_score}].')
        return redirect('lms:course_item_play', item_id=attempt.course_item_id)

    feedback = (request.POST.get('feedback') or '').strip()
    attempt.score = score
    attempt.max_score = attempt.course_item.max_score
    attempt.status = 'graded'
    detail = dict(attempt.result_detail or {})
    detail['teacher_feedback'] = feedback
    detail['graded_by'] = request.user.username
    attempt.result_detail = detail
    attempt.save(update_fields=['score', 'max_score', 'status', 'result_detail', 'updated_at'])

    from lms.services.peer_review import recompute_peer_grade
    if not recompute_peer_grade(attempt):
        sync_attempts_to_grade_entry(attempt.course_item, attempt.profile)
    messages.success(request, f'Đã chấm {score}/{attempt.max_score} cho {attempt.profile.user.username}.')
    return redirect('lms:course_item_play', item_id=attempt.course_item_id)


@login_required
@require_GET
@xframe_options_sameorigin
def secure_html_ai_asset(request, item_id, asset_path):
    """Serve HTML+JS package assets from private storage with strict CSP sandbox headers."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, is_staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    # Strict post-submit exam protection: students can ONLY fetch HTML+JS exam assets while they have an
    # active in-progress Attempt — OR in read-only Review mode when explicitly enabled by teacher & scores published!
    cfg = effective_item_config(course_item)
    is_review_fetch = False
    if not is_staff:
        profile = get_profile(request.user)
        active_att = (
            Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
            .order_by('-started_at')
            .first()
            if profile else None
        )
        has_active = bool(active_att and not active_att.is_expired_server_side(grace_seconds=5))
        if not has_active:
            rev_id = (request.GET.get('review') or '').strip()
            if (
                profile
                and cfg.get('review_after_submit') == 'keep_html_review'
                and course_item.scores_published
            ):
                from django.db.models import Q
                from lms.services.group_tasks import get_student_task_group
                my_grp = get_student_task_group(course_item, profile)
                owner_q = Q(profile=profile) | (Q(task_group=my_grp) if my_grp else Q(pk__in=[]))
                rev_qs = Attempt.objects.filter(
                    owner_q,
                    course_item=course_item,
                    status__in=('submitted', 'graded', 'expired'),
                )
                if rev_id.isdigit():
                    rev_qs = rev_qs.filter(pk=int(rev_id))
                if rev_qs.exists():
                    is_review_fetch = True
            if not is_review_fetch:
                raise PermissionDenied('Phiên làm bài đã kết thúc hoặc bị khóa — không thể truy cập lại đề bài.')

    version = course_item.effective_version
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
    lockdown_anti_inspect = bool(cfg.get('lockdown_anti_inspect', True))
    is_staff = bool(course_item.classroom and is_class_staff(request.user, course_item.classroom))

    from lms.services.storage import build_private_file_response
    if ext in ('.html', '.htm'):
        from lms.services.math_export import inject_html_ai_local_mathjax
        with open(target_abs, 'rb') as fh:
            raw_html = fh.read().decode('utf-8', errors='replace')
        origin = f'{request.scheme}://{request.get_host()}'
        processed = inject_html_ai_local_mathjax(raw_html, origin=origin)
        if not is_staff and not is_review_fetch:
            processed = inject_html_mobile_gesture_guard(processed)
        if lockdown_anti_inspect and not is_staff:
            processed = inject_html_anti_inspect_guard(processed)
        response = HttpResponse(processed, content_type='text/html; charset=utf-8')
    else:
        response = build_private_file_response(target_abs, content_type=content_type or 'application/octet-stream')

    # Critical security defense-in-depth: strict origin-locked sandbox CSP (blocks external scripts & data exfiltration)
    response['Content-Security-Policy'] = build_html_ai_csp(request)
    # Allow opaque-origin ("null") sandboxed iframe to fetch sibling assets (JSON/CSS/JS) inside zip packages
    response['Access-Control-Allow-Origin'] = '*'
    response['X-Content-Type-Options'] = 'nosniff'
    return apply_no_store_headers(response)


@require_GET
def secure_html_ai_media(request, resource_id, token, filename):
    """Serve extracted ZIP image assets via 128-bit unguessable capability URL.

    Note: Sandboxed iframes (`sandbox="allow-scripts allow-forms"`) have opaque origin `null`,
    so browsers omit SameSite=Lax session cookies on `<img>` subresource fetches. The 128-bit
    capability token is ONLY exposed inside the RBAC-protected HTML file served by
    `secure_html_ai_asset` / `preview_resource_html_asset`, keeping images inaccessible to outsiders
    while loading 100% reliably inside sandboxed iframes on Chrome/Firefox/Safari/Mobile.
    """
    import re
    from lms.services.storage import HTML_AI_IMAGE_EXTS

    if not re.fullmatch(r'[0-9a-f]{32}', token or ''):
        raise Http404('Token không hợp lệ.')
    ext = os.path.splitext(filename)[1].lower()
    if ext not in HTML_AI_IMAGE_EXTS or '/' in filename or '\\' in filename or '..' in filename:
        raise Http404('Tên tệp ảnh không hợp lệ.')

    rel_path = os.path.join('html_ai_media', f'res_{resource_id}', token, filename)
    try:
        abs_path = safe_resolve_private_path(rel_path)
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Tệp ảnh không tồn tại.')

    from lms.services.storage import build_private_file_response
    content_type, _ = mimetypes.guess_type(abs_path)
    resp = build_private_file_response(abs_path, content_type=content_type or 'application/octet-stream')
    # Hardened headers: neutralize any embedded JS inside SVG images if opened directly
    resp['Content-Security-Policy'] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox;"
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Access-Control-Allow-Origin'] = '*'
    resp['Cache-Control'] = 'private, max-age=86400'
    return resp


@login_required
@require_GET
@xframe_options_sameorigin
def secure_doc_pdf_file(request, item_id, kind='pdf'):
    """Serve converted Interactive SVG slideshow, PDF, or original DOCX/PPTX/PDF after strict RBAC & download-policy check."""
    from lms.resources.handlers.doc_pdf import is_doc_download_allowed

    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    version = course_item.effective_version
    if not version:
        raise Http404('Không tìm thấy tài liệu.')

    if kind == 'original':
        if not is_doc_download_allowed(course_item=course_item, is_staff=_staff):
            raise PermissionDenied('Giáo viên đã chặn quyền tải xuống tệp gốc cho tài liệu này (chỉ cho xem trực tuyến).')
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
    return apply_no_store_headers(resp)


@login_required
@require_POST
def doc_retry_convert(request, item_id):
    course_item = get_object_or_404(CourseItem.objects.select_related('module__course', 'resource', 'pinned_version'), pk=item_id)
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên mới được thử chuyển đổi lại.')
    version = course_item.effective_version
    if version:
        enqueue_office_conversion(version)
        messages.info(request, 'Đã gửi yêu cầu chuyển đổi tài liệu sang PDF.')
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
@require_GET
def secure_assignment_file(request, attempt_id):
    """Download student assignment attachment (owning student, classroom staff, or assigned peer reviewer)."""
    from lms.models import CourseItemGroupMember, PeerReviewAssignment
    attempt = get_object_or_404(Attempt.objects.select_related('course_item__module__course'), pk=attempt_id)
    profile = get_profile(request.user)
    classroom = attempt.course_item.classroom
    is_owner = bool(profile and attempt.profile_id == profile.id)
    is_teammate = bool(
        profile and attempt.task_group_id
        and CourseItemGroupMember.objects.filter(group_id=attempt.task_group_id, profile=profile).exists()
    )
    is_staff = bool(classroom and is_class_staff(request.user, classroom))
    is_peer_reviewer = bool(
        profile
        and PeerReviewAssignment.objects.filter(
            submission_attempt=attempt, reviewer=profile,
        ).exists()
    )
    if not (is_owner or is_teammate or is_staff or is_peer_reviewer):
        raise PermissionDenied('Không có quyền tải tệp nộp bài này.')

    rel_path = (attempt.answers or {}).get('file_path')
    orig_name = (attempt.answers or {}).get('original_filename') or 'submission'
    if is_peer_reviewer and not (is_owner or is_teammate or is_staff):
        # Hide original student filename if anonymous peer review
        ext = os.path.splitext(orig_name)[1]
        orig_name = f'peer_submission_{attempt.id}{ext}'
    if not rel_path:
        raise Http404('Bài nộp không có tệp đính kèm.')
    abs_path = safe_resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        raise Http404('Tệp đính kèm không tồn tại.')
    from lms.services.storage import build_private_file_response
    resp = build_private_file_response(abs_path, as_attachment=True, filename=orig_name)
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Content-Security-Policy'] = 'sandbox;'
    return resp


@login_required
@require_POST
def attempt_delete_view(request, attempt_id):
    """Teacher action: delete a student's Attempt so they can redo the exercise cleanly."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile__user'),
        pk=attempt_id,
    )
    classroom = attempt.course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được xóa bài làm của học sinh.')

    username = attempt.profile.user.username
    item_id = attempt.course_item_id
    num = delete_attempt_for_retry(attempt, acting_user=request.user)
    messages.success(
        request,
        f'Đã xóa lượt làm #{num} của học sinh "{username}" và đồng bộ lại Sổ điểm — học sinh đã được phép làm lại.',
    )
    return redirect('lms:course_item_play', item_id=item_id)


@login_required
@require_POST
def attempt_clear_violations_view(request, attempt_id):
    """Teacher action: clear anti-cheat warnings (confirmed technical glitch) & unlock locked Attempt for retry."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile__user'),
        pk=attempt_id,
    )
    classroom = attempt.course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được xóa cảnh báo vi phạm.')

    username = attempt.profile.user.username
    item_id = attempt.course_item_id
    res = clear_attempt_violations_and_unlock(attempt, acting_user=request.user, reopen_if_locked=True)
    if res['was_locked']:
        messages.success(
            request,
            f'Đã xóa {res["deleted_logs"]} cảnh báo vi phạm & MỞ KHÓA lượt #{attempt.attempt_number} cho "{username}" (cấp lại thời gian làm bài).',
        )
    else:
        messages.success(
            request,
            f'Đã xóa {res["deleted_logs"]} cảnh báo vi phạm cho "{username}" (lượt #{attempt.attempt_number}).',
        )
    return redirect('lms:course_item_play', item_id=item_id)


@login_required
@require_GET
def api_attempt_clock(request, attempt_id):
    """Lightweight authoritative server-clock sync endpoint for live student countdowns (zero page reload)."""
    from lms.services.time_control import build_clock_sync_payload

    profile = get_profile(request.user)
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom'),
        pk=attempt_id,
    )
    classroom = attempt.course_item.classroom
    is_staff = bool(classroom and is_class_staff(request.user, classroom))
    is_owner = bool(profile and attempt.profile_id == profile.id)
    if not (is_owner or is_staff):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    if not is_staff:
        tok = (request.GET.get('token') or request.headers.get('X-LMS-Attempt-Token') or '').strip()
        if tok and tok != attempt.attempt_token:
            return JsonResponse({'ok': False, 'error': 'Invalid attempt token'}, status=403)

    resp = JsonResponse(build_clock_sync_payload(attempt))
    return apply_no_store_headers(resp)


@login_required
@require_POST
def course_item_extend_time_view(request, item_id):
    """Teacher action: live-extend exam time (+X minutes) for ALL active students in a Classroom CourseItem."""
    from lms.services.time_control import extend_course_item_time

    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được gia hạn thời gian làm bài.')

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[course_item.id]))

    reopen_win = 15 if request.POST.get('reopen_expired') in ('1', 'on', 'true') else 0
    update_default = request.POST.get('update_default') in ('1', 'on', 'true')
    reason = (request.POST.get('reason') or '').strip()

    res = extend_course_item_time(
        course_item,
        add_minutes,
        acting_user=request.user,
        reason=reason,
        reopen_expired_within_minutes=reopen_win,
        update_item_default=update_default,
    )
    parts = [f'Đã gia hạn +{res["added_minutes"]} phút cho {res["updated_active"]} học sinh đang làm bài (tự động đồng bộ xuống máy HS, không cần tải lại trang).']
    if res['reopened_count']:
        parts.append(f'Mở lại {res["reopened_count"]} bài vừa hết giờ.')
    if res['default_updated']:
        parts.append('Đã cập nhật thời lượng cho học sinh vào thi sau.')
    if res['due_at_extended']:
        parts.append('Đã tự động nới hạn nộp của bài để không chặn học sinh.')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'message': ' '.join(parts), **res})
    messages.success(request, ' '.join(parts))
    return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[course_item.id]))


@login_required
@require_POST
def attempt_extend_time_view(request, attempt_id):
    """Teacher action: live-extend exam time (+X minutes) for ONE specific student Attempt."""
    from lms.services.time_control import extend_attempt_time

    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'profile__user'),
        pk=attempt_id,
    )
    classroom = attempt.course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được gia hạn thời gian cho học sinh.')

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[attempt.course_item_id]))

    reason = (request.POST.get('reason') or '').strip()
    ok, msg = extend_attempt_time(attempt, add_minutes, acting_user=request.user, reason=reason, reopen_expired=True)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': ok, 'message': msg, 'expires_at': attempt.expires_at.isoformat() if attempt.expires_at else None})
    if ok:
        messages.success(request, f'[{attempt.profile.user.username}] {msg}')
    else:
        messages.warning(request, msg)
    return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[attempt.course_item_id]))
