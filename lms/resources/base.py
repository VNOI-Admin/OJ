"""Base abstraction for pluggable LMS resource handlers."""

from decimal import Decimal


class BaseResourceHandler:
    """Every learning resource type implements this interface and registers via @register_handler.

    Adding a new resource type later (e.g. MP4/YouTube video, EPUB, Reveal.js) only requires
    creating a single module inside `lms/resources/handlers/` and a matching player template.
    """

    code = ''
    label = ''
    description = ''
    category = 'general'  # interactive | document | assessment | oj | general
    icon = 'fa-file-o'
    color = '#3b82f6'

    # Capability flags: dynamically drive Course Builder's Slide-over Config Panel
    supports_timer = False
    supports_attempts = False
    supports_anti_cheat = False
    supports_auto_grade = False
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        raise NotImplementedError(f'{self.__class__.__name__} must implement get_form_class()')

    def get_initial_data(self, resource):
        """Return initial dict to pre-populate get_form_class() when editing an existing Resource."""
        return {}

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        """Hook called after Resource metadata is saved to create/update ResourceVersion & links."""
        raise NotImplementedError(f'{self.__class__.__name__} must implement on_save()')

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        """Render the student/teacher player response for this resource inside a CourseItem."""
        raise NotImplementedError(f'{self.__class__.__name__} must implement render_player()')

    def normalize_result(self, raw_payload):
        """Normalize raw result payload into a canonical dict.

        Returns:
            dict: {'score': Decimal, 'max_score': Decimal, 'progress_pct': Decimal, 'detail': dict}
        """
        raw = raw_payload or {}
        score = Decimal(str(raw.get('score', 0)))
        max_score = Decimal(str(raw.get('max_score', raw.get('maxScore', 10))))
        if max_score <= 0:
            max_score = Decimal('10')
        progress_pct = Decimal(str(raw.get('progress_pct', (score / max_score * 100) if max_score else 0)))
        progress_pct = max(Decimal('0'), min(Decimal('100'), progress_pct))
        return {
            'score': score,
            'max_score': max_score,
            'progress_pct': progress_pct.quantize(Decimal('0.01')),
            'detail': raw.get('detail', {}),
        }

    def capabilities_dict(self):
        return {
            'code': self.code,
            'label': self.label,
            'description': self.description,
            'category': self.category,
            'icon': self.icon,
            'color': self.color,
            'supports_timer': self.supports_timer,
            'supports_attempts': self.supports_attempts,
            'supports_anti_cheat': self.supports_anti_cheat,
            'supports_auto_grade': self.supports_auto_grade,
            'supports_reading_track': self.supports_reading_track,
            'supports_rubric': self.supports_rubric,
        }
