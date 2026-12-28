"""CSOJ LMS Unified Google AI Studio (Gemini) Gateway Protocol.

Standard entry points for all LMS features:
    from lms.services.ai_gateway import (
        AIRequest,
        AIResponse,
        AIAttachment,
        dispatch_ai_request,
        ai_ocr_image,
        ai_transcribe_audio,
        ai_evaluate_speaking,
        ai_text_to_speech,
        ai_generate_text,
        ai_test_connection,
        fetch_live_gemini_models,
    )
"""

from lms.services.ai_gateway.client import (
    dispatch_ai_request,
    fetch_live_gemini_models,
    get_builtin_model_catalog,
)
from lms.services.ai_gateway.protocol import (
    AIAttachment,
    AIRequest,
    AIResponse,
    AIUsage,
    BaseAiTaskHandler,
    PROTOCOL_VERSION,
    get_ai_task_handler,
    list_ai_task_handlers,
    register_ai_task,
)
from lms.services.ai_gateway.secrets import (
    delete_user_gemini_api_key,
    get_user_api_key_status,
    mask_api_key,
    resolve_api_key_for_user,
    set_user_gemini_api_key,
    user_has_any_ai_key_access,
)
# Ensure built-in tasks are always registered on import
import lms.services.ai_gateway.tasks as _builtin_tasks  # noqa: F401


def ai_test_connection(*, user=None, model=''):
    """Verify the caller's authorized Google AI Studio API key with a lightweight ping."""
    return dispatch_ai_request(AIRequest(task_type='ping', model=model, user=user, source_ref='user:ping'))


def ai_ocr_image(
    *,
    data_bytes=None,
    file_path='',
    mime_type='',
    filename='',
    language_hint='Tiếng Việt / Tiếng Anh',
    preserve_math=True,
    extra_prompt='',
    model='',
    user=None,
    source_ref='',
) -> AIResponse:
    """Extract Markdown + LaTeX text from an uploaded image."""
    att = AIAttachment(
        kind='image',
        data_bytes=data_bytes,
        file_path=file_path,
        mime_type=mime_type,
        filename=filename,
    )
    return dispatch_ai_request(AIRequest(
        task_type='ocr_image',
        prompt=extra_prompt,
        attachments=[att],
        model=model,
        options={'language_hint': language_hint, 'preserve_math': preserve_math},
        user=user,
        source_ref=source_ref,
    ))


def ai_transcribe_audio(
    *,
    data_bytes=None,
    file_path='',
    mime_type='',
    filename='',
    mode='verbatim',
    language_codes=None,
    custom_vocabulary=None,
    diarization=False,
    model='',
    user=None,
    source_ref='',
) -> AIResponse:
    """Transcribe a student recording or uploaded audio file via Gemini Transcribe 1 (or forced STT model)."""
    att = AIAttachment(
        kind='audio',
        data_bytes=data_bytes,
        file_path=file_path,
        mime_type=mime_type,
        filename=filename,
    )
    return dispatch_ai_request(AIRequest(
        task_type='transcribe_audio',
        attachments=[att],
        model=model,
        options={
            'mode': mode,
            'language_codes': language_codes or [],
            'custom_vocabulary': custom_vocabulary or [],
            'diarization': diarization,
        },
        user=user,
        source_ref=source_ref,
    ))


def ai_evaluate_speaking(
    *,
    data_bytes=None,
    file_path='',
    mime_type='',
    filename='',
    transcript='',
    topic_prompt='',
    target_level='THPT (A2–B2)',
    rubric_summary='',
    rubric_criteria=None,
    extra_prompt='',
    model='',
    user=None,
    source_ref='',
) -> AIResponse:
    """Transcribe (if audio) + quantitatively analyze vocabulary, sentence structures, grammar errors, and Rubric suggestions."""
    attachments = []
    if data_bytes is not None or file_path:
        attachments.append(AIAttachment(
            kind='audio',
            data_bytes=data_bytes,
            file_path=file_path,
            mime_type=mime_type,
            filename=filename,
        ))
    return dispatch_ai_request(AIRequest(
        task_type='evaluate_speaking',
        prompt=transcript,
        attachments=attachments,
        model=model,
        options={
            'transcript': transcript,
            'topic_prompt': topic_prompt,
            'target_level': target_level,
            'rubric_summary': rubric_summary,
            'rubric_criteria': list(rubric_criteria or []),
            'extra_prompt': extra_prompt,
        },
        user=user,
        source_ref=source_ref,
    ))


def ai_text_to_speech(
    text: str,
    *,
    voice='',
    style='',
    speakers=None,
    model='',
    user=None,
    source_ref='',
) -> AIResponse:
    """Synthesize natural WAV audio from text using Gemini 3.8 Flash TTS (or forced TTS model)."""
    return dispatch_ai_request(AIRequest(
        task_type='text_to_speech',
        prompt=text,
        model=model,
        options={'voice': voice, 'style': style, 'speakers': speakers},
        user=user,
        source_ref=source_ref,
    ))


def ai_generate_text(
    prompt: str,
    *,
    system_instruction='',
    attachments=None,
    response_schema=None,
    model='',
    options=None,
    user=None,
    source_ref='',
) -> AIResponse:
    """General-purpose text / multimodal / structured JSON call on the unified AI Gateway protocol."""
    return dispatch_ai_request(AIRequest(
        task_type='generate_text',
        prompt=prompt,
        system_instruction=system_instruction,
        attachments=list(attachments or []),
        response_schema=response_schema,
        model=model,
        options=dict(options or {}),
        user=user,
        source_ref=source_ref,
    ))


__all__ = [
    'PROTOCOL_VERSION',
    'AIAttachment',
    'AIRequest',
    'AIResponse',
    'AIUsage',
    'BaseAiTaskHandler',
    'register_ai_task',
    'get_ai_task_handler',
    'list_ai_task_handlers',
    'dispatch_ai_request',
    'fetch_live_gemini_models',
    'get_builtin_model_catalog',
    'set_user_gemini_api_key',
    'delete_user_gemini_api_key',
    'resolve_api_key_for_user',
    'get_user_api_key_status',
    'user_has_any_ai_key_access',
    'mask_api_key',
    'ai_test_connection',
    'ai_ocr_image',
    'ai_transcribe_audio',
    'ai_evaluate_speaking',
    'ai_text_to_speech',
    'ai_generate_text',
]
