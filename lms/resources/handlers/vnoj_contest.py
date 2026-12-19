"""Resource handler linking an existing CSOJ/VNOJ Contest."""

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.shortcuts import render

from judge.models import Contest
from lms.forms.widgets import LmsSearchableSelect
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler


class VnojContestResourceForm(forms.Form):
    contest_key = forms.CharField(
        max_length=64,
        label='Chọn Contest trên CSOJ (tìm theo mã hoặc tên)',
        help_text='Gõ mã hoặc tên kỳ thi để tìm nhanh từ danh sách Contest CSOJ.',
        widget=LmsSearchableSelect(
            placeholder='-- Gõ mã hoặc tên Contest CSOJ để tìm... --',
            remote_url='/lms/api/lookup/contests/',
        ),
    )
    allow_virtual = forms.BooleanField(
        required=False,
        initial=False,
        label='Chấp nhận thi ảo (Virtual participation)',
    )
    scoring_formula = forms.ChoiceField(
        choices=[
            ('proportional', 'Tỷ lệ theo tổng điểm tối đa Contest'),
            ('raw_capped', 'Lấy điểm thô (chặn tối đa theo thang điểm bài giao)'),
        ],
        initial='proportional',
        label='Cách quy đổi điểm',
    )
    auto_sync_private_contestants = forms.BooleanField(
        required=False,
        initial=True,
        label='Tự động đồng bộ học sinh lớp vào danh sách thí sinh Contest riêng tư',
    )

    def clean_contest_key(self):
        key = self.cleaned_data['contest_key'].strip()
        contest = Contest.objects.filter(key=key).first()
        if not contest:
            raise forms.ValidationError(f'Không tìm thấy Contest có mã "{key}" trên CSOJ.')
        self.cleaned_contest = contest
        return key


@register_handler
class VnojContestHandler(BaseResourceHandler):
    code = 'vnoj_contest'
    label = 'Kỳ thi CSOJ (Contest)'
    description = 'Liên kết một Contest có sẵn trên CSOJ và tự động đồng bộ điểm sang Sổ điểm LMS.'
    category = 'oj'
    icon = 'fa-trophy'
    color = '#d97706'

    supports_timer = False
    supports_anti_cheat = False
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return VnojContestResourceForm

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        contest = Contest.objects.get(key=cleaned_data['contest_key'].strip())
        ct = ContentType.objects.get_for_model(Contest)
        resource.content_type = ct
        resource.object_id = contest.id
        cfg = dict(resource.config or {})
        cfg.update({
            'contest_key': contest.key,
            'allow_virtual': bool(cleaned_data.get('allow_virtual', False)),
            'scoring_formula': cleaned_data.get('scoring_formula', 'proportional'),
            'auto_sync_private_contestants': bool(cleaned_data.get('auto_sync_private_contestants', True)),
        })
        resource.config = cfg
        resource.save(update_fields=['content_type', 'object_id', 'config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={'contest_id': contest.id, 'contest_key': contest.key, 'contest_name': contest.name},
            config_snapshot=cfg,
            changelog=f'Liên kết Contest CSOJ: {contest.key}',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from judge.models import ContestParticipation
        from lms.models import GradeEntry
        from lms.permissions import get_profile, is_class_staff

        version = course_item.effective_version
        contest_key = (version.payload or {}).get('contest_key') if version else None
        if not contest_key:
            contest_key = (course_item.resource.config or {}).get('contest_key')
        contest = Contest.objects.filter(key=contest_key).first() if contest_key else None
        profile = get_profile(request.user)
        grade_entry = GradeEntry.objects.filter(course_item=course_item, profile=profile).first() if profile else None
        participations = (
            ContestParticipation.objects.filter(contest=contest, user=profile).order_by('virtual')
            if (contest and profile) else []
        )
        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'contest': contest,
            'grade_entry': grade_entry,
            'participations': participations,
            'is_staff_view': is_class_staff(request.user, course_item.classroom),
            'handler': self,
        }
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/vnoj_contest.html', ctx)
