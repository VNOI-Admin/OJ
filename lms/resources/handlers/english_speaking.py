"""English Speaking Test / Practice handler (Mic Check, Fullscreen, Topic Draw, Countdown & Recording)."""

from decimal import Decimal
import json

from django import forms
from django.shortcuts import render

from lms.models import Attempt, GradeEntry, PeerReviewConfig
from lms.permissions import get_profile
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.english_skills import parse_speaking_prompts
from lms.services.grading import effective_item_config
from lms.services.rubric_matrix import build_rubric_matrix
from lms.services.shortcodes import render_lms_shortcodes


class EnglishSpeakingResourceForm(forms.Form):
    prep_seconds = forms.IntegerField(
        min_value=5, max_value=600, initial=60,
        label='Thời gian chuẩn bị (giây)',
        help_text='VD: 60 giây chuẩn bị dàn ý sau khi bốc thăm đề.',
    )
    speak_seconds = forms.IntegerField(
        min_value=10, max_value=900, initial=120,
        label='Thời gian nói / ghi âm (giây)',
        help_text='VD: 120 giây (2 phút) ghi âm bài nói.',
    )
    warn_seconds = forms.IntegerField(
        min_value=5, max_value=60, initial=15,
        label='Cảnh báo gần hết giờ (giây cuối)',
        help_text='Đồng hồ đổi sang màu đỏ & chớp nháy trong N giây cuối.',
    )
    draw_mode = forms.ChoiceField(
        choices=[
            ('random', 'Bốc thăm ngẫu nhiên 1 phiếu từ ngân hàng (khóa cứng theo HS chống F5 bốc lại)'),
            ('fixed', 'Phát cố định phiếu đầu tiên cho cả lớp'),
        ],
        initial='random',
        label='Chế độ phát đề nói',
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
    prompts_raw = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 10,
            'placeholder': (
                'Dán JSON từ AI HOẶC nhập nhiều phiếu đề phân tách nhau bằng dòng ---\n\n'
                'Topic 1: Protecting the Environment\n'
                'Talk about an environmental issue in your hometown and how students can help.\n'
                '- What the problem is\n'
                '- Why it happens\n'
                '- What solutions you suggest\n'
                '---\n'
                'Topic 2: Future Technology in Education\n'
                'Describe how AI or digital tools can help students learn English better.'
            ),
        }),
        required=True,
        label='Ngân hàng Phiếu đề bốc thăm (JSON từ AI hoặc phân tách bằng ---)',
    )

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
    description = 'Phòng thi Speaking toàn màn hình: Kiểm tra mic, ghi âm thử, bốc thăm đề, đếm ngược cỡ lớn đổi màu & ghi âm (chặn tải file).'
    category = 'assessment'
    icon = 'fa-microphone'
    color = '#e11d48'

    supports_timer = False  # Uses dedicated prep_seconds + speak_seconds timers
    supports_anti_cheat = True
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return EnglishSpeakingResourceForm

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        prompts = parse_speaking_prompts(cleaned_data.get('prompts_raw') or '')
        cfg = dict(resource.config or {})
        cfg.update({
            'prep_seconds': int(cleaned_data.get('prep_seconds') or 60),
            'speak_seconds': int(cleaned_data.get('speak_seconds') or 120),
            'warn_seconds': int(cleaned_data.get('warn_seconds') or 15),
            'draw_mode': cleaned_data.get('draw_mode') or 'random',
            'allow_playback': bool(cleaned_data.get('allow_playback', True)),
            'allow_early_start': bool(cleaned_data.get('allow_early_start', True)),
            'default_max_score': str(cleaned_data.get('default_max_score') or '10.00'),
            'require_fullscreen': True,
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
            changelog=f'Cập nhật bài thi Nói Tiếng Anh ({len(prompts)} phiếu bốc thăm)',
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
        payload = (version.payload or {}) if version else {}
        prompts = payload.get('prompts') or []

        in_progress_attempt = None
        submitted_attempts = []
        grade_entry = None
        if profile and is_real_item and not preview_mode and not staff_view:
            in_progress_attempt = (
                Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
                .order_by('-id')
                .first()
            )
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
                .select_related('profile__user')
                .order_by('-submitted_at', '-id')
            )

        peer_cfg = (
            PeerReviewConfig.objects.filter(course_item=course_item).select_related('rubric').first()
            if is_real_item else None
        )
        rubric_matrix = build_rubric_matrix(peer_cfg.rubric) if (peer_cfg and peer_cfg.rubric_id) else None

        speaking_client_cfg = {
            'item_id': course_item.id if is_real_item else 0,
            'preview_mode': preview_mode,
            'prep_seconds': int(cfg.get('prep_seconds', 60)),
            'speak_seconds': int(cfg.get('speak_seconds', 120)),
            'warn_seconds': int(cfg.get('warn_seconds', 15)),
            'draw_mode': cfg.get('draw_mode', 'random'),
            'allow_playback': bool(cfg.get('allow_playback', True)),
            'allow_early_start': bool(cfg.get('allow_early_start', True)),
            'prompt_count': len(prompts),
            'preview_prompts': prompts if preview_mode else [],
            'existing_attempt': (
                {
                    'id': in_progress_attempt.id,
                    'drawn_prompt': (in_progress_attempt.attempt_snapshot or {}).get('drawn_prompt'),
                    'outline_text': (in_progress_attempt.answers or {}).get('outline_text', ''),
                    'has_audio': bool((in_progress_attempt.answers or {}).get('audio_path')),
                    'duration_sec': int((in_progress_attempt.answers or {}).get('duration_sec') or 0),
                }
                if in_progress_attempt else None
            ),
        }

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'item_config': cfg,
            'prompts': prompts,
            'rubric_matrix': rubric_matrix,
            'submitted_attempts': submitted_attempts,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'speaking_cfg_json': json.dumps(speaking_client_cfg, ensure_ascii=False),
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
            # Speaking has its own Fullscreen + dedicated countdown UI
            'disable_shell_timer': True,
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/english_speaking.html', ctx)
