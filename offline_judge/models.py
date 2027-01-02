import os

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def default_ext_mapping():
    return {
        '.cpp': 'CPP14',
        '.cc': 'CPP14',
        '.cxx': 'CPP14',
        '.c': 'C11',
        '.py': 'PY3',
        '.pas': 'PAS',
        '.pp': 'PAS',
        '.java': 'JAVA',
    }


class OfflineExam(models.Model):
    STATUS_DRAFT = 'DRAFT'
    STATUS_GRADING = 'GRADING'
    STATUS_LOCKED = 'LOCKED'
    STATUS_CHOICES = (
        (STATUS_DRAFT, _('Nháp (Draft)')),
        (STATUS_GRADING, _('Đang chấm (Grading)')),
        (STATUS_LOCKED, _('Đã khóa (Locked)')),
    )

    name = models.CharField(
        max_length=255,
        verbose_name=_('Tên kỳ thi'),
    )
    exam_date = models.DateField(
        default=timezone.localdate,
        null=True,
        blank=True,
        verbose_name=_('Ngày thi'),
    )
    description = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Ghi chú'),
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
        db_index=True,
        verbose_name=_('Trạng thái'),
    )
    allowed_languages = models.ManyToManyField(
        'judge.Language',
        blank=True,
        related_name='offline_exams',
        verbose_name=_('Ngôn ngữ cho phép'),
    )
    ext_mapping = models.JSONField(
        default=default_ext_mapping,
        blank=True,
        verbose_name=_('Ánh xạ đuôi file'),
        help_text=_('JSON ánh xạ đuôi file sang mã ngôn ngữ CSOJ, ví dụ {".cpp": "CPP14", ".py": "PY3"}.'),
    )
    selected_judges = models.ManyToManyField(
        'judge.Judge',
        blank=True,
        related_name='offline_exams',
        verbose_name=_('Máy chấm chỉ định'),
        help_text=_('Để trống để sử dụng tất cả máy chấm đang hoạt động.'),
    )
    auto_strip_freopen = models.BooleanField(
        default=True,
        verbose_name=_('Tự động vô hiệu hóa freopen'),
        help_text=_('Tự động vô hiệu hóa lệnh freopen/assign khi bài trên CSOJ dùng Standard I/O.'),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_offline_exams',
        verbose_name=_('Người tạo'),
    )
    collaborators = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='collaborated_offline_exams',
        verbose_name=_('Thành viên Hội đồng (Đồng quản lý)'),
        help_text=_('Các giáo viên/cán bộ được phép cùng soạn đề, tải gói test và chấm kỳ thi này.'),
    )
    restrict_to_council = models.BooleanField(
        default=True,
        verbose_name=_('Cô lập đề thi theo Hội đồng ra đề'),
        help_text=_('Khi bật, chỉ người tạo, thành viên Hội đồng được chỉ định và Superuser mới xem/tải gói đề và test.'),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_('Ngày tạo'))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Cập nhật lần cuối'))

    class Meta:
        ordering = ['-exam_date', '-created_at']
        verbose_name = _('Kỳ thi offline')
        verbose_name_plural = _('Các kỳ thi offline')
        permissions = (
            ('manage_exam', _('Can manage offline exams and grading')),
            ('build_exam_package', _('Can author exam papers and export encrypted exam packages')),
        )

    def __str__(self):
        return self.name

    @property
    def is_locked(self):
        return self.status == self.STATUS_LOCKED

    def is_accessible_by(self, user):
        """Object-level security check: enforce council isolation when enabled."""
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        if not self.restrict_to_council:
            return True
        if self.created_by_id is None or self.created_by_id == user.id:
            return True
        return self.collaborators.filter(pk=user.pk).exists()

    def get_private_package_dir(self):
        """
        Private storage directory OUTSIDE public MEDIA_ROOT/webroot so Nginx can never
        serve sensitive exam papers, reference solutions, or test archives directly.
        """
        base_dir = getattr(settings, 'OFFLINE_EXAM_PACKAGE_ROOT', '/var/tmp/csoj_exam_packages')
        return os.path.join(base_dir, f'exam_{self.pk}')

    def get_normalized_ext_mapping(self):
        """Return lowercase extension -> uppercase language key mapping."""
        raw = self.ext_mapping if isinstance(self.ext_mapping, dict) else {}
        normalized = {}
        for ext, lang_key in raw.items():
            if not ext or not lang_key:
                continue
            clean_ext = str(ext).strip().lower()
            if not clean_ext.startswith('.'):
                clean_ext = '.' + clean_ext
            normalized[clean_ext] = str(lang_key).strip()
        return normalized

    def get_temp_storage_dir(self):
        media_root = getattr(settings, 'MEDIA_ROOT', '') or os.path.join(settings.BASE_DIR, 'media')
        return os.path.join(media_root, 'offline_judge', f'exam_{self.pk}')

    def get_absolute_url(self):
        return reverse('offline_judge:exam_detail', args=[self.pk])


class OfflineExamProblem(models.Model):
    exam = models.ForeignKey(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='exam_problems',
        verbose_name=_('Kỳ thi'),
    )
    problem = models.ForeignKey(
        'judge.Problem',
        on_delete=models.CASCADE,
        related_name='offline_exam_problems',
        verbose_name=_('Bài tập CSOJ'),
    )
    order = models.PositiveIntegerField(
        default=1,
        verbose_name=_('Thứ tự'),
    )
    custom_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        verbose_name=_('Mã bài tùy biến'),
        help_text=_('Mã bài để đối chiếu tên file thí sinh nếu khác problem.code (ví dụ: BAI1).'),
    )
    max_points = models.FloatField(
        default=100.0,
        validators=[MinValueValidator(0.0)],
        verbose_name=_('Điểm tối đa'),
    )
    input_file = models.CharField(
        max_length=128,
        blank=True,
        default='',
        verbose_name=_('File Input tùy biến'),
        help_text=_('Ví dụ: BAI1.INP (để trống nếu dùng theo cấu hình gốc của bài).'),
    )
    output_file = models.CharField(
        max_length=128,
        blank=True,
        default='',
        verbose_name=_('File Output tùy biến'),
        help_text=_('Ví dụ: BAI1.OUT (để trống nếu dùng theo cấu hình gốc của bài).'),
    )
    custom_title = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề hiển thị trên đề thi'),
        help_text=_('Để trống để dùng tên bài gốc trên CSOJ.'),
    )
    custom_time_limit = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0.1)],
        verbose_name=_('Thời gian hiển thị (giây)'),
        help_text=_('Để trống để lấy theo giới hạn thời gian của bài trên CSOJ.'),
    )
    custom_memory_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_('Bộ nhớ hiển thị (MB)'),
        help_text=_('Để trống để lấy theo giới hạn bộ nhớ của bài trên CSOJ.'),
    )
    solution_submission = models.ForeignKey(
        'judge.Submission',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name=_('Bài nộp 100% chọn làm code chuẩn'),
        help_text=_('Để trống để hệ thống tự chọn bài AC 100% tốt nhất (ưu tiên Admin/Tác giả).'),
    )

    class Meta:
        ordering = ['order', 'id']
        unique_together = (('exam', 'problem'),)
        verbose_name = _('Bài thi offline')
        verbose_name_plural = _('Các bài thi offline')

    def __str__(self):
        return f'{self.exam.name} - {self.effective_code} ({self.problem.code})'

    @property
    def effective_code(self):
        return (self.custom_code or self.problem.code).strip()

    @property
    def effective_code_upper(self):
        return self.effective_code.upper()

    @property
    def effective_title(self):
        return (self.custom_title or self.problem.name).strip()

    @property
    def uses_file_io(self):
        if (self.input_file and self.input_file.strip()) or (self.output_file and self.output_file.strip()):
            return True
        io_info = self.problem.io_method or {}
        return io_info.get('method') == 'file'

    @property
    def effective_input_file(self):
        if self.input_file and self.input_file.strip():
            return self.input_file.strip()
        io_info = self.problem.io_method or {}
        if io_info.get('method') == 'file' and io_info.get('input'):
            return str(io_info['input']).strip()
        return f'{self.effective_code_upper}.INP'

    @property
    def effective_output_file(self):
        if self.output_file and self.output_file.strip():
            return self.output_file.strip()
        io_info = self.problem.io_method or {}
        if io_info.get('method') == 'file' and io_info.get('output'):
            return str(io_info['output']).strip()
        return f'{self.effective_code_upper}.OUT'

    @property
    def effective_time_limit(self):
        if self.custom_time_limit is not None:
            return float(self.custom_time_limit)
        return float(self.problem.time_limit or 1.0)

    @property
    def effective_memory_mb(self):
        if self.custom_memory_limit is not None:
            return int(self.custom_memory_limit)
        kb = int(self.problem.memory_limit or 262144)
        return max(1, round(kb / 1024))


class OfflineStudent(models.Model):
    exam = models.ForeignKey(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='students',
        verbose_name=_('Kỳ thi'),
    )
    folder_name = models.CharField(
        max_length=255,
        verbose_name=_('Tên thư mục gốc'),
        help_text=_('SBD, Mã phách hoặc Họ tên từ thư mục bài làm trong file ZIP.'),
    )
    student_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        verbose_name=_('Số báo danh (SBD)'),
    )
    exam_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        verbose_name=_('Mã phách'),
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
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_('Ngày tạo'))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Cập nhật lần cuối'))

    class Meta:
        ordering = ['student_code', 'folder_name', 'id']
        unique_together = (('exam', 'folder_name'),)
        verbose_name = _('Thí sinh offline')
        verbose_name_plural = _('Danh sách thí sinh offline')

    def __str__(self):
        parts = [self.folder_name]
        if self.full_name:
            parts.append(self.full_name)
        return ' - '.join(parts)

    @property
    def display_code(self):
        return self.student_code or self.exam_code or self.folder_name


class OfflineSubmission(models.Model):
    MATCH_MATCHED = 'MATCHED'
    MATCH_UNMATCHED = 'UNMATCHED_NAME'
    MATCH_DUPLICATE = 'DUPLICATE'
    MATCH_EMPTY_OR_ERROR = 'EMPTY_OR_ERROR'
    MATCH_STATUS_CHOICES = (
        (MATCH_MATCHED, _('Khớp hợp lệ')),
        (MATCH_UNMATCHED, _('Sai tên bài / Không khớp')),
        (MATCH_DUPLICATE, _('Nộp trùng bài')),
        (MATCH_EMPTY_OR_ERROR, _('File rỗng / Lỗi')),
    )

    exam = models.ForeignKey(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='submissions',
        verbose_name=_('Kỳ thi'),
    )
    student = models.ForeignKey(
        OfflineStudent,
        on_delete=models.CASCADE,
        related_name='submissions',
        verbose_name=_('Thí sinh'),
    )
    exam_problem = models.ForeignKey(
        OfflineExamProblem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submissions',
        verbose_name=_('Bài thi'),
    )
    original_filename = models.CharField(
        max_length=255,
        verbose_name=_('Tên file gốc'),
    )
    file_path = models.CharField(
        max_length=512,
        blank=True,
        default='',
        verbose_name=_('Đường dẫn file tạm'),
    )
    source_code = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Mã nguồn gốc'),
    )
    language = models.ForeignKey(
        'judge.Language',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offline_submissions',
        verbose_name=_('Ngôn ngữ'),
    )
    match_status = models.CharField(
        max_length=20,
        choices=MATCH_STATUS_CHOICES,
        default=MATCH_UNMATCHED,
        db_index=True,
        verbose_name=_('Trạng thái khớp'),
    )
    error_note = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Ghi chú lỗi / cảnh báo'),
    )
    dmoj_submission = models.OneToOneField(
        'judge.Submission',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offline_submission',
        verbose_name=_('Bài nộp CSOJ'),
    )
    score = models.FloatField(
        default=0.0,
        verbose_name=_('Điểm quy đổi'),
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name=_('File chính được chấm'),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_('Ngày tạo'))
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Cập nhật lần cuối'))

    class Meta:
        ordering = ['student__folder_name', 'exam_problem__order', 'original_filename']
        verbose_name = _('Bài nộp offline')
        verbose_name_plural = _('Các bài nộp offline')
        indexes = [
            models.Index(fields=['exam', 'match_status']),
            models.Index(fields=['exam', 'student', 'exam_problem', 'is_active']),
            models.Index(fields=['exam', 'is_active']),
        ]

    def __str__(self):
        return f'{self.student.folder_name}/{self.original_filename}'

    def compute_score_from_dmoj(self, dmoj_sub=None):
        """Scale judge.Submission test case points to OfflineExamProblem.max_points."""
        sub = dmoj_sub or self.dmoj_submission
        if sub is None or self.exam_problem is None:
            return 0.0
        # Guard against stale links if problem or language ever diverges
        if sub.problem_id != self.exam_problem.problem_id:
            return 0.0
        if self.language_id and sub.language_id != self.language_id:
            return 0.0
        if not sub.is_graded or sub.status in ('CE', 'IE', 'AB'):
            return 0.0
        case_total = sub.case_total or 0.0
        case_points = sub.case_points or 0.0
        if case_total <= 0:
            return 0.0
        scaled = round((case_points / case_total) * self.exam_problem.max_points, 3)
        if not self.exam_problem.problem.partial and case_points < case_total:
            return 0.0
        return scaled

    def sync_score_from_dmoj(self, save=True):
        """Synchronize score from linked dmoj_submission if finished grading."""
        if self.dmoj_submission is None or not self.dmoj_submission.is_graded:
            return self.score
        new_score = self.compute_score_from_dmoj()
        if save and new_score != self.score:
            self.score = new_score
            self.save(update_fields=['score', 'updated_at'])
        else:
            self.score = new_score
        return self.score

    @property
    def can_be_judged(self):
        return (
            self.is_active
            and self.match_status == self.MATCH_MATCHED
            and self.exam_problem_id is not None
            and self.language_id is not None
            and bool(self.source_code.strip())
        )


class OfflineJudgeHistory(models.Model):
    ACTION_INITIAL_JUDGE = 'INITIAL_JUDGE'
    ACTION_REJUDGE_SINGLE = 'REJUDGE_SINGLE'
    ACTION_REJUDGE_PROBLEM = 'REJUDGE_PROBLEM'
    ACTION_RECALCULATE = 'RECALCULATE'
    ACTION_CHOICES = (
        (ACTION_INITIAL_JUDGE, _('Chấm lần đầu')),
        (ACTION_REJUDGE_SINGLE, _('Chấm lại 1 bài nộp')),
        (ACTION_REJUDGE_PROBLEM, _('Chấm lại theo bài thi')),
        (ACTION_RECALCULATE, _('Tính lại điểm')),
    )

    offline_submission = models.ForeignKey(
        OfflineSubmission,
        on_delete=models.CASCADE,
        related_name='judge_histories',
        verbose_name=_('Bài nộp offline'),
    )
    dmoj_submission = models.ForeignKey(
        'judge.Submission',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offline_judge_histories',
        verbose_name=_('Bài nộp CSOJ'),
    )
    action = models.CharField(
        max_length=24,
        choices=ACTION_CHOICES,
        verbose_name=_('Thao tác'),
    )
    old_score = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_('Điểm cũ'),
    )
    new_score = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_('Điểm mới'),
    )
    status_result = models.CharField(
        max_length=16,
        blank=True,
        default='',
        verbose_name=_('Kết quả trạng thái'),
    )
    note = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Ghi chú'),
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offline_judge_actions',
        verbose_name=_('Người thực hiện'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
        verbose_name=_('Thời gian'),
    )

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = _('Lịch sử chấm bài offline')
        verbose_name_plural = _('Lịch sử chấm bài offline')

    def __str__(self):
        return f'{self.offline_submission} [{self.action}] ({self.status_result or "-"})'


DEFAULT_VOI_GENERAL_NOTES = (
    'Dấu * được thay thế bởi PAS hoặc CPP hoặc PY tương ứng với ngôn ngữ lập trình Pascal hoặc C++ hoặc Python.\n'
    'Mỗi bài bao gồm nhiều subtask, mỗi subtask bao gồm nhiều test đơn, điểm của thí sinh được tính theo từng test đơn.\n'
    'Thí sinh không được phép sử dụng các định hướng biên dịch chương trình có các từ khoá sau: pragma, optimize, target, O3, Ofast, unroll-loops, avx, avx2, fma, omit-frame-pointer.\n'
    'Bài của thí sinh sẽ được chấm điểm trên máy chấm chuẩn của Hội đồng chấm thi. Thí sinh sử dụng thông tin thời gian và bộ nhớ để đánh giá độ phức tạp đáp ứng yêu cầu đề bài.'
)

DEFAULT_VOI_FOOTER_NOTES = (
    '* Thí sinh KHÔNG được sử dụng tài liệu;\n'
    '* Giám thị KHÔNG giải thích gì thêm.'
)


class OfflineExamPaperDefaults(models.Model):
    """
    Singleton backend configuration storing default VOI exam header, notes,
    watermark, and packaging options used when creating any new OfflineExamPaper.
    """

    governing_org = models.CharField(
        max_length=255,
        default='SỞ GIÁO DỤC VÀ ĐÀO TẠO',
        verbose_name=_('Đơn vị chủ quản mặc định'),
        help_text=_('VD: SỞ GIÁO DỤC VÀ ĐÀO TẠO TP. HỒ CHÍ MINH hoặc BỘ GIÁO DỤC VÀ ĐÀO TẠO.'),
    )
    subordinate_org = models.CharField(
        max_length=255,
        default='ĐỀ THI CHÍNH THỨC',
        verbose_name=_('Đơn vị trực thuộc / Nhãn đề mặc định'),
        help_text=_('VD: TRƯỜNG THPT CHUYÊN NTMK hoặc ĐỀ THI CHÍNH THỨC.'),
    )
    exam_title = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề kỳ thi mặc định (dòng 1)'),
        help_text=_('Để trống nếu muốn tự động lấy theo tên kỳ thi vừa tạo.'),
    )
    exam_subtitle = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề phụ / Năm học mặc định (dòng 2)'),
        help_text=_('VD: TRUNG HỌC PHỔ THÔNG NĂM HỌC 2026 - 2027.'),
    )
    subject_name = models.CharField(
        max_length=100,
        default='TIN HỌC',
        verbose_name=_('Môn thi mặc định'),
    )
    duration_text = models.CharField(
        max_length=150,
        default='180 phút (không kể thời gian giao đề)',
        verbose_name=_('Thời gian làm bài mặc định'),
    )
    exam_date_label = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name=_('Nhãn ngày thi mặc định'),
        help_text=_('Để trống để tự động lấy theo Ngày thi của từng kỳ thi.'),
    )
    general_notes = models.TextField(
        blank=True,
        default=DEFAULT_VOI_GENERAL_NOTES,
        verbose_name=_('Lưu ý chung mặc định dưới bảng Tổng quan'),
    )
    footer_notes = models.TextField(
        blank=True,
        default=DEFAULT_VOI_FOOTER_NOTES,
        verbose_name=_('Ghi chú cuối đề mặc định'),
    )
    pdf_watermark_text = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name=_('Watermark PDF mặc định'),
        help_text=_('Để trống nếu mặc định không đóng dấu mờ.'),
    )
    include_editorial = models.BooleanField(
        default=True,
        verbose_name=_('Mặc định đóng gói kèm Đáp án & Hướng dẫn giải'),
    )
    include_reference_code = models.BooleanField(
        default=True,
        verbose_name=_('Mặc định đóng gói thư mục Code chuẩn (02_Code_Chuan)'),
    )
    sync_code_freopen = models.BooleanField(
        default=False,
        verbose_name=_('Mặc định tự động chèn freopen vào Code chuẩn C/C++'),
    )
    include_testcases = models.BooleanField(
        default=True,
        verbose_name=_('Mặc định đóng gói thư mục Bộ test chuẩn (03_Bo_Test)'),
    )
    test_folder_prefix = models.CharField(
        max_length=32,
        default='Test',
        verbose_name=_('Tiền tố thư mục từng test mặc định'),
    )
    test_index_digits = models.PositiveSmallIntegerField(
        default=3,
        verbose_name=_('Số chữ số đánh số test mặc định'),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_('Cập nhật lần cuối'))

    class Meta:
        verbose_name = _('Mẫu mặc định đầu mục đề thi')
        verbose_name_plural = _('Mẫu mặc định đầu mục đề thi')

    def __str__(self):
        return f'Mẫu mặc định đề thi ({self.governing_org} / {self.subordinate_org})'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    def to_paper_defaults(self, exam=None):
        return {
            'governing_org': self.governing_org,
            'subordinate_org': self.subordinate_org,
            'exam_title': self.exam_title or (exam.name if exam else ''),
            'exam_subtitle': self.exam_subtitle,
            'subject_name': self.subject_name,
            'duration_text': self.duration_text,
            'exam_date_label': self.exam_date_label,
            'general_notes': self.general_notes,
            'footer_notes': self.footer_notes,
            'pdf_watermark_text': self.pdf_watermark_text,
            'include_editorial': self.include_editorial,
            'include_reference_code': self.include_reference_code,
            'sync_code_freopen': self.sync_code_freopen,
            'include_testcases': self.include_testcases,
            'test_folder_prefix': self.test_folder_prefix,
            'test_index_digits': self.test_index_digits,
        }


class OfflineExamPaper(models.Model):
    BUILD_IDLE = 'IDLE'
    BUILD_RUNNING = 'RUNNING'
    BUILD_SUCCESS = 'SUCCESS'
    BUILD_FAILED = 'FAILED'
    BUILD_STATUS_CHOICES = (
        (BUILD_IDLE, _('Chưa đóng gói')),
        (BUILD_RUNNING, _('Đang đóng gói...')),
        (BUILD_SUCCESS, _('Đóng gói thành công')),
        (BUILD_FAILED, _('Đóng gói thất bại')),
    )

    exam = models.OneToOneField(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='paper',
        verbose_name=_('Kỳ thi offline'),
    )
    governing_org = models.CharField(
        max_length=255,
        default='SỞ GIÁO DỤC VÀ ĐÀO TẠO',
        verbose_name=_('Đơn vị chủ quản'),
        help_text=_('VD: BỘ GIÁO DỤC VÀ ĐÀO TẠO hoặc SỞ GIÁO DỤC VÀ ĐÀO TẠO TP. HỒ CHÍ MINH.'),
    )
    subordinate_org = models.CharField(
        max_length=255,
        default='ĐỀ THI CHÍNH THỨC',
        verbose_name=_('Đơn vị trực thuộc / Nhãn đề'),
        help_text=_('VD: TRƯỜNG THPT CHUYÊN... hoặc ĐỀ THI CHÍNH THỨC.'),
    )
    exam_title = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề kỳ thi (dòng 1)'),
        help_text=_('VD: KỲ THI CHỌN HỌC SINH GIỎI CẤP TỈNH. Để trống sẽ lấy tên kỳ thi.'),
    )
    exam_subtitle = models.CharField(
        max_length=255,
        blank=True,
        default='',
        verbose_name=_('Tiêu đề phụ / Năm học (dòng 2)'),
        help_text=_('VD: TRUNG HỌC PHỔ THÔNG NĂM HỌC 2025 - 2026.'),
    )
    subject_name = models.CharField(
        max_length=100,
        default='TIN HỌC',
        verbose_name=_('Môn thi'),
    )
    duration_text = models.CharField(
        max_length=150,
        default='180 phút (không kể thời gian giao đề)',
        verbose_name=_('Thời gian làm bài'),
    )
    exam_date_label = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name=_('Nhãn ngày thi'),
        help_text=_('VD: Ngày thi thứ nhất: 25/12/2025. Để trống tự động lấy theo Ngày thi của kỳ thi.'),
    )
    general_notes = models.TextField(
        blank=True,
        default=DEFAULT_VOI_GENERAL_NOTES,
        verbose_name=_('Lưu ý chung dưới bảng Tổng quan'),
        help_text=_('Mỗi dòng là một gạch đầu dòng (bullet) hiển thị ngay dưới bảng TỔNG QUAN ĐỀ THI.'),
    )
    footer_notes = models.TextField(
        blank=True,
        default=DEFAULT_VOI_FOOTER_NOTES,
        verbose_name=_('Ghi chú cuối đề thi'),
        help_text=_('Hiển thị bên dưới dòng "---------- HẾT ----------".'),
    )
    include_editorial = models.BooleanField(
        default=True,
        verbose_name=_('Đóng gói kèm Đáp án & Hướng dẫn giải (Word + PDF)'),
        help_text=_('Tự động tạo thêm Dap_An.docx và Dap_An.pdf từ mục Lời giải (Editorial) trên CSOJ nếu bài có lời giải.'),
    )
    include_reference_code = models.BooleanField(
        default=True,
        verbose_name=_('Đóng gói thư mục Code chuẩn (02_Code_Chuan)'),
        help_text=_('Lấy bài nộp đạt 100% điểm (ưu tiên Admin/Tác giả hoặc bài đã chọn thủ công).'),
    )
    sync_code_freopen = models.BooleanField(
        default=False,
        verbose_name=_('Tự động chèn freopen khớp file INP/OUT vào Code chuẩn C/C++'),
        help_text=_('Hữu ích khi bài gốc trên CSOJ dùng Standard I/O nhưng đề thi yêu cầu đọc/ghi file .INP/.OUT.'),
    )
    include_testcases = models.BooleanField(
        default=True,
        verbose_name=_('Đóng gói thư mục Bộ test chuẩn (03_Bo_Test)'),
        help_text=_('Chuẩn hóa cấu trúc <MA_BAI>/Test001/<INPUT|OUTPUT>, Test002... từ kho test CSOJ.'),
    )
    test_folder_prefix = models.CharField(
        max_length=32,
        default='Test',
        verbose_name=_('Tiền tố thư mục từng test'),
        help_text=_('Mặc định "Test" -> Test001, Test002...'),
    )
    test_index_digits = models.PositiveSmallIntegerField(
        default=3,
        verbose_name=_('Số chữ số đánh số test'),
        help_text=_('3 -> Test001, 2 -> Test01.'),
    )
    pdf_watermark_text = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name=_('Watermark đóng dấu mờ trên PDF'),
        help_text=_('Để trống nếu không đóng dấu. VD: DỰ THẢO - LƯU HÀNH NỘI BỘ.'),
    )

    # Package build state (files stored strictly in private dir outside MEDIA_ROOT)
    last_build_status = models.CharField(
        max_length=16,
        choices=BUILD_STATUS_CHOICES,
        default=BUILD_IDLE,
        verbose_name=_('Trạng thái đóng gói'),
    )
    last_build_task_id = models.CharField(max_length=64, blank=True, default='')
    last_build_message = models.TextField(blank=True, default='')
    last_build_at = models.DateTimeField(null=True, blank=True)
    last_build_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='built_exam_papers',
    )
    last_full_zip_name = models.CharField(max_length=255, blank=True, default='')
    last_full_zip_size = models.BigIntegerField(default=0)
    last_full_zip_encrypted = models.BooleanField(default=False)
    last_paper_zip_name = models.CharField(max_length=255, blank=True, default='')
    last_paper_zip_size = models.BigIntegerField(default=0)
    last_docx_name = models.CharField(max_length=255, blank=True, default='')
    last_pdf_name = models.CharField(max_length=255, blank=True, default='')
    last_pdf_engine = models.CharField(max_length=32, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Cấu hình đề thi & Đóng gói')
        verbose_name_plural = _('Cấu hình đề thi & Đóng gói')

    def __str__(self):
        return f'Đề thi: {self.exam.name}'

    @property
    def effective_exam_title(self):
        return (self.exam_title or self.exam.name).strip()

    @property
    def effective_date_label(self):
        if self.exam_date_label and self.exam_date_label.strip():
            return self.exam_date_label.strip()
        if self.exam.exam_date:
            return f"Ngày thi: {self.exam.exam_date.strftime('%d/%m/%Y')}"
        return ''


class OfflineExamPackageLog(models.Model):
    ACT_SAVE_PAPER = 'SAVE_PAPER'
    ACT_BUILD_START = 'BUILD_START'
    ACT_BUILD_OK = 'BUILD_OK'
    ACT_BUILD_FAIL = 'BUILD_FAIL'
    ACT_DL_FULL_ZIP = 'DOWNLOAD_FULL_ZIP'
    ACT_DL_PAPER_ZIP = 'DOWNLOAD_PAPER_ZIP'
    ACT_DL_DOCX = 'DOWNLOAD_DOCX'
    ACT_DL_PDF = 'DOWNLOAD_PDF'
    ACT_HIDE_PROBLEMS = 'HIDE_PROBLEMS'
    ACT_PURGE_FILES = 'PURGE_FILES'
    ACT_ACCESS_DENIED = 'ACCESS_DENIED'
    ACT_RUN_MOSS = 'RUN_MOSS'
    ACT_DELETE_MOSS = 'DELETE_MOSS'

    ACTION_CHOICES = (
        (ACT_SAVE_PAPER, _('Lưu cấu hình đề thi')),
        (ACT_BUILD_START, _('Bắt đầu đóng gói gói đề')),
        (ACT_BUILD_OK, _('Đóng gói thành công')),
        (ACT_BUILD_FAIL, _('Đóng gói thất bại')),
        (ACT_DL_FULL_ZIP, _('Tải Gói Hội đồng (ZIP đầy đủ)')),
        (ACT_DL_PAPER_ZIP, _('Tải Gói Phát đề (Word + PDF)')),
        (ACT_DL_DOCX, _('Tải file Đề Word (.docx)')),
        (ACT_DL_PDF, _('Tải file Đề PDF (.pdf)')),
        (ACT_HIDE_PROBLEMS, _('Ẩn hàng loạt bài thi trên CSOJ')),
        (ACT_PURGE_FILES, _('Xóa file gói đề khỏi server')),
        (ACT_ACCESS_DENIED, _('Từ chối truy cập trái phép')),
        (ACT_RUN_MOSS, _('Chạy kiểm tra đạo văn MOSS')),
        (ACT_DELETE_MOSS, _('Xóa kết quả MOSS')),
    )

    exam = models.ForeignKey(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='package_logs',
        verbose_name=_('Kỳ thi'),
    )
    action = models.CharField(max_length=24, choices=ACTION_CHOICES, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exam_package_logs',
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    detail = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        verbose_name = _('Nhật ký bảo mật gói đề')
        verbose_name_plural = _('Nhật ký bảo mật gói đề')

    def __str__(self):
        return f'[{self.action}] {self.exam.name} by {self.actor or "system"}'


class OfflineExamMossResult(models.Model):
    LANG_MAPPING = (
        ('C++', 'cc'),
        ('C', 'c'),
        ('Python', 'python'),
        ('Pascal', 'pascal'),
        ('Java', 'java'),
    )

    exam = models.ForeignKey(
        OfflineExam,
        on_delete=models.CASCADE,
        related_name='moss_results',
        verbose_name=_('Kỳ thi offline'),
    )
    exam_problem = models.ForeignKey(
        OfflineExamProblem,
        on_delete=models.CASCADE,
        related_name='moss_results',
        verbose_name=_('Bài thi'),
    )
    language_group = models.CharField(
        max_length=32,
        verbose_name=_('Nhóm ngôn ngữ'),
    )
    submission_count = models.PositiveIntegerField(
        default=0,
        verbose_name=_('Số bài nộp đã quét'),
    )
    url = models.URLField(
        max_length=500,
        blank=True,
        default='',
        verbose_name=_('Link kết quả MOSS'),
    )
    error_message = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name=_('Thông báo lỗi (nếu có)'),
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='offline_moss_runs',
        verbose_name=_('Người chạy'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Thời gian quét'),
    )

    class Meta:
        ordering = ['exam_problem__order', 'id']
        unique_together = (('exam', 'exam_problem', 'language_group'),)
        verbose_name = _('Kết quả MOSS offline')
        verbose_name_plural = _('Kết quả MOSS offline')

    def __str__(self):
        return f'{self.exam.name} | {self.exam_problem.effective_code} ({self.language_group}): {self.submission_count}'
