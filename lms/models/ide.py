"""Singleton runtime configuration for the CSOJ/LMS Monaco IDE Code Runner."""

from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils.translation import gettext as _


IDE_SETTING_CACHE_KEY = 'lms_ide_runner_setting_v1'
IDE_SETTING_CACHE_TTL = 15

EXECUTION_MODE_CHOICES = [
    ('celery', 'Celery Worker (Bất đồng bộ — khuyến nghị, không chiếm uWSGI)'),
    ('sync', 'Chạy trực tiếp trên web worker (có giới hạn số luồng đồng thời)'),
]

CPP_OPT_CHOICES = [
    ('-O0', '-O0 (Biên dịch nhanh nhất, ít RAM — khuyến nghị cho Chạy thử)'),
    ('-O1', '-O1 (Cân bằng tốc độ biên dịch & thực thi)'),
    ('-O2', '-O2 (Tối ưu tối đa như máy chấm, tốn CPU/RAM hơn)'),
]


class IdeRunnerSetting(models.Model):
    """Site-wide live configuration for Monaco IDE Try-Run (F9) without restarting uWSGI."""

    enabled = models.BooleanField(
        default=True,
        verbose_name='Bật chức năng Chạy thử (F9)',
        help_text='Tắt để khóa toàn bộ tính năng Chạy thử (F9) trên cả CSOJ và LMS (vẫn cho soạn code và Nộp bài).',
    )
    disable_in_contest = models.BooleanField(
        default=True,
        verbose_name='Tự động khóa Chạy thử khi HS đang thi Contest CSOJ',
        help_text='Khi bật, học sinh đang tham gia kỳ thi Contest CSOJ sẽ chỉ được Nộp bài, không dùng được nút Chạy thử (F9).',
    )
    execution_mode = models.CharField(
        max_length=16,
        choices=EXECUTION_MODE_CHOICES,
        default='celery',
        verbose_name='Chế độ thực thi',
    )
    max_concurrent = models.PositiveSmallIntegerField(
        default=3,
        verbose_name='Số luồng chạy thử đồng thời tối đa',
        help_text='Khuyến nghị 3–4 trên server 7 uWSGI workers để luôn chừa tài nguyên phục vụ web.',
    )
    cpp_opt_level = models.CharField(
        max_length=8,
        choices=CPP_OPT_CHOICES,
        default='-O0',
        verbose_name='Mức tối ưu biên dịch C/C++ khi Chạy thử',
    )
    max_time_limit_sec = models.FloatField(
        default=2.0,
        verbose_name='Giới hạn thời gian chạy thử tối đa (giây)',
    )
    rate_limit_per_min = models.PositiveSmallIntegerField(
        default=20,
        verbose_name='Giới hạn lượt chạy thử / phút / người dùng',
    )
    disabled_message = models.CharField(
        max_length=255,
        default='Chức năng Chạy thử (F9) đang tạm khóa. Bạn vẫn có thể soạn code và bấm Nộp bài trực tiếp.',
        verbose_name='Thông báo khi Chạy thử đang tắt',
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
        verbose_name = 'Cấu hình Chạy thử Monaco IDE'
        verbose_name_plural = 'Cấu hình Chạy thử Monaco IDE'

    def __str__(self):
        state = 'BẬT' if self.enabled else 'TẮT'
        return f'IDE Runner ({state} · {self.execution_mode} · max={self.max_concurrent} · {self.cpp_opt_level})'

    def clean_values(self):
        self.max_concurrent = max(1, min(16, int(self.max_concurrent or 3)))
        self.max_time_limit_sec = max(0.5, min(5.0, float(self.max_time_limit_sec or 2.0)))
        self.rate_limit_per_min = max(3, min(120, int(self.rate_limit_per_min or 20)))
        if self.cpp_opt_level not in ('-O0', '-O1', '-O2'):
            self.cpp_opt_level = '-O0'
        if self.execution_mode not in ('celery', 'sync'):
            self.execution_mode = 'celery'

    def save(self, *args, **kwargs):
        self.pk = 1
        self.clean_values()
        super().save(*args, **kwargs)
        cache.delete(IDE_SETTING_CACHE_KEY)

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def get_cached(cls):
        cached = cache.get(IDE_SETTING_CACHE_KEY)
        if cached is not None:
            return cached
        try:
            obj = cls.get_solo()
            data = {
                'enabled': bool(obj.enabled),
                'disable_in_contest': bool(obj.disable_in_contest),
                'execution_mode': obj.execution_mode,
                'max_concurrent': int(obj.max_concurrent),
                'cpp_opt_level': obj.cpp_opt_level,
                'max_time_limit_sec': float(obj.max_time_limit_sec),
                'rate_limit_per_min': int(obj.rate_limit_per_min),
                'disabled_message': obj.disabled_message or 'Chức năng Chạy thử (F9) đang tạm khóa.',
            }
            cache.set(IDE_SETTING_CACHE_KEY, data, timeout=IDE_SETTING_CACHE_TTL)
            return data
        except Exception:
            # Safe fallback during early migrations or unmigrated DB
            return {
                'enabled': True,
                'disable_in_contest': True,
                'execution_mode': 'celery',
                'max_concurrent': 3,
                'cpp_opt_level': '-O0',
                'max_time_limit_sec': 2.0,
                'rate_limit_per_min': 20,
                'disabled_message': 'Chức năng Chạy thử (F9) đang tạm khóa.',
            }


def is_ide_runner_allowed_for_request(request):
    """Server-side authoritative check whether Try-Run (F9) is allowed for the current request."""
    cfg = IdeRunnerSetting.get_cached()
    default_disabled_msgs = {
        'Chức năng Chạy thử (F9) đang tạm khóa.',
        'Chức năng Chạy thử (F9) đang tạm khóa. Bạn vẫn có thể soạn code và bấm Nộp bài trực tiếp.',
    }
    raw_disabled_msg = cfg['disabled_message']
    disabled_msg = _(raw_disabled_msg) if raw_disabled_msg in default_disabled_msgs else raw_disabled_msg
    if getattr(settings, 'LMS_CODE_RUNNER_BACKEND', 'auto') == 'disabled':
        return False, disabled_msg, cfg
    if not cfg['enabled']:
        return False, disabled_msg, cfg
    if cfg['disable_in_contest'] and bool(getattr(request, 'in_contest', False)):
        return (
            False,
            _('Đang trong kỳ thi Contest CSOJ: chức năng Chạy thử (F9) được tự động khóa. Hãy bấm Nộp bài để chấm.'),
            cfg,
        )
    return True, '', cfg
