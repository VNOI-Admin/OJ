"""Resource handler for HTML/CSS/JS Web Design Projects with Reference Mockups, Media Assets, Rubric & Class Showcase."""

import json
import os
import posixpath
import zipfile

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse

from lms.forms.widgets import LmsMarkdownWidget, LmsMonacoEditorWidget
from lms.models import (
    Attempt,
    GradeEntry,
    PeerReviewAssignment,
    PeerReviewConfig,
    Rubric,
    WebProjectAsset,
)
from lms.permissions import get_profile, get_user_department_ids
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config
from lms.services.rubric_matrix import build_rubric_matrix
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import save_web_project_media_asset


def _visible_rubrics_for_user(user):
    if not user or not user.is_authenticated:
        return Rubric.objects.none()
    if user.is_superuser:
        return Rubric.objects.all().order_by('-id')
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return Rubric.objects.filter(q).distinct().order_by('-id')


def _extract_starter_files_from_upload(uploaded_file):
    """Extract optional teacher starter code (index.html, style.css, script.js) from a single file or .zip."""
    if not uploaded_file:
        return {}
    if int(getattr(uploaded_file, 'size', 0) or 0) > 2 * 1024 * 1024:
        raise ValidationError('Tệp code mẫu vượt quá 2 MB.')
    orig = os.path.basename(getattr(uploaded_file, 'name', '') or '')
    ext = os.path.splitext(orig)[1].lower()
    result = {}

    if ext in ('.html', '.htm'):
        result['starter_html'] = uploaded_file.read(512 * 1024).decode('utf-8', errors='replace')
    elif ext == '.css':
        result['starter_css'] = uploaded_file.read(512 * 1024).decode('utf-8', errors='replace')
    elif ext == '.js':
        result['starter_js'] = uploaded_file.read(512 * 1024).decode('utf-8', errors='replace')
    elif ext == '.zip':
        uploaded_file.seek(0)
        if not zipfile.is_zipfile(uploaded_file):
            raise ValidationError('Tệp .zip code mẫu không hợp lệ.')
        uploaded_file.seek(0)
        with zipfile.ZipFile(uploaded_file, 'r') as zf:
            html_cands, css_cands, js_cands = [], [], []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                norm = posixpath.normpath(info.filename.replace('\\', '/')).lstrip('/')
                if not norm or norm.startswith('..') or '/../' in f'/{norm}/' or norm.startswith('__MACOSX/'):
                    continue
                if info.file_size > 512 * 1024:
                    continue
                e = os.path.splitext(norm)[1].lower()
                if e in ('.html', '.htm'):
                    html_cands.append((0 if os.path.basename(norm).lower() == 'index.html' else 1, norm.count('/'), info))
                elif e == '.css':
                    css_cands.append((0 if os.path.basename(norm).lower() == 'style.css' else 1, norm.count('/'), info))
                elif e == '.js':
                    js_cands.append((0 if os.path.basename(norm).lower() == 'script.js' else 1, norm.count('/'), info))
            if html_cands:
                html_cands.sort(key=lambda x: (x[0], x[1]))
                result['starter_html'] = zf.read(html_cands[0][2])[:512 * 1024].decode('utf-8', errors='replace')
            if css_cands:
                css_cands.sort(key=lambda x: (x[0], x[1]))
                result['starter_css'] = zf.read(css_cands[0][2])[:512 * 1024].decode('utf-8', errors='replace')
            if js_cands:
                js_cands.sort(key=lambda x: (x[0], x[1]))
                result['starter_js'] = zf.read(js_cands[0][2])[:512 * 1024].decode('utf-8', errors='replace')
    else:
        raise ValidationError('Code mẫu chỉ hỗ trợ tệp .html, .css, .js hoặc gói .zip.')
    return result


class WebProjectResourceForm(forms.Form):
    prompt_body = forms.CharField(
        widget=LmsMarkdownWidget(
            rows=6,
            placeholder='Mô tả yêu cầu bài tập thiết kế web (bố cục, màu sắc, thành phần HTML/CSS, tiêu chí đánh giá)...',
        ),
        required=False,
        label='Yêu cầu đề bài & Hướng dẫn thiết kế',
    )
    rubric = forms.ModelChoiceField(
        queryset=Rubric.objects.none(),
        required=False,
        label='Bảng tiêu chí chấm điểm (Rubric)',
        empty_label='-- Chọn Rubric chấm điểm (tùy chọn) --',
    )
    allow_js = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép học sinh viết thêm tệp script.js',
    )
    allow_student_assets = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép học sinh tự tải ảnh / âm thanh lên để chèn vào web',
    )
    allow_audio_assets = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép định dạng âm thanh (.mp3, .wav, .ogg, .m4a)',
    )
    max_asset_mb = forms.IntegerField(
        min_value=1,
        max_value=20,
        initial=2,
        required=False,
        label='Giới hạn dung lượng mỗi tệp ảnh/âm thanh của HS (MB)',
    )
    max_total_asset_mb = forms.IntegerField(
        min_value=1,
        max_value=50,
        initial=10,
        required=False,
        label='Tổng dung lượng tài nguyên tối đa / học sinh / bài (MB)',
    )
    enable_class_showcase = forms.BooleanField(
        required=False,
        initial=False,
        label='Mở mặc định Phòng trưng bày sản phẩm cho cả lớp xem (Class Showcase)',
    )
    showcase_allow_code = forms.BooleanField(
        required=False,
        initial=False,
        label='Cho phép bạn cùng lớp xem mã nguồn trong Phòng trưng bày',
    )
    max_attempts = forms.IntegerField(
        min_value=0,
        max_value=50,
        initial=0,
        required=False,
        label='Số lần nộp bài tối đa (0 = không giới hạn)',
    )
    enable_starter_code = forms.BooleanField(
        required=False,
        initial=False,
        label='Cung cấp Code mẫu / Code khung khởi tạo sẵn cho học sinh (bỏ tích để học sinh gõ trống từ đầu)',
    )
    starter_package = forms.FileField(
        required=False,
        label='Nạp tệp code mẫu từ máy (.html, .css, .js hoặc .zip chứa index.html + style.css + script.js)',
    )
    starter_html = forms.CharField(
        required=False,
        widget=LmsMonacoEditorWidget(
            language='html',
            height=260,
            filename='index.html',
            attrs={'placeholder': 'Mã HTML khởi tạo cho học sinh (để trống nếu không cấp code mẫu)...'},
        ),
        label='Code mẫu index.html',
    )
    starter_css = forms.CharField(
        required=False,
        widget=LmsMonacoEditorWidget(
            language='css',
            height=220,
            filename='style.css',
            attrs={'placeholder': 'Mã CSS khởi tạo cho học sinh (tùy chọn)...'},
        ),
        label='Code mẫu style.css',
    )
    starter_js = forms.CharField(
        required=False,
        widget=LmsMonacoEditorWidget(
            language='javascript',
            height=180,
            filename='script.js',
            attrs={'placeholder': 'Mã JavaScript khởi tạo cho học sinh (tùy chọn)...'},
        ),
        label='Code mẫu script.js (tùy chọn)',
    )

    def __init__(self, *args, user=None, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['rubric'].queryset = _visible_rubrics_for_user(user)
        self.fields['rubric'].widget.attrs.update({
            'data-lms-select': '1',
            'data-placeholder': '-- Tìm và chọn Rubric chấm bài... --',
        })

    def clean_starter_package(self):
        pkg = self.cleaned_data.get('starter_package')
        if pkg:
            # Validate format & size during form validation instead of crashing inside on_save
            _extract_starter_files_from_upload(pkg)
            if hasattr(pkg, 'seek'):
                pkg.seek(0)
        return pkg


@register_handler
class WebProjectHandler(BaseResourceHandler):
    code = 'web_project'
    label = 'Bài tập Thiết kế Web (HTML/CSS/JS)'
    description = 'Dự án thực hành thiết kế web có hình mẫu, Rubric chấm bài, trình soạn thảo Monaco HTML/CSS (ẩn code mẫu), quản lý ảnh/âm thanh riêng biệt, chia sẻ trưng bày lớp & chấm chéo.'
    category = 'assessment'
    icon = 'fa-html5'
    color = '#ea580c'

    supports_timer = False
    supports_attempts = True
    supports_anti_cheat = False
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return WebProjectResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        payload = (ver.payload or {}) if ver else {}
        s_html = payload.get('starter_html', '')
        s_css = payload.get('starter_css', '')
        s_js = payload.get('starter_js', '')
        return {
            'prompt_body': payload.get('prompt_body', ''),
            'rubric': cfg.get('rubric_id') or None,
            'allow_js': bool(cfg.get('allow_js', True)),
            'allow_student_assets': bool(cfg.get('allow_student_assets', True)),
            'allow_audio_assets': bool(cfg.get('allow_audio_assets', True)),
            'max_asset_mb': int(cfg.get('max_asset_mb', 2)),
            'max_total_asset_mb': int(cfg.get('max_total_asset_mb', 10)),
            'enable_class_showcase': bool(cfg.get('enable_class_showcase', False)),
            'showcase_allow_code': bool(cfg.get('showcase_allow_code', False)),
            'max_attempts': int(cfg.get('max_attempts', 0)),
            'enable_starter_code': bool(s_html or s_css or s_js),
            'starter_html': s_html,
            'starter_css': s_css,
            'starter_js': s_js,
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        rubric_obj = cleaned_data.get('rubric')
        max_file_mb = max(1, min(20, int(cleaned_data.get('max_asset_mb') or 2)))
        max_total_mb = max(max_file_mb, min(50, int(cleaned_data.get('max_total_asset_mb') or 10)))

        cfg = dict(resource.config or {})
        cfg.update({
            'rubric_id': rubric_obj.id if rubric_obj else None,
            'allow_js': bool(cleaned_data.get('allow_js', True)),
            'allow_student_assets': bool(cleaned_data.get('allow_student_assets', True)),
            'allow_audio_assets': bool(cleaned_data.get('allow_audio_assets', True)),
            'max_asset_mb': max_file_mb,
            'max_total_asset_mb': max_total_mb,
            'enable_class_showcase': bool(cleaned_data.get('enable_class_showcase', False)),
            'showcase_allow_code': bool(cleaned_data.get('showcase_allow_code', False)),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner

        # Process optional multi-file teacher uploads: reference_images & shared_assets
        if uploaded_files is not None:
            ref_files = uploaded_files.getlist('reference_images') if hasattr(uploaded_files, 'getlist') else []
            existing_refs = list(
                WebProjectAsset.objects.filter(resource=resource, scope='teacher_reference')
                .values_list('logical_name', flat=True)
            )
            for f in ref_files[:10]:
                meta = save_web_project_media_asset(
                    f,
                    subdir=os.path.join('web_projects', f'res_{resource.id}', 'reference'),
                    allow_audio=False,
                    max_file_bytes=8 * 1024 * 1024,
                    existing_names=existing_refs,
                )
                existing_refs.append(meta['logical_name'])
                WebProjectAsset.objects.create(
                    scope='teacher_reference',
                    asset_kind=meta['asset_kind'],
                    resource=resource,
                    owner=profile,
                    logical_name=meta['logical_name'],
                    original_filename=meta['original_filename'],
                    file_path=meta['file_path'],
                    mime_type=meta['mime_type'],
                    size_bytes=meta['size_bytes'],
                )

            shared_files = uploaded_files.getlist('shared_assets') if hasattr(uploaded_files, 'getlist') else []
            existing_shared = list(
                WebProjectAsset.objects.filter(resource=resource, scope='teacher_shared')
                .values_list('logical_name', flat=True)
            )
            for f in shared_files[:20]:
                meta = save_web_project_media_asset(
                    f,
                    subdir=os.path.join('web_projects', f'res_{resource.id}', 'shared'),
                    allow_audio=True,
                    max_file_bytes=15 * 1024 * 1024,
                    existing_names=existing_shared,
                )
                existing_shared.append(meta['logical_name'])
                WebProjectAsset.objects.create(
                    scope='teacher_shared',
                    asset_kind=meta['asset_kind'],
                    resource=resource,
                    owner=profile,
                    logical_name=meta['logical_name'],
                    original_filename=meta['original_filename'],
                    file_path=meta['file_path'],
                    mime_type=meta['mime_type'],
                    size_bytes=meta['size_bytes'],
                )

        # Resolve optional teacher starter code (file upload overrides or merges with Monaco inputs)
        starter_pkg = cleaned_data.get('starter_package') or (uploaded_files.get('starter_package') if uploaded_files else None)
        enable_starter = bool(cleaned_data.get('enable_starter_code') or starter_pkg)
        starter_html = ''
        starter_css = ''
        starter_js = ''
        if enable_starter:
            starter_html = cleaned_data.get('starter_html') or ''
            starter_css = cleaned_data.get('starter_css') or ''
            starter_js = cleaned_data.get('starter_js') or ''
            if starter_pkg:
                extracted = _extract_starter_files_from_upload(starter_pkg)
                if extracted.get('starter_html'):
                    starter_html = extracted['starter_html']
                if extracted.get('starter_css'):
                    starter_css = extracted['starter_css']
                if extracted.get('starter_js'):
                    starter_js = extracted['starter_js']

        return resource.create_new_version(
            payload={
                'prompt_body': cleaned_data.get('prompt_body', ''),
                'starter_html': starter_html,
                'starter_css': starter_css,
                'starter_js': starter_js,
                'rubric_id': rubric_obj.id if rubric_obj else None,
            },
            config_snapshot=cfg,
            changelog='Cập nhật bài tập Thiết kế Web (HTML/CSS/JS)',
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

        prompt_body = payload.get('prompt_body', '')
        starter_html = payload.get('starter_html') or ''
        starter_css = payload.get('starter_css') or ''
        starter_js = payload.get('starter_js') or ''

        # Reference mockups & teacher shared assets (from Resource)
        ref_assets = list(
            WebProjectAsset.objects.filter(resource=course_item.resource, scope='teacher_reference')
            .order_by('id')
        )
        shared_assets = list(
            WebProjectAsset.objects.filter(resource=course_item.resource, scope='teacher_shared')
            .order_by('logical_name', 'id')
        )

        # Student's isolated assets (shared with teammates in the same task_group when group mode is enabled)
        student_assets = []
        if profile and is_real_item and not preview_mode:
            if group_mode and task_grp:
                team_pids = [m.profile_id for m in (group_ctx.get('group_members') or [])] or [profile.id]
                student_assets = list(
                    WebProjectAsset.objects.filter(
                        course_item=course_item, owner_id__in=team_pids, scope='student_upload',
                    ).order_by('logical_name', 'id')
                )
            else:
                student_assets = list(
                    WebProjectAsset.objects.filter(
                        course_item=course_item, owner=profile, scope='student_upload',
                    ).order_by('logical_name', 'id')
                )

        from lms.views.web_project import sign_web_asset_token

        def _serialize_asset(a):
            tok = sign_web_asset_token(a.id, request.user.id) if request.user.is_authenticated else ''
            base_url = reverse('lms:web_project_asset', args=[a.id])
            return {
                'id': a.id,
                'scope': a.scope,
                'asset_kind': a.asset_kind,
                'logical_name': a.logical_name,
                'virtual_path': a.virtual_path,
                'size_bytes': a.size_bytes,
                'size_kb': a.size_kb,
                'url': f'{base_url}?tok={tok}' if tok else base_url,
            }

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

        # Rubric resolution: CourseItem's PeerReviewConfig.rubric takes priority, fallback to Resource's rubric_id
        peer_cfg = (
            PeerReviewConfig.objects.filter(course_item=course_item).select_related('rubric').first()
            if is_real_item else None
        )
        active_rubric = None
        if peer_cfg and peer_cfg.rubric_id:
            active_rubric = peer_cfg.rubric
        elif cfg.get('rubric_id'):
            active_rubric = Rubric.objects.filter(pk=cfg['rubric_id']).first()
            # Auto-link resource rubric into PeerReviewConfig when a real CourseItem exists so split-screen grading works seamlessly!
            if active_rubric and is_real_item and peer_cfg is None:
                peer_cfg, _ = PeerReviewConfig.objects.get_or_create(
                    course_item=course_item,
                    defaults={'rubric': active_rubric, 'is_enabled': False},
                )
            elif active_rubric and is_real_item and peer_cfg and not peer_cfg.rubric_id:
                peer_cfg.rubric = active_rubric
                peer_cfg.save(update_fields=['rubric'])

        rubric_matrix = build_rubric_matrix(active_rubric) if active_rubric else None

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
        showcase_enabled = bool(cfg.get('enable_class_showcase', False))
        showcase_allow_code = bool(cfg.get('showcase_allow_code', False))

        # Initial Web Studio files: populate ONLY when teacher explicitly provided starter code; else None (100% blank)
        initial_files = {}
        if starter_html.strip():
            initial_files['index.html'] = starter_html
        if starter_css.strip():
            initial_files['style.css'] = starter_css
        if starter_js.strip() and cfg.get('allow_js', True):
            initial_files['script.js'] = starter_js

        ws_asset_config = {
            'sharedAssets': [_serialize_asset(a) for a in shared_assets],
            'studentAssets': [_serialize_asset(a) for a in student_assets],
            'allowStudentUpload': bool(cfg.get('allow_student_assets', True) and is_real_item and not preview_mode),
            'allowStudentUploadConfigured': bool(cfg.get('allow_student_assets', True)),
            'isPreviewMode': bool(preview_mode),
            'allowAudio': bool(cfg.get('allow_audio_assets', True)),
            'maxFileMb': int(cfg.get('max_asset_mb', 2)),
            'maxTotalMb': int(cfg.get('max_total_asset_mb', 10)),
            'uploadUrl': reverse('lms:api_web_project_upload_asset', args=[course_item.id]) if is_real_item else '',
            'deleteUrlTemplate': reverse('lms:api_web_project_delete_asset', args=[0]),
        }

        ctx = {
            'title': course_item.display_title,
            'handler': self,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'prompt_html': render_lms_shortcodes(prompt_body, request.user, course_item.classroom),
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'item_config': cfg,
            'ref_assets': ref_assets,
            'shared_assets': shared_assets,
            'student_assets': student_assets,
            'ws_asset_config_json': json.dumps(ws_asset_config, ensure_ascii=False).replace('<', '\\u003c'),
            'initial_files_json': json.dumps(initial_files, ensure_ascii=False).replace('<', '\\u003c') if initial_files else 'null',
            'my_attempts': my_attempts,
            'max_attempts': max_attempts,
            'attempts_used': attempts_used,
            'can_submit_new': can_submit_new,
            'latest_attempt': my_attempts[0] if my_attempts else None,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'is_staff_view': staff_view,
            'peer_cfg': peer_cfg,
            'rubric_matrix': rubric_matrix,
            'peer_feedbacks': peer_feedbacks,
            'my_peer_assignments': my_peer_assignments,
            'showcase_enabled': showcase_enabled,
            'showcase_allow_code': showcase_allow_code,
            'group_audit_summary': group_audit_summary,
            'nav_tab': ['lms'],
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/web_project.html', ctx)
