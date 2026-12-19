"""Resource handler linking an existing CSOJ/VNOJ Problem."""

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.shortcuts import render

from judge.models import Problem, Submission
from lms.forms.widgets import LmsSearchableSelect
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler


class VnojProblemResourceForm(forms.Form):
    problem_code = forms.CharField(
        max_length=64,
        label='Chọn bài tập trên CSOJ (tìm theo mã hoặc tên)',
        help_text='Gõ mã hoặc tên bài tập để tìm nhanh từ kho bài CSOJ.',
        widget=LmsSearchableSelect(
            placeholder='-- Gõ mã hoặc tên bài CSOJ để tìm... --',
            remote_url='/lms/api/lookup/problems/',
        ),
    )
    submission_window_mode = forms.ChoiceField(
        choices=[
            ('any_time', 'Tính mọi bài nộp (kể cả AC trước khi mở lớp)'),
            ('before_due', 'Chỉ tính bài nộp trước hạn nộp (due_at)'),
            ('within_window', 'Chỉ tính bài nộp trong khung [open_at, due_at]'),
        ],
        initial='any_time',
        label='Phạm vi thời gian tính bài nộp',
    )
    scoring_formula = forms.ChoiceField(
        choices=[
            ('proportional', 'Quy đổi tỷ lệ theo điểm bài tập VNOJ'),
            ('binary_ac', 'Chỉ tính điểm tối đa khi đạt AC (100%)'),
        ],
        initial='proportional',
        label='Cách quy đổi điểm',
    )

    def clean_problem_code(self):
        code = self.cleaned_data['problem_code'].strip()
        problem = Problem.objects.filter(code=code).first()
        if not problem:
            raise forms.ValidationError(f'Không tìm thấy bài tập có mã "{code}" trên CSOJ.')
        self.cleaned_problem = problem
        return code


@register_handler
class VnojProblemHandler(BaseResourceHandler):
    code = 'vnoj_problem'
    label = 'Bài tập lập trình CSOJ (Problem)'
    description = 'Liên kết một bài tập chấm tự động trên CSOJ và đồng bộ điểm Submission.'
    category = 'oj'
    icon = 'fa-code'
    color = '#059669'

    supports_timer = False
    supports_anti_cheat = False
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return VnojProblemResourceForm

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        problem = Problem.objects.get(code=cleaned_data['problem_code'].strip())
        ct = ContentType.objects.get_for_model(Problem)
        resource.content_type = ct
        resource.object_id = problem.id
        cfg = dict(resource.config or {})
        cfg.update({
            'problem_code': problem.code,
            'submission_window_mode': cleaned_data.get('submission_window_mode', 'any_time'),
            'scoring_formula': cleaned_data.get('scoring_formula', 'proportional'),
        })
        resource.config = cfg
        resource.save(update_fields=['content_type', 'object_id', 'config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={'problem_id': problem.id, 'problem_code': problem.code, 'problem_name': problem.name},
            config_snapshot=cfg,
            changelog=f'Liên kết Problem CSOJ: {problem.code}',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.models import GradeEntry
        from lms.permissions import get_profile, is_class_staff

        version = course_item.effective_version
        problem_code = (version.payload or {}).get('problem_code') if version else None
        if not problem_code:
            problem_code = (course_item.resource.config or {}).get('problem_code')
        problem = Problem.objects.filter(code=problem_code).first() if problem_code else None
        profile = get_profile(request.user)
        grade_entry = GradeEntry.objects.filter(course_item=course_item, profile=profile).first() if profile else None
        recent_subs = (
            Submission.objects.filter(problem=problem, user=profile).order_by('-date')[:10]
            if (problem and profile) else []
        )
        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'problem': problem,
            'grade_entry': grade_entry,
            'recent_subs': recent_subs,
            'is_staff_view': is_class_staff(request.user, course_item.classroom),
            'handler': self,
        }
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/vnoj_problem.html', ctx)
