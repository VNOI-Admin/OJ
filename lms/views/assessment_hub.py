"""Unified Assessment & Evaluation Center views: Hub, Grading Queue, Item Analysis, Paper Exam, Matrix & TT22 Bank."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from lms.models import (
    COGNITIVE_LEVEL_CHOICES,
    GRADE_LEVEL_CHOICES,
    QUESTION_TYPE_CHOICES,
    ExamMatrixTemplate,
    FeedbackCommentTemplate,
    LabSession,
    OpenAccessShare,
    PaperExamBatch,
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
from lms.services.exam_psychometrics import (
    compute_ctt_psychometric_report,
    count_batch_online_submissions,
    export_analysis_report_docx,
    export_answer_key_xlsx,
    export_offline_import_template_xlsx,
    parse_and_grade_offline_excel,
)
from lms.services.paper_exam import (
    export_paper_exam_docx,
    export_paper_exam_pdf,
    generate_shuffled_exam_variants,
)
from lms.services.scoring import (
    generate_quiz_from_matrix,
    get_quiz_exam_code_config,
    parse_statement_points_map,
    sync_paper_batch_to_quiz_online,
    unsync_paper_batch_from_quiz_online,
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
    managed_cls_ids = list(teacher_managed_classrooms_qs(request.user).values_list('id', flat=True))
    lab_exam_count = LabSession.objects.filter(classroom_id__in=managed_cls_ids, session_mode='exam').count()
    active_lab_exam_count = LabSession.objects.filter(classroom_id__in=managed_cls_ids, session_mode='exam', status='active').count()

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
            'lab_exams': lab_exam_count,
            'active_lab_exams': active_lab_exam_count,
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


def _visible_paper_batches_qs(user):
    qs = PaperExamBatch.objects.select_related('quiz__subject', 'owner__user')
    if user.is_superuser:
        return qs
    profile = get_profile(user)
    return qs.filter(Q(owner=profile) | Q(quiz__in=visible_quizzes_queryset(user))).distinct()


@login_required
def item_analysis_view(request):
    """Unified CTT Psychometric & TT 22 Exam Analysis (Online Classroom, QR Open Access, Offline Paper Batch + Word/Excel/PDF)."""
    _require_teacher(request.user)
    profile = get_profile(request.user)

    quizzes = visible_quizzes_queryset(request.user).order_by('-updated_at')[:100]
    shares = (
        OpenAccessShare.objects.all() if request.user.is_superuser
        else OpenAccessShare.objects.filter(owner=profile)
    ).order_by('-created_at')[:100]
    batches = list(_visible_paper_batches_qs(request.user).order_by('-created_at')[:80])
    batch_online_counts = count_batch_online_submissions(batches)
    classrooms = teacher_managed_classrooms_qs(request.user).order_by('-created_at')[:80]

    quiz_id = (request.GET.get('quiz_id') or '').strip()
    share_id = (request.GET.get('share_id') or '').strip()
    batch_id = (request.GET.get('batch_id') or '').strip()
    classroom_id = (request.GET.get('classroom_id') or '').strip()
    include_offline = request.GET.get('include_offline', '1') != '0'
    batch_source = (request.GET.get('batch_source') or 'all').strip()
    if batch_source not in ('all', 'offline', 'online'):
        batch_source = 'all'
    sort_mode = (request.GET.get('sort') or 'master').strip()

    analysis = None
    if batch_id.isdigit():
        analysis = compute_ctt_psychometric_report(
            request.user, batch_id=int(batch_id), batch_source=batch_source,
        )
    elif quiz_id.isdigit():
        analysis = compute_ctt_psychometric_report(
            request.user,
            quiz_id=int(quiz_id),
            classroom_id=int(classroom_id) if classroom_id.isdigit() else None,
            include_offline=include_offline,
        )
    elif share_id.isdigit():
        analysis = compute_ctt_psychometric_report(request.user, share_id=int(share_id))
    elif batches and (batches[0].offline_results or batch_online_counts.get(batches[0].id, 0) > 0):
        first_b = batches[0]
        batch_id = str(first_b.id)
        analysis = compute_ctt_psychometric_report(
            request.user, batch_id=first_b.id, batch_source=batch_source,
        )
    elif quizzes.exists():
        first_q = quizzes.first()
        quiz_id = str(first_q.id)
        analysis = compute_ctt_psychometric_report(request.user, quiz_id=first_q.id)

    export_fmt = (request.GET.get('export') or '').strip().lower()
    if export_fmt in ('xlsx', 'pdf') and analysis:
        headers = ['Câu', 'Nội dung tóm tắt', 'Mức độ', 'Chủ đề', 'Đúng / Tổng', 'Tỷ lệ đúng (%)', 'Độ khó (P)', 'Phân biệt (D)', 'Tương quan (r)', 'Đáp án sai phổ biến', 'Nhận xét']
        rows = [
            [
                r['label'], r['stem'], r['cognitive_level'], r['topic_name'],
                f'{r["correct"]}/{r["total"]}', r['accuracy_pct'], r['difficulty_p'],
                r['discrimination_d'] if r['discrimination_d'] is not None else '—',
                r['point_biserial_r'] if r['point_biserial_r'] is not None else '—',
                r['top_wrong'], r['remark'],
            ]
            for r in analysis['item_rows']
        ]
        sub = (
            f'Tổng bài: {analysis["submission_count"]} · TB: {analysis["avg_score"] or "—"} · '
            f'SD: {analysis["std_dev"] if analysis["std_dev"] is not None else "—"} · '
            f'Cronbach α: {analysis["cronbach_alpha"] if analysis["cronbach_alpha"] is not None else "—"}'
        )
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
        'title': 'Phân tích khảo thí & Báo cáo kết quả kiểm tra',
        'nav_tab': ['lms'],
        'quizzes': quizzes,
        'shares': shares,
        'batches': batches,
        'batch_online_counts': batch_online_counts,
        'classrooms': classrooms,
        'selected_quiz_id': quiz_id,
        'selected_share_id': share_id,
        'selected_batch_id': batch_id,
        'selected_classroom_id': classroom_id,
        'include_offline': include_offline,
        'batch_source': batch_source,
        'sort_mode': sort_mode,
        'analysis': analysis,
        'teacher_display_name': request.user.get_full_name() or request.user.username,
    })


@login_required
def item_analysis_export_docx(request):
    """Export official Ministry-format Word (.docx) Exam Analysis Report for Online, QR, or Offline Batch."""
    _require_teacher(request.user)
    params = request.POST if request.method == 'POST' else request.GET
    quiz_id = (params.get('quiz_id') or '').strip()
    share_id = (params.get('share_id') or '').strip()
    batch_id = (params.get('batch_id') or '').strip()
    classroom_id = (params.get('classroom_id') or '').strip()
    include_offline = params.get('include_offline', '1') != '0'

    batch_source = (params.get('batch_source') or 'all').strip()
    if batch_source not in ('all', 'offline', 'online'):
        batch_source = 'all'

    report = None
    if batch_id.isdigit():
        report = compute_ctt_psychometric_report(
            request.user, batch_id=int(batch_id), batch_source=batch_source,
        )
    elif quiz_id.isdigit():
        report = compute_ctt_psychometric_report(
            request.user,
            quiz_id=int(quiz_id),
            classroom_id=int(classroom_id) if classroom_id.isdigit() else None,
            include_offline=include_offline,
        )
    elif share_id.isdigit():
        report = compute_ctt_psychometric_report(request.user, share_id=int(share_id))

    if not report:
        raise Http404('Không tìm thấy dữ liệu phân tích để xuất báo cáo.')

    meta = {
        'department_name': params.get('department_name') or report.get('department_name'),
        'school_name': params.get('school_name') or report.get('school_name'),
        'exam_period': params.get('exam_period') or 'KIỂM TRA GIỮA HỌC KÌ II',
        'school_year': params.get('school_year') or '2026 – 2027',
        'subject_name': params.get('subject_name') or report.get('subject_name'),
        'grade_label': params.get('grade_label') or report.get('grade_label'),
        'duration_minutes': params.get('duration_minutes') or report.get('duration_minutes') or 45,
        'teacher_name': params.get('teacher_name') or (request.user.get_full_name() or request.user.username),
        'location_name': params.get('location_name') or 'Cần Thơ',
        'total_enrolled': params.get('total_enrolled') or report.get('total_enrolled'),
        'absent_count': params.get('absent_count') if params.get('absent_count') not in (None, '') else report.get('absent_count'),
        'strengths': params.get('strengths'),
        'weaknesses': params.get('weaknesses'),
        'causes': params.get('causes'),
        'remedies': params.get('remedies'),
        'recommendations': params.get('recommendations'),
    }
    docx_bytes = export_analysis_report_docx(report, meta=meta)
    resp = HttpResponse(
        docx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    resp['Content-Disposition'] = 'attachment; filename="BaoCaoPhanTichKetQua_CSOJ.docx"'
    return resp


@login_required
def quiz_paper_export(request, quiz_id):
    """Shuffle a CT 2018 Quiz into N paper exam codes, persist mapping as PaperExamBatch & export Word/PDF/Excel Key."""
    _require_teacher(request.user)
    quiz = get_object_or_404(visible_quizzes_queryset(request.user).select_related('subject'), pk=quiz_id)
    ec_cfg = get_quiz_exam_code_config(quiz)
    profile = get_profile(request.user)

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
        dept_name = (request.POST.get('department_name') or 'SỞ GD&ĐT TP. CẦN THƠ').strip()[:160]
        school_name = (request.POST.get('school_name') or 'TRƯỜNG THPT CHUYÊN / CSOJ LMS').strip()[:120]
        exam_title = (request.POST.get('exam_title') or quiz.title).strip()[:160]
        shuffle_q = request.POST.get('shuffle_questions') in ('1', 'on', 'true')
        shuffle_c = request.POST.get('shuffle_choices') in ('1', 'on', 'true')
        compact_choices = request.POST.get('compact_choices', '1') in ('1', 'on', 'true')
        sync_to_online = request.POST.get('sync_to_online') in ('1', 'on', 'true')
        save_batch = (request.POST.get('save_batch', '1') in ('1', 'on', 'true')) or sync_to_online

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
        created_batch = None
        if save_batch and profile:
            created_batch = PaperExamBatch.objects.create(
                quiz=quiz,
                owner=profile,
                title=exam_title,
                department_name=dept_name,
                school_name=school_name,
                duration_minutes=duration,
                exam_codes=[v['exam_code'] for v in variants],
                variants_snapshot=variants,
            )
            if sync_to_online:
                sync_paper_batch_to_quiz_online(quiz, created_batch)

        n_out = len(variants)
        if fmt == 'save_only':
            extra_sync = ' và đã ĐỒNG BỘ sang đề kiểm tra Online (thí sinh chỉ random trong nhóm mã đề này)' if (sync_to_online and created_batch) else ''
            messages.success(
                request,
                f'Đã lưu đợt trộn đề "{exam_title}" ({n_out} mã đề: {", ".join(v["exam_code"] for v in variants)}) kèm bảng ánh xạ về đề gốc{extra_sync}!',
            )
            return redirect('lms:quiz_paper_export', quiz_id=quiz.id)
        if fmt == 'xlsx_key':
            data = export_answer_key_xlsx(variants, title=exam_title)
            resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            resp['Content-Disposition'] = f'attachment; filename="DapAn_{quiz.id}_{n_out}MaDe.xlsx"'
            return resp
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

    saved_batches = list(_visible_paper_batches_qs(request.user).filter(quiz=quiz)[:20])
    online_counts_map = count_batch_online_submissions(saved_batches)
    active_online_batch_id = ec_cfg.get('paper_batch_id') if ec_cfg.get('mode') == 'paper_batch' else None
    return render(request, 'lms/assessment/paper_export.html', {
        'title': f'Trộn & Xuất đề thi giấy: {quiz.title}',
        'nav_tab': ['lms'],
        'quiz': quiz,
        'question_count': quiz.quiz_questions.count(),
        'total_points': quiz.total_points(),
        'exam_code_cfg': ec_cfg,
        'saved_batches': saved_batches,
        'online_counts_map': online_counts_map,
        'active_online_batch_id': active_online_batch_id,
    })


@login_required
@require_GET
def paper_batch_download(request, batch_id, kind):
    """Download saved paper batch artifacts: docx, pdf, answer_key (Excel template), or offline_template."""
    _require_teacher(request.user)
    batch = get_object_or_404(_visible_paper_batches_qs(request.user), pk=batch_id)
    variants = batch.variants_snapshot or []
    n_out = len(variants)

    if kind == 'answer_key':
        data = export_answer_key_xlsx(variants, title=batch.title)
        resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="DapAn_Batch{batch.id}_{n_out}MaDe.xlsx"'
        return resp
    if kind == 'offline_template':
        data = export_offline_import_template_xlsx(batch)
        resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="MauNapChamOffline_Batch{batch.id}.xlsx"'
        return resp
    if kind == 'pdf':
        data = export_paper_exam_pdf(
            batch.quiz, variants, school_name=batch.school_name, exam_title=batch.title,
            duration_minutes=batch.duration_minutes, compact_choices=True,
        )
        resp = HttpResponse(data, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="DeGiay_Batch{batch.id}_{n_out}MaDe.pdf"'
        return resp
    if kind == 'docx':
        data = export_paper_exam_docx(
            batch.quiz, variants, school_name=batch.school_name, exam_title=batch.title,
            duration_minutes=batch.duration_minutes, compact_choices=True,
        )
        resp = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        resp['Content-Disposition'] = f'attachment; filename="DeGiay_Batch{batch.id}_{n_out}MaDe.docx"'
        return resp
    raise Http404('Định dạng tải không hợp lệ.')


@login_required
@require_POST
def paper_batch_import_offline(request, batch_id):
    """Import offline graded Excel results into a saved PaperExamBatch and redirect to CTT Psychometric Analysis."""
    _require_teacher(request.user)
    batch = get_object_or_404(_visible_paper_batches_qs(request.user), pk=batch_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or batch.owner_id == profile.id):
        raise PermissionDenied('Chỉ giáo viên tạo đợt trộn đề này mới được nạp dữ liệu chấm offline.')

    f = request.FILES.get('offline_excel')
    if not f:
        messages.error(request, 'Vui lòng chọn file Excel (.xlsx) chứa dữ liệu chấm offline.')
        return redirect('lms:quiz_paper_export', quiz_id=batch.quiz_id)

    try:
        total_enr = int(request.POST.get('total_enrolled') or 0)
        absent_c = int(request.POST.get('absent_count') or 0)
    except ValueError:
        total_enr, absent_c = 0, 0

    try:
        res = parse_and_grade_offline_excel(batch, f, total_enrolled=total_enr, absent_count=absent_c)
        msg = (
            f'Đã nạp & tự động chấm + ánh xạ về đề gốc cho {res["imported_count"]} bài làm '
            f'({len(res["classes"])} lớp: {", ".join(res["classes"])}).'
        )
        if res['warnings']:
            msg += f' ({len(res["warnings"])} cảnh báo nhỏ.)'
        messages.success(request, msg)
        return redirect(f"{reverse('lms:item_analysis')}?batch_id={batch.id}")
    except Exception as exc:
        messages.error(request, f'Lỗi đọc file Excel chấm offline: {exc}')
        return redirect('lms:quiz_paper_export', quiz_id=batch.quiz_id)


@login_required
@require_POST
def paper_batch_sync_online(request, batch_id):
    """Sync (or unsync) a saved PaperExamBatch as the active exam-code pool for Online LMS & QR attempts."""
    _require_teacher(request.user)
    batch = get_object_or_404(_visible_paper_batches_qs(request.user), pk=batch_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or batch.owner_id == profile.id or batch.quiz.owner_id == profile.id):
        raise PermissionDenied('Bạn không có quyền đồng bộ đợt trộn đề này sang đề online.')

    action = (request.POST.get('action') or 'sync').strip()
    if action == 'unsync':
        unsync_paper_batch_from_quiz_online(batch.quiz)
        messages.info(request, f'Đã tắt đồng bộ Online cho đợt "{batch.title}". Đề online chuyển về chế độ trộn ngẫu nhiên riêng.')
    else:
        sync_paper_batch_to_quiz_online(batch.quiz, batch)
        codes_str = ', '.join(str(c) for c in (batch.exam_codes or []))
        messages.success(
            request,
            f'Đã đồng bộ đợt "{batch.title}" ({codes_str}) sang đề kiểm tra Online! '
            'Thí sinh thi trên máy / QR sẽ chỉ random trong nhóm mã đề này và kết quả tự động gộp vào mục Phân tích của đợt.',
        )
    return redirect('lms:quiz_paper_export', quiz_id=batch.quiz_id)


@login_required
@require_POST
def paper_batch_delete(request, batch_id):
    _require_teacher(request.user)
    batch = get_object_or_404(PaperExamBatch, pk=batch_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or batch.owner_id == profile.id):
        raise PermissionDenied('Bạn không có quyền xóa đợt trộn đề này.')
    quiz = batch.quiz
    qid = batch.quiz_id
    ec_cfg = get_quiz_exam_code_config(quiz)
    if ec_cfg.get('mode') == 'paper_batch' and ec_cfg.get('paper_batch_id') == batch.id:
        unsync_paper_batch_from_quiz_online(quiz)
    batch.delete()
    messages.info(request, 'Đã xóa đợt trộn đề đã lưu.')
    return redirect('lms:quiz_paper_export', quiz_id=qid)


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
        if action == 'edit_meta':
            new_title = (request.POST.get('title') or '').strip()
            if not new_title:
                messages.error(request, 'Tên mẫu Ma trận đề không được để trống.')
            else:
                subj_id = (request.POST.get('subject') or '').strip()
                matrix.title = new_title[:255]
                matrix.description = (request.POST.get('description') or '').strip()
                matrix.subject_id = int(subj_id) if subj_id.isdigit() else None
                try:
                    matrix.grade_level = int(request.POST.get('grade_level') or 0)
                except ValueError:
                    pass
                try:
                    matrix.duration_minutes = max(5, int(request.POST.get('duration_minutes') or matrix.duration_minutes or 45))
                except ValueError:
                    pass
                sh_scope = request.POST.get('share_scope', matrix.share_scope)
                if sh_scope in ('private', 'department', 'public_teachers'):
                    matrix.share_scope = sh_scope
                matrix.save(update_fields=['title', 'description', 'subject', 'grade_level', 'duration_minutes', 'share_scope', 'updated_at'])
                messages.success(request, f'Đã cập nhật thông tin Ma trận "{matrix.title}".')
        elif action == 'edit_row':
            idx_raw = (request.POST.get('row_idx') or '').strip()
            if idx_raw.isdigit() and 0 <= int(idx_raw) < len(rows):
                r_idx = int(idx_raw)
                topic_id = (request.POST.get('topic_id') or '').strip()
                topic_label = 'Tất cả chủ đề'
                if topic_id.isdigit():
                    tp = Topic.objects.filter(pk=int(topic_id)).first()
                    if tp:
                        topic_label = str(tp)
                qtype = request.POST.get('question_type', rows[r_idx].get('question_type', 'mcq'))
                try:
                    row_pts = Decimal(str(request.POST.get('points') or rows[r_idx].get('points') or '0.25').replace(',', '.')).quantize(Decimal('0.01'))
                except Exception:
                    row_pts = Decimal('0.25')
                stmt_pts = {}
                if qtype == 'true_false':
                    stmt_pts = parse_statement_points_map({
                        k: request.POST.get(f'tf_pts_{k}') for k in ('a', 'b', 'c', 'd')
                    })
                    if stmt_pts:
                        sum_st = sum((Decimal(v) for v in stmt_pts.values()), Decimal('0.00'))
                        if sum_st > Decimal('0.00'):
                            row_pts = sum_st.quantize(Decimal('0.01'))
                updated_row = {
                    'topic_id': int(topic_id) if topic_id.isdigit() else None,
                    'topic_label': topic_label,
                    'question_type': qtype,
                    'cognitive_level': request.POST.get('cognitive_level', ''),
                    'count': max(1, int(request.POST.get('count') or 1)),
                    'points': str(row_pts),
                }
                if stmt_pts:
                    updated_row['statement_points'] = stmt_pts
                rows[r_idx] = updated_row
                matrix.rows = rows
                matrix.save(update_fields=['rows', 'updated_at'])
                messages.success(request, f'Đã cập nhật dòng đặc tả #{r_idx + 1}.')
        elif action == 'add_row':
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
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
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
        elif action == 'edit':
            tid = request.POST.get('template_id')
            tpl = get_object_or_404(FeedbackCommentTemplate, pk=tid)
            if tpl.is_official and not is_lms_admin(request.user):
                raise PermissionDenied('Chỉ quản trị LMS mới được sửa mẫu nhận xét chuẩn.')
            if not tpl.is_official and tpl.owner_id != profile.id and not request.user.is_superuser:
                raise PermissionDenied('Bạn không có quyền sửa mẫu của giáo viên khác.')
            new_txt = (request.POST.get('text') or '').strip()
            new_cat = request.POST.get('category', tpl.category)
            valid_cats = {c[0] for c in FeedbackCommentTemplate.CATEGORY_CHOICES}
            if not new_txt:
                messages.error(request, 'Nội dung câu nhận xét không được để trống.')
            else:
                tpl.text = new_txt[:400]
                if new_cat in valid_cats:
                    tpl.category = new_cat
                if is_lms_admin(request.user):
                    tpl.is_official = (request.POST.get('is_official') == '1')
                    if tpl.is_official:
                        tpl.owner = None
                tpl.save()
                messages.success(request, 'Đã cập nhật câu nhận xét mẫu TT 22.')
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
