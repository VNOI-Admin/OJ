"""Unified Student Preview engine: single rendering path for both real student display and teacher review.

Guarantees 0% UI/layout divergence because preview executes the exact same ResourceHandler.render_player()
and Jinja2 templates as real students, while preventing any database/gradebook/judge pollution.
"""

from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse


class PreviewCourseItem:
    """Read-only, unsaved CourseItem adapter used when previewing a Resource/Quiz/CSOJ item before attaching to a class."""

    is_virtual_preview = True

    def __init__(
        self,
        resource,
        *,
        version=None,
        title=None,
        instructions='',
        max_score=Decimal('10.00'),
        config=None,
    ):
        self.id = 0
        self.pk = None
        self.resource = resource
        self.resource_id = getattr(resource, 'id', None)
        self.pinned_version = version or getattr(resource, 'current_version', None)
        self.title_override = title or ''
        self.instructions = instructions or ''
        self.classroom = None
        self.module = None
        self.module_id = None
        self.open_at = None
        self.due_at = None
        self.max_score = Decimal(str(max_score))
        self.weight = Decimal('1.00')
        self.scoring_mode = 'highest'
        self.is_visible = True
        self.config = dict(config or {})

    @property
    def display_title(self):
        return self.title_override or getattr(self.resource, 'title', 'Xem trước học liệu')

    @property
    def effective_version(self):
        return self.pinned_version or getattr(self.resource, 'current_version', None)


class PreviewJudgeAlias:
    """Unsaved JudgeAlias adapter for previewing CSOJ Problems/Contests prior to linking into a classroom."""

    is_virtual_preview = True

    def __init__(self, course_item, *, target_type, problem=None, contest=None):
        self.id = 0
        self.pk = None
        self.course_item = course_item
        self.alias_slug = ''
        self.target_type = target_type
        self.problem = problem
        self.problem_id = getattr(problem, 'id', None)
        self.contest = contest
        self.contest_id = getattr(contest, 'id', None)
        self.is_active = True
        self.allow_direct_submit = True
        self.show_testcase_details = 'verdict_only'
        self.show_scoreboard = True
        self.contest_scoring_mode = 'ioi'
        self.max_submissions_per_problem = 0
        self.allowed_language_keys = []

    def get_contest_scoring_mode_display(self):
        return 'IOI (Tổng điểm cao nhất từng bài)' if self.contest_scoring_mode == 'ioi' else 'ICPC (Số bài AC + phạt thời gian)'


class _PreviewResourceStub:
    """Minimal in-memory Resource stub for previewing an unlinked CSOJ Problem/Contest or Quiz."""

    def __init__(self, *, title, handler_code, config=None, payload=None):
        self.id = None
        self.pk = None
        self.title = title
        self.handler_code = handler_code
        self.config = dict(config or {})
        self.current_version = _PreviewVersionStub(payload=payload or {}, config_snapshot=self.config)

    def get_handler(self):
        from lms.resources.registry import get_handler
        return get_handler(self.handler_code)


class _PreviewVersionStub:
    def __init__(self, *, payload=None, config_snapshot=None, version_number=1):
        self.id = None
        self.pk = None
        self.version_number = version_number
        self.payload = dict(payload or {})
        self.config_snapshot = dict(config_snapshot or {})
        self.file_path = ''
        self.original_filename = ''
        self.conversion_status = 'ready'
        self.conversion_error = ''
        self.page_count = 1


def build_virtual_item_for_resource(resource):
    """Wrap a saved Resource in a PreviewCourseItem without touching the database."""
    return PreviewCourseItem(
        resource=resource,
        version=resource.current_version,
        title=resource.title,
        instructions=resource.description or '',
        max_score=Decimal(str((resource.config or {}).get('default_max_score', 10) or 10)),
        config=dict(resource.config or {}),
    )


def build_virtual_item_for_quiz(quiz):
    """Wrap a saved Quiz in a PreviewCourseItem without creating a Resource or CourseItem."""
    stub = _PreviewResourceStub(
        title=quiz.title,
        handler_code='quiz',
        config={'quiz_id': quiz.id, 'time_limit_minutes': 0},
        payload={'quiz_id': quiz.id, 'quiz_title': quiz.title},
    )
    return PreviewCourseItem(
        resource=stub,
        version=stub.current_version,
        title=quiz.title,
        instructions=quiz.description or '',
        max_score=quiz.total_points() or Decimal('10.00'),
        config={'quiz_id': quiz.id, 'time_limit_minutes': 0},
    )


def build_virtual_item_for_csoj(kind, obj):
    """Wrap an existing judge.Problem or judge.Contest in a PreviewCourseItem without creating any DB records."""
    if kind == 'problem':
        stub = _PreviewResourceStub(
            title=f'{obj.code} - {obj.name}',
            handler_code='vnoj_problem',
            config={'problem_code': obj.code},
            payload={'problem_id': obj.id, 'problem_code': obj.code, 'problem_name': obj.name},
        )
    else:
        stub = _PreviewResourceStub(
            title=f'Contest: {obj.name}',
            handler_code='vnoj_contest',
            config={'contest_key': obj.key},
            payload={'contest_id': obj.id, 'contest_key': obj.key, 'contest_name': obj.name},
        )
    return PreviewCourseItem(
        resource=stub,
        version=stub.current_version,
        title=stub.title,
        max_score=Decimal('10.00'),
        config=stub.config,
    )


def _with_query_param(request, **updates):
    params = request.GET.copy()
    for k, v in updates.items():
        if v is None:
            params.pop(k, None)
        else:
            params[k] = str(v)
    qs = params.urlencode()
    return f'{request.path}?{qs}' if qs else request.path


def resolve_player_preview_state(request, course_item):
    """Canonical preview state resolver used by ALL 7 ResourceHandlers and Alias views.

    Returns a dict ready to be merged into template context:
      - real_staff_view: true RBAC staff status
      - preview_mode: True when rendering in Student Preview mode
      - is_staff_view: False during preview_mode (exact student rendering!)
      - can_toggle_preview: True when teacher is viewing a real CourseItem and can flip to/from preview
      - preview_enter_url / preview_exit_url / preview_source_label
    """
    from lms.permissions import get_profile, is_class_staff, is_lms_teacher

    is_virtual = bool(getattr(course_item, 'is_virtual_preview', False) or not getattr(course_item, 'pk', None))
    profile = get_profile(request.user)

    if is_virtual:
        real_staff_view = is_lms_teacher(request.user)
        preview_mode = True
    else:
        classroom = course_item.classroom
        real_staff_view = bool(classroom and is_class_staff(request.user, classroom)) or (
            classroom is None and request.user.is_authenticated and (
                request.user.is_superuser
                or course_item.module.course.owner_id == getattr(profile, 'id', None)
            )
        )
        preview_mode = bool(
            real_staff_view
            and (getattr(request, '_lms_student_preview', False) or request.GET.get('as_student') == '1')
        )

    exit_url = getattr(request, '_lms_preview_exit_url', None)
    if not exit_url:
        next_param = (request.GET.get('next') or '').strip()
        if next_param.startswith('/lms/'):
            exit_url = next_param
        elif not is_virtual:
            exit_url = _with_query_param(request, as_student=None, next=None)
        elif getattr(course_item, 'resource_id', None):
            exit_url = reverse('lms:library_detail', args=[course_item.resource_id])
        else:
            exit_url = reverse('lms:dashboard')

    enter_url = None if is_virtual else _with_query_param(request, as_student='1')
    source_label = getattr(request, '_lms_preview_label', '') or (
        'Xem trước học liệu gốc (chưa gắn vào lớp)' if is_virtual else 'Xem bài học trong lớp với góc nhìn học sinh'
    )

    return {
        'real_staff_view': real_staff_view,
        'preview_mode': preview_mode,
        'is_virtual_preview': is_virtual,
        'is_staff_view': False if preview_mode else real_staff_view,
        'can_toggle_preview': bool(real_staff_view and not is_virtual),
        'preview_enter_url': enter_url,
        'preview_exit_url': exit_url,
        'preview_source_label': source_label,
    }
