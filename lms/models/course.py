from decimal import Decimal
import secrets
import string

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from lms.models.library import Resource, ResourceVersion
from lms.models.organization import GRADE_LEVEL_CHOICES, SHARE_SCOPE_CHOICES, Department, Subject


def generate_join_code(length=8):
    alphabet = string.ascii_uppercase + string.digits
    alphabet = alphabet.replace('O', '').replace('0', '').replace('I', '').replace('1', '')
    return ''.join(secrets.choice(alphabet) for _ in range(length))


class Course(models.Model):
    """Course container: either a reusable Master Blueprint or a Classroom's live course instance."""

    title = models.CharField(max_length=255, verbose_name='Tên khóa học')
    slug = models.SlugField(max_length=160, unique=True)
    description = models.TextField(blank=True, verbose_name='Mô tả')
    owner = models.ForeignKey(
        'judge.Profile',
        on_delete=models.PROTECT,
        related_name='lms_courses',
        verbose_name='Người tạo',
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='courses',
        verbose_name='Môn học',
    )
    grade_level = models.PositiveSmallIntegerField(
        choices=GRADE_LEVEL_CHOICES,
        default=0,
        verbose_name='Khối lớp',
    )
    is_blueprint = models.BooleanField(default=False, db_index=True, verbose_name='Là khóa học mẫu')
    source_blueprint = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='derived_courses',
        verbose_name='Áp dụng từ khóa mẫu',
    )
    share_scope = models.CharField(
        max_length=24,
        choices=SHARE_SCOPE_CHOICES,
        default='private',
        verbose_name='Phạm vi chia sẻ khóa mẫu',
    )
    shared_departments = models.ManyToManyField(
        Department,
        blank=True,
        related_name='shared_courses',
        verbose_name='Tổ chuyên môn được chia sẻ',
    )
    is_archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']
        verbose_name = 'Khóa học'
        verbose_name_plural = 'Khóa học'

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.title)[:120] or 'course'
            candidate = base
            idx = 1
            while Course.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                idx += 1
                candidate = f'{base[:110]}-{idx}'
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        prefix = '[Mẫu] ' if self.is_blueprint else ''
        return f'{prefix}{self.title}'


class Classroom(models.Model):
    """Concrete class instance (e.g. 10A1 Tin học 2026-2027) owning a live Course."""

    SEMESTER_CHOICES = [
        ('', 'Không phân học kỳ'),
        ('HK1', 'Học kỳ 1'),
        ('HK2', 'Học kỳ 2'),
        ('YEAR', 'Cả năm'),
    ]

    name = models.CharField(max_length=255, verbose_name='Tên lớp học')
    code = models.SlugField(max_length=64, unique=True, verbose_name='Mã lớp')
    description = models.TextField(blank=True, verbose_name='Mô tả lớp')
    course = models.OneToOneField(
        Course,
        on_delete=models.CASCADE,
        related_name='classroom',
        verbose_name='Khóa học thực thi',
    )
    organization = models.ForeignKey(
        'judge.Organization',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_classrooms',
        verbose_name='Tổ chức CSOJ liên kết',
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='classrooms',
        verbose_name='Tổ chuyên môn',
    )
    academic_year = models.CharField(max_length=20, blank=True, default='', verbose_name='Năm học')
    semester = models.CharField(max_length=16, choices=SEMESTER_CHOICES, blank=True, default='', verbose_name='Học kỳ')
    join_code = models.CharField(max_length=16, unique=True, blank=True, verbose_name='Mã tham gia lớp')
    join_code_enabled = models.BooleanField(default=True, verbose_name='Cho phép tham gia bằng mã')
    require_join_approval = models.BooleanField(default=False, verbose_name='Cần giáo viên duyệt khi tham gia')
    is_archived = models.BooleanField(default=False, db_index=True, verbose_name='Đã lưu trữ')
    created_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.PROTECT,
        related_name='created_lms_classrooms',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Lớp học'
        verbose_name_plural = 'Lớp học'

    def save(self, *args, **kwargs):
        if not self.code:
            base = slugify(self.name)[:48] or 'class'
            candidate = base
            idx = 1
            while Classroom.objects.filter(code=candidate).exclude(pk=self.pk).exists():
                idx += 1
                candidate = f'{base[:40]}-{idx}'
            self.code = candidate
        if not self.join_code:
            candidate = generate_join_code()
            while Classroom.objects.filter(join_code=candidate).exists():
                candidate = generate_join_code()
            self.join_code = candidate
        super().save(*args, **kwargs)

    def regenerate_join_code(self):
        candidate = generate_join_code()
        while Classroom.objects.filter(join_code=candidate).exists():
            candidate = generate_join_code()
        self.join_code = candidate
        self.save(update_fields=['join_code', 'updated_at'])
        return candidate

    def active_students(self):
        return self.enrollments.filter(role='student', status='active').select_related('profile', 'profile__user')

    def __str__(self):
        year = f' ({self.academic_year})' if self.academic_year else ''
        return f'{self.name}{year}'


class ClassEnrollment(models.Model):
    """Membership & role of a Profile inside a Classroom."""

    ROLE_CHOICES = [
        ('teacher', 'Giáo viên'),
        ('ta', 'Trợ giảng'),
        ('student', 'Học sinh'),
    ]

    STATUS_CHOICES = [
        ('active', 'Đang học / Giảng dạy'),
        ('pending', 'Chờ duyệt'),
        ('removed', 'Đã rời lớp'),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='enrollments',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_enrollments',
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default='student', db_index=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='active', db_index=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('classroom', 'profile')]
        ordering = ['role', 'profile__user__username']
        verbose_name = 'Ghi danh lớp học'
        verbose_name_plural = 'Ghi danh lớp học'

    def __str__(self):
        return f'{self.profile} -> {self.classroom} ({self.role}/{self.status})'


class ClassGroup(models.Model):
    """Student subgroup within a Classroom for differentiated assignments."""

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='groups',
    )
    name = models.CharField(max_length=128, verbose_name='Tên nhóm')
    description = models.TextField(blank=True)
    members = models.ManyToManyField(
        'judge.Profile',
        blank=True,
        related_name='lms_class_groups',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('classroom', 'name')]
        ordering = ['name']
        verbose_name = 'Nhóm học sinh'
        verbose_name_plural = 'Nhóm học sinh'

    def __str__(self):
        return f'{self.classroom.name} - {self.name}'


class Module(models.Model):
    """Chapter / Section inside a Course."""

    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name='modules',
    )
    title = models.CharField(max_length=255, verbose_name='Tên chương / mục')
    description = models.TextField(blank=True)
    order = models.PositiveIntegerField(default=0, db_index=True)
    is_visible = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Chương học'
        verbose_name_plural = 'Chương học'

    def __str__(self):
        return f'{self.course.title} :: {self.title}'


class CourseItem(models.Model):
    """Assignment context pointer referencing a canonical Resource (with pinned version)."""

    TARGET_SCOPE_CHOICES = [
        ('all', 'Cả lớp'),
        ('groups', 'Nhóm học sinh được chọn'),
        ('students', 'Học sinh được chọn'),
    ]

    GRADE_CATEGORY_CHOICES = [
        ('regular', 'Đánh giá thường xuyên'),
        ('midterm', 'Giữa kỳ'),
        ('final', 'Cuối kỳ'),
        ('practice', 'Luyện tập (không tính điểm tổng)'),
    ]

    SCORING_MODE_CHOICES = [
        ('highest', 'Điểm cao nhất'),
        ('latest', 'Lần làm gần nhất'),
        ('average', 'Trung bình các lần'),
        ('first', 'Lần làm đầu tiên'),
    ]

    module = models.ForeignKey(
        Module,
        on_delete=models.CASCADE,
        related_name='items',
    )
    resource = models.ForeignKey(
        Resource,
        on_delete=models.PROTECT,
        related_name='course_items',
        verbose_name='Học liệu gốc',
    )
    pinned_version = models.ForeignKey(
        ResourceVersion,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='pinned_course_items',
        verbose_name='Phiên bản khóa',
    )
    title_override = models.CharField(max_length=255, blank=True, verbose_name='Tên hiển thị riêng')
    instructions = models.TextField(blank=True, verbose_name='Hướng dẫn giao bài')
    order = models.PositiveIntegerField(default=0, db_index=True)

    target_scope = models.CharField(max_length=16, choices=TARGET_SCOPE_CHOICES, default='all')
    target_groups = models.ManyToManyField(ClassGroup, blank=True, related_name='assigned_items')
    target_students = models.ManyToManyField('judge.Profile', blank=True, related_name='targeted_lms_items')

    open_at = models.DateTimeField(null=True, blank=True, verbose_name='Thời điểm mở')
    due_at = models.DateTimeField(null=True, blank=True, verbose_name='Hạn nộp')
    max_score = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal('10.00'))
    weight = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('1.00'))
    grade_category = models.CharField(max_length=16, choices=GRADE_CATEGORY_CHOICES, default='regular')
    scoring_mode = models.CharField(max_length=16, choices=SCORING_MODE_CHOICES, default='highest')
    is_visible = models.BooleanField(default=True, db_index=True)
    config = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Nội dung bài học / Bài giao'
        verbose_name_plural = 'Nội dung bài học / Bài giao'

    def save(self, *args, **kwargs):
        if self.pinned_version_id is None and self.resource_id and self.resource.current_version_id:
            self.pinned_version_id = self.resource.current_version_id
        super().save(*args, **kwargs)

    @property
    def display_title(self):
        return self.title_override or self.resource.title

    @property
    def effective_version(self):
        return self.pinned_version or self.resource.current_version

    @property
    def has_newer_version(self):
        return bool(
            self.resource.current_version_id
            and self.pinned_version_id
            and self.resource.current_version_id != self.pinned_version_id
        )

    @property
    def classroom(self):
        return getattr(self.module.course, 'classroom', None)

    @property
    def scores_published(self):
        """Per-CourseItem (classroom-scoped) score visibility flag. Never stored on root Resource."""
        cfg = self.config or {}
        if cfg.get('review_policy') == 'never':
            return False
        return bool(cfg.get('scores_published', True))

    @property
    def scores_published_at(self):
        return (self.config or {}).get('scores_published_at', '')

    def get_linked_quiz(self):
        """Return the linked Quiz object if this CourseItem's resource is a Quiz, else None."""
        if not self.resource_id or self.resource.handler_code != 'quiz':
            return None
        from lms.models.quiz import Quiz
        ver = self.effective_version
        qid = (
            ((ver.payload or {}).get('quiz_id') if ver else None)
            or (self.resource.config or {}).get('quiz_id')
            or self.resource.object_id
        )
        return Quiz.objects.filter(pk=qid).first() if qid else None

    def effective_review_policy(self, quiz=None):
        """Return (policy_code, source) for this CourseItem ('never'|'score_only'|'after_due'|'after_submit', 'item'|'quiz'|'default')."""
        cfg = self.config or {}
        if not cfg.get('scores_published', True):
            return 'never', 'item'
        override = (cfg.get('review_policy') or '').strip()
        if override in ('never', 'score_only', 'after_due', 'after_submit'):
            return override, 'item'
        q = quiz if quiz is not None else self.get_linked_quiz()
        if q and getattr(q, 'review_policy', ''):
            return q.review_policy, 'quiz'
        return 'after_submit', 'default'

    def set_review_policy(self, policy, by_user=None):
        """Set per-CourseItem 4-level publication & review policy (completely isolated from root Quiz & other classes)."""
        policy = (policy or '').strip()
        cfg = dict(self.config or {})
        if policy == '':
            cfg.pop('review_policy', None)
            cfg['scores_published'] = True
        elif policy == 'never':
            cfg['review_policy'] = 'never'
            cfg['scores_published'] = False
            cfg['scores_published_at'] = ''
        elif policy in ('score_only', 'after_due', 'after_submit'):
            cfg['review_policy'] = policy
            cfg['scores_published'] = True
            cfg['scores_published_at'] = timezone.now().isoformat()
        else:
            return
        if by_user is not None:
            cfg['scores_published_by'] = getattr(by_user, 'username', str(by_user))
        self.config = cfg
        self.save(update_fields=['config', 'updated_at'])

    def set_scores_published(self, published, by_user=None):
        cfg = dict(self.config or {})
        published = bool(published)
        cfg['scores_published'] = published
        cfg['scores_published_at'] = timezone.now().isoformat() if published else ''
        if not published:
            if cfg.get('review_policy') in ('score_only', 'after_due', 'after_submit'):
                cfg['_prev_review_policy'] = cfg['review_policy']
            if self.resource_id and self.resource.handler_code == 'quiz':
                cfg['review_policy'] = 'never'
        else:
            if cfg.get('review_policy') == 'never':
                prev = cfg.get('_prev_review_policy')
                cfg['review_policy'] = prev if prev in ('score_only', 'after_due', 'after_submit') else 'score_only'
        if by_user is not None:
            cfg['scores_published_by'] = getattr(by_user, 'username', str(by_user))
        self.config = cfg
        self.save(update_fields=['config', 'updated_at'])

    def get_target_profiles(self):
        """Return QuerySet of active student profiles targeted by this CourseItem."""
        from judge.models import Profile
        classroom = self.classroom
        if not classroom:
            return Profile.objects.none()
        active_ids = classroom.enrollments.filter(
            role='student', status='active',
        ).values_list('profile_id', flat=True)
        if self.target_scope == 'all':
            return Profile.objects.filter(id__in=active_ids)
        if self.target_scope == 'groups':
            return Profile.objects.filter(
                id__in=active_ids,
                lms_class_groups__in=self.target_groups.all(),
            ).distinct()
        if self.target_scope == 'students':
            return Profile.objects.filter(id__in=active_ids).filter(
                id__in=self.target_students.values_list('id', flat=True),
            ).distinct()
        return Profile.objects.none()

    def is_profile_targeted(self, profile):
        if not profile:
            return False
        if self.target_scope == 'all':
            return True
        if self.target_scope == 'students':
            return self.target_students.filter(pk=profile.pk).exists()
        if self.target_scope == 'groups':
            return self.target_groups.filter(members=profile).exists()
        return False

    def __str__(self):
        return f'{self.module.title} :: {self.display_title}'


class Prerequisite(models.Model):
    """Sequential unlock chain between CourseItems within the same Course."""

    RULE_TYPE_CHOICES = [
        ('completed', 'Đã hoàn thành'),
        ('min_score_pct', 'Đạt tối thiểu % điểm'),
        ('min_reading_pct', 'Đọc tối thiểu % tài liệu'),
    ]

    course_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='prerequisites',
    )
    required_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='unlocks_items',
    )
    rule_type = models.CharField(max_length=24, choices=RULE_TYPE_CHOICES, default='completed')
    threshold = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))

    class Meta:
        unique_together = [('course_item', 'required_item')]
        verbose_name = 'Điều kiện tiên quyết'
        verbose_name_plural = 'Điều kiện tiên quyết'

    def clean(self):
        if self.course_item_id and self.required_item_id:
            if self.course_item_id == self.required_item_id:
                raise ValidationError('Một bài học không thể là điều kiện tiên quyết của chính nó.')
            if self.course_item.module.course_id != self.required_item.module.course_id:
                raise ValidationError('Điều kiện tiên quyết phải nằm trong cùng một khóa học.')
            from lms.services.prerequisites import detect_prerequisite_cycle
            if detect_prerequisite_cycle(self.course_item, self.required_item):
                raise ValidationError('Phát hiện vòng lặp điều kiện tiên quyết (cycle).')

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.required_item.display_title} -> {self.course_item.display_title}'


class PrerequisiteOverride(models.Model):
    """Manual teacher override to unlock a gated CourseItem for a specific student."""

    course_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='prerequisite_overrides',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_prerequisite_overrides',
    )
    unlocked_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('course_item', 'profile')]
        verbose_name = 'Mở khóa ngoại lệ'
        verbose_name_plural = 'Mở khóa ngoại lệ'


class ClassAnnouncement(models.Model):
    """Pinned / chronological announcements for a Classroom."""

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name='announcements',
    )
    author = models.ForeignKey(
        'judge.Profile',
        on_delete=models.PROTECT,
        related_name='lms_announcements',
    )
    title = models.CharField(max_length=255, verbose_name='Tiêu đề')
    content = models.TextField(verbose_name='Nội dung')
    is_pinned = models.BooleanField(default=False, verbose_name='Ghim đầu lớp')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_pinned', '-created_at']
        verbose_name = 'Thông báo lớp học'
        verbose_name_plural = 'Thông báo lớp học'

    def __str__(self):
        return f'[{self.classroom.code}] {self.title}'


class CourseItemGroup(models.Model):
    """Per-assignment student work group snapshot (isolated per CourseItem so re-splitting later never breaks old grades)."""

    course_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='task_groups',
    )
    name = models.CharField(max_length=128, verbose_name='Tên nhóm')
    leader = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lms_led_task_groups',
        verbose_name='Nhóm trưởng',
    )
    source_session = models.ForeignKey(
        'lms.GroupingSession',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='applied_item_groups',
    )
    order = models.PositiveIntegerField(default=0, db_index=True)
    note = models.CharField(max_length=255, blank=True)
    membership_changed_after_approval = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('course_item', 'name')]
        ordering = ['order', 'name', 'id']
        verbose_name = 'Nhóm làm bài tập'
        verbose_name_plural = 'Nhóm làm bài tập'

    def __str__(self):
        return f'{self.course_item.display_title} :: {self.name}'


class CourseItemGroupMember(models.Model):
    """Student membership & post-submission teacher audit record inside a CourseItemGroup."""

    ROLE_CHOICES = [
        ('leader', 'Nhóm trưởng'),
        ('member', 'Thành viên'),
    ]

    PARTICIPATION_CHOICES = [
        ('present', 'Tham gia đầy đủ'),
        ('partial', 'Tham gia một phần'),
        ('absent', 'Vắng / Không tham gia'),
    ]

    APPROVAL_CHOICES = [
        ('pending', 'Chờ GV hậu kiểm'),
        ('approved', 'Đã duyệt điểm'),
        ('excluded', 'Không gán điểm / Miễn'),
    ]

    group = models.ForeignKey(
        CourseItemGroup,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    course_item = models.ForeignKey(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='group_memberships',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_task_group_memberships',
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default='member')
    participation_status = models.CharField(max_length=16, choices=PARTICIPATION_CHOICES, default='present')
    contribution_pct = models.PositiveSmallIntegerField(default=100, verbose_name='% đóng góp')
    individual_score = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    approval_status = models.CharField(max_length=16, choices=APPROVAL_CHOICES, default='pending', db_index=True)
    approved_score = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    approved_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    member_note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('course_item', 'profile')]
        ordering = ['role', 'profile__user__username']
        indexes = [
            models.Index(fields=['group', 'profile']),
            models.Index(fields=['course_item', 'approval_status']),
        ]
        verbose_name = 'Thành viên nhóm làm bài'
        verbose_name_plural = 'Thành viên nhóm làm bài'

    def save(self, *args, **kwargs):
        if self.group_id and not self.course_item_id:
            self.course_item_id = self.group.course_item_id
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.group.name} :: {self.profile} ({self.get_role_display()})'
