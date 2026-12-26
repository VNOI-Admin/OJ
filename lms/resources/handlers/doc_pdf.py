"""Resource handler for PDF, DOCX, PPTX documents with LibreOffice Celery conversion & PDF.js reading telemetry."""

import os

from django import forms
from django.shortcuts import render

from lms.models import ReadingLog
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import DOC_ALLOWED_EXTS, MAX_DOC_UPLOAD_BYTES, save_uploaded_private_file
from lms.tasks import count_pdf_pages, enqueue_office_conversion
from lms.services.storage import safe_resolve_private_path


def is_doc_download_allowed(*, course_item=None, resource=None, share=None, is_staff=False):
    """Resolve effective original-file download permission for PDF/Word/PPTX.

    Priority:
      1. Staff (teacher/TA/admin) -> always allowed.
      2. OpenAccessShare.allow_download_policy ('allow' / 'block') if set.
      3. CourseItem.config['allow_download_policy'] ('allow' / 'block') or bool `allow_download` if set.
      4. Resource.config['allow_download'] (defaults to True for backward compatibility).
    """
    if is_staff:
        return True
    if share is not None:
        sp = (getattr(share, 'allow_download_policy', '') or '').strip()
        if sp == 'block':
            return False
        if sp == 'allow':
            return True
        if resource is None and getattr(share, 'resource_id', None):
            resource = share.resource
    if course_item is not None:
        icfg = course_item.config or {}
        ipol = (icfg.get('allow_download_policy') or '').strip()
        if ipol == 'block':
            return False
        if ipol == 'allow':
            return True
        if 'allow_download' in icfg and icfg['allow_download'] is not None:
            return bool(icfg['allow_download'])
        if resource is None and getattr(course_item, 'resource_id', None):
            resource = course_item.resource
    if resource is not None:
        return bool((resource.config or {}).get('allow_download', True))
    return True


class DocPdfResourceForm(forms.Form):
    document_file = forms.FileField(
        label='Tệp tài liệu (.pdf, .docx, .pptx)',
        help_text='Tối đa 30MB. Tệp PowerPoint (.pptx) tự động chuyển sang trình chiếu Interactive SVG (giữ nguyên hiệu ứng, chuyển động & nội dung đa lớp) kèm PDF dự phòng; Word (.docx) chuyển sang PDF.',
    )
    min_reading_minutes = forms.IntegerField(
        min_value=0,
        required=False,
        initial=2,
        label='Thời gian đọc tối thiểu mặc định (phút)',
    )
    min_pages_pct = forms.IntegerField(
        min_value=0,
        max_value=100,
        required=False,
        initial=80,
        label='% số trang / slide cần xem tối thiểu',
    )
    allow_download = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép học sinh tải tệp gốc (.pdf / .docx / .pptx) về máy',
        help_text='Bỏ tích để chặn học sinh tải xuống (chỉ cho phép xem/trình chiếu trực tuyến). Có thể ghi đè riêng theo từng lớp hoặc phiên QR.',
    )

    def __init__(self, *args, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        if is_edit:
            self.fields['document_file'].required = False
            self.fields['document_file'].label = 'Tệp tài liệu mới (.pdf, .docx, .pptx — để trống nếu giữ nguyên tệp hiện tại)'


@register_handler
class DocPdfHandler(BaseResourceHandler):
    code = 'doc_pdf'
    label = 'Tài liệu PDF / Word / PPTX'
    description = 'Học liệu văn bản & slide trình chiếu, hiển thị qua PDF.js local và đo thời gian đọc thực tế.'
    category = 'document'
    icon = 'fa-file-pdf-o'
    color = '#dc2626'

    supports_timer = False
    supports_anti_cheat = False
    supports_auto_grade = True
    supports_reading_track = True
    supports_rubric = False

    def get_form_class(self):
        return DocPdfResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        return {
            'min_reading_minutes': int(cfg.get('min_reading_minutes', 2)),
            'min_pages_pct': int(cfg.get('min_pages_pct', 80)),
            'allow_download': bool(cfg.get('allow_download', True)),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        uploaded = cleaned_data.get('document_file') or (uploaded_files.get('document_file') if uploaded_files else None)
        cur_ver = resource.current_version

        cfg = dict(resource.config or {})
        cfg.update({
            'min_reading_minutes': int(cleaned_data.get('min_reading_minutes') or 0),
            'min_pages_pct': int(cleaned_data.get('min_pages_pct') or 80),
            'allow_download': bool(cleaned_data.get('allow_download', True)),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])
        profile = getattr(user, 'profile', None) if user else resource.owner

        if not uploaded:
            if cur_ver and cur_ver.file_path:
                ext_old = os.path.splitext(cur_ver.original_filename or cur_ver.file_path)[1].lower()
                needs_conv = (
                    ext_old != '.pdf'
                    and (
                        cur_ver.conversion_status != 'ready'
                        or (ext_old in ('.pptx', '.ppt', '.odp') and not (cur_ver.payload or {}).get('svg_path'))
                    )
                )
                version = resource.create_new_version(
                    file_path=cur_ver.file_path,
                    original_filename=cur_ver.original_filename,
                    storage_backend=cur_ver.storage_backend,
                    payload=dict(cur_ver.payload or {}),
                    config_snapshot=cfg,
                    changelog=f'Cập nhật cấu hình đọc tài liệu: {cur_ver.original_filename}',
                    conversion_status='pending' if needs_conv else cur_ver.conversion_status,
                    created_by=profile,
                )
                if cur_ver.page_count:
                    version.page_count = cur_ver.page_count
                    version.save(update_fields=['page_count'])
                if needs_conv:
                    enqueue_office_conversion(version)
                return version
            raise forms.ValidationError('Vui lòng chọn tệp PDF, DOCX hoặc PPTX.')

        rel_path, orig_name = save_uploaded_private_file(
            uploaded,
            subdir=os.path.join('doc_pdf', f'res_{resource.id}'),
            allowed_exts=DOC_ALLOWED_EXTS,
            max_bytes=MAX_DOC_UPLOAD_BYTES,
        )
        ext = os.path.splitext(orig_name)[1].lower()
        is_pdf = (ext == '.pdf')

        payload = {'original_ext': ext}
        page_count = 0
        if is_pdf:
            payload['pdf_path'] = rel_path
            page_count = count_pdf_pages(safe_resolve_private_path(rel_path))

        version = resource.create_new_version(
            file_path=rel_path,
            original_filename=orig_name,
            storage_backend='private',
            payload=payload,
            config_snapshot=cfg,
            changelog=f'Tải lên tài liệu: {orig_name}',
            conversion_status='ready' if is_pdf else 'pending',
            created_by=profile,
        )
        if page_count:
            version.page_count = page_count
            version.save(update_fields=['page_count'])

        if not is_pdf:
            enqueue_office_conversion(version)

        return version

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from django.urls import reverse
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        version = course_item.effective_version
        if version and version.conversion_status == 'pending' and version.file_path and not version.file_path.lower().endswith('.pdf'):
            enqueue_office_conversion(version)
            version.refresh_from_db()
        cfg = effective_item_config(course_item)
        reading_log = (
            ReadingLog.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and not preview_mode and getattr(course_item, 'pk', None)) else None
        )
        if getattr(course_item, 'pk', None):
            pdf_file_url = reverse('lms:secure_doc_pdf_file', args=[course_item.id, 'pdf'])
            svg_file_url = reverse('lms:secure_doc_pdf_file', args=[course_item.id, 'svg'])
            original_file_url = reverse('lms:secure_doc_pdf_file', args=[course_item.id, 'original'])
        else:
            pdf_file_url = reverse('lms:preview_resource_doc_file', args=[course_item.resource_id, 'pdf'])
            svg_file_url = reverse('lms:preview_resource_doc_file', args=[course_item.resource_id, 'svg'])
            original_file_url = reverse('lms:preview_resource_doc_file', args=[course_item.resource_id, 'original'])

        v_payload = (version.payload or {}) if version else {}
        has_interactive_svg = bool(version and v_payload.get('svg_path'))
        has_pdf = bool(version and v_payload.get('pdf_path'))
        svg_slide_count = int(v_payload.get('svg_slide_count') or (version.page_count if version else 0) or 0)
        is_pptx_file = bool(
            version and os.path.splitext(version.original_filename or version.file_path or '')[1].lower() in ('.pptx', '.ppt', '.odp')
        )

        pptx_slides = []
        if version and not has_interactive_svg and version.conversion_status != 'ready' and version.file_path:
            ext_low = os.path.splitext(version.original_filename or version.file_path)[1].lower()
            if ext_low == '.pptx':
                try:
                    from lms.services.submission_preview import extract_pptx_slides_fallback
                    pptx_slides = extract_pptx_slides_fallback(safe_resolve_private_path(version.file_path))
                except Exception:
                    pptx_slides = []

        student_allow_download = is_doc_download_allowed(
            course_item=course_item if getattr(course_item, 'pk', None) else None,
            resource=course_item.resource,
            is_staff=False,
        )
        can_download_original = True if (pstate['is_staff_view'] and not preview_mode) else student_allow_download

        can_track_reading = bool(
            not preview_mode and version and (has_interactive_svg or version.conversion_status == 'ready' or bool(pptx_slides))
        )

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'reading_log': reading_log,
            'pdf_file_url': pdf_file_url,
            'svg_file_url': svg_file_url,
            'original_file_url': original_file_url,
            'has_interactive_svg': has_interactive_svg,
            'has_pdf': has_pdf,
            'svg_slide_count': svg_slide_count,
            'is_pptx_file': is_pptx_file,
            'student_allow_download': student_allow_download,
            'can_download_original': can_download_original,
            'pptx_slides': pptx_slides,
            'item_config': cfg,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': can_track_reading,
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/doc_pdf.html', ctx)
