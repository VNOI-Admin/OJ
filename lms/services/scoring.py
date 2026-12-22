"""CT 2018 Quiz scoring engine, immutable attempt snapshots, matrix generator, orphan finalizer & regrade."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import random
import re

from django.db import transaction
from django.utils import timezone

from lms.models import Attempt, Question, QuizQuestion, QuizSubmission
from lms.services.grading import sync_attempts_to_grade_entry

PROGRESSIVE_TF_RATIOS = {
    0: Decimal('0.00'),
    1: Decimal('0.10'),
    2: Decimal('0.25'),
    3: Decimal('0.50'),
    4: Decimal('1.00'),
}


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def build_quiz_attempt_snapshot(quiz):
    """Capture an immutable server-side snapshot of quiz questions, shuffled order & canonical answer keys."""
    qq_list = list(
        quiz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id')
    )
    if quiz.shuffle_questions:
        random.shuffle(qq_list)

    questions_snap = []
    total_points = Decimal('0.00')
    for idx, qq in enumerate(qq_list):
        q = qq.question
        payload = dict(q.payload or {})
        pts = _q2(qq.points)
        total_points += pts

        snap_entry = {
            'question_id': q.id,
            'display_index': idx + 1,
            'question_type': q.question_type,
            'cognitive_level': q.cognitive_level,
            'topic_name': q.topic.name if q.topic else '',
            'stem': q.stem,
            'points': str(pts),
            'explanation': q.explanation or '',
        }

        if q.question_type == 'mcq':
            choices = list(payload.get('choices') or [])
            if quiz.shuffle_choices and len(choices) > 1:
                random.shuffle(choices)
            snap_entry['choices'] = [
                {'key': str(c.get('key', '')).upper(), 'text': str(c.get('text', ''))}
                for c in choices
            ]
            snap_entry['correct'] = str(payload.get('correct', '')).strip().upper()
        elif q.question_type == 'true_false':
            statements = list(payload.get('statements') or [])
            snap_entry['statements'] = [
                {
                    'key': str(s.get('key', '')).lower(),
                    'text': str(s.get('text', '')),
                    'is_true': bool(s.get('is_true', False)),
                }
                for s in statements
            ]
        elif q.question_type == 'short_answer':
            snap_entry['accepted_answers'] = [str(a) for a in (payload.get('accepted_answers') or [])]
            snap_entry['numeric_tolerance'] = payload.get('numeric_tolerance')
            snap_entry['case_sensitive'] = bool(payload.get('case_sensitive', False))
        elif q.question_type == 'essay':
            snap_entry['model_answer'] = str(payload.get('model_answer', ''))
            snap_entry['grading_guide'] = str(payload.get('grading_guide', ''))
            snap_entry['allow_attachment'] = bool(payload.get('allow_attachment', True))

        questions_snap.append(snap_entry)

    return {
        'quiz_id': quiz.id,
        'quiz_title': quiz.title,
        'tf_scoring_mode': quiz.tf_scoring_mode,
        'review_policy': quiz.review_policy,
        'total_points': str(total_points),
        'questions': questions_snap,
    }


def sanitize_snapshot_for_client(snapshot):
    """Return a student-safe copy of attempt_snapshot with ALL answer keys & explanations stripped."""
    if not snapshot:
        return {'questions': [], 'total_points': '0.00'}
    safe_qs = []
    for q in snapshot.get('questions', []):
        item = {
            'question_id': q['question_id'],
            'display_index': q['display_index'],
            'question_type': q['question_type'],
            'cognitive_level': q.get('cognitive_level', ''),
            'topic_name': q.get('topic_name', ''),
            'stem': q['stem'],
            'points': q['points'],
        }
        if q['question_type'] == 'mcq':
            item['choices'] = [{'key': c['key'], 'text': c['text']} for c in q.get('choices', [])]
        elif q['question_type'] == 'true_false':
            item['statements'] = [{'key': s['key'], 'text': s['text']} for s in q.get('statements', [])]
        elif q['question_type'] == 'essay':
            item['allow_attachment'] = bool(q.get('allow_attachment', True))
        safe_qs.append(item)
    return {
        'quiz_id': snapshot.get('quiz_id'),
        'quiz_title': snapshot.get('quiz_title', ''),
        'tf_scoring_mode': snapshot.get('tf_scoring_mode', 'progressive'),
        'total_points': snapshot.get('total_points', '0.00'),
        'questions': safe_qs,
    }


def _normalize_short_text(raw, case_sensitive=False):
    text = re.sub(r'\s+', ' ', str(raw or '').strip())
    return text if case_sensitive else text.lower()


def _parse_decimal_flexible(raw):
    cleaned = re.sub(r'\s+', '', str(raw or '').strip()).replace(',', '.')
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def grade_mcq_question(q_snap, student_answer):
    points = Decimal(str(q_snap.get('points', '1.00')))
    correct = str(q_snap.get('correct', '')).strip().upper()
    chosen = str(student_answer or '').strip().upper()
    is_correct = bool(correct and chosen == correct)
    earned = _q2(points if is_correct else Decimal('0.00'))
    return {
        'earned': str(earned),
        'max_points': str(_q2(points)),
        'is_correct': is_correct,
        'student_answer': chosen,
    }


def grade_true_false_question(q_snap, student_answer, tf_scoring_mode='progressive'):
    points = Decimal(str(q_snap.get('points', '1.00')))
    statements = q_snap.get('statements', [])
    ans_map = student_answer if isinstance(student_answer, dict) else {}

    correct_count = 0
    per_stmt = {}
    for st in statements:
        key = str(st['key']).lower()
        expected = bool(st.get('is_true', False))
        raw_val = ans_map.get(key)
        if raw_val is None or raw_val == '':
            per_stmt[key] = {'answered': False, 'is_correct': False}
            continue
        if isinstance(raw_val, bool):
            given = raw_val
        else:
            given = str(raw_val).strip().lower() in ('true', '1', 't', 'yes', 'đúng', 'dung', 'd')
        matched = (given == expected)
        if matched:
            correct_count += 1
        per_stmt[key] = {'answered': True, 'given': given, 'is_correct': matched}

    if tf_scoring_mode == 'equal':
        total_stmts = max(len(statements), 1)
        ratio = Decimal(correct_count) / Decimal(total_stmts)
    else:
        ratio = PROGRESSIVE_TF_RATIOS.get(correct_count, Decimal('0.00'))

    earned = _q2(points * ratio)
    return {
        'earned': str(earned),
        'max_points': str(_q2(points)),
        'correct_count': correct_count,
        'is_correct': correct_count == len(statements) and len(statements) > 0,
        'per_statement': per_stmt,
        'tf_scoring_mode': tf_scoring_mode,
    }


def grade_short_answer_question(q_snap, student_answer):
    points = Decimal(str(q_snap.get('points', '1.00')))
    accepted = q_snap.get('accepted_answers', [])
    case_sensitive = bool(q_snap.get('case_sensitive', False))
    tol_raw = q_snap.get('numeric_tolerance')
    tolerance = Decimal(str(tol_raw)) if tol_raw not in (None, '') else None

    student_str = str(student_answer or '').strip()
    is_correct = False
    if student_str:
        norm_student = _normalize_short_text(student_str, case_sensitive=case_sensitive)
        student_num = _parse_decimal_flexible(student_str)

        for cand in accepted:
            norm_cand = _normalize_short_text(cand, case_sensitive=case_sensitive)
            if norm_student == norm_cand:
                is_correct = True
                break
            cand_num = _parse_decimal_flexible(cand)
            if student_num is not None and cand_num is not None:
                if tolerance is not None:
                    if abs(student_num - cand_num) <= tolerance:
                        is_correct = True
                        break
                elif student_num == cand_num:
                    is_correct = True
                    break

    earned = _q2(points if is_correct else Decimal('0.00'))
    return {
        'earned': str(earned),
        'max_points': str(_q2(points)),
        'is_correct': is_correct,
        'student_answer': student_str,
    }


@transaction.atomic
def grade_quiz_attempt(attempt, answers_dict, *, quiz=None, is_auto_expire=False):
    """Score a quiz attempt strictly from its immutable `attempt_snapshot` and sync GradeEntry."""
    from lms.models import Quiz

    snapshot = attempt.attempt_snapshot or {}
    questions = snapshot.get('questions', [])
    tf_mode = snapshot.get('tf_scoring_mode', 'progressive')
    if quiz is None and snapshot.get('quiz_id'):
        quiz = Quiz.objects.filter(pk=snapshot['quiz_id']).first()

    answers = answers_dict if isinstance(answers_dict, dict) else {}
    breakdown = {}
    auto_score = Decimal('0.00')
    manual_score = Decimal('0.00')
    max_score = Decimal('0.00')
    needs_manual = False

    # Preserve existing manual scores if regrading an already-submitted quiz
    existing_sub = getattr(attempt, 'quiz_submission', None)
    existing_bd = (existing_sub.grading_breakdown or {}) if existing_sub else {}

    for q_snap in questions:
        qid = str(q_snap['question_id'])
        qtype = q_snap['question_type']
        pts = Decimal(str(q_snap.get('points', '1.00')))
        max_score += pts
        ans = answers.get(qid)

        if qtype == 'mcq':
            res = grade_mcq_question(q_snap, ans)
            auto_score += Decimal(res['earned'])
            breakdown[qid] = res
        elif qtype == 'true_false':
            res = grade_true_false_question(q_snap, ans, tf_scoring_mode=tf_mode)
            auto_score += Decimal(res['earned'])
            breakdown[qid] = res
        elif qtype == 'short_answer':
            res = grade_short_answer_question(q_snap, ans)
            auto_score += Decimal(res['earned'])
            breakdown[qid] = res
        elif qtype == 'essay':
            prev = existing_bd.get(qid, {})
            if prev.get('manually_graded'):
                earned_m = _q2(Decimal(str(prev.get('earned', '0.00'))))
                manual_score += earned_m
                breakdown[qid] = {
                    'earned': str(earned_m),
                    'max_points': str(_q2(pts)),
                    'manually_graded': True,
                    'teacher_comment': prev.get('teacher_comment', ''),
                    'student_answer': str(ans or ''),
                }
            else:
                needs_manual = True
                breakdown[qid] = {
                    'earned': '0.00',
                    'max_points': str(_q2(pts)),
                    'manually_graded': False,
                    'teacher_comment': '',
                    'student_answer': str(ans or ''),
                }

    if max_score <= 0:
        max_score = attempt.course_item.max_score or Decimal('10.00')

    total_score = _q2(auto_score + manual_score)
    now = timezone.now()

    attempt.answers = answers
    attempt.score = total_score
    attempt.max_score = _q2(max_score)
    attempt.progress_pct = _q2((total_score / max_score) * Decimal('100'))
    attempt.elapsed_seconds = max(0, int((now - attempt.started_at).total_seconds()))
    if not attempt.submitted_at:
        attempt.submitted_at = attempt.expires_at if (is_auto_expire and attempt.expires_at) else now
    attempt.is_late = bool(attempt.course_item.due_at and attempt.submitted_at > attempt.course_item.due_at)
    attempt.status = 'submitted' if needs_manual else ('expired' if is_auto_expire else 'graded')
    attempt.save()

    qsub = None
    if quiz:
        qsub, _ = QuizSubmission.objects.update_or_create(
            attempt=attempt,
            defaults={
                'quiz': quiz,
                'auto_score': _q2(auto_score),
                'manual_score': _q2(manual_score),
                'total_score': total_score,
                'max_score': _q2(max_score),
                'grading_breakdown': breakdown,
                'needs_manual_grading': needs_manual,
            },
        )

    sync_attempts_to_grade_entry(attempt.course_item, attempt.profile)
    return qsub


def finalize_expired_quiz_attempts(course_item=None, grace_seconds=15):
    """Auto-grade & close orphaned in_progress quiz attempts past expires_at + grace_seconds."""
    cutoff = timezone.now() - timezone.timedelta(seconds=grace_seconds)
    qs = Attempt.objects.filter(
        course_item__resource__handler_code='quiz',
        status='in_progress',
        expires_at__isnull=False,
        expires_at__lt=cutoff,
    ).select_related('course_item__resource', 'course_item__module__course', 'profile')
    if course_item is not None:
        qs = qs.filter(course_item=course_item)

    count = 0
    for att in qs:
        grade_quiz_attempt(att, att.answers or {}, is_auto_expire=True)
        count += 1
    return count


@transaction.atomic
def grade_essay_in_submission(quiz_submission, manual_scores_map, grader_profile):
    """Save teacher's manual scores & comments for Essay questions in a QuizSubmission."""
    snapshot = quiz_submission.attempt.attempt_snapshot or {}
    q_map = {str(q['question_id']): q for q in snapshot.get('questions', [])}
    breakdown = dict(quiz_submission.grading_breakdown or {})

    manual_total = Decimal('0.00')
    still_needs_manual = False

    for qid, q_snap in q_map.items():
        if q_snap.get('question_type') != 'essay':
            continue
        max_pts = Decimal(str(q_snap.get('points', '1.00')))
        entry = dict(breakdown.get(qid, {}))
        if qid in manual_scores_map and manual_scores_map[qid].get('score') not in (None, ''):
            sc = _q2(Decimal(str(manual_scores_map[qid]['score'])))
            sc = max(Decimal('0.00'), min(max_pts, sc))
            entry['earned'] = str(sc)
            entry['max_points'] = str(_q2(max_pts))
            entry['manually_graded'] = True
            entry['teacher_comment'] = str(manual_scores_map[qid].get('comment', '')).strip()
            manual_total += sc
        elif entry.get('manually_graded'):
            manual_total += Decimal(str(entry.get('earned', '0.00')))
        else:
            still_needs_manual = True
        breakdown[qid] = entry

    total = _q2(quiz_submission.auto_score + manual_total)
    quiz_submission.manual_score = _q2(manual_total)
    quiz_submission.total_score = total
    quiz_submission.grading_breakdown = breakdown
    quiz_submission.needs_manual_grading = still_needs_manual
    quiz_submission.graded_by = grader_profile
    quiz_submission.graded_at = timezone.now()
    quiz_submission.save()

    att = quiz_submission.attempt
    att.score = total
    att.status = 'submitted' if still_needs_manual else 'graded'
    att.save(update_fields=['score', 'status', 'updated_at'])

    sync_attempts_to_grade_entry(att.course_item, att.profile)
    return quiz_submission


@transaction.atomic
def regrade_course_item_quiz(course_item):
    """Explicit teacher regrade: refresh answer keys from live Question bank into submitted snapshots & recalculate."""
    attempts = list(
        Attempt.objects.filter(
            course_item=course_item,
            status__in=('submitted', 'graded', 'expired'),
        ).select_related('quiz_submission', 'profile')
    )
    if not attempts:
        return 0

    all_qids = set()
    for att in attempts:
        for q in (att.attempt_snapshot or {}).get('questions', []):
            all_qids.add(q['question_id'])
    live_questions = {q.id: q for q in Question.objects.filter(id__in=all_qids)}

    regraded = 0
    for att in attempts:
        snap = dict(att.attempt_snapshot or {})
        updated_qs = []
        for q_snap in snap.get('questions', []):
            q_copy = dict(q_snap)
            live = live_questions.get(q_copy['question_id'])
            if live:
                lp = live.payload or {}
                if live.question_type == 'mcq':
                    q_copy['correct'] = str(lp.get('correct', '')).strip().upper()
                elif live.question_type == 'true_false':
                    live_map = {str(s.get('key', '')).lower(): bool(s.get('is_true', False)) for s in (lp.get('statements') or [])}
                    q_copy['statements'] = [
                        {**s, 'is_true': live_map.get(str(s['key']).lower(), s.get('is_true', False))}
                        for s in q_copy.get('statements', [])
                    ]
                elif live.question_type == 'short_answer':
                    q_copy['accepted_answers'] = [str(a) for a in (lp.get('accepted_answers') or [])]
                    q_copy['numeric_tolerance'] = lp.get('numeric_tolerance')
                    q_copy['case_sensitive'] = bool(lp.get('case_sensitive', False))
                q_copy['explanation'] = live.explanation or ''
            updated_qs.append(q_copy)
        snap['questions'] = updated_qs
        att.attempt_snapshot = snap
        att.save(update_fields=['attempt_snapshot'])
        grade_quiz_attempt(att, att.answers or {})
        regraded += 1
    return regraded


def evaluate_review_visibility(course_item, quiz, *, is_staff=False):
    """Determine what a student can see after submission based on CourseItem.scores_published & Quiz.review_policy."""
    if is_staff:
        return {'show_score': True, 'show_answers': True}
    if course_item is not None and not course_item.scores_published:
        return {'show_score': False, 'show_answers': False, 'locked_by_teacher': True}
    policy = quiz.review_policy if quiz else 'after_submit'
    if policy == 'never':
        return {'show_score': False, 'show_answers': False}
    if policy == 'score_only':
        return {'show_score': True, 'show_answers': False}
    if policy == 'after_due':
        due_passed = bool(course_item.due_at and timezone.now() >= course_item.due_at)
        return {'show_score': True, 'show_answers': due_passed}
    return {'show_score': True, 'show_answers': True}


@transaction.atomic
def generate_quiz_from_matrix(quiz, matrix_rows, visible_questions_qs):
    """Populate `quiz` by drawing random non-duplicate questions matching CT 2018 matrix rows.

    Each row in `matrix_rows`:
        {'topic_id': int|None, 'cognitive_level': 'NB'|'TH'|'VD'|'', 'question_type': str|'', 'count': int, 'points': Decimal}
    Returns:
        dict: {'added': int, 'shortfalls': list[str]}
    """
    used_ids = set(quiz.quiz_questions.values_list('question_id', flat=True))
    next_order = quiz.quiz_questions.count()
    added = 0
    shortfalls = []

    for row in matrix_rows:
        count = int(row.get('count') or 0)
        if count <= 0:
            continue
        pts = _q2(Decimal(str(row.get('points') or '1.00')))
        qs = visible_questions_qs.filter(is_archived=False).exclude(id__in=used_ids)
        if quiz.subject_id:
            qs = qs.filter(subject_id=quiz.subject_id)
        if row.get('topic_id'):
            qs = qs.filter(topic_id=int(row['topic_id']))
        if row.get('cognitive_level'):
            qs = qs.filter(cognitive_level=row['cognitive_level'])
        if row.get('question_type'):
            qs = qs.filter(question_type=row['question_type'])

        candidates = list(qs)
        random.shuffle(candidates)
        picked = candidates[:count]
        if len(picked) < count:
            shortfalls.append(
                f'Thiếu {count - len(picked)}/{count} câu (chủ đề={row.get("topic_id") or "bất kỳ"}, '
                f'mức={row.get("cognitive_level") or "bất kỳ"}, dạng={row.get("question_type") or "bất kỳ"}).'
            )
        for q in picked:
            QuizQuestion.objects.create(quiz=quiz, question=q, order=next_order, points=pts)
            used_ids.add(q.id)
            next_order += 1
            added += 1

    quiz.matrix_config = {'rows': matrix_rows}
    quiz.save(update_fields=['matrix_config', 'updated_at'])
    return {'added': added, 'shortfalls': shortfalls}
