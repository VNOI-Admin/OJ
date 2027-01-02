import secrets
from datetime import timedelta

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


slug_validator = RegexValidator(
    r'^[a-zA-Z0-9_-]+$',
    _('Đường dẫn chỉ được chứa chữ cái, chữ số, dấu gạch ngang (-) và gạch dưới (_).'),
)


def generate_random_slug(length=12):
    return secrets.token_urlsafe(length)[:length].replace('-', '_').lower()


class OfficialContestConfig(models.Model):
    SESSION_OFF = 'OFF'
    SESSION_KICK_OLD = 'KICK_OLD'
    SESSION_BLOCK_NEW = 'BLOCK_NEW'
    SESSION_MODE_CHOICES = (
        (SESSION_OFF, _('Tắt (cho phép nhiều phiên)')),
        (SESSION_KICK_OLD, _('Đá phiên cũ khi đăng nhập máy mới')),
        (SESSION_BLOCK_NEW, _('Chặn đăng nhập máy thứ 2 (cần giám thị mở khóa)')),
    )

    IP_OFF = 'OFF'
    IP_WARN = 'WARN'
    IP_BLOCK = 'BLOCK'
    IP_MODE_CHOICES = (
        (IP_OFF, _('Tắt theo dõi đổi IP')),
        (IP_WARN, _('Cảnh báo giám thị khi đổi IP')),
        (IP_BLOCK, _('Chặn cứng khi đổi IP (cần giám thị mở khóa)')),
    )

    contest = models.OneToOneField(
        'judge.Contest',
        on_delete=models.CASCADE,
        related_name='official_config',
        verbose_name=_('Kỳ thi CSOJ'),
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name=_('Kích hoạt chế độ Kỳ thi chính thức'),
    )

    # Core Lockdown settings
    enforce_lockdown = models.BooleanField(
        default=True,
        verbose_name=_('Khóa tra cứu (Lockdown URL)'),
        help_text=_('Chặn thí sinh xem kho bài, bài cũ, code cũ, editorial, blog, bình luận, API, IDE trong giờ thi.'),
    )
    auto_join_contest = models.BooleanField(
        default=True,
        verbose_name=_('Tự động ép vào kỳ thi & khóa nút Rời thi'),
        help_text=_('Tự động đưa thí sinh vào phòng thi ngay khi đăng nhập trong giờ thi và chặn nút Leave.'),
    )
    lock_before_minutes = models.PositiveIntegerField(
        default=0,
        validators=[MaxValueValidator(180)],
        verbose_name=_('Khóa tra cứu trước giờ thi (phút)'),
        help_text=_('Kích hoạt khóa tra cứu sớm hơn giờ bắt đầu kỳ thi X phút (0 = chỉ khóa từ lúc bắt đầu).'),
    )
    disable_abort_and_profile_edit = models.BooleanField(
        default=True,
        verbose_name=_('Cấm sửa hồ sơ, tạo blog, rời tổ chức & hủy chấm'),
        help_text=_('Áp dụng các giới hạn giống chế độ thi chính thức VNOJ riêng cho thí sinh của kỳ thi này.'),
    )

    # Session, IP, Telemetry, SEB security
    single_session_mode = models.CharField(
        max_length=16,
        choices=SESSION_MODE_CHOICES,
        default=SESSION_KICK_OLD,
        verbose_name=_('Khóa 1 phiên đăng nhập duy nhất'),
    )
    ip_binding_mode = models.CharField(
        max_length=16,
        choices=IP_MODE_CHOICES,
        default=IP_WARN,
        verbose_name=_('Chế độ khóa IP theo thí sinh'),
    )
    allowed_ip_cidrs = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Dải IP phòng thi cho phép (Whitelist)'),
        help_text=_('Mỗi dòng 1 địa chỉ IP hoặc CIDR (ví dụ: 192.168.1.0/24). Để trống để cho phép mọi IP.'),
    )
    enable_soft_telemetry = models.BooleanField(
        default=False,
        verbose_name=_('Ghi cảnh báo rời tab & dán code dài'),
        help_text=_('Chỉ nên bật nếu thí sinh code trực tiếp trên trình duyệt (tắt nếu cho dùng Dev-C++/Code::Blocks).'),
    )
    paste_threshold_chars = models.PositiveIntegerField(
        default=200,
        validators=[MinValueValidator(20), MaxValueValidator(50000)],
        verbose_name=_('Ngưỡng cảnh báo dán code (ký tự)'),
    )
    require_seb = models.BooleanField(
        default=False,
        verbose_name=_('Yêu cầu Safe Exam Browser (SEB)'),
        help_text=_('Chỉ cho phép thí sinh truy cập bằng trình duyệt Safe Exam Browser.'),
    )
    seb_browser_exam_key = models.CharField(
        max_length=128,
        blank=True,
        default='',
        verbose_name=_('SEB Browser Exam Key / Config Key (tùy chọn)'),
        help_text=_('Để trống nếu chỉ kiểm tra User-Agent SEB; nhập khóa hex 64 ký tự để xác thực header SHA256 của SEB.'),
    )
    auto_lock_generated_accounts = models.BooleanField(
        default=False,
        verbose_name=_('Tự khóa tài khoản sinh tự động sau khi hết giờ thi'),
    )

    # Redesigned Public Live Ranking Link
    is_ranking_published = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name=_('Công khai đường link bảng xếp hạng (Live Ranking)'),
    )
    public_ranking_slug = models.CharField(
        max_length=80,
        unique=True,
        null=True,
        blank=True,
        validators=[slug_validator],
        verbose_name=_('Đường dẫn Ranking công khai'),
        help_text=_('Ví dụ: hsg-tinh-2026 -> truy cập tại /live/hsg-tinh-2026/'),
    )
    public_ranking_title = models.CharField(
        max_length=160,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề hiển thị trên bảng điểm công khai'),
        help_text=_('Để trống để dùng tên kỳ thi mặc định.'),
    )
    public_ranking_subtitle = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Dòng mô tả phụ (Hội đồng thi / Trường)'),
    )
    show_real_name_public = models.BooleanField(
        default=True,
        verbose_name=_('Hiển thị Họ và tên trên bảng điểm công khai'),
    )
    show_organization_public = models.BooleanField(
        default=True,
        verbose_name=_('Hiển thị Lớp/Trường & bộ lọc trên bảng điểm công khai'),
    )
    respect_freeze_public = models.BooleanField(
        default=True,
        verbose_name=_('Tôn trọng đóng băng bảng điểm (Frozen) trên link công khai'),
    )
    public_refresh_seconds = models.PositiveIntegerField(
        default=10,
        validators=[MinValueValidator(3), MaxValueValidator(300)],
        verbose_name=_('Chu kỳ tự cập nhật bảng điểm (giây)'),
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_official_contests',
        verbose_name=_('Người tạo'),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_('Ngày tạo'))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Cập nhật lần cuối'))

    class Meta:
        ordering = ['-contest__start_time', '-id']
        verbose_name = _('Cấu hình Kỳ thi chính thức')
        verbose_name_plural = _('Các Kỳ thi chính thức')
        permissions = (
            ('manage_official_contest', _('Can manage official contests and proctoring')),
        )

    def __str__(self):
        return f'[Chính thức] {self.contest.name} ({self.contest.key})'

    @property
    def lock_start_time(self):
        return self.contest.start_time - timedelta(minutes=self.lock_before_minutes or 0)

    def get_public_ranking_url(self):
        if self.public_ranking_slug:
            return reverse('official_contest_live:live_ranking', args=[self.public_ranking_slug])
        return ''

    def get_exam_phase(self, now=None):
        now = now or timezone.now()
        if now < self.contest.start_time:
            if self.lock_before_minutes and now >= self.lock_start_time:
                return 'PRE_LOCK'
            return 'UPCOMING'
        if now <= self.contest.end_time:
            return 'RUNNING'
        return 'ENDED'


class OfficialContestParticipant(models.Model):
    config = models.ForeignKey(
        OfficialContestConfig,
        on_delete=models.CASCADE,
        related_name='participants',
        verbose_name=_('Kỳ thi chính thức'),
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='official_participations',
        verbose_name=_('Tài khoản thí sinh'),
    )
    student_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        verbose_name=_('Số báo danh (SBD)'),
    )
    full_name = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Họ và tên'),
    )
    class_school = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Lớp / Trường'),
    )
    is_generated_account = models.BooleanField(
        default=False,
        verbose_name=_('Tài khoản sinh tự động'),
    )
    active_session_key = models.CharField(
        max_length=64,
        blank=True,
        default='',
        verbose_name=_('Session đang hoạt động'),
    )
    bound_ip = models.GenericIPAddressField(
        null=True,
        blank=True,
        verbose_name=_('IP cố định ban đầu'),
    )
    last_ip = models.GenericIPAddressField(
        null=True,
        blank=True,
        verbose_name=_('IP gần nhất'),
    )
    last_user_agent = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Trình duyệt gần nhất'),
    )
    last_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name=_('Hoạt động gần nhất'),
    )
    extra_minutes = models.PositiveIntegerField(
        default=0,
        validators=[MaxValueValidator(600)],
        verbose_name=_('Thời gian bù riêng (phút)'),
    )
    ip_unlock_once = models.BooleanField(
        default=False,
        verbose_name=_('Cho phép đổi máy/IP 1 lần'),
    )
    warning_count = models.PositiveIntegerField(
        default=0,
        verbose_name=_('Số cảnh báo bảo mật'),
    )
    is_suspended = models.BooleanField(
        default=False,
        verbose_name=_('Đang bị tạm đình chỉ'),
    )
    notes = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Ghi chú giám thị'),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (('config', 'profile'),)
        ordering = ['student_code', 'profile__user__username']
        verbose_name = _('Thí sinh Kỳ thi chính thức')
        verbose_name_plural = _('Danh sách thí sinh Kỳ thi chính thức')

    def __str__(self):
        label = self.student_code or self.profile.username
        return f'{label} ({self.config.contest.key})'

    @property
    def is_online(self):
        if not self.last_seen_at:
            return False
        return (timezone.now() - self.last_seen_at) <= timedelta(minutes=2)

    @property
    def effective_end_time(self):
        return self.config.contest.end_time + timedelta(minutes=self.extra_minutes or 0)


class OfficialContestAuditLog(models.Model):
    SEV_INFO = 'INFO'
    SEV_WARNING = 'WARNING'
    SEV_CRITICAL = 'CRITICAL'
    SEVERITY_CHOICES = (
        (SEV_INFO, _('Thông tin')),
        (SEV_WARNING, _('Cảnh báo')),
        (SEV_CRITICAL, _('Nghiêm trọng')),
    )

    EVT_LOGIN_ENTER = 'LOGIN_ENTER'
    EVT_BLOCKED_URL = 'BLOCKED_URL'
    EVT_IP_MISMATCH = 'IP_MISMATCH'
    EVT_IP_WHITELIST = 'IP_OUTSIDE_WHITELIST'
    EVT_SESSION_CONFLICT = 'SESSION_CONFLICT'
    EVT_SEB_DENIED = 'SEB_DENIED'
    EVT_TAB_SWITCH = 'TAB_SWITCH'
    EVT_LONG_PASTE = 'LONG_PASTE'
    EVT_PROCTOR_ACTION = 'PROCTOR_ACTION'
    EVT_FORCE_LOGOUT = 'FORCE_LOGOUT'
    EVT_DISQUALIFY = 'DISQUALIFY'
    EVT_EXTRA_TIME = 'EXTRA_TIME'

    EVENT_CHOICES = (
        (EVT_LOGIN_ENTER, _('Vào phòng thi')),
        (EVT_BLOCKED_URL, _('Truy cập URL bị chặn')),
        (EVT_IP_MISMATCH, _('Đổi địa chỉ IP')),
        (EVT_IP_WHITELIST, _('IP ngoài dải phòng thi')),
        (EVT_SESSION_CONFLICT, _('Đăng nhập trùng phiên')),
        (EVT_SEB_DENIED, _('Sai trình duyệt SEB')),
        (EVT_TAB_SWITCH, _('Rời tab / mất focus')),
        (EVT_LONG_PASTE, _('Dán đoạn code dài')),
        (EVT_PROCTOR_ACTION, _('Thao tác giám thị')),
        (EVT_FORCE_LOGOUT, _('Đá phiên đăng nhập')),
        (EVT_DISQUALIFY, _('Đình chỉ / Loại thí sinh')),
        (EVT_EXTRA_TIME, _('Cấp bù giờ riêng')),
    )

    config = models.ForeignKey(
        OfficialContestConfig,
        on_delete=models.CASCADE,
        related_name='audit_logs',
        verbose_name=_('Kỳ thi chính thức'),
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='official_audit_logs',
        verbose_name=_('Thí sinh'),
    )
    event_type = models.CharField(
        max_length=32,
        choices=EVENT_CHOICES,
        db_index=True,
        verbose_name=_('Loại sự kiện'),
    )
    severity = models.CharField(
        max_length=16,
        choices=SEVERITY_CHOICES,
        default=SEV_INFO,
        db_index=True,
        verbose_name=_('Mức độ'),
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name=_('Địa chỉ IP'))
    path = models.CharField(max_length=512, blank=True, default='', verbose_name=_('Đường dẫn'))
    detail = models.TextField(blank=True, default='', verbose_name=_('Chi tiết'))
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='official_proctor_logs',
        verbose_name=_('Giám thị thực hiện'),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name=_('Thời gian'))

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = _('Nhật ký bảo mật Kỳ thi chính thức')
        verbose_name_plural = _('Nhật ký bảo mật Kỳ thi chính thức')
        indexes = [
            models.Index(fields=['config', '-created_at']),
            models.Index(fields=['config', 'severity', '-created_at']),
            models.Index(fields=['config', 'profile', '-created_at']),
        ]

    def __str__(self):
        who = self.profile.username if self.profile_id else 'System'
        return f'[{self.severity}] {who} - {self.event_type}'
