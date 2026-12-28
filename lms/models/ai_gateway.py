"""Singleton runtime configuration and audit log for the CSOJ LMS Gemini AI Gateway."""

import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import models


AI_GATEWAY_SETTING_CACHE_KEY = 'lms_ai_gateway_setting_v1'
AI_GATEWAY_SETTING_CACHE_TTL = 30

GEMINI_TEXT_MODEL_CHOICES = [
    ('gemini-helium', 'Gemini Helium (Mặc định — Nhanh, đa phương thức 1M token)'),
    ('gemini-4-neon', 'Gemini 4 Neon (Thông minh cao, phản hồi nhanh)'),
    ('gemini-4-carbon', 'Gemini 4 Carbon (Suy luận chuyên sâu nhất)'),
    ('gemini-3.5-flash-lite', 'Gemini 3.5 Flash-Lite (Siêu nhanh, tiết kiệm chi phí)'),
]

GEMINI_STT_MODEL_CHOICES = [
    ('gemini-transcribe-1', 'Gemini Transcribe 1 (Chuyên dụng STT, 93 ngôn ngữ, tới 8 giờ)'),
    ('gemini-helium', 'Gemini Helium (Đa phương thức dự phòng)'),
]

GEMINI_TTS_MODEL_CHOICES = [
    ('gemini-3.8-flash-tts', 'Gemini 3.8 Flash TTS (Biểu cảm tự nhiên, đa giọng)'),
    ('gemini-3.8-flash-lite-tts', 'Gemini 3.8 Flash-Lite TTS (Nhanh, chi phí thấp)'),
]

GEMINI_TTS_VOICE_CHOICES = [
    ('Kore', 'Kore (Nữ — rõ ràng, trang trọng)'),
    ('Puck', 'Puck (Nam — trẻ trung, năng động)'),
    ('Charon', 'Charon (Nam — trầm ấm, chuẩn mực)'),
    ('Fenrir', 'Fenrir (Nam — mạnh mẽ, dứt khoát)'),
    ('Aoede', 'Aoede (Nữ — nhẹ nhàng, tự nhiên)'),
    ('Leda', 'Leda (Nữ — truyền cảm, kể chuyện)'),
    ('Orus', 'Orus (Nam — điềm tĩnh, giảng bài)'),
    ('Zephyr', 'Zephyr (Nữ — tươi sáng, thân thiện)'),
]

AI_LOG_STATUS_CHOICES = [
    ('ok', 'Thành công'),
    ('error', 'Lỗi'),
    ('rate_limited', 'Vượt giới hạn tốc độ'),
    ('disabled', 'Đang tắt'),
]


class AiGatewaySetting(models.Model):
    """Site-wide live configuration for Google AI Studio (Gemini) integration."""

    enabled = models.BooleanField(
        default=True,
        verbose_name='Bật dịch vụ AI Gateway (Google AI Studio)',
        help_text='Tắt để tạm ngưng mọi lệnh gọi Gemini API trên toàn hệ thống mà không cần khởi động lại server.',
    )
    allow_teachers = models.BooleanField(
        default=True,
        verbose_name='Cho phép giáo viên sử dụng các chức năng AI',
        help_text='Nếu tắt, chỉ Quản trị viên mới được phép gọi các tác vụ AI.',
    )
    default_text_model = models.CharField(
        max_length=64,
        choices=GEMINI_TEXT_MODEL_CHOICES,
        default='gemini-helium',
        verbose_name='Model mặc định (OCR ảnh, Phân tích Nói, Văn bản)',
    )
    default_stt_model = models.CharField(
        max_length=64,
        choices=GEMINI_STT_MODEL_CHOICES,
        default='gemini-transcribe-1',
        verbose_name='Model nhận dạng giọng nói (STT)',
    )
    default_tts_model = models.CharField(
        max_length=64,
        choices=GEMINI_TTS_MODEL_CHOICES,
        default='gemini-3.8-flash-tts',
        verbose_name='Model đọc văn bản (Gemini TTS)',
    )
    default_tts_voice = models.CharField(
        max_length=32,
        choices=GEMINI_TTS_VOICE_CHOICES,
        default='Kore',
        verbose_name='Giọng đọc TTS mặc định',
    )
    timeout_seconds = models.PositiveSmallIntegerField(
        default=90,
        verbose_name='Timeout gọi API (giây)',
    )
    rate_limit_per_min = models.PositiveSmallIntegerField(
        default=15,
        verbose_name='Giới hạn lượt gọi / phút / người dùng',
    )
    max_daily_calls = models.PositiveIntegerField(
        default=500,
        verbose_name='Hạn mức gọi API toàn hệ thống / ngày (0 = không giới hạn)',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'lms'
        verbose_name = 'Cấu hình AI Gateway (Google AI Studio)'
        verbose_name_plural = 'Cấu hình AI Gateway (Google AI Studio)'

    def __str__(self):
        state = 'BẬT' if self.enabled else 'TẮT'
        return f'AI Gateway ({state} · {self.default_text_model} · {self.default_stt_model} · {self.default_tts_model})'

    def clean_values(self):
        self.timeout_seconds = max(15, min(300, int(self.timeout_seconds or 90)))
        self.rate_limit_per_min = max(1, min(120, int(self.rate_limit_per_min or 15)))
        self.max_daily_calls = max(0, min(100000, int(self.max_daily_calls or 0)))

    def save(self, *args, **kwargs):
        self.pk = 1
        self.clean_values()
        super().save(*args, **kwargs)
        cache.delete(AI_GATEWAY_SETTING_CACHE_KEY)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def get_cached(cls):
        cached = cache.get(AI_GATEWAY_SETTING_CACHE_KEY)
        if cached is not None:
            return cached
        try:
            obj = cls.get_solo()
            data = {
                'enabled': bool(obj.enabled),
                'allow_teachers': bool(obj.allow_teachers),
                'default_text_model': obj.default_text_model or 'gemini-helium',
                'default_stt_model': obj.default_stt_model or 'gemini-transcribe-1',
                'default_tts_model': obj.default_tts_model or 'gemini-3.8-flash-tts',
                'default_tts_voice': obj.default_tts_voice or 'Kore',
                'timeout_seconds': int(obj.timeout_seconds or 90),
                'rate_limit_per_min': int(obj.rate_limit_per_min or 15),
                'max_daily_calls': int(obj.max_daily_calls or 0),
            }
            cache.set(AI_GATEWAY_SETTING_CACHE_KEY, data, timeout=AI_GATEWAY_SETTING_CACHE_TTL)
            return data
        except Exception:
            return {
                'enabled': True,
                'allow_teachers': True,
                'default_text_model': 'gemini-helium',
                'default_stt_model': 'gemini-transcribe-1',
                'default_tts_model': 'gemini-3.8-flash-tts',
                'default_tts_voice': 'Kore',
                'timeout_seconds': 90,
                'rate_limit_per_min': 15,
                'max_daily_calls': 500,
            }


class AiRequestLog(models.Model):
    """Audit & telemetry record for every AI Gateway invocation (never stores API keys or raw binary files)."""

    request_id = models.CharField(max_length=40, default='', db_index=True)
    task_type = models.CharField(max_length=48, db_index=True)
    model_name = models.CharField(max_length=80, blank=True, default='')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='lms_ai_logs',
    )
    status = models.CharField(max_length=20, choices=AI_LOG_STATUS_CHOICES, default='ok', db_index=True)
    latency_ms = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    source_ref = models.CharField(max_length=120, blank=True, default='')
    error_code = models.CharField(max_length=48, blank=True, default='')
    error_message = models.CharField(max_length=500, blank=True, default='')
    meta_json = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        app_label = 'lms'
        ordering = ['-created_at']
        verbose_name = 'Nhật ký gọi AI Gateway'
        verbose_name_plural = 'Nhật ký gọi AI Gateway'

    def save(self, *args, **kwargs):
        if not self.request_id:
            self.request_id = uuid.uuid4().hex[:24]
        super().save(*args, **kwargs)

    def __str__(self):
        return f'[{self.status}] {self.task_type} ({self.model_name}) {self.latency_ms}ms'
