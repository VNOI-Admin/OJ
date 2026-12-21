"""Resource handler for AI-generated interactive HTML+JS lessons (.html or .zip) running in sandboxed iframe."""

from django import forms
from django.shortcuts import render

from lms.models import ResourceTag
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config, get_or_create_attempt
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import save_html_ai_upload


class HtmlAiResourceForm(forms.Form):
    package_file = forms.FileField(
        label='Tệp học liệu (.html hoặc gói .zip)',
        help_text='Hỗ trợ file .html đơn hoặc gói .zip (tối đa 25MB). Ảnh trong file .zip (.png, .jpg, .gif, .svg, .webp) sẽ tự động lưu lên server và tự chèn lại link mới vào HTML/CSS/JS.',
    )
    suggested_minutes = forms.IntegerField(
        min_value=0,
        required=False,
        initial=15,
        label='Thời lượng làm bài gợi ý (phút, 0 = không giới hạn)',
    )
    default_max_score = forms.DecimalField(
        min_value=1,
        max_digits=7,
        decimal_places=2,
        required=False,
        initial=10,
        label='Điểm tối đa mặc định',
    )
    require_fullscreen = forms.BooleanField(
        required=False,
        initial=False,
        label='Bật sẵn chế độ Toàn màn hình bắt buộc (Fullscreen Lockdown)',
    )
    lockdown_anti_inspect = forms.BooleanField(
        required=False,
        initial=True,
        label='Bật chống xem mã nguồn (chặn chuột phải, F12, Ctrl+U, Ctrl+C/S)',
    )
    max_tab_switches = forms.IntegerField(
        min_value=0,
        required=False,
        initial=3,
        label='Ngưỡng vi phạm tự khóa bài (chuyển tab / thoát fullscreen; 0 = chỉ ghi nhận)',
    )


@register_handler
class HtmlAiHandler(BaseResourceHandler):
    code = 'html_ai'
    label = 'Học liệu tương tác HTML+JS (AI)'
    description = 'Bài tập/mô phỏng HTML+JS (.html hoặc .zip) chạy trong iframe sandbox an toàn, tự đồng bộ điểm qua postMessage.'
    category = 'interactive'
    icon = 'fa-flask'
    color = '#7c3aed'

    supports_timer = True
    supports_anti_cheat = True
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return HtmlAiResourceForm

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        uploaded = cleaned_data.get('package_file') or (uploaded_files.get('package_file') if uploaded_files else None)
        if not uploaded:
            raise forms.ValidationError('Vui lòng chọn tệp .html hoặc gói .zip.')

        saved = save_html_ai_upload(uploaded, resource.id)
        manifest = saved['manifest']

        # Auto-enrich metadata from manifest when present
        changed_fields = ['config', 'updated_at']
        if manifest.get('title') and (not resource.title or resource.title.strip().lower() in ('untitled', 'moi')):
            resource.title = str(manifest['title'])[:255]
            changed_fields.append('title')
        if manifest.get('grade') and not resource.grade_level:
            try:
                g = int(manifest['grade'])
                if g in (0, 6, 7, 8, 9, 10, 11, 12):
                    resource.grade_level = g
                    changed_fields.append('grade_level')
            except (TypeError, ValueError):
                pass

        cfg = dict(resource.config or {})
        suggested_min = cleaned_data.get('suggested_minutes') or manifest.get('suggested_minutes') or 0
        max_score = cleaned_data.get('default_max_score') or manifest.get('max_score') or 10
        cfg.update({
            'time_limit_minutes': int(suggested_min),
            'default_max_score': float(max_score),
            'require_fullscreen': bool(cleaned_data.get('require_fullscreen', False)),
            'lockdown_anti_inspect': bool(cleaned_data.get('lockdown_anti_inspect', True)),
            'max_tab_switches': int(cleaned_data.get('max_tab_switches') or 0),
            'auto_submit_on_timeout': True,
            'manifest': manifest,
        })
        resource.config = cfg
        resource.save(update_fields=changed_fields)

        manifest_tags = manifest.get('tags')
        if isinstance(manifest_tags, list):
            for tag_name in manifest_tags[:10]:
                t_str = str(tag_name).strip()
                if t_str:
                    tag_obj, _ = ResourceTag.objects.get_or_create(name=t_str[:64])
                    resource.tags.add(tag_obj)

        profile = getattr(user, 'profile', None) if user else resource.owner
        saved_images = saved.get('images') or []
        img_note = f', đã lưu & gắn lại {len(saved_images)} ảnh lên server' if saved_images else ''
        return resource.create_new_version(
            file_path=saved['package_dir'],
            original_filename=saved['original_filename'],
            storage_backend='private',
            payload={
                'package_dir': saved['package_dir'],
                'entry_file': saved['entry_file'],
                'file_count': saved['file_count'],
                'images': saved_images,
                'manifest': manifest,
            },
            config_snapshot=cfg,
            changelog=f'Tải lên gói HTML+JS: {saved["original_filename"]} ({saved["file_count"]} tệp{img_note})',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from django.urls import reverse
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        version = course_item.effective_version
        cfg = effective_item_config(course_item)
        entry_file = (version.payload or {}).get('entry_file', 'index.html') if version else 'index.html'

        attempt_error = None
        if preview_mode:
            attempt = None
            past_attempts = []
        else:
            if not attempt and profile:
                force_new = request.GET.get('new_attempt') == '1'
                attempt, attempt_error = get_or_create_attempt(course_item, profile, force_new=force_new)
            past_attempts = (
                course_item.attempts.filter(profile=profile).order_by('-attempt_number')[:10]
                if profile else []
            )

        if version:
            if getattr(course_item, 'pk', None):
                html_entry_url = reverse('lms:secure_html_ai_asset', args=[course_item.id, entry_file])
            else:
                html_entry_url = reverse('lms:preview_resource_html_asset', args=[course_item.resource_id, entry_file])
        else:
            html_entry_url = ''

        student_attempts = []
        if pstate['is_staff_view'] and getattr(course_item, 'pk', None):
            from django.db.models import Count
            student_attempts = list(
                course_item.attempts.select_related('profile__user')
                .prefetch_related('anti_cheat_logs')
                .annotate(violation_total=Count('anti_cheat_logs'))
                .order_by('-submitted_at', '-started_at')[:100]
            )

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'entry_file': entry_file,
            'html_entry_url': html_entry_url,
            'attempt': attempt,
            'attempt_error': attempt_error,
            'past_attempts': past_attempts,
            'student_attempts': student_attempts,
            'item_config': cfg,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'handler': self,
            'enable_postmessage': True,
            'enable_reading_heartbeat': False,
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/html_ai.html', ctx)
