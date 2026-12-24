"""Models for Web Project (HTML/CSS/JS) assets: Teacher mockups, shared starter media & student uploads."""

from django.db import models

from lms.models.course import CourseItem
from lms.models.library import Resource


class WebProjectAsset(models.Model):
    """Isolated media asset (image/audio) for a Web Project Resource or a Student's CourseItem workspace.

    Strict ACL isolation:
    - `teacher_reference`: Mockup/reference screenshots attached by teacher to the Resource.
    - `teacher_shared`: Read-only images/audio uploaded by teacher for students to embed via `shared/<logical_name>`.
    - `student_upload`: Per-student, per-CourseItem images/audio uploaded by a student (`uploads/<logical_name>`).
      Never accessible to other students unless teacher enables Classroom Showcase or Peer Review on submitted work.
    """

    SCOPE_CHOICES = [
        ('teacher_reference', 'Hình mẫu đề bài (Giáo viên)'),
        ('teacher_shared', 'Tài nguyên cung cấp cho HS (Giáo viên)'),
        ('student_upload', 'Tài nguyên bài làm (Học sinh)'),
    ]

    KIND_CHOICES = [
        ('image', 'Hình ảnh'),
        ('audio', 'Âm thanh'),
    ]

    scope = models.CharField(max_length=24, choices=SCOPE_CHOICES, db_index=True)
    asset_kind = models.CharField(max_length=16, choices=KIND_CHOICES, default='image', db_index=True)

    resource = models.ForeignKey(
        Resource,
        on_delete=models.CASCADE,
        related_name='web_assets',
    )
    course_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='web_student_assets',
    )
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='web_project_assets',
    )

    logical_name = models.CharField(max_length=160)
    original_filename = models.CharField(max_length=255, blank=True)
    file_path = models.CharField(max_length=512)
    mime_type = models.CharField(max_length=100, blank=True)
    size_bytes = models.PositiveIntegerField(default=0)
    caption = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['scope', 'logical_name', 'id']
        indexes = [
            models.Index(fields=['resource', 'scope']),
            models.Index(fields=['course_item', 'owner', 'scope']),
        ]
        verbose_name = 'Tài nguyên Bài tập Web'
        verbose_name_plural = 'Tài nguyên Bài tập Web'

    @property
    def virtual_path(self):
        """Relative path used inside student HTML/CSS (e.g. `shared/bg.jpg` or `uploads/pic.png`)."""
        if self.scope == 'teacher_shared':
            return f'shared/{self.logical_name}'
        if self.scope == 'student_upload':
            return f'uploads/{self.logical_name}'
        return f'reference/{self.logical_name}'

    @property
    def size_kb(self):
        return round((self.size_bytes or 0) / 1024.0, 1)

    def __str__(self):
        return f'[{self.scope}] {self.logical_name} ({self.size_kb} KB)'
