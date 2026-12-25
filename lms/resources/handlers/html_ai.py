"""Resource handler for AI-generated interactive HTML+JS lessons (.html or .zip) running in sandboxed iframe."""

import os
import secrets
import shutil

from django import forms
from django.shortcuts import render

from lms.forms.widgets import LmsMonacoEditorWidget
from lms.models import ResourceTag
from lms.permissions import get_profile, is_class_staff
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config, get_or_create_attempt
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import (
    parse_manifest_from_html_text,
    safe_resolve_private_path,
    save_html_ai_upload,
)


class HtmlAiResourceForm(forms.Form):
    package_file = forms.FileField(
        required=True,
        label='Tệp học liệu (.html hoặc gói .zip)',
        help_text='Hỗ trợ file .html đơn hoặc gói .zip (tối đa 25MB). Ảnh trong file .zip (.png, .jpg, .gif, .svg, .webp) sẽ tự động lưu lên server và tự chèn lại link mới vào HTML/CSS/JS.',
    )
    html_source = forms.CharField(
        required=False,
        widget=LmsMonacoEditorWidget(
            language='html',
            height=460,
            filename='index.html',
            attrs={
                'placeholder': 'Mã nguồn HTML+JS của bài học (chỉ cần chỉnh khi muốn sửa trực tiếp mà không upload tệp mới)...',
            },
        ),
        label='Sửa trực tiếp mã nguồn HTML+JS (tùy chọn — bỏ qua nếu upload tệp mới bên dưới)',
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
    max_attempts = forms.IntegerField(
        min_value=0,
        max_value=50,
        required=False,
        initial=0,
        label='Số lần làm tối đa mặc định (0 = không giới hạn)',
    )
    REVIEW_AFTER_SUBMIT_CHOICES = [
        ('hide_strict', 'Đóng giao diện HTML ngay sau khi nộp (Bảo mật thi nghiêm ngặt — mặc định)'),
        ('show_summary', 'Đóng giao diện HTML, hiện bảng chi tiết đáp án đã chọn & đúng/sai'),
        ('keep_html_review', 'Giữ giao diện HTML sau khi nộp để hiển thị đáp án đã chọn & lời giải trực tiếp'),
    ]
    review_after_submit = forms.ChoiceField(
        choices=REVIEW_AFTER_SUBMIT_CHOICES,
        required=False,
        initial='hide_strict',
        label='Chế độ xem lại bài làm & đáp án sau khi nộp',
    )

    def __init__(self, *args, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_edit = is_edit
        if is_edit:
            self.fields['package_file'].required = False
            self.fields['package_file'].label = 'Hoặc tải lên tệp .html / gói .zip mới (để trống nếu giữ nguyên / chỉ sửa mã HTML ở trên)'


@register_handler
class HtmlAiHandler(BaseResourceHandler):
    code = 'html_ai'
    label = 'Học liệu tương tác HTML+JS (AI)'
    description = 'Bài tập/mô phỏng HTML+JS (.html hoặc .zip) chạy trong iframe sandbox an toàn, tự đồng bộ điểm qua postMessage.'
    category = 'interactive'
    icon = 'fa-flask'
    color = '#7c3aed'

    supports_timer = True
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return HtmlAiResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        html_source = ''
        if ver and ver.file_path:
            entry_file = (ver.payload or {}).get('entry_file') or 'index.html'
            try:
                abs_entry = safe_resolve_private_path(os.path.join(ver.file_path, entry_file))
                if os.path.isfile(abs_entry) and os.path.getsize(abs_entry) <= 1024 * 1024:
                    with open(abs_entry, 'r', encoding='utf-8', errors='replace') as fh:
                        html_source = fh.read()
            except Exception:
                html_source = ''
        return {
            'html_source': html_source,
            'suggested_minutes': int(cfg.get('time_limit_minutes', 15)),
            'default_max_score': cfg.get('default_max_score', 10),
            'require_fullscreen': bool(cfg.get('require_fullscreen', False)),
            'lockdown_anti_inspect': bool(cfg.get('lockdown_anti_inspect', True)),
            'max_tab_switches': int(cfg.get('max_tab_switches', 3)),
            'max_attempts': int(cfg.get('max_attempts', 0)),
            'review_after_submit': cfg.get('review_after_submit', 'hide_strict'),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        uploaded = cleaned_data.get('package_file') or (uploaded_files.get('package_file') if uploaded_files else None)
        html_source = cleaned_data.get('html_source')
        cur_ver = resource.current_version

        if uploaded:
            saved = save_html_ai_upload(uploaded, resource.id)
            manifest = saved['manifest']
            changelog_prefix = f'Tải lên gói HTML+JS: {saved["original_filename"]} ({saved["file_count"]} tệp'
        elif cur_ver and cur_ver.file_path:
            # Clone existing package directory into a new immutable version dir and update entry HTML if edited
            old_payload = dict(cur_ver.payload or {})
            entry_file = old_payload.get('entry_file') or 'index.html'
            new_rel_dir = os.path.join('html_ai', f'res_{resource.id}', secrets.token_hex(8))
            old_abs_dir = safe_resolve_private_path(cur_ver.file_path)
            new_abs_dir = safe_resolve_private_path(new_rel_dir)
            if os.path.isdir(old_abs_dir):
                shutil.copytree(old_abs_dir, new_abs_dir)
            else:
                os.makedirs(new_abs_dir, exist_ok=True)
            entry_abs = safe_resolve_private_path(os.path.join(new_rel_dir, entry_file))
            if html_source is not None and html_source.strip():
                os.makedirs(os.path.dirname(entry_abs), exist_ok=True)
                with open(entry_abs, 'w', encoding='utf-8') as dst:
                    dst.write(html_source)
                manifest = parse_manifest_from_html_text(html_source) or old_payload.get('manifest') or {}
            else:
                manifest = old_payload.get('manifest') or {}
            saved = {
                'package_dir': new_rel_dir,
                'original_filename': cur_ver.original_filename or entry_file,
                'entry_file': entry_file,
                'file_count': int(old_payload.get('file_count') or 1),
                'images': list(old_payload.get('images') or []),
                'manifest': manifest,
            }
            changelog_prefix = f'Chỉnh sửa mã nguồn / cấu hình HTML+JS: {saved["original_filename"]} ({saved["file_count"]} tệp'
        elif html_source and html_source.strip():
            new_rel_dir = os.path.join('html_ai', f'res_{resource.id}', secrets.token_hex(8))
            new_abs_dir = safe_resolve_private_path(new_rel_dir)
            os.makedirs(new_abs_dir, exist_ok=True)
            with open(os.path.join(new_abs_dir, 'index.html'), 'w', encoding='utf-8') as dst:
                dst.write(html_source)
            manifest = parse_manifest_from_html_text(html_source)
            saved = {
                'package_dir': new_rel_dir,
                'original_filename': 'index.html',
                'entry_file': 'index.html',
                'file_count': 1,
                'images': [],
                'manifest': manifest,
            }
            changelog_prefix = 'Tạo từ mã nguồn HTML+JS trực tiếp (1 tệp'
        else:
            raise forms.ValidationError('Vui lòng chọn tệp .html / gói .zip hoặc nhập mã nguồn HTML+JS.')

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
        suggested_min = cleaned_data.get('suggested_minutes')
        if suggested_min is None:
            suggested_min = manifest.get('suggested_minutes') or 0
        max_score = cleaned_data.get('default_max_score') or manifest.get('max_score') or 10
        cfg.update({
            'time_limit_minutes': int(suggested_min),
            'default_max_score': float(max_score),
            'require_fullscreen': bool(cleaned_data.get('require_fullscreen', False)),
            'lockdown_anti_inspect': bool(cleaned_data.get('lockdown_anti_inspect', True)),
            'max_tab_switches': int(cleaned_data.get('max_tab_switches') or 0),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
            'review_after_submit': cleaned_data.get('review_after_submit') or 'hide_strict',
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
        img_note = f', giữ/lưu {len(saved_images)} ảnh trên server' if saved_images else ''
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
            changelog=f'{changelog_prefix}{img_note})',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from django.urls import reverse
        from lms.services.group_tasks import (
            get_group_audit_summary,
            get_group_task_student_context,
            is_group_task,
        )
        from lms.services.preview import resolve_player_preview_state

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        is_real_item = bool(getattr(course_item, 'pk', None))
        version = course_item.effective_version
        cfg = effective_item_config(course_item)
        entry_file = (version.payload or {}).get('entry_file', 'index.html') if version else 'index.html'

        group_mode = bool(is_real_item and is_group_task(course_item))
        group_ctx = (
            get_group_task_student_context(course_item, profile)
            if (group_mode and not preview_mode and not pstate['is_staff_view'])
            else {'is_group_task': group_mode}
        )
        group_audit_summary = (
            get_group_audit_summary(course_item)
            if (group_mode and pstate['is_staff_view'] and is_real_item) else None
        )
        task_grp = group_ctx.get('task_group')

        attempt_error = None
        can_start_new = False
        max_attempts = int(cfg.get('max_attempts') or 0)
        if preview_mode:
            attempt = None
            past_attempts = []
            can_start_new = True
        elif pstate['is_staff_view']:
            attempt = None
            past_attempts = []
            can_start_new = True
        else:
            if group_mode and task_grp:
                past_attempts = [a for a in (group_ctx.get('group_attempts') or []) if a.status != 'in_progress'][:10]
            else:
                past_attempts = (
                    list(course_item.attempts.filter(profile=profile).exclude(status='in_progress').order_by('-attempt_number')[:10])
                    if profile else []
                )
            has_locked = any(a.status == 'locked' for a in past_attempts)
            group_can_submit = group_ctx.get('group_can_submit', True) if group_mode else True

            if group_mode and not group_can_submit:
                attempt = None
                attempt_error = group_ctx.get('group_block_reason') or 'Bạn không có quyền đại diện nộp bài cho nhóm.'
                can_start_new = False
            else:
                if not attempt and profile:
                    active = course_item.attempts.filter(profile=profile, status='in_progress').order_by('-started_at').first()
                    if active and active.is_expired_server_side(grace_seconds=5):
                        active.status = 'expired'
                        active.submitted_at = active.expires_at
                        active.save(update_fields=['status', 'submitted_at', 'updated_at'])
                        if group_mode and task_grp:
                            past_attempts = list(course_item.attempts.filter(task_group=task_grp).exclude(status='in_progress').order_by('-attempt_number')[:10])
                        else:
                            past_attempts = list(course_item.attempts.filter(profile=profile).exclude(status='in_progress').order_by('-attempt_number')[:10])
                        active = None

                    force_new = request.GET.get('new_attempt') == '1'
                    if active:
                        attempt = active
                    elif has_locked:
                        attempt = None
                        attempt_error = 'Bài làm trước của bạn đã bị khóa do vi phạm quy chế chống gian lận. Vui lòng liên hệ giáo viên nếu cần mở khóa.'
                    elif force_new or len(past_attempts) == 0:
                        # Only auto-create on very first visit (0 past attempts) or explicit ?new_attempt=1!
                        # Never resurrect the exam iframe after student already submitted & hits Back/Reload.
                        if group_mode and max_attempts > 0 and len(past_attempts) >= max_attempts:
                            attempt = None
                            attempt_error = f'Nhóm đã hoàn thành đủ {max_attempts} lượt làm bài cho phép.'
                        else:
                            attempt, attempt_error = get_or_create_attempt(course_item, profile, force_new=force_new)
                    else:
                        attempt = None

                can_start_new = group_can_submit and (not has_locked) and (max_attempts == 0 or len(past_attempts) < max_attempts)

        show_active_iframe = bool(
            version and (
                preview_mode
                or pstate['is_staff_view']
                or (attempt and attempt.status == 'in_progress')
            )
        )

        if show_active_iframe:
            if getattr(course_item, 'pk', None):
                html_entry_url = reverse('lms:secure_html_ai_asset', args=[course_item.id, entry_file])
            else:
                base_prev = reverse('lms:preview_resource_html_asset', args=[course_item.resource_id, entry_file])
                html_entry_url = f'{base_prev}?ver={version.id}' if (version and version.id) else base_prev
        else:
            html_entry_url = ''

        student_attempts = []
        if pstate['is_staff_view'] and getattr(course_item, 'pk', None):
            from django.db.models import Count
            student_attempts = list(
                course_item.attempts.select_related('profile__user', 'task_group')
                .prefetch_related('anti_cheat_logs')
                .annotate(violation_total=Count('anti_cheat_logs'))
                .order_by('-submitted_at', '-started_at')[:100]
            )

        # Post-submit Review Mode for HTML AI (only when teacher enabled & scores published & not locked)
        review_mode = cfg.get('review_after_submit', 'hide_strict')
        review_attempt = None
        review_html_url = ''
        review_payload_json = 'null'
        if (
            not preview_mode
            and not pstate['is_staff_view']
            and not show_active_iframe
            and getattr(course_item, 'pk', None)
            and course_item.scores_published
            and review_mode in ('show_summary', 'keep_html_review')
            and past_attempts
        ):
            req_rev = request.GET.get('review', '')
            if req_rev and str(req_rev).isdigit():
                review_attempt = next((a for a in past_attempts if a.id == int(req_rev) and a.status != 'locked'), None)
            if review_attempt is None:
                review_attempt = next((a for a in past_attempts if a.status != 'locked'), None)
            if review_attempt:
                import json as _json
                if review_mode == 'keep_html_review' and version:
                    review_html_url = f"{reverse('lms:secure_html_ai_asset', args=[course_item.id, entry_file])}?review={review_attempt.id}"
                review_payload_json = _json.dumps({
                    'type': 'CSOJ_LMS_REVIEW',
                    'readOnly': True,
                    'score': float(review_attempt.score) if review_attempt.score is not None else 0,
                    'maxScore': float(review_attempt.max_score or course_item.max_score),
                    'answers': review_attempt.answers or {},
                    'detail': review_attempt.result_detail or {},
                    'showCorrectAnswers': True,
                }, ensure_ascii=False).replace('<', '\\u003c')

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'entry_file': entry_file,
            'html_entry_url': html_entry_url,
            'show_active_iframe': show_active_iframe,
            'can_start_new': can_start_new,
            'max_attempts': max_attempts,
            'attempt': attempt,
            'attempt_error': attempt_error,
            'past_attempts': past_attempts,
            'student_attempts': student_attempts,
            'review_mode': review_mode,
            'review_attempt': review_attempt,
            'review_html_url': review_html_url,
            'review_payload_json': review_payload_json,
            'item_config': cfg,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': show_active_iframe,
            'enable_reading_heartbeat': False,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/html_ai.html', ctx)
