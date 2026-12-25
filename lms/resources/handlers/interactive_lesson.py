"""Resource handler for Study-Only Interactive Lessons (HTML AI Slides / Algorithm Demos & Markdown Lectures).

Attendance-only tracking (active online minutes + studied/not-studied status); NEVER graded into GPA.
Supports creating standalone Markdown / HTML+JS lessons OR integrating/combining an existing Library Resource.
"""

import os
import secrets
import shutil

from django import forms
from django.shortcuts import render
from django.urls import reverse

from lms.forms.widgets import LmsMarkdownWidget, LmsMonacoEditorWidget
from lms.models import ReadingLog, Resource
from lms.permissions import get_profile, visible_resources_queryset
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import (
    parse_manifest_from_html_text,
    safe_resolve_private_path,
    save_html_ai_upload,
)


class InteractiveLessonForm(forms.Form):
    LESSON_MODE_CHOICES = [
        ('hybrid', 'Kết hợp: Bài giảng Markdown + Slide / Demo tương tác HTML AI'),
        ('html_demo', 'Slide bài giảng / Demo thuật toán HTML+CSS+JS (AI tạo)'),
        ('markdown', 'Bài giảng văn bản chuẩn Markdown + LaTeX + Mã nguồn'),
    ]

    lesson_mode = forms.ChoiceField(
        choices=LESSON_MODE_CHOICES,
        initial='hybrid',
        label='Hình thức bài giảng',
    )
    min_study_minutes = forms.IntegerField(
        min_value=0,
        max_value=180,
        initial=3,
        required=False,
        label='Thời lượng học tối thiểu để tính chuyên cần "Đã học" (phút; 0 = mở học là ghi nhận)',
    )
    iframe_height = forms.IntegerField(
        min_value=320,
        max_value=1200,
        initial=620,
        required=False,
        label='Chiều cao khung trình chiếu Slide / Demo HTML (px)',
    )
    markdown_body = forms.CharField(
        widget=LmsMarkdownWidget(
            rows=10,
            placeholder='Soạn nội dung bài giảng bằng Markdown (tiêu đề, bảng, công thức $LaTeX$, khối mã nguồn, hình ảnh, shortcode [[res:ID]])...',
        ),
        required=False,
        label='Nội dung bài giảng (Markdown + LaTeX + Hình ảnh)',
    )
    html_source = forms.CharField(
        required=False,
        widget=LmsMonacoEditorWidget(
            language='html',
            height=420,
            filename='lesson.html',
            attrs={
                'placeholder': 'Dán hoặc chỉnh sửa trực tiếp mã HTML+CSS+JS cho Slide bài giảng / Demo thuật toán (tùy chọn nếu bạn upload tệp bên dưới)...',
            },
        ),
        label='Mã nguồn Slide / Demo HTML+CSS+JS (tùy chọn — dán trực tiếp hoặc tải tệp .html/.zip bên dưới)',
    )
    package_file = forms.FileField(
        required=False,
        label='Hoặc tải lên tệp .html / gói .zip (Slide bài giảng / Mô phỏng thuật toán)',
        help_text='Hỗ trợ .html đơn hoặc gói .zip tối đa 25MB (ảnh trong .zip tự động lưu lên server). Không chấm điểm.',
    )
    linked_resource = forms.ModelChoiceField(
        queryset=Resource.objects.none(),
        required=False,
        label='Tích hợp / Nhúng kèm học liệu đã có trong Kho (tùy chọn)',
        empty_label='-- Không nhúng thêm học liệu có sẵn --',
        help_text='Cho phép gắn thêm một học liệu đã có trước đó (Slide/Demo HTML AI, Tài liệu PDF, Embed...) vào cùng bài giảng này mà không nhân bản tệp.',
    )

    def __init__(self, *args, user=None, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_edit = is_edit
        if user and user.is_authenticated:
            qs = visible_resources_queryset(user).filter(
                is_archived=False,
                handler_code__in=('interactive_lesson', 'html_ai', 'doc_pdf', 'embed_url'),
            ).order_by('-updated_at', '-id')
            self.fields['linked_resource'].queryset = qs
        self.fields['linked_resource'].widget.attrs.update({
            'data-lms-select': '1',
            'data-placeholder': '-- Tìm học liệu có sẵn để tích hợp vào bài giảng... --',
        })

    def clean(self):
        cleaned = super().clean()
        md = (cleaned.get('markdown_body') or '').strip()
        html_src = (cleaned.get('html_source') or '').strip()
        pkg = cleaned.get('package_file')
        linked = cleaned.get('linked_resource')
        if not self.is_edit and not md and not html_src and not pkg and not linked:
            raise forms.ValidationError(
                'Vui lòng nhập nội dung Markdown, dán/tải tệp HTML+JS Slide/Demo, hoặc chọn tích hợp một học liệu có sẵn.'
            )
        return cleaned


@register_handler
class InteractiveLessonHandler(BaseResourceHandler):
    code = 'interactive_lesson'
    label = 'Bài giảng / Demo tương tác (HTML AI & Markdown)'
    description = 'Slide bài giảng, demo mô phỏng thuật toán HTML+JS hoặc bài học Markdown + LaTeX. Chỉ theo dõi chuyên cần (đã học & số phút online), không chấm điểm.'
    category = 'interactive'
    icon = 'fa-television'
    color = '#0891b2'

    supports_timer = False
    supports_attempts = False
    supports_anti_cheat = False
    supports_auto_grade = False
    supports_reading_track = True
    supports_rubric = False

    def get_form_class(self):
        return InteractiveLessonForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        payload = (ver.payload or {}) if ver else {}
        html_source = ''
        if ver and ver.file_path:
            entry_file = payload.get('entry_file') or 'index.html'
            try:
                abs_entry = safe_resolve_private_path(os.path.join(ver.file_path, entry_file))
                if os.path.isfile(abs_entry) and os.path.getsize(abs_entry) <= 1024 * 1024:
                    with open(abs_entry, 'r', encoding='utf-8', errors='replace') as fh:
                        html_source = fh.read()
            except Exception:
                html_source = ''
        return {
            'lesson_mode': cfg.get('lesson_mode', 'hybrid'),
            'min_study_minutes': int(cfg.get('min_study_minutes', cfg.get('min_reading_minutes', 3))),
            'iframe_height': int(cfg.get('iframe_height', 620)),
            'markdown_body': payload.get('markdown_body', ''),
            'html_source': html_source,
            'linked_resource': cfg.get('linked_resource_id') or None,
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        uploaded = cleaned_data.get('package_file') or (uploaded_files.get('package_file') if uploaded_files else None)
        html_source = cleaned_data.get('html_source')
        markdown_body = (cleaned_data.get('markdown_body') or '').strip()
        linked_res = cleaned_data.get('linked_resource')
        if linked_res and linked_res.id == resource.id:
            linked_res = None  # prevent self-cycle

        cur_ver = resource.current_version
        package_dir = ''
        entry_file = ''
        orig_filename = ''
        file_count = 0
        saved_images = []
        manifest = {}

        if uploaded:
            saved = save_html_ai_upload(uploaded, resource.id)
            package_dir = saved['package_dir']
            entry_file = saved['entry_file']
            orig_filename = saved['original_filename']
            file_count = saved['file_count']
            saved_images = saved.get('images') or []
            manifest = saved.get('manifest') or {}
        elif html_source and html_source.strip():
            # Preserve sibling assets from existing package if editing, else create clean dir
            new_rel_dir = os.path.join('html_ai', f'res_{resource.id}', secrets.token_hex(8))
            new_abs_dir = safe_resolve_private_path(new_rel_dir)
            if cur_ver and cur_ver.file_path:
                old_abs = safe_resolve_private_path(cur_ver.file_path)
                if os.path.isdir(old_abs):
                    shutil.copytree(old_abs, new_abs_dir)
                else:
                    os.makedirs(new_abs_dir, exist_ok=True)
                old_p = cur_ver.payload or {}
                entry_file = old_p.get('entry_file') or 'index.html'
                saved_images = list(old_p.get('images') or [])
                file_count = max(1, int(old_p.get('file_count') or 1))
                orig_filename = cur_ver.original_filename or entry_file
            else:
                os.makedirs(new_abs_dir, exist_ok=True)
                entry_file = 'index.html'
                file_count = 1
                orig_filename = 'index.html'
            entry_abs = safe_resolve_private_path(os.path.join(new_rel_dir, entry_file))
            os.makedirs(os.path.dirname(entry_abs), exist_ok=True)
            with open(entry_abs, 'w', encoding='utf-8') as dst:
                dst.write(html_source)
            package_dir = new_rel_dir
            manifest = parse_manifest_from_html_text(html_source)
        elif cur_ver and cur_ver.file_path:
            # Keep existing HTML package untouched when only editing Markdown or metadata
            old_p = cur_ver.payload or {}
            package_dir = cur_ver.file_path
            entry_file = old_p.get('entry_file') or 'index.html'
            orig_filename = cur_ver.original_filename or entry_file
            file_count = int(old_p.get('file_count') or 1)
            saved_images = list(old_p.get('images') or [])
            manifest = old_p.get('manifest') or {}

        min_mins = max(0, min(180, int(cleaned_data.get('min_study_minutes') or 0)))
        iframe_h = max(320, min(1200, int(cleaned_data.get('iframe_height') or 620)))
        cfg = dict(resource.config or {})
        cfg.update({
            'lesson_mode': cleaned_data.get('lesson_mode', 'hybrid'),
            'attendance_only': True,
            'min_study_minutes': min_mins,
            'min_reading_minutes': min_mins,
            'min_pages_pct': 0,
            'iframe_height': iframe_h,
            'linked_resource_id': linked_res.id if linked_res else None,
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            file_path=package_dir,
            original_filename=orig_filename,
            storage_backend='private' if package_dir else 'none',
            payload={
                'markdown_body': markdown_body,
                'package_dir': package_dir,
                'entry_file': entry_file,
                'file_count': file_count,
                'images': saved_images,
                'manifest': manifest,
                'linked_resource_id': linked_res.id if linked_res else None,
            },
            config_snapshot=cfg,
            changelog='Cập nhật Bài giảng / Demo tương tác (chuyên cần)',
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

        markdown_body = (payload.get('markdown_body') or '').strip()
        entry_file = (payload.get('entry_file') or 'index.html') if (version and version.file_path) else ''
        has_html_demo = bool(version and version.file_path and entry_file)

        demo_url = ''
        if has_html_demo:
            if preview_mode or not is_real_item:
                demo_url = reverse('lms:lesson_resource_asset', args=[course_item.resource_id, entry_file])
            else:
                demo_url = reverse('lms:lesson_item_asset', args=[course_item.id, entry_file])

        # Optional integrated existing Resource (e.g. an existing HTML demo, PDF, or Embed URL)
        linked_res = None
        linked_demo_url = ''
        linked_embed_url = ''
        linked_markdown_html = ''
        linked_id = payload.get('linked_resource_id') or cfg.get('linked_resource_id')
        if linked_id:
            linked_res = Resource.objects.filter(pk=linked_id, is_archived=False).select_related('current_version').first()
            if linked_res and linked_res.current_version:
                lv = linked_res.current_version
                lp = lv.payload or {}
                if linked_res.handler_code in ('interactive_lesson', 'html_ai') and lv.file_path:
                    l_entry = lp.get('entry_file') or 'index.html'
                    if is_real_item and not preview_mode:
                        linked_demo_url = reverse('lms:lesson_linked_asset', args=[course_item.id, l_entry])
                    else:
                        linked_demo_url = reverse('lms:lesson_resource_asset', args=[linked_res.id, l_entry])
                if linked_res.handler_code == 'interactive_lesson' and lp.get('markdown_body'):
                    linked_markdown_html = render_lms_shortcodes(lp.get('markdown_body'), request.user, course_item.classroom)
                elif linked_res.handler_code == 'embed_url':
                    from lms.resources.handlers.embed_url import normalize_embed_url
                    linked_embed_url = normalize_embed_url(
                        lp.get('embed_url') or (linked_res.config or {}).get('embed_url', '')
                    )

        reading_log = (
            ReadingLog.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and is_real_item and not preview_mode) else None
        )
        min_study_minutes = int(cfg.get('min_study_minutes', cfg.get('min_reading_minutes', 0)) or 0)
        active_seconds = reading_log.active_seconds if reading_log else 0
        is_studied = bool(
            reading_log and (active_seconds >= min_study_minutes * 60 if min_study_minutes > 0 else active_seconds > 0)
        )

        # Teacher Attendance Report for the entire classroom
        attendance_rows = []
        attendance_summary = {'total': 0, 'studied': 0, 'in_progress': 0, 'not_started': 0, 'avg_minutes': 0}
        if staff_view and is_real_item and course_item.classroom:
            enrollments = list(
                course_item.classroom.enrollments.filter(role='student', status='active')
                .select_related('profile__user')
                .order_by('profile__user__username')
            )
            logs_map = {
                rl.profile_id: rl
                for rl in ReadingLog.objects.filter(course_item=course_item)
            }
            total_sec = 0
            for en in enrollments:
                rl = logs_map.get(en.profile_id)
                secs = rl.active_seconds if rl else 0
                total_sec += secs
                if rl and (secs >= min_study_minutes * 60 if min_study_minutes > 0 else secs > 0):
                    st = 'studied'
                    attendance_summary['studied'] += 1
                elif rl and secs > 0:
                    st = 'in_progress'
                    attendance_summary['in_progress'] += 1
                else:
                    st = 'not_started'
                    attendance_summary['not_started'] += 1
                attendance_rows.append({
                    'profile': en.profile,
                    'status': st,
                    'active_seconds': secs,
                    'minutes_display': f'{secs // 60}p {secs % 60}s' if secs else '0p',
                    'last_ping_at': rl.last_ping_at if rl else None,
                })
            attendance_summary['total'] = len(enrollments)
            if enrollments:
                attendance_summary['avg_minutes'] = round((total_sec / len(enrollments)) / 60.0, 1)

        ctx = {
            'title': course_item.display_title,
            'handler': self,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'item_config': cfg,
            'markdown_html': render_lms_shortcodes(markdown_body, request.user, course_item.classroom) if markdown_body else '',
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'has_html_demo': has_html_demo,
            'demo_url': demo_url,
            'iframe_height': int(cfg.get('iframe_height', 620) or 620),
            'linked_res': linked_res,
            'linked_demo_url': linked_demo_url,
            'linked_embed_url': linked_embed_url,
            'linked_markdown_html': linked_markdown_html,
            'reading_log': reading_log,
            'min_study_minutes': min_study_minutes,
            'is_studied': is_studied,
            'attendance_rows': attendance_rows,
            'attendance_summary': attendance_summary,
            'enable_reading_heartbeat': bool(not staff_view and not preview_mode and is_real_item),
            'reading_ping_url': reverse('lms:api_reading_ping'),
            'initial_total_pages': 1,
            'is_staff_view': staff_view,
            'nav_tab': ['lms'],
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/interactive_lesson.html', ctx)
