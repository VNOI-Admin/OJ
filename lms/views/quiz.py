"""Question Bank, AI Prompt->JSON Import, Excel/Word Import, Quiz Builder, Autosave, Submit & Essay Grading."""

from decimal import Decimal
import json
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from lms.models import (
    COGNITIVE_LEVEL_CHOICES,
    GRADE_LEVEL_CHOICES,
    QUESTION_TYPE_CHOICES,
    SHARE_SCOPE_CHOICES,
    Attempt,
    CourseItem,
    Department,
    EssayAttachment,
    Question,
    Quiz,
    QuizQuestion,
    QuizSubmission,
    Resource,
    ResourceTag,
    Subject,
    Topic,
)
from lms.models.quiz import COMPOSITE_QUESTION_TYPES
from lms.permissions import (
    can_access_course_item,
    get_profile,
    get_user_department_ids,
    is_class_staff,
    is_lms_admin,
    is_lms_teacher,
    visible_questions_queryset,
    visible_quizzes_queryset,
    visible_topics_queryset,
)
from lms.services.catalogs import grouped_topics_for_user
from lms.services.pagination import paginate_queryset
from lms.services.ai_question_import import (
    build_ai_question_prompt,
    build_direct_quiz_ai_prompt,
    cleanup_orphan_exam_only_questions,
    commit_direct_quiz_from_ai,
    commit_imported_questions,
    generate_excel_template_bytes,
    parse_and_validate_ai_json,
    parse_docx_questions,
    parse_excel_questions,
    promote_quiz_questions_to_bank,
)
from lms.services.scoring import (
    extract_quiz_answers_from_post,
    generate_quiz_from_matrix,
    get_quiz_display_config,
    get_quiz_exam_code_config,
    get_quiz_tf_scoring_config,
    grade_essay_in_submission,
    grade_quiz_attempt,
    normalize_composite_payload,
    parse_statement_points_map,
    regrade_course_item_quiz,
    resolve_exam_codes,
)
from lms.services.storage import (
    ASSIGNMENT_ALLOWED_EXTS,
    MAX_ASSIGNMENT_UPLOAD_BYTES,
    safe_resolve_private_path,
    save_uploaded_private_file,
)


def _require_teacher(user):
    if not is_lms_teacher(user):
        raise PermissionDenied('Chỉ giáo viên mới được truy cập Ngân hàng câu hỏi & Đề kiểm tra.')


@login_required
def question_bank_list(request):
    _require_teacher(request.user)
    qs = visible_questions_queryset(request.user).filter(is_archived=False).select_related(
        'subject', 'topic', 'owner__user',
    ).prefetch_related('tags')

    q = (request.GET.get('q') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    topic_id = (request.GET.get('topic') or '').strip()
    grade = (request.GET.get('grade') or '').strip()
    level = (request.GET.get('level') or '').strip()
    qtype = (request.GET.get('type') or '').strip()

    if q:
        qs = qs.filter(Q(stem__icontains=q) | Q(tags__name__icontains=q)).distinct()
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if topic_id.isdigit():
        qs = qs.filter(topic_id=int(topic_id))
    if grade.isdigit():
        qs = qs.filter(grade_level=int(grade))
    if level:
        qs = qs.filter(cognitive_level=level)
    if qtype:
        qs = qs.filter(question_type=qtype)

    pagination = paginate_queryset(request, qs.order_by('-id'), default_per_page=20)

    return render(request, 'lms/quiz/question_bank.html', {
        'title': 'Ngân hàng câu hỏi (Chuẩn CT 2018)',
        'nav_tab': ['lms'],
        'questions': pagination['items'],
        'total_count': pagination['total_count'],
        'pagination': pagination,
        'subjects': Subject.objects.filter(is_active=True),
        'topics': visible_topics_queryset(request.user),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'level_choices': COGNITIVE_LEVEL_CHOICES,
        'type_choices': QUESTION_TYPE_CHOICES,
        'filters': {
            'q': q, 'subject': subject_id, 'topic': topic_id,
            'grade': grade, 'level': level, 'type': qtype,
        },
    })


@login_required
def question_create_or_edit(request, question_id=None):
    _require_teacher(request.user)
    profile = get_profile(request.user)
    question = None
    if question_id:
        question = get_object_or_404(Question, pk=question_id)
        if not (request.user.is_superuser or question.owner_id == profile.id):
            raise PermissionDenied('Bạn chỉ được sửa câu hỏi của chính mình.')

    if request.method == 'POST':
        qtype = request.POST.get('question_type', 'mcq')
        stem = (request.POST.get('stem') or '').strip()
        if not stem:
            messages.error(request, 'Nội dung câu hỏi không được để trống.')
        else:
            payload = {}
            if qtype == 'mcq':
                choices = [
                    {'key': k, 'text': (request.POST.get(f'opt_{k}') or '').strip()}
                    for k in ('A', 'B', 'C', 'D')
                ]
                payload = {'choices': choices, 'correct': (request.POST.get('mcq_correct') or 'A').strip().upper()}
            elif qtype == 'true_false':
                stmts = []
                for k in ('a', 'b', 'c', 'd'):
                    st_obj = {
                        'key': k,
                        'text': (request.POST.get(f'tf_text_{k}') or '').strip(),
                        'is_true': request.POST.get(f'tf_ans_{k}') == 'true',
                    }
                    raw_pt = (request.POST.get(f'tf_pts_{k}') or '').strip().replace(',', '.')
                    if raw_pt:
                        try:
                            d_pt = Decimal(raw_pt)
                            if d_pt >= Decimal('0'):
                                st_obj['points'] = str(d_pt.quantize(Decimal('0.01')))
                        except Exception:
                            pass
                    st_lvl = (request.POST.get(f'tf_lvl_{k}') or '').strip()
                    if st_lvl in ('NB', 'TH', 'VD'):
                        st_obj['level'] = st_lvl
                    stmts.append(st_obj)
                payload = {'statements': stmts}
            elif qtype == 'short_answer':
                raw_acc = request.POST.get('accepted_answers', '')
                acc_list = [a.strip() for a in raw_acc.replace('\n', '|').split('|') if a.strip()]
                tol_raw = (request.POST.get('numeric_tolerance') or '').strip()
                tol = float(tol_raw) if tol_raw else None
                payload = {
                    'accepted_answers': acc_list,
                    'numeric_tolerance': tol,
                    'case_sensitive': request.POST.get('case_sensitive') == 'on',
                }
            elif qtype == 'essay':
                payload = {
                    'model_answer': (request.POST.get('model_answer') or '').strip(),
                    'grading_guide': (request.POST.get('grading_guide') or '').strip(),
                    'allow_attachment': request.POST.get('allow_attachment') == 'on',
                }
            elif qtype in COMPOSITE_QUESTION_TYPES:
                raw_comp = (request.POST.get('composite_payload_json') or '').strip()
                try:
                    comp_obj = json.loads(raw_comp) if raw_comp else {}
                except ValueError:
                    comp_obj = {}
                if not isinstance(comp_obj, dict):
                    comp_obj = {}
                comp_obj['passage_title'] = (request.POST.get('passage_title') or comp_obj.get('passage_title') or '').strip()
                comp_obj['shuffle_sub_questions'] = request.POST.get('shuffle_sub_questions') == 'on'
                comp_obj['shuffle_sub_choices'] = request.POST.get('shuffle_sub_choices') == 'on'
                payload = normalize_composite_payload(comp_obj)
                if not payload.get('sub_questions'):
                    messages.error(request, 'Dạng Đọc hiểu / Câu hỏi chùm cần ít nhất 1 câu hỏi con có nội dung.')
                    return render(request, 'lms/quiz/question_form.html', {
                        'title': f'Sửa câu hỏi #{question.id}' if question else 'Thêm câu hỏi mới',
                        'nav_tab': ['lms'],
                        'question': question,
                        'composite_payload_json': json.dumps(payload, ensure_ascii=False),
                        'subjects': Subject.objects.filter(is_active=True),
                        'grouped_topics': grouped_topics_for_user(request.user),
                        'topics': visible_topics_queryset(request.user),
                        'departments': Department.objects.filter(is_active=True),
                        'grade_choices': GRADE_LEVEL_CHOICES,
                        'level_choices': COGNITIVE_LEVEL_CHOICES,
                        'type_choices': QUESTION_TYPE_CHOICES,
                        'share_choices': SHARE_SCOPE_CHOICES,
                    })

            subj_id = request.POST.get('subject')
            topic_id = request.POST.get('topic')
            pts = Decimal(request.POST.get('default_points') or '1.00')

            if question is None:
                question = Question(owner=profile)
            question.subject_id = int(subj_id) if (subj_id and subj_id.isdigit()) else None
            if topic_id and topic_id.isdigit():
                allowed_topic = visible_topics_queryset(request.user).filter(pk=int(topic_id)).first()
                question.topic_id = allowed_topic.id if allowed_topic else None
            else:
                question.topic_id = None
            question.grade_level = int(request.POST.get('grade_level') or 0)
            question.cognitive_level = request.POST.get('cognitive_level', 'NB')
            question.question_type = qtype
            question.stem = stem
            question.payload = payload
            question.explanation = (request.POST.get('explanation') or '').strip()
            question.default_points = pts
            question.share_scope = request.POST.get('share_scope', 'private')
            question.save()

            dept_ids = request.POST.getlist('shared_departments')
            if dept_ids:
                if not is_lms_admin(request.user):
                    allowed_depts = get_user_department_ids(request.user)
                    dept_ids = [d for d in dept_ids if str(d).isdigit() and int(d) in allowed_depts]
                question.shared_departments.set(dept_ids)
            elif question.share_scope != 'department':
                question.shared_departments.clear()
            tags_raw = (request.POST.get('tags_text') or '').strip()
            tag_objs = [ResourceTag.objects.get_or_create(name=t.strip()[:64])[0] for t in tags_raw.split(',') if t.strip()]
            question.tags.set(tag_objs)

            messages.success(request, f'Đã lưu câu hỏi #{question.id}.')
            return redirect('lms:question_bank_list')

    composite_init = (
        normalize_composite_payload(question.payload)
        if (question and question.question_type in COMPOSITE_QUESTION_TYPES)
        else {'passage_title': '', 'shuffle_sub_questions': False, 'shuffle_sub_choices': True, 'sub_questions': []}
    )

    return render(request, 'lms/quiz/question_form.html', {
        'title': f'Sửa câu hỏi #{question.id}' if question else 'Thêm câu hỏi mới',
        'nav_tab': ['lms'],
        'question': question,
        'composite_payload_json': json.dumps(composite_init, ensure_ascii=False),
        'subjects': Subject.objects.filter(is_active=True),
        'grouped_topics': grouped_topics_for_user(request.user),
        'topics': visible_topics_queryset(request.user),
        'departments': Department.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'level_choices': COGNITIVE_LEVEL_CHOICES,
        'type_choices': QUESTION_TYPE_CHOICES,
        'share_choices': SHARE_SCOPE_CHOICES,
    })


@login_required
def question_ai_import(request):
    """2-step AI Prompt Generator -> Structured JSON Parser & MathJax Preview -> Bulk Commit."""
    _require_teacher(request.user)
    profile = get_profile(request.user)
    subjects = Subject.objects.filter(is_active=True)
    topics = visible_topics_queryset(request.user)
    departments = Department.objects.filter(is_active=True)

    selected_subject = None
    selected_grade = int(request.POST.get('grade_level') or request.GET.get('grade_level') or 0)
    subj_id = request.POST.get('subject_id') or request.GET.get('subject_id')
    if subj_id and str(subj_id).isdigit():
        selected_subject = Subject.objects.filter(pk=int(subj_id)).first()

    prompt_mode = request.POST.get('prompt_mode') or request.GET.get('prompt_mode') or 'convert'
    extra_instructions = request.POST.get('extra_instructions', '')
    raw_json = request.POST.get('raw_json', '')
    preview_result = None
    generated_prompt = ''

    filtered_topics = topics.filter(subject=selected_subject) if selected_subject else topics
    if selected_grade:
        filtered_topics = filtered_topics.filter(Q(grade_level=selected_grade) | Q(grade_level=0))

    action = request.POST.get('action', '')
    if request.method == 'POST' and action == 'commit_import':
        payload_json = request.POST.get('validated_payload_json', '[]')
        selected_indices = set(request.POST.getlist('selected_idx'))
        try:
            all_valid = json.loads(payload_json)
        except ValueError:
            all_valid = []
        chosen = [item for item in all_valid if str(item.get('index')) in selected_indices]
        if not chosen:
            messages.error(request, 'Vui lòng chọn ít nhất 1 câu hỏi để nhập.')
        else:
            share_scope = request.POST.get('share_scope', 'private')
            dept_ids = request.POST.getlist('shared_departments')
            if dept_ids and not is_lms_admin(request.user):
                allowed_depts = get_user_department_ids(request.user)
                dept_ids = [d for d in dept_ids if str(d).isdigit() and int(d) in allowed_depts]
            create_quiz_title = (request.POST.get('create_quiz_title') or '').strip()
            res = commit_imported_questions(
                chosen,
                owner=profile,
                subject=selected_subject,
                default_grade=selected_grade,
                share_scope=share_scope,
                shared_departments=dept_ids,
                create_quiz_title=create_quiz_title,
            )
            msg = f'Đã nhập thành công {len(res["questions"])} câu hỏi vào Ngân hàng!'
            if res['quiz']:
                msg += f' Đồng thời đã tạo đề "{res["quiz"].title}" và đưa vào Kho học liệu.'
                messages.success(request, msg)
                return redirect('lms:quiz_builder', quiz_id=res['quiz'].id)
            messages.success(request, msg)
            return redirect('lms:question_bank_list')

    elif request.method == 'POST' and action == 'preview_json':
        default_topic_id = request.POST.get('default_topic_id')
        default_topic = (
            visible_topics_queryset(request.user).filter(pk=int(default_topic_id)).first()
            if (default_topic_id and default_topic_id.isdigit())
            else None
        )
        preview_result = parse_and_validate_ai_json(
            raw_json,
            default_subject=selected_subject,
            default_topic=default_topic,
            default_grade=selected_grade,
            user=request.user,
        )

    # Always generate up-to-date copy-ready prompt for the selected subject/grade/topics
    matrix_rows = []
    if prompt_mode == 'generate':
        for qtype, cnt_key, default_pts in [
            ('mcq', 'cnt_mcq', '0.25'),
            ('true_false', 'cnt_tf', '1.0'),
            ('short_answer', 'cnt_sa', '0.5'),
            ('essay', 'cnt_essay', '2.0'),
            ('reading_passage', 'cnt_reading', '1.25'),
            ('cluster', 'cnt_cluster', '1.0'),
        ]:
            cnt = int(request.POST.get(cnt_key) or 0)
            if cnt > 0:
                matrix_rows.append({
                    'topic_code': filtered_topics[0].code if filtered_topics else '',
                    'cognitive_level': request.POST.get('gen_level', 'NB/TH/VD'),
                    'question_type': qtype,
                    'count': cnt,
                    'points': default_pts,
                })
    generated_prompt = build_ai_question_prompt(
        mode=prompt_mode,
        subject=selected_subject,
        grade_level=selected_grade,
        topics=filtered_topics[:25],
        matrix_rows=matrix_rows,
        extra_instructions=extra_instructions,
    )

    return render(request, 'lms/quiz/ai_import.html', {
        'title': 'Nhập câu hỏi bằng Prompt AI → JSON',
        'nav_tab': ['lms'],
        'subjects': subjects,
        'topics': filtered_topics,
        'departments': departments,
        'grade_choices': GRADE_LEVEL_CHOICES,
        'share_choices': SHARE_SCOPE_CHOICES,
        'selected_subject': selected_subject,
        'selected_grade': selected_grade,
        'prompt_mode': prompt_mode,
        'extra_instructions': extra_instructions,
        'generated_prompt': generated_prompt,
        'raw_json': raw_json,
        'preview_result': preview_result,
        'validated_json_str': json.dumps(preview_result['valid'], ensure_ascii=False) if preview_result else '[]',
    })


@login_required
def quiz_ai_direct_import(request):
    """Create a complete Quiz directly from Word/PDF/Image via AI Prompt -> JSON without needing a matrix.

    Teachers can choose per-question (or globally) whether to keep questions exam-only (`in_question_bank=False`,
    promotable later inside Quiz Builder), save immediately to a chosen Question Bank topic, or reuse an existing
    matching Question Bank entry.
    """
    _require_teacher(request.user)
    profile = get_profile(request.user)
    subjects = Subject.objects.filter(is_active=True)
    topics = visible_topics_queryset(request.user)
    departments = Department.objects.filter(is_active=True)

    selected_subject = None
    selected_grade = int(request.POST.get('grade_level') or request.GET.get('grade_level') or 0)
    subj_id = request.POST.get('subject_id') or request.GET.get('subject_id')
    if subj_id and str(subj_id).isdigit():
        selected_subject = Subject.objects.filter(pk=int(subj_id)).first()

    default_quiz_title = (request.POST.get('default_quiz_title') or request.GET.get('title') or '').strip()
    default_tf_mode = (request.POST.get('default_tf_mode') or 'progressive').strip()
    if default_tf_mode not in dict(Quiz.TF_SCORING_CHOICES):
        default_tf_mode = 'progressive'
    extra_instructions = request.POST.get('extra_instructions', '')
    raw_json = request.POST.get('raw_json', '')
    preview_result = None

    filtered_topics = topics.filter(subject=selected_subject) if selected_subject else topics
    if selected_grade:
        filtered_topics = filtered_topics.filter(Q(grade_level=selected_grade) | Q(grade_level=0))

    action = request.POST.get('action', '')
    if request.method == 'POST' and action == 'commit_direct_quiz':
        payload_json = request.POST.get('validated_payload_json', '[]')
        selected_indices = set(request.POST.getlist('selected_idx'))
        try:
            all_valid = json.loads(payload_json)
        except ValueError:
            all_valid = []

        chosen = []
        bank_decisions = {}
        for item in all_valid:
            idx_str = str(item.get('index'))
            if idx_str not in selected_indices:
                continue
            # Allow teacher to tweak points directly in preview
            raw_pts = (request.POST.get(f'points_{idx_str}') or '').strip().replace(',', '.')
            if raw_pts:
                try:
                    p_val = Decimal(raw_pts).quantize(Decimal('0.01'))
                    if p_val > 0:
                        item['points'] = str(p_val)
                except Exception:
                    pass
            b_mode = (request.POST.get(f'bank_mode_{idx_str}') or 'exam_only').strip()
            if b_mode not in ('exam_only', 'bank', 'reuse'):
                b_mode = 'exam_only'
            bank_decisions[idx_str] = {
                'mode': b_mode,
                'topic_id': (request.POST.get(f'topic_id_{idx_str}') or '').strip(),
            }
            chosen.append(item)

        quiz_title = (request.POST.get('quiz_title') or default_quiz_title or '').strip()
        if not chosen:
            messages.error(request, 'Vui lòng chọn ít nhất 1 câu hỏi để đưa vào đề kiểm tra.')
        elif not quiz_title:
            messages.error(request, 'Vui lòng nhập Tên đề kiểm tra.')
        else:
            bank_share_scope = request.POST.get('bank_share_scope', 'private')
            dept_ids = request.POST.getlist('bank_shared_departments')
            if dept_ids and not is_lms_admin(request.user):
                allowed_depts = get_user_department_ids(request.user)
                dept_ids = [d for d in dept_ids if str(d).isdigit() and int(d) in allowed_depts]

            res = commit_direct_quiz_from_ai(
                chosen,
                owner=profile,
                user=request.user,
                quiz_title=quiz_title,
                description=request.POST.get('description', ''),
                subject=selected_subject,
                default_grade=selected_grade,
                tf_scoring_mode=request.POST.get('tf_scoring_mode', default_tf_mode),
                shuffle_questions=request.POST.get('shuffle_questions') == 'on',
                shuffle_choices=request.POST.get('shuffle_choices') == 'on',
                review_policy=request.POST.get('review_policy', 'after_submit'),
                questions_per_page=request.POST.get('questions_per_page', 0),
                bank_decisions=bank_decisions,
                default_bank_topic_id=request.POST.get('default_bank_topic_id'),
                bank_share_scope=bank_share_scope,
                bank_shared_departments=dept_ids,
                publish_to_library=request.POST.get('publish_to_library') == 'on',
            )
            st = res['stats']
            parts_msg = [f'Đã tạo đề "{res["quiz"].title}" gồm {st["total"]} câu hỏi']
            details = []
            if st['in_bank']:
                details.append(f'{st["in_bank"]} câu đã đưa vào Ngân hàng')
            if st['exam_only']:
                details.append(f'{st["exam_only"]} câu giữ riêng cho đề (có thể đẩy vào Ngân hàng sau)')
            if st['reused']:
                details.append(f'{st["reused"]} câu tái sử dụng từ Ngân hàng')
            if st['skipped_bank_dups']:
                details.append(f'{st["skipped_bank_dups"]} câu trùng trong Ngân hàng được giữ riêng cho đề để tránh trùng lặp')
            if details:
                parts_msg.append(' (' + '; '.join(details) + ')')
            if res['resource']:
                parts_msg.append(' và đã đưa vào Kho học liệu gốc.')
            else:
                parts_msg.append('.')
            messages.success(request, ''.join(parts_msg))
            return redirect('lms:quiz_builder', quiz_id=res['quiz'].id)

    elif request.method == 'POST' and action == 'preview_json':
        default_topic_id = request.POST.get('default_topic_id')
        default_topic = (
            visible_topics_queryset(request.user).filter(pk=int(default_topic_id)).first()
            if (default_topic_id and default_topic_id.isdigit())
            else None
        )
        preview_result = parse_and_validate_ai_json(
            raw_json,
            default_subject=selected_subject,
            default_topic=default_topic,
            default_grade=selected_grade,
            user=request.user,
        )

    generated_prompt = build_direct_quiz_ai_prompt(
        subject=selected_subject,
        grade_level=selected_grade,
        topics=filtered_topics[:25],
        default_quiz_title=default_quiz_title,
        default_tf_mode=default_tf_mode,
        extra_instructions=extra_instructions,
    )

    exam_meta = (preview_result or {}).get('exam_meta') or {}
    suggested_title = exam_meta.get('quiz_title') or default_quiz_title
    suggested_desc = exam_meta.get('description') or ''
    suggested_tf = exam_meta.get('tf_scoring_mode') or default_tf_mode

    return render(request, 'lms/quiz/ai_direct_import.html', {
        'title': 'Tạo đề kiểm tra trực tiếp bằng Prompt AI (Word / PDF / Ảnh)',
        'nav_tab': ['lms'],
        'subjects': subjects,
        'topics': filtered_topics,
        'all_topics': topics,
        'departments': departments,
        'grade_choices': GRADE_LEVEL_CHOICES,
        'share_choices': SHARE_SCOPE_CHOICES,
        'tf_choices': Quiz.TF_SCORING_CHOICES,
        'review_choices': Quiz.REVIEW_POLICY_CHOICES,
        'selected_subject': selected_subject,
        'selected_grade': selected_grade,
        'default_quiz_title': default_quiz_title,
        'default_tf_mode': default_tf_mode,
        'extra_instructions': extra_instructions,
        'generated_prompt': generated_prompt,
        'raw_json': raw_json,
        'preview_result': preview_result,
        'suggested_title': suggested_title,
        'suggested_desc': suggested_desc,
        'suggested_tf': suggested_tf,
        'exam_meta': exam_meta,
        'validated_json_str': json.dumps(preview_result['valid'], ensure_ascii=False) if preview_result else '[]',
    })


@login_required
def question_file_import(request):
    """Import questions from uploaded Excel (.xlsx) or Word (.docx) file."""
    _require_teacher(request.user)
    profile = get_profile(request.user)
    subjects = Subject.objects.filter(is_active=True)
    topics = visible_topics_queryset(request.user)
    preview_result = None
    selected_subject = None
    selected_grade = int(request.POST.get('grade_level') or 0)
    subj_id = request.POST.get('subject_id')
    if subj_id and subj_id.isdigit():
        selected_subject = Subject.objects.filter(pk=int(subj_id)).first()

    if request.method == 'POST':
        action = request.POST.get('action', 'parse')
        if action == 'commit':
            all_valid = json.loads(request.POST.get('validated_payload_json', '[]') or '[]')
            selected_indices = set(request.POST.getlist('selected_idx'))
            chosen = [it for it in all_valid if str(it.get('index')) in selected_indices]
            if chosen:
                res = commit_imported_questions(
                    chosen,
                    owner=profile,
                    subject=selected_subject,
                    default_grade=selected_grade,
                    create_quiz_title=(request.POST.get('create_quiz_title') or '').strip(),
                )
                messages.success(request, f'Đã nhập {len(res["questions"])} câu hỏi từ tệp.')
                return redirect('lms:question_bank_list')
            messages.error(request, 'Chưa chọn câu hỏi nào.')
        else:
            f = request.FILES.get('import_file')
            if not f:
                messages.error(request, 'Vui lòng chọn file .xlsx hoặc .docx.')
            else:
                ext = os.path.splitext(f.name)[1].lower()
                if ext == '.xlsx':
                    preview_result = parse_excel_questions(f, default_subject=selected_subject, default_grade=selected_grade)
                elif ext == '.docx':
                    preview_result = parse_docx_questions(f, default_subject=selected_subject, default_grade=selected_grade)
                else:
                    messages.error(request, 'Chỉ hỗ trợ file .xlsx hoặc .docx.')

    return render(request, 'lms/quiz/file_import.html', {
        'title': 'Nhập câu hỏi từ Excel / Word',
        'nav_tab': ['lms'],
        'subjects': subjects,
        'topics': topics,
        'grade_choices': GRADE_LEVEL_CHOICES,
        'selected_subject': selected_subject,
        'selected_grade': selected_grade,
        'preview_result': preview_result,
        'validated_json_str': json.dumps(preview_result['valid'], ensure_ascii=False) if preview_result else '[]',
    })


@login_required
@require_GET
def download_excel_template(request):
    _require_teacher(request.user)
    data = generate_excel_template_bytes()
    resp = HttpResponse(
        data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    resp['Content-Disposition'] = 'attachment; filename="csoj_lms_question_template.xlsx"'
    return resp


def _apply_quiz_settings_post(quiz, request):
    """Shared canonical Quiz metadata & settings update logic (used by both Quiz List & Quiz Builder)."""
    new_title = (request.POST.get('title') or '').strip()
    if new_title:
        quiz.title = new_title[:255]
    if 'description' in request.POST:
        quiz.description = (request.POST.get('description') or '').strip()
    if 'subject' in request.POST:
        subj_raw = (request.POST.get('subject') or '').strip()
        quiz.subject_id = int(subj_raw) if subj_raw.isdigit() else None
    if 'grade_level' in request.POST:
        try:
            quiz.grade_level = int(request.POST.get('grade_level') or 0)
        except ValueError:
            pass
    tf_mode = request.POST.get('tf_scoring_mode', quiz.tf_scoring_mode)
    if tf_mode in ('progressive', 'equal', 'custom_count', 'per_statement'):
        quiz.tf_scoring_mode = tf_mode
    quiz.review_policy = request.POST.get('review_policy', quiz.review_policy)
    quiz.shuffle_questions = request.POST.get('shuffle_questions') == 'on'
    quiz.shuffle_choices = request.POST.get('shuffle_choices') == 'on'

    ec_mode = request.POST.get('exam_code_mode') if request.POST.get('exam_code_mode') in ('random', 'fixed', 'paper_batch') else 'random'
    try:
        ec_len = max(2, min(8, int(request.POST.get('exam_code_length') or 4)))
    except ValueError:
        ec_len = 4
    try:
        ec_num = max(1, min(20, int(request.POST.get('exam_code_num') or 4)))
    except ValueError:
        ec_num = 4
    ec_start = (request.POST.get('exam_code_start') or '').strip()[:12]
    ec_custom = (request.POST.get('exam_code_custom') or '').strip()[:300]
    mc = dict(quiz.matrix_config or {})

    synced_batch_obj = None
    if ec_mode == 'paper_batch':
        raw_pbid = (request.POST.get('exam_code_paper_batch_id') or '').strip()
        if raw_pbid.isdigit():
            from lms.models import PaperExamBatch
            synced_batch_obj = PaperExamBatch.objects.filter(pk=int(raw_pbid), quiz=quiz).first()
        if synced_batch_obj:
            b_codes = [str(c) for c in (synced_batch_obj.exam_codes or [])]
            mc['exam_code_config'] = {
                'mode': 'paper_batch',
                'paper_batch_id': synced_batch_obj.id,
                'paper_batch_title': synced_batch_obj.title,
                'code_length': len(b_codes[0]) if b_codes else ec_len,
                'num_codes': len(b_codes) or ec_num,
                'start_code': b_codes[0] if b_codes else (ec_start or '1001'),
                'custom_codes': ', '.join(b_codes),
            }
        else:
            ec_mode = 'random'
            mc['exam_code_config'] = {
                'mode': 'random',
                'code_length': ec_len,
                'num_codes': ec_num,
                'start_code': ec_start or str((10 ** (ec_len - 1)) + 1),
                'custom_codes': ec_custom,
            }
    else:
        mc['exam_code_config'] = {
            'mode': ec_mode,
            'code_length': ec_len,
            'num_codes': ec_num,
            'start_code': ec_start or str((10 ** (ec_len - 1)) + 1),
            'custom_codes': ec_custom,
        }
    # Persist custom Part II (True/False) scoring thresholds / default per-statement weights
    prev_tf_cfg = dict(mc.get('tf_scoring_config') or {})
    count_pcts = {}
    for k, def_v in (('1', '10'), ('2', '25'), ('3', '50'), ('4', '100')):
        raw_p = (request.POST.get(f'tf_pct_{k}') or '').strip().replace(',', '.')
        try:
            dv = max(Decimal('0'), min(Decimal('100'), Decimal(raw_p))) if raw_p else Decimal(def_v)
            count_pcts[k] = str(dv.normalize()) if dv == dv.to_integral() else str(dv.quantize(Decimal('0.01')))
        except Exception:
            count_pcts[k] = def_v
    stmt_pts = parse_statement_points_map({
        k: request.POST.get(f'tf_stmt_pts_{k}') for k in ('a', 'b', 'c', 'd')
    })
    prev_tf_cfg['count_pcts'] = count_pcts
    if stmt_pts:
        prev_tf_cfg['statement_points'] = stmt_pts
    mc['tf_scoring_config'] = prev_tf_cfg

    # Persist student exam pagination / display mode (all / single / group by section or N questions per page)
    disp_preset = (request.POST.get('display_mode_preset') or 'all').strip()
    raw_ps = (request.POST.get('display_page_size') or '').strip()
    try:
        parsed_ps = int(raw_ps) if raw_ps != '' else None
    except ValueError:
        parsed_ps = None

    if disp_preset == 'single':
        d_mode, d_group_by, d_page_size = 'single', 'count', 1
    elif disp_preset == 'group_section':
        d_mode, d_group_by = 'group', 'section'
        d_page_size = max(1, min(100, parsed_ps if (parsed_ps and parsed_ps > 0) else 5))
    elif disp_preset == 'group_count':
        if parsed_ps == 0:
            d_mode, d_group_by, d_page_size = 'all', 'count', 5
        elif parsed_ps == 1:
            d_mode, d_group_by, d_page_size = 'single', 'count', 1
        else:
            d_mode, d_group_by = 'group', 'count'
            d_page_size = max(2, min(100, parsed_ps or 5))
    else:
        d_mode, d_group_by = 'all', 'count'
        d_page_size = max(1, min(100, parsed_ps if (parsed_ps and parsed_ps > 0) else 5))

    mc['display_config'] = {
        'mode': d_mode,
        'group_by': d_group_by,
        'page_size': d_page_size,
        'allow_student_switch': request.POST.get('display_allow_switch') == 'on',
    }

    quiz.matrix_config = mc
    quiz.save()
    if ec_mode == 'paper_batch' and synced_batch_obj:
        return (
            f'Đã lưu thiết lập đề "{quiz.title}" · Đồng bộ Online theo đợt đề giấy '
            f'"{synced_batch_obj.title}" ({", ".join(str(c) for c in (synced_batch_obj.exam_codes or []))}).'
        )
    if ec_mode == 'fixed':
        preview_codes = resolve_exam_codes(
            num_variants=ec_num, start_code=ec_start, code_length=ec_len, custom_codes=ec_custom
        )
        return f'Đã lưu thiết lập đề "{quiz.title}" · Mã đề cố định: {", ".join(preview_codes)}.'
    return f'Đã cập nhật cấu hình đề "{quiz.title}".'


@login_required
def quiz_list(request):
    _require_teacher(request.user)
    profile = get_profile(request.user)

    # Inline right-pane settings save directly on Quiz List (zero page switch!)
    if request.method == 'POST' and request.POST.get('action') == 'update_settings':
        qid = (request.POST.get('quiz_id') or '').strip()
        target_quiz = get_object_or_404(Quiz, pk=qid)
        if not (request.user.is_superuser or (profile and target_quiz.owner_id == profile.id)):
            raise PermissionDenied('Bạn không có quyền chỉnh sửa cấu hình đề này.')
        msg = _apply_quiz_settings_post(target_quiz, request)
        messages.success(request, msg)
        return redirect(f"{reverse('lms:quiz_list')}?edit={target_quiz.id}")

    qs = (
        visible_quizzes_queryset(request.user)
        .select_related('subject', 'owner__user')
        .annotate(question_count=Count('quiz_questions'))
    )
    q = (request.GET.get('q') or '').strip()
    subject_id = (request.GET.get('subject') or '').strip()
    grade = (request.GET.get('grade') or '').strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if grade.isdigit():
        qs = qs.filter(grade_level=int(grade))

    edit_quiz = None
    edit_id = (request.GET.get('edit') or '').strip()
    if edit_id.isdigit():
        cand = Quiz.objects.select_related('subject', 'owner__user').filter(pk=int(edit_id)).first()
        if cand and (request.user.is_superuser or (profile and cand.owner_id == profile.id)):
            edit_quiz = cand

    pagination = paginate_queryset(request, qs.order_by('-updated_at', '-id'), default_per_page=15)
    return render(request, 'lms/quiz/quiz_list.html', {
        'title': 'Quản lý Đề kiểm tra (Quiz)',
        'nav_tab': ['lms'],
        'quizzes': pagination['items'],
        'pagination': pagination,
        'my_profile_id': profile.id if profile else None,
        'edit_quiz': edit_quiz,
        'edit_paper_batches': list(edit_quiz.paper_batches.order_by('-created_at')[:20]) if edit_quiz else [],
        'edit_exam_code_cfg': get_quiz_exam_code_config(edit_quiz) if edit_quiz else None,
        'edit_tf_scoring_cfg': get_quiz_tf_scoring_config(edit_quiz) if edit_quiz else None,
        'edit_display_cfg': get_quiz_display_config(edit_quiz) if edit_quiz else None,
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'tf_choices': Quiz.TF_SCORING_CHOICES,
        'review_choices': Quiz.REVIEW_POLICY_CHOICES,
        'filters': {'q': q, 'subject': subject_id, 'grade': grade},
    })


@login_required
@require_POST
def quiz_create(request):
    _require_teacher(request.user)
    profile = get_profile(request.user)
    title = (request.POST.get('title') or '').strip()
    if not title:
        messages.error(request, 'Vui lòng nhập tên đề kiểm tra.')
        return redirect('lms:quiz_list')

    subj_id = request.POST.get('subject')
    raw_qpp = (request.POST.get('questions_per_page') or '').strip()
    init_mc = {}
    if raw_qpp.isdigit():
        qpp_val = int(raw_qpp)
        if qpp_val == 1:
            init_mc['display_config'] = {'mode': 'single', 'group_by': 'count', 'page_size': 1, 'allow_student_switch': True}
        elif qpp_val > 1:
            init_mc['display_config'] = {'mode': 'group', 'group_by': 'count', 'page_size': min(100, qpp_val), 'allow_student_switch': True}
    quiz = Quiz.objects.create(
        title=title,
        description=(request.POST.get('description') or '').strip(),
        owner=profile,
        subject_id=int(subj_id) if (subj_id and subj_id.isdigit()) else None,
        grade_level=int(request.POST.get('grade_level') or 0),
        tf_scoring_mode=request.POST.get('tf_scoring_mode', 'progressive'),
        shuffle_questions=request.POST.get('shuffle_questions') == 'on',
        shuffle_choices=request.POST.get('shuffle_choices') == 'on',
        review_policy=request.POST.get('review_policy', 'after_submit'),
        matrix_config=init_mc,
    )
    messages.success(request, f'Đã tạo đề "{quiz.title}".')
    return redirect('lms:quiz_builder', quiz_id=quiz.id)


@login_required
def quiz_builder(request, quiz_id):
    _require_teacher(request.user)
    quiz = get_object_or_404(Quiz.objects.select_related('subject', 'owner__user'), pk=quiz_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or quiz.owner_id == profile.id):
        raise PermissionDenied('Bạn không có quyền chỉnh sửa đề này.')

    bank_qs = visible_questions_queryset(request.user).filter(is_archived=False).select_related('topic')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_question':
            qid = request.POST.get('question_id')
            pts = Decimal(request.POST.get('points') or '1.00')
            q = bank_qs.filter(pk=qid).first()
            if q:
                QuizQuestion.objects.get_or_create(
                    quiz=quiz, question=q, defaults={'order': quiz.quiz_questions.count(), 'points': pts},
                )
                messages.success(request, f'Đã thêm câu #{q.id} vào đề.')
        elif action == 'remove_question':
            qq_id = request.POST.get('qq_id')
            qq_obj = QuizQuestion.objects.filter(pk=qq_id, quiz=quiz).first()
            if qq_obj:
                removed_qid = qq_obj.question_id
                qq_obj.delete()
                cleanup_orphan_exam_only_questions([removed_qid])
            messages.info(request, 'Đã gỡ câu hỏi khỏi đề.')
        elif action == 'promote_to_bank':
            qids = request.POST.getlist('promote_question_ids')
            subj_id = request.POST.get('promote_subject_id')
            p_subj = Subject.objects.filter(pk=int(subj_id)).first() if (subj_id and subj_id.isdigit()) else quiz.subject
            p_grade = request.POST.get('promote_grade_level')
            p_scope = request.POST.get('promote_share_scope', 'private')
            p_depts = request.POST.getlist('promote_shared_departments')
            if p_depts and not is_lms_admin(request.user):
                allowed_depts = get_user_department_ids(request.user)
                p_depts = [d for d in p_depts if str(d).isdigit() and int(d) in allowed_depts]
            res = promote_quiz_questions_to_bank(
                quiz,
                qids,
                owner=profile,
                user=request.user,
                subject=p_subj,
                topic_id=request.POST.get('promote_topic_id'),
                grade_level=p_grade if (p_grade is not None and str(p_grade).isdigit()) else quiz.grade_level,
                share_scope=p_scope,
                shared_departments=p_depts,
            )
            if res['promoted'] > 0:
                extra = f' ({res["skipped_duplicates"]} câu bị bỏ qua vì đã trùng nội dung trong Ngân hàng)' if res['skipped_duplicates'] else ''
                messages.success(request, f'Đã đưa {res["promoted"]} câu hỏi vào Ngân hàng câu hỏi{extra}.')
            elif res['skipped_duplicates'] > 0:
                messages.warning(request, f'Không thể đẩy {res["skipped_duplicates"]} câu vì nội dung đã tồn tại trong Ngân hàng câu hỏi của bạn.')
            else:
                messages.info(request, 'Vui lòng chọn ít nhất 1 câu hỏi chưa có trong Ngân hàng để đẩy vào.')
        elif action == 'update_question_points':
            qq_id = request.POST.get('qq_id')
            qq_obj = QuizQuestion.objects.filter(pk=qq_id, quiz=quiz).first()
            if qq_obj:
                try:
                    new_pts = Decimal(str(request.POST.get('points') or '').replace(',', '.')).quantize(Decimal('0.01'))
                    if new_pts < Decimal('0'):
                        raise ValueError('negative')
                    qq_obj.points = new_pts
                    qq_obj.save(update_fields=['points'])
                    messages.success(request, f'Đã cập nhật điểm câu #{qq_obj.question_id} thành {new_pts}đ.')
                except Exception:
                    messages.error(request, 'Điểm câu hỏi không hợp lệ.')
        elif action == 'generate_matrix':
            qtype_m = request.POST.get('question_type') or ''
            row_stmt_pts = {}
            if qtype_m == 'true_false':
                row_stmt_pts = parse_statement_points_map({
                    k: request.POST.get(f'tf_row_pts_{k}') for k in ('a', 'b', 'c', 'd')
                })
            row = {
                'topic_id': request.POST.get('topic_id') or None,
                'cognitive_level': request.POST.get('cognitive_level') or '',
                'question_type': qtype_m,
                'count': int(request.POST.get('count') or 0),
                'points': request.POST.get('points') or '1.00',
            }
            if row_stmt_pts:
                row['statement_points'] = row_stmt_pts
            res = generate_quiz_from_matrix(quiz, [row], bank_qs)
            msg = f'Đã bốc ngẫu nhiên {res["added"]} câu hỏi theo ma trận.'
            if res['shortfalls']:
                msg += ' Lưu ý: ' + ' '.join(res['shortfalls'])
            messages.success(request, msg)
        elif action == 'publish_to_library':
            ct = ContentType.objects.get_for_model(Quiz)
            resource, created = Resource.objects.get_or_create(
                handler_code='quiz',
                content_type=ct,
                object_id=quiz.id,
                defaults={
                    'title': quiz.title,
                    'description': quiz.description,
                    'owner': profile,
                    'subject': quiz.subject,
                    'grade_level': quiz.grade_level,
                    'config': {'quiz_id': quiz.id},
                },
            )
            resource.create_new_version(
                payload={'quiz_id': quiz.id, 'question_count': quiz.quiz_questions.count()},
                changelog='Cập nhật phiên bản đề từ Quiz Builder',
                created_by=profile,
            )
            messages.success(request, f'Đã {"đưa đề vào" if created else "cập nhật phiên bản mới trong"} Kho học liệu!')
            return redirect('lms:library_detail', resource_id=resource.id)
        elif action == 'update_settings':
            msg = _apply_quiz_settings_post(quiz, request)
            messages.success(request, msg)
        return redirect('lms:quiz_builder', quiz_id=quiz.id)

    qqs = list(quiz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id'))
    existing_ids = {qq.question_id for qq in qqs}
    exam_only_qqs = [qq for qq in qqs if not qq.question.in_question_bank]
    available_questions = bank_qs.exclude(id__in=existing_ids)[:50]
    topics = visible_topics_queryset(request.user, subject=quiz.subject if quiz.subject_id else None)
    all_topics = visible_topics_queryset(request.user)
    departments = Department.objects.filter(is_active=True)

    return render(request, 'lms/quiz/quiz_builder.html', {
        'title': f'Soạn đề: {quiz.title}',
        'nav_tab': ['lms'],
        'quiz': quiz,
        'quiz_questions': qqs,
        'exam_only_qqs': exam_only_qqs,
        'exam_only_count': len(exam_only_qqs),
        'total_points': quiz.total_points(),
        'available_questions': available_questions,
        'topics': topics,
        'all_topics': all_topics,
        'departments': departments,
        'share_choices': SHARE_SCOPE_CHOICES,
        'subjects': Subject.objects.filter(is_active=True),
        'grade_choices': GRADE_LEVEL_CHOICES,
        'level_choices': COGNITIVE_LEVEL_CHOICES,
        'type_choices': QUESTION_TYPE_CHOICES,
        'tf_choices': Quiz.TF_SCORING_CHOICES,
        'review_choices': Quiz.REVIEW_POLICY_CHOICES,
        'exam_code_cfg': get_quiz_exam_code_config(quiz),
        'paper_batches': list(quiz.paper_batches.order_by('-created_at')[:20]),
        'tf_scoring_cfg': get_quiz_tf_scoring_config(quiz),
        'display_cfg': get_quiz_display_config(quiz),
    })


@login_required
@require_POST
def api_quiz_autosave(request, attempt_id):
    """Autosave in-progress student answers so F5/network drops never lose work."""
    profile = get_profile(request.user)
    attempt = get_object_or_404(Attempt.objects.select_related('course_item__module__course', 'course_item__resource'), pk=attempt_id)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if not can_access_course_item(request.user, attempt.course_item):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Phiên làm bài đã kết thúc.'}, status=400)
    if attempt.is_expired_server_side(grace_seconds=15):
        grade_quiz_attempt(attempt, attempt.answers or {}, is_auto_expire=True)
        return JsonResponse({'ok': False, 'expired': True, 'error': 'Đã hết giờ làm bài.'}, status=400)

    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    if data.get('attemptToken') != attempt.attempt_token:
        return JsonResponse({'ok': False, 'error': 'Invalid token'}, status=403)

    answers = data.get('answers')
    if isinstance(answers, dict):
        attempt.answers = answers
        attempt.save(update_fields=['answers', 'updated_at'])
    return JsonResponse({'ok': True})


@login_required
@require_POST
@transaction.atomic
def quiz_submit_view(request, attempt_id):
    """Submit a student Quiz Attempt (supports MCQ/TF/ShortAnswer + Essay text & file attachments)."""
    profile = get_profile(request.user)
    try:
        attempt = (
            Attempt.objects.select_for_update()
            .select_related('course_item__resource', 'course_item__module__course')
            .get(pk=attempt_id)
        )
    except Attempt.DoesNotExist:
        raise Http404('Phiên làm bài không tồn tại.')
    if not profile or attempt.profile_id != profile.id:
        raise PermissionDenied('Bạn không có quyền nộp bài cho phiên này.')
    if not can_access_course_item(request.user, attempt.course_item):
        raise PermissionDenied('Bạn không còn quyền truy cập bài kiểm tra này.')
    posted_token = (request.POST.get('attempt_token') or '').strip()
    if posted_token and posted_token != attempt.attempt_token:
        raise PermissionDenied('Mã phiên làm bài không hợp lệ.')
    if attempt.status == 'locked':
        messages.error(request, 'Bài làm đã bị khóa do vi phạm quy chế.')
        return redirect('lms:course_item_play', item_id=attempt.course_item_id)
    if attempt.status != 'in_progress':
        messages.info(request, 'Bài làm này đã được nộp trước đó.')
        return redirect('lms:course_item_play', item_id=attempt.course_item_id)

    is_expired = attempt.is_expired_server_side(grace_seconds=20)
    snapshot = attempt.attempt_snapshot or {}
    answers = extract_quiz_answers_from_post(request.POST, snapshot, base_answers=attempt.answers)
    if attempt.task_group_id:
        from lms.services.group_tasks import parse_member_checkin_from_post
        answers['group_checkin'] = parse_member_checkin_from_post(request.POST, attempt.task_group)

    qsub = grade_quiz_attempt(attempt, answers, is_auto_expire=is_expired)

    # Save any Essay file attachments securely
    if qsub:
        for q in snapshot.get('questions', []):
            if q['question_type'] != 'essay':
                continue
            qid = q['question_id']
            uploaded = request.FILES.get(f'essay_file_{qid}')
            if uploaded:
                try:
                    rel_path, orig_name = save_uploaded_private_file(
                        uploaded,
                        subdir=os.path.join('quiz_essays', f'sub_{qsub.id}'),
                        allowed_exts=ASSIGNMENT_ALLOWED_EXTS,
                        max_bytes=MAX_ASSIGNMENT_UPLOAD_BYTES,
                    )
                    EssayAttachment.objects.create(
                        quiz_submission=qsub,
                        question_id_snapshot=qid,
                        file_path=rel_path,
                        original_filename=orig_name,
                    )
                except ValidationError as exc:
                    messages.warning(request, f'Không thể lưu tệp đính kèm câu tự luận: {"; ".join(exc.messages)}')

    if attempt.task_group_id:
        messages.success(
            request,
            f'Đã nộp bài kiểm tra đại diện cho {attempt.task_group.name}! '
            'Điểm sẽ được gán cho từng thành viên sau khi giáo viên hậu kiểm.',
        )
    else:
        messages.success(request, 'Đã nộp bài kiểm tra thành công!')
    return redirect('lms:course_item_play', item_id=attempt.course_item_id)


@login_required
def quiz_manual_grade(request, item_id):
    """Teacher grading queue for Essay questions + explicit Regrade button for a CourseItem."""
    course_item = get_object_or_404(CourseItem.objects.select_related('module__course', 'resource'), pk=item_id)
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được chấm bài kiểm tra.')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'regrade_all':
            cnt = regrade_course_item_quiz(course_item)
            messages.success(request, f'Đã cập nhật đáp án từ Ngân hàng câu hỏi và chấm lại {cnt} bài làm!')
            return redirect('lms:quiz_manual_grade', item_id=course_item.id)

        sub_id = request.POST.get('submission_id')
        qsub = get_object_or_404(QuizSubmission.objects.select_related('attempt'), pk=sub_id, attempt__course_item=course_item)
        manual_map = {}
        for q in (qsub.attempt.attempt_snapshot or {}).get('questions', []):
            if q['question_type'] == 'essay':
                qid = str(q['question_id'])
                manual_map[qid] = {
                    'score': request.POST.get(f'essay_score_{qid}'),
                    'comment': request.POST.get(f'essay_comment_{qid}', ''),
                }
        grade_essay_in_submission(qsub, manual_map, get_profile(request.user))
        messages.success(request, f'Đã lưu điểm tự luận cho {qsub.attempt.profile.user.username}.')
        return redirect('lms:quiz_manual_grade', item_id=course_item.id)

    submissions = (
        QuizSubmission.objects.filter(attempt__course_item=course_item)
        .select_related('attempt__profile__user', 'quiz')
        .prefetch_related('essay_attachments')
        .order_by('-needs_manual_grading', '-created_at')
    )
    return render(request, 'lms/quiz/manual_grade.html', {
        'title': f'Chấm bài: {course_item.display_title}',
        'nav_tab': ['lms'],
        'course_item': course_item,
        'classroom': classroom,
        'submissions': submissions,
    })


@login_required
@require_GET
def secure_essay_attachment(request, attachment_id):
    att_file = get_object_or_404(
        EssayAttachment.objects.select_related('quiz_submission__attempt__course_item__module__course'),
        pk=attachment_id,
    )
    attempt = att_file.quiz_submission.attempt
    profile = get_profile(request.user)
    classroom = attempt.course_item.classroom
    from lms.models import CourseItemGroupMember
    is_teammate = bool(
        profile and attempt.task_group_id
        and CourseItemGroupMember.objects.filter(group_id=attempt.task_group_id, profile=profile).exists()
    )
    if not (
        (profile and attempt.profile_id == profile.id)
        or is_teammate
        or (classroom and is_class_staff(request.user, classroom))
    ):
        raise PermissionDenied('Không có quyền tải tệp đính kèm này.')
    abs_path = safe_resolve_private_path(att_file.file_path)
    if not os.path.isfile(abs_path):
        raise Http404('Tệp không tồn tại.')
    from lms.services.storage import build_private_file_response
    resp = build_private_file_response(abs_path, as_attachment=True, filename=att_file.original_filename)
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Content-Security-Policy'] = 'sandbox;'
    return resp


@login_required
@require_POST
def question_archive_toggle(request, question_id):
    _require_teacher(request.user)
    q = get_object_or_404(Question, pk=question_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or q.owner_id == profile.id):
        raise PermissionDenied('Bạn chỉ được lưu trữ câu hỏi của chính mình.')
    q.is_archived = not q.is_archived
    q.save(update_fields=['is_archived', 'updated_at'])
    messages.info(request, f'Đã {"lưu trữ" if q.is_archived else "khôi phục"} câu hỏi #{q.id}.')
    return redirect('lms:question_bank_list')


@login_required
@require_POST
def quiz_delete(request, quiz_id):
    _require_teacher(request.user)
    quiz = get_object_or_404(Quiz, pk=quiz_id)
    profile = get_profile(request.user)
    if not (request.user.is_superuser or quiz.owner_id == profile.id):
        raise PermissionDenied('Bạn không có quyền xóa đề này.')
    if quiz.submissions.exists():
        messages.error(request, 'Không thể xóa đề đã có học sinh làm bài.')
        return redirect('lms:quiz_list')
    ct = ContentType.objects.get_for_model(Quiz)
    if Resource.objects.filter(handler_code='quiz', content_type=ct, object_id=quiz.id, course_items__isnull=False).exists():
        messages.error(request, 'Đề này đang được gắn vào lớp học nên không thể xóa cứng.')
        return redirect('lms:quiz_list')
    title = quiz.title
    exam_only_qids = list(
        quiz.quiz_questions.filter(question__in_question_bank=False).values_list('question_id', flat=True)
    )
    quiz.delete()
    cleanup_orphan_exam_only_questions(exam_only_qids)
    messages.info(request, f'Đã xóa đề kiểm tra "{title}".')
    return redirect('lms:quiz_list')
