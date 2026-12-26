"""Open Access Learning (QR / Link / Code) views: Student Check-in & Player + Teacher Projector & Grade Manager."""

from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import mimetypes
import os
from urllib.parse import urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from lms.models import CourseItem, OpenAccessShare, OpenSubmission, Quiz, Resource
from lms.permissions import (
    apply_no_store_headers,
    can_view_resource,
    get_profile,
    is_class_staff,
    is_lms_teacher,
    visible_quizzes_queryset,
    visible_resources_queryset,
)
from lms.services.anti_cheat import (
    fold_vietnamese_identity,
    inject_html_anti_inspect_guard,
    normalize_open_share_defaults,
    normalize_student_name,
    resolve_open_share_policy,
)
from lms.services.judge_alias import can_user_link_resource
from lms.services.open_access import (
    compute_open_stats,
    deduplicate_open_submissions,
    detect_device_type,
    export_open_submissions_xlsx,
    filter_open_submissions,
    generate_qr_card_png,
    generate_qr_svg,
    grade_open_quiz_submission,
    hash_client_ip,
    normalize_class_name,
    record_open_anticheat,
    submit_open_html_score,
)
from lms.services.pagination import paginate_queryset
from lms.services.scoring import build_quiz_attempt_snapshot, sanitize_snapshot_for_client
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import build_html_ai_csp, safe_resolve_private_path

GUEST_SUPPORTED_HANDLERS = {
    'html_ai', 'quiz', 'doc_pdf', 'embed_url', 'assignment',
    'english_speaking', 'english_listening',
}
MIN_PING_GAP_SECONDS = 8
MAX_PING_DELTA_SECONDS = 35


def _session_cookie_name(share):
    return f'lms_open_sess_{share.id}'


def _get_active_cookie_submission(request, share):
    token = (request.COOKIES.get(_session_cookie_name(share)) or '').strip()
    if not token:
        return None
    return OpenSubmission.objects.filter(share=share, session_token=token).first()


def _parse_json_body(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return None


def _parse_datetime_local(raw):
    from lms.templatetags.lms_tags import VN_TZ
    val = (raw or '').strip()
    if not val:
        return None
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S'):
        try:
            dt = datetime.strptime(val, fmt)
            return timezone.make_aware(dt, VN_TZ)
        except ValueError:
            continue
    return None


def _require_share_owner(user, share):
    if not is_lms_teacher(user):
        raise PermissionDenied('Chỉ giáo viên mới được quản lý Học liệu mở.')
    if user.is_superuser:
        return
    profile = get_profile(user)
    if not profile or share.owner_id != profile.id:
        raise PermissionDenied('Bạn chỉ được quản lý phiên Học liệu mở do chính mình tạo.')


def _share_public_url(request, share):
    return request.build_absolute_uri(reverse('lms:open_share_checkin', args=[share.access_code]))


# ===========================================================================
# 1. PUBLIC / STUDENT-FACING OPEN ACCESS FLOW (NO LOGIN REQUIRED BY DEFAULT)
# ===========================================================================

def open_code_portal(request):
    """Public portal (/lms/go/) where students type a 6-char access code to jump straight into open content."""
    error = ''
    code_input = (request.POST.get('access_code') or request.GET.get('code') or '').strip().upper().replace(' ', '')
    if request.method == 'POST' or code_input:
        if not code_input:
            error = 'Vui lòng nhập mã học liệu (VD: K7M4P9).'
        else:
            share = OpenAccessShare.objects.filter(access_code__iexact=code_input).first()
            if not share:
                error = f'Không tìm thấy học liệu mở có mã "{code_input}". Vui lòng kiểm tra lại với giáo viên.'
            else:
                return redirect('lms:open_share_checkin', code=share.access_code)
    return render(request, 'lms/open_access/code_portal.html', {
        'title': 'Vào Học liệu mở bằng mã',
        'nav_tab': ['lms'],
        'code_input': code_input,
        'error': error,
        'is_open_minimal': False,
    })


def open_share_checkin(request, code):
    """Student/Guest check-in screen (/lms/open/<CODE>/): auto-fills CSOJ profile or localStorage, resumes active session."""
    share = get_object_or_404(
        OpenAccessShare.objects.select_related('resource', 'quiz', 'pinned_version', 'owner__user'),
        access_code__iexact=code.strip().upper(),
    )

    is_open, closed_reason = share.is_currently_open()
    if share.require_login and not request.user.is_authenticated:
        login_url = getattr(settings, 'LOGIN_URL', '/accounts/login/')
        return redirect(f'{login_url}?next={request.path}')

    policy = resolve_open_share_policy(share)

    # Auto-resume in-progress session from HttpOnly cookie (ALWAYS enforced — never allow ?new=1 to reset timer/strikes!)
    existing = _get_active_cookie_submission(request, share)
    if existing and existing.status == 'in_progress':
        if existing.is_expired_server_side(grace_seconds=5):
            if share.effective_handler_code == 'quiz':
                grade_open_quiz_submission(existing, existing.answers or {}, is_auto_expire=True)
            else:
                existing.status = 'expired'
                existing.submitted_at = existing.expires_at
                existing.save(update_fields=['status', 'submitted_at', 'updated_at'])
        elif is_open:
            return redirect('lms:open_share_play', code=share.access_code)

    profile = get_profile(request.user) if request.user.is_authenticated else None
    prefill_name = ''
    if request.user.is_authenticated:
        prefill_name = request.user.get_full_name().strip() or request.user.username

    error = ''
    if request.method == 'POST':
        if not is_open:
            error = closed_reason
        elif (request.POST.get('website') or '').strip():
            # Honeypot triggered by automated bot
            error = 'Yêu cầu không hợp lệ.'
        else:
            full_name = normalize_student_name(request.POST.get('full_name'))
            class_raw = (request.POST.get('class_name') or '').strip()
            class_norm = normalize_class_name(class_raw)
            student_code = (request.POST.get('student_code') or '').strip().upper()[:64]
            school_name = normalize_student_name(request.POST.get('school_name'))[:150]
            cohort_label = normalize_student_name(request.POST.get('cohort_label'))[:64]
            passcode_in = (request.POST.get('passcode') or '').strip()

            if share.passcode and passcode_in != share.passcode:
                error = 'Mật khẩu phòng không chính xác.'
            elif not full_name:
                error = 'Vui lòng nhập Họ và tên.'
            elif share.collect_student_code and not student_code:
                error = 'Vui lòng nhập Mã học sinh / Số báo danh.'
            elif share.collect_school and not school_name:
                error = 'Vui lòng nhập Trường / Đơn vị.'
            elif share.collect_cohort and not cohort_label:
                error = 'Vui lòng chọn hoặc nhập Đối tượng / Nhóm.'
            else:
                ip_hash = hash_client_ip(request)
                # Rate-limit anti-spam guard (20 sessions / 5 minutes per IP)
                recent_cnt = OpenSubmission.objects.filter(
                    share=share, ip_hash=ip_hash, started_at__gte=timezone.now() - timedelta(minutes=5),
                ).count()
                if recent_cnt >= 20:
                    error = 'Thiết bị này đang gửi quá nhiều lượt trong thời gian ngắn. Vui lòng đợi vài phút.'
                else:
                    # Enforce max_attempts & anti-cheat lock using accent- & case-folded Vietnamese identity
                    if profile:
                        matched_subs = list(OpenSubmission.objects.filter(share=share, profile=profile).only('id', 'status'))
                    else:
                        target_name_key = fold_vietnamese_identity(full_name)
                        target_cls_key = fold_vietnamese_identity(class_norm)
                        target_code_key = student_code.lower()
                        matched_subs = []
                        for cand in OpenSubmission.objects.filter(share=share).only('id', 'status', 'full_name', 'class_name', 'student_code'):
                            if target_code_key and cand.student_code and cand.student_code.strip().lower() == target_code_key:
                                matched_subs.append(cand)
                            elif (
                                fold_vietnamese_identity(cand.full_name) == target_name_key
                                and fold_vietnamese_identity(cand.class_name) == target_cls_key
                            ):
                                matched_subs.append(cand)

                    has_locked_attempt = (
                        (existing is not None and existing.status == 'locked')
                        or any(s.status == 'locked' for s in matched_subs)
                    )
                    prev_count = len(matched_subs)
                    if has_locked_attempt:
                        error = 'Lượt làm bài trước của bạn đã bị khóa do vi phạm quy chế chống gian lận. Vui lòng liên hệ giáo viên nếu cần mở khóa.'
                    elif share.max_attempts > 0 and prev_count >= share.max_attempts:
                        error = f'Bạn đã dùng hết số lần làm bài cho phép ({share.max_attempts} lần).'
                    else:
                        now = timezone.now()
                        eff_time = policy.time_limit_minutes
                        expires_at = (
                            now + timedelta(minutes=eff_time)
                            if eff_time > 0 else None
                        )
                        snapshot = {}
                        initial_answers = {}
                        if share.effective_handler_code == 'quiz':
                            quiz = share.effective_quiz
                            if quiz:
                                snapshot = build_quiz_attempt_snapshot(quiz)
                        elif share.effective_handler_code == 'english_listening':
                            ver = share.effective_version
                            snapshot = {
                                'handler_code': 'english_listening',
                                'version_number': ver.version_number if ver else None,
                                'parts': ((ver.payload or {}).get('parts') or []) if ver else [],
                            }
                            initial_answers = {'play_counts': {}, 'responses': {}}
                        elif share.effective_handler_code == 'english_speaking':
                            ver = share.effective_version
                            res_cfg = dict((share.resource.config or {}) if share.resource_id else {})
                            snapshot = {
                                'handler_code': 'english_speaking',
                                'version_number': ver.version_number if ver else None,
                                'prep_seconds': int(res_cfg.get('prep_seconds', 60)),
                                'speak_seconds': int(res_cfg.get('speak_seconds', 120)),
                                'warn_seconds': int(res_cfg.get('warn_seconds', 15)),
                            }
                        else:
                            ver = share.effective_version
                            snapshot = {
                                'handler_code': share.effective_handler_code,
                                'version_number': ver.version_number if ver else None,
                                'max_score': str(share.max_score),
                            }

                        sub = OpenSubmission.objects.create(
                            share=share,
                            resource_version=share.effective_version,
                            profile=profile,
                            full_name=full_name,
                            class_name=class_norm,
                            student_code=student_code,
                            school_name=school_name,
                            cohort_label=cohort_label,
                            device_type=detect_device_type(request.META.get('HTTP_USER_AGENT', '')),
                            ip_hash=ip_hash,
                            attempt_number=prev_count + 1,
                            status='in_progress',
                            started_at=now,
                            expires_at=expires_at,
                            max_score=share.max_score,
                            attempt_snapshot=snapshot,
                            answers=initial_answers,
                        )
                        resp = redirect('lms:open_share_play', code=share.access_code)
                        resp.set_cookie(
                            _session_cookie_name(share),
                            sub.session_token,
                            max_age=86400 * 7,
                            httponly=True,
                            samesite='Lax',
                            secure=request.is_secure(),
                        )
                        return resp

    return apply_no_store_headers(render(request, 'lms/open_access/checkin.html', {
        'title': share.display_title,
        'nav_tab': ['lms'],
        'share': share,
        'policy': policy,
        'is_open': is_open,
        'closed_reason': closed_reason,
        'suggested_classes': share.parsed_suggested_classes(),
        'suggested_cohorts': share.parsed_suggested_cohorts(),
        'prefill_name': prefill_name,
        'existing_submission': existing,
        'error': error,
        'is_open_minimal': not request.user.is_authenticated,
    }))


def open_share_play(request, code):
    """Unified distraction-free Open Learning player reusing exact LMS player assets & base shell logic."""
    share = get_object_or_404(
        OpenAccessShare.objects.select_related('resource', 'quiz', 'pinned_version', 'owner__user'),
        access_code__iexact=code.strip().upper(),
    )
    if share.require_login and not request.user.is_authenticated:
        return redirect('lms:open_share_checkin', code=share.access_code)

    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return redirect('lms:open_share_checkin', code=share.access_code)

    if sub.status in ('submitted', 'graded', 'expired', 'locked'):
        return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)

    if sub.is_expired_server_side(grace_seconds=5):
        if share.effective_handler_code == 'quiz':
            grade_open_quiz_submission(sub, sub.answers or {}, is_auto_expire=True)
        else:
            sub.status = 'expired'
            sub.submitted_at = sub.expires_at
            sub.save(update_fields=['status', 'submitted_at', 'updated_at'])
        return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)

    handler_code = share.effective_handler_code
    ver = sub.resource_version or share.effective_version
    cfg = dict((share.resource.config or {}) if share.resource_id else {})
    policy = resolve_open_share_policy(share)

    ctx = {
        'title': share.display_title,
        'nav_tab': ['lms'],
        'share': share,
        'sub': sub,
        'policy': policy,
        'handler_code': handler_code,
        'version': ver,
        'is_open_minimal': True,
        'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
        'submit_url': reverse('lms:open_api_submit', args=[share.access_code]),
        'progress_url': reverse('lms:open_api_progress', args=[share.access_code]),
        'anti_cheat_url': reverse('lms:open_api_anti_cheat', args=[share.access_code]),
        'clock_url': reverse('lms:open_api_clock', args=[share.access_code]),
        'expire_url': reverse('lms:open_api_expire', args=[share.access_code]),
        'reading_ping_url': reverse('lms:open_api_reading_ping', args=[share.access_code]),
    }

    if handler_code == 'html_ai':
        entry_file = (ver.payload or {}).get('entry_file', 'index.html') if ver else 'index.html'
        ctx['html_entry_url'] = reverse('lms:open_html_ai_asset', args=[share.access_code, entry_file])
    elif handler_code == 'quiz':
        csnap = sanitize_snapshot_for_client(sub.attempt_snapshot)
        eq = share.effective_quiz
        if eq:
            from lms.services.scoring import get_quiz_display_config
            csnap['display_config'] = get_quiz_display_config(eq)
        ctx['client_snapshot'] = csnap
        ctx['saved_answers'] = sub.answers or {}
    elif handler_code == 'doc_pdf':
        from lms.resources.handlers.doc_pdf import is_doc_download_allowed
        vp = (ver.payload or {}) if ver else {}
        ctx['pdf_file_url'] = reverse('lms:open_doc_pdf_file', args=[share.access_code, 'pdf'])
        ctx['svg_file_url'] = reverse('lms:open_doc_pdf_file', args=[share.access_code, 'svg'])
        ctx['original_file_url'] = reverse('lms:open_doc_pdf_file', args=[share.access_code, 'original'])
        ctx['has_interactive_svg'] = bool(ver and vp.get('svg_path'))
        ctx['has_pdf'] = bool(ver and vp.get('pdf_path'))
        ctx['svg_slide_count'] = int(vp.get('svg_slide_count') or (ver.page_count if ver else 0) or 0)
        ctx['can_download_original'] = is_doc_download_allowed(share=share, resource=share.resource, is_staff=False)
    elif handler_code == 'embed_url':
        from lms.resources.handlers.embed_url import normalize_embed_url
        raw_embed_url = (ver.payload or {}).get('embed_url') if ver else cfg.get('embed_url', '')
        ctx['original_embed_url'] = raw_embed_url
        ctx['embed_url'] = normalize_embed_url(raw_embed_url)
        ctx['iframe_height'] = cfg.get('iframe_height', 620)
        ctx['allow_self_complete'] = cfg.get('allow_self_complete', True)
    elif handler_code == 'assignment':
        prompt_body = (ver.payload or {}).get('prompt_body', '') if ver else ''
        ctx['prompt_html'] = render_lms_shortcodes(prompt_body, request.user, None)
        ctx['allow_text_answer'] = cfg.get('allow_text_answer', True)
        ctx['allow_link_url'] = cfg.get('allow_link_url', True)
    elif handler_code == 'english_speaking':
        from lms.resources.handlers.english_speaking import resolve_speaking_mode
        from lms.services.english_skills import enrich_speaking_prompt_html
        prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
        speaking_mode = resolve_speaking_mode(cfg)
        available_codes = [
            {'id': p.get('id') or f'p{i}', 'code': p.get('code') or f'DE{i:02d}'}
            for i, p in enumerate(prompts, start=1)
        ]
        snap = sub.attempt_snapshot or {}
        ans = sub.answers or {}
        ctx['prompts'] = prompts
        ctx['speaking_mode'] = speaking_mode
        ctx['available_codes'] = available_codes
        ctx['item_config'] = cfg
        ctx['open_speaking_external_url'] = reverse('lms:open_api_speaking_external_submit', args=[share.access_code])
        ctx['open_speaking_cfg_json'] = json.dumps({
            'speaking_mode': speaking_mode,
            'draw_url': reverse('lms:open_api_speaking_draw', args=[share.access_code]),
            'upload_url': reverse('lms:open_api_speaking_upload', args=[share.access_code]),
            'submit_url': reverse('lms:open_api_speaking_submit', args=[share.access_code]),
            'audio_url': reverse('lms:open_speaking_audio', args=[share.access_code, sub.id]),
            'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
            'prep_seconds': int(snap.get('prep_seconds', cfg.get('prep_seconds', 60))),
            'speak_seconds': int(snap.get('speak_seconds', cfg.get('speak_seconds', 120))),
            'warn_seconds': int(snap.get('warn_seconds', cfg.get('warn_seconds', 15))),
            'allow_playback': bool(cfg.get('allow_playback', True)),
            'allow_early_start': bool(cfg.get('allow_early_start', True)),
            'prompt_count': len(prompts),
            'available_codes': available_codes,
            'drawn_prompt': enrich_speaking_prompt_html(snap.get('drawn_prompt')),
            'outline_text': ans.get('outline_text', ''),
            'has_audio': bool(ans.get('audio_path')),
            'duration_sec': int(ans.get('duration_sec') or 0),
        }, ensure_ascii=False)
    elif handler_code == 'english_listening':
        from lms.services.english_skills import sanitize_listening_parts_for_student
        snap_parts = (sub.attempt_snapshot or {}).get('parts') or (((ver.payload or {}).get('parts') or []) if ver else [])
        safe_parts = sanitize_listening_parts_for_student(
            snap_parts,
            audio_url_builder=lambda pid: reverse('lms:open_listening_audio', args=[share.access_code, pid]),
        )
        ans = sub.answers or {}
        ctx['safe_parts'] = safe_parts
        ctx['open_listening_cfg_json'] = json.dumps({
            'parts': safe_parts,
            'play_counts': ans.get('play_counts', {}),
            'responses': ans.get('responses', {}),
            'play_tick_url': reverse('lms:open_api_listening_play_tick', args=[share.access_code]),
            'submit_url': reverse('lms:open_api_submit', args=[share.access_code]),
            'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
            'show_transcript_after': bool(cfg.get('show_transcript_after', True)),
            'show_answers_after': bool(cfg.get('show_answers_after', True)),
        }, ensure_ascii=False)

    return apply_no_store_headers(render(request, 'lms/open_access/play.html', ctx))


def open_share_receipt(request, code, sub_id):
    """Completion receipt screen verified strictly by the student's HttpOnly session cookie (or share owner)."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    cookie_sub = _get_active_cookie_submission(request, share)
    is_owner_teacher = request.user.is_authenticated and (
        request.user.is_superuser or share.owner_id == getattr(get_profile(request.user), 'id', None)
    )
    if not is_owner_teacher and (not cookie_sub or cookie_sub.id != sub.id):
        raise PermissionDenied('Bạn chỉ được xem biên nhận bài làm của chính mình.')

    can_retry = False
    is_open, _ = share.is_currently_open()
    if is_open and sub.status != 'locked':
        if share.max_attempts == 0 or sub.attempt_number < share.max_attempts:
            can_retry = True

    res_cfg = (share.resource.config or {}) if share.resource_id else {}
    review_mode = res_cfg.get('review_after_submit', 'hide_strict') if share.effective_handler_code == 'html_ai' else 'hide_strict'
    review_html_url = ''
    review_payload_json = 'null'
    if (
        share.effective_handler_code == 'html_ai'
        and share.show_result_after_submit
        and sub.status != 'locked'
        and review_mode in ('show_summary', 'keep_html_review')
    ):
        ver = sub.resource_version or share.effective_version
        entry_file = (ver.payload or {}).get('entry_file', 'index.html') if ver else 'index.html'
        if review_mode == 'keep_html_review' and ver and ver.file_path:
            review_html_url = f"{reverse('lms:open_html_ai_asset', args=[share.access_code, entry_file])}?review=1"
        review_payload_json = json.dumps({
            'type': 'CSOJ_LMS_REVIEW',
            'readOnly': True,
            'score': float(sub.score) if sub.score is not None else 0,
            'maxScore': float(sub.max_score or share.max_score),
            'answers': sub.answers or {},
            'detail': sub.result_detail or {},
            'showCorrectAnswers': True,
        }, ensure_ascii=False).replace('<', '\\u003c')

    is_open_quiz_receipt = (
        share.effective_handler_code == 'quiz'
        and bool(sub.attempt_snapshot)
        and sub.status != 'locked'
    )
    open_quiz_review_policy = {'show_score': False, 'show_answers': False}
    if is_open_quiz_receipt:
        from lms.services.scoring import evaluate_open_share_review_visibility
        open_quiz_review_policy = evaluate_open_share_review_visibility(
            share, quiz=share.effective_quiz, is_staff=is_owner_teacher,
        )

    return apply_no_store_headers(render(request, 'lms/open_access/receipt.html', {
        'title': f'Kết quả: {share.display_title}',
        'nav_tab': ['lms'],
        'share': share,
        'sub': sub,
        'can_retry': can_retry,
        'review_mode': review_mode,
        'review_html_url': review_html_url,
        'review_payload_json': review_payload_json,
        'is_open_quiz_receipt': is_open_quiz_receipt,
        'open_quiz_review_policy': open_quiz_review_policy,
        'is_open_minimal': not request.user.is_authenticated,
    }))


@require_GET
@xframe_options_sameorigin
def open_html_ai_asset(request, code, asset_path):
    """Serve HTML+JS package assets for an active OpenSubmission, or read-only Review when explicitly allowed."""
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        raise PermissionDenied('Phiên học liệu mở không hợp lệ hoặc đã hết hạn.')
    res_cfg = (share.resource.config or {}) if share.resource_id else {}
    allow_review = (
        sub.status in ('submitted', 'graded', 'expired')
        and share.show_result_after_submit
        and res_cfg.get('review_after_submit') == 'keep_html_review'
    )
    if not (sub.status == 'in_progress' and not sub.is_expired_server_side(grace_seconds=5)) and not allow_review:
        raise PermissionDenied('Phiên làm bài đã kết thúc hoặc bị khóa — không thể truy cập lại mã nguồn bài tập.')

    ver = sub.resource_version or share.effective_version
    if not ver or not ver.file_path:
        raise Http404('Không tìm thấy gói học liệu.')

    package_root = safe_resolve_private_path(ver.file_path)
    try:
        target_abs = safe_resolve_private_path(os.path.join(ver.file_path, asset_path))
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')
    if not target_abs.startswith(package_root + os.sep) or not os.path.isfile(target_abs):
        raise Http404('Tệp không tồn tại.')

    content_type, _ = mimetypes.guess_type(target_abs)
    ext = os.path.splitext(target_abs)[1].lower()
    policy = resolve_open_share_policy(share)
    if ext in ('.html', '.htm'):
        from lms.services.math_export import inject_html_ai_local_mathjax
        with open(target_abs, 'rb') as fh:
            raw_html = fh.read().decode('utf-8', errors='replace')
        origin = f'{request.scheme}://{request.get_host()}'
        processed = inject_html_ai_local_mathjax(raw_html, origin=origin)
        if policy.lockdown_anti_inspect:
            processed = inject_html_anti_inspect_guard(processed)
        response = HttpResponse(processed, content_type='text/html; charset=utf-8')
    else:
        response = FileResponse(open(target_abs, 'rb'), content_type=content_type or 'application/octet-stream')

    response['Content-Security-Policy'] = build_html_ai_csp(request)
    response['Access-Control-Allow-Origin'] = '*'
    response['X-Content-Type-Options'] = 'nosniff'
    return apply_no_store_headers(response)


@require_GET
@xframe_options_sameorigin
def open_doc_pdf_file(request, code, kind='pdf'):
    """Serve converted Interactive SVG, PDF, or original file for an active OpenSubmission with download-policy enforcement."""
    from lms.resources.handlers.doc_pdf import is_doc_download_allowed

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        raise PermissionDenied('Phiên học liệu mở không hợp lệ.')
    if sub.status == 'locked':
        raise PermissionDenied('Phiên làm bài đã bị khóa do vi phạm quy chế.')

    ver = sub.resource_version or share.effective_version
    if not ver:
        raise Http404('Không tìm thấy tài liệu.')
    if kind == 'original':
        if not is_doc_download_allowed(share=share, resource=share.resource, is_staff=False):
            raise PermissionDenied('Giáo viên đã chặn quyền tải xuống tệp gốc cho tài liệu này (chỉ cho xem trực tuyến).')
        rel_path = ver.file_path
        as_att = True
        filename = ver.original_filename or os.path.basename(rel_path)
        ctype = None
    elif kind == 'svg':
        rel_path = (ver.payload or {}).get('svg_path') or ''
        as_att = False
        filename = os.path.basename(rel_path) or 'slides.svg'
        ctype = 'image/svg+xml'
    else:
        rel_path = (ver.payload or {}).get('pdf_path') or ''
        as_att = False
        filename = os.path.basename(rel_path) or 'document.pdf'
        ctype = 'application/pdf'
    if not rel_path:
        raise Http404('Tệp xem trước chưa sẵn sàng.')
    abs_path = safe_resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        raise Http404('Tệp không tồn tại.')
    if ctype is None:
        ctype = mimetypes.guess_type(abs_path)[0] or 'application/octet-stream'
    resp = FileResponse(open(abs_path, 'rb'), as_attachment=as_att, filename=filename, content_type=ctype)
    resp['X-Content-Type-Options'] = 'nosniff'
    if kind == 'svg':
        resp['Content-Security-Policy'] = 'sandbox allow-scripts;'
    return apply_no_store_headers(resp)


@require_POST
def open_api_submit(request, code):
    """Unified submission endpoint for Open HTML+JS (JSON), Quiz (form POST), Embed (POST), and Assignment (POST)."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không hợp lệ.'}, status=403)

    handler_code = share.effective_handler_code

    # 1a. JSON AJAX submission for Multi-Part English Listening
    if handler_code == 'english_listening':
        from lms.services.english_skills import grade_listening_submission
        data = _parse_json_body(request) or {}
        parts = (sub.attempt_snapshot or {}).get('parts') or []
        cfg = dict((share.resource.config or {}) if share.resource_id else {})
        if sub.status == 'in_progress':
            responses = data.get('responses') if isinstance(data.get('responses'), dict) else {}
            graded = grade_listening_submission(parts, responses, target_max_score=share.max_score)
            now = timezone.now()
            ans = dict(sub.answers or {})
            ans['responses'] = responses
            sub.answers = ans
            sub.score = graded['score']
            sub.max_score = graded['max_score']
            sub.progress_pct = Decimal('100.00')
            sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
            sub.submitted_at = now
            sub.status = 'graded'
            sub.result_detail = {
                'summary': f'Đúng {graded["correct_count"]}/{graded["total_questions"]} câu ({graded["accuracy_pct"]}%)',
                'total_questions': graded['total_questions'],
                'correct_count': graded['correct_count'],
                'accuracy_pct': graded['accuracy_pct'],
                'items': graded['items'],
            }
            sub.save()
        det = sub.result_detail or {}
        if not share.show_result_after_submit:
            return JsonResponse({
                'ok': True,
                'scores_published': False,
                'score': None,
                'max_score': str(sub.max_score),
                'items': [],
                'transcripts': [],
                'message': 'Đã nộp bài thành công! Điểm sẽ hiển thị khi giáo viên công bố.',
                'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
            })
        return JsonResponse({
            'ok': True,
            'scores_published': True,
            'score': str(sub.score),
            'max_score': str(sub.max_score),
            'correct_count': det.get('correct_count', 0),
            'total_questions': det.get('total_questions', 0),
            'accuracy_pct': det.get('accuracy_pct', 0),
            'items': det.get('items', []) if cfg.get('show_answers_after', True) else [],
            'transcripts': (
                [{'part_id': p['id'], 'title': p['title'], 'transcript': p.get('transcript', '')} for p in parts if p.get('transcript')]
                if cfg.get('show_transcript_after', True) else []
            ),
            'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
        })

    # 1b. HTML+JS JSON postMessage submission
    if request.content_type and 'application/json' in request.content_type:
        if len(request.body) > 262144:
            return JsonResponse({'ok': False, 'error': 'Dữ liệu bài nộp vượt quá 256KB.'}, status=400)
        data = _parse_json_body(request)
        if data is None:
            return JsonResponse({'ok': False, 'error': 'JSON không hợp lệ.'}, status=400)
        token = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
        if token != sub.session_token:
            return JsonResponse({'ok': False, 'error': 'Token phiên không khớp.'}, status=403)
        raw_score = data.get('score')
        raw_max = data.get('maxScore', data.get('max_score', float(sub.max_score)))
        if raw_score is None:
            return JsonResponse({'ok': False, 'error': 'Thiếu trường score.'}, status=400)

        detail_payload = dict(data.get('detail') or {}) if isinstance(data.get('detail'), dict) else {'detail': data.get('detail')}
        for k in ('summary', 'items', 'hints_used', 'time_spent_sec', 'events', 'correct_count', 'wrong_count', 'total_questions', 'accuracy_pct', 'auto_submitted'):
            if k in data and k not in detail_payload:
                detail_payload[k] = data[k]

        ok, msg = submit_open_html_score(
            sub, raw_score=raw_score, raw_max_score=raw_max,
            answers=data.get('answers', {}), detail=detail_payload,
        )
        if not ok:
            return JsonResponse({'ok': False, 'error': msg, 'status': sub.status}, status=400)
        if not share.show_result_after_submit:
            return JsonResponse({
                'ok': True,
                'scores_published': False,
                'message': 'Đã ghi nhận bài làm! Điểm sẽ hiển thị khi giáo viên công bố.',
                'score': None,
                'max_score': str(sub.max_score),
                'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
            })
        return JsonResponse({
            'ok': True,
            'scores_published': True,
            'message': msg,
            'score': str(sub.score),
            'max_score': str(sub.max_score),
            'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
        })

    # 2. Form POST submissions (Quiz, Embed, Assignment)
    if sub.status != 'in_progress':
        return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)

    if handler_code == 'quiz':
        from lms.services.scoring import extract_quiz_answers_from_post

        is_expired = sub.is_expired_server_side(grace_seconds=20)
        answers = extract_quiz_answers_from_post(
            request.POST, sub.attempt_snapshot, base_answers=sub.answers,
        )
        grade_open_quiz_submission(sub, answers, is_auto_expire=is_expired)
    elif handler_code == 'embed_url':
        now = timezone.now()
        sub.score = share.max_score
        sub.max_score = share.max_score
        sub.progress_pct = Decimal('100.00')
        sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
        sub.submitted_at = now
        sub.status = 'graded'
        sub.result_detail = {'summary': 'Học sinh tự xác nhận hoàn thành', 'self_completed': True}
        sub.save()
    elif handler_code == 'assignment':
        text_answer = (request.POST.get('text_answer') or '').strip()
        link_url = (request.POST.get('link_url') or '').strip()
        if link_url and urlparse(link_url).scheme not in ('http', 'https'):
            messages.error(request, 'Liên kết phải bắt đầu bằng http:// hoặc https://.')
            return redirect('lms:open_share_play', code=share.access_code)
        if not text_answer and not link_url:
            messages.error(request, 'Vui lòng nhập nội dung hoặc liên kết bài làm.')
            return redirect('lms:open_share_play', code=share.access_code)
        now = timezone.now()
        sub.answers = {'text_answer': text_answer, 'link_url': link_url}
        sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
        sub.submitted_at = now
        sub.needs_manual_grading = True
        sub.status = 'submitted'
        sub.result_detail = {'summary': 'Đã nộp bài tự luận (chờ giáo viên chấm)'}
        sub.save()

    return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)


@require_POST
def open_api_progress(request, code):
    """Save intermediate HTML+JS state or Quiz draft answers for an active OpenSubmission."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên không còn mở.'}, status=400)
    data = _parse_json_body(request)
    if data is None or (data.get('attemptToken') or data.get('attempt_token')) != sub.session_token:
        return JsonResponse({'ok': False, 'error': 'Invalid token'}, status=403)

    if sub.is_expired_server_side(grace_seconds=15):
        if share.effective_handler_code == 'quiz':
            grade_open_quiz_submission(sub, sub.answers or {}, is_auto_expire=True)
        return JsonResponse({'ok': False, 'expired': True}, status=400)

    updated = ['updated_at']
    if 'progressPct' in data or 'progress_pct' in data:
        try:
            pct = Decimal(str(data.get('progressPct', data.get('progress_pct', 0))))
            sub.progress_pct = max(Decimal('0'), min(Decimal('100'), pct)).quantize(Decimal('0.01'))
            updated.append('progress_pct')
        except Exception:
            pass
    if 'answers' in data and isinstance(data['answers'], dict):
        sub.answers = data['answers']
        updated.append('answers')
    elif 'state' in data:
        ans = dict(sub.answers or {})
        ans['saved_state'] = data['state']
        sub.answers = ans
        updated.append('answers')
    sub.save(update_fields=updated)
    return JsonResponse({'ok': True, 'progress_pct': str(sub.progress_pct)})


@require_POST
def open_api_anti_cheat(request, code):
    """Record anti-cheat violations for an OpenSubmission and auto-lock per effective source+share policy."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    data = _parse_json_body(request) or {}
    req_tok = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
    if req_tok and req_tok != sub.session_token:
        return JsonResponse({'ok': False, 'error': 'Invalid token'}, status=403)
    res = record_open_anticheat(
        sub,
        event_type=data.get('event_type', 'tab_switch'),
        detail=data.get('detail', ''),
    )
    return JsonResponse({'ok': True, **res})


@require_POST
def open_api_expire(request, code):
    """Server-side timeout finalizer when client timer reaches 0 (fallback if HTML iframe ignores FORCE_SUBMIT)."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    data = _parse_json_body(request) or {}
    req_tok = (data.get('attemptToken') or data.get('attempt_token') or '').strip()
    if req_tok and req_tok != sub.session_token:
        return JsonResponse({'ok': False, 'error': 'Invalid token'}, status=403)

    if sub.status == 'in_progress' and sub.expires_at and timezone.now() >= (sub.expires_at - timedelta(seconds=5)):
        if share.effective_handler_code == 'quiz':
            grade_open_quiz_submission(sub, sub.answers or {}, is_auto_expire=True)
        else:
            now = timezone.now()
            sub.status = 'expired'
            sub.submitted_at = min(now, sub.expires_at)
            sub.elapsed_seconds = max(0, int((sub.submitted_at - sub.started_at).total_seconds()))
            sub.save(update_fields=['status', 'submitted_at', 'elapsed_seconds', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'status': sub.status,
        'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
    })


@require_POST
def open_api_reading_ping(request, code):
    """Active reading heartbeat for Open Access doc_pdf."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    data = _parse_json_body(request) or {}
    try:
        current_page = max(1, int(data.get('current_page', 1)))
        total_pages = max(1, int(data.get('total_pages', 1)))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Invalid page'}, status=400)
    current_page = min(current_page, total_pages)

    now = timezone.now()
    if not sub.last_ping_at:
        delta_added = 15
        throttled = False
    else:
        elapsed = (now - sub.last_ping_at).total_seconds()
        if elapsed < MIN_PING_GAP_SECONDS:
            delta_added = 0
            throttled = True
        else:
            delta_added = int(min(elapsed, MAX_PING_DELTA_SECONDS))
            throttled = False

    if not throttled:
        sub.reading_seconds += delta_added
        sub.last_ping_at = now

    pages = dict(sub.reading_pages or {})
    pages[str(current_page)] = int(pages.get(str(current_page), 0)) + delta_added
    sub.reading_pages = pages
    visited = sum(1 for _k, sec in pages.items() if sec >= 5) or len(pages)
    pct = min(Decimal('100.00'), (Decimal(visited) / Decimal(total_pages)) * Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    sub.progress_pct = pct
    sub.score = (pct / Decimal('100') * share.max_score).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    sub.elapsed_seconds = sub.reading_seconds
    sub.result_detail = {'summary': f'Đã đọc {visited}/{total_pages} trang ({pct}%), {sub.reading_seconds}s'}
    if pct >= Decimal('80.00') and sub.status == 'in_progress':
        sub.status = 'graded'
        sub.submitted_at = now
    sub.save()
    return JsonResponse({
        'ok': True,
        'throttled': throttled,
        'active_seconds': sub.reading_seconds,
        'completion_pct': str(pct),
    })


# ===========================================================================
# 2. TEACHER MANAGEMENT HUB, PROJECTOR QR & MULTI-DIMENSIONAL GRADEBOOK
# ===========================================================================

@login_required
def open_manage_dashboard(request):
    """Teacher central Open Access hub: manage all shares + cross-share filterable grade table."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được quản lý Học liệu mở.')
    profile = get_profile(request.user)

    shares_qs = OpenAccessShare.objects.select_related('resource', 'quiz', 'owner__user')
    if not request.user.is_superuser:
        shares_qs = shares_qs.filter(owner=profile)

    shares = list(
        shares_qs.annotate(
            total_subs=Count('submissions', distinct=True),
            active_now=Count('submissions', filter=Q(submissions__status='in_progress'), distinct=True),
            done_subs=Count('submissions', filter=Q(submissions__status__in=('submitted', 'graded', 'expired', 'locked')), distinct=True),
        ).order_by('-created_at')
    )

    # Cross-share filterable submissions
    subs_qs = OpenSubmission.objects.filter(share__in=shares).select_related('share', 'profile__user')
    distinct_classes = sorted({c for c in subs_qs.values_list('class_name', flat=True) if c})
    distinct_schools = sorted({s for s in subs_qs.values_list('school_name', flat=True) if s})
    distinct_cohorts = sorted({c for c in subs_qs.values_list('cohort_label', flat=True) if c})

    filtered_qs = filter_open_submissions(subs_qs, request.GET).order_by('-submitted_at', '-started_at', '-id')
    dedup_mode = request.GET.get('dedup', 'all')
    subs_all = deduplicate_open_submissions(list(filtered_qs[:2000]), mode=dedup_mode)
    stats = compute_open_stats(subs_all)
    sub_pagination = paginate_queryset(request, subs_all, default_per_page=25)

    # Available resources & quizzes for quick-create dropdown
    avail_resources = visible_resources_queryset(request.user).filter(
        is_archived=False, handler_code__in=GUEST_SUPPORTED_HANDLERS,
    ).order_by('-updated_at')[:80]
    avail_quizzes = visible_quizzes_queryset(request.user).order_by('-updated_at')[:80]

    return render(request, 'lms/open_access/manage_dashboard.html', {
        'title': 'Học liệu mở (QR / Link / Mã) & Quản lý điểm',
        'nav_tab': ['lms'],
        'shares': shares,
        'submissions': sub_pagination['items'],
        'pagination': sub_pagination,
        'stats': stats,
        'distinct_classes': distinct_classes,
        'distinct_schools': distinct_schools,
        'distinct_cohorts': distinct_cohorts,
        'avail_resources': avail_resources,
        'avail_quizzes': avail_quizzes,
        'filters': {
            'q': request.GET.get('q', ''),
            'share_id': request.GET.get('share_id', ''),
            'class_name': request.GET.get('class_name', ''),
            'school_name': request.GET.get('school_name', ''),
            'cohort': request.GET.get('cohort', ''),
            'account_type': request.GET.get('account_type', ''),
            'status': request.GET.get('status', ''),
            'score_band': request.GET.get('score_band', ''),
            'date_preset': request.GET.get('date_preset', ''),
            'date_from': request.GET.get('date_from', ''),
            'date_to': request.GET.get('date_to', ''),
            'cheat_only': request.GET.get('cheat_only', ''),
            'dedup': dedup_mode,
        },
    })


@login_required
@require_POST
def open_share_quick_create(request):
    """1-click creation of an OpenAccessShare from Library Detail, Quiz Builder, or Open Hub."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được tạo Học liệu mở.')
    profile = get_profile(request.user)

    res_id = (request.POST.get('resource_id') or '').strip()
    quiz_id = (request.POST.get('quiz_id') or '').strip()
    item_id = (request.POST.get('course_item_id') or '').strip()
    resource = None
    quiz = None
    course_item = None

    if item_id.isdigit():
        course_item = get_object_or_404(
            CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
            pk=int(item_id),
        )
        cls = course_item.classroom
        if cls and not is_class_staff(request.user, cls):
            raise PermissionDenied('Bạn không có quyền mở QR cho bài học của lớp khác.')
        if not cls and not (request.user.is_superuser or course_item.module.course.owner_id == profile.id):
            raise PermissionDenied('Bạn không có quyền mở QR cho bài học này.')
        resource = course_item.resource
        if resource.handler_code not in GUEST_SUPPORTED_HANDLERS:
            messages.error(request, 'Loại học liệu này không hỗ trợ chế độ Học liệu mở cho khách.')
            return redirect('lms:course_builder', course_id=course_item.module.course_id)
    elif res_id.isdigit():
        resource = get_object_or_404(Resource, pk=int(res_id))
        if not can_view_resource(request.user, resource):
            raise PermissionDenied('Bạn không có quyền mở chia sẻ học liệu này.')
        if resource.handler_code not in GUEST_SUPPORTED_HANDLERS:
            messages.error(request, 'Loại học liệu này không hỗ trợ chế độ Học liệu mở cho khách (với bài CSOJ hãy dùng LMS Alias trong lớp học).')
            return redirect('lms:library_detail', resource_id=resource.id)
        if resource.handler_code in ('vnoj_problem', 'vnoj_contest') and not can_user_link_resource(request.user, resource):
            raise PermissionDenied('Bạn không có quyền chia sẻ mục CSOJ này.')
    elif quiz_id.isdigit():
        quiz = get_object_or_404(visible_quizzes_queryset(request.user), pk=int(quiz_id))
    else:
        messages.error(request, 'Vui lòng chọn Học liệu hoặc Đề kiểm tra để tạo mã mở.')
        return redirect('lms:open_manage_dashboard')

    defaults = normalize_open_share_defaults(resource=resource, quiz=quiz, course_item=course_item)
    init_review_policy = ''
    init_show_result = True
    init_dl_policy = ''
    if course_item is not None:
        init_show_result = bool(course_item.scores_published)
        ci_rp = ((course_item.config or {}).get('review_policy') or '').strip()
        if not init_show_result:
            init_review_policy = 'never'
        elif ci_rp in ('never', 'score_only', 'after_due', 'after_submit'):
            init_review_policy = ci_rp
        ci_dl = ((course_item.config or {}).get('allow_download_policy') or '').strip()
        if ci_dl in ('allow', 'block'):
            init_dl_policy = ci_dl
    share = OpenAccessShare.objects.create(
        resource=resource,
        quiz=quiz,
        pinned_version=(course_item.effective_version if course_item else (resource.current_version if resource else None)),
        owner=profile,
        title=(request.POST.get('title') or (course_item.display_title if course_item else '')).strip()[:255],
        suggested_classes=(request.POST.get('suggested_classes') or '').strip(),
        suggested_cohorts=(request.POST.get('suggested_cohorts') or '').strip(),
        require_login=request.POST.get('require_login') in ('1', 'on', 'true'),
        max_score=defaults['max_score'],
        time_limit_minutes=defaults['time_limit_minutes'],
        max_attempts=defaults['max_attempts'],
        require_fullscreen=defaults['require_fullscreen'],
        lockdown_anti_inspect=defaults['lockdown_anti_inspect'],
        max_tab_switches=defaults['max_tab_switches'],
        show_result_after_submit=init_show_result,
        review_policy=init_review_policy,
        allow_download_policy=init_dl_policy,
    )
    messages.success(request, f'Đã bật Học liệu mở! Mã truy cập: {share.access_code}')
    if request.POST.get('open_projector') == '1':
        return redirect('lms:open_share_projector', share_id=share.id)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
def open_share_detail(request, share_id):
    """Per-share settings + inline QR + rich multi-dimensional student scores management."""
    share = get_object_or_404(
        OpenAccessShare.objects.select_related('resource', 'quiz', 'pinned_version', 'owner__user'),
        pk=share_id,
    )
    _require_share_owner(request.user, share)

    if request.method == 'POST':
        share.title = (request.POST.get('title') or '').strip()[:255]
        share.is_active = request.POST.get('is_active') in ('1', 'on', 'true')
        share.require_login = request.POST.get('require_login') in ('1', 'on', 'true')
        share.passcode = (request.POST.get('passcode') or '').strip()[:32]
        share.open_at = _parse_datetime_local(request.POST.get('open_at'))
        share.close_at = _parse_datetime_local(request.POST.get('close_at'))
        share.suggested_classes = (request.POST.get('suggested_classes') or '').strip()
        share.suggested_cohorts = (request.POST.get('suggested_cohorts') or '').strip()
        share.collect_student_code = request.POST.get('collect_student_code') in ('1', 'on', 'true')
        share.collect_school = request.POST.get('collect_school') in ('1', 'on', 'true')
        share.collect_cohort = request.POST.get('collect_cohort') in ('1', 'on', 'true')
        try:
            ms = Decimal(str(request.POST.get('max_score') or share.max_score)).quantize(Decimal('0.01'))
            if ms > 0:
                share.max_score = ms
        except Exception:
            pass
        old_time_limit = int(share.time_limit_minutes or 0)
        for int_field in ('time_limit_minutes', 'max_attempts', 'max_tab_switches'):
            raw = (request.POST.get(int_field) or '0').strip()
            if raw.isdigit():
                setattr(share, int_field, int(raw))
        share.require_fullscreen = request.POST.get('require_fullscreen') in ('1', 'on', 'true')
        share.lockdown_anti_inspect = request.POST.get('lockdown_anti_inspect') in ('1', 'on', 'true')
        if 'review_policy' in request.POST:
            rp_val = (request.POST.get('review_policy') or '').strip()
            if rp_val == 'never':
                share.review_policy = 'never'
                share.show_result_after_submit = False
            elif rp_val in ('score_only', 'after_due', 'after_submit'):
                share.review_policy = rp_val
                share.show_result_after_submit = True
            else:
                share.review_policy = ''
                share.show_result_after_submit = True
        else:
            share.show_result_after_submit = request.POST.get('show_result_after_submit') in ('1', 'on', 'true')
        if 'allow_download_policy' in request.POST:
            dl_val = (request.POST.get('allow_download_policy') or '').strip()
            share.allow_download_policy = dl_val if dl_val in ('', 'allow', 'block') else ''
        share.save()
        sync_note = ''
        if int(share.time_limit_minutes or 0) != old_time_limit:
            from lms.services.time_control import sync_open_share_time_to_active_submissions
            sres = sync_open_share_time_to_active_submissions(share, acting_user=request.user)
            if sres['synced'] > 0:
                sync_note = f' — đã tự động đồng bộ thời gian mới xuống {sres["synced"]} học sinh đang làm bài!'
        messages.success(request, f'Đã lưu cấu hình Học liệu mở{sync_note}.')
        return redirect('lms:open_share_detail', share_id=share.id)

    base_qs = share.submissions.select_related('profile__user')
    distinct_classes = sorted({c for c in base_qs.values_list('class_name', flat=True) if c})
    distinct_schools = sorted({s for s in base_qs.values_list('school_name', flat=True) if s})
    distinct_cohorts = sorted({c for c in base_qs.values_list('cohort_label', flat=True) if c})

    filtered_qs = filter_open_submissions(base_qs, request.GET).order_by('-submitted_at', '-started_at', '-id')
    dedup_mode = request.GET.get('dedup', 'all')
    subs_all = deduplicate_open_submissions(list(filtered_qs[:2000]), mode=dedup_mode)
    stats = compute_open_stats(subs_all)
    sub_pagination = paginate_queryset(request, subs_all, default_per_page=25)

    public_url = _share_public_url(request, share)
    qr_svg = generate_qr_svg(public_url)
    effective_policy = resolve_open_share_policy(share)

    from lms.resources.handlers.english_speaking import resolve_speaking_rubric
    from lms.services.rubric_matrix import build_rubric_matrix
    from lms.services.scoring import REVIEW_POLICY_META
    attached_rubric = resolve_speaking_rubric(resource=share.resource) if share.resource_id else None
    rubric_matrix = build_rubric_matrix(attached_rubric) if attached_rubric else None
    share_rp_code, share_rp_src = share.effective_review_policy()
    share_rp_meta = REVIEW_POLICY_META.get(share_rp_code, REVIEW_POLICY_META['after_submit'])

    return render(request, 'lms/open_access/share_detail.html', {
        'title': f'Học liệu mở [{share.access_code}] — {share.display_title}',
        'nav_tab': ['lms'],
        'share': share,
        'effective_policy': effective_policy,
        'share_review_policy_code': share_rp_code,
        'share_review_policy_source': share_rp_src,
        'share_review_policy_meta': share_rp_meta,
        'rubric_matrix': rubric_matrix,
        'public_url': public_url,
        'qr_svg': qr_svg,
        'submissions': sub_pagination['items'],
        'pagination': sub_pagination,
        'stats': stats,
        'distinct_classes': distinct_classes,
        'distinct_schools': distinct_schools,
        'distinct_cohorts': distinct_cohorts,
        'filters': {
            'q': request.GET.get('q', ''),
            'class_name': request.GET.get('class_name', ''),
            'school_name': request.GET.get('school_name', ''),
            'cohort': request.GET.get('cohort', ''),
            'account_type': request.GET.get('account_type', ''),
            'status': request.GET.get('status', ''),
            'score_band': request.GET.get('score_band', ''),
            'date_preset': request.GET.get('date_preset', ''),
            'date_from': request.GET.get('date_from', ''),
            'date_to': request.GET.get('date_to', ''),
            'cheat_only': request.GET.get('cheat_only', ''),
            'dedup': dedup_mode,
        },
        'query_string': request.GET.urlencode(),
    })


@login_required
def open_share_projector(request, share_id):
    """Fullscreen Projector QR Mode with crisp SVG QR, giant 6-char access code, short link & live HTMX counter."""
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'quiz'), pk=share_id)
    _require_share_owner(request.user, share)
    public_url = _share_public_url(request, share)
    go_url = request.build_absolute_uri(reverse('lms:open_code_portal'))
    qr_svg = generate_qr_svg(public_url)
    subs = list(share.submissions.all())
    stats = compute_open_stats(subs)
    return render(request, 'lms/open_access/projector.html', {
        'title': f'Chiếu QR: {share.display_title}',
        'share': share,
        'public_url': public_url,
        'go_url': go_url,
        'qr_svg': qr_svg,
        'stats': stats,
    })


@login_required
@require_GET
def open_share_live_stats_partial(request, share_id):
    """HTMX partial polled every 5s on Projector QR screen showing live active/submitted/avg counters."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    subs = list(share.submissions.all())
    stats = compute_open_stats(subs)
    recent = share.submissions.order_by('-submitted_at', '-started_at')[:5]
    return render(request, 'lms/open_access/partials/live_stats.html', {
        'share': share,
        'stats': stats,
        'recent': recent,
    })


@login_required
@require_GET
def open_share_qr_png(request, share_id):
    """Downloadable high-resolution PNG QR card (ready for PowerPoint / printed sheets)."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    public_url = _share_public_url(request, share)
    png_bytes = generate_qr_card_png(public_url, share.display_title, share.access_code)
    resp = HttpResponse(png_bytes, content_type='image/png')
    resp['Content-Disposition'] = f'attachment; filename="CSOJ_QR_{share.access_code}.png"'
    return resp


@login_required
@require_POST
def open_share_toggle(request, share_id):
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    share.is_active = not share.is_active
    share.save(update_fields=['is_active', 'updated_at'])
    messages.success(request, f'Đã {"MỞ" if share.is_active else "TẠM ĐÓNG"} phiên học liệu [{share.access_code}].')
    nxt = (request.POST.get('next') or '').strip()
    if nxt.startswith('/lms/'):
        return redirect(nxt)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_share_sync_source_policy(request, share_id):
    """Explicitly sync anti-cheat & timing defaults from the source Resource into this OpenAccessShare."""
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'quiz', 'pinned_version'), pk=share_id)
    _require_share_owner(request.user, share)
    defaults = normalize_open_share_defaults(resource=share.resource, quiz=share.quiz)
    share.time_limit_minutes = defaults['time_limit_minutes']
    share.require_fullscreen = defaults['require_fullscreen']
    share.lockdown_anti_inspect = defaults['lockdown_anti_inspect']
    share.max_tab_switches = defaults['max_tab_switches']
    share.save(update_fields=['time_limit_minutes', 'require_fullscreen', 'lockdown_anti_inspect', 'max_tab_switches', 'updated_at'])
    messages.success(request, 'Đã đồng bộ đầy đủ cấu hình chống gian lận & thời gian từ học liệu gốc.')
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_share_toggle_publish_scores(request, share_id):
    """Toggle or set 4-level publication policy for THIS specific OpenAccessShare (QR session) only — never affects root Quiz/Resource."""
    from django.utils.http import url_has_allowed_host_and_scheme
    from lms.services.scoring import REVIEW_POLICY_META

    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)

    req_policy = (request.POST.get('review_policy') or '').strip()
    if req_policy in ('never', 'score_only', 'after_due', 'after_submit', 'inherit'):
        target_policy = '' if req_policy == 'inherit' else req_policy
        share.set_review_policy(target_policy)
        if target_policy == '':
            eff_code, _ = share.effective_review_policy()
            lbl = REVIEW_POLICY_META.get(eff_code, {}).get('label', eff_code)
            messages.info(request, f'Phiên QR [{share.access_code}] đã chuyển về kế thừa mặc định Đề gốc ({lbl}).')
        elif target_policy == 'never':
            messages.warning(request, f'Đã KHÓA điểm & đáp án riêng cho phiên QR [{share.access_code}].')
        else:
            lbl = REVIEW_POLICY_META.get(target_policy, {}).get('label', target_policy)
            messages.success(request, f'Đã chuyển chế độ công bố phiên QR [{share.access_code}] → {lbl}.')
    else:
        explicit = (request.POST.get('publish') or '').strip()
        if explicit in ('1', 'true', 'on'):
            new_state = True
        elif explicit in ('0', 'false', 'off'):
            new_state = False
        else:
            new_state = not share.show_result_after_submit

        share.show_result_after_submit = new_state
        if not new_state:
            if share.effective_handler_code == 'quiz':
                share.review_policy = 'never'
        elif share.review_policy == 'never':
            share.review_policy = 'score_only'
        share.save(update_fields=['show_result_after_submit', 'review_policy', 'updated_at'])
        if new_state:
            messages.success(request, f'Đã CÔNG BỐ điểm cho phiên QR [{share.access_code}] ({share.display_title}).')
        else:
            messages.warning(request, f'Đã KHÓA CÔNG BỐ điểm cho phiên QR [{share.access_code}] (học sinh xem biên nhận tạm ẩn điểm).')

    nxt = (request.POST.get('next') or '').strip()
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_submission_unlock(request, share_id, sub_id):
    """Clear anti-cheat warnings (confirmed technical glitch) & unlock a locked OpenSubmission for retry."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)
    was_locked = (sub.status == 'locked')
    sub.violation_count = 0
    sub.cheat_flag = False
    sub.anti_cheat_events = [{
        'time': timezone.localtime().strftime('%H:%M:%S'),
        'event_type': 'teacher_unlocked',
        'detail': f'Giáo viên {request.user.username} xóa cảnh báo vi phạm (lỗi kỹ thuật)' + (' & mở khóa làm lại.' if was_locked else '.'),
    }]
    update_fields = ['violation_count', 'cheat_flag', 'anti_cheat_events', 'updated_at']
    if was_locked:
        sub.status = 'expired'
        update_fields.append('status')
    sub.save(update_fields=update_fields)
    if was_locked:
        messages.success(request, f'Đã xóa vi phạm & mở khóa cho "{sub.full_name}" — học sinh có thể vào làm lượt mới.')
    else:
        messages.success(request, f'Đã xóa cảnh báo vi phạm cho "{sub.full_name}".')
    return redirect('lms:open_share_detail', share_id=share.id)


# ===========================================================================
# 3. OPEN ACCESS QR ENDPOINTS FOR ENGLISH SPEAKING & MULTI-PART LISTENING
# ===========================================================================

@require_POST
def open_api_speaking_draw(request, code):
    """Draw & lock a Speaking topic card onto the guest/student's active OpenSubmission."""
    import random
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không hợp lệ hoặc đã kết thúc.'}, status=403)
    if share.effective_handler_code != 'english_speaking':
        return JsonResponse({'ok': False, 'error': 'Học liệu mở này không phải Bài thi Nói.'}, status=400)

    ver = sub.resource_version or share.effective_version
    prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
    if not prompts:
        return JsonResponse({'ok': False, 'error': 'Chưa có phiếu đề nói nào.'}, status=400)

    snap = dict(sub.attempt_snapshot or {})
    cfg = dict((share.resource.config or {}) if share.resource_id else {})
    if not snap.get('drawn_prompt'):
        from lms.resources.handlers.english_speaking import resolve_speaking_mode
        speaking_mode = resolve_speaking_mode(cfg)
        selected_code = ''
        if request.content_type and 'application/json' in request.content_type:
            body = _parse_json_body(request) or {}
            selected_code = str(body.get('code') or body.get('prompt_id') or '').strip()
        else:
            selected_code = str(request.POST.get('code') or request.POST.get('prompt_id') or '').strip()

        chosen = None
        if speaking_mode == 'choose_code':
            if not selected_code:
                return JsonResponse({'ok': False, 'error': 'Vui lòng chọn 1 Mã đề trước khi xác nhận.'}, status=400)
            for idx, p in enumerate(prompts, start=1):
                pcode = (p.get('code') or f'DE{idx:02d}').upper()
                pid = str(p.get('id') or f'p{idx}')
                if selected_code.upper() == pcode or selected_code == pid:
                    chosen = dict(p)
                    chosen.setdefault('code', pcode)
                    break
            if chosen is None:
                return JsonResponse({'ok': False, 'error': f'Không tìm thấy mã đề "{selected_code}".'}, status=404)
        elif speaking_mode == 'fixed' or len(prompts) == 1:
            chosen = dict(prompts[0])
            chosen.setdefault('code', chosen.get('code') or 'DE01')
        else:
            c_idx = random.randrange(len(prompts))
            chosen = dict(prompts[c_idx])
            chosen.setdefault('code', chosen.get('code') or f'DE{c_idx + 1:02d}')

        snap['drawn_prompt'] = chosen
        snap['drawn_at'] = timezone.now().isoformat()
        sub.attempt_snapshot = snap
        sub.save(update_fields=['attempt_snapshot', 'updated_at'])

    ans = sub.answers or {}
    return JsonResponse({
        'ok': True,
        'drawn_prompt': snap['drawn_prompt'],
        'prep_seconds': int(snap.get('prep_seconds', cfg.get('prep_seconds', 60))),
        'speak_seconds': int(snap.get('speak_seconds', cfg.get('speak_seconds', 120))),
        'warn_seconds': int(snap.get('warn_seconds', cfg.get('warn_seconds', 15))),
        'outline_text': ans.get('outline_text', ''),
        'has_audio': bool(ans.get('audio_path')),
        'audio_url': reverse('lms:open_speaking_audio', args=[share.access_code, sub.id]),
    })


@require_POST
def open_api_speaking_upload(request, code):
    """Upload guest/student Speaking audio recording + outline_text for an active OpenSubmission."""
    from lms.services.storage import AUDIO_ALLOWED_EXTS, MAX_AUDIO_UPLOAD_BYTES, save_uploaded_private_file

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không còn mở.'}, status=403)

    audio_file = request.FILES.get('audio')
    if not audio_file or getattr(audio_file, 'size', 0) < 64:
        return JsonResponse({'ok': False, 'error': 'Bản ghi âm rỗng hoặc không hợp lệ.'}, status=400)

    raw_ctype = (getattr(audio_file, 'content_type', '') or '').lower().split(';', 1)[0].strip()
    if not os.path.splitext(audio_file.name or '')[1]:
        if 'mp4' in raw_ctype or 'm4a' in raw_ctype or 'aac' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.m4a'
        elif 'ogg' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.ogg'
        elif 'wav' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.wav'
        else:
            audio_file.name = f'open_spk_{sub.id}.webm'

    ext_final = os.path.splitext(audio_file.name)[1].lower()
    mime_by_ext = {'.webm': 'audio/webm', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.ogg': 'audio/ogg', '.wav': 'audio/wav', '.mp3': 'audio/mpeg'}
    clean_mime = mime_by_ext.get(ext_final) or 'audio/webm'

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking_open', f'share_{share.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': '; '.join(exc.messages)}, status=400)

    try:
        dur = max(0, int(round(float(request.POST.get('duration_sec') or 0))))
    except (TypeError, ValueError):
        dur = 0

    ans = dict(sub.answers or {})
    ans.update({
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': clean_mime,
        'duration_sec': dur,
        'outline_text': (request.POST.get('outline_text') or '').strip()[:8000],
        'audio_dsp': {
            'gain': request.POST.get('dsp_gain') or '1.5',
            'noise_filter': request.POST.get('dsp_noise_filter') != '0',
        },
    })
    sub.answers = ans
    sub.save(update_fields=['answers', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'duration_sec': dur,
        'audio_url': reverse('lms:open_speaking_audio', args=[share.access_code, sub.id]),
    })


@require_POST
def open_api_speaking_submit(request, code):
    """Finalize Open Access Speaking submission and queue it for teacher manual grading."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy phiên làm bài.'}, status=403)
    if sub.status != 'in_progress':
        return JsonResponse({'ok': True, 'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id])})
    if not (sub.answers or {}).get('audio_path'):
        return JsonResponse({'ok': False, 'error': 'Chưa có bản ghi âm được lưu.'}, status=400)

    data = _parse_json_body(request) or {}
    if 'outline_text' in data:
        ans = dict(sub.answers or {})
        ans['outline_text'] = str(data.get('outline_text') or '').strip()[:8000]
        sub.answers = ans

    now = timezone.now()
    dp = (sub.attempt_snapshot or {}).get('drawn_prompt') or {}
    sub.status = 'submitted'
    sub.submitted_at = now
    sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
    sub.progress_pct = Decimal('100.00')
    sub.needs_manual_grading = True
    sub.result_detail = {
        'summary': f'Bài nói: {dp.get("title") or "Speaking"} ({(sub.answers or {}).get("duration_sec", 0)}s) — chờ GV chấm',
    }
    sub.save()
    return JsonResponse({
        'ok': True,
        'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
    })


@require_GET
def open_speaking_audio(request, code, sub_id):
    """Stream Open Access Speaking audio inline (only to session owner cookie OR share's teacher)."""
    from lms.services.english_skills import stream_private_audio_response

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    cookie_sub = _get_active_cookie_submission(request, share)
    is_session_owner = bool(cookie_sub and cookie_sub.id == sub.id)
    is_teacher_owner = False
    if request.user.is_authenticated and is_lms_teacher(request.user):
        prof = get_profile(request.user)
        if request.user.is_superuser or (prof and share.owner_id == prof.id):
            is_teacher_owner = True

    if not (is_session_owner or is_teacher_owner):
        raise PermissionDenied('Bạn không có quyền nghe bản ghi âm này.')

    rel_path = ((sub.answers or {}).get('audio_path') or '').strip()
    if not rel_path:
        raise Http404('Chưa có tệp ghi âm.')
    abs_path = safe_resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp ghi âm.')
    return stream_private_audio_response(request, abs_path, mime_override=(sub.answers or {}).get('audio_mime') or '')


@require_POST
def open_api_listening_play_tick(request, code):
    """Server-enforced max_plays counter per Part for Open Access Listening."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không còn mở.'}, status=403)
    data = _parse_json_body(request) or {}
    part_id = str(data.get('part_id') or '').strip()
    parts = (sub.attempt_snapshot or {}).get('parts') or []
    part = next((p for p in parts if p.get('id') == part_id), None)
    if not part:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy Part.'}, status=404)

    max_plays = int(part.get('max_plays') or 0)
    ans = dict(sub.answers or {})
    counts = dict(ans.get('play_counts') or {})
    used = int(counts.get(part_id) or 0)
    if max_plays > 0 and used >= max_plays:
        return JsonResponse({
            'ok': False, 'allowed': False, 'used': used, 'max_plays': max_plays, 'remaining': 0,
            'error': f'Bạn đã nghe hết {max_plays}/{max_plays} lượt cho phép của {part["title"]}.',
        }, status=400)

    used += 1
    counts[part_id] = used
    ans['play_counts'] = counts
    sub.answers = ans
    sub.save(update_fields=['answers', 'updated_at'])
    return JsonResponse({
        'ok': True, 'allowed': True, 'used': used, 'max_plays': max_plays,
        'remaining': max(0, max_plays - used) if max_plays > 0 else -1,
    })


@require_GET
def open_listening_audio(request, code, part_id):
    """Stream Open Access Listening Part audio inline to active session holder or share owner."""
    from lms.services.english_skills import stream_private_audio_response

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    is_teacher_owner = False
    if request.user.is_authenticated and is_lms_teacher(request.user):
        prof = get_profile(request.user)
        if request.user.is_superuser or (prof and share.owner_id == prof.id):
            is_teacher_owner = True
    if not (sub or is_teacher_owner):
        raise PermissionDenied('Vui lòng check-in mã học liệu mở trước khi nghe.')
    if not is_teacher_owner and (sub.status != 'in_progress' or sub.is_expired_server_side(grace_seconds=5)):
        raise PermissionDenied('Phiên làm bài Nghe đã kết thúc hoặc bị khóa — không thể phát lại tệp âm thanh.')

    ver = (sub.resource_version if sub else None) or share.effective_version
    parts = ((sub.attempt_snapshot or {}).get('parts') if sub else None) or (((ver.payload or {}).get('parts') or []) if ver else [])
    part = next((p for p in parts if p.get('id') == part_id), None)
    if not part or not part.get('audio_path'):
        raise Http404('Part chưa có tệp nghe.')
    abs_path = safe_resolve_private_path(part['audio_path'])
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp nghe.')
    return stream_private_audio_response(request, abs_path)


@require_POST
def open_api_speaking_external_submit(request, code):
    """External audio file upload submit for QR Open Access Speaking (`external_upload` mode)."""
    from lms.resources.handlers.english_speaking import resolve_speaking_mode
    from lms.services.storage import AUDIO_ALLOWED_EXTS, MAX_AUDIO_UPLOAD_BYTES, save_uploaded_private_file

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return redirect('lms:open_share_checkin', code=share.access_code)

    cfg = dict((share.resource.config or {}) if share.resource_id else {})
    if resolve_speaking_mode(cfg) != 'external_upload':
        messages.error(request, 'Phiên thi Nói này yêu cầu ghi âm trực tiếp.')
        return redirect('lms:open_share_play', code=share.access_code)

    audio_file = request.FILES.get('audio_file')
    if not audio_file or getattr(audio_file, 'size', 0) < 64:
        messages.error(request, 'Vui lòng chọn tệp ghi âm hợp lệ (.mp3, .m4a, .wav, .ogg, .webm).')
        return redirect('lms:open_share_play', code=share.access_code)

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking_open', f'share_{share.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('lms:open_share_play', code=share.access_code)

    ver = sub.resource_version or share.effective_version
    prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
    sel_code = (request.POST.get('prompt_code') or '').strip().upper()
    chosen = prompts[0] if prompts else {'code': 'DE01', 'title': share.display_title, 'body': ''}
    for idx, p in enumerate(prompts, start=1):
        pcode = (p.get('code') or f'DE{idx:02d}').upper()
        if sel_code and (sel_code == pcode or sel_code == str(p.get('id') or '').upper()):
            chosen = dict(p)
            chosen.setdefault('code', pcode)
            break

    ext = os.path.splitext(orig_name)[1].lower()
    mime_by_ext = {'.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.webm': 'audio/webm', '.aac': 'audio/aac'}
    now = timezone.now()
    snap = dict(sub.attempt_snapshot or {})
    snap['drawn_prompt'] = chosen
    sub.attempt_snapshot = snap
    sub.answers = {
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': mime_by_ext.get(ext, 'audio/mpeg'),
        'duration_sec': 0,
        'outline_text': (request.POST.get('outline_text') or '').strip()[:8000],
        'upload_source': 'external_file',
    }
    sub.status = 'submitted'
    sub.submitted_at = now
    sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
    sub.progress_pct = Decimal('100.00')
    sub.needs_manual_grading = True
    sub.result_detail = {'summary': f'Nộp file nói ({orig_name}) — chờ GV chấm'}
    sub.save()
    return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)


@require_GET
def open_api_clock(request, code):
    """Lightweight authoritative server-clock sync endpoint for active Open Access QR sessions (zero page reload)."""
    from lms.services.time_control import build_clock_sync_payload

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        tok = (request.GET.get('token') or request.headers.get('X-LMS-Attempt-Token') or '').strip()
        if tok:
            sub = share.submissions.filter(session_token=tok).first()
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Phiên không tồn tại.'}, status=404)

    resp = JsonResponse(build_clock_sync_payload(sub))
    return apply_no_store_headers(resp)


@login_required
@require_POST
def open_share_extend_time(request, share_id):
    """Teacher action: live-extend exam time (+X minutes) for ALL active students in an OpenAccessShare."""
    from lms.services.time_control import extend_open_share_time

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'quiz'), pk=share_id)
    _require_share_owner(request.user, share)

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect('lms:open_share_detail', share_id=share.id)

    reopen_win = 15 if request.POST.get('reopen_expired') in ('1', 'on', 'true') else 0
    update_default = request.POST.get('update_default') in ('1', 'on', 'true')
    reason = (request.POST.get('reason') or '').strip()

    res = extend_open_share_time(
        share,
        add_minutes,
        acting_user=request.user,
        reason=reason,
        reopen_expired_within_minutes=reopen_win,
        update_share_default=update_default,
    )
    parts = [f'Đã gia hạn +{res["added_minutes"]} phút cho {res["updated_active"]} học sinh đang làm bài QR (tự động đồng bộ xuống máy HS).']
    if res['reopened_count']:
        parts.append(f'Mở lại {res["reopened_count"]} phiên vừa hết giờ.')
    if res['default_updated']:
        parts.append('Đã cập nhật thời lượng cho học sinh vào sau.')
    if res['close_at_extended']:
        parts.append('Đã tự động nới giờ đóng phiên QR.')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'message': ' '.join(parts), **res})
    messages.success(request, ' '.join(parts))
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_submission_extend_time(request, share_id, sub_id):
    """Teacher action: live-extend exam time (+X minutes) for ONE specific OpenSubmission."""
    from lms.services.time_control import extend_open_submission_time

    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect('lms:open_share_detail', share_id=share.id)

    reason = (request.POST.get('reason') or '').strip()
    ok, msg = extend_open_submission_time(sub, add_minutes, acting_user=request.user, reason=reason, reopen_expired=True)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': ok, 'message': msg, 'expires_at': sub.expires_at.isoformat() if sub.expires_at else None})
    if ok:
        messages.success(request, msg)
    else:
        messages.warning(request, msg)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_share_regen_code(request, share_id):
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    new_code = share.regenerate_code()
    messages.success(request, f'Đã đổi sang mã mới: {new_code} (mã & QR cũ không còn hiệu lực).')
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_GET
def open_share_export_xlsx(request, share_id=None):
    """Export filtered Open Access submissions (single share or all teacher's shares) to .xlsx."""
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xuất Excel.')
    profile = get_profile(request.user)

    if share_id is not None:
        share = get_object_or_404(OpenAccessShare, pk=share_id)
        _require_share_owner(request.user, share)
        base_qs = share.submissions.select_related('share', 'profile__user')
        title = f'[{share.access_code}] {share.display_title}'
        fname = f'Diem_HocLieuMo_{share.access_code}.xlsx'
    else:
        shares_qs = OpenAccessShare.objects.all() if request.user.is_superuser else OpenAccessShare.objects.filter(owner=profile)
        base_qs = OpenSubmission.objects.filter(share__in=shares_qs).select_related('share', 'profile__user')
        title = 'TongHop_HocLieuMo'
        fname = 'Diem_HocLieuMo_TongHop.xlsx'

    filtered_qs = filter_open_submissions(base_qs, request.GET).order_by('-submitted_at', '-started_at', '-id')
    subs = deduplicate_open_submissions(list(filtered_qs[:2000]), mode=request.GET.get('dedup', 'all'))
    stats = compute_open_stats(subs)
    xlsx_bytes = export_open_submissions_xlsx(title, subs, stats)

    resp = HttpResponse(xlsx_bytes, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="{fname}"'
    return resp


@login_required
@require_POST
def open_submission_manual_grade(request, share_id, sub_id):
    """Teacher manually sets/updates score & feedback for an OpenSubmission (e.g., Essay / Assignment)."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    try:
        val = Decimal(str(request.POST.get('score', ''))).quantize(Decimal('0.01'))
    except Exception:
        messages.error(request, 'Điểm không hợp lệ.')
        return redirect('lms:open_share_detail', share_id=share.id)
    if val < 0 or val > share.max_score:
        messages.error(request, f'Điểm phải nằm trong [0, {share.max_score}].')
        return redirect('lms:open_share_detail', share_id=share.id)

    sub.score = val
    sub.max_score = share.max_score
    sub.status = 'graded'
    sub.needs_manual_grading = False
    det = dict(sub.result_detail or {})
    det['teacher_feedback'] = (request.POST.get('feedback') or '').strip()[:500]
    det['graded_by'] = request.user.username
    sub.result_detail = det
    sub.save(update_fields=['score', 'max_score', 'status', 'needs_manual_grading', 'result_detail', 'updated_at'])
    messages.success(request, f'Đã lưu điểm {val}/{share.max_score} cho {sub.full_name}.')
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_submission_delete(request, share_id, sub_id):
    """Remove a spam or test OpenSubmission row."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)
    name = sub.full_name
    sub.delete()
    messages.info(request, f'Đã xóa lượt làm bài của "{name}".')
    nxt = (request.POST.get('next') or '').strip()
    if nxt.startswith('/lms/'):
        return redirect(nxt)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_share_sync_source_policy(request, share_id):
    """Explicitly sync anti-cheat & timing defaults from the source Resource into this OpenAccessShare."""
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'quiz', 'pinned_version'), pk=share_id)
    _require_share_owner(request.user, share)
    defaults = normalize_open_share_defaults(resource=share.resource, quiz=share.quiz)
    share.time_limit_minutes = defaults['time_limit_minutes']
    share.require_fullscreen = defaults['require_fullscreen']
    share.lockdown_anti_inspect = defaults['lockdown_anti_inspect']
    share.max_tab_switches = defaults['max_tab_switches']
    share.save(update_fields=['time_limit_minutes', 'require_fullscreen', 'lockdown_anti_inspect', 'max_tab_switches', 'updated_at'])
    messages.success(request, 'Đã đồng bộ đầy đủ cấu hình chống gian lận & thời gian từ học liệu gốc.')
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_share_toggle_publish_scores(request, share_id):
    """Toggle or set 4-level publication policy for THIS specific OpenAccessShare (QR session) only — never affects root Quiz/Resource."""
    from django.utils.http import url_has_allowed_host_and_scheme
    from lms.services.scoring import REVIEW_POLICY_META

    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)

    req_policy = (request.POST.get('review_policy') or '').strip()
    if req_policy in ('never', 'score_only', 'after_due', 'after_submit', 'inherit'):
        target_policy = '' if req_policy == 'inherit' else req_policy
        share.set_review_policy(target_policy)
        if target_policy == '':
            eff_code, _ = share.effective_review_policy()
            lbl = REVIEW_POLICY_META.get(eff_code, {}).get('label', eff_code)
            messages.info(request, f'Phiên QR [{share.access_code}] đã chuyển về kế thừa mặc định Đề gốc ({lbl}).')
        elif target_policy == 'never':
            messages.warning(request, f'Đã KHÓA điểm & đáp án riêng cho phiên QR [{share.access_code}].')
        else:
            lbl = REVIEW_POLICY_META.get(target_policy, {}).get('label', target_policy)
            messages.success(request, f'Đã chuyển chế độ công bố phiên QR [{share.access_code}] → {lbl}.')
    else:
        explicit = (request.POST.get('publish') or '').strip()
        if explicit in ('1', 'true', 'on'):
            new_state = True
        elif explicit in ('0', 'false', 'off'):
            new_state = False
        else:
            new_state = not share.show_result_after_submit

        share.show_result_after_submit = new_state
        if not new_state:
            if share.effective_handler_code == 'quiz':
                share.review_policy = 'never'
        elif share.review_policy == 'never':
            share.review_policy = 'score_only'
        share.save(update_fields=['show_result_after_submit', 'review_policy', 'updated_at'])
        if new_state:
            messages.success(request, f'Đã CÔNG BỐ điểm cho phiên QR [{share.access_code}] ({share.display_title}).')
        else:
            messages.warning(request, f'Đã KHÓA CÔNG BỐ điểm cho phiên QR [{share.access_code}] (học sinh xem biên nhận tạm ẩn điểm).')

    nxt = (request.POST.get('next') or '').strip()
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_submission_unlock(request, share_id, sub_id):
    """Clear anti-cheat warnings (confirmed technical glitch) & unlock a locked OpenSubmission for retry."""
    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)
    was_locked = (sub.status == 'locked')
    sub.violation_count = 0
    sub.cheat_flag = False
    sub.anti_cheat_events = [{
        'time': timezone.localtime().strftime('%H:%M:%S'),
        'event_type': 'teacher_unlocked',
        'detail': f'Giáo viên {request.user.username} xóa cảnh báo vi phạm (lỗi kỹ thuật)' + (' & mở khóa làm lại.' if was_locked else '.'),
    }]
    update_fields = ['violation_count', 'cheat_flag', 'anti_cheat_events', 'updated_at']
    if was_locked:
        sub.status = 'expired'
        update_fields.append('status')
    sub.save(update_fields=update_fields)
    if was_locked:
        messages.success(request, f'Đã xóa vi phạm & mở khóa cho "{sub.full_name}" — học sinh có thể vào làm lượt mới.')
    else:
        messages.success(request, f'Đã xóa cảnh báo vi phạm cho "{sub.full_name}".')
    return redirect('lms:open_share_detail', share_id=share.id)


# ===========================================================================
# 3. OPEN ACCESS QR ENDPOINTS FOR ENGLISH SPEAKING & MULTI-PART LISTENING
# ===========================================================================

@require_POST
def open_api_speaking_draw(request, code):
    """Draw & lock a Speaking topic card onto the guest/student's active OpenSubmission."""
    import random
    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không hợp lệ hoặc đã kết thúc.'}, status=403)
    if share.effective_handler_code != 'english_speaking':
        return JsonResponse({'ok': False, 'error': 'Học liệu mở này không phải Bài thi Nói.'}, status=400)

    ver = sub.resource_version or share.effective_version
    prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
    if not prompts:
        return JsonResponse({'ok': False, 'error': 'Chưa có phiếu đề nói nào.'}, status=400)

    snap = dict(sub.attempt_snapshot or {})
    cfg = dict((share.resource.config or {}) if share.resource_id else {})
    if not snap.get('drawn_prompt'):
        from lms.resources.handlers.english_speaking import resolve_speaking_mode
        speaking_mode = resolve_speaking_mode(cfg)
        selected_code = ''
        if request.content_type and 'application/json' in request.content_type:
            body = _parse_json_body(request) or {}
            selected_code = str(body.get('code') or body.get('prompt_id') or '').strip()
        else:
            selected_code = str(request.POST.get('code') or request.POST.get('prompt_id') or '').strip()

        chosen = None
        if speaking_mode == 'choose_code':
            if not selected_code:
                return JsonResponse({'ok': False, 'error': 'Vui lòng chọn 1 Mã đề trước khi xác nhận.'}, status=400)
            for idx, p in enumerate(prompts, start=1):
                pcode = (p.get('code') or f'DE{idx:02d}').upper()
                pid = str(p.get('id') or f'p{idx}')
                if selected_code.upper() == pcode or selected_code == pid:
                    chosen = dict(p)
                    chosen.setdefault('code', pcode)
                    break
            if chosen is None:
                return JsonResponse({'ok': False, 'error': f'Không tìm thấy mã đề "{selected_code}".'}, status=404)
        elif speaking_mode == 'fixed' or len(prompts) == 1:
            chosen = dict(prompts[0])
            chosen.setdefault('code', chosen.get('code') or 'DE01')
        else:
            c_idx = random.randrange(len(prompts))
            chosen = dict(prompts[c_idx])
            chosen.setdefault('code', chosen.get('code') or f'DE{c_idx + 1:02d}')

        snap['drawn_prompt'] = chosen
        snap['drawn_at'] = timezone.now().isoformat()
        sub.attempt_snapshot = snap
        sub.save(update_fields=['attempt_snapshot', 'updated_at'])

    ans = sub.answers or {}
    return JsonResponse({
        'ok': True,
        'drawn_prompt': snap['drawn_prompt'],
        'prep_seconds': int(snap.get('prep_seconds', cfg.get('prep_seconds', 60))),
        'speak_seconds': int(snap.get('speak_seconds', cfg.get('speak_seconds', 120))),
        'warn_seconds': int(snap.get('warn_seconds', cfg.get('warn_seconds', 15))),
        'outline_text': ans.get('outline_text', ''),
        'has_audio': bool(ans.get('audio_path')),
        'audio_url': reverse('lms:open_speaking_audio', args=[share.access_code, sub.id]),
    })


@require_POST
def open_api_speaking_upload(request, code):
    """Upload guest/student Speaking audio recording + outline_text for an active OpenSubmission."""
    from lms.services.storage import AUDIO_ALLOWED_EXTS, MAX_AUDIO_UPLOAD_BYTES, save_uploaded_private_file

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không còn mở.'}, status=403)

    audio_file = request.FILES.get('audio')
    if not audio_file or getattr(audio_file, 'size', 0) < 64:
        return JsonResponse({'ok': False, 'error': 'Bản ghi âm rỗng hoặc không hợp lệ.'}, status=400)

    raw_ctype = (getattr(audio_file, 'content_type', '') or '').lower().split(';', 1)[0].strip()
    if not os.path.splitext(audio_file.name or '')[1]:
        if 'mp4' in raw_ctype or 'm4a' in raw_ctype or 'aac' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.m4a'
        elif 'ogg' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.ogg'
        elif 'wav' in raw_ctype:
            audio_file.name = f'open_spk_{sub.id}.wav'
        else:
            audio_file.name = f'open_spk_{sub.id}.webm'

    ext_final = os.path.splitext(audio_file.name)[1].lower()
    mime_by_ext = {'.webm': 'audio/webm', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.ogg': 'audio/ogg', '.wav': 'audio/wav', '.mp3': 'audio/mpeg'}
    clean_mime = mime_by_ext.get(ext_final) or 'audio/webm'

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking_open', f'share_{share.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': '; '.join(exc.messages)}, status=400)

    try:
        dur = max(0, int(round(float(request.POST.get('duration_sec') or 0))))
    except (TypeError, ValueError):
        dur = 0

    ans = dict(sub.answers or {})
    ans.update({
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': clean_mime,
        'duration_sec': dur,
        'outline_text': (request.POST.get('outline_text') or '').strip()[:8000],
        'audio_dsp': {
            'gain': request.POST.get('dsp_gain') or '1.5',
            'noise_filter': request.POST.get('dsp_noise_filter') != '0',
        },
    })
    sub.answers = ans
    sub.save(update_fields=['answers', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'duration_sec': dur,
        'audio_url': reverse('lms:open_speaking_audio', args=[share.access_code, sub.id]),
    })


@require_POST
def open_api_speaking_submit(request, code):
    """Finalize Open Access Speaking submission and queue it for teacher manual grading."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy phiên làm bài.'}, status=403)
    if sub.status != 'in_progress':
        return JsonResponse({'ok': True, 'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id])})
    if not (sub.answers or {}).get('audio_path'):
        return JsonResponse({'ok': False, 'error': 'Chưa có bản ghi âm được lưu.'}, status=400)

    data = _parse_json_body(request) or {}
    if 'outline_text' in data:
        ans = dict(sub.answers or {})
        ans['outline_text'] = str(data.get('outline_text') or '').strip()[:8000]
        sub.answers = ans

    now = timezone.now()
    dp = (sub.attempt_snapshot or {}).get('drawn_prompt') or {}
    sub.status = 'submitted'
    sub.submitted_at = now
    sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
    sub.progress_pct = Decimal('100.00')
    sub.needs_manual_grading = True
    sub.result_detail = {
        'summary': f'Bài nói: {dp.get("title") or "Speaking"} ({(sub.answers or {}).get("duration_sec", 0)}s) — chờ GV chấm',
    }
    sub.save()
    return JsonResponse({
        'ok': True,
        'receipt_url': reverse('lms:open_share_receipt', args=[share.access_code, sub.id]),
    })


@require_GET
def open_speaking_audio(request, code, sub_id):
    """Stream Open Access Speaking audio inline (only to session owner cookie OR share's teacher)."""
    from lms.services.english_skills import stream_private_audio_response

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    cookie_sub = _get_active_cookie_submission(request, share)
    is_session_owner = bool(cookie_sub and cookie_sub.id == sub.id)
    is_teacher_owner = False
    if request.user.is_authenticated and is_lms_teacher(request.user):
        prof = get_profile(request.user)
        if request.user.is_superuser or (prof and share.owner_id == prof.id):
            is_teacher_owner = True

    if not (is_session_owner or is_teacher_owner):
        raise PermissionDenied('Bạn không có quyền nghe bản ghi âm này.')

    rel_path = ((sub.answers or {}).get('audio_path') or '').strip()
    if not rel_path:
        raise Http404('Chưa có tệp ghi âm.')
    abs_path = safe_resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp ghi âm.')
    return stream_private_audio_response(request, abs_path, mime_override=(sub.answers or {}).get('audio_mime') or '')


@require_POST
def open_api_listening_play_tick(request, code):
    """Server-enforced max_plays counter per Part for Open Access Listening."""
    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài không còn mở.'}, status=403)
    data = _parse_json_body(request) or {}
    part_id = str(data.get('part_id') or '').strip()
    parts = (sub.attempt_snapshot or {}).get('parts') or []
    part = next((p for p in parts if p.get('id') == part_id), None)
    if not part:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy Part.'}, status=404)

    max_plays = int(part.get('max_plays') or 0)
    ans = dict(sub.answers or {})
    counts = dict(ans.get('play_counts') or {})
    used = int(counts.get(part_id) or 0)
    if max_plays > 0 and used >= max_plays:
        return JsonResponse({
            'ok': False, 'allowed': False, 'used': used, 'max_plays': max_plays, 'remaining': 0,
            'error': f'Bạn đã nghe hết {max_plays}/{max_plays} lượt cho phép của {part["title"]}.',
        }, status=400)

    used += 1
    counts[part_id] = used
    ans['play_counts'] = counts
    sub.answers = ans
    sub.save(update_fields=['answers', 'updated_at'])
    return JsonResponse({
        'ok': True, 'allowed': True, 'used': used, 'max_plays': max_plays,
        'remaining': max(0, max_plays - used) if max_plays > 0 else -1,
    })


@require_GET
def open_listening_audio(request, code, part_id):
    """Stream Open Access Listening Part audio inline to active session holder or share owner."""
    from lms.services.english_skills import stream_private_audio_response

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    is_teacher_owner = False
    if request.user.is_authenticated and is_lms_teacher(request.user):
        prof = get_profile(request.user)
        if request.user.is_superuser or (prof and share.owner_id == prof.id):
            is_teacher_owner = True
    if not (sub or is_teacher_owner):
        raise PermissionDenied('Vui lòng check-in mã học liệu mở trước khi nghe.')
    if not is_teacher_owner and (sub.status != 'in_progress' or sub.is_expired_server_side(grace_seconds=5)):
        raise PermissionDenied('Phiên làm bài Nghe đã kết thúc hoặc bị khóa — không thể phát lại tệp âm thanh.')

    ver = (sub.resource_version if sub else None) or share.effective_version
    parts = ((sub.attempt_snapshot or {}).get('parts') if sub else None) or (((ver.payload or {}).get('parts') or []) if ver else [])
    part = next((p for p in parts if p.get('id') == part_id), None)
    if not part or not part.get('audio_path'):
        raise Http404('Part chưa có tệp nghe.')
    abs_path = safe_resolve_private_path(part['audio_path'])
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp nghe.')
    return stream_private_audio_response(request, abs_path)


@require_POST
def open_api_speaking_external_submit(request, code):
    """External audio file upload submit for QR Open Access Speaking (`external_upload` mode)."""
    from lms.resources.handlers.english_speaking import resolve_speaking_mode
    from lms.services.storage import AUDIO_ALLOWED_EXTS, MAX_AUDIO_UPLOAD_BYTES, save_uploaded_private_file

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'pinned_version'), access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub or sub.status != 'in_progress':
        return redirect('lms:open_share_checkin', code=share.access_code)

    cfg = dict((share.resource.config or {}) if share.resource_id else {})
    if resolve_speaking_mode(cfg) != 'external_upload':
        messages.error(request, 'Phiên thi Nói này yêu cầu ghi âm trực tiếp.')
        return redirect('lms:open_share_play', code=share.access_code)

    audio_file = request.FILES.get('audio_file')
    if not audio_file or getattr(audio_file, 'size', 0) < 64:
        messages.error(request, 'Vui lòng chọn tệp ghi âm hợp lệ (.mp3, .m4a, .wav, .ogg, .webm).')
        return redirect('lms:open_share_play', code=share.access_code)

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking_open', f'share_{share.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('lms:open_share_play', code=share.access_code)

    ver = sub.resource_version or share.effective_version
    prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
    sel_code = (request.POST.get('prompt_code') or '').strip().upper()
    chosen = prompts[0] if prompts else {'code': 'DE01', 'title': share.display_title, 'body': ''}
    for idx, p in enumerate(prompts, start=1):
        pcode = (p.get('code') or f'DE{idx:02d}').upper()
        if sel_code and (sel_code == pcode or sel_code == str(p.get('id') or '').upper()):
            chosen = dict(p)
            chosen.setdefault('code', pcode)
            break

    ext = os.path.splitext(orig_name)[1].lower()
    mime_by_ext = {'.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.webm': 'audio/webm', '.aac': 'audio/aac'}
    now = timezone.now()
    snap = dict(sub.attempt_snapshot or {})
    snap['drawn_prompt'] = chosen
    sub.attempt_snapshot = snap
    sub.answers = {
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': mime_by_ext.get(ext, 'audio/mpeg'),
        'duration_sec': 0,
        'outline_text': (request.POST.get('outline_text') or '').strip()[:8000],
        'upload_source': 'external_file',
    }
    sub.status = 'submitted'
    sub.submitted_at = now
    sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
    sub.progress_pct = Decimal('100.00')
    sub.needs_manual_grading = True
    sub.result_detail = {'summary': f'Nộp file nói ({orig_name}) — chờ GV chấm'}
    sub.save()
    return redirect('lms:open_share_receipt', code=share.access_code, sub_id=sub.id)


@require_GET
def open_api_clock(request, code):
    """Lightweight authoritative server-clock sync endpoint for active Open Access QR sessions (zero page reload)."""
    from lms.services.time_control import build_clock_sync_payload

    share = get_object_or_404(OpenAccessShare, access_code__iexact=code.strip().upper())
    sub = _get_active_cookie_submission(request, share)
    if not sub:
        tok = (request.GET.get('token') or request.headers.get('X-LMS-Attempt-Token') or '').strip()
        if tok:
            sub = share.submissions.filter(session_token=tok).first()
    if not sub:
        return JsonResponse({'ok': False, 'error': 'Phiên không tồn tại.'}, status=404)

    resp = JsonResponse(build_clock_sync_payload(sub))
    return apply_no_store_headers(resp)


@login_required
@require_POST
def open_share_extend_time(request, share_id):
    """Teacher action: live-extend exam time (+X minutes) for ALL active students in an OpenAccessShare."""
    from lms.services.time_control import extend_open_share_time

    share = get_object_or_404(OpenAccessShare.objects.select_related('resource', 'quiz'), pk=share_id)
    _require_share_owner(request.user, share)

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect('lms:open_share_detail', share_id=share.id)

    reopen_win = 15 if request.POST.get('reopen_expired') in ('1', 'on', 'true') else 0
    update_default = request.POST.get('update_default') in ('1', 'on', 'true')
    reason = (request.POST.get('reason') or '').strip()

    res = extend_open_share_time(
        share,
        add_minutes,
        acting_user=request.user,
        reason=reason,
        reopen_expired_within_minutes=reopen_win,
        update_share_default=update_default,
    )
    parts = [f'Đã gia hạn +{res["added_minutes"]} phút cho {res["updated_active"]} học sinh đang làm bài QR (tự động đồng bộ xuống máy HS).']
    if res['reopened_count']:
        parts.append(f'Mở lại {res["reopened_count"]} phiên vừa hết giờ.')
    if res['default_updated']:
        parts.append('Đã cập nhật thời lượng cho học sinh vào sau.')
    if res['close_at_extended']:
        parts.append('Đã tự động nới giờ đóng phiên QR.')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'message': ' '.join(parts), **res})
    messages.success(request, ' '.join(parts))
    return redirect('lms:open_share_detail', share_id=share.id)


@login_required
@require_POST
def open_submission_extend_time(request, share_id, sub_id):
    """Teacher action: live-extend exam time (+X minutes) for ONE specific OpenSubmission."""
    from lms.services.time_control import extend_open_submission_time

    share = get_object_or_404(OpenAccessShare, pk=share_id)
    _require_share_owner(request.user, share)
    sub = get_object_or_404(OpenSubmission, pk=sub_id, share=share)

    try:
        add_minutes = int(request.POST.get('add_minutes') or 0)
    except (TypeError, ValueError):
        add_minutes = 0
    if add_minutes < 1 or add_minutes > 180:
        messages.error(request, 'Số phút gia hạn phải từ 1 đến 180 phút.')
        return redirect('lms:open_share_detail', share_id=share.id)

    reason = (request.POST.get('reason') or '').strip()
    ok, msg = extend_open_submission_time(sub, add_minutes, acting_user=request.user, reason=reason, reopen_expired=True)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': ok, 'message': msg, 'expires_at': sub.expires_at.isoformat() if sub.expires_at else None})
    if ok:
        messages.success(request, msg)
    else:
        messages.warning(request, msg)
    return redirect('lms:open_share_detail', share_id=share.id)
