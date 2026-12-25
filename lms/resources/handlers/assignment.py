"""Free-form Assignment / Project handler (file, text/code, or link submission + manual/Rubric grading)."""

from django import forms
from django.shortcuts import render

from lms.forms.widgets import LmsMarkdownWidget
from lms.models import Attempt, GradeEntry
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes


class AssignmentResourceForm(forms.Form):
    prompt_body = forms.CharField(
        widget=LmsMarkdownWidget(rows=6, placeholder='Nhập yêu cầu đề bài / dự án (hỗ trợ Markdown, LaTeX, bảng, ảnh, [[res:ID]])...'),
        required=False,
        label='Yêu cầu đề bài / Dự án',
        help_text='Hỗ trợ đầy đủ Markdown, công thức toán LaTeX ($...$), ảnh và shortcode [[res:ID]], [[problem:CODE]].',
    )
    allow_file_upload = forms.BooleanField(required=False, initial=True, label='Cho phép nộp tệp đính kèm')
    allow_text_answer = forms.BooleanField(required=False, initial=True, label='Cho phép nhập văn bản / mã nguồn')
    allow_link_url = forms.BooleanField(required=False, initial=True, label='Cho phép nộp liên kết (GitHub/Drive...)')
    enable_web_studio = forms.BooleanField(
        required=False,
        initial=False,
        label='Bật mặc định Web Studio (HTML + CSS ngoài + Xem trước trực tiếp)',
        help_text='Phù hợp cho bài tập Thiết kế Web (Tin học 12): mở sẵn trình soạn thảo nhiều tệp index.html, style.css, script.js kèm khung xem trước & toàn màn hình.',
    )
    max_attempts = forms.IntegerField(
        min_value=0, max_value=50, initial=0, required=False,
        label='Số lần nộp bài tối đa (0 = không giới hạn)',
    )


@register_handler
class AssignmentHandler(BaseResourceHandler):
    code = 'assignment'
    label = 'Bài tập nộp tệp / Dự án'
    description = 'Giao bài tập tự do, thực hành hoặc dự án (nộp file, văn bản hoặc liên kết), chấm tay hoặc theo Rubric & Đánh giá chéo.'
    category = 'assessment'
    icon = 'fa-upload'
    color = '#2563eb'

    supports_timer = False
    supports_attempts = True
    supports_anti_cheat = False
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return AssignmentResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        return {
            'prompt_body': ((ver.payload or {}).get('prompt_body') or '') if ver else '',
            'allow_file_upload': bool(cfg.get('allow_file_upload', True)),
            'allow_text_answer': bool(cfg.get('allow_text_answer', True)),
            'allow_link_url': bool(cfg.get('allow_link_url', True)),
            'enable_web_studio': bool(cfg.get('enable_web_studio', False)),
            'max_attempts': int(cfg.get('max_attempts', 0)),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        cfg = dict(resource.config or {})
        cfg.update({
            'allow_file_upload': bool(cleaned_data.get('allow_file_upload', True)),
            'allow_text_answer': bool(cleaned_data.get('allow_text_answer', True)),
            'allow_link_url': bool(cleaned_data.get('allow_link_url', True)),
            'enable_web_studio': bool(cleaned_data.get('enable_web_studio', False)),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={'prompt_body': cleaned_data.get('prompt_body', '')},
            config_snapshot=cfg,
            changelog='Cập nhật yêu cầu bài tập nộp tệp / dự án',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.services.group_tasks import (
            get_group_audit_summary,
            get_group_task_student_context,
            is_group_task,
        )
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        staff_view = pstate['is_staff_view']
        is_real_item = bool(getattr(course_item, 'pk', None))
        version = course_item.effective_version
        cfg = effective_item_config(course_item)

        group_mode = bool(is_real_item and is_group_task(course_item))
        group_ctx = (
            get_group_task_student_context(course_item, profile)
            if (group_mode and not preview_mode and not staff_view)
            else {'is_group_task': group_mode}
        )
        group_audit_summary = (
            get_group_audit_summary(course_item)
            if (group_mode and staff_view and is_real_item) else None
        )
        task_grp = group_ctx.get('task_group')

        prompt_body = (version.payload or {}).get('prompt_body', '') if version else ''
        if group_mode and task_grp and not preview_mode and not staff_view:
            my_attempts = list(group_ctx.get('group_attempts') or [])
        else:
            my_attempts = (
                list(Attempt.objects.filter(course_item=course_item, profile=profile).order_by('-attempt_number'))
                if (profile and is_real_item and not preview_mode) else []
            )
        grade_entry = (
            GradeEntry.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and is_real_item and not preview_mode) else None
        )

        all_submissions = []
        if staff_view and is_real_item:
            all_submissions = list(
                Attempt.objects.filter(course_item=course_item)
                .select_related('profile__user', 'task_group')
                .order_by('-submitted_at', '-id')
            )

        from lms.models import PeerReviewAssignment, PeerReviewConfig
        from lms.services.rubric_matrix import build_rubric_matrix

        peer_cfg = (
            PeerReviewConfig.objects.filter(course_item=course_item).select_related('rubric').first()
            if is_real_item else None
        )
        rubric_matrix = build_rubric_matrix(peer_cfg.rubric) if (peer_cfg and peer_cfg.rubric_id) else None

        peer_feedbacks = []
        my_peer_assignments = []
        if is_real_item and not preview_mode:
            if my_attempts:
                peer_feedbacks = list(
                    PeerReviewAssignment.objects.filter(
                        submission_attempt__in=my_attempts, status='completed',
                    ).prefetch_related('criterion_scores__criterion').order_by('-completed_at')
                )
            if profile:
                my_peer_assignments = list(
                    PeerReviewAssignment.objects.filter(
                        course_item=course_item, reviewer=profile,
                    ).order_by('status', 'anonymous_label', 'id')
                )

        max_attempts = int(cfg.get('max_attempts') or 0)
        attempts_used = len(my_attempts)
        group_can_submit = group_ctx.get('group_can_submit', True) if (group_mode and not preview_mode and not staff_view) else True
        can_submit_new = bool(preview_mode or (group_can_submit and (max_attempts == 0 or attempts_used < max_attempts)))

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'prompt_html': render_lms_shortcodes(prompt_body, request.user, course_item.classroom),
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'item_config': cfg,
            'my_attempts': my_attempts,
            'max_attempts': max_attempts,
            'attempts_used': attempts_used,
            'can_submit_new': can_submit_new,
            'latest_attempt': my_attempts[0] if my_attempts else None,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'rubric_matrix': rubric_matrix,
            'peer_feedbacks': peer_feedbacks,
            'my_peer_assignments': my_peer_assignments,
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/assignment.html', ctx)
