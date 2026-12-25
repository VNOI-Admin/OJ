"""English Multi-Part Listening Test / Practice handler (Audio tracks, Play limits, AI Prompt -> JSON & Auto-Grading)."""

from decimal import Decimal
import json
import os

from django import forms
from django.shortcuts import render
from django.urls import reverse

from lms.models import Attempt, GradeEntry
from lms.permissions import get_profile
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.english_skills import (
    LISTENING_SCHEMA_VERSION,
    normalize_listening_parts,
    sanitize_listening_parts_for_student,
)
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import (
    AUDIO_ALLOWED_EXTS,
    MAX_AUDIO_UPLOAD_BYTES,
    save_uploaded_private_file,
)


class EnglishListeningResourceForm(forms.Form):
    default_max_score = forms.DecimalField(
        max_digits=6, decimal_places=2, initial=Decimal('10.00'), min_value=Decimal('1.00'),
        label='Thang điểm tối đa mặc định',
    )
    suggested_minutes = forms.IntegerField(
        min_value=0, max_value=180, initial=20,
        label='Thời gian làm bài (phút, 0 = không giới hạn)',
    )
    default_max_plays = forms.IntegerField(
        min_value=0, max_value=20, initial=2,
        label='Số lượt nghe tối đa mặc định mỗi Part (0 = không giới hạn)',
    )
    max_attempts = forms.IntegerField(
        min_value=0, max_value=50, initial=1, required=False,
        label='Số lần làm bài tối đa (0 = không giới hạn)',
    )
    default_allow_seek = forms.BooleanField(
        required=False, initial=False,
        label='Cho phép tua thanh thời gian âm thanh (tắt khi thi thật, bật khi luyện tập)',
    )
    show_transcript_after = forms.BooleanField(
        required=False, initial=True,
        label='Hiển thị lời thoại (Transcript) sau khi học sinh nộp bài',
    )
    show_answers_after = forms.BooleanField(
        required=False, initial=True,
        label='Hiển thị đáp án & giải thích ngay sau khi nộp bài',
    )
    master_audio_file = forms.FileField(
        required=False,
        label='File nghe tổng (tùy chọn — dùng chung cho các Part không tải file riêng)',
        help_text='Hỗ trợ .mp3, .wav, .ogg, .m4a (tối đa 25MB). Bạn cũng có thể upload file nghe riêng cho từng Part bên dưới.',
    )
    parts_json = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 10}),
        required=True,
        label='Cấu trúc các Part & Câu hỏi (JSON chuẩn csoj_listening_v1)',
    )

    def clean_parts_json(self):
        raw = (self.cleaned_data.get('parts_json') or '').strip()
        try:
            parts = normalize_listening_parts(raw)
        except ValueError as exc:
            raise forms.ValidationError(str(exc))
        if not parts:
            raise forms.ValidationError('Đề nghe phải có ít nhất 1 Part và câu hỏi hợp lệ.')
        total_q = sum(len(p.get('questions') or []) for p in parts)
        if total_q == 0:
            raise forms.ValidationError('Mỗi đề nghe cần có ít nhất 1 câu hỏi.')
        return raw


@register_handler
class EnglishListeningHandler(BaseResourceHandler):
    code = 'english_listening'
    label = 'Bài thi / Luyện Nghe nhiều Part (Tiếng Anh)'
    description = 'Upload file nghe theo từng Part (MP3/WAV/M4A), giới hạn lượt nghe, hỗ trợ Prompt AI nhập nhanh câu hỏi (MCQ/TF/Điền từ) & chấm tự động.'
    category = 'assessment'
    icon = 'fa-headphones'
    color = '#0284c7'

    supports_timer = True
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return EnglishListeningResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        parts = ((ver.payload or {}).get('parts') or []) if ver else []
        parts_json = (
            json.dumps({'schema_version': LISTENING_SCHEMA_VERSION, 'parts': parts}, ensure_ascii=False, indent=2)
            if parts else ''
        )
        return {
            'default_max_score': Decimal(str(cfg.get('default_max_score', '10.00'))),
            'suggested_minutes': int(cfg.get('suggested_minutes', 20)),
            'default_max_plays': int(cfg.get('default_max_plays', 2)),
            'max_attempts': int(cfg.get('max_attempts', 0)),
            'default_allow_seek': bool(cfg.get('default_allow_seek', False)),
            'show_transcript_after': bool(cfg.get('show_transcript_after', True)),
            'show_answers_after': bool(cfg.get('show_answers_after', True)),
            'parts_json': parts_json,
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        files = uploaded_files or {}
        default_max_plays = int(cleaned_data.get('default_max_plays') or 0)
        default_allow_seek = bool(cleaned_data.get('default_allow_seek', False))

        parts = normalize_listening_parts(
            cleaned_data.get('parts_json') or '[]',
            default_max_plays=default_max_plays,
            default_allow_seek=default_allow_seek,
        )

        # Preserve existing audio paths if editing/republishing without re-uploading every file
        prev_audio_map = {}
        if resource.current_version and isinstance(resource.current_version.payload, dict):
            for pp in (resource.current_version.payload.get('parts') or []):
                if pp.get('id') and pp.get('audio_path'):
                    prev_audio_map[pp['id']] = (pp['audio_path'], pp.get('audio_filename', ''))

        subdir = os.path.join('listening', f'res_{resource.id}')
        master_rel = ''
        master_name = ''
        master_upload = files.get('master_audio_file')
        if master_upload:
            master_rel, master_name = save_uploaded_private_file(
                master_upload, subdir=subdir,
                allowed_exts=AUDIO_ALLOWED_EXTS, max_bytes=MAX_AUDIO_UPLOAD_BYTES,
            )

        for idx, part in enumerate(parts):
            pid = part['id']
            # Accept either part_audio_<part_id> or part_audio_idx_<idx>
            part_upload = files.get(f'part_audio_{pid}') or files.get(f'part_audio_idx_{idx}')
            if part_upload:
                rel, orig = save_uploaded_private_file(
                    part_upload, subdir=subdir,
                    allowed_exts=AUDIO_ALLOWED_EXTS, max_bytes=MAX_AUDIO_UPLOAD_BYTES,
                )
                part['audio_path'] = rel
                part['audio_filename'] = orig
            elif not part.get('audio_path'):
                if pid in prev_audio_map:
                    part['audio_path'], part['audio_filename'] = prev_audio_map[pid]
                elif master_rel:
                    part['audio_path'] = master_rel
                    part['audio_filename'] = master_name

        cfg = dict(resource.config or {})
        cfg.update({
            'default_max_score': str(cleaned_data.get('default_max_score') or '10.00'),
            'suggested_minutes': int(cleaned_data.get('suggested_minutes') or 0),
            'default_max_plays': default_max_plays,
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
            'default_allow_seek': default_allow_seek,
            'show_transcript_after': bool(cleaned_data.get('show_transcript_after', True)),
            'show_answers_after': bool(cleaned_data.get('show_answers_after', True)),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        total_q = sum(len(p.get('questions') or []) for p in parts)
        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={
                'schema_version': LISTENING_SCHEMA_VERSION,
                'parts': parts,
                'part_count': len(parts),
                'question_count': total_q,
                'master_audio_path': master_rel,
            },
            config_snapshot=cfg,
            changelog=f'Cập nhật đề Nghe Tiếng Anh ({len(parts)} Part · {total_q} câu hỏi)',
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
        payload = (version.payload or {}) if version else {}
        parts = payload.get('parts') or []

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

        def _audio_url(part_id):
            if is_real_item:
                return reverse('lms:secure_listening_audio', args=[course_item.id, part_id])
            return reverse('lms:preview_listening_audio', args=[course_item.resource_id, part_id])

        safe_parts = sanitize_listening_parts_for_student(parts, audio_url_builder=_audio_url)

        past_attempts = []
        active_attempt = None
        grade_entry = None
        if profile and is_real_item and not preview_mode and not staff_view:
            active_attempt = (
                Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
                .order_by('-id')
                .first()
            )
            if group_mode and task_grp:
                past_attempts = [a for a in (group_ctx.get('group_attempts') or []) if a.status != 'in_progress']
            else:
                past_attempts = list(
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

        max_attempts = int(cfg.get('max_attempts') or 0)
        attempts_used = len(past_attempts)
        group_can_submit = group_ctx.get('group_can_submit', True) if (group_mode and not preview_mode and not staff_view) else True
        can_start_new = group_can_submit and ((max_attempts == 0) or (attempts_used < max_attempts))

        expose_questions_in_html = bool(staff_view or preview_mode or active_attempt)
        listening_client_cfg = {
            'item_id': course_item.id if is_real_item else 0,
            'preview_mode': preview_mode,
            'parts': safe_parts if expose_questions_in_html else [],
            'active_attempt_id': active_attempt.id if active_attempt else None,
            'play_counts': (active_attempt.answers or {}).get('play_counts', {}) if active_attempt else {},
            'saved_answers': (active_attempt.answers or {}).get('responses', {}) if active_attempt else {},
            'show_transcript_after': bool(cfg.get('show_transcript_after', True)),
            'show_answers_after': bool(cfg.get('show_answers_after', True)),
        }

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'item_config': cfg,
            'parts': parts if staff_view else safe_parts,
            'safe_parts': safe_parts,
            'attempt': active_attempt,
            'active_attempt': active_attempt,
            'past_attempts': past_attempts,
            'latest_graded': past_attempts[0] if past_attempts else None,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'can_start_new': can_start_new,
            'max_attempts': max_attempts,
            'attempts_used': attempts_used,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'listening_cfg_json': json.dumps(listening_client_cfg, ensure_ascii=False),
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/english_listening.html', ctx)
