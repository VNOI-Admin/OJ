"""Submission Review endpoints (PDF, Office->PDF, HTML Web+Code, ZIP Web+Code, Images) & Split-Screen Teacher Grader."""

from decimal import Decimal
import json
import mimetypes
import os
import posixpath

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from lms.models import Attempt, FeedbackCommentTemplate, PeerReviewAssignment, PeerReviewConfig
from lms.permissions import get_profile, is_class_staff
from lms.services.grading import sync_attempts_to_grade_entry
from lms.services.peer_review import recompute_peer_grade
from lms.services.rubric_matrix import build_rubric_matrix
from lms.services.storage import (
    DANGEROUS_STUDENT_ZIP_EXTS,
    build_html_ai_csp,
    safe_resolve_private_path,
)
from lms.services.submission_preview import (
    HTML_EXTS,
    IMAGE_EXTS,
    SAFE_ZIP_PREVIEW_ASSET_EXTS,
    can_view_attempt_submission,
    get_attempt_zip_preview_dir,
    inspect_attempt_preview,
    resolve_attempt_pdf_path,
    verify_attempt_zip_token,
)


def _get_authorized_attempt(request, attempt_id):
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile__user'),
        pk=attempt_id,
    )
    allowed, role = can_view_attempt_submission(request.user, attempt)
    if not allowed:
        raise PermissionDenied('Bạn không có quyền xem bài nộp này.')
    return attempt, role


@login_required
@require_GET
def attempt_review_page(request, attempt_id):
    """Standalone interactive Review viewer when clicking any submission link."""
    attempt, role = _get_authorized_attempt(request, attempt_id)
    if role == 'showcase':
        from lms.services.grading import effective_item_config
        if not effective_item_config(attempt.course_item).get('showcase_allow_code'):
            raise PermissionDenied('Giáo viên chỉ mở xem trang web trong Phòng trưng bày, không cho xem mã nguồn.')
    classroom = attempt.course_item.classroom
    anonymous = (role == 'peer_reviewer')
    preview_data = inspect_attempt_preview(attempt, anonymous=anonymous)
    peer_asg = None
    if role == 'peer_reviewer':
        peer_asg = PeerReviewAssignment.objects.filter(
            submission_attempt=attempt, reviewer=get_profile(request.user),
        ).first()

    return render(request, 'lms/players/attempt_review.html', {
        'title': f'Xem trước bài nộp: {attempt.course_item.display_title}',
        'nav_tab': ['lms'],
        'attempt': attempt,
        'course_item': attempt.course_item,
        'classroom': classroom,
        'role': role,
        'is_staff': role == 'staff',
        'show_author': role in ('staff', 'owner', 'teammate'),
        'preview_data': preview_data,
        'peer_asg': peer_asg,
    })


@login_required
@require_GET
@xframe_options_sameorigin
def attempt_preview_pdf(request, attempt_id):
    """Serve PDF (original .pdf or LibreOffice-converted .docx/.pptx) inline for PDF.js review."""
    attempt, _role = _get_authorized_attempt(request, attempt_id)
    pdf_abs = resolve_attempt_pdf_path(attempt)
    if not pdf_abs or not os.path.isfile(pdf_abs):
        raise Http404('Tệp PDF xem trước chưa sẵn sàng.')
    from lms.services.storage import build_private_file_response
    resp = build_private_file_response(pdf_abs, as_attachment=False, filename=f'preview_{attempt.id}.pdf', content_type='application/pdf')
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'private, max-age=300'
    return resp


@login_required
@require_GET
@xframe_options_sameorigin
def attempt_preview_inline(request, attempt_id):
    """Serve safe inline image preview for student-submitted images."""
    attempt, _role = _get_authorized_attempt(request, attempt_id)
    rel_path = ((attempt.answers or {}).get('file_path') or '').strip()
    if not rel_path:
        raise Http404('Không có tệp đính kèm.')
    try:
        abs_path = safe_resolve_private_path(rel_path)
    except ValidationError:
        raise Http404('Đường dẫn không hợp lệ.')
    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in IMAGE_EXTS or not os.path.isfile(abs_path):
        raise Http404('Tệp hình ảnh không hợp lệ.')
    from lms.services.storage import build_private_file_response
    ctype, _ = mimetypes.guess_type(abs_path)
    resp = build_private_file_response(abs_path, as_attachment=False, content_type=ctype or 'application/octet-stream')
    resp['Content-Security-Policy'] = "default-src 'none'; img-src 'self' data:; sandbox;"
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp


@login_required
@require_GET
@xframe_options_sameorigin
def attempt_preview_html(request, attempt_id):
    """Serve single .html submission or HTML text_answer inside strictly sandboxed CSP iframe."""
    attempt, _role = _get_authorized_attempt(request, attempt_id)
    answers = attempt.answers or {}
    rel_path = (answers.get('file_path') or '').strip()
    raw_html = None

    if rel_path:
        try:
            abs_path = safe_resolve_private_path(rel_path)
        except ValidationError:
            abs_path = ''
        ext = os.path.splitext(abs_path)[1].lower() if abs_path else ''
        if abs_path and ext in HTML_EXTS and os.path.isfile(abs_path):
            with open(abs_path, 'rb') as fh:
                raw_html = fh.read().decode('utf-8', errors='replace')

    if raw_html is None:
        text_ans = (answers.get('text_answer') or '').strip()
        if not text_ans:
            raise Http404('Không có nội dung HTML để xem trước.')
        raw_html = text_ans

    resp = HttpResponse(raw_html, content_type='text/html; charset=utf-8')
    resp['Content-Security-Policy'] = build_html_ai_csp(request)
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'no-store, private'
    return resp


@require_GET
@xframe_options_sameorigin
def attempt_preview_zip_asset(request, attempt_id, token, asset_path):
    """Serve extracted student .zip web assets via time-limited signed capability token for sandboxed iframe."""
    if not verify_attempt_zip_token(attempt_id, token):
        raise PermissionDenied('Liên kết xem trước gói ZIP đã hết hạn hoặc không hợp lệ.')

    attempt = get_object_or_404(Attempt, pk=attempt_id)
    dest_dir = get_attempt_zip_preview_dir(attempt)
    norm = posixpath.normpath((asset_path or '').replace('\\', '/')).lstrip('/')
    if not norm or norm.startswith('..') or '/../' in f'/{norm}/':
        raise Http404('Đường dẫn tệp không hợp lệ.')
    ext = os.path.splitext(norm)[1].lower()
    if ext in DANGEROUS_STUDENT_ZIP_EXTS or ext not in SAFE_ZIP_PREVIEW_ASSET_EXTS:
        raise Http404('Định dạng tệp không được phép xem trước.')

    target_abs = os.path.abspath(os.path.join(dest_dir, *norm.split('/')))
    if not target_abs.startswith(dest_dir + os.sep) or not os.path.isfile(target_abs):
        raise Http404('Không tìm thấy tệp trong gói ZIP.')

    from lms.services.storage import build_private_file_response
    ctype, _ = mimetypes.guess_type(target_abs)
    resp = build_private_file_response(target_abs, as_attachment=False, content_type=ctype or 'application/octet-stream')
    if ext in HTML_EXTS:
        resp['Content-Security-Policy'] = build_html_ai_csp(request)
    elif ext == '.svg':
        resp['Content-Security-Policy'] = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox;"
    resp['Access-Control-Allow-Origin'] = '*'
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'private, max-age=300'
    return resp


@login_required
def assignment_grade_split(request, attempt_id):
    """Split-screen Teacher Grading Workspace (Left: live submission review | Right: Rubric + Score + TT22 + Group Audit)."""
    attempt = get_object_or_404(
        Attempt.objects.select_related(
            'course_item__module__course__classroom',
            'course_item__resource',
            'profile__user',
            'task_group',
        ),
        pk=attempt_id,
    )
    course_item = attempt.course_item
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được mở giao diện chấm bài này.')

    all_subs = list(
        Attempt.objects.filter(course_item=course_item)
        .select_related('profile__user', 'task_group')
        .order_by('profile__user__username', '-attempt_number', '-id')
    )
    idx_cur = next((i for i, a in enumerate(all_subs) if a.id == attempt.id), -1)
    prev_attempt = all_subs[idx_cur - 1] if idx_cur > 0 else None
    next_attempt = all_subs[idx_cur + 1] if (0 <= idx_cur < len(all_subs) - 1) else None
    next_ungraded = next(
        (
            a for a in all_subs[idx_cur + 1:] + all_subs[:max(idx_cur, 0)]
            if a.id != attempt.id and (
                (a.task_group_id and not (a.result_detail or {}).get('group_approved'))
                or (not a.task_group_id and a.score is None)
            )
        ),
        None,
    )

    if request.method == 'POST':
        post_action = (request.POST.get('action') or '').strip()

        # Optional 1-click helper: attach an unlinked historical submission to the submitter's CourseItemGroup
        if post_action == 'attach_to_group':
            from lms.models import CourseItemGroup
            grp_id = request.POST.get('task_group_id')
            grp = CourseItemGroup.objects.filter(pk=grp_id, course_item=course_item).first() if str(grp_id or '').isdigit() else None
            if grp:
                attempt.task_group = grp
                attempt.save(update_fields=['task_group', 'updated_at'])
                messages.success(
                    request,
                    f'Đã gắn bài nộp của {attempt.profile.user.username} vào {grp.name}. '
                    'Bạn có thể hậu kiểm & phân bổ điểm cho cả nhóm ngay bên dưới.',
                )
            else:
                messages.error(request, 'Không tìm thấy nhóm hợp lệ để gắn bài nộp.')
            return redirect('lms:assignment_grade_split', attempt_id=attempt.id)

        if attempt.task_group_id:
            messages.warning(request, 'Vui lòng dùng nút "Duyệt hậu kiểm & Gán điểm cho nhóm" để duyệt điểm thành viên.')
            return redirect('lms:assignment_grade_split', attempt_id=attempt.id)
        try:
            score = Decimal(str(request.POST.get('score', ''))).quantize(Decimal('0.01'))
        except Exception:
            messages.error(request, 'Điểm số không hợp lệ.')
            return redirect('lms:assignment_grade_split', attempt_id=attempt.id)

        if score < 0 or score > course_item.max_score:
            messages.error(request, f'Điểm phải nằm trong [0, {course_item.max_score}].')
            return redirect('lms:assignment_grade_split', attempt_id=attempt.id)

        from django.utils import timezone as _tz
        from lms.services.submission_preview import apply_per_item_regrade_overrides

        feedback = (request.POST.get('feedback') or '').strip()
        old_score = attempt.score
        raw_items_json = (request.POST.get('items_scores_json') or '').strip()
        items_applied = apply_per_item_regrade_overrides(attempt, raw_items_json, acting_user=request.user)

        detail = dict(attempt.result_detail or {})
        if old_score is not None and detail.get('original_auto_score') is None and not detail.get('regrade_history'):
            detail['original_auto_score'] = str(old_score)

        # Record regrade history audit trail when modifying an already-scored attempt
        if old_score is not None and (old_score != score or items_applied):
            hist = list(detail.get('regrade_history') or [])
            hist.append({
                'at': _tz.now().isoformat(),
                'by': request.user.username,
                'old_score': str(old_score),
                'new_score': str(score),
                'reason': feedback[:200],
            })
            detail['regrade_history'] = hist[-20:]

        attempt.score = score
        attempt.max_score = course_item.max_score
        attempt.status = 'graded'
        detail['teacher_feedback'] = feedback
        detail['graded_by'] = request.user.username

        # Persist selected 2D Rubric matrix cells so reopening restores exact selections
        raw_rubric_sel = (request.POST.get('rubric_selections_json') or '').strip()
        if raw_rubric_sel:
            try:
                parsed_rs = json.loads(raw_rubric_sel)
                if isinstance(parsed_rs, dict):
                    clean_rs = {}
                    for k, v in parsed_rs.items():
                        if isinstance(v, dict) and v.get('level_key'):
                            clean_rs[str(k)] = {
                                'level_key': str(v.get('level_key', ''))[:32],
                                'label': str(v.get('label', ''))[:100],
                                'points': str(v.get('points', '0'))[:20],
                                'crit_title': str(v.get('crit_title', ''))[:200],
                            }
                    detail['rubric_selections'] = clean_rs
            except Exception:
                pass
        if 'publish_ai_feedback_present' in request.POST:
            detail['publish_ai_feedback'] = request.POST.get('publish_ai_feedback') in ('1', 'on', 'true')

        attempt.result_detail = detail
        attempt.save(update_fields=['score', 'max_score', 'status', 'result_detail', 'updated_at'])

        # Sync QuizSubmission total_score if teacher edited total directly on a Quiz attempt
        qsub = getattr(attempt, 'quiz_submission', None)
        if qsub and qsub.total_score != score:
            qsub.total_score = score
            qsub.needs_manual_grading = False
            qsub.graded_by = get_profile(request.user)
            qsub.graded_at = _tz.now()
            qsub.save(update_fields=['total_score', 'needs_manual_grading', 'graded_by', 'graded_at'])

        if not recompute_peer_grade(attempt):
            sync_attempts_to_grade_entry(course_item, attempt.profile)
        messages.success(request, f'Đã lưu {score}/{attempt.max_score} cho {attempt.profile.user.username} và đồng bộ Sổ điểm.')

        if request.POST.get('save_and_next') == '1':
            target_next = next_ungraded or next_attempt
            if target_next:
                return redirect('lms:assignment_grade_split', attempt_id=target_next.id)
        return redirect('lms:assignment_grade_split', attempt_id=attempt.id)

    from lms.resources.handlers.english_speaking import resolve_speaking_rubric
    attached_rubric = resolve_speaking_rubric(course_item=course_item, resource=course_item.resource)
    rubric_matrix = build_rubric_matrix(attached_rubric) if attached_rubric else None
    peer_reviews = list(
        PeerReviewAssignment.objects.filter(submission_attempt=attempt, status='completed')
        .select_related('reviewer__user')
        .prefetch_related('criterion_scores__criterion')
    )
    profile = get_profile(request.user)
    feedback_templates = list(
        FeedbackCommentTemplate.objects.filter(Q(is_official=True) | Q(owner=profile))
        .order_by('category', '-is_official', 'id')[:16]
    )
    preview_data = inspect_attempt_preview(attempt, anonymous=False)
    graded_count = sum(
        1 for a in all_subs
        if (a.task_group_id and (a.result_detail or {}).get('group_approved'))
        or (not a.task_group_id and a.score is not None)
    )

    # Group Post-Submission Audit context (when this attempt belongs to a CourseItemGroup, OR can be attached to one!)
    from lms.services.group_tasks import get_student_task_group, is_group_task
    group_audit_rows = []
    group_approved = bool((attempt.result_detail or {}).get('group_approved'))
    candidate_task_group = None
    all_item_groups = []
    if attempt.task_group_id:
        checkin_list = (attempt.answers or {}).get('group_checkin') or []
        checkin_by_pid = {
            int(c['profile_id']): c
            for c in checkin_list
            if isinstance(c, dict) and str(c.get('profile_id', '')).isdigit()
        }
        from lms.models import GradeEntry
        ge_map = {
            ge.profile_id: ge
            for ge in GradeEntry.objects.filter(course_item=course_item)
        }
        for mem in attempt.task_group.memberships.select_related('profile__user').order_by('role', 'profile__user__username'):
            ck = checkin_by_pid.get(mem.profile_id)
            ge = ge_map.get(mem.profile_id)
            group_audit_rows.append({
                'member': mem,
                'checkin': ck,
                'is_excused': bool(ge and ge.is_excused),
            })
    elif is_group_task(course_item):
        candidate_task_group = get_student_task_group(course_item, attempt.profile)
        all_item_groups = list(course_item.task_groups.order_by('order', 'id'))

    is_speaking_audio = (
        course_item.resource.handler_code == 'english_speaking'
        and bool(((attempt.answers or {}).get('audio_path') or '').strip())
    )
    ai_speaking_eval = None
    ai_speaking_key_status = None
    if is_speaking_audio:
        from lms.services.ai_gateway import get_user_api_key_status
        saved_ev = (attempt.result_detail or {}).get('ai_speaking_eval')
        if isinstance(saved_ev, dict) and saved_ev.get('audio_path') == ((attempt.answers or {}).get('audio_path') or '').strip():
            ai_speaking_eval = saved_ev
        ai_speaking_key_status = get_user_api_key_status(request.user)

    saved_rubric_selections = (attempt.result_detail or {}).get('rubric_selections')
    if not isinstance(saved_rubric_selections, dict):
        saved_rubric_selections = {}
    publish_ai_feedback = bool((attempt.result_detail or {}).get('publish_ai_feedback', True))

    return render(request, 'lms/players/assignment_grade_split.html', {
        'title': f'Chấm bài: {attempt.task_group.name if attempt.task_group_id else attempt.profile.user.username} — {course_item.display_title}',
        'nav_tab': ['lms'],
        'attempt': attempt,
        'course_item': course_item,
        'classroom': classroom,
        'all_submissions': all_subs,
        'graded_count': graded_count,
        'prev_attempt': prev_attempt,
        'next_attempt': next_attempt,
        'next_ungraded': next_ungraded,
        'rubric_matrix': rubric_matrix,
        'saved_rubric_selections_json': json.dumps(saved_rubric_selections, ensure_ascii=False),
        'publish_ai_feedback': publish_ai_feedback,
        'peer_reviews': peer_reviews,
        'feedback_templates': feedback_templates,
        'preview_data': preview_data,
        'is_speaking_audio': is_speaking_audio,
        'ai_speaking_eval': ai_speaking_eval,
        'ai_speaking_eval_json': json.dumps(ai_speaking_eval, ensure_ascii=False) if ai_speaking_eval else 'null',
        'ai_speaking_key_status': ai_speaking_key_status,
        'task_group': attempt.task_group,
        'group_audit_rows': group_audit_rows,
        'group_approved': group_approved,
        'candidate_task_group': candidate_task_group,
        'all_item_groups': all_item_groups,
        'enable_item_regrade': True,
    })
