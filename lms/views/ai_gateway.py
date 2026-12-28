"""Personal AI Key Vault, Granular Sharing, Model-Force Control Panel, Live Model Refresh & AI APIs."""

import json
import os

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from lms.models.ai_gateway import (
    AI_KEY_SHARE_MODE_CHOICES,
    AiGatewaySetting,
    AiRequestLog,
    GEMINI_STT_MODEL_CHOICES,
    GEMINI_TEXT_MODEL_CHOICES,
    GEMINI_TTS_MODEL_CHOICES,
    GEMINI_TTS_VOICE_CHOICES,
    UserAiApiKey,
)
from lms.models.course import Classroom
from lms.permissions import is_lms_admin, is_lms_teacher
from lms.services.ai_gateway import (
    PROTOCOL_VERSION,
    ai_evaluate_speaking,
    ai_ocr_image,
    ai_test_connection,
    ai_text_to_speech,
    ai_transcribe_audio,
    delete_user_gemini_api_key,
    fetch_live_gemini_models,
    get_builtin_model_catalog,
    get_user_api_key_status,
    list_ai_task_handlers,
    resolve_api_key_for_user,
    set_user_gemini_api_key,
)


from lms.services.ai_gateway.tasks import AI_TASK_PROMPT_META, DEFAULT_AI_TASK_PROMPTS

User = get_user_model()
ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
ALLOWED_AUDIO_EXTS = {'.mp3', '.wav', '.m4a', '.ogg', '.webm', '.aac', '.flac', '.mp4'}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_AUDIO_BYTES = 25 * 1024 * 1024


def _check_ai_caller(request):
    """Strict RBAC + Key Isolation check:
    - Admin: allowed (uses own key or explicitly shared key).
    - Teacher: allowed if `allow_teachers=True` (uses own key or explicitly shared key).
    - Student: ONLY allowed if a key owner EXPLICITLY shared their key with this student (user/group/classroom).
    """
    if is_lms_admin(request.user):
        return True, ''
    cfg = AiGatewaySetting.get_cached()
    if is_lms_teacher(request.user):
        if cfg.get('allow_teachers', True):
            return True, ''
        return False, 'Quản trị viên hiện đang tắt quyền sử dụng AI cho giáo viên.'
    # Student / regular user: strictly blocked unless explicitly granted a shared key
    resolved = resolve_api_key_for_user(request.user)
    if resolved['api_key'] and resolved['source'] == 'shared_key':
        return True, ''
    return False, 'Bạn chưa được cấp quyền sử dụng AI Gateway (cần được giáo viên/quản trị chia sẻ khóa API).'


def _read_uploaded_file(uploaded_file, *, allowed_exts, max_bytes, label):
    if not uploaded_file:
        return None, '', '', f'Vui lòng chọn tệp {label}.'
    fname = os.path.basename(getattr(uploaded_file, 'name', '') or f'upload.{label}')
    ext = os.path.splitext(fname)[1].lower()
    if ext not in allowed_exts:
        return None, '', '', f'Định dạng "{ext or "(trống)"}" không hợp lệ. Chấp nhận: {", ".join(sorted(allowed_exts))}.'
    if uploaded_file.size and uploaded_file.size > max_bytes:
        return None, '', '', f'Dung lượng tệp vượt quá {max_bytes // (1024 * 1024)} MB.'
    raw = uploaded_file.read()
    if len(raw) > max_bytes:
        return None, '', '', f'Dung lượng tệp vượt quá {max_bytes // (1024 * 1024)} MB.'
    if not raw:
        return None, '', '', 'Tệp tải lên rỗng (0 byte).'
    mime = getattr(uploaded_file, 'content_type', '') or ''
    return raw, mime, fname, ''


def _clean_model_id(raw_val):
    val = (raw_val or '').strip()[:80]
    if not val:
        return ''
    # Allow canonical Gemini / Gemma model identifiers only
    import re
    if not re.fullmatch(r'[A-Za-z0-9._-]+', val):
        return ''
    return val


@login_required
def ai_gateway_settings(request):
    """Per-user AI Studio Key Vault, Sharing Rules, Model-Force Selector & Admin Site Settings."""
    is_admin = is_lms_admin(request.user)
    is_teacher = is_lms_teacher(request.user)
    if not (is_admin or is_teacher):
        return HttpResponseForbidden('Chỉ Quản trị viên hoặc Giáo viên mới có quyền truy cập trang cấu hình AI Studio.')

    setting = AiGatewaySetting.get_solo()
    user_key, _ = UserAiApiKey.objects.get_or_create(owner=request.user)

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()

        if action == 'save_my_key':
            raw_key = (request.POST.get('api_key') or '').strip()
            try:
                rec = set_user_gemini_api_key(request.user, raw_key)
                messages.success(
                    request,
                    f'Đã mã hóa Fernet và lưu API Key cá nhân ({rec.masked_key}) cho tài khoản "{request.user.username}". '
                    'Mặc định chỉ riêng bạn được dùng khóa này.',
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect('lms:ai_gateway_settings')

        if action == 'delete_my_key':
            if delete_user_gemini_api_key(request.user):
                messages.warning(request, 'Đã xóa API Key cá nhân của bạn và tự động thu hồi mọi chia sẻ.')
            else:
                messages.info(request, 'Tài khoản của bạn chưa có API Key cá nhân nào để xóa.')
            return redirect('lms:ai_gateway_settings')

        if action == 'save_sharing':
            share_mode = (request.POST.get('share_mode') or 'private').strip()
            if share_mode not in ('private', 'shared'):
                share_mode = 'private'
            user_key.is_active = request.POST.get('is_active') in ('1', 'on', 'true')
            user_key.share_mode = share_mode
            user_key.save(update_fields=['is_active', 'share_mode', 'updated_at'])

            if share_mode == 'shared':
                raw_uids = request.POST.getlist('shared_users')
                raw_gids = request.POST.getlist('shared_groups')
                raw_cids = request.POST.getlist('shared_classrooms')
                # Also accept comma/newline-separated usernames for quick entry
                extra_usernames = [
                    u.strip()
                    for u in (request.POST.get('shared_usernames_text') or '').replace(',', '\n').splitlines()
                    if u.strip()
                ]
                uid_ints = [int(x) for x in raw_uids if str(x).isdigit()]
                target_users = User.objects.filter(
                    Q(id__in=uid_ints) | Q(username__in=extra_usernames)
                ).exclude(id=request.user.id).distinct()
                user_key.shared_users.set(target_users)

                gid_ints = [int(x) for x in raw_gids if str(x).isdigit()]
                user_key.shared_groups.set(Group.objects.filter(id__in=gid_ints))

                cid_ints = [int(x) for x in raw_cids if str(x).isdigit()]
                if is_admin:
                    allowed_cls = Classroom.objects.filter(id__in=cid_ints)
                else:
                    allowed_cls = Classroom.objects.filter(
                        id__in=cid_ints,
                        enrollments__profile__user=request.user,
                        enrollments__role__in=['teacher', 'ta'],
                        enrollments__status='active',
                    ).distinct()
                user_key.shared_classrooms.set(allowed_cls)
                messages.success(
                    request,
                    f'Đã cập nhật quyền chia sẻ API Key: {target_users.count()} tài khoản, '
                    f'{user_key.shared_groups.count()} nhóm, {user_key.shared_classrooms.count()} lớp học.',
                )
            else:
                user_key.shared_users.clear()
                user_key.shared_groups.clear()
                user_key.shared_classrooms.clear()
                messages.success(request, 'Đã chuyển API Key sang chế độ riêng tư (chỉ riêng bạn sử dụng).')
            return redirect('lms:ai_gateway_settings')

        if action == 'save_model_force':
            user_key.force_model_ocr = _clean_model_id(request.POST.get('force_model_ocr'))
            user_key.force_model_stt = _clean_model_id(request.POST.get('force_model_stt'))
            user_key.force_model_speaking_eval = _clean_model_id(request.POST.get('force_model_speaking_eval'))
            user_key.force_model_tts = _clean_model_id(request.POST.get('force_model_tts'))
            user_key.force_model_general = _clean_model_id(request.POST.get('force_model_general'))
            tts_v = (request.POST.get('tts_voice') or '').strip()
            if tts_v == '' or tts_v in {c[0] for c in GEMINI_TTS_VOICE_CHOICES}:
                user_key.tts_voice = tts_v
            user_key.save(update_fields=[
                'force_model_ocr',
                'force_model_stt',
                'force_model_speaking_eval',
                'force_model_tts',
                'force_model_general',
                'tts_voice',
                'updated_at',
            ])
            messages.success(request, 'Đã lưu cấu hình Model-Force cá nhân cho các tác vụ AI.')
            return redirect('lms:ai_gateway_settings')

        if action == 'save_task_prompts':
            valid_codes = {m['task_type'] for m in AI_TASK_PROMPT_META}
            new_prompts = {}
            for code in valid_codes:
                val = (request.POST.get(f'prompt_{code}') or '').strip()
                if val and val != DEFAULT_AI_TASK_PROMPTS.get(code, '').strip():
                    new_prompts[code] = val[:12000]
            if is_admin and request.POST.get('save_as_site_default') in ('1', 'on', 'true'):
                setting.task_prompts_json = new_prompts
                setting.updated_by = request.user
                setting.save()
                messages.success(request, 'Đã lưu cấu hình Prompt làm mặc định toàn hệ thống cho các tác vụ AI.')
            else:
                user_key.task_prompts_json = new_prompts
                user_key.save(update_fields=['task_prompts_json', 'updated_at'])
                messages.success(request, 'Đã lưu cấu hình Prompt cá nhân cho các tác vụ AI.')
            return redirect('lms:ai_gateway_settings')

        if action == 'reset_task_prompts':
            scope = (request.POST.get('scope') or 'personal').strip()
            if scope == 'site' and is_admin:
                setting.task_prompts_json = {}
                setting.updated_by = request.user
                setting.save()
                messages.info(request, 'Đã khôi phục toàn bộ Prompt mặc định toàn hệ thống về chuẩn gốc.')
            else:
                user_key.task_prompts_json = {}
                user_key.save(update_fields=['task_prompts_json', 'updated_at'])
                messages.info(request, 'Đã khôi phục toàn bộ Prompt cá nhân về mặc định.')
            return redirect('lms:ai_gateway_settings')

        if action == 'save_site_settings':
            if not is_admin:
                return HttpResponseForbidden('Chỉ Quản trị viên mới được sửa cấu hình AI toàn hệ thống.')
            setting.enabled = request.POST.get('enabled') in ('1', 'on', 'true')
            setting.allow_teachers = request.POST.get('allow_teachers') in ('1', 'on', 'true')
            text_m = _clean_model_id(request.POST.get('default_text_model'))
            if text_m:
                setting.default_text_model = text_m
            stt_m = _clean_model_id(request.POST.get('default_stt_model'))
            if stt_m:
                setting.default_stt_model = stt_m
            tts_m = _clean_model_id(request.POST.get('default_tts_model'))
            if tts_m:
                setting.default_tts_model = tts_m
            tts_v = (request.POST.get('default_tts_voice') or '').strip()
            if tts_v in {c[0] for c in GEMINI_TTS_VOICE_CHOICES}:
                setting.default_tts_voice = tts_v
            try:
                setting.timeout_seconds = int(request.POST.get('timeout_seconds') or 90)
            except ValueError:
                pass
            try:
                setting.rate_limit_per_min = int(request.POST.get('rate_limit_per_min') or 15)
            except ValueError:
                pass
            try:
                setting.max_daily_calls = int(request.POST.get('max_daily_calls') or 500)
            except ValueError:
                pass
            setting.updated_by = request.user
            setting.save()
            messages.success(request, 'Đã lưu cấu hình AI Gateway toàn hệ thống.')
            return redirect('lms:ai_gateway_settings')

    # Build model catalog for Model-Force dropdowns (live refreshed list merged with built-in defaults)
    live_models = list(user_key.cached_models_json or [])
    if not live_models:
        live_models = get_builtin_model_catalog()

    def _options_for(cats, current_val):
        opts = [m for m in live_models if m.get('category') in cats]
        if not opts:
            opts = list(live_models)
        ids = {m['id'] for m in opts}
        if current_val and current_val not in ids:
            opts = [{'id': current_val, 'display_name': f'{current_val} (đang chọn)', 'category': 'custom'}] + opts
        return opts

    today_start = timezone.localtime(timezone.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    today_calls = AiRequestLog.objects.filter(created_at__gte=today_start, status='ok').count()

    # Audit logs: Admin sees all; Teacher sees ONLY their own calls OR calls using their shared API key
    log_task = (request.GET.get('log_task') or '').strip()
    log_status = (request.GET.get('log_status') or '').strip()
    log_q = (request.GET.get('log_q') or '').strip()

    log_qs = AiRequestLog.objects.select_related('user', 'key_owner')
    if is_admin:
        available_classrooms = list(Classroom.objects.filter(is_archived=False).order_by('name')[:100])
    else:
        log_qs = log_qs.filter(Q(user=request.user) | Q(key_owner=request.user))
        available_classrooms = list(
            Classroom.objects.filter(
                is_archived=False,
                enrollments__profile__user=request.user,
                enrollments__role__in=['teacher', 'ta'],
                enrollments__status='active',
            ).distinct().order_by('name')
        )
    if log_task:
        log_qs = log_qs.filter(task_type=log_task)
    if log_status:
        log_qs = log_qs.filter(status=log_status)
    if log_q:
        log_qs = log_qs.filter(
            Q(response_text__icontains=log_q)
            | Q(error_message__icontains=log_q)
            | Q(model_name__icontains=log_q)
            | Q(user__username__icontains=log_q)
            | Q(source_ref__icontains=log_q)
        )
    recent_logs = list(log_qs[:50])

    available_groups = list(Group.objects.all().order_by('name'))
    shared_users_list = list(user_key.shared_users.all().order_by('username'))
    shared_group_ids = set(user_key.shared_groups.values_list('id', flat=True))
    shared_classroom_ids = set(user_key.shared_classrooms.values_list('id', flat=True))

    user_prompts_map = dict(user_key.task_prompts_json or {})
    site_prompts_map = dict(setting.task_prompts_json or {})
    task_prompt_items = []
    for meta in AI_TASK_PROMPT_META:
        tcode = meta['task_type']
        if user_prompts_map.get(tcode):
            val = user_prompts_map[tcode]
            source_tag = 'personal'
        elif site_prompts_map.get(tcode):
            val = site_prompts_map[tcode]
            source_tag = 'site'
        else:
            val = DEFAULT_AI_TASK_PROMPTS.get(tcode, '')
            source_tag = 'builtin'
        task_prompt_items.append({
            **meta,
            'value': val,
            'default_value': DEFAULT_AI_TASK_PROMPTS.get(tcode, ''),
            'source_tag': source_tag,
        })

    return render(request, 'lms/ai_gateway/settings.html', {
        'title': 'AI Studio Gateway — Khóa API cá nhân, Chia sẻ & Model-Force',
        'is_admin': is_admin,
        'setting': setting,
        'user_key': user_key,
        'key_status': get_user_api_key_status(request.user),
        'share_mode_choices': AI_KEY_SHARE_MODE_CHOICES,
        'shared_users_list': shared_users_list,
        'shared_usernames_csv': ', '.join(u.username for u in shared_users_list),
        'available_groups': available_groups,
        'shared_group_ids': shared_group_ids,
        'available_classrooms': available_classrooms,
        'shared_classroom_ids': shared_classroom_ids,
        'ocr_model_options': _options_for({'text_vision'}, user_key.force_model_ocr),
        'stt_model_options': _options_for({'stt', 'text_vision'}, user_key.force_model_stt),
        'eval_model_options': _options_for({'text_vision'}, user_key.force_model_speaking_eval),
        'tts_model_options': _options_for({'tts'}, user_key.force_model_tts),
        'general_model_options': _options_for({'text_vision'}, user_key.force_model_general),
        'protocol_version': PROTOCOL_VERSION,
        'registered_tasks': list_ai_task_handlers(),
        'text_model_choices': GEMINI_TEXT_MODEL_CHOICES,
        'stt_model_choices': GEMINI_STT_MODEL_CHOICES,
        'tts_model_choices': GEMINI_TTS_MODEL_CHOICES,
        'tts_voice_choices': GEMINI_TTS_VOICE_CHOICES,
        'today_calls': today_calls,
        'recent_logs': recent_logs,
        'log_task': log_task,
        'log_status': log_status,
        'log_q': log_q,
        'task_prompt_items': task_prompt_items,
    })


def _can_access_ai_log(user, log_obj):
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if is_lms_admin(user):
        return True
    return log_obj.user_id == user.id or log_obj.key_owner_id == user.id


@login_required
@require_GET
def api_ai_gateway_log_detail(request, log_id):
    """Return full request payload & response data for an authorized AiRequestLog entry."""
    log_obj = get_object_or_404(AiRequestLog.objects.select_related('user', 'key_owner'), pk=log_id)
    if not _can_access_ai_log(request.user, log_obj):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Bạn không có quyền xem nhật ký này.'}, status=403)

    input_media_url = reverse('lms:ai_gateway_log_media', args=[log_obj.id, 'input']) if log_obj.input_file_path else ''
    output_media_url = reverse('lms:ai_gateway_log_media', args=[log_obj.id, 'output']) if log_obj.output_file_path else ''

    return JsonResponse({
        'ok': True,
        'log': {
            'id': log_obj.id,
            'request_id': log_obj.request_id,
            'task_type': log_obj.task_type,
            'model_name': log_obj.model_name,
            'user': log_obj.user.username if log_obj.user else '—',
            'key_owner': log_obj.key_owner.username if log_obj.key_owner else '—',
            'status': log_obj.status,
            'status_display': log_obj.get_status_display(),
            'latency_ms': log_obj.latency_ms,
            'input_tokens': log_obj.input_tokens,
            'output_tokens': log_obj.output_tokens,
            'total_tokens': log_obj.total_tokens,
            'source_ref': log_obj.source_ref,
            'error_code': log_obj.error_code,
            'error_message': log_obj.error_message,
            'created_at': timezone.localtime(log_obj.created_at).strftime('%d/%m/%Y %H:%M:%S'),
            'request_payload': log_obj.request_payload or {},
            'response_text': log_obj.response_text or '',
            'response_data': log_obj.response_data or {},
            'input_file_name': log_obj.input_file_name or '',
            'input_file_mime': log_obj.input_file_mime or '',
            'input_media_url': input_media_url,
            'output_file_mime': log_obj.output_file_mime or '',
            'output_media_url': output_media_url,
        },
    })


@login_required
@require_GET
def ai_gateway_log_media(request, log_id, side):
    """Serve saved private input (image/audio) or output (TTS WAV) media from history with strict RBAC."""
    from lms.services.storage import build_private_file_response, safe_resolve_private_path

    log_obj = get_object_or_404(AiRequestLog, pk=log_id)
    if not _can_access_ai_log(request.user, log_obj):
        return HttpResponseForbidden('Bạn không có quyền truy cập tệp lịch sử AI này.')

    if side == 'input':
        rel_path = (log_obj.input_file_path or '').strip()
        mime = log_obj.input_file_mime or None
        fname = log_obj.input_file_name or f'ai_input_{log_obj.id}'
    elif side == 'output':
        rel_path = (log_obj.output_file_path or '').strip()
        mime = log_obj.output_file_mime or 'audio/wav'
        fname = f'ai_output_{log_obj.id}.wav'
    else:
        raise Http404('Loại tệp không hợp lệ.')

    if not rel_path:
        raise Http404('Lượt gọi này không có tệp đính kèm.')
    try:
        abs_path = safe_resolve_private_path(rel_path)
    except ValidationError:
        raise Http404('Đường dẫn tệp không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Tệp không còn tồn tại trên đĩa.')

    as_download = request.GET.get('download') in ('1', 'true')
    resp = build_private_file_response(
        abs_path,
        content_type=mime,
        as_attachment=as_download,
        filename=fname,
        inline=not as_download,
    )
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'private, no-store'
    return resp


@login_required
@require_POST
def api_ai_gateway_log_delete(request, log_id):
    """Delete an AiRequestLog entry (and its saved private media files) if caller is owner/key_owner/admin."""
    from lms.services.storage import safe_resolve_private_path

    log_obj = get_object_or_404(AiRequestLog, pk=log_id)
    if not _can_access_ai_log(request.user, log_obj):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Không có quyền xóa nhật ký này.'}, status=403)

    for rel_p in (log_obj.input_file_path, log_obj.output_file_path):
        if rel_p:
            try:
                abs_p = safe_resolve_private_path(rel_p)
                if os.path.isfile(abs_p):
                    os.remove(abs_p)
            except Exception:
                pass
    log_obj.delete()
    return JsonResponse({'ok': True})


@login_required
@require_POST
def api_ai_gateway_refresh_models(request):
    """Live-connect to Google AI Studio (`client.models.list()`) using caller's authorized key and refresh model dropdowns."""
    if not (is_lms_admin(request.user) or is_lms_teacher(request.user)):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Chỉ Quản trị viên hoặc Giáo viên.'}, status=403)
    res = fetch_live_gemini_models(request.user)
    return JsonResponse(res, status=200 if res.get('ok') else 400)


@login_required
@require_POST
def api_ai_gateway_ping(request):
    """Diagnostic endpoint verifying the caller's authorized Google AI Studio API Key."""
    if not (is_lms_admin(request.user) or is_lms_teacher(request.user)):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Chỉ Quản trị viên hoặc Giáo viên.'}, status=403)
    resp = ai_test_connection(user=request.user)
    return JsonResponse(resp.to_public_dict(), status=200 if resp.ok else 400)


@login_required
@require_POST
def api_ai_gateway_ocr(request):
    """Standardized OCR endpoint: uploaded image -> Markdown + LaTeX JSON."""
    ok_perm, err_perm = _check_ai_caller(request)
    if not ok_perm:
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': err_perm}, status=403)

    raw, mime, fname, err = _read_uploaded_file(
        request.FILES.get('image'),
        allowed_exts=ALLOWED_IMAGE_EXTS,
        max_bytes=MAX_IMAGE_BYTES,
        label='hình ảnh',
    )
    if err:
        return JsonResponse({'ok': False, 'error_code': 'INVALID_INPUT', 'error_message': err}, status=400)

    resp = ai_ocr_image(
        data_bytes=raw,
        mime_type=mime,
        filename=fname,
        language_hint=(request.POST.get('language_hint') or 'Tiếng Việt / Tiếng Anh').strip(),
        preserve_math=request.POST.get('preserve_math', '1') not in ('0', 'false', 'off'),
        extra_prompt=(request.POST.get('extra_prompt') or '').strip(),
        model=_clean_model_id(request.POST.get('model')),
        user=request.user,
        source_ref=(request.POST.get('source_ref') or 'api:ocr').strip()[:120],
    )
    status_code = 200 if resp.ok else (429 if resp.error_code in ('RATE_LIMITED', 'DAILY_QUOTA_EXCEEDED') else 400)
    return JsonResponse(resp.to_public_dict(), status=status_code)


@login_required
@require_POST
def api_ai_gateway_transcribe(request):
    """Standardized STT endpoint: uploaded audio -> verbatim/smart transcript + word stats."""
    ok_perm, err_perm = _check_ai_caller(request)
    if not ok_perm:
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': err_perm}, status=403)

    raw, mime, fname, err = _read_uploaded_file(
        request.FILES.get('audio'),
        allowed_exts=ALLOWED_AUDIO_EXTS,
        max_bytes=MAX_AUDIO_BYTES,
        label='âm thanh',
    )
    if err:
        return JsonResponse({'ok': False, 'error_code': 'INVALID_INPUT', 'error_message': err}, status=400)

    mode = (request.POST.get('mode') or 'verbatim').strip().lower()
    lang_raw = (request.POST.get('language_codes') or '').strip()
    langs = [c.strip() for c in lang_raw.split(',') if c.strip()] if lang_raw else []
    vocab_raw = (request.POST.get('custom_vocabulary') or '').strip()
    vocab = [v.strip() for v in vocab_raw.split(',') if v.strip()] if vocab_raw else []
    diar = request.POST.get('diarization') in ('1', 'true', 'on')

    resp = ai_transcribe_audio(
        data_bytes=raw,
        mime_type=mime,
        filename=fname,
        mode=mode,
        language_codes=langs,
        custom_vocabulary=vocab,
        diarization=diar,
        model=_clean_model_id(request.POST.get('model')),
        user=request.user,
        source_ref=(request.POST.get('source_ref') or 'api:stt').strip()[:120],
    )
    status_code = 200 if resp.ok else (429 if resp.error_code in ('RATE_LIMITED', 'DAILY_QUOTA_EXCEEDED') else 400)
    return JsonResponse(resp.to_public_dict(), status=status_code)


@login_required
@require_POST
def api_ai_gateway_evaluate_speaking(request):
    """Standardized Speaking Evaluation endpoint: audio or transcript -> transcript + lexical metrics + grammar errors."""
    ok_perm, err_perm = _check_ai_caller(request)
    if not ok_perm:
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': err_perm}, status=403)

    raw, mime, fname = None, '', ''
    if request.FILES.get('audio'):
        raw, mime, fname, err = _read_uploaded_file(
            request.FILES.get('audio'),
            allowed_exts=ALLOWED_AUDIO_EXTS,
            max_bytes=MAX_AUDIO_BYTES,
            label='âm thanh',
        )
        if err:
            return JsonResponse({'ok': False, 'error_code': 'INVALID_INPUT', 'error_message': err}, status=400)

    transcript = (request.POST.get('transcript') or '').strip()
    if raw is None and not transcript:
        return JsonResponse(
            {'ok': False, 'error_code': 'INVALID_INPUT', 'error_message': 'Vui lòng tải lên file âm thanh hoặc nhập văn bản bài nói.'},
            status=400,
        )

    resp = ai_evaluate_speaking(
        data_bytes=raw,
        mime_type=mime,
        filename=fname,
        transcript=transcript,
        topic_prompt=(request.POST.get('topic_prompt') or '').strip(),
        target_level=(request.POST.get('target_level') or 'THPT (A2–B2)').strip(),
        rubric_summary=(request.POST.get('rubric_summary') or '').strip(),
        model=_clean_model_id(request.POST.get('model')),
        user=request.user,
        source_ref=(request.POST.get('source_ref') or 'api:speaking_eval').strip()[:120],
    )
    status_code = 200 if resp.ok else (429 if resp.error_code in ('RATE_LIMITED', 'DAILY_QUOTA_EXCEEDED') else 400)
    return JsonResponse(resp.to_public_dict(), status=status_code)


@login_required
@require_POST
def api_ai_gateway_tts(request):
    """Standardized Gemini TTS endpoint: text -> WAV audio (binary stream or base64 JSON when format=json)."""
    ok_perm, err_perm = _check_ai_caller(request)
    if not ok_perm:
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': err_perm}, status=403)

    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            return JsonResponse({'ok': False, 'error_code': 'INVALID_INPUT', 'error_message': 'JSON không hợp lệ.'}, status=400)
        text = str(body.get('text') or '').strip()
        voice = str(body.get('voice') or '').strip()
        style = str(body.get('style') or '').strip()
        speakers = body.get('speakers')
        model_override = _clean_model_id(body.get('model'))
        out_fmt = str(body.get('format') or request.GET.get('format') or 'json').strip().lower()
        source_ref = str(body.get('source_ref') or 'api:tts').strip()[:120]
    else:
        text = (request.POST.get('text') or '').strip()
        voice = (request.POST.get('voice') or '').strip()
        style = (request.POST.get('style') or '').strip()
        speakers = None
        model_override = _clean_model_id(request.POST.get('model'))
        out_fmt = (request.POST.get('format') or request.GET.get('format') or 'json').strip().lower()
        source_ref = (request.POST.get('source_ref') or 'api:tts').strip()[:120]

    resp = ai_text_to_speech(
        text,
        voice=voice,
        style=style,
        speakers=speakers,
        model=model_override,
        user=request.user,
        source_ref=source_ref,
    )
    if not resp.ok:
        status_code = 429 if resp.error_code in ('RATE_LIMITED', 'DAILY_QUOTA_EXCEEDED') else 400
        return JsonResponse(resp.to_public_dict(), status=status_code)

    if out_fmt == 'wav':
        http_resp = HttpResponse(resp.audio_bytes, content_type=resp.audio_mime or 'audio/wav')
        http_resp['Content-Disposition'] = 'inline; filename="gemini_tts.wav"'
        http_resp['X-Content-Type-Options'] = 'nosniff'
        http_resp['Cache-Control'] = 'no-store, private'
        return http_resp

    return JsonResponse(resp.to_public_dict(include_audio_base64=True), status=200)
