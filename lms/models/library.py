from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify

from lms.models.organization import GRADE_LEVEL_CHOICES, SHARE_SCOPE_CHOICES, Department, Subject, Topic


class ResourceTag(models.Model):
    """Flexible free-form tags for resources (e.g. #CT2018, #HSG, #Python)."""

    CATEGORY_CHOICES = [
        ('grade', 'Khối lớp'),
        ('topic', 'Chủ đề'),
        ('level', 'Mức độ nhận thức'),
        ('general', 'Chung'),
    ]

    name = models.CharField(max_length=64, unique=True, verbose_name='Tên thẻ')
    slug = models.SlugField(max_length=80, unique=True)
    category = models.CharField(max_length=16, choices=CATEGORY_CHOICES, default='general')
    is_official = models.BooleanField(default=False, db_index=True, verbose_name='Nhãn chuẩn Trường / Tổ')

    class Meta:
        ordering = ['-is_official', 'category', 'name']
        verbose_name = 'Thẻ học liệu'
        verbose_name_plural = 'Thẻ học liệu'

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)[:75] or 'tag'
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Resource(models.Model):
    """Single source-of-truth learning resource in the Resource Library (zero file duplication)."""

    title = models.CharField(max_length=255, verbose_name='Tiêu đề học liệu')
    description = models.TextField(blank=True, verbose_name='Mô tả')
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.PROTECT,
        related_name='lms_resources',
        verbose_name='Tác giả',
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resources',
        verbose_name='Môn học',
    )
    topic = models.ForeignKey(
        Topic,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resources',
        verbose_name='Chủ đề',
    )
    grade_level = models.PositiveSmallIntegerField(
        choices=GRADE_LEVEL_CHOICES,
        default=0,
        db_index=True,
        verbose_name='Khối lớp',
    )
    share_scope = models.CharField(
        max_length=24,
        choices=SHARE_SCOPE_CHOICES,
        default='private',
        db_index=True,
        verbose_name='Phạm vi chia sẻ',
    )
    shared_departments = models.ManyToManyField(
        Department,
        blank=True,
        related_name='shared_resources',
        verbose_name='Chia sẻ cho tổ chuyên môn',
    )
    organization = models.ForeignKey(
        'judge.Organization',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_school_resources',
        verbose_name='Trường áp dụng (phạm vi Toàn trường)',
    )
    handler_code = models.CharField(max_length=64, db_index=True, verbose_name='Loại học liệu')
    current_version = models.ForeignKey(
        'ResourceVersion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Phiên bản hiện tại',
    )
    tags = models.ManyToManyField(ResourceTag, blank=True, related_name='resources', verbose_name='Thẻ')
    is_archived = models.BooleanField(default=False, db_index=True, verbose_name='Đã lưu trữ')
    config = models.JSONField(default=dict, blank=True, verbose_name='Cấu hình mặc định')

    # Optional link to judge.Contest / judge.Problem / lms.Quiz
    content_type = models.ForeignKey(ContentType, on_delete=models.SET_NULL, null=True, blank=True)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    linked_object = GenericForeignKey('content_type', 'object_id')

    forked_from = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='forks',
        verbose_name='Nhân bản từ',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']
        indexes = [
            models.Index(fields=['handler_code', 'is_archived']),
            models.Index(fields=['content_type', 'object_id']),
        ]
        verbose_name = 'Học liệu gốc'
        verbose_name_plural = 'Kho học liệu gốc'

    def __str__(self):
        return f'[{self.handler_code}] {self.title}'

    def get_handler(self):
        from lms.resources.registry import get_handler
        return get_handler(self.handler_code)

    def usage_stats(self):
        """Return reverse-reference counts: how many classrooms and courses use this Resource."""
        from lms.models.course import CourseItem
        qs = CourseItem.objects.filter(resource=self)
        course_ids = set(qs.values_list('module__course_id', flat=True))
        classroom_ids = set(
            qs.filter(module__course__classroom__isnull=False)
            .values_list('module__course__classroom__id', flat=True)
        )
        return {
            'item_count': qs.count(),
            'course_count': len(course_ids),
            'classroom_count': len(classroom_ids),
        }

    def is_in_use(self):
        from lms.models.course import CourseItem
        return CourseItem.objects.filter(resource=self).exists()

    def delete(self, *args, **kwargs):
        if self.is_in_use():
            raise ValidationError(
                'Không thể xóa cứng học liệu đang được tham chiếu trong lớp học/khóa học. '
                'Hãy dùng chức năng Lưu trữ (archive).'
            )
        return super().delete(*args, **kwargs)

    def archive(self):
        self.is_archived = True
        self.save(update_fields=['is_archived', 'updated_at'])

    def create_new_version(
        self,
        *,
        payload=None,
        config_snapshot=None,
        file_path='',
        original_filename='',
        storage_backend='private',
        changelog='',
        conversion_status='ready',
        created_by=None,
    ):
        last = self.versions.order_by('-version_number').first()
        next_num = (last.version_number + 1) if last else 1
        version = ResourceVersion.objects.create(
            resource=self,
            version_number=next_num,
            file_path=file_path or '',
            original_filename=original_filename or '',
            storage_backend=storage_backend,
            payload=payload if payload is not None else {},
            config_snapshot=config_snapshot if config_snapshot is not None else dict(self.config or {}),
            changelog=changelog or '',
            conversion_status=conversion_status,
            created_by=created_by or self.owner,
        )
        self.current_version = version
        self.save(update_fields=['current_version', 'updated_at'])
        return version

    def fork_for(self, new_owner):
        """Create an editable copy for another teacher without altering the original."""
        forked = Resource.objects.create(
            title=f'{self.title} (Bản sao)',
            description=self.description,
            owner=new_owner,
            subject=self.subject,
            topic=self.topic,
            grade_level=self.grade_level,
            share_scope='private',
            organization=self.organization,
            handler_code=self.handler_code,
            config=dict(self.config or {}),
            content_type=self.content_type,
            object_id=self.object_id,
            forked_from=self,
        )
        forked.tags.set(self.tags.all())
        if self.current_version:
            cv = self.current_version
            forked.create_new_version(
                payload=dict(cv.payload or {}),
                config_snapshot=dict(cv.config_snapshot or {}),
                file_path=cv.file_path,
                original_filename=cv.original_filename,
                storage_backend=cv.storage_backend,
                changelog=f'Nhân bản từ #{self.pk} v{cv.version_number}',
                conversion_status=cv.conversion_status,
                created_by=new_owner,
            )
        return forked


class ResourceVersion(models.Model):
    """Immutable version snapshot of a Resource (keeps historical grades & v1 classrooms intact)."""

    CONVERSION_STATUS_CHOICES = [
        ('ready', 'Sẵn sàng'),
        ('pending', 'Đang chờ chuyển đổi'),
        ('processing', 'Đang chuyển đổi'),
        ('failed', 'Chuyển đổi thất bại'),
    ]

    STORAGE_BACKEND_CHOICES = [
        ('private', 'Lưu trữ riêng tư (LMS Private)'),
        ('media', 'Media'),
    ]

    resource = models.ForeignKey(
        Resource,
        on_delete=models.CASCADE,
        related_name='versions',
        verbose_name='Học liệu',
    )
    version_number = models.PositiveIntegerField(verbose_name='Số phiên bản')
    # Stored as managed relative path (not FileField) so django-cleanup never deletes immutable versions
    file_path = models.CharField(max_length=500, blank=True, verbose_name='Đường dẫn tệp')
    original_filename = models.CharField(max_length=255, blank=True, verbose_name='Tên tệp gốc')
    storage_backend = models.CharField(
        max_length=16,
        choices=STORAGE_BACKEND_CHOICES,
        default='private',
    )
    payload = models.JSONField(default=dict, blank=True, verbose_name='Dữ liệu phiên bản')
    config_snapshot = models.JSONField(default=dict, blank=True, verbose_name='Bản chụp cấu hình')
    changelog = models.TextField(blank=True, verbose_name='Ghi chú thay đổi')
    conversion_status = models.CharField(
        max_length=16,
        choices=CONVERSION_STATUS_CHOICES,
        default='ready',
    )
    conversion_error = models.TextField(blank=True)
    page_count = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('resource', 'version_number')]
        ordering = ['-version_number']
        verbose_name = 'Phiên bản học liệu'
        verbose_name_plural = 'Phiên bản học liệu'

    def __str__(self):
        return f'{self.resource.title} (v{self.version_number})'
