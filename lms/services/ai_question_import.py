"""AI Prompt Generator -> Structured JSON Import (csoj_qbank_v1), plus Excel (.xlsx) & Word (.docx) importers."""

from decimal import Decimal, InvalidOperation
import io
import json
import re

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from lms.models import Question, Quiz, QuizQuestion, Resource, ResourceTag, Topic
from lms.models.quiz import compute_question_hash

SCHEMA_VERSION = 'csoj_qbank_v1'
EXAM_SCHEMA_VERSION = 'csoj_exam_v1'


def build_direct_quiz_ai_prompt(
    *,
    subject=None,
    grade_level=0,
    topics=None,
    allowed_types=None,
    default_quiz_title='',
    default_tf_mode='progressive',
    extra_instructions='',
):
    """Generate a copy-ready prompt for Word/PDF/Image -> Direct Quiz JSON (`csoj_exam_v1`)."""
    topics = list(topics or [])
    allowed_types = allowed_types or ['mcq', 'true_false', 'short_answer', 'essay', 'reading_passage', 'cluster']
    subject_label = f'{subject.name} ({subject.code})' if subject else 'Chung'
    grade_label = f'Khối {grade_level}' if grade_level else 'Chung / Đội tuyển'
    topic_lines = (
        '\n'.join(f'  - "{t.code}": {t.name}' for t in topics)
        if topics
        else '  - "" (để trống nếu chưa phân chủ đề)'
    )
    from lms.services.ai_prompts import render_ai_prompt

    return render_ai_prompt(
        'quiz_direct_from_file',
        {
            'default_quiz_title': (default_quiz_title or '').strip() or 'Tên đề kiểm tra trích từ đề gốc',
            'default_tf_mode': default_tf_mode or 'progressive',
            'subject_label': subject_label,
            'grade_label': grade_label,
            'allowed_types': ', '.join(allowed_types),
            'topic_lines': topic_lines,
            'extra_instructions_line': f'- Ghi chú bổ sung của giáo viên: {extra_instructions}' if extra_instructions else '',
            'schema_version': EXAM_SCHEMA_VERSION,
            'sample_topic_code': topics[0].code if topics else '',
        },
    )


def build_ai_question_prompt(
    *,
    mode='convert',
    subject=None,
    grade_level=0,
    topics=None,
    matrix_rows=None,
    allowed_types=None,
    extra_instructions='',
):
    """Generate a copy-ready prompt for ChatGPT/Gemini/Claude outputting strict `csoj_qbank_v1` JSON."""
    topics = list(topics or [])
    allowed_types = allowed_types or ['mcq', 'true_false', 'short_answer', 'essay', 'reading_passage', 'cluster']
    subject_label = f'{subject.name} ({subject.code})' if subject else 'Chung'
    grade_label = f'Khối {grade_level}' if grade_level else 'Chung / Đội tuyển'

    if topics:
        topic_lines = '\n'.join(f'  - "{t.code}": {t.name}' for t in topics)
    else:
        topic_lines = '  - "" (để trống nếu chưa phân chủ đề)'

    if mode == 'generate':
        matrix_lines = []
        for r in (matrix_rows or []):
            matrix_lines.append(
                f'  - Chủ đề: {r.get("topic_code") or "tự chọn"} | Mức độ: {r.get("cognitive_level", "NB")} '
                f'| Dạng: {r.get("question_type", "mcq")} | Số câu: {r.get("count", 1)} | Điểm/câu: {r.get("points", 1)}'
            )
        matrix_text = '\n'.join(matrix_lines) if matrix_lines else '  - 4 câu mcq (NB/TH), 2 câu true_false (TH/VD), 2 câu short_answer (VD)'
        prompt_code = 'qbank_generate_matrix'
    else:
        matrix_text = ''
        prompt_code = 'qbank_convert_json'

    from lms.services.ai_prompts import render_ai_prompt

    return render_ai_prompt(
        prompt_code,
        {
            'matrix_lines': matrix_text,
            'subject_label': subject_label,
            'grade_label': grade_label,
            'allowed_types': ', '.join(allowed_types),
            'topic_lines': topic_lines,
            'extra_instructions_line': f'- Ghi chú bổ sung của giáo viên: {extra_instructions}' if extra_instructions else '',
            'schema_version': SCHEMA_VERSION,
            'sample_topic_code': topics[0].code if topics else '',
        },
    )


def _extract_json_text(raw_text):
    text = (raw_text or '').lstrip('\ufeff').strip()
    if not text:
        return ''
    # Strip ONLY an outer markdown code fence (never match ```python``` fences embedded inside JSON strings!)
    m_open = re.match(r'^```(?:json)?\s*\r?\n', text, re.IGNORECASE)
    if m_open:
        inner = text[m_open.end():]
        last_fence = inner.rfind('```')
        if last_fence != -1:
            inner = inner[:last_fence]
        text = inner.strip()
    elif not text.startswith(('{', '[')):
        # AI may have added prose before/after the JSON payload
        first_brace = text.find('{')
        first_bracket = text.find('[')
        starts = [p for p in (first_brace, first_bracket) if p != -1]
        if starts:
            start = min(starts)
            end = text.rfind('}' if text[start] == '{' else ']')
            if end > start:
                text = text[start:end + 1].strip()
    # Strip trailing commas before ] or }
    text = re.sub(r',\s*([}\]])', r'\1', text)
    return text


def _validate_single_question(raw_q, index, *, topic_by_code, default_topic, default_grade):
    errors = []
    if not isinstance(raw_q, dict):
        return None, [f'Câu #{index}: Không phải là đối tượng JSON hợp lệ.']

    qtype = str(raw_q.get('question_type', '')).strip().lower()
    if qtype not in ('mcq', 'true_false', 'short_answer', 'essay', 'reading_passage', 'cluster'):
        errors.append(
            f'Câu #{index}: question_type "{qtype}" không hợp lệ '
            '(chỉ nhận mcq, true_false, short_answer, essay, reading_passage, cluster).'
        )

    stem = str(raw_q.get('stem', '')).strip()
    if not stem:
        errors.append(f'Câu #{index}: Thiếu nội dung câu hỏi (stem).')

    level = str(raw_q.get('cognitive_level', 'NB')).strip().upper()
    if level not in ('NB', 'TH', 'VD'):
        level = 'NB'

    try:
        points = Decimal(str(raw_q.get('points', '1.00'))).quantize(Decimal('0.01'))
        if points <= 0:
            points = Decimal('1.00')
    except (InvalidOperation, ValueError):
        points = Decimal('1.00')

    payload = {}
    if qtype == 'mcq':
        choices = raw_q.get('choices') or []
        if not isinstance(choices, list) or len(choices) < 2:
            errors.append(f'Câu #{index} (Dạng 1): Cần ít nhất 2 lựa chọn (khuyến nghị 4 lựa chọn A-D).')
        else:
            norm_choices = []
            keys_seen = set()
            for idx_c, ch in enumerate(choices):
                if isinstance(ch, dict):
                    k = str(ch.get('key', chr(65 + idx_c))).strip().upper()
                    t = str(ch.get('text', '')).strip()
                else:
                    k = chr(65 + idx_c)
                    t = str(ch).strip()
                norm_choices.append({'key': k, 'text': t})
                keys_seen.add(k)
            correct = str(raw_q.get('correct', '')).strip().upper()
            if correct not in keys_seen:
                errors.append(f'Câu #{index} (Dạng 1): Đáp án đúng "{correct}" không khớp với các phương án {sorted(keys_seen)}.')
            payload = {'choices': norm_choices, 'correct': correct}

    elif qtype == 'true_false':
        statements = raw_q.get('statements') or []
        if not isinstance(statements, list) or len(statements) != 4:
            errors.append(f'Câu #{index} (Dạng 2): Phải có đúng 4 ý a, b, c, d.')
        else:
            norm_stmts = []
            for idx_s, st in enumerate(statements):
                if not isinstance(st, dict) or 'text' not in st or 'is_true' not in st:
                    errors.append(f'Câu #{index} (Dạng 2): Ý #{idx_s + 1} thiếu trường "text" hoặc "is_true".')
                    continue
                norm_stmts.append({
                    'key': str(st.get('key', chr(97 + idx_s))).strip().lower(),
                    'text': str(st.get('text', '')).strip(),
                    'is_true': bool(st['is_true']),
                })
            payload = {'statements': norm_stmts}

    elif qtype == 'short_answer':
        acc = raw_q.get('accepted_answers')
        if isinstance(acc, str):
            acc = [a.strip() for a in acc.split('|') if a.strip()]
        if not isinstance(acc, list) or not [str(a).strip() for a in acc if str(a).strip()]:
            errors.append(f'Câu #{index} (Dạng 3): Cần ít nhất 1 đáp án trong "accepted_answers".')
        else:
            tol = raw_q.get('numeric_tolerance')
            if tol in ('', None):
                tol = None
            else:
                try:
                    tol = float(tol)
                except (TypeError, ValueError):
                    tol = None
            payload = {
                'accepted_answers': [str(a).strip() for a in acc if str(a).strip()],
                'numeric_tolerance': tol,
                'case_sensitive': bool(raw_q.get('case_sensitive', False)),
            }

    elif qtype == 'essay':
        payload = {
            'model_answer': str(raw_q.get('model_answer', '')).strip(),
            'grading_guide': str(raw_q.get('grading_guide', '')).strip(),
            'allow_attachment': bool(raw_q.get('allow_attachment', True)),
        }

    elif qtype in ('reading_passage', 'cluster'):
        raw_subs = raw_q.get('sub_questions') or []
        if not isinstance(raw_subs, list) or not raw_subs:
            errors.append(f'Câu #{index} ({qtype}): Cần ít nhất 1 câu hỏi con trong "sub_questions".')
        else:
            norm_subs = []
            sum_pts = Decimal('0.00')
            for s_idx, sq in enumerate(raw_subs, start=1):
                if not isinstance(sq, dict):
                    errors.append(f'Câu #{index}, câu con #{s_idx}: Không phải đối tượng JSON hợp lệ.')
                    continue
                sq_t = str(sq.get('question_type') or 'mcq').strip().lower()
                if sq_t not in ('mcq', 'true_false', 'short_answer', 'essay'):
                    errors.append(f'Câu #{index}, câu con #{s_idx}: question_type "{sq_t}" không hợp lệ.')
                    continue
                sq_stem = str(sq.get('stem') or '').strip()
                if not sq_stem:
                    errors.append(f'Câu #{index}, câu con #{s_idx}: Thiếu nội dung câu hỏi con (stem).')
                    continue
                try:
                    sq_pts = Decimal(str(sq.get('points', '0.25' if qtype == 'reading_passage' else '0.50'))).quantize(Decimal('0.01'))
                    if sq_pts <= 0:
                        sq_pts = Decimal('0.25')
                except (InvalidOperation, ValueError):
                    sq_pts = Decimal('0.25')
                sum_pts += sq_pts
                sq_entry = {
                    'id': re.sub(r'[^A-Za-z0-9_-]', '', str(sq.get('id') or f'sq{s_idx}')) or f'sq{s_idx}',
                    'question_type': sq_t,
                    'stem': sq_stem,
                    'points': str(sq_pts),
                    'explanation': str(sq.get('explanation') or '').strip(),
                }
                if sq_t == 'mcq':
                    chs = sq.get('choices') or []
                    if not isinstance(chs, list) or len(chs) < 2:
                        errors.append(f'Câu #{index}, câu con #{s_idx} (MCQ): Cần ít nhất 2 lựa chọn.')
                        continue
                    norm_chs = []
                    seen_k = set()
                    for ci, ch in enumerate(chs):
                        k = str(ch.get('key', chr(65 + ci))).strip().upper() if isinstance(ch, dict) else chr(65 + ci)
                        t = str(ch.get('text', '')).strip() if isinstance(ch, dict) else str(ch).strip()
                        norm_chs.append({'key': k, 'text': t})
                        seen_k.add(k)
                    corr = str(sq.get('correct') or '').strip().upper()
                    if corr not in seen_k:
                        errors.append(f'Câu #{index}, câu con #{s_idx} (MCQ): Đáp án đúng "{corr}" không khớp {sorted(seen_k)}.')
                        continue
                    sq_entry['choices'] = norm_chs
                    sq_entry['correct'] = corr
                elif sq_t == 'true_false':
                    stmts = sq.get('statements') or []
                    if not isinstance(stmts, list) or len(stmts) != 4:
                        errors.append(f'Câu #{index}, câu con #{s_idx} (Đ/S): Phải có đúng 4 ý a, b, c, d.')
                        continue
                    sq_entry['statements'] = [
                        {
                            'key': str(st.get('key', chr(97 + si))).strip().lower(),
                            'text': str(st.get('text', '')).strip(),
                            'is_true': bool(st.get('is_true', False)),
                        }
                        for si, st in enumerate(stmts) if isinstance(st, dict)
                    ]
                elif sq_t == 'short_answer':
                    acc = sq.get('accepted_answers')
                    if isinstance(acc, str):
                        acc = [a.strip() for a in acc.split('|') if a.strip()]
                    acc_clean = [str(a).strip() for a in (acc or []) if str(a).strip()]
                    if not acc_clean:
                        errors.append(f'Câu #{index}, câu con #{s_idx} (Trả lời ngắn): Thiếu accepted_answers.')
                        continue
                    sq_entry['accepted_answers'] = acc_clean
                    sq_entry['numeric_tolerance'] = sq.get('numeric_tolerance') if sq.get('numeric_tolerance') not in ('', None) else None
                    sq_entry['case_sensitive'] = bool(sq.get('case_sensitive', False))
                elif sq_t == 'essay':
                    sq_entry['model_answer'] = str(sq.get('model_answer') or '').strip()
                    sq_entry['grading_guide'] = str(sq.get('grading_guide') or '').strip()
                    sq_entry['allow_attachment'] = bool(sq.get('allow_attachment', False))
                norm_subs.append(sq_entry)

            if 'points' not in raw_q and sum_pts > 0:
                points = sum_pts
            payload = {
                'passage_title': str(raw_q.get('passage_title') or '').strip(),
                'shuffle_sub_questions': bool(raw_q.get('shuffle_sub_questions', False)),
                'shuffle_sub_choices': bool(raw_q.get('shuffle_sub_choices', True)),
                'sub_questions': norm_subs,
            }

    if errors:
        return None, errors

    tcode = str(raw_q.get('topic_code', '')).strip().upper()
    matched_topic = topic_by_code.get(tcode) or default_topic
    tags = [str(t).strip()[:64] for t in (raw_q.get('tags') or []) if str(t).strip()]
    qhash = compute_question_hash(qtype, stem)

    return {
        'index': index,
        'question_type': qtype,
        'cognitive_level': level,
        'topic_id': matched_topic.id if matched_topic else None,
        'topic_code': matched_topic.code if matched_topic else '',
        'topic_name': matched_topic.name if matched_topic else '',
        'grade_level': int(raw_q.get('grade_level') or default_grade or 0),
        'points': str(points),
        'stem': stem,
        'payload': payload,
        'explanation': str(raw_q.get('explanation', '')).strip(),
        'tags': tags,
        'content_hash': qhash,
    }, []


def parse_and_validate_ai_json(raw_text, *, default_subject=None, default_topic=None, default_grade=0, user=None):
    """Parse AI JSON output (`csoj_qbank_v1` or `csoj_exam_v1`), validate all CT 2018 types, and flag duplicates against Question Bank."""
    cleaned = _extract_json_text(raw_text)
    if not cleaned:
        return {'valid': [], 'errors': ['Chưa có dữ liệu JSON đầu vào.'], 'total_parsed': 0, 'exam_meta': {}}

    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        # Fallback: normalize smart/curly quotes only when raw JSON failed to parse
        # (preserves valid Vietnamese “...” inside JSON strings when the JSON itself is valid)
        norm_quotes = (
            cleaned.replace('\u201c', '"')
            .replace('\u201d', '"')
            .replace('\u2018', "'")
            .replace('\u2019', "'")
        )
        try:
            parsed = json.loads(norm_quotes)
        except ValueError:
            return {
                'valid': [],
                'errors': [f'JSON không hợp lệ ({exc}). Mẹo: đảm bảo dấu \\ trong công thức LaTeX được escape thành \\\\.'],
                'total_parsed': 0,
                'exam_meta': {},
            }

    exam_meta = {}
    if isinstance(parsed, dict):
        raw_list = parsed.get('questions')
        if not isinstance(raw_list, list):
            return {'valid': [], 'errors': ['Đối tượng JSON phải có mảng "questions": [...].'], 'total_parsed': 0, 'exam_meta': {}}
        tf_mode = str(parsed.get('tf_scoring_mode') or '').strip()
        if tf_mode not in ('progressive', 'equal', 'custom_count', 'per_statement'):
            tf_mode = ''
        dur = parsed.get('duration_minutes')
        try:
            dur = int(dur) if dur not in (None, '') else None
            if dur is not None and (dur < 1 or dur > 600):
                dur = None
        except (TypeError, ValueError):
            dur = None
        exam_meta = {
            'quiz_title': str(parsed.get('quiz_title') or parsed.get('title') or '').strip()[:255],
            'description': str(parsed.get('description') or '').strip(),
            'duration_minutes': dur,
            'tf_scoring_mode': tf_mode,
        }
    elif isinstance(parsed, list):
        raw_list = parsed
    else:
        return {'valid': [], 'errors': ['Dữ liệu JSON phải là một object chứa "questions" hoặc mảng các câu hỏi.'], 'total_parsed': 0, 'exam_meta': {}}

    topics_qs = Topic.objects.filter(subject=default_subject) if default_subject else Topic.objects.all()
    topic_by_code = {t.code.upper(): t for t in topics_qs}

    valid = []
    errors = []
    for idx, item in enumerate(raw_list, start=1):
        norm, errs = _validate_single_question(
            item, idx, topic_by_code=topic_by_code, default_topic=default_topic, default_grade=default_grade,
        )
        if errs:
            errors.extend(errs)
        elif norm:
            valid.append(norm)

    # Duplicate check ONLY against active Question Bank entries (never against private exam-only drafts)
    hashes = {v['content_hash'] for v in valid}
    if user is not None:
        from lms.permissions import visible_questions_queryset
        dup_qs = visible_questions_queryset(user).filter(content_hash__in=hashes, is_archived=False)
    else:
        dup_qs = Question.objects.filter(content_hash__in=hashes, in_question_bank=True, is_archived=False)

    existing_by_hash = {}
    for qid, qh in dup_qs.order_by('id').values_list('id', 'content_hash'):
        existing_by_hash.setdefault(qh, qid)

    seen_in_batch = set()
    for v in valid:
        bank_id = existing_by_hash.get(v['content_hash'])
        v['existing_bank_id'] = bank_id
        v['is_duplicate'] = bool(bank_id) or (v['content_hash'] in seen_in_batch)
        v['is_batch_duplicate'] = (v['content_hash'] in seen_in_batch)
        seen_in_batch.add(v['content_hash'])

    return {'valid': valid, 'errors': errors, 'total_parsed': len(raw_list), 'exam_meta': exam_meta}


@transaction.atomic
def commit_direct_quiz_from_ai(
    validated_items,
    *,
    owner,
    user,
    quiz_title,
    description='',
    subject=None,
    default_grade=0,
    tf_scoring_mode='progressive',
    shuffle_questions=True,
    shuffle_choices=True,
    review_policy='after_submit',
    questions_per_page=0,
    bank_decisions=None,
    default_bank_topic_id=None,
    bank_share_scope='private',
    bank_shared_departments=None,
    publish_to_library=True,
):
    """Create a Quiz directly from AI-parsed questions without a matrix.

    Each item in `validated_items` can independently choose its bank lifecycle via `bank_decisions[index]`:
      - `mode == 'exam_only'`: create Question with `in_question_bank=False, share_scope='private'` (can be promoted later).
      - `mode == 'bank'`: create Question with `in_question_bank=True` under chosen topic/share_scope.
      - `mode == 'reuse'`: reuse existing visible Question Bank entry (`existing_bank_id`) without duplicating.
    """
    from lms.permissions import visible_questions_queryset, visible_topics_queryset

    bank_decisions = bank_decisions or {}
    allowed_topic_ids = set(visible_topics_queryset(user).values_list('id', flat=True))
    allowed_bank_qs = visible_questions_queryset(user).filter(is_archived=False)

    safe_default_topic_id = (
        int(default_bank_topic_id)
        if (default_bank_topic_id and str(default_bank_topic_id).isdigit() and int(default_bank_topic_id) in allowed_topic_ids)
        else None
    )

    mc = {'source': 'ai_direct_import'}
    try:
        qpp = max(0, min(100, int(questions_per_page or 0)))
    except (TypeError, ValueError):
        qpp = 0
    if qpp > 0:
        mc['display_mode'] = 'paginated'
        mc['questions_per_page'] = qpp

    quiz = Quiz.objects.create(
        title=(quiz_title or 'Đề kiểm tra nhập từ AI').strip()[:255],
        description=(description or '').strip(),
        owner=owner,
        subject=subject,
        grade_level=int(default_grade or 0),
        tf_scoring_mode=tf_scoring_mode if tf_scoring_mode in dict(Quiz.TF_SCORING_CHOICES) else 'progressive',
        shuffle_questions=bool(shuffle_questions),
        shuffle_choices=bool(shuffle_choices),
        review_policy=review_policy if review_policy in dict(Quiz.REVIEW_POLICY_CHOICES) else 'after_submit',
        matrix_config=mc,
    )

    stats = {'total': 0, 'in_bank': 0, 'exam_only': 0, 'reused': 0, 'skipped_bank_dups': 0}
    seen_qids = set()
    # Prevent duplicate bank inserts within the same commit batch
    existing_bank_hashes = set(
        allowed_bank_qs.filter(owner=owner).values_list('content_hash', flat=True)
    )

    order_idx = 0
    for item in validated_items:
        idx_key = str(item.get('index'))
        dec = bank_decisions.get(idx_key) or {}
        mode = dec.get('mode') or 'exam_only'
        pts = Decimal(str(item.get('points', '1.00'))).quantize(Decimal('0.01'))
        if pts <= 0:
            pts = Decimal('1.00')

        # Resolve per-question topic override (falling back to AI matched topic -> default bank topic)
        raw_tid = dec.get('topic_id')
        if raw_tid and str(raw_tid).isdigit() and int(raw_tid) in allowed_topic_ids:
            chosen_topic_id = int(raw_tid)
        elif item.get('topic_id') and int(item['topic_id']) in allowed_topic_ids:
            chosen_topic_id = int(item['topic_id'])
        else:
            chosen_topic_id = safe_default_topic_id

        q_obj = None
        if mode == 'reuse' and item.get('existing_bank_id'):
            q_obj = allowed_bank_qs.filter(pk=item['existing_bank_id']).first()
            if q_obj and q_obj.id not in seen_qids:
                stats['reused'] += 1
            else:
                q_obj = None

        if q_obj is None:
            put_in_bank = (mode == 'bank')
            q_hash = item.get('content_hash') or compute_question_hash(item['question_type'], item['stem'])
            if put_in_bank and q_hash in existing_bank_hashes:
                # Avoid creating duplicate in Question Bank: keep this copy exam_only and report cleanly
                put_in_bank = False
                stats['skipped_bank_dups'] += 1

            q_obj = Question.objects.create(
                owner=owner,
                subject=subject,
                topic_id=chosen_topic_id,
                grade_level=int(item.get('grade_level') or default_grade or 0),
                cognitive_level=item.get('cognitive_level', 'NB'),
                question_type=item['question_type'],
                stem=item['stem'],
                payload=item['payload'],
                explanation=item.get('explanation', ''),
                default_points=pts,
                share_scope=bank_share_scope if put_in_bank else 'private',
                in_question_bank=put_in_bank,
            )
            if put_in_bank:
                existing_bank_hashes.add(q_hash)
                if bank_shared_departments:
                    q_obj.shared_departments.set(bank_shared_departments)
                stats['in_bank'] += 1
            else:
                stats['exam_only'] += 1

            for tag_name in (item.get('tags') or [])[:8]:
                t_obj, _ = ResourceTag.objects.get_or_create(name=tag_name)
                q_obj.tags.add(t_obj)

        if q_obj.id in seen_qids:
            continue
        seen_qids.add(q_obj.id)
        QuizQuestion.objects.create(quiz=quiz, question=q_obj, order=order_idx, points=pts)
        order_idx += 1
        stats['total'] += 1

    created_resource = None
    if publish_to_library and stats['total'] > 0:
        ct = ContentType.objects.get_for_model(Quiz)
        created_resource = Resource.objects.create(
            title=quiz.title,
            description=quiz.description,
            owner=owner,
            subject=subject,
            grade_level=int(default_grade or 0),
            share_scope=bank_share_scope if stats['in_bank'] > 0 else 'private',
            handler_code='quiz',
            content_type=ct,
            object_id=quiz.id,
            config={'quiz_id': quiz.id},
        )
        if stats['in_bank'] > 0 and bank_shared_departments:
            created_resource.shared_departments.set(bank_shared_departments)
        created_resource.create_new_version(
            payload={'quiz_id': quiz.id, 'question_count': stats['total']},
            changelog=f'Tạo đề trực tiếp từ Prompt AI ({stats["total"]} câu)',
            created_by=owner,
        )

    return {
        'quiz': quiz,
        'resource': created_resource,
        'stats': stats,
    }


@transaction.atomic
def promote_quiz_questions_to_bank(
    quiz,
    question_ids,
    *,
    owner,
    user,
    subject=None,
    topic_id=None,
    grade_level=None,
    share_scope='private',
    shared_departments=None,
):
    """Promote exam-only (`in_question_bank=False`) questions inside a Quiz into the Question Bank in-place.

    Preserves `question_id` so existing `QuizQuestion`, `PaperExamBatch`, and historical `Attempt` snapshots never break.
    """
    from lms.permissions import visible_topics_queryset

    allowed_topic_ids = set(visible_topics_queryset(user).values_list('id', flat=True))
    safe_topic_id = (
        int(topic_id)
        if (topic_id and str(topic_id).isdigit() and int(topic_id) in allowed_topic_ids)
        else None
    )

    qids = [int(x) for x in (question_ids or []) if str(x).isdigit()]
    if not qids:
        return {'promoted': 0, 'skipped_duplicates': 0, 'already_in_bank': 0}

    linked_qids = set(quiz.quiz_questions.filter(question_id__in=qids).values_list('question_id', flat=True))
    qs = Question.objects.filter(id__in=linked_qids, is_archived=False)
    if not user.is_superuser:
        qs = qs.filter(owner=owner)

    existing_bank_hashes = set(
        Question.objects.filter(owner=owner, in_question_bank=True, is_archived=False)
        .values_list('content_hash', flat=True)
    )

    promoted = 0
    skipped_duplicates = 0
    already_in_bank = 0

    for q in qs.order_by('id'):
        if q.in_question_bank:
            already_in_bank += 1
            continue
        qhash = q.content_hash or compute_question_hash(q.question_type, q.stem)
        if qhash in existing_bank_hashes:
            skipped_duplicates += 1
            continue

        q.in_question_bank = True
        if subject is not None:
            q.subject = subject
        elif q.subject_id is None and quiz.subject_id:
            q.subject_id = quiz.subject_id
        if safe_topic_id is not None:
            q.topic_id = safe_topic_id
        if grade_level is not None and str(grade_level).isdigit():
            q.grade_level = int(grade_level)
        elif not q.grade_level and quiz.grade_level:
            q.grade_level = quiz.grade_level
        q.share_scope = share_scope or 'private'
        q.save(update_fields=['in_question_bank', 'subject', 'topic', 'grade_level', 'share_scope', 'updated_at'])
        if shared_departments and q.share_scope == 'department':
            q.shared_departments.set(shared_departments)
        existing_bank_hashes.add(qhash)
        promoted += 1

    return {
        'promoted': promoted,
        'skipped_duplicates': skipped_duplicates,
        'already_in_bank': already_in_bank,
    }


def cleanup_orphan_exam_only_questions(question_ids):
    """Safely delete `in_question_bank=False` questions no longer referenced by any Quiz."""
    from django.db.models.deletion import ProtectedError

    qids = [int(x) for x in (question_ids or []) if str(x).isdigit()]
    if not qids:
        return 0
    deleted = 0
    for q in Question.objects.filter(id__in=qids, in_question_bank=False):
        if not q.in_quizzes.exists():
            try:
                q.delete()
                deleted += 1
            except ProtectedError:
                pass
    return deleted


@transaction.atomic
def commit_imported_questions(
    validated_items,
    *,
    owner,
    subject=None,
    default_grade=0,
    share_scope='private',
    shared_departments=None,
    create_quiz_title='',
):
    """Bulk-create Questions from validated preview items and optionally create a ready-to-assign Quiz."""
    created_questions = []
    for item in validated_items:
        q = Question.objects.create(
            owner=owner,
            subject=subject,
            topic_id=item.get('topic_id'),
            grade_level=int(item.get('grade_level') or default_grade or 0),
            cognitive_level=item.get('cognitive_level', 'NB'),
            question_type=item['question_type'],
            stem=item['stem'],
            payload=item['payload'],
            explanation=item.get('explanation', ''),
            default_points=Decimal(str(item.get('points', '1.00'))),
            share_scope=share_scope,
        )
        if shared_departments:
            q.shared_departments.set(shared_departments)
        for tag_name in (item.get('tags') or [])[:8]:
            t_obj, _ = ResourceTag.objects.get_or_create(name=tag_name)
            q.tags.add(t_obj)
        created_questions.append((q, Decimal(str(item.get('points', '1.00')))))

    created_quiz = None
    created_resource = None
    if create_quiz_title and created_questions:
        created_quiz = Quiz.objects.create(
            title=create_quiz_title.strip(),
            owner=owner,
            subject=subject,
            grade_level=int(default_grade or 0),
        )
        for idx, (q, pts) in enumerate(created_questions):
            QuizQuestion.objects.create(quiz=created_quiz, question=q, order=idx, points=pts)

        ct = ContentType.objects.get_for_model(Quiz)
        created_resource = Resource.objects.create(
            title=created_quiz.title,
            owner=owner,
            subject=subject,
            grade_level=int(default_grade or 0),
            share_scope=share_scope,
            handler_code='quiz',
            content_type=ct,
            object_id=created_quiz.id,
            config={'quiz_id': created_quiz.id},
        )
        if shared_departments:
            created_resource.shared_departments.set(shared_departments)
        created_resource.create_new_version(
            payload={'quiz_id': created_quiz.id, 'question_count': len(created_questions)},
            changelog=f'Tạo tự động từ nhập {len(created_questions)} câu hỏi',
            created_by=owner,
        )

    return {
        'questions': [q for q, _ in created_questions],
        'quiz': created_quiz,
        'resource': created_resource,
    }


def generate_excel_template_bytes():
    """Generate a clean .xlsx template for teachers who prefer Excel question import."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Questions'
    headers = [
        'question_type', 'cognitive_level', 'topic_code', 'points', 'stem',
        'opt_A', 'opt_B', 'opt_C', 'opt_D', 'answer', 'explanation', 'tags',
    ]
    ws.append(headers)
    ws.append([
        'mcq', 'NB', '', 0.25, 'Kết quả của 2 + 3 là?',
        '4', '5', '6', '7', 'B', '2 + 3 = 5', 'Toan,CoBan',
    ])
    ws.append([
        'true_false', 'TH', '', 1.0, 'Xét các mệnh đề về Python:',
        'Python phân biệt chữ hoa thường', 'List là bất biến', 'Tuple là bất biến', 'Dict dùng cặp key-value',
        'T,F,T,T', 'List có thể thay đổi phần tử.', 'Python',
    ])
    ws.append([
        'short_answer', 'VD', '', 0.5, 'Giá trị của 2^10 là?',
        '', '', '', '', '1024', '2 mũ 10 = 1024', 'NhiPhan',
    ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_excel_questions(uploaded_file, *, default_subject=None, default_topic=None, default_grade=0):
    """Parse an uploaded .xlsx file into the same validated structure as AI JSON import."""
    import openpyxl

    wb = openpyxl.load_workbook(uploaded_file, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        return {'valid': [], 'errors': ['File Excel không có dòng dữ liệu nào.'], 'total_parsed': 0}

    headers = [str(h or '').strip().lower() for h in rows[0]]
    raw_questions = []
    for r in rows[1:]:
        if not any(r):
            continue
        row_map = {headers[i]: (r[i] if i < len(r) else '') for i in range(len(headers))}
        qtype = str(row_map.get('question_type', 'mcq')).strip().lower()
        ans_raw = str(row_map.get('answer', '')).strip()
        q_dict = {
            'question_type': qtype,
            'cognitive_level': str(row_map.get('cognitive_level', 'NB')).strip().upper(),
            'topic_code': str(row_map.get('topic_code', '')).strip(),
            'points': str(row_map.get('points', '1.00') or '1.00'),
            'stem': str(row_map.get('stem', '')).strip(),
            'explanation': str(row_map.get('explanation', '')).strip(),
            'tags': [t.strip() for t in str(row_map.get('tags', '')).split(',') if t.strip()],
        }
        if qtype == 'mcq':
            q_dict['choices'] = [
                {'key': 'A', 'text': str(row_map.get('opt_a', '')).strip()},
                {'key': 'B', 'text': str(row_map.get('opt_b', '')).strip()},
                {'key': 'C', 'text': str(row_map.get('opt_c', '')).strip()},
                {'key': 'D', 'text': str(row_map.get('opt_d', '')).strip()},
            ]
            q_dict['correct'] = ans_raw.upper()
        elif qtype == 'true_false':
            flags = [f.strip().upper() in ('T', 'TRUE', '1', 'D', 'Đ', 'ĐÚNG') for f in ans_raw.split(',')]
            while len(flags) < 4:
                flags.append(False)
            q_dict['statements'] = [
                {'key': 'a', 'text': str(row_map.get('opt_a', '')).strip(), 'is_true': flags[0]},
                {'key': 'b', 'text': str(row_map.get('opt_b', '')).strip(), 'is_true': flags[1]},
                {'key': 'c', 'text': str(row_map.get('opt_c', '')).strip(), 'is_true': flags[2]},
                {'key': 'd', 'text': str(row_map.get('opt_d', '')).strip(), 'is_true': flags[3]},
            ]
        elif qtype == 'short_answer':
            q_dict['accepted_answers'] = [a.strip() for a in ans_raw.split('|') if a.strip()]
        elif qtype == 'essay':
            q_dict['model_answer'] = ans_raw
        raw_questions.append(q_dict)

    return parse_and_validate_ai_json(
        json.dumps({'schema_version': SCHEMA_VERSION, 'questions': raw_questions}),
        default_subject=default_subject,
        default_topic=default_topic,
        default_grade=default_grade,
    )


def parse_docx_questions(uploaded_file, *, default_subject=None, default_topic=None, default_grade=0):
    """Parse structured Word (.docx) paragraphs (`Câu 1: ...`, `A. ...`, `Đáp án: B`) preserving native Word Equations (`<m:oMath>`) as LaTeX."""
    from lms.services.math_export import extract_docx_lines_with_math

    lines = extract_docx_lines_with_math(uploaded_file)

    raw_questions = []
    cur = None

    def flush():
        if cur and cur.get('stem'):
            raw_questions.append(cur)

    for line in lines:
        # Strip optional markdown bold wrapper around question prefix (e.g. `**Câu 1:** ...` from Pandoc)
        clean_line = re.sub(r'^\*\*([^*]+)\*\*\s*', r'\1 ', line).strip()
        # Strip optional bullet prefix `- A. ...` produced when Pandoc exports list choices
        clean_line = re.sub(r'^[-*]\s+', '', clean_line)
        clean_line = re.sub(r'^\*\*([A-Da-d][.)])\*\*\s*', r'\1 ', clean_line)

        m_q = re.match(r'^(?:Câu|Cau|Question)\s*\d+\s*(?:\([^)]*\))?\s*[:.)]\s*(.+)$', clean_line, re.IGNORECASE)
        if m_q:
            flush()
            cur = {
                'question_type': 'mcq',
                'cognitive_level': 'NB',
                'points': '0.25',
                'stem': m_q.group(1).strip(),
                'choices': [],
                'correct': '',
                'explanation': '',
            }
            continue
        if not cur:
            continue
        m_opt = re.match(r'^([A-D])\s*[.)]\s*(.+)$', clean_line)
        if m_opt:
            cur['choices'].append({'key': m_opt.group(1).upper(), 'text': m_opt.group(2).strip()})
            continue
        m_ans = re.match(r'^(?:Đáp án|Dap an|Answer)\s*[:\-]\s*([A-D])\b', clean_line, re.IGNORECASE)
        if m_ans:
            cur['correct'] = m_ans.group(1).upper()
            continue
        m_exp = re.match(r'^(?:Lời giải|Giải thích|Explanation)\s*[:\-]\s*(.+)$', clean_line, re.IGNORECASE)
        if m_exp:
            cur['explanation'] = m_exp.group(1).strip()
            continue
        # Continuation line of stem
        if not cur['choices']:
            cur['stem'] += '\n' + clean_line

    flush()
    if not raw_questions:
        return {
            'valid': [],
            'errors': [
                'Không nhận diện được câu hỏi trong file Word. '
                'Định dạng chuẩn: "Câu 1: ...", các dòng "A. ...", "B. ...", "C. ...", "D. ...", "Đáp án: A". '
                'Gợi ý: dùng chức năng Nhập bằng Prompt AI để chuyển đổi mọi file Word bất kỳ!'
            ],
            'total_parsed': 0,
        }

    return parse_and_validate_ai_json(
        json.dumps({'schema_version': SCHEMA_VERSION, 'questions': raw_questions}),
        default_subject=default_subject,
        default_topic=default_topic,
        default_grade=default_grade,
    )
