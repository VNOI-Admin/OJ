"""Built-in AI Task Handlers registered on the CSOJ LMS Gemini AI Gateway Protocol.

Built-in tasks:
  1. `ping`              — Kiểm tra kết nối Google AI Studio API Key.
  2. `generate_text`     — Tác vụ nền đa năng (văn bản / đa phương thức / JSON Schema) cho các tính năng sau này.
  3. `ocr_image`         — Nhận dạng văn bản từ hình ảnh (chữ in, viết tay, công thức Toán LaTeX, bảng Markdown).
  4. `transcribe_audio`  — Chuyển file âm thanh (ghi âm / HS upload) thành văn bản qua `gemini-transcribe-1`.
  5. `evaluate_speaking` — Chuyển văn bản + định lượng từ vựng, phân tích cú pháp/lỗi & chấm gợi ý bài Nói.
  6. `text_to_speech`    — Chuyển văn bản thành giọng nói WAV tự nhiên qua `gemini-3.8-flash-tts` (Gemini TTS).
"""

import base64
import re
from typing import Any, Dict, List

from lms.services.ai_gateway.client import (
    AiExecutionContext,
    extract_usage,
    parse_json_output,
)
from lms.services.ai_gateway.protocol import (
    AIRequest,
    AIResponse,
    BaseAiTaskHandler,
    register_ai_task,
)


DEFAULT_AI_TASK_PROMPTS: Dict[str, str] = {
    'ocr_image': (
        'Bạn là chuyên gia nhận dạng văn bản (OCR) học thuật cho hệ thống CSOJ LMS.\n'
        '- Ngôn ngữ ưu tiên: {{language_hint}}.\n'
        '- Giữ nguyên cấu trúc đoạn văn, danh sách, bảng biểu (dạng bảng Markdown `|...|`).\n'
        '{{math_rule}}'
        '- Không bịa thêm nội dung không có trong ảnh; nếu chữ mờ hãy ghi chú vào `confidence_note`.\n'
        '- Trả về JSON đúng lược đồ yêu cầu.\n'
        '{{extra_note}}'
    ),
    'evaluate_speaking': (
        'Bạn là giám khảo chấm thi Nói (Speaking) chuyên nghiệp theo Chương trình GDPT 2018 & khung CEFR.\n'
        '- Trình độ mục tiêu: {{target_level}}.\n'
        '{{topic_prompt}}'
        '{{rubric_summary}}'
        '{{transcript_block}}'
        '{{extra_prompt}}'
        '\nNHIỆM VỤ BẮT BUỘC:\n'
        '1. Chép lại chính xác lời nói nguyên văn vào trường `transcript` (nếu đầu vào là âm thanh; nếu đã có sẵn transcript ở trên thì giữ nguyên).\n'
        '2. Đánh giá định lượng & chất lượng từ vựng (`lexical_assessment`: cụm từ tốt, từ lặp, từ đệm như um/uh/like).\n'
        '3. Phân tích các cấu trúc câu học sinh đã sử dụng (`sentence_structures`: loại cấu trúc như câu đơn/ghép/phức/mệnh đề quan hệ/bị động/điều kiện..., trích dẫn nguyên văn câu nói, đánh giá chất lượng và nhận xét tiếng Việt).\n'
        '4. Liệt kê chi tiết các lỗi cú pháp, ngữ pháp, thì động từ, giới từ, dùng từ sai (`grammar_errors`: câu gốc, câu sửa, loại lỗi, giải thích ngắn bằng tiếng Việt).\n'
        '5. Đánh giá độ trôi chảy/phát âm (`fluency_and_pronunciation_vi`), mức độ bám đề (`task_achievement_vi`), điểm mạnh, hướng cải thiện và gợi ý điểm thang 10 (`suggested_score_10`).\n'
        '6. Nếu có bảng tiêu chí Rubric ở trên, BẮT BUỘC điền `rubric_suggestions` cho TỪNG tiêu chí (đúng `criterion_id`, chọn đúng `suggested_level_key` từ các mức của tiêu chí đó, ghi rõ `suggested_points`, trích dẫn `evidence_quote` làm minh chứng và giải thích `reason_vi`).\n'
        '7. Trả về DUY NHẤT JSON đúng lược đồ yêu cầu.'
    ),
    'transcribe_audio': (
        'Transcribe this audio accurately verbatim without adding commentary. '
        'Preserve natural punctuation and speaker turns if multiple speakers are present.'
    ),
    'text_to_speech': 'clear, natural, well-paced educational narrator',
    'generate_text': (
        'Bạn là trợ lý học thuật chuyên nghiệp cho hệ thống CSOJ LMS (Chương trình GDPT 2018). '
        'Trả lời chính xác, rõ ràng, chuẩn Markdown và LaTeX ($...$ / $$...$$).'
    ),
}

AI_TASK_PROMPT_META: List[Dict[str, Any]] = [
    {
        'task_type': 'ocr_image',
        'label': 'OCR Hình ảnh → Văn bản / LaTeX',
        'placeholders': ['{{language_hint}}', '{{math_rule}}', '{{extra_note}}'],
        'help': 'Prompt hướng dẫn Gemini nhận dạng chữ in, chữ viết tay, công thức Toán và bảng biểu từ ảnh.',
    },
    {
        'task_type': 'evaluate_speaking',
        'label': 'Đánh giá bài Nói (Từ vựng, Cú pháp, Lỗi)',
        'placeholders': ['{{target_level}}', '{{topic_prompt}}', '{{rubric_summary}}', '{{transcript_block}}', '{{extra_prompt}}'],
        'help': 'Prompt chấm gợi ý, định lượng từ ngữ và liệt kê lỗi ngữ pháp/cú pháp cho bài thi Nói.',
    },
    {
        'task_type': 'transcribe_audio',
        'label': 'Chuyển Âm thanh → Văn bản (STT)',
        'placeholders': [],
        'help': 'Prompt áp dụng khi dùng model đa phương thức (như gemini-helium) làm STT dự phòng.',
    },
    {
        'task_type': 'text_to_speech',
        'label': 'Phong cách đọc mặc định (Gemini TTS Style)',
        'placeholders': [],
        'help': 'Mô tả sắc thái/tốc độ giọng đọc mặc định (speech_metadata.style) khi không nhập phong cách riêng.',
    },
    {
        'task_type': 'generate_text',
        'label': 'System Instruction mặc định (Văn bản / Đa năng)',
        'placeholders': [],
        'help': 'Chỉ dẫn hệ thống mặc định cho các tác vụ sinh văn bản/JSON mở rộng sau này.',
    },
]


def render_prompt_template(template_text: str, variables: Dict[str, str]) -> str:
    """Safely substitute `{{var}}` placeholders without choking on `{}` inside LaTeX or JSON."""
    text = str(template_text or '')
    for k, v in (variables or {}).items():
        text = text.replace('{{' + k + '}}', str(v or ''))
    return text.strip()


def resolve_task_prompt_template(task_type: str, ctx: AiExecutionContext) -> str:
    """Resolution priority: caller personal prompt -> site-wide admin default -> built-in default."""
    rec = getattr(ctx, 'user_key_record', None)
    if rec is not None and isinstance(getattr(rec, 'task_prompts_json', None), dict):
        custom = str(rec.task_prompts_json.get(task_type) or '').strip()
        if custom:
            return custom
    site_prompts = (ctx.gateway_cfg or {}).get('task_prompts') or {}
    if isinstance(site_prompts, dict):
        site_custom = str(site_prompts.get(task_type) or '').strip()
        if site_custom:
            return site_custom
    return DEFAULT_AI_TASK_PROMPTS.get(task_type, '')


def _count_lexical_stats(text: str) -> Dict[str, Any]:
    """Deterministic Python quantitative word metrics complementing AI evaluation."""
    words = re.findall(r"[A-Za-zÀ-ỹ0-9]+(?:['’-][A-Za-zÀ-ỹ0-9]+)*", text or '')
    total = len(words)
    lower_words = [w.lower() for w in words]
    unique = len(set(lower_words))
    ttr = round(unique / total, 3) if total > 0 else 0.0
    sentences = [s.strip() for s in re.split(r'[.!?]+', text or '') if s.strip()]
    avg_sentence_len = round(total / len(sentences), 1) if sentences else 0.0
    return {
        'word_count': total,
        'unique_word_count': unique,
        'lexical_diversity_ttr': ttr,
        'sentence_count': len(sentences),
        'avg_words_per_sentence': avg_sentence_len,
    }


@register_ai_task
class PingTaskHandler(BaseAiTaskHandler):
    task_type = 'ping'
    label = 'Kiểm tra kết nối API Key'
    description = 'Gửi yêu cầu siêu nhẹ tới Gemini API để xác nhận khóa Google AI Studio hoạt động.'
    api_version = 'v1'
    allow_when_disabled = True

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        client = ctx.get_client(api_version='v1', timeout_ms=20_000)
        interaction = client.interactions.create(
            model=ctx.model,
            input='Reply with exactly one word: PONG',
            store=False,
        )
        out_text = (getattr(interaction, 'output_text', None) or '').strip()
        return AIResponse(
            ok=True,
            model=ctx.model,
            text=out_text or 'PONG',
            data={'reply': out_text or 'PONG'},
            usage=extract_usage(interaction),
            raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
        )


@register_ai_task
class GenerateTextTaskHandler(BaseAiTaskHandler):
    task_type = 'generate_text'
    label = 'Sinh văn bản / JSON đa năng'
    description = 'Tác vụ nền tổng quát hỗ trợ văn bản, hình ảnh, âm thanh, tài liệu và đầu ra JSON Schema.'
    api_version = 'v1'

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        if not (req.prompt or '').strip() and not req.attachments:
            raise ValueError('Cần cung cấp nội dung prompt hoặc ít nhất 1 tệp đính kèm.')

        client = ctx.get_client(api_version=self.api_version)
        uploaded_names: List[str] = []
        try:
            content_parts: List[Dict[str, Any]] = []
            for att in req.attachments:
                blk, up_name = ctx.build_media_input_block(client, att)
                if up_name:
                    uploaded_names.append(up_name)
                content_parts.append(blk)
            if (req.prompt or '').strip():
                content_parts.append({'type': 'text', 'text': req.prompt})

            kwargs: Dict[str, Any] = {
                'model': ctx.model,
                'input': content_parts if req.attachments else req.prompt,
                'store': False,
            }
            sys_inst = (req.system_instruction or '').strip() or resolve_task_prompt_template('generate_text', ctx)
            if sys_inst:
                kwargs['system_instruction'] = sys_inst
            gen_cfg: Dict[str, Any] = {}
            if 'temperature' in req.options:
                gen_cfg['temperature'] = float(req.options['temperature'])
            if 'thinking_level' in req.options:
                gen_cfg['thinking_level'] = str(req.options['thinking_level'])
            if gen_cfg:
                kwargs['generation_config'] = gen_cfg
            if req.response_schema:
                kwargs['response_format'] = {
                    'type': 'text',
                    'mime_type': 'application/json',
                    'schema': req.response_schema,
                }

            interaction = client.interactions.create(**kwargs)
            out_text = (getattr(interaction, 'output_text', None) or '').strip()
            parsed = parse_json_output(out_text) if req.response_schema else None
            return AIResponse(
                ok=True,
                model=ctx.model,
                text=out_text,
                data=parsed,
                usage=extract_usage(interaction),
                raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
            )
        finally:
            ctx.cleanup_uploaded_files(client, uploaded_names)


OCR_IMAGE_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'text_markdown': {'type': 'string'},
        'plain_text': {'type': 'string'},
        'detected_language': {'type': 'string'},
        'has_math': {'type': 'boolean'},
        'confidence_note': {'type': 'string'},
    },
    'required': ['text_markdown', 'plain_text', 'detected_language', 'has_math'],
}


@register_ai_task
class OcrImageTaskHandler(BaseAiTaskHandler):
    task_type = 'ocr_image'
    label = 'Nhận dạng văn bản từ hình ảnh (OCR)'
    description = 'Trích xuất chính xác chữ in, chữ viết tay, công thức Toán (LaTeX $...$) và bảng biểu Markdown từ ảnh tải lên.'
    api_version = 'v1'

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        images = [a for a in (req.attachments or []) if a.kind == 'image']
        if not images:
            raise ValueError('Tác vụ OCR yêu cầu ít nhất 1 tệp hình ảnh đính kèm.')

        language_hint = str(req.options.get('language_hint') or 'Tiếng Việt / Tiếng Anh').strip()
        preserve_math = bool(req.options.get('preserve_math', True))
        extra_note = (req.prompt or '').strip()

        math_rule = (
            '- Mọi công thức Toán/Lý/Hóa viết chuẩn LaTeX bằng `$...$` (inline) hoặc `$$...$$` (display).\n'
            if preserve_math else ''
        )
        extra_block = f'- Yêu cầu bổ sung: {extra_note}\n' if extra_note else ''
        tpl = resolve_task_prompt_template('ocr_image', ctx)
        instruction = render_prompt_template(tpl, {
            'language_hint': language_hint,
            'math_rule': math_rule,
            'extra_note': extra_block,
        })

        client = ctx.get_client(api_version='v1')
        uploaded_names: List[str] = []
        try:
            parts: List[Dict[str, Any]] = []
            for img in images:
                blk, up_name = ctx.build_media_input_block(client, img)
                if up_name:
                    uploaded_names.append(up_name)
                parts.append(blk)
            parts.append({'type': 'text', 'text': instruction})

            interaction = client.interactions.create(
                model=ctx.model,
                input=parts,
                store=False,
                response_format={
                    'type': 'text',
                    'mime_type': 'application/json',
                    'schema': OCR_IMAGE_SCHEMA,
                },
            )
            raw_text = (getattr(interaction, 'output_text', None) or '').strip()
            data = parse_json_output(raw_text) or {
                'text_markdown': raw_text,
                'plain_text': raw_text,
                'detected_language': '',
                'has_math': '$' in raw_text,
                'confidence_note': '',
            }
            return AIResponse(
                ok=True,
                model=ctx.model,
                text=str(data.get('text_markdown') or data.get('plain_text') or raw_text),
                data=data,
                usage=extract_usage(interaction),
                raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
            )
        finally:
            ctx.cleanup_uploaded_files(client, uploaded_names)


@register_ai_task
class TranscribeAudioTaskHandler(BaseAiTaskHandler):
    task_type = 'transcribe_audio'
    label = 'Chuyển âm thanh thành văn bản (STT)'
    description = 'Chuyển file ghi âm hoặc file âm thanh học sinh upload thành văn bản bằng Gemini Transcribe 1.'
    api_version = 'v1beta'

    def resolve_model(self, req: AIRequest, gateway_cfg: Dict[str, Any]) -> str:
        return (req.model or gateway_cfg.get('default_stt_model') or 'gemini-transcribe-1').strip()

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        audios = [a for a in (req.attachments or []) if a.kind == 'audio']
        if not audios:
            raise ValueError('Tác vụ chuyển âm thanh thành văn bản yêu cầu 1 tệp âm thanh đính kèm.')

        audio_att = audios[0]
        mode_type = str(req.options.get('mode') or 'verbatim').strip().lower()
        if mode_type not in ('verbatim', 'smart'):
            mode_type = 'verbatim'
        language_codes = req.options.get('language_codes') or []
        if isinstance(language_codes, str):
            language_codes = [c.strip() for c in language_codes.split(',') if c.strip()]
        custom_vocab = req.options.get('custom_vocabulary') or []
        if isinstance(custom_vocab, str):
            custom_vocab = [v.strip() for v in custom_vocab.split(',') if v.strip()]
        diarize = bool(req.options.get('diarization', False))

        client = ctx.get_client(api_version='v1beta')
        uploaded_names: List[str] = []
        try:
            # Prefer Files API upload for gemini-transcribe-1 reliability across formats
            blk, up_name = ctx.build_media_input_block(
                client,
                audio_att,
                force_files_api=bool(ctx.model.startswith('gemini-transcribe')),
            )
            if up_name:
                uploaded_names.append(up_name)

            kwargs: Dict[str, Any] = {
                'model': ctx.model,
                'input': [blk],
                'store': False,
            }
            if ctx.model.startswith('gemini-transcribe'):
                mode_cfg: Any = 'smart' if mode_type == 'smart' else {'type': 'verbatim'}
                if mode_type == 'verbatim' and diarize:
                    mode_cfg['diarization_mode'] = 'speaker'
                t_cfg: Dict[str, Any] = {'mode': mode_cfg}
                if language_codes:
                    t_cfg['language_codes'] = list(language_codes)[:5]
                if custom_vocab:
                    t_cfg['custom_vocabulary'] = list(custom_vocab)[:1000]
                kwargs['generation_config'] = {'transcription_config': t_cfg}
            else:
                stt_prompt = resolve_task_prompt_template('transcribe_audio', ctx)
                kwargs['input'] = [
                    blk,
                    {
                        'type': 'text',
                        'text': stt_prompt or 'Transcribe this audio accurately verbatim without adding commentary.',
                    },
                ]

            interaction = client.interactions.create(**kwargs)
            transcript = (getattr(interaction, 'output_text', None) or '').strip()
            stats = _count_lexical_stats(transcript)
            return AIResponse(
                ok=True,
                model=ctx.model,
                text=transcript,
                data={
                    'transcript': transcript,
                    'mode': mode_type,
                    'language_codes': language_codes,
                    **stats,
                },
                usage=extract_usage(interaction),
                raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
            )
        finally:
            ctx.cleanup_uploaded_files(client, uploaded_names)


SPEAKING_EVAL_SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': {
        'transcript': {'type': 'string'},
        'language': {'type': 'string'},
        'cefr_estimate': {'type': 'string'},
        'suggested_score_10': {'type': 'number'},
        'lexical_assessment': {
            'type': 'object',
            'properties': {
                'vocabulary_level': {'type': 'string'},
                'good_phrases': {'type': 'array', 'items': {'type': 'string'}},
                'repeated_words': {'type': 'array', 'items': {'type': 'string'}},
                'filler_words': {'type': 'array', 'items': {'type': 'string'}},
                'summary_vi': {'type': 'string'},
            },
            'required': ['vocabulary_level', 'good_phrases', 'repeated_words', 'filler_words', 'summary_vi'],
        },
        'sentence_structures': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'structure_type': {'type': 'string'},
                    'example_quote': {'type': 'string'},
                    'quality': {'type': 'string'},
                    'note_vi': {'type': 'string'},
                },
                'required': ['structure_type', 'example_quote', 'quality', 'note_vi'],
            },
        },
        'grammar_errors': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'original': {'type': 'string'},
                    'correction': {'type': 'string'},
                    'category': {'type': 'string'},
                    'explanation_vi': {'type': 'string'},
                },
                'required': ['original', 'correction', 'category', 'explanation_vi'],
            },
        },
        'fluency_and_pronunciation_vi': {'type': 'string'},
        'task_achievement_vi': {'type': 'string'},
        'strengths_vi': {'type': 'array', 'items': {'type': 'string'}},
        'improvements_vi': {'type': 'array', 'items': {'type': 'string'}},
        'rubric_suggestions': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'criterion_id': {'type': 'integer'},
                    'criterion_title': {'type': 'string'},
                    'suggested_level_key': {'type': 'string'},
                    'suggested_level_label': {'type': 'string'},
                    'suggested_points': {'type': 'number'},
                    'evidence_quote': {'type': 'string'},
                    'reason_vi': {'type': 'string'},
                },
                'required': [
                    'criterion_id',
                    'criterion_title',
                    'suggested_level_key',
                    'suggested_level_label',
                    'suggested_points',
                    'evidence_quote',
                    'reason_vi',
                ],
            },
        },
    },
    'required': [
        'transcript',
        'language',
        'cefr_estimate',
        'suggested_score_10',
        'lexical_assessment',
        'sentence_structures',
        'grammar_errors',
        'fluency_and_pronunciation_vi',
        'task_achievement_vi',
        'strengths_vi',
        'improvements_vi',
        'rubric_suggestions',
    ],
}


@register_ai_task
class EvaluateSpeakingTaskHandler(BaseAiTaskHandler):
    task_type = 'evaluate_speaking'
    label = 'Chuyển văn bản & Đánh giá bài Nói (Từ vựng, Cú pháp, Lỗi)'
    description = 'Nhận file ghi âm/upload hoặc văn bản bài nói: chép lời, định lượng từ vựng, phát hiện lỗi ngữ pháp/cú pháp và nhận xét bằng tiếng Việt.'
    api_version = 'v1'

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        audios = [a for a in (req.attachments or []) if a.kind == 'audio']
        provided_transcript = str(req.options.get('transcript') or req.prompt or '').strip()
        if not audios and not provided_transcript:
            raise ValueError('Cần cung cấp tệp âm thanh bài nói hoặc văn bản transcript để đánh giá.')

        topic_prompt = str(req.options.get('topic_prompt') or '').strip()
        target_level = str(req.options.get('target_level') or 'THPT (A2–B2)').strip()
        rubric_summary = str(req.options.get('rubric_summary') or '').strip()
        rubric_criteria = req.options.get('rubric_criteria') or []
        extra_prompt = str(req.options.get('extra_prompt') or '').strip()

        if isinstance(rubric_criteria, list) and rubric_criteria:
            lines = ['Bảng tiêu chí Rubric chính thức (hãy chọn đúng `criterion_id` và `suggested_level_key`):']
            for rc in rubric_criteria:
                cid = rc.get('criterion_id')
                ctitle = rc.get('title', '')
                cmax = rc.get('max_points', '')
                lv_parts = []
                for lv in (rc.get('levels') or []):
                    lv_parts.append(f"{lv.get('key')}={lv.get('label')} ({lv.get('points')}đ: {lv.get('desc', '')})")
                lines.append(f"  * criterion_id={cid} | {ctitle} (tối đa {cmax}đ): " + ' ; '.join(lv_parts))
            rubric_summary = ('\n'.join(lines) + ('\n' + rubric_summary if rubric_summary else '')).strip()

        topic_block = f'- Đề bài nói học sinh được giao:\n{topic_prompt}\n' if topic_prompt else ''
        rubric_block = f'- Tiêu chí Rubric chấm điểm:\n{rubric_summary}\n' if rubric_summary else ''
        transcript_block = (
            f'- Bản ghi lời nói đã nhận dạng (giữ nguyên làm transcript):\n"""\n{provided_transcript}\n"""\n'
            if (provided_transcript and not audios) else ''
        )
        extra_block = f'- YÊU CẦU BỔ SUNG TỪ GIÁM KHẢO:\n{extra_prompt}\n' if extra_prompt else ''
        tpl = resolve_task_prompt_template('evaluate_speaking', ctx)
        eval_prompt = render_prompt_template(tpl, {
            'target_level': target_level,
            'topic_prompt': topic_block,
            'rubric_summary': rubric_block,
            'transcript_block': transcript_block,
            'extra_prompt': extra_block,
        })

        client = ctx.get_client(api_version='v1')
        uploaded_names: List[str] = []
        try:
            parts: List[Dict[str, Any]] = []
            if audios:
                blk, up_name = ctx.build_media_input_block(client, audios[0])
                if up_name:
                    uploaded_names.append(up_name)
                parts.append(blk)
            parts.append({'type': 'text', 'text': eval_prompt})

            interaction = client.interactions.create(
                model=ctx.model,
                input=parts,
                store=False,
                response_format={
                    'type': 'text',
                    'mime_type': 'application/json',
                    'schema': SPEAKING_EVAL_SCHEMA,
                },
            )
            raw_text = (getattr(interaction, 'output_text', None) or '').strip()
            data = parse_json_output(raw_text) or {'transcript': provided_transcript or raw_text}
            transcript_final = str(data.get('transcript') or provided_transcript or '')
            data['quantitative_metrics'] = _count_lexical_stats(transcript_final)
            return AIResponse(
                ok=True,
                model=ctx.model,
                text=transcript_final,
                data=data,
                usage=extract_usage(interaction),
                raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
            )
        finally:
            ctx.cleanup_uploaded_files(client, uploaded_names)


@register_ai_task
class TextToSpeechTaskHandler(BaseAiTaskHandler):
    task_type = 'text_to_speech'
    label = 'Chuyển văn bản thành giọng nói (Gemini TTS)'
    description = 'Tạo tệp âm thanh WAV tự nhiên (đơn giọng hoặc hội thoại nhiều người) bằng Gemini 3.8 Flash TTS.'
    api_version = 'v1beta'

    def resolve_model(self, req: AIRequest, gateway_cfg: Dict[str, Any]) -> str:
        return (req.model or gateway_cfg.get('default_tts_model') or 'gemini-3.8-flash-tts').strip()

    def execute(self, req: AIRequest, ctx: AiExecutionContext) -> AIResponse:
        text = (req.prompt or '').strip()
        if not text:
            raise ValueError('Vui lòng nhập nội dung văn bản cần chuyển thành âm thanh.')
        if len(text) > 12000:
            raise ValueError('Văn bản TTS vượt quá giới hạn 12.000 ký tự mỗi lượt.')

        voice = str(req.options.get('voice') or ctx.gateway_cfg.get('default_tts_voice') or 'Kore').strip()
        style = str(req.options.get('style') or '').strip() or resolve_task_prompt_template('text_to_speech', ctx)
        speakers = req.options.get('speakers')  # Optional list of {'speaker': 'A', 'voice': 'Kore'}

        content_item: Dict[str, Any] = {'type': 'text', 'text': text}
        if style:
            content_item['annotations'] = [{'type': 'speech_metadata', 'style': style}]

        if isinstance(speakers, list) and speakers:
            speech_config = [
                {
                    'speaker': str(sp.get('speaker') or f'Speaker {i + 1}'),
                    'voice': str(sp.get('voice') or voice),
                }
                for i, sp in enumerate(speakers[:6])
            ]
        else:
            speech_config = [{'voice': voice}]

        client = ctx.get_client(api_version='v1beta')
        interaction = client.interactions.create(
            model=ctx.model,
            input=[{'type': 'user_input', 'content': [content_item]}],
            response_format={'type': 'audio'},
            generation_config={'speech_config': speech_config},
            store=False,
        )
        out_audio = getattr(interaction, 'output_audio', None)
        if not out_audio or not getattr(out_audio, 'data', None):
            return AIResponse(
                ok=False,
                model=ctx.model,
                error_code='EMPTY_AUDIO',
                error_message='Gemini TTS không trả về dữ liệu âm thanh.',
                usage=extract_usage(interaction),
                raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
            )

        raw_data = out_audio.data
        audio_bytes = base64.b64decode(raw_data) if isinstance(raw_data, str) else bytes(raw_data)
        audio_mime = str(getattr(out_audio, 'mime_type', None) or 'audio/wav')
        return AIResponse(
            ok=True,
            model=ctx.model,
            text=text[:200],
            data={
                'voice': voice,
                'style': style,
                'audio_mime': audio_mime,
                'audio_size_bytes': len(audio_bytes),
            },
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
            usage=extract_usage(interaction),
            raw_interaction_id=str(getattr(interaction, 'id', '') or ''),
        )
