"""Resource handler for CT 2018 Quiz / Exam backed by lms.Quiz."""

from django import forms
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from lms.forms.widgets import LmsSearchableSelect
from lms.models import Quiz
from lms.permissions import get_profile, is_class_staff, visible_quizzes_queryset
from lms.resources.base import BaseResourceHandler
from lms.resources.registry import register_handler
from lms.services.grading import effective_item_config, get_or_create_attempt
from lms.services.scoring import (
    build_quiz_attempt_snapshot,
    evaluate_review_visibility,
    finalize_expired_quiz_attempts,
    sanitize_snapshot_for_client,
)
from lms.services.shortcodes import render_lms_shortcodes


class QuizResourceForm(forms.Form):
    quiz = forms.ModelChoiceField(
        queryset=Quiz.objects.none(),
        label='Chọn đề kiểm tra (Quiz)',
        help_text='Gõ tên đề để tìm nhanh từ mục Đề kiểm tra của bạn.',
        widget=LmsSearchableSelect(placeholder='-- Gõ tên đề kiểm tra để tìm... --'),
    )
    time_limit_minutes = forms.IntegerField(
        min_value=0,
        required=False,
        initial=45,
        label='Thời gian gợi ý mặc định (phút, 0 = không giới hạn)',
        help_text='Chỉ là giá trị gợi ý ban đầu — giáo viên có thể ghi đè độc lập cho từng lớp học hoặc phiên QR.',
    )
    max_attempts = forms.IntegerField(
        min_value=0,
        max_value=50,
        required=False,
        initial=1,
        label='Số lần làm gợi ý mặc định (0 = không giới hạn)',
        help_text='Có thể điều chỉnh riêng theo từng lớp học hoặc phiên QR khi giao bài.',
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields['quiz'].queryset = visible_quizzes_queryset(user)
        else:
            self.fields['quiz'].queryset = Quiz.objects.all()


@register_handler
class QuizHandler(BaseResourceHandler):
    code = 'quiz'
    label = 'Đề kiểm tra / Trắc nghiệm (CT 2018)'
    description = 'Đề thi 4 dạng (MCQ, Đúng/Sai 4 ý, Trả lời ngắn, Tự luận), chấm tự động server-side, autosave và chống gian lận.'
    category = 'assessment'
    icon = 'fa-check-square-o'
    color = '#ea580c'

    supports_timer = True
    supports_attempts = True
    supports_anti_cheat = True
    supports_auto_grade = True
    supports_reading_track = False
    supports_rubric = True

    def get_form_class(self):
        return QuizResourceForm

    def get_initial_data(self, resource):
        cfg = resource.config or {}
        ver = resource.current_version
        quiz_id = ((ver.payload or {}).get('quiz_id') if ver else None) or cfg.get('quiz_id') or resource.object_id
        return {
            'quiz': quiz_id,
            'time_limit_minutes': int(cfg.get('time_limit_minutes', 45)),
            'max_attempts': int(cfg.get('max_attempts', 0)),
        }

    def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
        quiz = cleaned_data['quiz']
        if user is not None and not visible_quizzes_queryset(user).filter(pk=quiz.pk).exists():
            raise PermissionDenied('Bạn không có quyền sử dụng đề kiểm tra của giáo viên khác.')
        ct = ContentType.objects.get_for_model(Quiz)
        resource.content_type = ct
        resource.object_id = quiz.id
        cfg = dict(resource.config or {})
        cfg.update({
            'quiz_id': quiz.id,
            'time_limit_minutes': int(cleaned_data.get('time_limit_minutes') or 0),
            'max_attempts': int(cleaned_data.get('max_attempts') or 0),
        })
        resource.config = cfg
        resource.save(update_fields=['content_type', 'object_id', 'config', 'updated_at'])

        profile = getattr(user, 'profile', None) if user else resource.owner
        return resource.create_new_version(
            payload={
                'quiz_id': quiz.id,
                'quiz_title': quiz.title,
                'question_count': quiz.quiz_questions.count(),
                'tf_scoring_mode': quiz.tf_scoring_mode,
            },
            config_snapshot=cfg,
            changelog=f'Liên kết đề thi: {quiz.title}',
            created_by=profile,
        )

    def render_player(self, request, course_item, attempt=None, extra_context=None):
        from lms.services.group_tasks import (
            get_group_audit_summary,
            get_group_task_student_context,
            is_group_task,
        )
        from lms.services.preview import resolve_player_preview_state

        pstate = resolve_player_preview_state(request, course_item)
        preview_mode = pstate['preview_mode']
        staff_view = pstate['is_staff_view']
        is_real_item = bool(getattr(course_item, 'pk', None))

        if is_real_item and not preview_mode:
            # Lazily finalize any expired orphaned attempts on this CourseItem
            finalize_expired_quiz_attempts(course_item=course_item)

        profile = get_profile(request.user)
        version = course_item.effective_version
        cfg = effective_item_config(course_item)
        quiz_id = (version.payload or {}).get('quiz_id') if version else cfg.get('quiz_id')
        quiz = Quiz.objects.filter(pk=quiz_id).first() if quiz_id else None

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

        attempt_error = None
        client_snapshot = {'questions': [], 'total_points': '0.00'}
        quiz_preview_active = False

        max_attempts = int(cfg.get('max_attempts') or 0)
        can_start_new = False
        has_locked_attempt = False
        student_attempts = []

        if preview_mode:
            attempt = None
            past_attempts = []
            review_attempt = None
            pending_manual_count = 0
            if quiz:
                snap = build_quiz_attempt_snapshot(quiz)
                client_snapshot = sanitize_snapshot_for_client(snap)
                quiz_preview_active = True
            review_policy = {'show_score': False, 'show_answers': False}
        else:
            if group_mode and task_grp and not staff_view:
                past_attempts = list(
                    course_item.attempts.filter(task_group=task_grp)
                    .exclude(status='in_progress')
                    .select_related('quiz_submission', 'profile__user')
                    .order_by('-attempt_number')
                )
            else:
                past_attempts = (
                    list(
                        course_item.attempts.filter(profile=profile)
                        .exclude(status='in_progress')
                        .select_related('quiz_submission')
                        .order_by('-attempt_number')
                    )
                    if (profile and is_real_item) else []
                )
            has_locked_attempt = any(a.status == 'locked' for a in past_attempts)
            group_can_submit = group_ctx.get('group_can_submit', True) if (group_mode and not staff_view) else True
            can_start_new = group_can_submit and (not has_locked_attempt) and (max_attempts == 0 or len(past_attempts) < max_attempts)

            if quiz and profile and not staff_view and is_real_item:
                active = course_item.attempts.filter(profile=profile, status='in_progress').order_by('-started_at').first()
                if active:
                    attempt = active
                elif group_mode and not group_can_submit:
                    attempt = None
                    if request.GET.get('start') == '1' or request.GET.get('new_attempt') == '1':
                        attempt_error = group_ctx.get('group_block_reason') or 'Bạn không có quyền đại diện nộp bài cho nhóm.'
                elif has_locked_attempt and (request.GET.get('start') == '1' or request.GET.get('new_attempt') == '1'):
                    attempt = None
                    attempt_error = 'Lượt làm bài trước của bạn đã bị khóa do vi phạm quy chế chống gian lận. Vui lòng liên hệ giáo viên nếu cần mở khóa.'
                elif request.GET.get('new_attempt') == '1':
                    if group_mode and max_attempts > 0 and len(past_attempts) >= max_attempts:
                        attempt = None
                        attempt_error = f'Nhóm đã hoàn thành đủ {max_attempts} lượt làm bài cho phép.'
                    else:
                        attempt, attempt_error = get_or_create_attempt(course_item, profile, force_new=True)
                elif request.GET.get('start') == '1' and len(past_attempts) == 0:
                    # Only auto-create on ?start=1 when student/group has 0 completed attempts;
                    # pressing browser Back onto ?start=1 after submitting will NOT reopen a new exam!
                    attempt, attempt_error = get_or_create_attempt(course_item, profile, force_new=False)
                else:
                    attempt = None

                if attempt and attempt.status == 'in_progress':
                    if not (attempt.attempt_snapshot or {}).get('questions'):
                        snap = build_quiz_attempt_snapshot(quiz)
                        attempt.attempt_snapshot = snap
                        attempt.save(update_fields=['attempt_snapshot', 'updated_at'])
                    client_snapshot = sanitize_snapshot_for_client(attempt.attempt_snapshot)
                    if quiz:
                        from lms.services.scoring import get_quiz_display_config
                        client_snapshot['display_config'] = get_quiz_display_config(quiz, item_config=cfg)

            review_attempt = None
            review_policy = evaluate_review_visibility(course_item, quiz, is_staff=staff_view) if is_real_item else {'show_score': False, 'show_answers': False}
            has_active_student_attempt = bool(not staff_view and attempt and attempt.status == 'in_progress')
            review_id = request.GET.get('review')
            if review_id and review_id.isdigit() and profile and is_real_item and not has_active_student_attempt:
                cand = course_item.attempts.filter(pk=int(review_id)).select_related('quiz_submission').first()
                is_teammate_cand = bool(task_grp and cand and cand.task_group_id == task_grp.id)
                if cand and (staff_view or cand.profile_id == profile.id or is_teammate_cand) and cand.status != 'in_progress':
                    review_attempt = cand

            pending_manual_count = 0
            if staff_view and is_real_item:
                pending_manual_count = course_item.attempts.filter(quiz_submission__needs_manual_grading=True).count()
                student_attempts = list(
                    course_item.attempts.select_related('profile__user', 'quiz_submission', 'task_group')
                    .order_by('-started_at', '-id')[:120]
                )

        from lms.services.scoring import REVIEW_POLICY_META
        eff_rp_code, eff_rp_src = course_item.effective_review_policy(quiz=quiz) if is_real_item else ('after_submit', 'default')
        eff_rp_meta = REVIEW_POLICY_META.get(eff_rp_code, REVIEW_POLICY_META['after_submit'])

        ctx = {
            'title': course_item.display_title,
            'course_item': course_item,
            'classroom': course_item.classroom,
            'quiz': quiz,
            'version': version,
            'attempt': attempt,
            'attempt_error': attempt_error,
            'can_start_new': can_start_new,
            'has_locked_attempt': has_locked_attempt,
            'max_attempts': max_attempts,
            'quiz_preview_active': quiz_preview_active,
            'client_snapshot': client_snapshot,
            'saved_answers': (attempt.answers or {}) if attempt else {},
            'past_attempts': past_attempts,
            'student_attempts': student_attempts if not preview_mode else [],
            'review_attempt': review_attempt,
            'review_policy': review_policy,
            'effective_review_policy_code': eff_rp_code,
            'effective_review_policy_source': eff_rp_src,
            'effective_review_policy_meta': eff_rp_meta,
            'pending_manual_count': pending_manual_count,
            'item_config': cfg,
            'instructions_html': render_lms_shortcodes(course_item.instructions, request.user, course_item.classroom),
            'can_edit_quiz': bool(quiz and (request.user.is_superuser or (profile and quiz.owner_id == profile.id))),
            'group_audit_summary': group_audit_summary,
            'handler': self,
            'enable_postmessage': False,
            'enable_reading_heartbeat': False,
        }
        ctx.update(group_ctx)
        ctx.update(pstate)
        if extra_context:
            ctx.update(extra_context)
        return render(request, 'lms/players/quiz.html', ctx)
