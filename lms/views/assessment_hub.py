"""Unified Assessment & Evaluation Center views: Hub, Grading Queue, Item Analysis, Paper Exam, Matrix & TT22 Bank."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from lms.models import (
    COGNITIVE_LEVEL_CHOICES,
    GRADE_LEVEL_CHOICES,
    QUESTION_TYPE_CHOICES,
    ExamMatrixTemplate,
    FeedbackCommentTemplate,
    OpenAccessShare,
    PeerReviewAssignment,
    PeerReviewConfig,
    Quiz,
    Rubric,
    Subject,
    Topic,
)
from lms.permissions import (
    get_profile,
    get_user_department_ids,
    is_lms_admin,
    is_lms_teacher,
    visible_questions_queryset,
    visible_quizzes_queryset,
    visible_topics_queryset,
)
from lms.services.assessment_tools import (
    collect_grading_queue,
    compute_item_analysis,
    export_matrix_document,
    teacher_managed_classrooms_qs,
    visible_feedback_templates,
)
from lms.services.data_exchange.exporters import export_tabular_pdf, export_tabular_xlsx
from lms.services.pagination import paginate_queryset
from lms.services.paper_exam import (
    export_paper_exam_docx,
    export_paper_exam_pdf,
    generate_shuffled_exam_variants,
)
from lms.services.scoring import (
    generate_quiz_from_matrix,
    get_quiz_exam_code_config,
    parse_statement_points_map,
)


def _require_teacher(user):
    if not is_lms_teacher(user):
        raise PermissionDenied('Chức năng Kiểm tra & Đánh giá chỉ dành cho giáo viên.')


def _visible_matrices_qs(user):
    if user.is_superuser:
        return ExamMatrixTemplate.objects.all()
    profile = get_profile(user)
    return ExamMatrixTemplate.objects.filter(
        Q(owner=profile) | Q(share_scope='public_teachers')
    ).distinct()


@login_required
def assessment_hub(request):
    """Unified Assessment & Evaluation Hub consolidating Question Bank, Quiz, Paper Export, Rubric/Peer, Queue & Analytics."""
    _require_teacher(request.user)
    profile = get_profile(request.user)

    pending_queue = collect_grading_queue(request.user)
    course_ids = list(teacher_managed_classrooms_qs(request.user).values_list('course_id', flat=True))

    active_peer_count = PeerReviewConfig.objects.filter(
        is_enabled=True, course_item__module__course_id__in=course_ids,
    ).count()
    question_count = visible_questions_queryset(request.user).filter(is_archived=False).count()
    quiz_count = visible_quizzes_queryset(request.user).count()
    matrix_count = _visible_matrices_qs(request.user).count()
    rubric_count = Rubric.objects.filter(
        Q(owner=profile) | Q(share_scope='public_teachers')
    ).distinct().count() if not request.user.is_superuser else Rubric.objects.count()
    recent_quizzes = visible_quizzes_queryset(request.user).annotate(q_cnt=Count('quiz_questions')).order_by('-updated_at')[:6]
    managed_classrooms = teacher_managed_classrooms_qs(request.user).order_by('-created_at')[:8]

    return render(request, 'lms/assessment/hub.html', {
        'title': 'Trung tâm Kiểm tra & Đánh giá',
        'nav_tab': ['lms'],
        'kpis': {
            'pending_grade': len(pending_queue),
            'active_peer': active_peer_count,
            'questions': question_count,
            'quizzes': quiz_count,
            'matrices': matrix_count,
            'rubrics': rubric_count,
        },
        'recent_quizzes': recent_quizzes,
        'managed_classrooms': managed_classrooms,
    })


@login_required
def grading_queue_view(request):
    """Unified manual grading queue + per-Classroom & per-QR score publish/lock controls."""
    _require_teacher(request.user)
    from lms.models import CourseItem

    source = (request.GET.get('source') or '').strip()
    q = (request.GET.get('q') or '').strip()

    queue = collect_grading_queue(request.user, source_filter=source, q=q)
    pagination = paginate_queryset(request, queue, default_per_page=20)
    feedback_templates = list(visible_feedback_templates(request.user)[:20])

    # Per-QR Open Access Shares for direct grading & score publish/lock right inside Grading Queue
    profile = get_profile(request.user)
    shares_qs = (
        OpenAccessShare.objects.all() if request.user.is_superuser
        else OpenAccessShare.objects.filter(owner=profile)
    ).select_related('resource', 'quiz').annotate(
        total_subs=Count('submissions', distinct=True),
        pending_subs=Count('submissions', filter=Q(submissions__needs_manual_grading=True), distinct=True),
    ).order_by('-created_at')[:30]
    qr_shares_summary = list(shares_qs)

    # Per-Classroom score publication summary (strictly per-Classroom/CourseItem, never root Resource)
    managed_cls = list(teacher_managed_classrooms_qs(request.user).select_related('course').order_by('-created_at')[:30])
    classrooms_publish_summary = []
    if managed_cls:
        cids = [c.course_id for c in managed_cls]
        items_by_course = {}
        for it in CourseItem.objects.filter(module__course_id__in=cids).select_related('module'):
            items_by_course.setdefault(it.module.course_id, []).append(it)
        for cls in managed_cls:
            c_items = items_by_course.get(cls.course_id, [])
            pub_cnt = sum(1 for it in c_items if it.scores_published)
            classrooms_publish_summary.append({
                'classroom': cls,
                'total_items': len(c_items),
                'published_count': pub_cnt,
                'locked_count': len(c_items) - pub_cnt,
            })

    return render(request, 'lms/assessment/grading_queue.html', {
        'title': 'Hàng đợi chấm bài & Công bố điểm',
        'nav_tab': ['lms'],
        'queue_items': pagination['items'],
        'pagination': pagination,
        'feedback_templates': feedback_templates,
        'qr_shares_summary': qr_shares_summary,
        'classrooms_publish_summary': classrooms_publish_summary,
        'filters': {'source': source, 'q': q},
    })


@login_required
def item_analysis_view(request):
    """Exam & Open-Share Item Analysis (top missed questions, NB/TH/VD breakdown, score distribution + PDF/Excel)."""
    _require_teacher(request.user)
    profile = get_profile(request.user)

    quizzes = visible_quizzes_queryset(request.user).order_by('-updated_at')[:100]
    shares = (
        OpenAccessShare.objects.all() if request.user.is_superuser
        else OpenAccessShare.objects.filter(owner=profile)
    ).order_by('-created_at')[:100]

    quiz_id = (request.GET.get('quiz_id') or '').strip()
    share_id = (request.GET.get('share_id') or '').strip()
    analysis = None
    if quiz_id.isdigit():
        analysis = compute_item_analysis(request.user, quiz_id=int(quiz_id))
    elif share_id.isdigit():
        analysis = compute_item_analysis(request.user, share_id=int(share_id))
    elif quizzes.exists():
        first_q = quizzes.first()
        quiz_id = str(first_q.id)
        analysis = compute_item_analysis(request.user, quiz_id=first_q.id)

    export_fmt = (request.GET.get('export') or '').strip().lower()
    if export_fmt in ('xlsx', 'pdf') and analysis:
        headers = ['Câu', 'Nội dung tóm tắt', 'Mức độ', 'Chủ đề', 'Lượt trả lời', 'Đúng', 'Tỷ lệ đúng (%)', 'Đáp án sai phổ biến', 'Nhận định']
        rows = [
            [
                r['label'], r['stem'], r['cognitive_level'], r['topic_name'],
                r['total'], r['correct'], r['accuracy_pct'], r['top_wrong'], r['difficulty_label'],
            ]
            for r in analysis['item_rows']
        ]
        sub = f'Tổng bài: {analysis["submission_count"]} · Điểm TB (hệ 10): {analysis["avg_score"] or "—"}'
        if export_fmt == 'pdf':
            data = export_tabular_pdf(f'PHÂN TÍCH ĐỀ: {analysis["source_title"]}', headers, rows, subtitle=sub, force_landscape=True)
            resp = HttpResponse(data, content_type='application/pdf')
            resp['Content-Disposition'] = 'attachment; filename="PhanTichDe_CSOJ.pdf"'
            return resp
        data = export_tabular_xlsx(f'PHÂN TÍCH ĐỀ: {analysis["source_title"]}', headers, rows, subtitle=sub, sheet_name='PhanTichDe')
        resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="PhanTichDe_CSOJ.xlsx"'
        return resp

    return render(request, 'lms/assessment/item_analysis.html', {
        'title': 'Phân tích đề & Chẩn đoán lỗ hổng kiến thức',
        'nav_tab': ['lms'],
        'quizzes': quizzes,
        'shares': shares,
        'selected_quiz_id': quiz_id,
        'selected_share_id': share_id,
        'analysis': analysis,
    })


@login_required
def quiz_paper_export(request, quiz_id):
    """Shuffle a CT 2018 Quiz into N paper exam codes (default 4 chars, customizable 2..8 chars) & export Word/PDF."""
    _require_teacher(request.user)
    quiz = get_object_or_404(visible_quizzes_queryset(request.user).select_related('subject'), pk=quiz_id)
    ec_cfg = get_quiz_exam_code_config(quiz)

    if request.method == 'POST':
        fmt = (request.POST.get('format') or 'docx').strip().lower()
        try:
            num_variants = max(1, min(12, int(request.POST.get('num_variants') or ec_cfg['num_codes'] or 4)))
        except ValueError:
            num_variants = 4
        raw_code_len = (request.POST.get('code_length') or '').strip()
        if raw_code_len:
            try:
                code_length = max(2, min(8, int(raw_code_len)))
            except ValueError:
                code_length = 4
        else:
            code_length = None if (request.POST.get('start_code') or '').strip() else (ec_cfg['code_length'] or 4)
        try:
            duration = max(5, min(240, int(request.POST.get('duration_minutes') or 45)))
        except ValueError:
            duration = 45

        start_code = (request.POST.get('start_code') or '').strip()[:12]
        custom_codes = (request.POST.get('custom_codes') or '').strip()[:300]
        school_name = (request.POST.get('school_name') or 'TRƯỜNG THPT CHUYÊN / CSOJ LMS').strip()[:120]
        exam_title = (request.POST.get('exam_title') or quiz.title).strip()[:160]
        shuffle_q = request.POST.get('shuffle_questions') in ('1', 'on', 'true')
        shuffle_c = request.POST.get('shuffle_choices') in ('1', 'on', 'true')
        compact_choices = request.POST.get('compact_choices', '1') in ('1', 'on', 'true')

        if quiz.quiz_questions.count() == 0:
            messages.error(request, 'Đề kiểm tra chưa có câu hỏi nào. Hãy thêm câu hỏi trước khi xuất đề giấy.')
            return redirect('lms:quiz_builder', quiz_id=quiz.id)

        variants = generate_shuffled_exam_variants(
            quiz,
            num_variants=num_variants,
            start_code=start_code,
            code_length=code_length,
            custom_codes=custom_codes,
            shuffle_questions=shuffle_q,
            shuffle_choices=shuffle_c,
        )
        n_out = len(variants)
        if fmt == 'pdf':
            data = export_paper_exam_pdf(
                quiz, variants, school_name=school_name, exam_title=exam_title,
                duration_minutes=duration, compact_choices=compact_choices,
            )
            resp = HttpResponse(data, content_type='application/pdf')
            resp['Content-Disposition'] = f'attachment; filename="DeGiay_{quiz.id}_{n_out}MaDe.pdf"'
            return resp
        data = export_paper_exam_docx(
            quiz, variants, school_name=school_name, exam_title=exam_title,
            duration_minutes=duration, compact_choices=compact_choices,
        )
        resp = HttpResponse(
            data,
            content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        )
        resp['Content-Disposition'] = f'attachment; filename="DeGiay_{quiz.id}_{n_out}MaDe.docx"'
        return resp

    return render(request, 'lms/assessment/paper_export.html', {
        'title': f'Trộn & Xuất đề thi giấy: {quiz.title}',
        'nav_tab': ['lms'],
        'quiz': quiz,
        'question_count': quiz.quiz_questions.count(),
        'total_points': quiz.total_points(),
        'exam_code_cfg': ec_cfg,
    })


@login_required
def peer_rubric_hub(request):
    """Unified Rubric + Peer Assessment Command Center showing all Rubrics & active Peer Review rounds."""
    _require_teacher(request.user)
    profile = get_profile(request.user)
    dept_ids = get_user_department_ids(request.user)

    if request.user.is_superuser:
        rubrics_qs = Rubric.objects.all()
    else:
        q = Q(owner=profile) | Q(share_scope='public_teachers')
        if dept_ids:
            q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
        rubrics_qs = Rubric.objects.filter(q).distinct()
    rubrics = rubrics_qs.select_related('subject', 'owner__user').annotate(criteria_count=Count('criteria')).order_by('-id')[:30]

    course_ids = list(teacher_managed_classrooms_qs(request.user).values_list('course_id', flat=True))
    peer_configs = (
        PeerReviewConfig.objects.filter(course_item__module__course_id__in=course_ids)
        .select_related('course_item__module__course__classroom', 'rubric')
        .order_by('-is_enabled', '-id')
    )
    peer_rounds = []
    for cfg in peer_configs:
        item = cfg.course_item
        asgs = PeerReviewAssignment.objects.filter(course_item=item)
        total_a = asgs.count()
        done_a = asgs.filter(status='completed').count()
        peer_rounds.append({
            'cfg': cfg,
            'item': item,
            'classroom': item.classroom,
            'total': total_a,
            'done': done_a,
            'pct': round((done_a / total_a) * 100) if total_a else 0,
        })

    return render(request, 'lms/assessment/peer_rubric_hub.html', {
        'title': 'Rubric & Đánh giá chéo (Tập trung)',
        'nav_tab': ['lms'],
        'rubrics': rubrics,
        'peer_rounds': peer_rounds,
        'subjects': Subject.objects.filter(is_active=True),
    })


# ===========================================================================
# REUSABLE CT 2018 EXAM MATRIX TEMPLATES
# ===========================================================================

@login_required
def matrix_list_create(request):
    _require_teacher(request.user)
    profile = get_profile(request.user)

    if request.method == 'POST':
        title = (request.POST.get('title') or '').strip()
        if not title:
            messages.error(request, 'Vui lòng nhập tên mẫu Ma trận đề.')
        else:
            subj_id = request.POST.get('subject')
            m = ExamMatrixTemplate.objects.create(
                title=title[:255],
                description=(request.POST.get('description') or '').strip(),
                owner=profile,
                subject_id=int(subj_id) if (subj_id and subj_id.isdigit()) else None,
                grade_level=int(request.POST.get('grade_level') or 0),
                duration_minutes=max(5, int(request.POST.get('duration_minutes') or 45)),
                share_scope=request.POST.get('share_scope', 'private'),
                rows=[],
            )
            messages.success(request, f'Đã tạo mẫu Ma trận "{m.title}". Hãy thêm các dòng đặc tả câu hỏi.')
            return redirect('lms:matrix_detail', matrix_id=m.id)

    qs = _visible_matrices_qs(request.user).select_related('subject', 'owner__user')
    q = (request.GET.get('q') or '').strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
    pagination = paginate_queryset(request, qs, default_per_page=12)

    return render(request, 'lms/assessment/matrix_list.html', {
        'title': 'Mẫu Ma trận đề chuẩn CT 2018',
        'nav_tab': ['lms'],
        'matrices': pagination['items'],
        'pagination': pagination,
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'q': q,
    })


@login_required
def matrix_detail(request, matrix_id):
    _require_teacher(request.user)
    matrix = get_object_or_404(_visible_matrices_qs(request.user).select_related('subject', 'owner__user'), pk=matrix_id)
    profile = get_profile(request.user)
    can_edit = request.user.is_superuser or matrix.owner_id == profile.id

    if request.method == 'POST':
        if not can_edit:
            raise PermissionDenied('Bạn chỉ được chỉnh sửa mẫu Ma trận do chính mình tạo.')
        action = request.POST.get('action')
        rows = list(matrix.rows or [])
        if action == 'add_row':
            topic_id = (request.POST.get('topic_id') or '').strip()
            topic_label = 'Tất cả chủ đề'
            if topic_id.isdigit():
                tp = Topic.objects.filter(pk=int(topic_id)).first()
                if tp:
                    topic_label = str(tp)
            qtype = request.POST.get('question_type', 'mcq')
            row_pts = Decimal(str(request.POST.get('points') or '0.25').replace(',', '.')).quantize(Decimal('0.01'))
            stmt_pts = {}
            if qtype == 'true_false':
                stmt_pts = parse_statement_points_map({
                    k: request.POST.get(f'tf_pts_{k}') for k in ('a', 'b', 'c', 'd')
                })
                if stmt_pts:
                    sum_st = sum((Decimal(v) for v in stmt_pts.values()), Decimal('0.00'))
                    if sum_st > Decimal('0.00'):
                        row_pts = sum_st.quantize(Decimal('0.01'))
            new_row = {
                'topic_id': int(topic_id) if topic_id.isdigit() else None,
                'topic_label': topic_label,
                'question_type': qtype,
                'cognitive_level': request.POST.get('cognitive_level', ''),
                'count': max(1, int(request.POST.get('count') or 1)),
                'points': str(row_pts),
            }
            if stmt_pts:
                new_row['statement_points'] = stmt_pts
            rows.append(new_row)
            matrix.rows = rows
            matrix.save(update_fields=['rows', 'updated_at'])
            messages.success(request, 'Đã thêm dòng đặc tả vào Ma trận đề.')
        elif action == 'delete_row':
            idx_raw = request.POST.get('row_idx', '')
            if idx_raw.isdigit() and 0 <= int(idx_raw) < len(rows):
                rows.pop(int(idx_raw))
                matrix.rows = rows
                matrix.save(update_fields=['rows', 'updated_at'])
                messages.info(request, 'Đã xóa dòng khỏi Ma trận.')
        return redirect('lms:matrix_detail', matrix_id=matrix.id)

    topics = visible_topics_queryset(request.user, subject=matrix.subject if matrix.subject_id else None)
    has_tf_per_stmt_rows = any(
        isinstance(r, dict) and r.get('question_type') == 'true_false' and r.get('statement_points')
        for r in (matrix.rows or [])
    )
    return render(request, 'lms/assessment/matrix_detail.html', {
        'title': f'Ma trận đề: {matrix.title}',
        'nav_tab': ['lms'],
        'matrix': matrix,
        'can_edit': can_edit,
        'topics': topics,
        'type_choices': QUESTION_TYPE_CHOICES,
        'level_choices': COGNITIVE_LEVEL_CHOICES,
        'tf_choices': Quiz.TF_SCORING_CHOICES,
        'has_tf_per_stmt_rows': has_tf_per_stmt_rows,
    })


@login_required
@require_POST
def matrix_generate_quiz(request, matrix_id):
    """Generate a live CT 2018 Quiz directly from a saved ExamMatrixTemplate."""
    _require_teacher(request.user)
    matrix = get_object_or_404(_visible_matrices_qs(request.user), pk=matrix_id)
    if not matrix.rows:
        messages.error(request, 'Ma trận chưa có dòng đặc tả nào.')
        return redirect('lms:matrix_detail', matrix_id=matrix.id)

    profile = get_profile(request.user)
    quiz_title = (request.POST.get('quiz_title') or f'{matrix.title} (Sinh từ ma trận)').strip()[:255]
    tf_mode = request.POST.get('tf_scoring_mode') or ''
    if tf_mode not in ('progressive', 'equal', 'custom_count', 'per_statement'):
        has_stmt = any(
            isinstance(r, dict) and r.get('question_type') == 'true_false' and r.get('statement_points')
            for r in (matrix.rows or [])
        )
        tf_mode = 'per_statement' if has_stmt else 'progressive'

    tf_cfg = {}
    if tf_mode == 'custom_count':
        count_pcts = {}
        for k, def_v in (('1', '10'), ('2', '25'), ('3', '50'), ('4', '100')):
            raw_p = (request.POST.get(f'tf_pct_{k}') or '').strip().replace(',', '.')
            try:
                dv = max(Decimal('0'), min(Decimal('100'), Decimal(raw_p))) if raw_p else Decimal(def_v)
                count_pcts[k] = str(dv.normalize()) if dv == dv.to_integral() else str(dv.quantize(Decimal('0.01')))
            except Exception:
                count_pcts[k] = def_v
        tf_cfg['count_pcts'] = count_pcts
    elif tf_mode == 'per_statement':
        def_stmt_pts = parse_statement_points_map({
            k: request.POST.get(f'tf_stmt_pts_{k}') for k in ('a', 'b', 'c', 'd')
        })
        if def_stmt_pts:
            tf_cfg['statement_points'] = def_stmt_pts

    quiz = Quiz.objects.create(
        title=quiz_title,
        description=matrix.description,
        owner=profile,
        subject=matrix.subject,
        grade_level=matrix.grade_level,
        tf_scoring_mode=tf_mode,
        shuffle_questions=True,
        shuffle_choices=True,
    )
    bank_qs = visible_questions_queryset(request.user).filter(is_archived=False)
    if matrix.subject_id:
        bank_qs = bank_qs.filter(Q(subject=matrix.subject) | Q(subject__isnull=True))
    res = generate_quiz_from_matrix(
        quiz, matrix.rows, bank_qs,
        tf_scoring_mode=tf_mode,
        tf_scoring_config=tf_cfg or None,
    )
    msg = f'Đã tạo đề "{quiz.title}" với {res["added"]} câu hỏi từ Ma trận!'
    if res['shortfalls']:
        msg += ' Thiếu câu hỏi ở ngân hàng: ' + ' '.join(res['shortfalls'])
    messages.success(request, msg)
    return redirect('lms:quiz_builder', quiz_id=quiz.id)


@login_required
@require_GET
def matrix_export(request, matrix_id, fmt):
    _require_teacher(request.user)
    matrix = get_object_or_404(_visible_matrices_qs(request.user).select_related('subject'), pk=matrix_id)
    fmt = fmt.lower()
    if fmt not in ('xlsx', 'pdf'):
        raise Http404('Chỉ hỗ trợ xlsx hoặc pdf.')
    data = export_matrix_document(matrix, fmt=fmt)
    if fmt == 'pdf':
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="MaTranDe_{matrix.id}.pdf"'
        return resp
    resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="MaTranDe_{matrix.id}.xlsx"'
    return resp


@login_required
@require_POST
def matrix_delete(request, matrix_id):
    _require_teacher(request.user)
    matrix = get_object_or_404(ExamMatrixTemplate, pk=matrix_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or matrix.owner_id == profile.id):
        raise PermissionDenied('Bạn không có quyền xóa mẫu Ma trận này.')
    matrix.delete()
    messages.info(request, 'Đã xóa mẫu Ma trận đề.')
    return redirect('lms:matrix_list_create')


# ===========================================================================
# TT 22 FEEDBACK COMMENT BANK
# ===========================================================================

@login_required
def feedback_bank_view(request):
    _require_teacher(request.user)
    profile = get_profile(request.user)

    if request.method == 'POST':
        action = request.POST.get('action', 'create')
        if action == 'create':
            txt = (request.POST.get('text') or '').strip()
            cat = request.POST.get('category', 'good')
            is_off = (request.POST.get('is_official') == '1') and is_lms_admin(request.user)
            if txt:
                FeedbackCommentTemplate.objects.create(
                    owner=None if is_off else profile,
                    category=cat,
                    text=txt[:400],
                    is_official=is_off,
                )
                messages.success(request, 'Đã thêm câu nhận xét mẫu TT 22.')
        elif action == 'delete':
            tid = request.POST.get('template_id')
            tpl = get_object_or_404(FeedbackCommentTemplate, pk=tid)
            if tpl.is_official and not is_lms_admin(request.user):
                raise PermissionDenied('Chỉ quản trị LMS mới được xóa mẫu nhận xét chuẩn.')
            if not tpl.is_official and tpl.owner_id != profile.id and not request.user.is_superuser:
                raise PermissionDenied('Bạn không có quyền xóa mẫu của giáo viên khác.')
            tpl.delete()
            messages.info(request, 'Đã xóa câu nhận xét mẫu.')
        return redirect('lms:feedback_bank')

    cat_filter = (request.GET.get('category') or '').strip()
    qs = visible_feedback_templates(request.user)
    if cat_filter:
        qs = qs.filter(category=cat_filter)

    return render(request, 'lms/assessment/feedback_bank.html', {
        'title': 'Ngân hàng nhận xét mẫu (Thông tư 22)',
        'nav_tab': ['lms'],
        'templates_list': qs,
        'category_choices': FeedbackCommentTemplate.CATEGORY_CHOICES,
        'cat_filter': cat_filter,
        'is_admin': is_lms_admin(request.user),
    })
