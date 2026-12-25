"""Lightweight LMS Coding Exercise Handler (`code_exercise`).

Lets teachers create quick programming exercises directly inside LMS without creating a CSOJ judge Problem:
  - Concise Markdown + LaTeX problem statement
  - Teacher chooses the programming language (Python, C++, C, JavaScript, Java, Pascal, SQL, C#, Go, Rust, PHP, Bash)
    and Monaco Editor automatically opens in that exact language (with optional language lock)
  - Optional 1, 2 (or more) sample test cases (Input / Expected Output) for local Try-Run (F9) inside Monaco IDE
  - Optional starter code (blank by default if left empty)
  - Students code and submit directly into LMS Attempts (NO CSOJ judge submission required)
  - Teachers review & grade via Split-Screen Code Review + optional 2D Rubric & Peer Review
"""

import json

from django import forms
from django.shortcuts import render

from lms.forms.widgets import LmsMarkdownWidget
from lms.models import Attempt, GradeEntry, PeerReviewAssignment, PeerReviewConfig
from lms.permissions import get_profile
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config, get_or_create_attempt
from lms.services.shortcodes import render_lms_shortcodes


CODE_EXERCISE_LANGUAGE_CHOICES = [
    ('python', 'Python 3 (.py)'),
    ('cpp', 'C++ (.cpp)'),
    ('c', 'C (.c)'),
    ('javascript', 'JavaScript / Node.js (.js)'),
    ('pascal', 'Pascal (.pas)'),
    ('java', 'Java (.java)'),
    ('sql', 'SQL (.sql)'),
    ('csharp', 'C# (.cs)'),
    ('go', 'Go (.go)'),
    ('rust', 'Rust (.rs)'),
    ('php', 'PHP (.php)'),
    ('shell', 'Bash / Shell (.sh)'),
]

CODE_EXERCISE_LANG_META = {
    'python': {'label': 'Python 3', 'ext': 'py', 'runnable': True},
    'cpp': {'label': 'C++', 'ext': 'cpp', 'runnable': True},
    'c': {'label': 'C', 'ext': 'c', 'runnable': True},
    'javascript': {'label': 'JavaScript', 'ext': 'js', 'runnable': True},
    'pascal': {'label': 'Pascal', 'ext': 'pas', 'runnable': False},
    'java': {'label': 'Java', 'ext': 'java', 'runnable': False},
    'sql': {'label': 'SQL', 'ext': 'sql', 'runnable': False},
    'csharp': {'label': 'C#', 'ext': 'cs', 'runnable': False},
    'go': {'label': 'Go', 'ext': 'go', 'runnable': False},
    'rust': {'label': 'Rust', 'ext': 'rs', 'runnable': False},
    'php': {'label': 'PHP', 'ext': 'php', 'runnable': False},
    'shell': {'label': 'Bash / Shell', 'ext': 'sh', 'runnable': False},
}

VALID_CODE_LANGS = frozenset(CODE_EXERCISE_LANG_META.keys())


def get_code_lang_meta(lang_code):
    code = str(lang_code or 'python').strip().lower()
    if code not in CODE_EXERCISE_LANG_META:
        code = 'python'
    meta = dict(CODE_EXERCISE_LANG_META[code])
    meta['code'] = code
    return meta


def parse_extra_samples(raw_json):
    """Safely parse optional extra sample test cases JSON `[{"name":..., "input":..., "expected":...}]`."""
    raw = str(raw_json or '').strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    out = []
    for idx, item in enumerate(parsed[:10], start=1):
        if not isinstance(item, dict):
            continue
        inp = str(item.get('input', '') or '')
        exp = str(item.get('expected', item.get('output', '')) or '')
        if not inp.strip() and not exp.strip():
            continue
        out.append({
            'name': str(item.get('name') or f'Sample {idx}').strip()[:40],
            'input': inp,
            'expected': exp,
            'is_sample': True,
        })
    return out


class CodeExerciseResourceForm(forms.Form):
    programming_language = forms.ChoiceField(
        choices=CODE_EXERCISE_LANGUAGE_CHOICES,
        initial='python',
        label='Ngôn ngữ lập trình mặc định (Editor sẽ bật sẵn ngôn ngữ này)',
    )
    lock_language = forms.BooleanField(
        required=False,
        initial=True,
        label='Khóa đúng ngôn ngữ đã chọn (học sinh không đổi sang ngôn ngữ khác)',
    )
    prompt_body = forms.CharField(
        widget=LmsMarkdownWidget(
            rows=6,
            placeholder='Nhập đề bài lập trình ngắn gọn (yêu cầu, dữ liệu vào/ra, ví dụ; hỗ trợ Markdown & LaTeX $...$ / ~...~)...',
        ),
        required=True,
        label='Đề bài lập trình ngắn gọn (Markdown + LaTeX)',
    )
    io_mode = forms.ChoiceField(
        choices=[
            ('stdio', 'Standard IO (nhập từ bàn phím / in ra màn hình)'),
            ('file', 'File IO (đọc/ghi tệp .INP / .OUT)'),
        ],
        initial='stdio',
        required=False,
        label='Kiểu dữ liệu vào/ra (I/O)',
    )
    input_file = forms.CharField(
        max_length=64,
        required=False,
        initial='input.txt',
        label='Tên tệp Input (nếu dùng File IO)',
    )
    output_file = forms.CharField(
        max_length=64,
        required=False,
        initial='output.txt',
        label='Tên tệp Output (nếu dùng File IO)',
    )
    sample1_input = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Ví dụ:\n3 5'}),
        required=False,
        label='Test mẫu 1 — Dữ liệu vào (Input)',
    )
    sample1_output = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Ví dụ:\n8'}),
        required=False,
        label='Test mẫu 1 — Kết quả mong đợi (Output)',
    )
    sample2_input = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Ví dụ:\n10 -4'}),
        required=False,
        label='Test mẫu 2 — Dữ liệu vào (Input — tùy chọn)',
    )
    sample2_output = forms.CharField(
        widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Ví dụ:\n6'}),
        required=False,
        label='Test mẫu 2 — Kết quả mong đợi (Output — tùy chọn)',
    )
    extra_samples_json = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 2,
            'placeholder': 'Tùy chọn thêm Test 3, 4... dạng JSON: [{"name":"Sample 3","input":"...","expected":"..."}]',
        }),
        required=False,
        label='Thêm test mẫu mở rộng (JSON — tùy chọn)',
    )
    starter_code = forms.CharField(
        widget=forms.Textarea(attrs={
            'rows': 5,
            'style': 'font-family:monospace; font-size:13px;',
            'placeholder': '(Tùy chọn) Dán khung code mẫu ban đầu cho học sinh. Để trống nếu muốn học sinh tự gõ từ đầu.',
        }),
        required=False,
        label='Mã nguồn gợi ý ban đầu — Starter Code (tùy chọn)',
    )
    allow_try_run = forms.BooleanField(
        required=False,
        initial=True,
        label='Cho phép học sinh Chạy thử (F9) trên trình soạn thảo (hỗ trợ Python, C++, C, JS)',
    )
    suggested_minutes = forms.IntegerField(
        min_value=0,
        max_value=240,
        initial=0,
        required=False,
        label='Thời gian làm bài gợi ý (phút, 0 = không giới hạn)',
    )
    max_attempts = forms.IntegerField(
        min_value=0,
        max_value=50,
        initial=0,
        required=False,
        label='Số lần nộp tối đa (0 = không giới hạn)',
    )

    def clean_extra_samples_json(self):
        raw = (self.cleaned_data.get('extra_samples_json') or '').strip()
        if not raw:
            return ''
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise forms.ValidationError(f'JSON test mẫu mở rộng không hợp lệ: {exc}')
        if not isinstance(parsed, list):
            raise forms.ValidationError('Test mẫu mở rộng phải là một mảng JSON `[...]`.')
        return raw


@register_handler
class CodeExerciseHandler(BaseResourceHandler):
    code = 'code_exercise'
    label = 'Bài tập Lập trình nhanh (LMS IDE)'
    description = (
        'Đề bài lập trình ngắn gọn kèm 1–2 test mẫu và ngôn ngữ lập trình chỉ định; '
        'học sinh gõ code ngay trong Monaco IDE và nộp thẳng về LMS (không cần chấm trên máy chấm CSOJ).'
    )
    category = 'assessment'
    icon = 'fa-terminal'
    color = '#0d9488'

    supports_timer = True
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return CodeExerciseResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        payload = (ver.payload or {}) if ver else {}
        samples = list(payload.get('samples') or [])
        s1 = samples[0] if len(samples) >= 1 else {}
        s2 = samples[1] if len(samples) >= 2 else {}
        extras = samples[2:] if len(samples) > 2 else []
        return {
            'programming_language': payload.get('programming_language') or cfg.get('programming_language') or 'python',
            'lock_language': bool(cfg.get('lock_language', True)),
            'prompt_body': payload.get('prompt_body', ''),
            'io_mode': payload.get('io_mode') or cfg.get('io_mode') or 'stdio',
            'input_file': payload.get('input_file') or 'input.txt',
            'output_file': payload.get('output_file') or 'output.txt',
            'sample1_input': s1.get('input', ''),
            'sample1_output': s1.get('expected', ''),
            'sample2_input': s2.get('input', ''),
            'sample2_output': s2.get('expected', ''),
            'extra_samples_json': json.dumps(extras, ensure_ascii=False, indent=2) if extras else '',
            'starter_code': payload.get('starter_code', ''),
            'allow_try_run': bool(cfg.get('allow_try_run', True)),
            'suggested_minutes': int(cfg.get('suggested_minutes') or 0),
            'max_attempts': int(cfg.get('max_attempts') or 0),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        lang = str(cleaned_data.get('programming_language') or 'python').strip().lower()
        if lang not in VALID_CODE_LANGS:
            lang = 'python'

        samples = []
        s1_in = (cleaned_data.get('sample1_input') or '')
        s1_out = (cleaned_data.get('sample1_output') or '')
        if s1_in.strip() or s1_out.strip():
            samples.append({'name': 'Sample 1', 'input': s1_in, 'expected': s1_out, 'is_sample': True})

        s2_in = (cleaned_data.get('sample2_input') or '')
        s2_out = (cleaned_data.get('sample2_output') or '')
        if s2_in.strip() or s2_out.strip():
            samples.append({'name': 'Sample 2', 'input': s2_in, 'expected': s2_out, 'is_sample': True})

        for idx, ex in enumerate(parse_extra_samples(cleaned_data.get('extra_samples_json')), start=len(samples) + 1):
            ex['name'] = ex.get('name') or f'Sample {idx}'
            samples.append(ex)

        io_mode = cleaned_data.get('io_mode') or 'stdio'
        if io_mode not in ('stdio', 'file'):
            io_mode = 'stdio'

        cfg = dict(resource.config or {})
        cfg.update({
            'programming_language': lang,
            'lock_language': bool(cleaned_data.get('lock_language', True)),
            'io_mode': io_mode,
            'allow_try_run': bool(cleaned_data.get('allow_try_run', True)),
            'suggested_minutes': int(cleaned_data.get('suggested_minutes') or 0),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
        })
        resource.config = cfg
        resource.save(update_fields=['config', 'updated_at'])

        payload = {
            'programming_language': lang,
            'prompt_body': cleaned_data.get('prompt_body', ''),
            'io_mode': io_mode,
            'input_file': (cleaned_data.get('input_file') or 'input.txt').strip()[:64],
            'output_file': (cleaned_data.get('output_file') or 'output.txt').strip()[:64],
            'samples': samples,
            'starter_code': cleaned_data.get('starter_code') or '',
        }

        profile = getattr(user, 'profile', None) if user else resource.owner
        lang_lbl = get_code_lang_meta(lang)['label']
        return resource.create_new_version(
            payload=payload,
            config_snapshot=cfg,
            changelog=f'Bài tập lập trình ({lang_lbl}, {len(samples)} test mẫu)',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.services.group_tasks import (
            get_group_audit_summary,
            get_group_task_student_context,
            is_group_task,
        )
        from lms.services.preview import resolve_player_preview_state
        from lms.services.rubric_matrix import build_rubric_matrix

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

        lang_code = payload.get('programming_language') or cfg.get('programming_language') or 'python'
        lang_meta = get_code_lang_meta(lang_code)
        lock_language = bool(cfg.get('lock_language', True))
        allow_try_run = bool(cfg.get('allow_try_run', True)) and lang_meta['runnable']
        samples = list(payload.get('samples') or [])
        starter_code = payload.get('starter_code') or ''
        io_mode = payload.get('io_mode') or cfg.get('io_mode') or 'stdio'
        input_file = payload.get('input_file') or 'input.txt'
        output_file = payload.get('output_file') or 'output.txt'

        if group_mode and task_grp and not preview_mode and not staff_view:
            my_attempts = list(group_ctx.get('group_attempts') or [])
        else:
            my_attempts = (
                list(Attempt.objects.filter(course_item=course_item, profile=profile).order_by('-attempt_number'))
                if (profile and is_real_item and not preview_mode) else []
            )
        submitted_attempts = [a for a in my_attempts if a.status != 'in_progress']
        active_attempt = next((a for a in my_attempts if a.status == 'in_progress' and (not group_mode or (profile and a.profile_id == profile.id))), None)

        max_attempts = int(cfg.get('max_attempts') or 0)
        attempts_used = len(submitted_attempts)
        has_locked = any(a.status == 'locked' for a in my_attempts)
        group_can_submit = group_ctx.get('group_can_submit', True) if (group_mode and not preview_mode and not staff_view) else True
        can_submit_new = bool(preview_mode or (group_can_submit and (not has_locked) and (max_attempts == 0 or attempts_used < max_attempts)))

        # Create/resume timed in_progress Attempt if time_limit_minutes > 0
        time_limit = int(cfg.get('time_limit_minutes') or 0)
        if not staff_view and not preview_mode and is_real_item and profile and time_limit > 0 and can_submit_new:
            if not active_attempt:
                active_attempt, _err = get_or_create_attempt(course_item, profile, force_new=False)
                if active_attempt and active_attempt.status == 'expired':
                    active_attempt = None

        grade_entry = (
            GradeEntry.objects.filter(course_item=course_item, profile=profile).first()
            if (profile and is_real_item and not preview_mode) else None
        )

        # Pre-fill editor with student's/group's latest submitted code (if retrying) or teacher's starter code (blank if none)
        latest_submitted = submitted_attempts[0] if submitted_attempts else None
        initial_code = ''
        if latest_submitted and isinstance(latest_submitted.answers, dict):
            initial_code = latest_submitted.answers.get('text_answer') or ''
        if not initial_code:
            initial_code = starter_code

        all_submissions = []
        if staff_view and is_real_item:
            all_submissions = list(
                Attempt.objects.filter(course_item=course_item)
                .select_related('profile__user', 'task_group')
                .order_by('-submitted_at', '-started_at', '-id')
            )

        peer_cfg = (
            PeerReviewConfig.objects.filter(course_item=course_item).select_related('rubric').first()
            if is_real_item else None
        )
        rubric_matrix = build_rubric_matrix(peer_cfg.rubric) if (peer_cfg and peer_cfg.rubric_id) else None
        my_peer_assignments = (
            list(
                PeerReviewAssignment.objects.filter(
                    course_item=course_item, reviewer=profile,
                ).order_by('status', 'anonymous_label', 'id')
            )
            if (is_real_item and not preview_mode and profile) else []
        )

        safe_samples_json = (
            json.dumps(samples, ensure_ascii=False)
            .replace('<', '\\u003c')
            .replace('>', '\\u003e')
            .replace('&', '\\u0026')
        )

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'version': version,
            'attempt': active_attempt,
            'prompt_html': render_lms_shortcodes(payload.get('prompt_body', ''), request.user, course_item.classroom),
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'item_config': cfg,
            'lang_meta': lang_meta,
            'lock_language': lock_language,
            'allow_try_run': allow_try_run,
            'samples': samples,
            'samples_json': safe_samples_json,
            'starter_code': starter_code,
            'initial_code': initial_code,
            'io_mode': io_mode,
            'input_file': input_file,
            'output_file': output_file,
            'lang_choices': CODE_EXERCISE_LANGUAGE_CHOICES,
            'my_attempts': submitted_attempts,
            'max_attempts': max_attempts,
            'attempts_used': attempts_used,
            'can_submit_new': can_submit_new,
            'grade_entry': grade_entry,
            'all_submissions': all_submissions,
            'rubric_matrix': rubric_matrix,
            'my_peer_assignments': my_peer_assignments,
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/code_exercise.html', ctx)
