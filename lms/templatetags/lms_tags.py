"""Django/Jinja2 template helpers exposing canonical LMS RBAC checks and smart site-wide breadcrumbs."""

from datetime import date, datetime
import json
from zoneinfo import ZoneInfo

from django import template
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django_jinja import library

from lms.permissions import is_lms_admin, is_lms_teacher

register = template.Library()

VN_TIMEZONE_NAME = 'Asia/Ho_Chi_Minh'
VN_TZ = ZoneInfo(VN_TIMEZONE_NAME)


def to_vn_datetime(value):
    """Convert any aware/naive datetime to Asia/Ho_Chi_Minh (+07:00); pass pure date through."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            return value.astimezone(VN_TZ)
        return value.replace(tzinfo=VN_TZ)
    return value


def format_vn_datetime(value, fmt='%d/%m/%Y %H:%M', empty=''):
    """Format a datetime/date strictly in Asia/Ho_Chi_Minh (+07:00)."""
    dt = to_vn_datetime(value)
    if dt is None:
        return empty
    if isinstance(dt, (datetime, date)):
        return dt.strftime(fmt)
    return str(dt)


@library.filter
@register.filter(name='lms_dt')
def lms_dt(value, fmt='%d/%m/%Y %H:%M', empty=''):
    """Template filter: always render datetimes in Asia/Ho_Chi_Minh (+07:00), never raw UTC."""
    return format_vn_datetime(value, fmt=fmt, empty=empty)


@library.filter
@register.filter(name='lms_t')
def lms_t(value):
    """Translate a dynamic DB/choice string via Django gettext without Jinja2 %-formatting."""
    if not value:
        return value
    return _(str(value))


@library.global_function
def lms_is_teacher(user):
    return is_lms_teacher(user)


@library.global_function
def lms_is_admin(user):
    return is_lms_admin(user)


@library.global_function
def lms_html_ai_prompt_template():
    from lms.services.ai_prompts import get_prompt_template_body
    return get_prompt_template_body('html_ai_resource')


@library.global_function
def lms_html_ai_prompt_template_json():
    """Return HTML-safe JSON string literal for embedding the DB-managed HTML+JS AI prompt into <script>."""
    return lms_ai_prompt_template_json('html_ai_resource')


@library.global_function
def lms_ai_prompt_template_json(code):
    """Return HTML-safe JSON string literal for embedding any DB-managed AI prompt into <script>."""
    from lms.services.ai_prompts import get_prompt_template_body
    raw = json.dumps(get_prompt_template_body(code), ensure_ascii=False)
    safe = raw.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return mark_safe(safe)


@library.global_function
def lms_pending_peer_count(user):
    if not user or not user.is_authenticated:
        return 0
    profile = getattr(user, 'profile', None)
    if not profile:
        return 0
    from lms.models import PeerReviewAssignment
    return PeerReviewAssignment.objects.filter(reviewer=profile, status='assigned').count()


@library.filter
def lms_md(text):
    """Render block Markdown + LaTeX safely for LMS viewers."""
    from lms.services.markdown_render import render_lms_markdown
    rendered = render_lms_markdown(text, inline=False)
    if not rendered:
        return mark_safe('')
    return mark_safe(f'<div class="lms-md-body">{rendered}</div>')


@library.filter
def lms_md_inline(text):
    """Render inline Markdown + LaTeX safely (for MCQ choices, True/False statements, headings)."""
    from lms.services.markdown_render import render_lms_markdown
    rendered = render_lms_markdown(text, inline=True)
    if not rendered:
        return mark_safe('')
    return mark_safe(f'<span class="lms-md-inline">{rendered}</span>')


@library.filter
def lms_md_excerpt(text, max_chars=160):
    """Truncate Markdown + LaTeX WITHOUT slicing mid-formula, then render inline HTML."""
    from lms.services.markdown_render import render_lms_markdown_excerpt
    rendered = render_lms_markdown_excerpt(text, max_chars=int(max_chars or 160))
    if not rendered:
        return mark_safe('')
    return mark_safe(f'<span class="lms-md-inline">{rendered}</span>')


@library.global_function
def lms_ide_runner_status(request):
    """Return authoritative Try-Run (F9) availability + live config for templates (CSOJ & LMS)."""
    from lms.models.ide import is_ide_runner_allowed_for_request

    allowed, reason, cfg = is_ide_runner_allowed_for_request(request)
    return {'allowed': allowed, 'reason': reason, 'cfg': cfg}


@library.global_function
def lms_problem_ide_meta(problem):
    """Return sample test cases JSON, I/O mode (Standard/File IO), and limits for any CSOJ Problem."""
    from lms.services.code_runner import extract_problem_samples

    samples, io_info = extract_problem_samples(problem)
    io_mode = io_info.get('io_mode', 'stdio')
    input_file = io_info.get('input_file', '')
    output_file = io_info.get('output_file', '')

    # Also consult judge.Problem.io_method dict/property if available
    try:
        io_method = getattr(problem, 'io_method', None)
        if isinstance(io_method, dict) and io_method.get('method') == 'file':
            io_mode = 'file'
            input_file = io_method.get('input') or input_file or 'input.txt'
            output_file = io_method.get('output') or output_file or 'output.txt'
    except Exception:
        pass

    raw_json = json.dumps(samples, ensure_ascii=False)
    safe_json = raw_json.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    mem_kb = getattr(problem, 'memory_limit', 0) or 0
    return {
        'samples_json': mark_safe(safe_json),
        'io_mode': io_mode,
        'input_file': input_file,
        'output_file': output_file,
        'time_limit': getattr(problem, 'time_limit', 1) or 1,
        'memory_limit_mb': int(round(mem_kb / 1024.0)) if mem_kb else 256,
    }


@library.global_function
def lms_breadcrumbs(
    request,
    title='',
    classroom=None,
    course=None,
    share=None,
    resource=None,
    quiz=None,
    rubric=None,
):
    """Build clickable location breadcrumbs + smart parent back-link for every LMS page automatically."""
    path = getattr(request, 'path', '') or '/lms/'
    user = getattr(request, 'user', None)
    is_auth = bool(user and user.is_authenticated)

    crumbs = [{'label': 'CSOJ', 'url': '/', 'icon': 'fa-globe'}]
    if is_auth:
        crumbs.append({'label': 'LMS', 'url': reverse('lms:dashboard'), 'icon': 'fa-graduation-cap'})

    if path == '/lms/' or path == '/lms':
        crumbs[-1]['url'] = None
        crumbs[-1]['label'] = _('Tổng quan LMS')
        return {'crumbs': crumbs, 'parent_url': '/', 'parent_label': 'CSOJ'}

    # Map top-level LMS sections automatically by URL prefix
    if path.startswith('/lms/go'):
        crumbs.append({'label': _('Vào bằng mã'), 'url': None})
    elif path.startswith('/lms/open/'):
        crumbs.append({'label': _('Vào bằng mã'), 'url': reverse('lms:open_code_portal')})
        if share is not None:
            if '/play/' in path or '/receipt/' in path:
                crumbs.append({'label': _('Mã %(code)s') % {'code': share.access_code}, 'url': reverse('lms:open_share_checkin', args=[share.access_code])})
                crumbs.append({'label': _('Kết quả') if '/receipt/' in path else share.display_title, 'url': None})
            else:
                crumbs.append({'label': f'{share.display_title} ({share.access_code})', 'url': None})
        else:
            crumbs.append({'label': title or _('Học liệu mở'), 'url': None})
    elif path.startswith('/lms/open-manage/'):
        if path == '/lms/open-manage/':
            crumbs.append({'label': _('Học liệu mở & QR'), 'url': None})
        else:
            crumbs.append({'label': _('Học liệu mở & QR'), 'url': reverse('lms:open_manage_dashboard')})
            if share is not None:
                crumbs.append({'label': f'[{share.access_code}] {share.display_title}', 'url': None})
            else:
                crumbs.append({'label': title or _('Chi tiết phiên mở'), 'url': None})
    elif path.startswith('/lms/classes/'):
        if path == '/lms/classes/':
            crumbs.append({'label': _('Lớp học'), 'url': None})
        else:
            crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
            if classroom is not None:
                cls_url = reverse('lms:classroom_detail', args=[classroom.code])
                if path == cls_url:
                    crumbs.append({'label': classroom.name, 'url': None})
                else:
                    crumbs.append({'label': classroom.name, 'url': cls_url})
                    if '/gradebook/' in path:
                        crumbs.append({'label': _('Sổ điểm tổng hợp'), 'url': None})
                    elif '/live-teach/' in path:
                        crumbs.append({'label': _('Dạy học trực tiếp'), 'url': None})
                    elif '/roster/' in path:
                        crumbs.append({'label': _('Thành viên & Nhóm'), 'url': None})
                    elif '/edit/' in path:
                        crumbs.append({'label': _('Sửa thông tin lớp'), 'url': None})
                    else:
                        crumbs.append({'label': title or _('Chi tiết'), 'url': None})
            else:
                crumbs.append({'label': title or _('Tạo lớp học mới'), 'url': None})
    elif path.startswith('/lms/builder/'):
        if classroom is not None:
            crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
            crumbs.append({'label': classroom.name, 'url': reverse('lms:classroom_detail', args=[classroom.code])})
            crumbs.append({'label': _('Soạn nội dung'), 'url': None})
        elif course is not None and getattr(course, 'is_blueprint', False):
            crumbs.append({'label': _('Khóa mẫu'), 'url': reverse('lms:blueprint_list')})
            crumbs.append({'label': course.title, 'url': None})
        else:
            crumbs.append({'label': _('Soạn nội dung'), 'url': None})
    elif path.startswith('/lms/play/') or path.startswith('/lms/a/'):
        if classroom is not None:
            crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
            crumbs.append({'label': classroom.name, 'url': reverse('lms:classroom_detail', args=[classroom.code])})
        crumbs.append({'label': title or _('Bài học'), 'url': None})
    elif path.startswith('/lms/library/'):
        if path == '/lms/library/':
            crumbs.append({'label': _('Kho học liệu'), 'url': None})
        else:
            crumbs.append({'label': _('Kho học liệu'), 'url': reverse('lms:library_list')})
            if resource is not None and path != reverse('lms:library_detail', args=[resource.id]):
                crumbs.append({'label': resource.title, 'url': reverse('lms:library_detail', args=[resource.id])})
            crumbs.append({'label': title or _('Chi tiết học liệu'), 'url': None})
    elif path.startswith('/lms/questions/'):
        if path == '/lms/questions/':
            crumbs.append({'label': _('Ngân hàng câu hỏi'), 'url': None})
        else:
            crumbs.append({'label': _('Ngân hàng câu hỏi'), 'url': reverse('lms:question_bank_list')})
            crumbs.append({'label': title or _('Biên tập câu hỏi'), 'url': None})
    elif path.startswith('/lms/quizzes/') or path.startswith('/lms/quiz/'):
        if path == '/lms/quizzes/':
            crumbs.append({'label': _('Đề kiểm tra'), 'url': None})
        else:
            crumbs.append({'label': _('Đề kiểm tra'), 'url': reverse('lms:quiz_list')})
            crumbs.append({'label': (quiz.title if quiz is not None else title) or _('Chi tiết đề'), 'url': None})
    elif path.startswith('/lms/rubrics/'):
        if path == '/lms/rubrics/':
            crumbs.append({'label': _('Rubric'), 'url': None})
        else:
            crumbs.append({'label': _('Rubric'), 'url': reverse('lms:rubric_list')})
            crumbs.append({'label': (rubric.title if rubric is not None else title) or _('Chi tiết Rubric'), 'url': None})
    elif path.startswith('/lms/peer-review/'):
        if path == '/lms/peer-review/inbox/':
            crumbs.append({'label': _('Chấm chéo'), 'url': None})
        else:
            if classroom is not None:
                crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
                crumbs.append({'label': classroom.name, 'url': reverse('lms:classroom_detail', args=[classroom.code])})
            else:
                crumbs.append({'label': _('Chấm chéo'), 'url': reverse('lms:peer_review_inbox')})
            crumbs.append({'label': title or _('Đánh giá chéo'), 'url': None})
    elif path.startswith('/lms/attempts/') or path.startswith('/lms/assignments/'):
        if classroom is not None:
            crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
            crumbs.append({'label': classroom.name, 'url': reverse('lms:classroom_detail', args=[classroom.code])})
        crumbs.append({'label': title or _('Xem & Chấm bài nộp'), 'url': None})
    elif path.startswith('/lms/blueprints/'):
        if path == '/lms/blueprints/':
            crumbs.append({'label': _('Khóa học mẫu'), 'url': None})
        else:
            crumbs.append({'label': _('Khóa học mẫu'), 'url': reverse('lms:blueprint_list')})
            crumbs.append({'label': title or _('Biên tập khóa mẫu'), 'url': None})
    elif path.startswith('/lms/org-hub/'):
        if path == '/lms/org-hub/':
            crumbs.append({'label': _('Danh mục LMS'), 'url': None})
        else:
            crumbs.append({'label': _('Danh mục LMS'), 'url': reverse('lms:organization_hub')})
            crumbs.append({'label': title or _('Cập nhật danh mục'), 'url': None})
    elif path.startswith('/lms/data/'):
        if path == '/lms/data/':
            crumbs.append({'label': _('Nhập / Xuất dữ liệu'), 'url': None})
        else:
            crumbs.append({'label': _('Nhập / Xuất dữ liệu'), 'url': reverse('lms:data_exchange_hub')})
            crumbs.append({'label': title or _('Nhập dữ liệu'), 'url': None})
    elif path.startswith('/lms/assessment/'):
        if path == '/lms/assessment/':
            crumbs.append({'label': _('Kiểm tra & Đánh giá'), 'url': None})
        else:
            crumbs.append({'label': _('Kiểm tra & Đánh giá'), 'url': reverse('lms:assessment_hub')})
            crumbs.append({'label': title or _('Công cụ đánh giá'), 'url': None})
    elif path.startswith('/lms/poll/') or path.startswith('/lms/polls/'):
        if classroom is not None:
            crumbs.append({'label': _('Lớp học'), 'url': reverse('lms:classroom_list')})
            crumbs.append({'label': classroom.name, 'url': reverse('lms:classroom_detail', args=[classroom.code])})
        crumbs.append({'label': title or _('Khảo sát nhanh'), 'url': None})
    elif path.startswith('/lms/ai-prompts/'):
        if path == '/lms/ai-prompts/':
            crumbs.append({'label': _('Quản lý Prompt AI'), 'url': None})
        else:
            crumbs.append({'label': _('Quản lý Prompt AI'), 'url': reverse('lms:ai_prompt_list')})
            crumbs.append({'label': title or _('Chỉnh sửa Prompt AI'), 'url': None})
    elif path.startswith('/lms/preview/'):
        crumbs.append({'label': title or _('Xem như học sinh'), 'url': None})
    else:
        crumbs.append({'label': title or 'LMS', 'url': None})

    parent_url = '/'
    parent_label = 'CSOJ'
    for item in reversed(crumbs[:-1]):
        if item.get('url'):
            parent_url = item['url']
            parent_label = item['label']
            break

    return {
        'crumbs': crumbs,
        'parent_url': parent_url,
        'parent_label': parent_label,
    }
