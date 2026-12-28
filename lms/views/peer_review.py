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
    Department,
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
from lms.services.rubric_integrity import (
    get_course_item_rubric_impact,
    get_course_items_using_rubric,
    get_rubric_usage_impact,
    is_rubric_reset_double_confirmed,
    reset_course_items_for_rubric_change,
)
from lms.services.rubric_matrix import (
    LEVEL_PRESETS,
    apply_preset_to_rubric,
    build_rubric_matrix,
    compute_level_points,
    match_score_to_level_key,
    normalize_criterion_levels,
)
from lms.services.submission_preview import inspect_attempt_preview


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
    rubric_impacts = {rb.id: get_rubric_usage_impact(rb) for rb in pagination['items']}
    return render(request, 'lms/peer_review/rubric_list.html', {
        'title': 'Quản lý Bảng tiêu chí (Rubric)',
        'nav_tab': ['lms'],
        'rubrics': pagination['items'],
        'rubric_impacts': rubric_impacts,
        'pagination': pagination,
        'subjects': Subject.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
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
    dept_ids = [int(d) for d in request.POST.getlist('shared_departments') if str(d).isdigit()]
    if dept_ids:
        if not request.user.is_superuser:
            allowed_d = set(get_user_department_ids(request.user))
            dept_ids = [d for d in dept_ids if d in allowed_d]
        rubric.shared_departments.set(dept_ids)
    messages.success(request, f'Đã tạo Rubric "{rubric.title}". Hãy thêm các tiêu chí đánh giá.')
    return redirect('lms:rubric_detail', rubric_id=rubric.id)


@login_required
def rubric_detail(request, rubric_id):
    if not is_lms_teacher(request.user):
        raise PermissionDenied('Chỉ giáo viên mới được xem Rubric.')
    rubric = get_object_or_404(_visible_rubrics_qs(request.user), pk=rubric_id)
    profile = get_profile(request.user)
    can_edit = request.user.is_superuser or rubric.owner_id == profile.id
    rubric_impact = get_rubric_usage_impact(rubric)
    is_rubric_locked = rubric_impact['is_locked']
    STRUCTURAL_ACTIONS = {
        'add_criterion', 'edit_criterion', 'delete_criterion',
        'apply_preset', 'edit_level_headers',
    }

    if request.method == 'POST':
        if not can_edit:
            raise PermissionDenied('Bạn không có quyền chỉnh sửa Rubric của giáo viên khác.')
        action = request.POST.get('action')
        if is_rubric_locked and action in STRUCTURAL_ACTIONS:
            if not is_rubric_reset_double_confirmed(request):
                messages.error(
                    request,
                    f'Rubric "{rubric.title}" đang TỰ ĐỘNG KHOÁ vì đã có '
                    f'{rubric_impact["total_affected_attempts"]} bài làm đã chấm / đã chạy AI. '
                    'Vui lòng bấm "Mở khoá để chỉnh sửa" và hoàn tất đầy đủ 2 bước xác nhận trước khi sửa cấu trúc.',
                )
                return redirect('lms:rubric_detail', rubric_id=rubric.id)

        current_matrix = build_rubric_matrix(rubric)
        columns = current_matrix['columns'] if current_matrix else []
        structural_changed = False

        if action == 'add_criterion':
            ctitle = (request.POST.get('title') or '').strip()
            if ctitle:
                try:
                    mp = Decimal(request.POST.get('max_points') or '2.00')
                    if mp <= 0:
                        mp = Decimal('2.00')
                except Exception:
                    mp = Decimal('2.00')
                desc = (request.POST.get('description') or '').strip()
                levels = []
                for idx, col in enumerate(columns):
                    ck = col['key']
                    cell_desc = (request.POST.get(f'lv_desc_{ck}') or '').strip()
                    raw_pts = (request.POST.get(f'lv_pts_{ck}') or '').strip()
                    if raw_pts:
                        try:
                            pts = max(Decimal('0.00'), min(mp, Decimal(raw_pts))).quantize(Decimal('0.01'))
                        except Exception:
                            pts = compute_level_points(mp, col['pct'])
                    else:
                        pts = compute_level_points(mp, col['pct'])
                    levels.append({
                        'key': ck,
                        'label': col['label'],
                        'pct': col['pct'],
                        'points': str(pts),
                        'desc': cell_desc or (desc if idx == 0 and desc else ''),
                    })
                RubricCriterion.objects.create(
                    rubric=rubric,
                    title=ctitle,
                    description=desc,
                    max_points=mp,
                    levels=levels,
                    order=rubric.criteria.count(),
                )
                structural_changed = True
                messages.success(request, f'Đã thêm tiêu chí "{ctitle}" vào ma trận Rubric.')
        elif action == 'edit_rubric':
            rtitle = (request.POST.get('title') or '').strip()
            if rtitle:
                rubric.title = rtitle
                rubric.description = (request.POST.get('description') or '').strip()
                subj_id = request.POST.get('subject')
                rubric.subject_id = int(subj_id) if (subj_id and subj_id.isdigit()) else None
                rubric.share_scope = request.POST.get('share_scope', rubric.share_scope)
                rubric.save()
                if 'shared_departments_present' in request.POST:
                    dept_ids = [int(d) for d in request.POST.getlist('shared_departments') if str(d).isdigit()]
                    if not request.user.is_superuser:
                        allowed_d = set(get_user_department_ids(request.user))
                        dept_ids = [d for d in dept_ids if d in allowed_d]
                    rubric.shared_departments.set(dept_ids)
                messages.success(request, f'Đã cập nhật Rubric "{rubric.title}".')
        elif action == 'edit_criterion':
            cid = request.POST.get('criterion_id')
            crit = get_object_or_404(RubricCriterion, pk=cid, rubric=rubric)
            ctitle = (request.POST.get('title') or '').strip()
            if ctitle:
                crit.title = ctitle
                crit.description = (request.POST.get('description') or '').strip()
                try:
                    new_mp = Decimal(request.POST.get('max_points') or crit.max_points)
                    if new_mp <= 0:
                        new_mp = crit.max_points
                except Exception:
                    new_mp = crit.max_points
                mp_changed = new_mp != crit.max_points
                crit.max_points = new_mp
                recalc = request.POST.get('recalc_points') == '1'
                existing_lvs = {lv['key']: lv for lv in normalize_criterion_levels(crit)}
                updated_levels = []
                for col in columns:
                    ck = col['key']
                    old_cell = existing_lvs.get(ck, {})
                    if f'lv_desc_{ck}' in request.POST:
                        cell_desc = (request.POST.get(f'lv_desc_{ck}') or '').strip()
                    else:
                        cell_desc = old_cell.get('desc', '')
                    raw_pts = (request.POST.get(f'lv_pts_{ck}') or '').strip()
                    if recalc or (mp_changed and not raw_pts):
                        pts = compute_level_points(new_mp, col['pct'])
                    elif raw_pts:
                        try:
                            pts = max(Decimal('0.00'), min(new_mp, Decimal(raw_pts))).quantize(Decimal('0.01'))
                        except Exception:
                            pts = compute_level_points(new_mp, col['pct'])
                    else:
                        pts = compute_level_points(new_mp, col['pct'])
                    updated_levels.append({
                        'key': ck,
                        'label': col['label'],
                        'pct': col['pct'],
                        'points': str(pts),
                        'desc': cell_desc,
                    })
                crit.levels = updated_levels
                crit.save()
                structural_changed = True
                messages.success(request, f'Đã cập nhật tiêu chí "{crit.title}" và các mức độ quy đổi.')
        elif action == 'apply_preset':
            preset_key = (request.POST.get('preset_key') or '4_levels').strip()
            if preset_key in LEVEL_PRESETS:
                cnt = apply_preset_to_rubric(rubric, preset_key)
                structural_changed = True
                messages.success(request, f'Đã áp dụng thang mức độ ({len(LEVEL_PRESETS[preset_key])} cột) và tự động quy đổi điểm cho {cnt} tiêu chí.')
            else:
                messages.error(request, 'Mẫu thang mức độ không hợp lệ.')
        elif action == 'edit_level_headers':
            new_cols = []
            for col in columns:
                ck = col['key']
                lbl = (request.POST.get(f'col_label_{ck}') or col['label']).strip() or col['label']
                try:
                    pct = max(0, min(100, int(round(float(request.POST.get(f'col_pct_{ck}', col['pct']))))))
                except (TypeError, ValueError):
                    pct = col['pct']
                new_cols.append({'key': ck, 'label': lbl, 'pct': pct})
            updated = 0
            for crit in rubric.criteria.all():
                old_by_key = {lv['key']: lv for lv in normalize_criterion_levels(crit)}
                new_lvs = []
                for nc in new_cols:
                    old_cell = old_by_key.get(nc['key'], {})
                    new_lvs.append({
                        'key': nc['key'],
                        'label': nc['label'],
                        'pct': nc['pct'],
                        'points': str(compute_level_points(crit.max_points, nc['pct'])),
                        'desc': old_cell.get('desc', ''),
                    })
                crit.levels = new_lvs
                crit.save(update_fields=['levels'])
                updated += 1
            structural_changed = True
            messages.success(request, f'Đã cập nhật tên cột mức độ & tỷ lệ % quy đổi điểm cho {updated} tiêu chí.')
        elif action == 'delete_criterion':
            cid = request.POST.get('criterion_id')
            deleted_cnt, _ = RubricCriterion.objects.filter(pk=cid, rubric=rubric).delete()
            if deleted_cnt:
                structural_changed = True
            messages.info(request, 'Đã xóa tiêu chí.')

        if structural_changed and is_rubric_locked:
            affected_items = get_course_items_using_rubric(rubric)
            res_stat = reset_course_items_for_rubric_change(
                affected_items,
                actor_user=request.user,
                reason=f'Sửa cấu trúc Rubric "{rubric.title}" ({action})',
            )
            messages.warning(
                request,
                f'Đã reset {res_stat["reset_attempts"]} bài làm ({res_stat["reset_ai"]} kết quả AI nhận dạng lần 1, '
                f'{res_stat["reset_grades"]} mục Sổ điểm) do thay đổi cấu trúc Rubric. Vui lòng chấm lại từ đầu theo Rubric mới.',
            )
        return redirect('lms:rubric_detail', rubric_id=rubric.id)

    rubric_matrix = build_rubric_matrix(rubric)
    level_presets = [
        ('3_levels', '3 mức (Tốt 100% · Đạt 60% · Chưa đạt 20%)'),
        ('4_levels', '4 mức chuẩn CT 2018 (Xuất sắc 100% · Khá 75% · Đạt 50% · Chưa đạt 25%)'),
        ('5_levels', '5 mức chi tiết (100% · 80% · 60% · 40% · 0%)'),
    ]
    return render(request, 'lms/peer_review/rubric_detail.html', {
        'title': f'Rubric: {rubric.title}',
        'nav_tab': ['lms'],
        'rubric': rubric,
        'criteria': rubric.criteria.all(),
        'rubric_matrix': rubric_matrix,
        'level_presets': level_presets,
        'total_max': rubric.total_max_points(),
        'subjects': Subject.objects.filter(is_active=True),
        'departments': Department.objects.filter(is_active=True),
        'can_edit': can_edit,
        'rubric_impact': rubric_impact,
        'is_rubric_locked': is_rubric_locked,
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
    item_rubric_impact = get_course_item_rubric_impact(course_item)
    old_effective_rubric_id = cfg.rubric_id or (course_item.resource.config or {}).get('rubric_id')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_config':
            rubric_id = request.POST.get('rubric_id')
            if rubric_id and rubric_id.isdigit():
                chosen_rubric = rubrics.filter(pk=int(rubric_id)).first()
                if not chosen_rubric:
                    raise PermissionDenied('Bạn không có quyền sử dụng Rubric của giáo viên khác.')
                new_rubric_id = chosen_rubric.id
            else:
                new_rubric_id = None

            rubric_changed = (new_rubric_id != old_effective_rubric_id) and (new_rubric_id != cfg.rubric_id)
            if rubric_changed and item_rubric_impact['has_graded_data']:
                if not is_rubric_reset_double_confirmed(request):
                    messages.error(
                        request,
                        'Bài tập này đã có bài chấm điểm hoặc kết quả AI. '
                        'Vui lòng xác nhận đầy đủ 2 bước cảnh báo trước khi đổi Rubric.',
                    )
                    return redirect('lms:peer_review_manage', item_id=course_item.id)

            cfg.is_enabled = request.POST.get('is_enabled') == 'on'
            cfg.rubric_id = new_rubric_id
            cfg.reviews_per_student = max(1, int(request.POST.get('reviews_per_student') or 2))
            cfg.peer_weight_pct = Decimal(request.POST.get('peer_weight_pct') or '30')
            cfg.teacher_weight_pct = Decimal(request.POST.get('teacher_weight_pct') or '70')
            cfg.outlier_threshold_pct = Decimal(request.POST.get('outlier_threshold_pct') or '25')
            cfg.anonymous = request.POST.get('anonymous') == 'on'
            cfg.save()
            if rubric_changed and item_rubric_impact['has_graded_data']:
                res_stat = reset_course_items_for_rubric_change(
                    [course_item],
                    actor_user=request.user,
                    reason='Đổi Rubric trong cấu hình Đánh giá chéo',
                )
                messages.warning(
                    request,
                    f'Đã đổi Rubric và reset {res_stat["reset_attempts"]} bài làm ({res_stat["reset_ai"]} kết quả AI, '
                    f'{res_stat["reset_grades"]} mục Sổ điểm) để chấm lại từ đầu theo Rubric mới.',
                )
            else:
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
        'item_rubric_impact': item_rubric_impact,
        'old_effective_rubric_id': old_effective_rubric_id or '',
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
            lvl_key = (request.POST.get(f'crit_level_{crit.id}') or '').strip()
            if lvl_key:
                scores_map[f'level_{crit.id}'] = lvl_key
            scores_map[f'comment_{crit.id}'] = request.POST.get(f'crit_comment_{crit.id}', '')
        try:
            submit_peer_review(
                assignment,
                scores_map,
                overall_comment=request.POST.get('overall_comment', ''),
                direct_score=request.POST.get('direct_score'),
            )
            messages.success(request, 'Đã lưu kết quả đánh giá chéo thành công!')
            if classroom:
                return redirect('lms:classroom_detail', code=classroom.code)
            return redirect('lms:peer_review_inbox')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))

    existing_scores = {
        s.criterion_id: s for s in assignment.criterion_scores.select_related('criterion').all()
    }
    rubric_matrix = build_rubric_matrix(cfg.rubric) if (cfg and cfg.rubric_id) else None
    selected_levels = {
        cid: match_score_to_level_key(sc.criterion, sc.score)
        for cid, sc in existing_scores.items()
    }
    show_author = bool(is_staff or (cfg and not cfg.anonymous))
    preview_data = inspect_attempt_preview(assignment.submission_attempt, anonymous=not show_author)
    return render(request, 'lms/peer_review/evaluate.html', {
        'title': f'Đánh giá chéo: {assignment.anonymous_label or "Bài nộp"}',
        'nav_tab': ['lms'],
        'assignment': assignment,
        'attempt': assignment.submission_attempt,
        'classroom': classroom,
        'cfg': cfg,
        'criteria': criteria,
        'rubric_matrix': rubric_matrix,
        'existing_scores': existing_scores,
        'selected_levels': selected_levels,
        'is_reviewer': is_reviewer,
        'show_author': show_author,
        'preview_data': preview_data,
    })
