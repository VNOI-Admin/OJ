"""Assessment Tools & Live Classroom Teaching models (Exam Matrix, TT22 Feedback Bank, Participation & Quick Polls)."""

from decimal import Decimal
import secrets

from django.db import models
from django.utils import timezone

from lms.models.course import Classroom
from lms.models.organization import GRADE_LEVEL_CHOICES, SHARE_SCOPE_CHOICES, Subject

POLL_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def generate_poll_code(length=5):
    return ''.join(secrets.choice(POLL_CODE_ALPHABET) for _ in range(length))


class ExamMatrixTemplate(models.Model):
    """Reusable CT 2018 Exam Matrix Blueprint (Topic x QuestionType x CognitiveLevel -> Quiz & Paper Export)."""

    title = models.CharField(max_length=255, verbose_name='Tên mẫu Ma trận đề')
    description = models.TextField(blank=True, verbose_name='Mô tả / Ghi chú')
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_exam_matrices',
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exam_matrices',
    )
    grade_level = models.PositiveSmallIntegerField(choices=GRADE_LEVEL_CHOICES, default=0)
    share_scope = models.CharField(max_length=24, choices=SHARE_SCOPE_CHOICES, default='private')
    duration_minutes = models.PositiveIntegerField(default=45, verbose_name='Thời lượng đề (phút)')
    # List of dicts: [{'topic_id': int|None, 'topic_label': str, 'question_type': str,
    #                  'cognitive_level': str, 'count': int, 'points': '0.25'}]
    rows = models.JSONField(default=list, blank=True, verbose_name='Các dòng đặc tả ma trận')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']
        verbose_name = 'Mẫu Ma trận đề CT 2018'
        verbose_name_plural = 'Mẫu Ma trận đề CT 2018'

    @property
    def total_questions(self):
        return sum(int(r.get('count') or 0) for r in (self.rows or []) if isinstance(r, dict))

    @property
    def total_points(self):
        total = Decimal('0.00')
        for r in (self.rows or []):
            if not isinstance(r, dict):
                continue
            try:
                cnt = int(r.get('count') or 0)
                pts = Decimal(str(r.get('points') or '0'))
                total += cnt * pts
            except Exception:
                continue
        return total.quantize(Decimal('0.01'))

    def __str__(self):
        return self.title


class FeedbackCommentTemplate(models.Model):
    """Reusable TT 22 Feedback Comment Bank for quick 1-click teacher grading & report card suggestions."""

    CATEGORY_CHOICES = [
        ('excellent', 'Xuất sắc / Tốt (≥ 8.0đ)'),
        ('good', 'Khá (6.5 – 7.9đ)'),
        ('average', 'Đạt / Trung bình (5.0 – 6.4đ)'),
        ('needs_support', 'Chưa đạt / Cần hỗ trợ (< 5.0đ)'),
        ('behavior', 'Thái độ & Tích cực học tập'),
    ]

    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='lms_feedback_templates',
    )
    category = models.CharField(max_length=24, choices=CATEGORY_CHOICES, default='good', db_index=True)
    text = models.CharField(max_length=400, verbose_name='Nội dung nhận xét mẫu')
    is_official = models.BooleanField(default=False, db_index=True, verbose_name='Mẫu chuẩn hệ thống')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-is_official', 'category', 'id']
        verbose_name = 'Nhận xét mẫu (TT 22)'
        verbose_name_plural = 'Ngân hàng nhận xét mẫu (TT 22)'

    def __str__(self):
        return f'[{self.get_category_display()}] {self.text[:60]}'


class ClassroomParticipationLog(models.Model):
    """Live in-class formative assessment log: bonus points, oral checks, attendance & quick notes."""

    RECORD_TYPE_CHOICES = [
        ('bonus', 'Điểm cộng phát biểu'),
        ('oral', 'Kiểm tra miệng / Trả bài'),
        ('attendance_absent', 'Vắng mặt'),
        ('attendance_late', 'Đi muộn'),
        ('note', 'Ghi chú / Khen ngợi'),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='participation_logs',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_participation_logs',
    )
    recorded_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    record_type = models.CharField(max_length=24, choices=RECORD_TYPE_CHOICES, default='bonus', db_index=True)
    points = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('1.00'))
    note = models.CharField(max_length=255, blank=True)
    session_date = models.DateField(default=timezone.localdate, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['classroom', 'session_date']),
            models.Index(fields=['classroom', 'profile', 'record_type']),
        ]
        verbose_name = 'Ghi nhận Đánh giá thường xuyên'
        verbose_name_plural = 'Nhật ký Đánh giá thường xuyên tại lớp'

    def __str__(self):
        return f'{self.classroom.code} | {self.profile} | {self.record_type} ({self.points})'


class QuickPoll(models.Model):
    """Live 60-second classroom Quick Poll / Exit Ticket projected with offline QR & live HTMX bar chart."""

    POLL_TYPE_CHOICES = [
        ('mcq', 'Trắc nghiệm nhanh (2–4 lựa chọn)'),
        ('understanding', 'Kiểm tra mức độ hiểu bài (Exit Ticket)'),
        ('open_text', 'Ý kiến / Câu hỏi ngắn cuối tiết'),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='quick_polls',
    )
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_quick_polls',
    )
    code = models.CharField(max_length=12, unique=True, db_index=True)
    question_text = models.CharField(max_length=400, verbose_name='Câu hỏi khảo sát nhanh')
    poll_type = models.CharField(max_length=24, choices=POLL_TYPE_CHOICES, default='understanding')
    # List of dicts: [{'key': 'A', 'label': '...'}]
    options = models.JSONField(default=list, blank=True)
    correct_key = models.CharField(max_length=16, blank=True, verbose_name='Đáp án đúng (tùy chọn)')
    allow_anonymous = models.BooleanField(default=True, verbose_name='Cho phép học sinh quét QR không cần đăng nhập')
    is_active = models.BooleanField(default=True, db_index=True)
    show_results_to_students = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = 'Khảo sát nhanh / Exit Ticket'
        verbose_name_plural = 'Khảo sát nhanh / Exit Ticket'

    def save(self, *args, **kwargs):
        if not self.code:
            cand = generate_poll_code(5)
            while QuickPoll.objects.filter(code=cand).exclude(pk=self.pk).exists():
                cand = generate_poll_code(5)
            self.code = cand
        if self.poll_type == 'understanding' and not self.options:
            self.options = [
                {'key': 'A', 'label': 'Hiểu rõ, làm được ngay'},
                {'key': 'B', 'label': 'Hiểu cơ bản, cần luyện thêm'},
                {'key': 'C', 'label': 'Còn vướng, cần thầy/cô giảng lại'},
            ]
        super().save(*args, **kwargs)

    def __str__(self):
        return f'[{self.code}] {self.question_text[:60]}'


class QuickPollVote(models.Model):
    """Single student/guest response to a QuickPoll."""

    poll = models.ForeignKey(QuickPoll, on_delete=models.CASCADE, related_name='votes')
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_poll_votes',
    )
    voter_token = models.CharField(max_length=64, db_index=True)
    voter_name = models.CharField(max_length=120, blank=True)
    selected_key = models.CharField(max_length=16, blank=True, db_index=True)
    text_response = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('poll', 'voter_token')]
        verbose_name = 'Phiếu khảo sát nhanh'
        verbose_name_plural = 'Phiếu khảo sát nhanh'


class SavedStudentRoster(models.Model):
    """Teacher's reusable pasted student roster (e.g. '7A', '10A1') for instant group splitting without re-typing."""

    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_saved_rosters',
    )
    name = models.CharField(max_length=120, verbose_name='Tên lớp / Danh sách')
    students_text = models.TextField(verbose_name='Danh sách học sinh (mỗi tên 1 dòng)')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']
        verbose_name = 'Danh sách lớp lưu nhanh'
        verbose_name_plural = 'Danh sách lớp lưu nhanh'

    @property
    def student_list(self):
        return [line.strip() for line in (self.students_text or '').splitlines() if line.strip()]

    @property
    def student_count(self):
        return len(self.student_list)

    def __str__(self):
        return f'{self.name} ({self.student_count} HS)'


class GroupingSession(models.Model):
    """Persistent history record of an in-class student group split (from pasted roster or Classroom/Course)."""

    SPLIT_MODE_CHOICES = [
        ('by_group_count', 'Theo số lượng nhóm'),
        ('by_group_size', 'Theo số HS mỗi nhóm'),
    ]

    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_grouping_sessions',
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='grouping_sessions',
    )
    title = models.CharField(max_length=200, verbose_name='Tên hoạt động chia nhóm')
    source_label = models.CharField(max_length=120, blank=True, verbose_name='Nguồn danh sách')
    split_mode = models.CharField(max_length=24, choices=SPLIT_MODE_CHOICES, default='by_group_count')
    split_value = models.PositiveIntegerField(default=4)
    total_students = models.PositiveIntegerField(default=0)
    # List of dicts: [{'name': 'Nhóm 1', 'color': '#3b82f6', 'members': [{'name': '...', 'profile_id': int|None, 'username': '...'}]}]
    groups_data = models.JSONField(default=list, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['owner', '-created_at']),
            models.Index(fields=['classroom', '-created_at']),
        ]
        verbose_name = 'Lịch sử chia nhóm'
        verbose_name_plural = 'Lịch sử chia nhóm'

    @property
    def group_count(self):
        return len(self.groups_data or [])

    def __str__(self):
        return f'{self.title} ({self.group_count} nhóm / {self.total_students} HS)'
