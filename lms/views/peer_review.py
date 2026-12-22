"""Rubric management & Anonymous Peer Assessment views (teacher config + student evaluation)."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from judge.models import Profile
from lms.models import (
    CourseItem,
    GradeEntry,
    PeerReviewAssignment,
    PeerReviewConfig,
    Rubric,
    RubricCriterion,
    Subject,
)
from lms.permissions import (
    get_profile,
    get_user_department_ids,
    is_class_staff,
    is_lms_teacher,
)
from lms.services.pagination import paginate_queryset
from lms.services.peer_review import (
    assign_peer_reviews,
    reassign_peer_review,
    submit_peer_review,
)


def _visible_rubrics_qs(user):
    if not is_lms_teacher(user):
        return Rubric.objects.none()
    if user.is_superuser:
        return Rubric.objects.all()
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    q = Q(owner=profile) | Q(share_scope='public_teachers')
    if dept_ids:
        q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
    return Rubric.objects.filter(q).distinct()


@login_required
def rubric_list(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được quản lý Rubric.')
    qs = _visible_rubrics_qs(request.user).select_related('subject', 'owner__user').annotate(
        criteria_count=Count('criteria'),
    )
    q = (request.GET.get('q') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    scope = (request.GET.get('scope') or '').strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if scope:
        qs = qs.filter(share_scope=scope)

    pagination = paginate_queryset(request, qs.order_by('-id'), default_per_page=15)
    return render(request, 'lms/peer_review/rubric_list.html', {
        'title': 'Quản lý Bảng tiêu chí (Rubric)',
        'nav_tab': ['lms'],
        'rubrics': pagination['items'],
        'pagination': pagination,
        'subjects': Subject.objects.filter(is_active=True),
        'filters': {'q': q, 'subject': subject_id, 'scope': scope},
    })


@login_required
@require_POST
def rubric_create(request):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được tạo Rubric.')
    title = (request.POST.get('title') or '').strip()
    if not title:
        messages.error(request, 'Vui lòng nhập tên Rubric.')
        return redirect('lms:rubric_list')
    subj_id = request.POST.get('subject')
    rubric = Rubric.objects.create(
        title=title,
        description=(request.POST.get('description') or '').strip(),
        owner=get_profile(request.user),
        subject_id=int(subj_id) if (subj_id and subj_id.isdigit()) else None,
        share_scope=request.POST.get('share_scope', 'private'),
    )
    messages.success(request, f'Đã tạo Rubric "{rubric.title}". Hãy thêm các tiêu chí đánh giá.')
    return redirect('lms:rubric_detail', rubric_id=rubric.id)


@login_required
def rubric_detail(request, rubric_id):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xem Rubric.')
    rubric = get_object_or_404(_visible_rubrics_qs(request.user), pk=rubric_id)
    profile = get_profile(request.user)
    can_edit = request.user.is_superuser or rubric.owner_id == profile.id

    if request.method == 'POST':
        if not can_edit:
            raise PermissionDenied('Bạn không có quyền chỉnh sửa Rubric của giáo viên khác.')
        action = request.POST.get('action')
        if action == 'add_criterion':
            ctitle = (request.POST.get('title') or '').strip()
            if ctitle:
                RubricCriterion.objects.create(
                    rubric=rubric,
                    title=ctitle,
                    description=(request.POST.get('description') or '').strip(),
                    max_points=Decimal(request.POST.get('max_points') or '2.00'),
                    order=rubric.criteria.count(),
                )
                messages.success(request, f'Đã thêm tiêu chí "{ctitle}".')
        elif action == 'edit_rubric':
            rtitle = (request.POST.get('title') or '').strip()
            if rtitle:
                rubric.title = rtitle
                rubric.description = (request.POST.get('description') or '').strip()
                subj_id = request.POST.get('subject')
                rubric.subject_id = int(subj_id) if (subj_id and subj_id.isdigit()) else None
                rubric.share_scope = request.POST.get('share_scope', rubric.share_scope)
                rubric.save()
                messages.success(request, f'Đã cập nhật Rubric "{rubric.title}".')
        elif action == 'edit_criterion':
            cid = request.POST.get('criterion_id')
            crit = get_object_or_404(RubricCriterion, pk=cid, rubric=rubric)
            ctitle = (request.POST.get('title') or '').strip()
            if ctitle:
                crit.title = ctitle
                crit.description = (request.POST.get('description') or '').strip()
                crit.max_points = Decimal(request.POST.get('max_points') or crit.max_points)
                crit.save()
                messages.success(request, f'Đã cập nhật tiêu chí "{crit.title}".')
        elif action == 'delete_criterion':
            cid = request.POST.get('criterion_id')
            RubricCriterion.objects.filter(pk=cid, rubric=rubric).delete()
            messages.info(request, 'Đã xóa tiêu chí.')
        return redirect('lms:rubric_detail', rubric_id=rubric.id)

    return render(request, 'lms/peer_review/rubric_detail.html', {
        'title': f'Rubric: {rubric.title}',
        'nav_tab': ['lms'],
        'rubric': rubric,
        'criteria': rubric.criteria.all(),
        'total_max': rubric.total_max_points(),
        'subjects': Subject.objects.filter(is_active=True),
        'can_edit': can_edit,
    })


@login_required
def peer_review_manage(request, item_id):
    """Teacher dashboard to configure Peer Assessment, run random anonymous assignment, inspect outliers & reassign."""
    course_item = get_object_or_404(CourseItem.objects.select_related('module__course', 'resource'), pk=item_id)
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được quản lý Đánh giá chéo.')

    cfg, _ = PeerReviewConfig.objects.get_or_create(course_item=course_item)
    rubrics = _visible_rubrics_qs(request.user)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_config':
            cfg.is_enabled = request.POST.get('is_enabled') == 'on'
            rubric_id = request.POST.get('rubric_id')
            if rubric_id and rubric_id.isdigit():
                chosen_rubric = rubrics.filter(pk=int(rubric_id)).first()
                if not chosen_rubric:
                    raise PermissionDenied('Bạn không có quyền sử dụng Rubric của giáo viên khác.')
                cfg.rubric_id = chosen_rubric.id
            else:
                cfg.rubric_id = None
            cfg.reviews_per_student = max(1, int(request.POST.get('reviews_per_student') or 2))
            cfg.peer_weight_pct = Decimal(request.POST.get('peer_weight_pct') or '30')
            cfg.teacher_weight_pct = Decimal(request.POST.get('teacher_weight_pct') or '70')
            cfg.outlier_threshold_pct = Decimal(request.POST.get('outlier_threshold_pct') or '25')
            cfg.anonymous = request.POST.get('anonymous') == 'on'
            cfg.save()
            messages.success(request, 'Đã lưu cấu hình Đánh giá chéo.')
        elif action == 'run_assign':
            try:
                res = assign_peer_reviews(course_item)
                messages.success(
                    request,
                    f'Đã phân công ẩn danh {res["assigned_created"]} lượt chấm chéo '
                    f'({res["participants"]} học sinh × {res["reviews_per_student"]} bài/HS).',
                )
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
        elif action == 'reassign':
            asg = get_object_or_404(PeerReviewAssignment, pk=request.POST.get('assignment_id'), course_item=course_item)
            new_prof = get_object_or_404(Profile, pk=request.POST.get('new_reviewer_id'))
            if not classroom.enrollments.filter(profile=new_prof, role='student', status='active').exists():
                raise PermissionDenied('Chỉ được phân công học sinh đang học trong lớp này làm người chấm chéo.')
            try:
                reassign_peer_review(asg, new_prof)
                messages.success(request, f'Đã chuyển người chấm sang {new_prof.user.username}.')
            except ValidationError as exc:
                messages.error(request, '; '.join(exc.messages))
        return redirect('lms:peer_review_manage', item_id=course_item.id)

    assignments = (
        PeerReviewAssignment.objects.filter(course_item=course_item)
        .select_related('submission_attempt__profile__user', 'reviewer__user')
        .order_by('anonymous_label', 'status')
    )
    outlier_entries = [
        g for g in GradeEntry.objects.filter(course_item=course_item).select_related('profile__user')
        if (g.detail or {}).get('outlier_flag')
    ]
    active_students = classroom.active_students()

    return render(request, 'lms/peer_review/manage.html', {
        'title': f'Đánh giá chéo: {course_item.display_title}',
        'nav_tab': ['lms'],
        'course_item': course_item,
        'classroom': classroom,
        'cfg': cfg,
        'rubrics': rubrics,
        'assignments': assignments,
        'outlier_entries': outlier_entries,
        'active_students': active_students,
    })


@login_required
def peer_review_inbox(request):
    """Student's inbox listing all anonymous peer reviews assigned to them."""
    profile = get_profile(request.user)
    assignments = (
        PeerReviewAssignment.objects.filter(reviewer=profile)
        .select_related('course_item__module__course__classroom', 'submission_attempt')
        .order_by('status', '-assigned_at')
    )
    return render(request, 'lms/peer_review/inbox.html', {
        'title': 'Bài được phân công Đánh giá chéo',
        'nav_tab': ['lms'],
        'assignments': assignments,
    })


@login_required
def peer_review_evaluate(request, assignment_id):
    """Student evaluation screen: displays anonymous submission + Rubric form."""
    profile = get_profile(request.user)
    assignment = get_object_or_404(
        PeerReviewAssignment.objects.select_related(
            'course_item__module__course__classroom',
            'submission_attempt__profile__user',
        ),
        pk=assignment_id,
    )
    classroom = assignment.course_item.classroom
    is_reviewer = bool(profile and assignment.reviewer_id == profile.id)
    is_staff = bool(classroom and is_class_staff(request.user, classroom))
    if not (is_reviewer or is_staff):
        raise PermissionDenied('Bạn không được phân công chấm bài này.')

    cfg = PeerReviewConfig.objects.filter(course_item=assignment.course_item).select_related('rubric').first()
    criteria = list(cfg.rubric.criteria.all()) if (cfg and cfg.rubric_id) else []

    if request.method == 'POST' and is_reviewer:
        scores_map = {}
        for crit in criteria:
            scores_map[str(crit.id)] = request.POST.get(f'crit_score_{crit.id}')
            scores_map[f'comment_{crit.id}'] = request.POST.get(f'crit_comment_{crit.id}', '')
        try:
            submit_peer_review(
                assignment,
                scores_map,
                overall_comment=request.POST.get('overall_comment', ''),
                direct_score=request.POST.get('direct_score'),
            )
            messages.success(request, 'Đã lưu kết quả đánh giá chéo thành công!')
            return redirect('lms:peer_review_inbox')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))

    existing_scores = {
        s.criterion_id: s for s in assignment.criterion_scores.all()
    }
    return render(request, 'lms/peer_review/evaluate.html', {
        'title': f'Đánh giá chéo: {assignment.anonymous_label or "Bài nộp"}',
        'nav_tab': ['lms'],
        'assignment': assignment,
        'attempt': assignment.submission_attempt,
        'cfg': cfg,
        'criteria': criteria,
        'existing_scores': existing_scores,
        'is_reviewer': is_reviewer,
        'show_author': bool(is_staff or (cfg and not cfg.anonymous)),
    })
