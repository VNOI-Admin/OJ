"""Zero-Code Embed URL / Iframe resource handler (YouTube, Google Drive/Slides, GeoGebra, Desmos, Canva, H5P, Wordwall...)."""

import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from django import forms
from django.shortcuts import render

from lms.models import GradeEntry
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes

_YT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
_YT_LIST_RE = re.compile(r'^[A-Za-z0-9_-]{10,64}$')
_GDRIVE_FILE_RE = re.compile(r'^/file/d/([A-Za-z0-9_-]+)')
_GDOCS_PRES_RE = re.compile(r'^/presentation/d/([A-Za-z0-9_-]+)/(?:edit|view|present)')
_GDOCS_DOC_RE = re.compile(r'^/document/d/([A-Za-z0-9_-]+)/(?:edit|view)')
_GDOCS_SHEET_RE = re.compile(r'^/spreadsheets/d/([A-Za-z0-9_-]+)/(?:edit|view)')
_VIMEO_RE = re.compile(r'^/(\d+)(?:/([A-Za-z0-9]+))?/?$')


def _parse_youtube_start_seconds(raw_val):
    """Parse YouTube `t` / `start` query values like '90', '90s', '1m30s', '1h2m3s' into positive int seconds."""
    val = (raw_val or '').strip().lower()
    if not val:
        return None
    if val.isdigit():
        secs = int(val)
        return secs if secs > 0 else None
    if val.endswith('s') and val[:-1].isdigit():
        secs = int(val[:-1])
        return secs if secs > 0 else None
    m = re.fullmatch(r'(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?', val)
    if m and any(m.groups()):
        secs = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)
        return secs if secs > 0 else None
    return None


def normalize_embed_url(raw_url):
    """Auto-convert common share URLs into iframe-embeddable URLs.

    Supports:
    - YouTube: youtu.be/<id>, youtube.com/watch?v=<id>, /shorts/<id>, /live/<id>, /playlist?list=<id>
      (preserves `list` and `t`/`start` timestamp).
    - Google Drive: /file/d/<id>/view -> /preview, /open?id=<id> -> /file/d/<id>/preview.
    - Google Slides/Docs/Sheets/Forms: /edit or /view -> /embed or /preview.
    - Vimeo: vimeo.com/<id> -> player.vimeo.com/video/<id>.
    - Canva: canva.com/design/.../edit|view -> .../view?embed.
    Other http(s) URLs (GeoGebra, Desmos, H5P, Wordwall, Padlet...) are returned unchanged.
    """
    url = (raw_url or '').strip()
    if not url:
        return ''
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        return url

    host = (parsed.hostname or '').lower()
    path = parsed.path or ''
    qs = parse_qs(parsed.query)

    # 1. YouTube (youtu.be, youtube.com, m.youtube.com, music.youtube.com, youtube-nocookie.com)
    yt_hosts = (
        'youtu.be',
        'www.youtu.be',
        'youtube.com',
        'www.youtube.com',
        'm.youtube.com',
        'music.youtube.com',
        'youtube-nocookie.com',
        'www.youtube-nocookie.com',
    )
    if host in yt_hosts:
        if path.startswith('/embed/'):
            return url
        video_id = ''
        if host.endswith('youtu.be'):
            seg = path.strip('/').split('/')[0] if path.strip('/') else ''
            if _YT_ID_RE.match(seg):
                video_id = seg
        elif path in ('/watch', '/watch/'):
            cand = (qs.get('v') or [''])[0].strip()
            if _YT_ID_RE.match(cand):
                video_id = cand
        elif path.startswith(('/shorts/', '/live/', '/v/')):
            parts = [p for p in path.split('/') if p]
            if len(parts) >= 2 and _YT_ID_RE.match(parts[1]):
                video_id = parts[1]

        list_id = (qs.get('list') or [''])[0].strip()
        if list_id and not _YT_LIST_RE.match(list_id):
            list_id = ''
        start_sec = _parse_youtube_start_seconds((qs.get('start') or qs.get('t') or [''])[0])

        if video_id:
            params = []
            if list_id:
                params.append(('list', list_id))
            if start_sec:
                params.append(('start', str(start_sec)))
            params.append(('rel', '0'))
            return f'https://www.youtube.com/embed/{video_id}?{urlencode(params)}'
        if path.startswith('/playlist') and list_id:
            return f'https://www.youtube.com/embed/videoseries?{urlencode([("list", list_id), ("rel", "0")])}'

    # 2. Google Drive
    if host == 'drive.google.com':
        m_gd = _GDRIVE_FILE_RE.match(path)
        if m_gd:
            return f'https://drive.google.com/file/d/{m_gd.group(1)}/preview'
        if path in ('/open', '/open/'):
            fid = (qs.get('id') or [''])[0].strip()
            if fid and re.fullmatch(r'[A-Za-z0-9_-]+', fid):
                return f'https://drive.google.com/file/d/{fid}/preview'

    # 3. Google Slides / Docs / Sheets / Forms
    if host == 'docs.google.com':
        m_pres = _GDOCS_PRES_RE.match(path)
        if m_pres:
            return f'https://docs.google.com/presentation/d/{m_pres.group(1)}/embed'
        m_doc = _GDOCS_DOC_RE.match(path)
        if m_doc:
            return f'https://docs.google.com/document/d/{m_doc.group(1)}/preview'
        m_sheet = _GDOCS_SHEET_RE.match(path)
        if m_sheet:
            return f'https://docs.google.com/spreadsheets/d/{m_sheet.group(1)}/preview'
        if '/forms/d/' in path and path.endswith('/viewform') and 'embedded' not in qs:
            sep = '&' if parsed.query else '?'
            return f'{url}{sep}embedded=true'

    # 4. Vimeo
    if host in ('vimeo.com', 'www.vimeo.com'):
        m_v = _VIMEO_RE.match(path)
        if m_v:
            base = f'https://player.vimeo.com/video/{m_v.group(1)}'
            return f'{base}?h={m_v.group(2)}' if m_v.group(2) else base

    # 5. Canva
    if (host == 'canva.com' or host.endswith('.canva.com')) and '/design/' in path:
        new_path = re.sub(r'/edit/?$', '/view', path)
        if not new_path.endswith('/view'):
            new_path = new_path.rstrip('/') + '/view'
        query = parsed.query
        if 'embed' not in qs and 'embed' not in query.split('&'):
            query = f'{query}&embed' if query else 'embed'
        return urlunparse((parsed.scheme, parsed.netloc, new_path, '', query, ''))

    return url


class EmbedUrlResourceForm(forms.Form):
    embed_url = forms.URLField(
        max_length=1000,
        label='Đường dẫn nhúng (HTTPS URL)',
        help_text='Hỗ trợ dán trực tiếp link YouTube (youtu.be, watch?v=, shorts, playlist), Google Drive/Slides/Docs/Form, Vimeo, Canva, GeoGebra, Desmos, H5P, Wordwall — hệ thống tự chuyển sang chế độ nhúng.',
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
        raw_embed_url = (version.payload or {}).get('embed_url') if version else cfg.get('embed_url', '')
        embed_url = normalize_embed_url(raw_embed_url)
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
            'original_embed_url': raw_embed_url,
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
