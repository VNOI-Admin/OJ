from decimal import Decimal

from django.db import models
from django.utils import timezone

from lms.models.course import Classroom, CourseItem, Module


DEFAULT_ALLOWED_APPS = ['code', 'codeblocks', 'devcpp', 'pycharm', 'chrome', 'firefox', 'edge', 'libreoffice']
DEFAULT_FLAGGED_APPS = ['zalo', 'facebook', 'tiktok', 'youtube', 'chatgpt', 'gemini', 'steam', 'discord']
DEFAULT_EXAM_ALLOWED_APPS_WEB = ['chrome', 'msedge', 'firefox', 'chromium', 'brave']
DEFAULT_EXAM_ALLOWED_APPS_CODE = ['chrome', 'msedge', 'firefox', 'chromium', 'codeblocks', 'devcpp', 'geany', 'idle', 'python', 'code', 'thonny']
DEFAULT_EXAM_FLAGGED_APPS = [
    'chatgpt', 'openai', 'gemini', 'claude', 'perplexity', 'deepseek', 'copilot', 'poe', 'grok',
    'zalo', 'messenger', 'facebook', 'telegram', 'discord', 'tiktok', 'youtube',
    'anydesk', 'teamviewer', 'ultraviewer', 'rustdesk', 'vnc', 'vpn', 'tor', 'steam',
]
DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY = [
    'zalo', 'messenger', 'facebook', 'telegram', 'discord', 'tiktok',
    'anydesk', 'teamviewer', 'ultraviewer', 'rustdesk', 'vnc', 'steam',
]


class LabSession(models.Model):
    """Offline computer-lab practice or isolated exam session managed inside an LMS Classroom."""

    STATUS_CHOICES = [
        ('draft', 'Chuẩn bị'),
        ('active', 'Đang diễn ra'),
        ('closed', 'Đã kết thúc'),
    ]

    SESSION_MODE_CHOICES = [
        ('practice', 'Thực hành phòng máy'),
        ('exam', 'Kiểm tra cô lập phòng máy'),
    ]

    EXAM_TYPE_CHOICES = [
        ('', 'Không áp dụng (Thực hành)'),
        ('quiz', 'Kiểm tra Trắc nghiệm'),
        ('html_ai', 'Bài học / Kiểm tra tương tác HTML / AI'),
        ('programming', 'Kiểm tra Lập trình (CSOJ)'),
    ]

    ISOLATION_MODE_CHOICES = [
        ('none', 'Mức 1 · Mở · Chỉ giám sát'),
        ('open_monitored', 'Mức 1 · Mở · Chỉ giám sát'),
        ('allow_ai_block_lan', 'Mức 2 · Mở AI · Chặn Chat & LAN'),
        ('block_ai_lan', 'Mức 3 · Chặn AI, MXH & LAN'),
        ('strict_csoj_only', 'Mức 4 · Cô lập tuyệt đối'),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='lab_sessions',
        verbose_name='Lớp học',
    )
    module = models.ForeignKey(
        Module,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lab_sessions',
        verbose_name='Chương / Chủ đề',
    )
    created_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_created_lab_sessions',
    )
    title = models.CharField(max_length=255, verbose_name='Tên buổi thực hành')
    room_name = models.CharField(max_length=64, default='LAB-01', db_index=True, verbose_name='Phòng máy')
    session_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name='Ngày thực hành')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='active', db_index=True)

    # Exam proctoring & isolation settings (Phase 23)
    session_mode = models.CharField(
        max_length=16,
        choices=SESSION_MODE_CHOICES,
        default='practice',
        db_index=True,
        verbose_name='Chế độ buổi học',
    )
    exam_type = models.CharField(
        max_length=24,
        choices=EXAM_TYPE_CHOICES,
        blank=True,
        default='',
        verbose_name='Loại bài kiểm tra',
    )
    isolation_mode = models.CharField(
        max_length=24,
        choices=ISOLATION_MODE_CHOICES,
        default='none',
        verbose_name='Mức cô lập mạng phòng máy',
    )
    duration_minutes = models.PositiveSmallIntegerField(default=45, verbose_name='Thời lượng kiểm tra (phút)')
    monitor_interval_sec = models.PositiveSmallIntegerField(default=3, verbose_name='Chu kỳ giám sát máy HS (giây)')
    sync_interval_sec = models.PositiveSmallIntegerField(default=10, verbose_name='Chu kỳ đồng bộ tự động lên LMS (giây)')
    enforce_app_blocking = models.BooleanField(default=True, verbose_name='Cấm cứng & tự đóng ứng dụng/tab vi phạm')
    block_clipboard = models.BooleanField(default=True, verbose_name='Chặn sao chép / dán qua mạng')
    auto_snapshot_on_violation = models.BooleanField(default=True, verbose_name='Tự chụp ảnh bằng chứng khi vi phạm')
    snapshot_max_width = models.PositiveSmallIntegerField(default=1280, verbose_name='Độ phân giải ảnh bằng chứng (px)')

    assigned_items = models.ManyToManyField(
        CourseItem,
        blank=True,
        related_name='lab_sessions',
        verbose_name='Bài học / Bài tập / Học liệu gán kèm',
    )
    primary_grade_item = models.ForeignKey(
        CourseItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='primary_lab_sessions',
        verbose_name='Bài tập LMS áp dụng cộng/trừ điểm thực hành',
    )
    grouping_session = models.ForeignKey(
        'lms.GroupingSession',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lab_sessions',
        verbose_name='Phiên chia nhóm áp dụng',
    )

    allowed_apps = models.JSONField(default=list, blank=True, verbose_name='Ứng dụng cho phép')
    flagged_apps = models.JSONField(default=list, blank=True, verbose_name='Ứng dụng cảnh báo')
    notes = models.TextField(blank=True, verbose_name='Ghi chú buổi học')

    started_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-session_date', '-created_at', '-id']
        indexes = [
            models.Index(fields=['classroom', 'status']),
            models.Index(fields=['classroom', '-session_date']),
        ]
        verbose_name = 'Buổi thực hành phòng máy (CSRoom)'
        verbose_name_plural = 'Buổi thực hành phòng máy (CSRoom)'

    def save(self, *args, **kwargs):
        if not self.allowed_apps:
            if self.session_mode == 'exam':
                self.allowed_apps = list(
                    DEFAULT_EXAM_ALLOWED_APPS_CODE if self.exam_type == 'programming' else DEFAULT_EXAM_ALLOWED_APPS_WEB
                )
            else:
                self.allowed_apps = list(DEFAULT_ALLOWED_APPS)
        if not self.flagged_apps:
            if self.session_mode == 'exam':
                if self.isolation_mode in ('open_monitored', 'allow_ai_block_lan'):
                    self.flagged_apps = list(DEFAULT_EXAM_FLAGGED_CHAT_LAN_ONLY)
                else:
                    self.flagged_apps = list(DEFAULT_EXAM_FLAGGED_APPS)
            else:
                self.flagged_apps = list(DEFAULT_FLAGGED_APPS)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'[{self.classroom.code}] {self.title} ({self.room_name})'


class LabStudentRecord(models.Model):
    """Per-student machine telemetry (synced strictly by teacher CSRoom-Master) & lab evaluation record."""

    ATTENDANCE_CHOICES = [
        ('present', 'Có mặt'),
        ('late', 'Đi muộn'),
        ('absent', 'Vắng mặt'),
        ('excused', 'Có phép'),
    ]

    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name='student_records',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_lab_records',
    )
    group_name = models.CharField(max_length=128, blank=True, db_index=True, verbose_name='Nhóm thực hành')

    # Machine & attendance telemetry synced over LAN -> CSRoom-Master -> LMS
    machine_id = models.CharField(max_length=64, blank=True)
    machine_name = models.CharField(max_length=128, blank=True, verbose_name='Tên máy')
    lan_ip = models.CharField(max_length=64, blank=True, verbose_name='IP phòng máy')
    os_name = models.CharField(max_length=128, blank=True)
    attendance_status = models.CharField(
        max_length=16,
        choices=ATTENDANCE_CHOICES,
        default='absent',
        db_index=True,
    )

    first_login_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    explicit_logout_at = models.DateTimeField(null=True, blank=True)
    active_seconds = models.PositiveIntegerField(default=0)
    idle_seconds = models.PositiveIntegerField(default=0)

    # Aggregated app usage & sanitized window-switch timeline (no keylog/clipboard)
    app_usage_summary = models.JSONField(default=dict, blank=True)
    activity_timeline = models.JSONField(default=list, blank=True)
    flagged_events_count = models.PositiveIntegerField(default=0)
    exam_isolated = models.BooleanField(default=False, verbose_name='Máy đã bật cô lập AI/Internet/LAN')

    sync_seq = models.PositiveIntegerField(default=0)
    synced_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)

    # Teacher evaluation & +/- score adjustment linked to LMS GradeEntry
    score_adjustment = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Cộng/Trừ điểm thực hành',
    )
    practice_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Điểm thực hành riêng',
    )
    teacher_comment = models.CharField(max_length=500, blank=True, verbose_name='Nhận xét của giáo viên')
    applied_to_item = models.ForeignKey(
        CourseItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    applied_at = models.DateTimeField(null=True, blank=True)
    evaluated_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    evaluated_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('lab_session', 'profile')]
        ordering = ['group_name', 'profile__user__last_name', 'profile__user__first_name', 'profile__user__username']
        indexes = [
            models.Index(fields=['lab_session', 'attendance_status']),
            models.Index(fields=['lab_session', 'group_name']),
        ]
        verbose_name = 'Bản ghi thực hành học sinh'
        verbose_name_plural = 'Bản ghi thực hành học sinh'

    @property
    def active_minutes(self):
        return round(self.active_seconds / 60.0, 1)

    @property
    def top_apps(self):
        if not isinstance(self.app_usage_summary, dict):
            return []
        items = []
        for app, secs in self.app_usage_summary.items():
            try:
                sec_int = int(secs)
            except (TypeError, ValueError):
                continue
            if sec_int > 0:
                items.append((str(app), sec_int, round(sec_int / 60.0, 1)))
        items.sort(key=lambda x: x[1], reverse=True)
        return items[:5]

    def __str__(self):
        return f'{self.lab_session} :: {self.profile} ({self.attendance_status})'


class LabExamViolation(models.Model):
    """Proctored exam violation record (app/AI/LAN/disconnect) with optional screen evidence synced from CSRoom-Master."""

    VIOLATION_TYPE_CHOICES = [
        ('forbidden_app', 'Mở ứng dụng ngoài danh sách cho phép'),
        ('ai_tool', 'Phát hiện công cụ AI / Trợ lý trực tuyến'),
        ('network_probe', 'Cố kết nối Internet / LAN trái phép'),
        ('disconnect', 'Mất tín hiệu giám sát trong giờ thi'),
        ('screen_switch', 'Chuyển cửa sổ bất thường'),
        ('clipboard', 'Sao chép / dán bất thường'),
    ]

    SEVERITY_CHOICES = [
        ('warning', 'Cảnh báo'),
        ('critical', 'Vi phạm nghiêm trọng'),
    ]

    REVIEW_STATUS_CHOICES = [
        ('pending', 'Chờ duyệt'),
        ('confirmed', 'Vi phạm đúng'),
        ('dismissed', 'Báo sai / Bỏ qua'),
    ]

    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.CASCADE,
        related_name='exam_violations',
    )
    student_record = models.ForeignKey(
        LabStudentRecord,
        on_delete=models.CASCADE,
        related_name='violations',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_exam_violations',
    )
    violation_type = models.CharField(max_length=32, choices=VIOLATION_TYPE_CHOICES, default='forbidden_app', db_index=True)
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default='warning')
    review_status = models.CharField(
        max_length=16,
        choices=REVIEW_STATUS_CHOICES,
        default='pending',
        db_index=True,
        verbose_name='Trạng thái duyệt vi phạm',
    )
    app_name = models.CharField(max_length=80, blank=True)
    window_title = models.CharField(max_length=160, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    evidence_image_b64 = models.TextField(blank=True, verbose_name='Ảnh màn hình bằng chứng (JPEG base64 nhỏ)')
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-occurred_at', '-id']
        indexes = [
            models.Index(fields=['lab_session', '-occurred_at']),
            models.Index(fields=['student_record', '-occurred_at']),
        ]
        verbose_name = 'Biên bản vi phạm thi phòng máy'
        verbose_name_plural = 'Biên bản vi phạm thi phòng máy'

    def __str__(self):
        return f'[{self.lab_session_id}] {self.profile} - {self.violation_type} ({self.app_name})'


class LabMachineLoginLog(models.Model):
    """Persistent computer-lab login/logout audit trail for students (both inside & outside formal LabSessions)."""

    AUTH_SOURCE_CHOICES = [
        ('csroom_student', 'App CSRoom Student'),
        ('csroom_master_sync', 'Đồng bộ CSRoom Master'),
    ]

    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_lab_login_logs',
        verbose_name='Học sinh',
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lab_login_logs',
        verbose_name='Lớp học',
    )
    lab_session = models.ForeignKey(
        LabSession,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='login_logs',
        verbose_name='Buổi thực hành / Kiểm tra',
    )
    room_name = models.CharField(max_length=64, default='LAB-01', db_index=True, verbose_name='Phòng máy')
    machine_id = models.CharField(max_length=64, blank=True, db_index=True)
    machine_name = models.CharField(max_length=128, blank=True, db_index=True, verbose_name='Tên máy')
    lan_ip = models.CharField(max_length=64, blank=True, verbose_name='Địa chỉ IP')
    os_name = models.CharField(max_length=128, blank=True, verbose_name='Hệ điều hành')
    auth_source = models.CharField(
        max_length=24,
        choices=AUTH_SOURCE_CHOICES,
        default='csroom_student',
        verbose_name='Nguồn ghi nhận',
    )
    login_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name='Giờ đăng nhập')
    logout_at = models.DateTimeField(null=True, blank=True, verbose_name='Giờ đăng xuất')
    duration_seconds = models.PositiveIntegerField(default=0, verbose_name='Thời lượng (giây)')
    notes = models.CharField(max_length=255, blank=True, verbose_name='Ghi chú')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-login_at', '-id']
        indexes = [
            models.Index(fields=['room_name', '-login_at']),
            models.Index(fields=['machine_name', '-login_at']),
            models.Index(fields=['profile', '-login_at']),
            models.Index(fields=['classroom', '-login_at']),
        ]
        verbose_name = 'Nhật ký đăng nhập máy phòng máy'
        verbose_name_plural = 'Nhật ký đăng nhập máy phòng máy'

    @property
    def duration_minutes(self):
        if self.duration_seconds > 0:
            return round(self.duration_seconds / 60.0, 1)
        if self.login_at and self.logout_at and self.logout_at >= self.login_at:
            return round((self.logout_at - self.login_at).total_seconds() / 60.0, 1)
        return None

    def __str__(self):
        return f'{self.profile} @ {self.room_name}/{self.machine_name or self.lan_ip} ({self.login_at})'
