"""Zero-Code Embed URL / Iframe resource handler (GeoGebra, Desmos, Canva, H5P, Wordwall, Google Forms...)."""

from urllib.parse import urlparse

from django import forms
from django.shortcuts import render

from lms.models import GradeEntry
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes


class EmbedUrlResourceForm(forms.Form):
    embed_url = forms.URLField(
        max_length=1000,
        label='Đường dẫn nhúng (HTTPS URL)',
        help_text='Hỗ trợ GeoGebra, Desmos, Canva, H5P, Wordwall, Google Form, YouTube embed...',
    )
    iframe_height = forms.IntegerField(
        min_value=250,
        max_value=1400,
        initial=620,
        required=False,
        label='Chiều cao khung hiển thị (px)',
    )
    allow_self_complete = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép học sinh bấm "Xác nhận đã hoàn thành"',
    )

    def clean_embed_url(self):
        url = (self.cleaned_data.get('embed_url') or '').strip()
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            raise forms.ValidationError('Chỉ chấp nhận đường dẫn http:// hoặc https:// hợp lệ.')
        return url


@register_handler
class EmbedUrlHandler(BaseResourceHandler):
    code = 'embed_url'
    label = 'Nhúng liên kết ngoài (Zero-Code)'
    description = 'Nhúng trực tiếp GeoGebra, Desmos, Canva, H5P, Wordwall, Google Form... vào khung học tập LMS.'
    category = 'general'
    icon = 'fa-globe'
    color = '#0891b2'

    supports_timer = True
    supports_anti_cheat = True
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return EmbedUrlResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        embed_url = ((ver.payload or {}).get('embed_url') if ver else '') or cfg.get('embed_url', '')
        return {
            'embed_url': embed_url,
            'iframe_height': int(cfg.get('iframe_height', 620)),
            'allow_self_complete': bool(cfg.get('allow_self_complete', True)),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        cfg = dict(resource.config or {})
        cfg.update({
            'embed_url': cleaned_data['embed_url'],
            'iframe_height': int(cleaned_data.get('iframe_height') or 620),
            'allow_self_complete': bool(cleaned_data.get('allow_self_complete', True)),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={'embed_url': cleaned_data['embed_url']},
            config_snapshot=cfg,
            changelog=f'Cập nhật liên kết nhúng: {cleaned_data["embed_url"][:120]}',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        version = course_item.effective_version
        cfg = effective_item_config(course_item)
        embed_url = (version.payload or {}).get('embed_url') if version else cfg.get('embed_url', '')
        grade_entry = (
            GradeEntry.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and getattr(course_item, 'pk', None) and not preview_mode) else None
        )

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'embed_url': embed_url,
            'iframe_height': cfg.get('iframe_height', 620),
            'allow_self_complete': cfg.get('allow_self_complete', True),
            'grade_entry': grade_entry,
            'item_config': cfg,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/embed_url.html', ctx)
