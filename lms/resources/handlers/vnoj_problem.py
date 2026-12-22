"""Resource handler linking an existing CSOJ/VNOJ Problem via an isolated LMS JudgeAlias."""

from django import forms
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from judge.models import Language, Problem
from lms.forms.widgets import LmsSearchableSelect
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler


class VnojProblemResourceForm(forms.Form):
    problem_code = forms.CharField(
        max_length=64,
        label='Chọn bài tập trên CSOJ (tìm theo mã hoặc tên)',
        help_text='Gõ mã hoặc tên bài tập để tìm nhanh. Hệ thống tự tạo LMS Alias độc lập (kể cả bài đang ẩn trên CSOJ).',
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
    description = 'Liên kết bài tập CSOJ qua LMS Alias độc lập: phân quyền & nộp bài ngay trong LMS mà không sửa bài gốc.'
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

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        code = ((ver.payload or {}).get('problem_code') if ver else '') or cfg.get('problem_code', '')
        return {
            'problem_code': code,
            'submission_window_mode': cfg.get('submission_window_mode', 'any_time'),
            'scoring_formula': cfg.get('scoring_formula', 'proportional'),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        from lms.services.judge_alias import can_teacher_link_problem

        problem = Problem.objects.get(code=cleaned_data['problem_code'].strip())
        if user is not None and not can_teacher_link_problem(user, problem):
            raise PermissionDenied(f'Bạn không có quyền truy cập bài tập CSOJ "{problem.code}" để tạo Alias.')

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
        from lms.models import AliasSubmission, GradeEntry
        from lms.permissions import get_profile
        from lms.services.judge_alias import (
            can_teacher_link_problem,
            ensure_judge_alias,
            get_alias_languages,
            problem_has_test_data,
            resolve_course_item_target,
        )
        from lms.services.preview import PreviewJudgeAlias, resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        staff_view = pstate['is_staff_view']
        is_virtual = pstate['is_virtual_preview']

        if is_virtual:
            _tt, problem, _ct = resolve_course_item_target(course_item)
            alias = PreviewJudgeAlias(course_item, target_type='problem', problem=problem) if problem else None
        else:
            alias = ensure_judge_alias(course_item, created_by=profile)
            if alias and not alias.is_active and not pstate['real_staff_view']:
                raise PermissionDenied('Alias bài tập này đang tạm tắt bởi giáo viên.')
            problem = alias.problem if alias else None

        grade_entry = (
            GradeEntry.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and not is_virtual and not preview_mode) else None
        )

        languages = get_alias_languages(alias, problem) if (alias and problem) else []
        all_alias_languages = list(Language.objects.filter(is_disabled=False).order_by('name')) if staff_view else []
        default_lang_key = ''
        if profile and getattr(profile, 'language', None) and any(l.key == profile.language.key for l in languages):
            default_lang_key = profile.language.key
        elif languages:
            default_lang_key = languages[0].key

        alias_subs = list(
            AliasSubmission.objects.filter(alias=alias, profile=profile)
            .select_related('submission', 'submission__language', 'problem', 'profile__user')
            .order_by('-submitted_at', '-id')[:20]
        ) if (alias and not is_virtual and not preview_mode and profile) else []
        has_pending = any(a.submission.status in ('QU', 'P', 'G') for a in alias_subs)
        can_submit = bool(alias and problem and ((alias.is_active and alias.allow_direct_submit) or staff_view or preview_mode))

        from lms.services.code_runner import extract_problem_samples
        import json as _json
        ide_samples, ide_io = extract_problem_samples(problem) if problem else ([], {'io_mode': 'stdio', 'input_file': '', 'output_file': ''})

        ctx = {
            'title': course_item.display_title,
            'nav_tab': ['lms'],
            'course_item': course_item,
            'classroom': course_item.classroom,
            'alias': alias,
            'problem': problem,
            'ide_samples_json': _json.dumps(ide_samples, ensure_ascii=False),
            'ide_io': ide_io,
            'grade_entry': grade_entry,
            'languages': languages,
            'all_alias_languages': all_alias_languages,
            'default_lang_key': default_lang_key,
            'has_test_data': problem_has_test_data(problem) if problem else False,
            'alias_subs': alias_subs,
            'has_pending': has_pending,
            'can_submit': can_submit,
            'can_link_target': bool(problem and can_teacher_link_problem(request.user, problem)),
            'handler': self,
            'ace_url': getattr(settings, 'ACE_URL', '/static/vnoj/ace/1.4.14'),
            'show_problem_col': False,
            'show_student_col': False,
            'poll_url': f'/lms/a/{alias.alias_slug}/submissions/partial/' if (alias and alias.alias_slug and not preview_mode) else '',
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/vnoj_problem.html', ctx)
