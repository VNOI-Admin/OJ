"""Open Access Learning (QR / Link / Code) models: zero-friction guest & student access + teacher grade management."""

from decimal import Decimal
import secrets

from django.db import models
from django.utils import timezone

from lms.models.library import Resource, ResourceVersion
from lms.models.quiz import Quiz

ACCESS_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # Omits 0/O, 1/I/L for easy projector reading


def generate_open_access_code(length=6):
    return ''.join(secrets.choice(ACCESS_CODE_ALPHABET) for _ in range(length))


def generate_open_session_token():
    return secrets.token_hex(24)


class OpenAccessShare(models.Model):
    """A shareable Open Learning session (QR / short link / 6-char code) pointing to a Resource or Quiz."""

    resource = models.ForeignKey(
        Resource,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='open_shares',
        verbose_name='Học liệu trong Kho',
    )
    quiz = models.ForeignKey(
        Quiz,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='open_shares',
        verbose_name='Đề kiểm tra (Quiz)',
    )
    pinned_version = models.ForeignKey(
        ResourceVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Phiên bản học liệu đã khóa',
    )
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_open_shares',
        verbose_name='Giáo viên tạo phiên mở',
    )

    title = models.CharField(max_length=255, blank=True, verbose_name='Tên phiên mở (tùy chọn)')
    access_code = models.CharField(max_length=16, unique=True, db_index=True, verbose_name='Mã học liệu mở')
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='Đang mở nhận học sinh')
    require_login = models.BooleanField(
        default=False,
        verbose_name='Bắt buộc đăng nhập tài khoản CSOJ',
    )
    passcode = models.CharField(max_length=32, blank=True, verbose_name='Mật khẩu phòng (tùy chọn)')

    open_at = models.DateTimeField(null=True, blank=True, verbose_name='Mở từ lúc')
    close_at = models.DateTimeField(null=True, blank=True, verbose_name='Đóng lúc')

    # Smart check-in form configuration
    suggested_classes = models.TextField(
        blank=True,
        verbose_name='Danh sách lớp gợi ý (ngăn cách dấu phẩy, VD: 10A1, 10A2, 10A3)',
    )
    suggested_cohorts = models.TextField(
        blank=True,
        verbose_name='Danh sách đối tượng/nhóm gợi ý (VD: Đại trà, Đội tuyển, Khách mời)',
    )
    collect_student_code = models.BooleanField(default=False, verbose_name='Yêu cầu nhập Mã HS / SBD')
    collect_school = models.BooleanField(default=False, verbose_name='Yêu cầu nhập Trường / Đơn vị')
    collect_cohort = models.BooleanField(default=False, verbose_name='Yêu cầu chọn/nhập Đối tượng / Nhóm')

    # Assessment & lockdown settings
    max_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal('10.00'), verbose_name='Thang điểm tối đa')
    time_limit_minutes = models.PositiveIntegerField(default=0, verbose_name='Giới hạn thời gian (phút, 0 = không giới hạn)')
    max_attempts = models.PositiveIntegerField(default=0, verbose_name='Số lần làm tối đa / thiết bị (0 = không giới hạn)')
    require_fullscreen = models.BooleanField(default=False, verbose_name='Bắt buộc Toàn màn hình (Fullscreen Lockdown)')
    lockdown_anti_inspect = models.BooleanField(default=True, verbose_name='Chống xem mã nguồn (chặn chuột phải, F12, Ctrl+U)')
    max_tab_switches = models.PositiveIntegerField(default=0, verbose_name='Ngưỡng vi phạm tự khóa (0 = chỉ ghi log)')
    OPEN_REVIEW_POLICY_CHOICES = [
        ('', 'Kế thừa mặc định từ Đề gốc'),
        ('never', 'Khóa điểm & đáp án (Chờ giáo viên công bố)'),
        ('score_only', 'Chỉ công bố điểm (Ẩn đáp án chi tiết)'),
        ('after_due', 'Công bố điểm ngay, mở đáp án sau khi đóng phiên'),
        ('after_submit', 'Công bố cả điểm & đáp án chi tiết'),
    ]

    OPEN_DOWNLOAD_POLICY_CHOICES = [
        ('', 'Kế thừa từ Học liệu gốc'),
        ('allow', 'Cho phép tải tệp gốc'),
        ('block', 'Chặn tải tệp gốc (chỉ xem trực tuyến)'),
    ]

    show_result_after_submit = models.BooleanField(default=True, verbose_name='Hiện điểm & tóm tắt ngay sau khi nộp')
    review_policy = models.CharField(
        max_length=16,
        blank=True,
        default='',
        choices=OPEN_REVIEW_POLICY_CHOICES,
        verbose_name='Chính sách công bố điểm & đáp án (riêng phiên QR)',
    )
    allow_download_policy = models.CharField(
        max_length=12,
        blank=True,
        default='',
        choices=OPEN_DOWNLOAD_POLICY_CHOICES,
        verbose_name='Quyền tải tệp gốc tài liệu (riêng phiên QR)',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Phiên Học liệu mở (QR / Mã)'
        verbose_name_plural = 'Phiên Học liệu mở (QR / Mã)'

    def save(self, *args, **kwargs):
        if not self.access_code:
            cand = generate_open_access_code(6)
            while OpenAccessShare.objects.filter(access_code=cand).exclude(pk=self.pk).exists():
                cand = generate_open_access_code(6)
            self.access_code = cand
        else:
            self.access_code = self.access_code.strip().upper().replace(' ', '')
        if self.resource_id and not self.pinned_version_id and self.resource.current_version_id:
            self.pinned_version_id = self.resource.current_version_id
        super().save(*args, **kwargs)

    @property
    def display_title(self):
        if self.title:
            return self.title
        if self.resource_id:
            return self.resource.title
        if self.quiz_id:
            return self.quiz.title
        return f'Học liệu mở {self.access_code}'

    @property
    def scores_published(self):
        """Per-QR-share score publication status (independent of root Resource & other QR shares)."""
        if self.review_policy == 'never':
            return False
        return bool(self.show_result_after_submit)

    def effective_review_policy(self, quiz=None):
        """Return (policy_code, source) for THIS OpenAccessShare ('never'|'score_only'|'after_due'|'after_submit', 'share'|'quiz'|'default')."""
        if not self.show_result_after_submit or self.review_policy == 'never':
            return 'never', 'share'
        if self.review_policy in ('score_only', 'after_due', 'after_submit'):
            return self.review_policy, 'share'
        q = quiz if quiz is not None else self.effective_quiz
        if q and getattr(q, 'review_policy', ''):
            return q.review_policy, 'quiz'
        return 'after_submit', 'default'

    def set_review_policy(self, policy):
        """Update per-QR-share 4-level publication policy without touching root Quiz/Resource."""
        policy = (policy or '').strip()
        if policy == '':
            self.review_policy = ''
            self.show_result_after_submit = True
        elif policy == 'never':
            self.review_policy = 'never'
            self.show_result_after_submit = False
        elif policy in ('score_only', 'after_due', 'after_submit'):
            self.review_policy = policy
            self.show_result_after_submit = True
        else:
            return
        self.save(update_fields=['review_policy', 'show_result_after_submit', 'updated_at'])

    @property
    def effective_handler_code(self):
        if self.resource_id:
            return self.resource.handler_code
        if self.quiz_id:
            return 'quiz'
        return ''

    @property
    def effective_version(self):
        if self.pinned_version_id:
            return self.pinned_version
        if self.resource_id:
            return self.resource.current_version
        return None

    @property
    def effective_quiz(self):
        if self.quiz_id:
            return self.quiz
        if self.resource_id and self.resource.handler_code == 'quiz':
            ver = self.effective_version
            qid = (ver.payload or {}).get('quiz_id') if ver else (self.resource.config or {}).get('quiz_id')
            if qid:
                return Quiz.objects.filter(pk=qid).first()
        return None

    def parsed_suggested_classes(self):
        return [c.strip() for c in (self.suggested_classes or '').replace('\n', ',').split(',') if c.strip()]

    def parsed_suggested_cohorts(self):
        return [c.strip() for c in (self.suggested_cohorts or '').replace('\n', ',').split(',') if c.strip()]

    def is_currently_open(self, now=None):
        from lms.templatetags.lms_tags import format_vn_datetime
        if not self.is_active:
            return False, 'Phiên học liệu mở này hiện đang tạm đóng bởi giáo viên.'
        now = now or timezone.now()
        if self.open_at and now < self.open_at:
            return False, f'Học liệu này sẽ mở vào lúc {format_vn_datetime(self.open_at)}.'
        if self.close_at and now > self.close_at:
            return False, f'Học liệu này đã hết hạn nhận bài lúc {format_vn_datetime(self.close_at)}.'
        return True, ''

    def regenerate_code(self):
        cand = generate_open_access_code(6)
        while OpenAccessShare.objects.filter(access_code=cand).exclude(pk=self.pk).exists():
            cand = generate_open_access_code(6)
        self.access_code = cand
        self.save(update_fields=['access_code', 'updated_at'])
        return self.access_code

    def __str__(self):
        return f'[{self.access_code}] {self.display_title}'


class OpenSubmission(models.Model):
    """Individual student/guest learning attempt & score record under an OpenAccessShare."""

    STATUS_CHOICES = [
        ('in_progress', 'Đang làm bài'),
        ('submitted', 'Đã nộp (chờ chấm)'),
        ('graded', 'Đã chấm điểm'),
        ('expired', 'Hết giờ'),
        ('locked', 'Bị khóa (vi phạm)'),
    ]

    DEVICE_CHOICES = [
        ('desktop', 'Máy tính'),
        ('mobile', 'Điện thoại'),
        ('tablet', 'Máy tính bảng'),
    ]

    share = models.ForeignKey(
        OpenAccessShare,
        on_delete=models.CASCADE,
        related_name='submissions',
    )
    resource_version = models.ForeignKey(
        ResourceVersion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_open_submissions',
        verbose_name='Tài khoản CSOJ (nếu có)',
    )

    session_token = models.CharField(max_length=64, unique=True, default=generate_open_session_token)
    full_name = models.CharField(max_length=150, db_index=True, verbose_name='Họ và tên')
    class_name = models.CharField(max_length=64, blank=True, db_index=True, verbose_name='Lớp')
    student_code = models.CharField(max_length=64, blank=True, db_index=True, verbose_name='Mã HS / SBD')
    school_name = models.CharField(max_length=150, blank=True, db_index=True, verbose_name='Trường / Đơn vị')
    cohort_label = models.CharField(max_length=64, blank=True, db_index=True, verbose_name='Đối tượng / Nhóm')

    device_type = models.CharField(max_length=16, choices=DEVICE_CHOICES, default='desktop')
    ip_hash = models.CharField(max_length=64, blank=True, db_index=True)

    attempt_number = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='in_progress', db_index=True)

    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    elapsed_seconds = models.PositiveIntegerField(default=0)

    score = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    max_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal('10.00'))
    progress_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))

    attempt_snapshot = models.JSONField(default=dict, blank=True)
    answers = models.JSONField(default=dict, blank=True)
    result_detail = models.JSONField(default=dict, blank=True)

    # Reading telemetry for doc_pdf
    reading_seconds = models.PositiveIntegerField(default=0)
    reading_pages = models.JSONField(default=dict, blank=True)
    last_ping_at = models.DateTimeField(null=True, blank=True)

    # Anti-cheat telemetry
    violation_count = models.PositiveIntegerField(default=0)
    anti_cheat_events = models.JSONField(default=list, blank=True)
    cheat_flag = models.BooleanField(default=False, db_index=True)
    needs_manual_grading = models.BooleanField(default=False, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-submitted_at', '-started_at', '-id']
        indexes = [
            models.Index(fields=['share', 'status']),
            models.Index(fields=['share', 'class_name']),
            models.Index(fields=['share', 'cohort_label']),
            models.Index(fields=['share', 'started_at']),
        ]
        verbose_name = 'Bài làm Học liệu mở'
        verbose_name_plural = 'Bài làm Học liệu mở'

    def is_expired_server_side(self, grace_seconds=0):
        if not self.expires_at:
            return False
        return timezone.now() > (self.expires_at + timezone.timedelta(seconds=grace_seconds))

    @property
    def receipt_code(self):
        return f'OP-{self.id:04d}' if self.id else 'OP-NEW'

    @property
    def student_identity_key(self):
        """Stable grouping key for deduplicating multiple attempts by the same student."""
        if self.profile_id:
            return f'p:{self.profile_id}'
        if self.student_code:
            return f'c:{self.student_code.strip().lower()}|{self.class_name.strip().lower()}'
        return f'n:{self.full_name.strip().lower()}|{self.class_name.strip().lower()}|{self.school_name.strip().lower()}'

    def __str__(self):
        cls_part = f' ({self.class_name})' if self.class_name else ''
        return f'{self.full_name}{cls_part} :: {self.share.access_code} (#{self.attempt_number})'
