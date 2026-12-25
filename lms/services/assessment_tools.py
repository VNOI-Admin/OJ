"""Assessment Tools & Live Teaching Services: Grading Queue, Item Analysis, Matrix Export, TT22 Feedback & Polls."""

from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone

from lms.models import (
    Attempt,
    Classroom,
    ClassroomParticipationLog,
    ExamMatrixTemplate,
    FeedbackCommentTemplate,
    OpenAccessShare,
    OpenSubmission,
    PeerReviewConfig,
    Quiz,
    QuizSubmission,
)
from lms.permissions import get_profile, visible_quizzes_queryset
from lms.services.data_exchange.exporters import export_tabular_pdf, export_tabular_xlsx

DEFAULT_TT22_COMMENTS = [
    ('excellent', 'Nắm vững kiến thức, tư duy logic tốt, hoàn thành xuất sắc nhiệm vụ học tập.'),
    ('excellent', 'Chủ động sáng tạo, vận dụng linh hoạt kiến thức vào giải quyết bài toán thực tiễn.'),
    ('good', 'Hiểu bài tốt, hoàn thành đầy đủ bài tập; cần rèn thêm tốc độ và kỹ năng trình bày.'),
    ('good', 'Có cố gắng trong học tập, nắm được kiến thức trọng tâm, cần luyện thêm các bài vận dụng.'),
    ('average', 'Nắm được kiến thức cơ bản; cần chú ý ôn tập lại phần thực hành và nộp bài đúng hạn.'),
    ('average', 'Đạt yêu cầu cơ bản nhưng còn hay nhầm ở dạng câu hỏi vận dụng, cần luyện tập thêm.'),
    ('needs_support', 'Chưa nắm vững kiến thức nền tảng, cần ôn lại bài cũ và trao đổi thêm với giáo viên.'),
    ('needs_support', 'Còn thiếu bài tập thực hành và chưa đạt yêu cầu đánh giá; cần kế hoạch phụ đạo.'),
    ('behavior', 'Tích cực phát biểu xây dựng bài, hợp tác nhóm tốt và sẵn sàng hỗ trợ bạn học.'),
    ('behavior', 'Có tiến bộ rõ rệt về thái độ học tập và tinh thần tự giác trong giờ thực hành.'),
]


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def ensure_default_feedback_templates():
    """Seed built-in TT 22 official feedback templates once if none exist."""
    if not FeedbackCommentTemplate.objects.filter(is_official=True).exists():
        FeedbackCommentTemplate.objects.bulk_create([
            FeedbackCommentTemplate(category=cat, text=txt, is_official=True)
            for cat, txt in DEFAULT_TT22_COMMENTS
        ])


def visible_feedback_templates(user):
    ensure_default_feedback_templates()
    profile = get_profile(user)
    q = Q(is_official=True)
    if profile:
        q |= Q(owner=profile)
    return FeedbackCommentTemplate.objects.filter(q).order_by('-is_official', 'category', 'id')


def suggest_tt22_comment(avg_score, bonus_points=0, absent_count=0):
    """Auto-suggest a personalized TT 22 report-card comment for a student based on score & participation."""
    parts = []
    if avg_score is None:
        parts.append('Chưa đủ dữ liệu điểm đánh giá; cần hoàn thành các bài tập được giao.')
    else:
        sc = Decimal(str(avg_score))
        if sc >= Decimal('8.0'):
            parts.append('Nắm vững kiến thức trọng tâm, tư duy tốt và hoàn thành xuất sắc nhiệm vụ học tập.')
        elif sc >= Decimal('6.5'):
            parts.append('Hiểu bài khá tốt, hoàn thành các bài tập cơ bản; cần rèn thêm dạng vận dụng cao.')
        elif sc >= Decimal('5.0'):
            parts.append('Đạt mức kiến thức cơ bản; cần ôn tập kỹ hơn và luyện thêm bài thực hành.')
        else:
            parts.append('Chưa nắm chắc kiến thức nền tảng; cần ôn lại bài và tăng cường luyện tập với sự hỗ trợ của giáo viên.')

    if bonus_points and Decimal(str(bonus_points)) >= Decimal('2'):
        parts.append('Tích cực phát biểu và tham gia xây dựng bài trên lớp.')
    if absent_count and int(absent_count) >= 2:
        parts.append(f'Cần chú ý chuyên cần (vắng {absent_count} buổi).')
    return ' '.join(parts)


def teacher_managed_classrooms_qs(user):
    profile = get_profile(user)
    if user.is_superuser:
        return Classroom.objects.filter(is_archived=False)
    if not profile:
        return Classroom.objects.none()
    return Classroom.objects.filter(
        Q(created_by=profile)
        | Q(enrollments__profile=profile, enrollments__role__in=('teacher', 'ta'), enrollments__status='active'),
        is_archived=False,
    ).distinct()


def collect_grading_queue(user, *, source_filter='', q=''):
    """Aggregate all submissions waiting for manual teacher grading across Quiz, Assignment & Open QR."""
    profile = get_profile(user)
    cls_ids = list(teacher_managed_classrooms_qs(user).values_list('id', flat=True))
    course_ids = list(teacher_managed_classrooms_qs(user).values_list('course_id', flat=True))
    kw = (q or '').strip().lower()
    queue = []

    # 1. Classroom Quiz Essay Submissions waiting for manual grading
    if source_filter in ('', 'quiz'):
        qsubs = (
            QuizSubmission.objects.filter(
                needs_manual_grading=True,
                attempt__course_item__module__course_id__in=course_ids,
            )
            .select_related('attempt__profile__user', 'attempt__course_item__module__course__classroom', 'quiz')
            .order_by('created_at')[:150]
        )
        for qs in qsubs:
            att = qs.attempt
            cls = att.course_item.classroom
            stu_name = att.profile.user.get_full_name() or att.profile.user.username
            title = att.course_item.display_title
            if kw and kw not in f'{stu_name} {att.profile.user.username} {title} {cls.name if cls else ""}'.lower():
                continue
            queue.append({
                'source': 'quiz',
                'source_label': 'Tự luận trong Quiz',
                'badge_class': 'lms-badge-warning',
                'student_name': stu_name,
                'student_sub': att.profile.user.username,
                'context_label': cls.name if cls else 'Lớp học',
                'item_title': title,
                'submitted_at': att.submitted_at or qs.created_at,
                'current_score': f'{qs.auto_score}đ (tự động)',
                'grade_url': reverse('lms:quiz_manual_grade', args=[att.course_item_id]),
                'scores_published': att.course_item.scores_published,
                'toggle_publish_url': reverse('lms:item_toggle_publish_scores', args=[att.course_item_id]),
            })

    # 2. Classroom Assignment & Speaking Attempts (status='submitted')
    if source_filter in ('', 'assignment'):
        atts = (
            Attempt.objects.filter(
                status='submitted',
                course_item__resource__handler_code__in=('assignment', 'english_speaking'),
                course_item__module__course_id__in=course_ids,
            )
            .select_related('profile__user', 'course_item__module__course__classroom', 'course_item__resource')
            .order_by('submitted_at')[:150]
        )
        for att in atts:
            cls = att.course_item.classroom
            stu_name = att.profile.user.get_full_name() or att.profile.user.username
            title = att.course_item.display_title
            if kw and kw not in f'{stu_name} {att.profile.user.username} {title} {cls.name if cls else ""}'.lower():
                continue
            is_spk = att.course_item.resource.handler_code == 'english_speaking'
            queue.append({
                'source': 'assignment',
                'source_label': 'Bài thi Nói (Speaking)' if is_spk else 'Bài tập nộp sản phẩm',
                'badge_class': 'lms-badge-warning' if is_spk else 'lms-badge-primary',
                'student_name': stu_name,
                'student_sub': att.profile.user.username,
                'context_label': cls.name if cls else 'Lớp học',
                'item_title': title,
                'submitted_at': att.submitted_at or att.started_at,
                'current_score': f'Chờ chấm / {att.max_score}đ',
                'grade_url': reverse('lms:assignment_grade_split', args=[att.id]),
                'scores_published': att.course_item.scores_published,
                'toggle_publish_url': reverse('lms:item_toggle_publish_scores', args=[att.course_item_id]),
            })

    # 3. Open Access QR/Link Submissions needing manual grading
    if source_filter in ('', 'open'):
        shares_qs = OpenAccessShare.objects.all() if user.is_superuser else OpenAccessShare.objects.filter(owner=profile)
        osubs = (
            OpenSubmission.objects.filter(share__in=shares_qs, needs_manual_grading=True)
            .select_related('share', 'profile__user')
            .order_by('submitted_at', 'started_at')[:150]
        )
        for osb in osubs:
            title = osb.share.display_title
            if kw and kw not in f'{osb.full_name} {osb.class_name} {title} {osb.share.access_code}'.lower():
                continue
            queue.append({
                'source': 'open',
                'source_label': f'Học liệu mở [{osb.share.access_code}]',
                'badge_class': 'lms-badge-success',
                'student_name': osb.full_name,
                'student_sub': osb.class_name or 'Khách',
                'context_label': f'Phiên QR {osb.share.access_code}',
                'item_title': title,
                'submitted_at': osb.submitted_at or osb.started_at,
                'current_score': f'{osb.score or 0} / {osb.max_score}đ',
                'grade_url': reverse('lms:open_share_detail', args=[osb.share_id]),
                'scores_published': osb.share.scores_published,
                'toggle_publish_url': reverse('lms:open_share_toggle_publish_scores', args=[osb.share_id]),
            })

    queue.sort(key=lambda x: x['submitted_at'] or timezone.now())
    return queue


def _resolve_wrong_answer_label(sq, ans_val):
    """Map a shuffled MCQ display key (e.g. 'B') back to its canonical option text/orig_key for accurate distractor stats."""
    raw = str(ans_val or '').strip()
    if not raw:
        return ''
    if sq.get('question_type') == 'mcq':
        up = raw.upper()
        for ch in (sq.get('choices') or []):
            if str(ch.get('key', '')).strip().upper() == up:
                orig_k = str(ch.get('orig_key') or up).strip().upper()
                txt = str(ch.get('text', '')).strip()
                if txt:
                    short_txt = txt[:28] + ('…' if len(txt) > 28 else '')
                    return f'{orig_k}: {short_txt}'
                return orig_k
    return raw[:40]


def compute_item_analysis(user, *, quiz_id=None, share_id=None):
    """Compute per-question accuracy, difficulty, common wrong answers, cognitive-level & topic diagnostics."""
    profile = get_profile(user)
    scores_pct10 = []
    item_buckets = defaultdict(lambda: {
        'label': '',
        'stem': '',
        'question_type': '',
        'cognitive_level': '',
        'topic_name': '',
        'total': 0,
        'correct': 0,
        'wrong_answers': Counter(),
    })
    level_buckets = defaultdict(lambda: {'total': 0, 'correct': 0})
    topic_buckets = defaultdict(lambda: {'total': 0, 'correct': 0})
    source_title = ''
    submission_count = 0

    def _accumulate_quiz_snapshot(snap_qs, bd):
        for sq in snap_qs:
            qid = str(sq['question_id'])
            b = item_buckets[qid]
            if not b['label']:
                b['label'] = f'Câu {sq.get("display_index", qid)}'
            b['stem'] = sq.get('stem', '')[:160]
            b['question_type'] = sq.get('question_type', '')
            b['cognitive_level'] = sq.get('cognitive_level', 'NB') or 'NB'
            b['topic_name'] = sq.get('topic_name') or '(Chung)'
            det = bd.get(qid) or {}
            is_ok = bool(det.get('is_correct'))
            b['total'] += 1
            if is_ok:
                b['correct'] += 1
            else:
                ans_val = det.get('student_answer')
                if ans_val:
                    b['wrong_answers'][_resolve_wrong_answer_label(sq, ans_val)] += 1
            lvl = b['cognitive_level']
            level_buckets[lvl]['total'] += 1
            if is_ok:
                level_buckets[lvl]['correct'] += 1
            tp = b['topic_name']
            topic_buckets[tp]['total'] += 1
            if is_ok:
                topic_buckets[tp]['correct'] += 1

    if quiz_id:
        quiz = visible_quizzes_queryset(user).filter(pk=quiz_id).first()
        if not quiz:
            return None
        source_title = f'Đề kiểm tra: {quiz.title}'

        # Classroom QuizSubmissions
        qsubs = QuizSubmission.objects.filter(quiz=quiz).select_related('attempt')
        for qs in qsubs:
            submission_count += 1
            att = qs.attempt
            if att.score is not None and att.max_score and att.max_score > 0:
                scores_pct10.append(_q2((att.score / att.max_score) * Decimal('10')))
            _accumulate_quiz_snapshot(
                (att.attempt_snapshot or {}).get('questions') or [],
                qs.grading_breakdown or {},
            )

        # Also include Open Access submissions for this same Quiz (both direct share.quiz & Resource-wrapped Quiz)!
        open_subs = OpenSubmission.objects.filter(
            Q(share__quiz=quiz) | Q(share__resource__handler_code='quiz', share__resource__object_id=quiz.id),
            status__in=('submitted', 'graded', 'expired', 'locked'),
        ).distinct()
        for osb in open_subs:
            submission_count += 1
            if osb.score is not None and osb.max_score and osb.max_score > 0:
                scores_pct10.append(_q2((osb.score / osb.max_score) * Decimal('10')))
            _accumulate_quiz_snapshot(
                (osb.attempt_snapshot or {}).get('questions') or [],
                (osb.result_detail or {}).get('breakdown') or {},
            )

    elif share_id:
        shares_qs = OpenAccessShare.objects.all() if user.is_superuser else OpenAccessShare.objects.filter(owner=profile)
        share = shares_qs.filter(pk=share_id).first()
        if not share:
            return None
        source_title = f'Học liệu mở [{share.access_code}]: {share.display_title}'
        open_subs = share.submissions.filter(status__in=('submitted', 'graded', 'expired', 'locked'))
        for osb in open_subs:
            submission_count += 1
            if osb.score is not None and osb.max_score and osb.max_score > 0:
                scores_pct10.append(_q2((osb.score / osb.max_score) * Decimal('10')))
            if share.effective_handler_code == 'quiz' and (osb.attempt_snapshot or {}).get('questions'):
                _accumulate_quiz_snapshot(
                    (osb.attempt_snapshot or {}).get('questions') or [],
                    (osb.result_detail or {}).get('breakdown') or {},
                )
                continue
            items = (osb.result_detail or {}).get('items') or []
            for idx, it in enumerate(items, start=1):
                if not isinstance(it, dict):
                    continue
                key = str(it.get('id') or it.get('label') or idx)
                b = item_buckets[key]
                b['label'] = str(it.get('label') or f'Câu {idx}')
                b['stem'] = str(it.get('stem') or it.get('label') or '')[:160]
                b['question_type'] = share.effective_handler_code
                b['cognitive_level'] = str(it.get('level') or 'Chung')
                b['topic_name'] = str(it.get('topic') or share.display_title[:40])
                is_ok = bool(it.get('is_correct'))
                b['total'] += 1
                if is_ok:
                    b['correct'] += 1
                else:
                    ans_val = it.get('student_answer')
                    if ans_val not in (None, ''):
                        b['wrong_answers'][str(ans_val)[:40]] += 1
                level_buckets[b['cognitive_level']]['total'] += 1
                if is_ok:
                    level_buckets[b['cognitive_level']]['correct'] += 1
                topic_buckets[b['topic_name']]['total'] += 1
                if is_ok:
                    topic_buckets[b['topic_name']]['correct'] += 1

    # Assemble sorted item diagnostics (hardest / most-missed first!)
    item_rows = []
    for key, b in item_buckets.items():
        tot = b['total'] or 1
        acc = round((b['correct'] / tot) * 100, 1)
        wrong_pct = round(100.0 - acc, 1)
        if acc < 40:
            diff_label, diff_badge = 'Khó — cần chữa trên lớp', 'lms-badge-danger'
        elif acc < 75:
            diff_label, diff_badge = 'Phân hóa tốt', 'lms-badge-primary'
        else:
            diff_label, diff_badge = 'Dễ / HS nắm chắc', 'lms-badge-success'
        top_wrong = ', '.join(f'{ans} ({cnt})' for ans, cnt in b['wrong_answers'].most_common(2))
        item_rows.append({
            'key': key,
            'label': b['label'],
            'stem': b['stem'],
            'question_type': b['question_type'],
            'cognitive_level': b['cognitive_level'],
            'topic_name': b['topic_name'],
            'total': b['total'],
            'correct': b['correct'],
            'accuracy_pct': acc,
            'wrong_pct': wrong_pct,
            'difficulty_label': diff_label,
            'difficulty_badge': diff_badge,
            'top_wrong': top_wrong or '—',
        })
    item_rows.sort(key=lambda r: (r['accuracy_pct'], -r['total']))

    level_rows = []
    for lvl, v in level_buckets.items():
        tot = v['total'] or 1
        level_rows.append({'name': lvl, 'total': v['total'], 'correct': v['correct'], 'accuracy_pct': round((v['correct'] / tot) * 100, 1)})
    topic_rows = []
    for tp, v in topic_buckets.items():
        tot = v['total'] or 1
        topic_rows.append({'name': tp, 'total': v['total'], 'correct': v['correct'], 'accuracy_pct': round((v['correct'] / tot) * 100, 1)})
    topic_rows.sort(key=lambda r: r['accuracy_pct'])

    dist = {'lt5': 0, 'b5_65': 0, 'b65_8': 0, 'gte8': 0}
    for s in scores_pct10:
        if s < Decimal('5'):
            dist['lt5'] += 1
        elif s < Decimal('6.5'):
            dist['b5_65'] += 1
        elif s < Decimal('8'):
            dist['b65_8'] += 1
        else:
            dist['gte8'] += 1

    avg_score = _q2(sum(scores_pct10) / Decimal(len(scores_pct10))) if scores_pct10 else None
    return {
        'source_title': source_title,
        'submission_count': submission_count,
        'avg_score': avg_score,
        'max_score': max(scores_pct10) if scores_pct10 else None,
        'min_score': min(scores_pct10) if scores_pct10 else None,
        'dist': dist,
        'item_rows': item_rows,
        'level_rows': level_rows,
        'topic_rows': topic_rows,
    }


def compute_classroom_participation_summary(classroom):
    """Aggregate bonus points, oral checks, absences, lates & call priority per active student."""
    students = list(
        classroom.enrollments.filter(role='student', status='active')
        .select_related('profile__user')
        .order_by('profile__user__last_name', 'profile__user__first_name', 'profile__user__username')
    )
    logs = list(
        ClassroomParticipationLog.objects.filter(classroom=classroom)
        .select_related('profile__user')
        .order_by('-created_at')
    )
    by_prof = defaultdict(lambda: {
        'bonus_total': Decimal('0.00'),
        'bonus_count': 0,
        'oral_scores': [],
        'oral_count': 0,
        'absent_count': 0,
        'late_count': 0,
        'last_called_at': None,
        'notes': [],
    })
    for lg in logs:
        st = by_prof[lg.profile_id]
        if lg.record_type == 'bonus':
            st['bonus_total'] += lg.points
            st['bonus_count'] += 1
            if st['last_called_at'] is None:
                st['last_called_at'] = lg.created_at
        elif lg.record_type == 'oral':
            st['oral_scores'].append(lg.points)
            st['oral_count'] += 1
            if st['last_called_at'] is None:
                st['last_called_at'] = lg.created_at
        elif lg.record_type == 'attendance_absent':
            st['absent_count'] += 1
        elif lg.record_type == 'attendance_late':
            st['late_count'] += 1
        if lg.note:
            st['notes'].append(lg.note)

    rows = []
    for enr in students:
        p = enr.profile
        st = by_prof[p.id]
        oral_avg = _q2(sum(st['oral_scores']) / Decimal(len(st['oral_scores']))) if st['oral_scores'] else None
        rows.append({
            'profile': p,
            'profile_id': p.id,
            'username': p.user.username,
            'full_name': p.user.get_full_name().strip() or p.user.username,
            'bonus_total': st['bonus_total'],
            'bonus_count': st['bonus_count'],
            'oral_count': st['oral_count'],
            'oral_avg': oral_avg,
            'absent_count': st['absent_count'],
            'late_count': st['late_count'],
            'total_calls': st['bonus_count'] + st['oral_count'],
        })
    return rows


def export_matrix_document(matrix, fmt='xlsx'):
    """Export an ExamMatrixTemplate to Excel (.xlsx) or PDF (.pdf) for department approval records."""
    headers = ['STT', 'Chủ đề / Nội dung', 'Dạng câu hỏi', 'Mức độ', 'Số câu', 'Điểm/câu', 'Tổng điểm']
    type_labels = {'mcq': 'Trắc nghiệm (Dạng 1)', 'true_false': 'Đúng/Sai 4 ý (Dạng 2)', 'short_answer': 'Trả lời ngắn (Dạng 3)', 'essay': 'Tự luận'}
    rows_out = []
    for idx, r in enumerate(matrix.rows or [], start=1):
        cnt = int(r.get('count') or 0)
        pts = Decimal(str(r.get('points') or '0'))
        pts_cell = str(pts)
        sp = r.get('statement_points')
        if isinstance(sp, dict) and sp:
            sp_str = ', '.join(f'{k}:{sp[k]}' for k in ('a', 'b', 'c', 'd') if k in sp)
            if sp_str:
                pts_cell = f'{pts} ({sp_str})'
        rows_out.append([
            idx,
            r.get('topic_label') or 'Tất cả chủ đề',
            type_labels.get(r.get('question_type', ''), r.get('question_type', '')),
            r.get('cognitive_level') or 'Hỗn hợp',
            cnt,
            pts_cell,
            str((cnt * pts).quantize(Decimal('0.01'))),
        ])
    rows_out.append(['', 'TỔNG CỘNG', '', '', matrix.total_questions, '', str(matrix.total_points)])

    subtitle = f'Môn: {matrix.subject.name if matrix.subject_id else "Chung"} · Khối: {matrix.get_grade_level_display()} · Thời lượng: {matrix.duration_minutes} phút'
    if fmt == 'pdf':
        return export_tabular_pdf(f'MA TRẬN ĐỀ KIỂM TRA: {matrix.title}', headers, rows_out, subtitle=subtitle)
    return export_tabular_xlsx(f'MA TRẬN ĐỀ KIỂM TRA: {matrix.title}', headers, rows_out, subtitle=subtitle, sheet_name='MaTranDe')


def compute_poll_results(poll):
    """Aggregate live bar-chart counts & percentages for a classroom QuickPoll."""
    votes = list(poll.votes.all())
    total = len(votes)
    counts = Counter(v.selected_key for v in votes if v.selected_key)
    option_rows = []
    for opt in (poll.options or []):
        key = str(opt.get('key', ''))
        cnt = counts.get(key, 0)
        pct = round((cnt / total) * 100, 1) if total else 0.0
        option_rows.append({
            'key': key,
            'label': str(opt.get('label', key)),
            'count': cnt,
            'pct': pct,
            'is_correct': bool(poll.correct_key and poll.correct_key.upper() == key.upper()),
        })
    text_responses = [
        {'voter': v.voter_name or (v.profile.user.username if v.profile_id else 'Ẩn danh'), 'text': v.text_response, 'time': v.created_at}
        for v in votes if v.text_response
    ][:60]
    return {
        'total_votes': total,
        'options': option_rows,
        'text_responses': text_responses,
    }
