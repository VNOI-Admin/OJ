"""Resource handler linking an existing CSOJ/VNOJ Contest via an isolated LMS JudgeAlias."""

from decimal import Decimal

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from judge.models import Contest, Language
from lms.forms.widgets import LmsSearchableSelect
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler


class VnojContestResourceForm(forms.Form):
    contest_key = forms.CharField(
        max_length=64,
        label='Chọn Contest trên CSOJ (tìm theo mã hoặc tên)',
        help_text='Hệ thống tự tạo LMS Contest Alias độc lập: giữ nguyên lịch thi, trạng thái Private & thí sinh của Contest gốc trên CSOJ.',
        widget=LmsSearchableSelect(
            placeholder='-- Gõ mã hoặc tên Contest CSOJ để tìm... --',
            remote_url='/lms/api/lookup/contests/',
        ),
    )
    allow_virtual = forms.BooleanField(
        required=False,
        initial=False,
        label='Chấp nhận thi ảo (khi đồng bộ nguồn CSOJ cũ)',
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
        initial=False,
        label='(Tùy chọn cũ) Cũng thêm học sinh vào private_contestants của Contest gốc CSOJ',
        help_text='Khuyến nghị để TẮT — LMS Alias tự quản lý phân quyền hoàn toàn trong LMS mà không chạm vào Contest gốc.',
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
    description = 'Liên kết Contest CSOJ qua LMS Alias độc lập: đặt lịch, đồng hồ & bảng xếp hạng riêng cho từng lớp mà không sửa Contest gốc.'
    category = 'oj'
    icon = 'fa-trophy'
    color = '#d97706'

    supports_timer = True
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = False

    def get_form_class(self):
        return VnojContestResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        key = ((ver.payload or {}).get('contest_key') if ver else '') or cfg.get('contest_key', '')
        return {
            'contest_key': key,
            'allow_virtual': bool(cfg.get('allow_virtual', False)),
            'scoring_formula': cfg.get('scoring_formula', 'proportional'),
            'auto_sync_private_contestants': bool(cfg.get('auto_sync_private_contestants', False)),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        from lms.services.judge_alias import can_teacher_link_contest

        contest = Contest.objects.get(key=cleaned_data['contest_key'].strip())
        if user is not None and not can_teacher_link_contest(user, contest):
            raise PermissionDenied(f'Bạn không có quyền truy cập Contest CSOJ "{contest.key}" để tạo Alias.')

        ct = ContentType.objects.get_for_model(Contest)
        resource.content_type = ct
        resource.object_id = contest.id
        cfg = dict(resource.config or {})
        cfg.update({
            'contest_key': contest.key,
            'allow_virtual': bool(cleaned_data.get('allow_virtual', False)),
            'scoring_formula': cleaned_data.get('scoring_formula', 'proportional'),
            'auto_sync_private_contestants': bool(cleaned_data.get('auto_sync_private_contestants', False)),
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
        from lms.models import AliasSubmission, Attempt, GradeEntry
        from lms.permissions import get_profile
        from lms.services.grading import effective_item_config
        from lms.services.judge_alias import (
            _submission_raw_score,
            can_teacher_link_contest,
            ensure_judge_alias,
            get_contest_problems_with_labels,
            resolve_course_item_target,
        )
        from lms.services.preview import PreviewJudgeAlias, resolve_player_preview_state
        from lms.services.shortcodes import render_lms_shortcodes

        profile = get_profile(request.user)
        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        staff_view = pstate['is_staff_view']
        is_virtual = pstate['is_virtual_preview']

        if is_virtual:
            _tt, _pr, contest = resolve_course_item_target(course_item)
            alias = PreviewJudgeAlias(course_item, target_type='contest', contest=contest) if contest else None
        else:
            alias = ensure_judge_alias(course_item, created_by=profile)
            if alias and not alias.is_active and not pstate['real_staff_view']:
                raise PermissionDenied('Alias kỳ thi này đang tạm tắt bởi giáo viên.')
            contest = alias.contest if alias else None

        cfg = effective_item_config(course_item)
        time_limit = int(cfg.get('time_limit_minutes') or 0)
        max_attempts = int(cfg.get('max_attempts') or 0)

        if preview_mode:
            attempt = None
            needs_start = False
            can_start_new = True
            grade_entry = None
            alias_subs = []
        else:
            if attempt is None and profile and not is_virtual:
                active = Attempt.objects.filter(
                    course_item=course_item, profile=profile, status='in_progress',
                ).order_by('-started_at').first()
                if active and active.is_expired_server_side(grace_seconds=5):
                    active.status = 'expired'
                    active.submitted_at = active.expires_at
                    active.save(update_fields=['status', 'submitted_at', 'updated_at'])
                    active = None
                attempt = active or Attempt.objects.filter(
                    course_item=course_item, profile=profile,
                ).order_by('-started_at').first()

            attempt_count = Attempt.objects.filter(course_item=course_item, profile=profile).count() if (profile and not is_virtual) else 0
            needs_start = bool(time_limit > 0 and (not attempt or attempt.status != 'in_progress'))
            can_start_new = (max_attempts == 0) or (attempt_count < max_attempts)
            grade_entry = GradeEntry.objects.filter(course_item=course_item, profile=profile).first() if (profile and not is_virtual) else None
            alias_subs = list(
                AliasSubmission.objects.filter(alias=alias, profile=profile)
                .select_related('submission', 'submission__language', 'problem', 'profile__user')
                .order_by('-submitted_at', '-id')[:25]
            ) if (alias and not is_virtual and profile) else []

        has_pending = any(a.submission.status in ('QU', 'P', 'G') for a in alias_subs)

        # Build per-problem summary for this student
        problem_rows = []
        if contest:
            cols = get_contest_problems_with_labels(contest)
            sub_stats = {}
            for asub in alias_subs:
                st = sub_stats.setdefault(asub.problem_id, {'attempts': 0, 'best_score': Decimal('0'), 'ac': False})
                st['attempts'] += 1
                if asub.submission.status == 'D':
                    if asub.submission.result == 'AC':
                        st['ac'] = True
                    cp_pts = Decimal(str(next((c['contest_problem'].points for c in cols if c['problem'].id == asub.problem_id), asub.problem.points or 1)))
                    sc = _submission_raw_score(asub.submission, cp_pts, formula='proportional')
                    if sc > st['best_score']:
                        st['best_score'] = sc
            for c in cols:
                st = sub_stats.get(c['problem'].id, {'attempts': 0, 'best_score': Decimal('0'), 'ac': False})
                problem_rows.append({
                    'label': c['label'],
                    'contest_problem': c['contest_problem'],
                    'problem': c['problem'],
                    'attempts': st['attempts'],
                    'best_score': st['best_score'].quantize(Decimal('0.01')),
                    'ac': st['ac'],
                })

        all_alias_languages = list(Language.objects.filter(is_disabled=False).order_by('name')) if staff_view else []
        instructions_html = render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom) if course_item.instructions else ''

        ctx = {
            'title': course_item.display_title,
            'nav_tab': ['lms'],
            'course_item': course_item,
            'classroom': course_item.classroom,
            'alias': alias,
            'contest': contest,
            'attempt': attempt,
            'item_config': cfg,
            'version': course_item.effective_version,
            'instructions_html': instructions_html,
            'needs_start': needs_start,
            'can_start_new': can_start_new,
            'grade_entry': grade_entry,
            'problem_rows': problem_rows,
            'alias_subs': alias_subs,
            'has_pending': has_pending,
            'all_alias_languages': all_alias_languages,
            'can_link_target': bool(contest and can_teacher_link_contest(request.user, contest)),
            'handler': self,
            'show_problem_col': True,
            'show_student_col': False,
            'poll_url': f'/lms/a/{alias.alias_slug}/submissions/partial/' if (alias and alias.alias_slug and not preview_mode) else '',
        }
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/vnoj_contest.html', ctx)
