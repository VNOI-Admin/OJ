"""Standardized Request/Response Protocol and Extensible Task Registry for CSOJ LMS AI Gateway.

Every current and future AI feature in CSOJ LMS communicates through this single contract:
    req = AIRequest(task_type='ocr_image', attachments=[...], options={...}, user=request.user)
    resp = dispatch_ai_request(req)

To add a brand-new AI capability later (e.g. essay grading, code review, quiz generation):
    @register_ai_task
    class MyNewTaskHandler(BaseAiTaskHandler):
        task_type = 'my_new_task'
        label = '...'
        def execute(self, req, ctx): ...
"""

from dataclasses import dataclass, field
import mimetypes
import os
from typing import Any, Dict, List, Optional


PROTOCOL_VERSION = 'csoj_ai_v1'


@dataclass
class AIAttachment:
    """Multimodal payload attachment (image, audio, or document) passed into AIRequest."""

    kind: str  # 'image' | 'audio' | 'document'
    data_bytes: Optional[bytes] = None
    file_path: str = ''
    mime_type: str = ''
    filename: str = ''

    def resolve_bytes_and_mime(self, *, max_bytes=25 * 1024 * 1024):
        """Return (raw_bytes, mime_type, filename) with strict size guard."""
        if self.data_bytes is not None:
            raw = bytes(self.data_bytes)
            fname = self.filename or f'upload.{self.kind}'
        elif self.file_path:
            if not os.path.isfile(self.file_path):
                raise ValueError(f'Tệp đính kèm không tồn tại: {self.file_path}')
            fsize = os.path.getsize(self.file_path)
            if fsize > max_bytes:
                raise ValueError(f'Tệp vượt quá giới hạn {max_bytes // (1024 * 1024)} MB.')
            with open(self.file_path, 'rb') as fh:
                raw = fh.read()
            fname = self.filename or os.path.basename(self.file_path)
        else:
            raise ValueError('Tệp đính kèm rỗng (cần cung cấp data_bytes hoặc file_path).')

        if len(raw) == 0:
            raise ValueError('Tệp đính kèm rỗng (0 byte).')
        if len(raw) > max_bytes:
            raise ValueError(f'Tệp vượt quá giới hạn {max_bytes // (1024 * 1024)} MB.')

        mime = (self.mime_type or '').strip()
        if not mime:
            mime = mimetypes.guess_type(fname)[0] or ''
        if not mime:
            if self.kind == 'image':
                mime = 'image/png'
            elif self.kind == 'audio':
                mime = 'audio/mpeg'
            else:
                mime = 'application/octet-stream'
        return raw, mime, fname


@dataclass
class AIUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def to_dict(self):
        return {
            'input_tokens': int(self.input_tokens or 0),
            'output_tokens': int(self.output_tokens or 0),
            'total_tokens': int(self.total_tokens or 0),
        }


@dataclass
class AIRequest:
    """Canonical input envelope for every AI Gateway call."""

    task_type: str
    prompt: str = ''
    system_instruction: str = ''
    attachments: List[AIAttachment] = field(default_factory=list)
    response_schema: Optional[Dict[str, Any]] = None
    model: str = ''
    options: Dict[str, Any] = field(default_factory=dict)
    user: Any = None
    source_ref: str = ''


@dataclass
class AIResponse:
    """Canonical output envelope returned by every AI Gateway call."""

    ok: bool
    request_id: str = ''
    task_type: str = ''
    model: str = ''
    text: str = ''
    data: Optional[Dict[str, Any]] = None
    audio_bytes: Optional[bytes] = None
    audio_mime: str = ''
    usage: AIUsage = field(default_factory=AIUsage)
    latency_ms: int = 0
    error_code: str = ''
    error_message: str = ''
    raw_interaction_id: str = ''
    protocol_version: str = PROTOCOL_VERSION

    def to_public_dict(self, *, include_audio_base64=False):
        """Serialize to JSON-safe dict for Django JsonResponse / REST APIs."""
        import base64

        out = {
            'ok': self.ok,
            'protocol_version': self.protocol_version,
            'request_id': self.request_id,
            'task_type': self.task_type,
            'model': self.model,
            'text': self.text,
            'data': self.data,
            'usage': self.usage.to_dict(),
            'latency_ms': self.latency_ms,
            'error_code': self.error_code,
            'error_message': self.error_message,
        }
        if self.audio_bytes is not None:
            out['audio_mime'] = self.audio_mime or 'audio/wav'
            out['audio_size_bytes'] = len(self.audio_bytes)
            if include_audio_base64:
                out['audio_base64'] = base64.b64encode(self.audio_bytes).decode('ascii')
        return out


class BaseAiTaskHandler:
    """Base plugin class for registering standardized AI tasks on the Gateway."""

    task_type: str = ''
    label: str = ''
    description: str = ''
    api_version: str = 'v1'  # 'v1' or 'v1beta' (required for gemini-transcribe-1, gemini-3.8-flash-tts)
    allow_when_disabled: bool = False  # True only for admin 'ping' diagnostics if desired

    def resolve_model(self, req: AIRequest, gateway_cfg: Dict[str, Any]) -> str:
        return (req.model or gateway_cfg.get('default_text_model') or 'gemini-helium').strip()

    def execute(self, req: AIRequest, ctx: 'AiExecutionContext') -> AIResponse:
        raise NotImplementedError


_TASK_REGISTRY: Dict[str, BaseAiTaskHandler] = {}


def register_ai_task(cls):
    """Class decorator registering a BaseAiTaskHandler subclass by its `task_type`."""
    instance = cls()
    if not instance.task_type:
        raise ValueError(f'{cls.__name__} must define a non-empty task_type.')
    _TASK_REGISTRY[instance.task_type] = instance
    return cls


def get_ai_task_handler(task_type: str) -> Optional[BaseAiTaskHandler]:
    return _TASK_REGISTRY.get(task_type)


def list_ai_task_handlers() -> List[Dict[str, str]]:
    return [
        {
            'task_type': h.task_type,
            'label': h.label,
            'description': h.description,
            'api_version': h.api_version,
        }
        for h in _TASK_REGISTRY.values()
    ]
