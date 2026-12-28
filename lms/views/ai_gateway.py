"""Admin Control Panel, Sandbox Testbench, and Standardized HTTP API for CSOJ LMS Gemini AI Gateway."""

import json
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from lms.models.ai_gateway import (
    AiGatewaySetting,
    AiRequestLog,
    GEMINI_STT_MODEL_CHOICES,
    GEMINI_TEXT_MODEL_CHOICES,
    GEMINI_TTS_MODEL_CHOICES,
    GEMINI_TTS_VOICE_CHOICES,
)
from lms.permissions import is_lms_admin, is_lms_teacher
from lms.services.ai_gateway import (
    PROTOCOL_VERSION,
    ai_evaluate_speaking,
    ai_ocr_image,
    ai_test_connection,
    ai_text_to_speech,
    ai_transcribe_audio,
    delete_gemini_api_key,
    get_api_key_status,
    list_ai_task_handlers,
    set_gemini_api_key,
)


ALLOWED_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
ALLOWED_AUDIO_EXTS = {'.mp3', '.wav', '.m4a', '.ogg', '.webm', '.aac', '.flac', '.mp4'}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_AUDIO_BYTES = 25 * 1024 * 1024


def _check_ai_caller(request):
    """Enforce strict RBAC: Admin always allowed; LMS Teachers allowed only if `allow_teachers=True`; Students blocked."""
    if is_lms_admin(request.user):
        return True, ''
    cfg = AiGatewaySetting.get_cached()
    if is_lms_teacher(request.user) and cfg.get('allow_teachers', True):
        return True, ''
    return False, 'Chỉ Quản trị viên hoặc Giáo viên được cấp quyền mới có thể sử dụng AI Gateway.'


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


@login_required
def ai_gateway_settings(request):
    """Admin-only Control Panel for Google AI Studio secret key, model routing, audit logs & live testbench."""
    if not is_lms_admin(request.user):
        return HttpResponseForbidden('Chỉ Quản trị viên hệ thống mới có quyền cấu hình AI Gateway.')

    setting = AiGatewaySetting.get_solo()

    if request.method == 'POST':
        action = (request.POST.get('action') or 'save_settings').strip()

        if action == 'save_key':
            raw_key = (request.POST.get('api_key') or '').strip()
            try:
                masked = set_gemini_api_key(raw_key)
                messages.success(
                    request,
                    f'Đã mã hóa Fernet và lưu bí mật Google AI Studio API Key ({masked}) trên máy chủ.',
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect('lms:ai_gateway_settings')

        if action == 'delete_key':
            deleted = delete_gemini_api_key()
            if deleted:
                messages.warning(request, 'Đã xóa tệp khóa API bí mật khỏi máy chủ.')
            else:
                messages.info(request, 'Không có tệp khóa API cục bộ nào để xóa.')
            return redirect('lms:ai_gateway_settings')

        if action == 'save_settings':
            setting.enabled = request.POST.get('enabled') in ('1', 'on', 'true')
            setting.allow_teachers = request.POST.get('allow_teachers') in ('1', 'on', 'true')
            text_m = (request.POST.get('default_text_model') or '').strip()
            if text_m in {c[0] for c in GEMINI_TEXT_MODEL_CHOICES}:
                setting.default_text_model = text_m
            stt_m = (request.POST.get('default_stt_model') or '').strip()
            if stt_m in {c[0] for c in GEMINI_STT_MODEL_CHOICES}:
                setting.default_stt_model = stt_m
            tts_m = (request.POST.get('default_tts_model') or '').strip()
            if tts_m in {c[0] for c in GEMINI_TTS_MODEL_CHOICES}:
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
            messages.success(request, 'Đã lưu cấu hình AI Gateway thành công.')
            return redirect('lms:ai_gateway_settings')

    today_start = timezone.localtime(timezone.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    today_calls = AiRequestLog.objects.filter(created_at__gte=today_start, status='ok').count()
    recent_logs = list(AiRequestLog.objects.select_related('user')[:30])

    return render(request, 'lms/ai_gateway/settings.html', {
        'title': 'AI Studio Gateway — Giao thức & Khóa bí mật Gemini',
        'setting': setting,
        'key_status': get_api_key_status(),
        'protocol_version': PROTOCOL_VERSION,
        'registered_tasks': list_ai_task_handlers(),
        'text_model_choices': GEMINI_TEXT_MODEL_CHOICES,
        'stt_model_choices': GEMINI_STT_MODEL_CHOICES,
        'tts_model_choices': GEMINI_TTS_MODEL_CHOICES,
        'tts_voice_choices': GEMINI_TTS_VOICE_CHOICES,
        'today_calls': today_calls,
        'recent_logs': recent_logs,
    })


@login_required
@require_POST
def api_ai_gateway_ping(request):
    """Admin-only diagnostic endpoint verifying the saved Google AI Studio API Key."""
    if not is_lms_admin(request.user):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Chỉ Quản trị viên.'}, status=403)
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
        out_fmt = str(body.get('format') or request.GET.get('format') or 'json').strip().lower()
        source_ref = str(body.get('source_ref') or 'api:tts').strip()[:120]
    else:
        text = (request.POST.get('text') or '').strip()
        voice = (request.POST.get('voice') or '').strip()
        style = (request.POST.get('style') or '').strip()
        speakers = None
        out_fmt = (request.POST.get('format') or request.GET.get('format') or 'json').strip().lower()
        source_ref = (request.POST.get('source_ref') or 'api:tts').strip()[:120]

    resp = ai_text_to_speech(
        text,
        voice=voice,
        style=style,
        speakers=speakers,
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
