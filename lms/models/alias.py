"""LMS Judge Alias models: decouple classroom permissions, schedules & grading from core CSOJ Problem/Contest."""

import secrets

from django.db import models
from django.utils.text import slugify

from lms.models.assessment import Attempt
from lms.models.course import CourseItem


def generate_alias_slug(prefix='lms'):
    token = secrets.token_hex(4)
    clean_prefix = slugify(prefix)[:45] or 'lms'
    return f'{clean_prefix}-{token}'


class JudgeAlias(models.Model):
    """Independent LMS access & scheduling gateway pointing to an untouched judge.Problem or judge.Contest."""

    TARGET_TYPE_CHOICES = [
        ('problem', 'Bài tập CSOJ (Problem)'),
        ('contest', 'Kỳ thi CSOJ (Contest)'),
    ]

    TESTCASE_VISIBILITY_CHOICES = [
        ('none', 'Chỉ hiện kết quả tổng (AC/WA/Điểm)'),
        ('verdict_only', 'Hiện kết quả từng test (ẩn input/output)'),
        ('full', 'Hiện chi tiết phản hồi test'),
    ]

    CONTEST_SCORING_CHOICES = [
        ('ioi', 'IOI (Tổng điểm cao nhất từng bài)'),
        ('icpc', 'ICPC (Số bài AC + phạt thời gian)'),
    ]

    course_item = models.OneToOneField(
        CourseItem,
        on_delete=models.CASCADE,
        related_name='judge_alias',
        verbose_name='Bài giao trong khóa học',
    )
    alias_slug = models.SlugField(max_length=80, unique=True, verbose_name='Mã Alias LMS')
    target_type = models.CharField(max_length=16, choices=TARGET_TYPE_CHOICES, db_index=True)

    # Read-only references to untouched core judge objects
    problem = models.ForeignKey(
        'judge.Problem',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='lms_aliases',
    )
    contest = models.ForeignKey(
        'judge.Contest',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='lms_aliases',
    )

    # Independent LMS-side permission & assessment controls (never mutate CSOJ core!)
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='Bật truy cập qua Alias')
    allow_direct_submit = models.BooleanField(default=True, verbose_name='Cho phép nộp code trực tiếp trong LMS')
    show_testcase_details = models.CharField(
        max_length=16,
        choices=TESTCASE_VISIBILITY_CHOICES,
        default='verdict_only',
        verbose_name='Mức hiển thị chi tiết test',
    )
    show_scoreboard = models.BooleanField(default=True, verbose_name='Hiện bảng xếp hạng riêng của lớp (Contest)')
    contest_scoring_mode = models.CharField(
        max_length=16,
        choices=CONTEST_SCORING_CHOICES,
        default='ioi',
        verbose_name='Cách tính điểm Contest Alias',
    )
    max_submissions_per_problem = models.PositiveIntegerField(
        default=0,
        verbose_name='Số lần nộp tối đa / bài (0 = không giới hạn)',
    )
    allowed_language_keys = models.JSONField(
        default=list,
        blank=True,
        verbose_name='Giới hạn ngôn ngữ riêng của lớp (để trống = theo bài gốc)',
    )

    created_by = models.ForeignKey(
        'judge.Profile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Alias bài/kỳ thi CSOJ'
        verbose_name_plural = 'Alias bài/kỳ thi CSOJ'

    def save(self, *args, **kwargs):
        if not self.alias_slug:
            cls = self.course_item.classroom if self.course_item_id else None
            prefix = f'{cls.code}-{"p" if self.target_type == "problem" else "c"}' if cls else f'lms-{self.target_type[:1]}'
            cand = generate_alias_slug(prefix)
            while JudgeAlias.objects.filter(alias_slug=cand).exclude(pk=self.pk).exists():
                cand = generate_alias_slug(prefix)
            self.alias_slug = cand
        super().save(*args, **kwargs)

    def __str__(self):
        target = self.problem.code if self.problem_id else (self.contest.key if self.contest_id else '?')
        return f'Alias({self.alias_slug}) -> {self.target_type}:{target}'


class AliasSubmission(models.Model):
    """Links a real judge.Submission to a specific LMS JudgeAlias & Attempt without mutating judge.Contest."""

    alias = models.ForeignKey(
        JudgeAlias,
        on_delete=models.CASCADE,
        related_name='alias_submissions',
    )
    attempt = models.ForeignKey(
        Attempt,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='alias_submissions',
    )
    profile = models.ForeignKey(
        'judge.Profile',
        on_delete=models.CASCADE,
        related_name='lms_alias_submissions',
    )
    problem = models.ForeignKey(
        'judge.Problem',
        on_delete=models.CASCADE,
        related_name='lms_alias_submissions',
    )
    submission = models.OneToOneField(
        'judge.Submission',
        on_delete=models.CASCADE,
        related_name='lms_alias_link',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    is_late = models.BooleanField(default=False)

    class Meta:
        ordering = ['-submitted_at', '-id']
        indexes = [
            models.Index(fields=['alias', 'profile', 'problem']),
            models.Index(fields=['alias', 'submitted_at']),
        ]
        verbose_name = 'Bài nộp qua LMS Alias'
        verbose_name_plural = 'Bài nộp qua LMS Alias'

    def __str__(self):
        return f'{self.alias.alias_slug} :: {self.profile} -> Sub#{self.submission_id}'
