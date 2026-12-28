"""English Speaking Test / Practice handler (4 modes: Random Draw, Choose Code, Fixed, External Upload + Direct Rubric)."""

from decimal import Decimal
import json

from django import forms
from django.db.models import Q
from django.shortcuts import render

from lms.models import Attempt, GradeEntry, PeerReviewConfig, Rubric
from lms.permissions import get_profile, get_user_department_ids, is_lms_teacher
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.english_skills import parse_speaking_prompts
from lms.services.grading import effective_item_config
from lms.services.rubric_matrix import build_rubric_matrix
from lms.services.shortcodes import render_lms_shortcodes


SPEAKING_MODE_CHOICES = [
    ('random_draw', '1. Bốc thăm ngẫu nhiên & Ghi âm trực tiếp trên web (Fullscreen)'),
    ('choose_code', '2. Học sinh tự chọn Mã đề & Ghi âm trực tiếp trên web (Fullscreen)'),
    ('fixed', '3. Phát cố định 1 đề chung & Ghi âm trực tiếp trên web (Fullscreen)'),
    ('external_upload', '4. Ghi âm bên ngoài & Học sinh tự tải tệp audio nộp vào (không ghi âm trên web)'),
]


def visible_rubrics_for_user(user):
    if not user or not is_lms_teacher(user):
        return Rubric.objects.none()
    if user.is_superuser:
        return Rubric.objects.all().order_by('-id')
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return Rubric.objects.filter(q).distinct().order_by('-id')


def resolve_speaking_mode(cfg):
    """Resolve canonical speaking_mode with 100% backward compatibility for legacy draw_mode."""
    m = (cfg or {}).get('speaking_mode') or ''
    if m in ('random_draw', 'choose_code', 'fixed', 'external_upload'):
        return m
    legacy = (cfg or {}).get('draw_mode') or 'random'
    if legacy == 'fixed':
        return 'fixed'
    if legacy == 'choose_code':
        return 'choose_code'
    if legacy == 'external_upload':
        return 'external_upload'
    return 'random_draw'


def resolve_speaking_rubric(course_item=None, resource=None):
    """Resolve attached Rubric: CourseItem's PeerReviewConfig.rubric -> fallback Resource.config['rubric_id']."""
    if course_item is not None and getattr(course_item, 'pk', None):
        pcfg = PeerReviewConfig.objects.filter(course_item=course_item).select_related('rubric').first()
        if pcfg and pcfg.rubric_id:
            return pcfg.rubric
        resource = resource or course_item.resource
    if resource is not None:
        rid = (resource.config or {}).get('rubric_id')
        if rid:
            return Rubric.objects.filter(pk=rid).first()
    return None


class EnglishSpeakingResourceForm(forms.Form):
    speaking_mode = forms.ChoiceField(
        choices=SPEAKING_MODE_CHOICES,
        initial='random_draw',
        label='Hình thức tổ chức thi / nộp bài Nói',
    )
    rubric = forms.ModelChoiceField(
        queryset=Rubric.objects.none(),
        required=False,
        label='Rubric chấm điểm Nói (Ma trận 2 chiều)',
        empty_label='-- Chọn Rubric chấm Nói (hoặc bấm Tạo nhanh Rubric CT 2018) --',
    )
    prep_seconds = forms.IntegerField(
        min_value=5, max_value=600, initial=60,
        label='Thời gian chuẩn bị (giây)',
        help_text='Áp dụng cho chế độ ghi âm trực tiếp trên web.',
    )
    speak_seconds = forms.IntegerField(
        min_value=10, max_value=900, initial=120,
        label='Thời gian nói / ghi âm (giây)',
        help_text='VD: 120 giây (2 phút) ghi âm bài nói.',
    )
    warn_seconds = forms.IntegerField(
        min_value=5, max_value=60, initial=15,
        label='Cảnh báo gần hết giờ (giây cuối)',
    )
    allow_playback = forms.BooleanField(
        required=False, initial=True,
        label='Cho phép học sinh nghe lại bài ghi âm của mình (tuyệt đối chặn tải xuống)',
    )
    allow_early_start = forms.BooleanField(
        required=False, initial=True,
        label='Cho phép bắt đầu ghi âm sớm khi chuẩn bị xong',
    )
    default_max_score = forms.DecimalField(
        max_digits=6, decimal_places=2, initial=Decimal('10.00'), min_value=Decimal('1.00'),
        label='Thang điểm tối đa mặc định',
    )
    max_attempts = forms.IntegerField(
        min_value=0, max_value=50, initial=1, required=False,
        label='Số lần làm bài tối đa (0 = không giới hạn)',
        help_text='VD: 1 lần cho bài thi chính thức; 0 cho luyện tập nhiều lần.',
    )
    prompts_raw = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 10,
            'placeholder': (
                'Dán JSON từ AI HOẶC nhập nhiều phiếu đề phân tách nhau bằng dòng ---\n'
                '(Có thể gắn mã đề trong ngoặc vuông [DE01] ở đầu dòng cho chế độ Chọn mã đề)\n\n'
                '[DE01] Topic 1: Protecting the Environment\n'
                'Talk about an environmental issue in your hometown and how students can help.\n'
                '- What the problem is\n'
                '- Why it happens\n'
                '- What solutions you suggest\n'
                '---\n'
                '[DE02] Topic 2: Future Technology in Education\n'
                'Describe how AI or digital tools can help students learn English better.'
            ),
        }),
        required=True,
        label='Ngân hàng Phiếu đề nói / Mã đề (JSON từ AI hoặc phân tách bằng ---)',
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['rubric'].queryset = visible_rubrics_for_user(user) if user else Rubric.objects.all()

    def clean_prompts_raw(self):
        raw = (self.cleaned_data.get('prompts_raw') or '').strip()
        prompts = parse_speaking_prompts(raw)
        if not prompts:
            raise forms.ValidationError('Vui lòng nhập ít nhất 1 phiếu đề nói hợp lệ (JSON hoặc văn bản phân tách bằng ---).')
        return raw


@register_handler
class EnglishSpeakingHandler(BaseResourceHandler):
    code = 'english_speaking'
    label = 'Bài thi / Luyện Nói (Tiếng Anh)'
    description = 'Thi Nói linh hoạt: Bốc thăm / Chọn mã đề / Ghi âm trực tiếp (Gain & Khử nhiễu, Fullscreen, Outline) hoặc Nộp file ghi âm ngoài + Chấm Rubric.'
    category = 'assessment'
    icon = 'fa-microphone'
    color = '#e11d48'

    supports_timer = False
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return EnglishSpeakingResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        prompts = ((ver.payload or {}).get('prompts') or []) if ver else []
        prompts_raw = json.dumps({'prompts': prompts}, ensure_ascii=False, indent=2) if prompts else ''
        return {
            'speaking_mode': resolve_speaking_mode(cfg),
            'rubric': cfg.get('rubric_id') or None,
            'prep_seconds': int(cfg.get('prep_seconds', 60)),
            'speak_seconds': int(cfg.get('speak_seconds', 120)),
            'warn_seconds': int(cfg.get('warn_seconds', 15)),
            'allow_playback': bool(cfg.get('allow_playback', True)),
            'allow_early_start': bool(cfg.get('allow_early_start', True)),
            'default_max_score': Decimal(str(cfg.get('default_max_score', '10.00'))),
            'max_attempts': int(cfg.get('max_attempts', 0)),
            'prompts_raw': prompts_raw,
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        prompts = parse_speaking_prompts(cleaned_data.get('prompts_raw') or '')
        speaking_mode = cleaned_data.get('speaking_mode') or resolve_speaking_mode(cleaned_data)
        rubric = cleaned_data.get('rubric')
        rubric_id = rubric.id if rubric else cleaned_data.get('rubric_id')

        cfg = dict(resource.config or {})
        cfg.update({
            'speaking_mode': speaking_mode,
            'draw_mode': 'fixed' if speaking_mode == 'fixed' else ('random' if speaking_mode == 'random_draw' else speaking_mode),
            'rubric_id': int(rubric_id) if rubric_id else None,
            'prep_seconds': int(cleaned_data.get('prep_seconds') or 60),
            'speak_seconds': int(cleaned_data.get('speak_seconds') or 120),
            'warn_seconds': int(cleaned_data.get('warn_seconds') or 15),
            'allow_playback': bool(cleaned_data.get('allow_playback', True)),
            'allow_early_start': bool(cleaned_data.get('allow_early_start', True)),
            'default_max_score': str(cleaned_data.get('default_max_score') or '10.00'),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
            'require_fullscreen': speaking_mode != 'external_upload',
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={
                'prompts': prompts,
                'prompts_raw': cleaned_data.get('prompts_raw') or '',
                'prompt_count': len(prompts),
            },
            config_snapshot=cfg,
            changelog=f'Cập nhật bài thi Nói Tiếng Anh ({len(prompts)} phiếu · chế độ {speaking_mode})',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        staff_view = pstate['is_staff_view']
        is_real_item = bool(getattr(course_item, 'pk', None))
        version = course_item.effective_version
        cfg = effective_item_config(course_item)
        speaking_mode = resolve_speaking_mode(cfg)
        payload = (version.payload or {}) if version else {}
        prompts = payload.get('prompts') or []

        # Normalized exam codes (never reveal prompt body before choosing in choose_code mode!)
        available_codes = [
            {
                'id': p.get('id') or f'p{i}',
                'code': p.get('code') or f'DE{i:02d}',
            }
            for i, p in enumerate(prompts, start=1)
        ]

        from lms.services.group_tasks import (
            get_group_audit_summary,
            get_group_task_student_context,
            is_group_task,
        )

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

        in_progress_attempt = None
        submitted_attempts = []
        grade_entry = None
        if profile and is_real_item and not preview_mode and not staff_view:
            in_progress_attempt = (
                Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
                .order_by('-id')
                .first()
            )
            if group_mode and task_grp:
                submitted_attempts = [a for a in (group_ctx.get('group_attempts') or []) if a.status != 'in_progress']
            else:
                submitted_attempts = list(
                    Attempt.objects.filter(course_item=course_item, profile=profile)
                    .exclude(status='in_progress')
                    .order_by('-attempt_number', '-id')
                )
            grade_entry = GradeEntry.objects.filter(course_item=course_item, profile=profile).first()

        all_submissions = []
        if staff_view and is_real_item:
            all_submissions = list(
                Attempt.objects.filter(course_item=course_item)
                .exclude(status='in_progress')
                .select_related('profile__user', 'task_group')
                .order_by('-submitted_at', '-id')
            )

        rubric = resolve_speaking_rubric(course_item=course_item if is_real_item else None, resource=course_item.resource)
        rubric_matrix = build_rubric_matrix(rubric) if rubric else None
        available_rubrics = list(visible_rubrics_for_user(request.user)[:50]) if staff_view else []
        max_attempts = int(cfg.get('max_attempts') or 0)
        attempts_used = len(submitted_attempts)
        group_can_submit = group_ctx.get('group_can_submit', True) if (group_mode and not preview_mode and not staff_view) else True
        can_start_new = bool(preview_mode or in_progress_attempt or (group_can_submit and (max_attempts == 0 or attempts_used < max_attempts)))

        from lms.services.english_skills import enrich_speaking_prompt_html

        speaking_client_cfg = {
            'item_id': course_item.id if is_real_item else 0,
            'preview_mode': preview_mode,
            'speaking_mode': speaking_mode,
            'prep_seconds': int(cfg.get('prep_seconds', 60)),
            'speak_seconds': int(cfg.get('speak_seconds', 120)),
            'warn_seconds': int(cfg.get('warn_seconds', 15)),
            'allow_playback': bool(cfg.get('allow_playback', True)),
            'allow_early_start': bool(cfg.get('allow_early_start', True)),
            'prompt_count': len(prompts),
            'available_codes': available_codes,
            'preview_prompts': [enrich_speaking_prompt_html(p) for p in prompts] if preview_mode else [],
            'existing_attempt': (
                {
                    'id': in_progress_attempt.id,
                    'drawn_prompt': enrich_speaking_prompt_html((in_progress_attempt.attempt_snapshot or {}).get('drawn_prompt')),
                    'outline_text': (in_progress_attempt.answers or {}).get('outline_text', ''),
                    'has_audio': bool((in_progress_attempt.answers or {}).get('audio_path')),
                    'duration_sec': int((in_progress_attempt.answers or {}).get('duration_sec') or 0),
                }
                if in_progress_attempt else None
            ),
        }

        item_rubric_impact = None
        if staff_view and is_real_item:
            from lms.services.rubric_integrity import get_course_item_rubric_impact
            item_rubric_impact = get_course_item_rubric_impact(course_item)

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'item_config': cfg,
            'speaking_mode': speaking_mode,
            'prompts': prompts,
            'available_codes': available_codes,
            'rubric': rubric,
            'rubric_matrix': rubric_matrix,
            'available_rubrics': available_rubrics,
            'item_rubric_impact': item_rubric_impact,
            'submitted_attempts': submitted_attempts,
            'max_attempts': max_attempts,
            'attempts_used': attempts_used,
            'can_start_new': can_start_new,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'speaking_cfg_json': json.dumps(speaking_client_cfg, ensure_ascii=False),
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
            'disable_shell_timer': True,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/english_speaking.html', ctx)
