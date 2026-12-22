"""Editable AI Prompt Templates managed centrally by Super Admins."""

from django.db import models

from judge.models import Profile

AI_PROMPT_CATEGORY_CHOICES = (
    ('html_ai', 'Học liệu tương tác HTML+JS (AI)'),
    ('question_bank', 'Ngân hàng câu hỏi (CT 2018)'),
    ('data_exchange', 'Nhập dữ liệu chung & Danh mục'),
    ('custom', 'Prompt tùy biến khác'),
)


class AiPromptTemplate(models.Model):
    """Stores customizable AI prompt templates used across CSOJ LMS.

    Only Super Admins (`user.is_superuser`) are permitted to create, edit, reset, or toggle templates.
    Placeholders use double-brace syntax `{{variable_name}}` so JSON/JS `{...}` blocks never collide.
    """

    code = models.SlugField(
        max_length=80,
        unique=True,
        verbose_name='Mã Prompt',
        help_text='Mã định danh duy nhất (VD: html_ai_resource, qbank_convert_json).',
    )
    title = models.CharField(max_length=200, verbose_name='Tên Prompt')
    category = models.CharField(
        max_length=32,
        choices=AI_PROMPT_CATEGORY_CHOICES,
        default='custom',
        db_index=True,
        verbose_name='Nhóm chức năng',
    )
    description = models.TextField(blank=True, verbose_name='Mô tả vị trí & mục đích sử dụng')
    template_body = models.TextField(verbose_name='Nội dung khuôn mẫu Prompt')
    variables_help = models.JSONField(
        default=list,
        blank=True,
        verbose_name='Danh sách biến động hỗ trợ',
        help_text='Mảng JSON [{"key": "...", "desc": "..."}] hiển thị để chèn nhanh.',
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name='Đang áp dụng',
        help_text='Tắt để tạm dùng lại mẫu mặc định trong mã nguồn mà không xóa nội dung đã sửa.',
    )
    is_system = models.BooleanField(
        default=False,
        verbose_name='Prompt hệ thống',
        help_text='Prompt lõi của LMS; không thể xóa cứng và luôn có thể khôi phục mặc định.',
    )
    version = models.PositiveIntegerField(default=1, verbose_name='Phiên bản')
    updated_by = models.ForeignKey(
        Profile,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='lms_updated_ai_prompts',
        verbose_name='Cập nhật bởi',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['category', 'code']
        verbose_name = 'Mẫu Prompt AI'
        verbose_name_plural = 'Quản lý Mẫu Prompt AI'

    def __str__(self):
        return f'[{self.code}] {self.title}'
