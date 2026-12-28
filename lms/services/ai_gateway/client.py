"""Central Gemini SDK client factory, per-user key isolation, Model-Force routing, live model refresh, and audit logging."""

import base64
from dataclasses import dataclass
import json
import logging
import os
import re
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

from django.core.cache import cache
from django.utils import timezone

from lms.models.ai_gateway import (
    AiGatewaySetting,
    AiRequestLog,
    GEMINI_STT_MODEL_CHOICES,
    GEMINI_TEXT_MODEL_CHOICES,
    GEMINI_TTS_MODEL_CHOICES,
    UserAiApiKey,
)
from lms.services.ai_gateway.protocol import (
    AIAttachment,
    AIRequest,
    AIResponse,
    AIUsage,
    get_ai_task_handler,
)
from lms.services.ai_gateway.secrets import resolve_api_key_for_user

logger = logging.getLogger(__name__)

INLINE_MAX_BYTES = 12 * 1024 * 1024  # Upload via Files API when attachment > 12 MB
RATE_LIMIT_WINDOW_SEC = 60

# Legacy / non-interactive prefixes excluded when refreshing live Gemini models
_DEPRECATED_MODEL_PREFIXES = (
    'gemini-1.0',
    'gemini-1.5',
    'gemini-2.0',
    'gemini-2.5',
    'gemini-pro',
    'text-bison',
    'chat-bison',
    'embedding-',
    'text-embedding',
    'gemini-embedding',
    'aqa',
    'imagen-',
    'veo-',
    'lyria-',
    'genie-',
)


@dataclass
class AiExecutionContext:
    """Runtime helpers injected into each BaseAiTaskHandler.execute()."""

    request_id: str
    model: str
    api_version: str
    gateway_cfg: Dict[str, Any]
    api_key: str
    key_owner: Any = None
    user_key_record: Any = None

    def get_client(self, *, api_version=None, timeout_ms=None):
        """Instantiate an official `google.genai.Client` bound strictly to the resolved authorized API key."""
        from google import genai

        ver = api_version or self.api_version or 'v1'
        t_ms = timeout_ms or (int(self.gateway_cfg.get('timeout_seconds', 90)) * 1000)
        return genai.Client(
            api_key=self.api_key,
            http_options={'api_version': ver, 'timeout': t_ms},
        )

    def build_media_input_block(self, client, attachment: AIAttachment, *, force_files_api=False):
        """Convert an AIAttachment to an Interactions API input block (inline base64 or uploaded file URI)."""
        raw, mime, fname = attachment.resolve_bytes_and_mime()
        if not force_files_api and len(raw) <= INLINE_MAX_BYTES:
            return {
                'type': attachment.kind,
                'mime_type': mime,
                'data': base64.b64encode(raw).decode('ascii'),
            }, None

        ext = os.path.splitext(fname)[1] or ''
        fd, tmp_path = tempfile.mkstemp(prefix='lms_ai_', suffix=ext)
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(raw)
            uploaded = client.files.upload(file=tmp_path, config={'mime_type': mime})
            return {
                'type': attachment.kind,
                'uri': uploaded.uri,
                'mime_type': getattr(uploaded, 'mime_type', None) or mime,
            }, getattr(uploaded, 'name', None)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def cleanup_uploaded_files(client, file_names):
        for name in (file_names or []):
            if not name:
                continue
            try:
                client.files.delete(name=name)
            except Exception:
                pass


def extract_usage(interaction) -> AIUsage:
    usage = getattr(interaction, 'usage', None)
    if not usage:
        return AIUsage()
    in_tok = int(getattr(usage, 'total_input_tokens', None) or getattr(usage, 'input_tokens', 0) or 0)
    out_tok = int(getattr(usage, 'total_output_tokens', None) or getattr(usage, 'output_tokens', 0) or 0)
    tot_tok = int(getattr(usage, 'total_tokens', 0) or (in_tok + out_tok))
    return AIUsage(input_tokens=in_tok, output_tokens=out_tok, total_tokens=tot_tok)


def parse_json_output(raw_text: str) -> Optional[Dict[str, Any]]:
    text = (raw_text or '').lstrip('\ufeff').strip()
    if not text:
        return None
    m_open = re.match(r'^```(?:json)?\s*\r?\n', text, re.IGNORECASE)
    if m_open:
        inner = text[m_open.end():]
        last = inner.rfind('```')
        if last != -1:
            inner = inner[:last]
        text = inner.strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {'items': parsed}
    except Exception:
        fb = text.find('{')
        lb = text.rfind('}')
        if fb != -1 and lb > fb:
            try:
                parsed = json.loads(text[fb:lb + 1])
                return parsed if isinstance(parsed, dict) else {'items': parsed}
            except Exception:
                return None
        return None


def _check_user_rate_limit(user, max_per_min: int):
    if not user or not getattr(user, 'id', None):
        return True
    limit = max(1, int(max_per_min or 15))
    key = f'lms_ai_gw_rl_{user.id}'
    now = time.time()
    ts = [t for t in (cache.get(key) or []) if now - t < RATE_LIMIT_WINDOW_SEC]
    if len(ts) >= limit:
        return False
    ts.append(now)
    cache.set(key, ts, timeout=RATE_LIMIT_WINDOW_SEC + 5)
    return True


def _check_daily_quota(max_daily: int):
    if not max_daily or max_daily <= 0:
        return True
    today_start = timezone.localtime(timezone.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    used = AiRequestLog.objects.filter(created_at__gte=today_start, status='ok').count()
    return used < max_daily


def _write_audit_log(req: AIRequest, resp: AIResponse, *, key_owner=None, status_override=None):
    try:
        user_obj = req.user if (req.user and getattr(req.user, 'is_authenticated', False)) else None
        owner_obj = key_owner if (key_owner and getattr(key_owner, 'is_authenticated', False)) else None
        AiRequestLog.objects.create(
            request_id=resp.request_id,
            task_type=req.task_type[:48],
            model_name=(resp.model or req.model or '')[:80],
            user=user_obj,
            key_owner=owner_obj,
            status=status_override or ('ok' if resp.ok else 'error'),
            latency_ms=max(0, int(resp.latency_ms or 0)),
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            total_tokens=resp.usage.total_tokens,
            source_ref=(req.source_ref or '')[:120],
            error_code=(resp.error_code or '')[:48],
            error_message=(resp.error_message or '')[:500],
            meta_json={
                'attachment_count': len(req.attachments or []),
                'has_audio_out': resp.audio_bytes is not None,
            },
        )
    except Exception:
        logger.debug('Failed to persist AiRequestLog for %s', resp.request_id, exc_info=True)


def _resolve_model_with_force(req: AIRequest, handler, gateway_cfg, caller_pref_rec, key_record):
    """Model resolution priority:
    1. Explicit `req.model` passed in code
    2. Caller's personal Model-Force (`UserAiApiKey.force_model_<task>`)
    3. Shared key owner's Model-Force (if caller uses a shared key and didn't force their own)
    4. Handler / site default
    """
    if (req.model or '').strip():
        return req.model.strip()
    if caller_pref_rec is not None:
        forced = caller_pref_rec.get_forced_model_for_task(req.task_type)
        if forced:
            return forced
    if key_record is not None and key_record is not caller_pref_rec:
        forced = key_record.get_forced_model_for_task(req.task_type)
        if forced:
            return forced
    return handler.resolve_model(req, gateway_cfg)


def dispatch_ai_request(req: AIRequest) -> AIResponse:
    """Single authoritative entry point for EVERY AI Gateway task in CSOJ LMS."""
    import lms.services.ai_gateway.tasks  # noqa: F401

    req_id = uuid.uuid4().hex[:24]
    t0 = time.perf_counter()
    gateway_cfg = AiGatewaySetting.get_cached()

    handler = get_ai_task_handler(req.task_type)
    if handler is None:
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            error_code='UNKNOWN_TASK',
            error_message=f'Tác vụ AI "{req.task_type}" chưa được đăng ký trong giao thức.',
        )
        _write_audit_log(req, resp)
        return resp

    if not gateway_cfg.get('enabled', True) and not handler.allow_when_disabled:
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            error_code='AI_DISABLED',
            error_message='Dịch vụ AI Gateway hiện đang tạm tắt bởi Quản trị viên.',
        )
        _write_audit_log(req, resp, status_override='disabled')
        return resp

    resolved = resolve_api_key_for_user(req.user)
    api_key = resolved['api_key']
    key_owner = resolved['key_owner']
    key_record = resolved['key_record']
    if not api_key:
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            error_code='NO_API_KEY',
            error_message=(
                'Tài khoản của bạn chưa nạp Google AI Studio API Key cá nhân (và chưa được chủ khóa nào chia sẻ quyền). '
                'Vui lòng vào /lms/ai-gateway/ để nạp khóa riêng.'
            ),
        )
        _write_audit_log(req, resp)
        return resp

    if not _check_user_rate_limit(req.user, gateway_cfg.get('rate_limit_per_min', 15)):
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            error_code='RATE_LIMITED',
            error_message='Bạn đang gọi AI quá nhanh. Vui lòng đợi vài giây rồi thử lại.',
        )
        _write_audit_log(req, resp, key_owner=key_owner, status_override='rate_limited')
        return resp

    if req.task_type != 'ping' and not _check_daily_quota(gateway_cfg.get('max_daily_calls', 500)):
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            error_code='DAILY_QUOTA_EXCEEDED',
            error_message='Hệ thống đã đạt hạn mức gọi AI trong ngày. Vui lòng liên hệ Quản trị viên.',
        )
        _write_audit_log(req, resp, key_owner=key_owner, status_override='rate_limited')
        return resp

    caller_pref_rec = None
    if req.user and getattr(req.user, 'is_authenticated', False):
        if key_record and key_record.owner_id == req.user.id:
            caller_pref_rec = key_record
        else:
            caller_pref_rec = UserAiApiKey.objects.filter(owner=req.user).first()

    # Apply per-user TTS voice preference if caller didn't explicitly pass one
    effective_cfg = dict(gateway_cfg)
    if caller_pref_rec and caller_pref_rec.tts_voice:
        effective_cfg['default_tts_voice'] = caller_pref_rec.tts_voice
    elif key_record and key_record.tts_voice:
        effective_cfg['default_tts_voice'] = key_record.tts_voice

    model_name = _resolve_model_with_force(req, handler, effective_cfg, caller_pref_rec, key_record)
    ctx = AiExecutionContext(
        request_id=req_id,
        model=model_name,
        api_version=handler.api_version,
        gateway_cfg=effective_cfg,
        api_key=api_key,
        key_owner=key_owner,
        user_key_record=caller_pref_rec or key_record,
    )

    try:
        resp = handler.execute(req, ctx)
        resp.request_id = req_id
        resp.task_type = req.task_type
        if not resp.model:
            resp.model = model_name
        resp.latency_ms = int((time.perf_counter() - t0) * 1000)
        _write_audit_log(req, resp, key_owner=key_owner)
        return resp
    except ValueError as exc:
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            model=model_name,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_code='INVALID_INPUT',
            error_message=str(exc),
        )
        _write_audit_log(req, resp, key_owner=key_owner)
        return resp
    except Exception as exc:
        logger.exception('AI Gateway execution error [%s] task=%s', req_id, req.task_type)
        safe_msg = str(exc).replace(api_key, '[REDACTED_KEY]')[:480]
        resp = AIResponse(
            ok=False,
            request_id=req_id,
            task_type=req.task_type,
            model=model_name,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_code='SDK_ERROR',
            error_message=f'Lỗi gọi Gemini API: {safe_msg}',
        )
        _write_audit_log(req, resp, key_owner=key_owner)
        return resp


def _classify_model_category(model_id: str) -> str:
    low = (model_id or '').lower()
    if 'transcribe' in low:
        return 'stt'
    if 'tts' in low:
        return 'tts'
    if 'image' in low or 'banana' in low or 'omni' in low or 'live' in low:
        return 'other'
    return 'text_vision'


def get_builtin_model_catalog() -> List[Dict[str, Any]]:
    """Baseline current-generation Gemini model catalog before first live refresh."""
    items = []
    seen = set()
    for mid, lbl in GEMINI_TEXT_MODEL_CHOICES:
        if mid not in seen:
            items.append({'id': mid, 'display_name': lbl, 'category': 'text_vision'})
            seen.add(mid)
    for mid, lbl in GEMINI_STT_MODEL_CHOICES:
        if mid not in seen:
            items.append({'id': mid, 'display_name': lbl, 'category': 'stt'})
            seen.add(mid)
    for mid, lbl in GEMINI_TTS_MODEL_CHOICES:
        if mid not in seen:
            items.append({'id': mid, 'display_name': lbl, 'category': 'tts'})
            seen.add(mid)
    return items


def fetch_live_gemini_models(user) -> Dict[str, Any]:
    """Connect live to Google AI Studio (`client.models.list()`) using the user's authorized API key,
    filter out deprecated legacy models, categorize for OCR/STT/Speaking/TTS, and persist on UserAiApiKey."""
    resolved = resolve_api_key_for_user(user)
    api_key = resolved['api_key']
    if not api_key:
        return {
            'ok': False,
            'error_code': 'NO_API_KEY',
            'error_message': 'Chưa có API Key hợp lệ cho tài khoản này. Vui lòng nạp khóa trước khi làm mới danh sách model.',
            'models': [],
        }

    ctx = AiExecutionContext(
        request_id=uuid.uuid4().hex[:24],
        model='models.list',
        api_version='v1beta',
        gateway_cfg=AiGatewaySetting.get_cached(),
        api_key=api_key,
        key_owner=resolved['key_owner'],
    )
    try:
        client = ctx.get_client(api_version='v1beta', timeout_ms=25_000)
        raw_models = list(client.models.list())
    except Exception as exc:
        safe_msg = str(exc).replace(api_key, '[REDACTED_KEY]')[:400]
        return {
            'ok': False,
            'error_code': 'SDK_ERROR',
            'error_message': f'Không thể lấy danh sách model từ Google AI Studio: {safe_msg}',
            'models': [],
        }

    catalog: List[Dict[str, Any]] = []
    seen = set()
    for m in raw_models:
        raw_name = str(getattr(m, 'name', '') or '').strip()
        mid = raw_name[7:] if raw_name.startswith('models/') else raw_name
        if not mid or mid in seen:
            continue
        low = mid.lower()
        if any(low.startswith(pref) for pref in _DEPRECATED_MODEL_PREFIXES):
            continue
        if not (low.startswith('gemini-') or low.startswith('gemma-')):
            continue
        seen.add(mid)
        disp = str(getattr(m, 'display_name', '') or mid).strip()
        catalog.append({
            'id': mid,
            'display_name': f'{mid} — {disp}' if disp.lower() != mid.lower() else mid,
            'category': _classify_model_category(mid),
            'input_token_limit': int(getattr(m, 'input_token_limit', 0) or 0),
            'output_token_limit': int(getattr(m, 'output_token_limit', 0) or 0),
        })

    # Sort nicely: recommended current models first, then alphabetically
    catalog.sort(key=lambda x: (x['category'], x['id']))

    # Save onto caller's own UserAiApiKey record so dropdowns persist across reloads
    if user and getattr(user, 'is_authenticated', False):
        rec, _ = UserAiApiKey.objects.get_or_create(owner=user)
        rec.cached_models_json = catalog
        rec.models_refreshed_at = timezone.now()
        rec.save(update_fields=['cached_models_json', 'models_refreshed_at', 'updated_at'])

    return {
        'ok': True,
        'count': len(catalog),
        'refreshed_at': timezone.localtime(timezone.now()).strftime('%d/%m/%Y %H:%M:%S'),
        'models': catalog,
    }
