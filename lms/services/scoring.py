"""CT 2018 Quiz scoring engine, immutable attempt snapshots, matrix generator, orphan finalizer & regrade."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import random
import re

from django.db import transaction
from django.utils import timezone

from lms.models import Attempt, Question, QuizQuestion, QuizSubmission
from lms.models.quiz import COMPOSITE_QUESTION_TYPES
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


def normalize_composite_payload(payload):
    """Normalize payload for `reading_passage` & `cluster` questions (shared stimulus + sub_questions)."""
    raw = payload if isinstance(payload, dict) else {}
    raw_subs = raw.get('sub_questions') or []
    subs = []
    for idx, sq in enumerate(raw_subs, start=1):
        if not isinstance(sq, dict):
            continue
        sq_type = str(sq.get('question_type') or 'mcq').strip().lower()
        if sq_type not in ('mcq', 'true_false', 'short_answer', 'essay'):
            sq_type = 'mcq'
        sq_id = re.sub(r'[^A-Za-z0-9_-]', '', str(sq.get('id') or f'sq{idx}')) or f'sq{idx}'
        try:
            sq_pts = _q2(Decimal(str(sq.get('points', '1.00'))))
            if sq_pts <= 0:
                sq_pts = Decimal('1.00')
        except (InvalidOperation, ValueError):
            sq_pts = Decimal('1.00')
        entry = {
            'id': sq_id,
            'question_type': sq_type,
            'stem': str(sq.get('stem') or '').strip(),
            'points': str(sq_pts),
            'explanation': str(sq.get('explanation') or '').strip(),
        }
        if sq_type == 'mcq':
            choices = []
            for c_idx, ch in enumerate(sq.get('choices') or []):
                if isinstance(ch, dict):
                    choices.append({
                        'key': str(ch.get('key') or chr(65 + c_idx)).strip().upper(),
                        'text': str(ch.get('text') or '').strip(),
                    })
                else:
                    choices.append({'key': chr(65 + c_idx), 'text': str(ch).strip()})
            if not choices:
                choices = [{'key': k, 'text': ''} for k in ('A', 'B', 'C', 'D')]
            entry['choices'] = choices
            entry['correct'] = str(sq.get('correct') or 'A').strip().upper()
        elif sq_type == 'true_false':
            stmts = []
            for s_idx, st in enumerate(sq.get('statements') or []):
                if isinstance(st, dict):
                    stmts.append({
                        'key': str(st.get('key') or chr(97 + s_idx)).strip().lower(),
                        'text': str(st.get('text') or '').strip(),
                        'is_true': bool(st.get('is_true', False)),
                    })
            if not stmts:
                stmts = [{'key': k, 'text': '', 'is_true': False} for k in ('a', 'b', 'c', 'd')]
            entry['statements'] = stmts
        elif sq_type == 'short_answer':
            raw_acc = sq.get('accepted_answers') or []
            if isinstance(raw_acc, str):
                acc_list = [a.strip() for a in raw_acc.replace('\n', '|').split('|') if a.strip()]
            else:
                acc_list = [str(a).strip() for a in raw_acc if str(a).strip()]
            entry['accepted_answers'] = acc_list
            entry['numeric_tolerance'] = sq.get('numeric_tolerance') if sq.get('numeric_tolerance') not in ('', None) else None
            entry['case_sensitive'] = bool(sq.get('case_sensitive', False))
        elif sq_type == 'essay':
            entry['model_answer'] = str(sq.get('model_answer') or '').strip()
            entry['grading_guide'] = str(sq.get('grading_guide') or '').strip()
            entry['allow_attachment'] = bool(sq.get('allow_attachment', False))
        subs.append(entry)

    return {
        'passage_title': str(raw.get('passage_title') or '').strip(),
        'shuffle_sub_questions': bool(raw.get('shuffle_sub_questions', False)),
        'shuffle_sub_choices': bool(raw.get('shuffle_sub_choices', True)),
        'sub_questions': subs,
    }


def extract_quiz_answers_from_post(post_data, snapshot, base_answers=None):
    """Parse student form POST answers uniformly for standard + composite (reading_passage/cluster) questions."""
    answers = dict(base_answers or {})
    for q in (snapshot or {}).get('questions', []):
        qid = str(q['question_id'])
        qtype = q['question_type']
        if qtype == 'mcq':
            val = post_data.get(f'q_{qid}')
            if val is not None:
                answers[qid] = val
        elif qtype == 'true_false':
            tf_map = {}
            for st in q.get('statements', []):
                sk = st['key']
                val = post_data.get(f'q_{qid}_{sk}')
                if val is not None:
                    tf_map[sk] = (val == 'true')
            answers[qid] = tf_map
        elif qtype in ('short_answer', 'essay'):
            val = post_data.get(f'q_{qid}')
            if val is not None:
                answers[qid] = val
        elif qtype in COMPOSITE_QUESTION_TYPES:
            sub_ans = dict(answers.get(qid) or {}) if isinstance(answers.get(qid), dict) else {}
            for sq in q.get('sub_questions', []):
                sqid = str(sq['id'])
                sqt = sq['question_type']
                if sqt == 'mcq':
                    val = post_data.get(f'q_{qid}_sub_{sqid}')
                    if val is not None:
                        sub_ans[sqid] = val
                elif sqt == 'true_false':
                    tf_map = {}
                    for st in sq.get('statements', []):
                        sk = st['key']
                        val = post_data.get(f'q_{qid}_sub_{sqid}_{sk}')
                        if val is not None:
                            tf_map[sk] = (val == 'true')
                    sub_ans[sqid] = tf_map
                elif sqt in ('short_answer', 'essay'):
                    val = post_data.get(f'q_{qid}_sub_{sqid}')
                    if val is not None:
                        sub_ans[sqid] = val
            answers[qid] = sub_ans
    return answers


QUIZ_SECTION_SPECS = [
    ('mcq', 'Câu trắc nghiệm nhiều phương án lựa chọn', 'Mỗi câu hỏi thí sinh chỉ chọn một phương án.'),
    ('true_false', 'Câu trắc nghiệm đúng sai', 'Trong mỗi ý a), b), c), d) ở mỗi câu, thí sinh chọn đúng hoặc sai.'),
    ('short_answer', 'Câu trắc nghiệm trả lời ngắn', 'Thí sinh điền đáp án ngắn gọn vào ô trả lời.'),
    ('reading_passage', 'Đọc hiểu văn bản', 'Đọc kỹ ngữ liệu và trả lời các câu hỏi kèm theo.'),
    ('cluster', 'Câu hỏi chùm theo dữ kiện', 'Dựa vào dữ kiện chung để trả lời các câu hỏi kèm theo.'),
    ('essay', 'Tự luận', 'Thí sinh trình bày lời giải chi tiết.'),
]

_ROMAN_NUMERALS = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII', 'VIII']


def resolve_exam_codes(*, num_variants=4, start_code='1001', code_length=4, custom_codes=''):
    """Generate or validate a list of fixed exam codes (default 4 chars, customizable 2..8 chars or custom list).

    Examples:
        resolve_exam_codes(num_variants=4, code_length=4, start_code='1001') -> ['1001', '1002', '1003', '1004']
        resolve_exam_codes(num_variants=4, code_length=4, start_code='0101') -> ['0101', '0102', '0103', '0104']
        resolve_exam_codes(num_variants=4, code_length=3, start_code='101')  -> ['101', '102', '103', '104']
        resolve_exam_codes(num_variants=4, code_length=5, start_code='')     -> ['10001', '10002', '10003', '10004']
        resolve_exam_codes(custom_codes='A101, A102, A103')                  -> ['A101', 'A102', 'A103']
    """
    raw_custom = str(custom_codes or '').strip()
    if raw_custom:
        tokens = re.split(r'[\s,;|]+', raw_custom)
        cleaned = []
        seen = set()
        for tok in tokens:
            t = re.sub(r'[^A-Za-z0-9_-]', '', tok).upper()[:12]
            if t and t not in seen:
                seen.add(t)
                cleaned.append(t)
        if cleaned:
            return cleaned[:20]

    try:
        n_vars = max(1, min(20, int(num_variants or 4)))
    except (ValueError, TypeError):
        n_vars = 4
    try:
        c_len = max(2, min(8, int(code_length or 4)))
    except (ValueError, TypeError):
        c_len = 4

    raw_start = re.sub(r'[^A-Za-z0-9]', '', str(start_code or '').strip()).upper()
    if not raw_start:
        base_num = (10 ** (c_len - 1)) + 1
        return [str(base_num + i).zfill(c_len) for i in range(n_vars)]

    # Pure digits (e.g. '1001', '0101', '101', '10001')
    if raw_start.isdigit():
        base_num = int(raw_start)
        pad_len = max(c_len, len(raw_start))
        return [str(base_num + i).zfill(pad_len) for i in range(n_vars)]

    # Prefix + trailing digits (e.g. 'DE01' -> DE01, DE02... or 'T101' -> T101, T102...)
    m_pref = re.match(r'^([A-Z]+)(\d+)$', raw_start)
    if m_pref:
        pref, digits = m_pref.group(1), m_pref.group(2)
        base_num = int(digits)
        digit_pad = max(len(digits), max(1, c_len - len(pref)))
        return [f'{pref}{str(base_num + i).zfill(digit_pad)}' for i in range(n_vars)]

    # Fallback alpha-only prefix
    return [f'{raw_start}{i + 1}' for i in range(n_vars)]


def parse_statement_points_map(raw_map):
    """Parse optional per-statement points mapping `{'a': '0.20', 'b': '0.20', 'c': '0.30', 'd': '0.30'}`."""
    if not isinstance(raw_map, dict):
        return {}
    out = {}
    for k in ('a', 'b', 'c', 'd'):
        v = raw_map.get(k)
        if v is None or str(v).strip() == '':
            continue
        try:
            d = Decimal(str(v).strip().replace(',', '.'))
            if d >= Decimal('0'):
                out[k] = str(_q2(d))
        except (InvalidOperation, ValueError):
            continue
    return out


def get_quiz_tf_scoring_config(quiz):
    """Read normalized True/False (Part II) scoring config stored in `quiz.matrix_config['tf_scoring_config']`."""
    raw = (getattr(quiz, 'matrix_config', None) or {}).get('tf_scoring_config') or {}
    raw_pcts = raw.get('count_pcts') if isinstance(raw.get('count_pcts'), dict) else {}
    defaults_pct = {'1': '10', '2': '25', '3': '50', '4': '100'}
    count_pcts = {}
    for k, def_v in defaults_pct.items():
        v = raw_pcts.get(k, raw_pcts.get(int(k)))
        try:
            dv = Decimal(str(v).strip().replace(',', '.')) if (v is not None and str(v).strip() != '') else Decimal(def_v)
            dv = max(Decimal('0'), min(Decimal('100'), dv))
            count_pcts[k] = str(dv.normalize()) if dv == dv.to_integral() else str(_q2(dv))
        except (InvalidOperation, ValueError):
            count_pcts[k] = def_v

    stmt_pts = parse_statement_points_map(raw.get('statement_points') or {})
    if not stmt_pts:
        stmt_pts = {'a': '0.25', 'b': '0.25', 'c': '0.25', 'd': '0.25'}

    raw_q_map = raw.get('question_statement_points') if isinstance(raw.get('question_statement_points'), dict) else {}
    q_stmt_map = {}
    for qid_k, sm in raw_q_map.items():
        parsed = parse_statement_points_map(sm)
        if parsed:
            q_stmt_map[str(qid_k)] = parsed

    return {
        'mode': getattr(quiz, 'tf_scoring_mode', 'progressive') or 'progressive',
        'count_pcts': count_pcts,
        'statement_points': stmt_pts,
        'question_statement_points': q_stmt_map,
    }


def get_quiz_display_config(quiz, item_config=None):
    """Read normalized student exam display configuration stored in `quiz.matrix_config['display_config']`,
    with optional per-CourseItem `quiz_page_size` override (0 = all, 1 = single, >=2 = group by count).

    Modes:
      - 'all': show all questions in a vertical scroll (default)
      - 'single': show 1 question at a time with Prev/Next navigation
      - 'group': show questions grouped either by CT 2018 section (`group_by='section'`) or
                 fixed N questions per page (`group_by='count'`, `page_size=5`)
    """
    raw = (getattr(quiz, 'matrix_config', None) or {}).get('display_config') or {}
    mode = raw.get('mode') if raw.get('mode') in ('all', 'single', 'group') else 'all'
    group_by = raw.get('group_by') if raw.get('group_by') in ('section', 'count') else 'section'
    try:
        page_size = max(1, min(100, int(raw.get('page_size') or 5)))
    except (ValueError, TypeError):
        page_size = 5
    allow_switch = bool(raw.get('allow_student_switch', True))

    # Optional per-Classroom override (CourseItem.config['quiz_page_size'])
    if isinstance(item_config, dict) and item_config.get('quiz_page_size') not in (None, ''):
        try:
            ov_ps = int(item_config['quiz_page_size'])
            if ov_ps <= 0:
                mode = 'all'
            elif ov_ps == 1:
                mode = 'single'
                page_size = 1
            else:
                mode = 'group'
                group_by = 'count'
                page_size = max(2, min(100, ov_ps))
        except (ValueError, TypeError):
            pass

    return {
        'mode': mode,
        'group_by': group_by,
        'page_size': page_size,
        'allow_student_switch': allow_switch,
    }


def get_quiz_exam_code_config(quiz):
    """Read normalized exam-code settings stored in `quiz.matrix_config['exam_code_config']`.

    Modes:
      - 'random': fresh shuffle per online attempt
      - 'fixed': deterministic fixed codes (generated on live quiz questions)
      - 'paper_batch': locked 1-to-1 to a saved PaperExamBatch (students randomly draw one of its
                       exact shuffled variants & online results sync into that batch's psychometric analysis)
    """
    raw = (getattr(quiz, 'matrix_config', None) or {}).get('exam_code_config') or {}
    mode = raw.get('mode') if raw.get('mode') in ('random', 'fixed', 'paper_batch') else 'random'
    try:
        code_length = max(2, min(8, int(raw.get('code_length') or 4)))
    except (ValueError, TypeError):
        code_length = 4
    try:
        num_codes = max(1, min(20, int(raw.get('num_codes') or 4)))
    except (ValueError, TypeError):
        num_codes = 4
    start_code = str(raw.get('start_code') or '').strip()
    if not start_code:
        start_code = str((10 ** (code_length - 1)) + 1)
    custom_codes = str(raw.get('custom_codes') or '').strip()

    paper_batch_id = None
    paper_batch_title = ''
    raw_bid = raw.get('paper_batch_id')
    if raw_bid and str(raw_bid).isdigit():
        paper_batch_id = int(raw_bid)

    if mode == 'paper_batch' and paper_batch_id and getattr(quiz, 'id', None):
        from lms.models import PaperExamBatch
        pb = PaperExamBatch.objects.filter(pk=paper_batch_id, quiz_id=quiz.id).only('id', 'title', 'exam_codes').first()
        if pb and pb.exam_codes:
            paper_batch_title = pb.title
            codes = [str(c) for c in pb.exam_codes]
            return {
                'mode': 'paper_batch',
                'paper_batch_id': pb.id,
                'paper_batch_title': paper_batch_title,
                'code_length': len(codes[0]) if codes else code_length,
                'num_codes': len(codes),
                'start_code': codes[0] if codes else start_code,
                'custom_codes': ', '.join(codes),
                'codes': codes,
            }
        # Batch was deleted — fall back cleanly
        mode = 'random'
        paper_batch_id = None

    codes = resolve_exam_codes(
        num_variants=num_codes,
        start_code=start_code,
        code_length=code_length,
        custom_codes=custom_codes,
    )
    return {
        'mode': mode,
        'paper_batch_id': paper_batch_id,
        'paper_batch_title': paper_batch_title,
        'code_length': code_length,
        'num_codes': num_codes,
        'start_code': start_code,
        'custom_codes': custom_codes,
        'codes': codes,
    }


def sync_paper_batch_to_quiz_online(quiz, batch):
    """Bind a Quiz's online exam delivery 1-to-1 to a saved PaperExamBatch's exact shuffled exam codes."""
    codes = [str(c) for c in (batch.exam_codes or [])]
    mc = dict(quiz.matrix_config or {})
    mc['exam_code_config'] = {
        'mode': 'paper_batch',
        'paper_batch_id': batch.id,
        'paper_batch_title': batch.title,
        'code_length': len(codes[0]) if codes else 4,
        'num_codes': len(codes) or 4,
        'start_code': codes[0] if codes else '1001',
        'custom_codes': ', '.join(codes),
    }
    quiz.matrix_config = mc
    quiz.save(update_fields=['matrix_config', 'updated_at'])
    return mc['exam_code_config']


def unsync_paper_batch_from_quiz_online(quiz):
    """Switch a Quiz back from paper_batch mode to standard per-attempt random shuffling."""
    mc = dict(quiz.matrix_config or {})
    ec = dict(mc.get('exam_code_config') or {})
    ec['mode'] = 'random'
    ec.pop('paper_batch_id', None)
    ec.pop('paper_batch_title', None)
    mc['exam_code_config'] = ec
    quiz.matrix_config = mc
    quiz.save(update_fields=['matrix_config', 'updated_at'])


def _build_attempt_snapshot_from_paper_variant(quiz, batch, variant):
    """Convert an exact saved PaperExamBatch variant into a canonical online attempt_snapshot.

    Guarantees 100% identical section order, question order, and choice A/B/C/D mapping between
    the printed Word/PDF paper exam code and the Online LMS / QR exam room, and stamps `paper_batch_id`
    so online submissions automatically aggregate into that PaperExamBatch's CTT psychometric analysis.
    """
    sec_spec_map = {code: (title, sub) for code, title, sub in QUIZ_SECTION_SPECS}
    tf_cfg = get_quiz_tf_scoring_config(quiz)
    q_stmt_overrides = tf_cfg.get('question_statement_points') or {}

    # Batch-fetch live Question records for explanation / essay fallback fields
    qids = [
        q['question_id']
        for sec in (variant.get('sections') or [])
        for q in (sec.get('questions') or [])
        if q.get('question_id')
    ]
    live_q_map = {
        q.id: q
        for q in Question.objects.filter(id__in=qids).select_related('topic')
    }

    questions_snap = []
    sections_meta = []
    total_points = Decimal('0.00')
    global_idx = 0

    for sec_pos, sec in enumerate(variant.get('sections') or []):
        sec_code = sec.get('type') or 'other'
        roman = sec.get('roman') or (_ROMAN_NUMERALS[sec_pos] if sec_pos < len(_ROMAN_NUMERALS) else str(sec_pos + 1))
        base_title, base_sub = sec_spec_map.get(sec_code, ('Câu hỏi khác', ''))
        sec_full_title = f'PHẦN {roman}. {base_title}'
        sec_start = global_idx + 1
        sec_pts = Decimal('0.00')
        sec_qs = sec.get('questions') or []

        for local_idx, vq in enumerate(sec_qs, start=1):
            global_idx += 1
            qid = vq.get('question_id')
            live_q = live_q_map.get(qid)
            live_payload = dict(live_q.payload or {}) if live_q else {}
            qtype = vq.get('question_type') or sec_code
            try:
                pts = _q2(Decimal(str(vq.get('points', '1.00'))))
            except (InvalidOperation, ValueError):
                pts = Decimal('1.00')
            total_points += pts
            sec_pts += pts

            snap_entry = {
                'question_id': qid,
                'display_index': global_idx,
                'section_code': sec_code,
                'section_roman': roman,
                'section_title': sec_full_title,
                'section_subtitle': base_sub,
                'section_index': local_idx,
                'question_type': qtype,
                'cognitive_level': vq.get('cognitive_level') or (live_q.cognitive_level if live_q else 'NB'),
                'topic_name': vq.get('topic_name') or (live_q.topic.name if (live_q and live_q.topic_id) else ''),
                'stem': vq.get('stem') if vq.get('stem') is not None else (live_q.stem if live_q else ''),
                'points': str(pts),
                'explanation': (live_q.explanation or '') if live_q else '',
            }

            if qtype == 'mcq':
                snap_entry['choices'] = [
                    {
                        'key': str(c.get('key', '')).upper(),
                        'orig_key': str(c.get('orig_key') or c.get('key', '')).upper(),
                        'text': str(c.get('text', '')),
                    }
                    for c in (vq.get('choices') or [])
                ]
                snap_entry['correct'] = str(vq.get('correct') or vq.get('answer_display') or '').strip().upper()

            elif qtype == 'true_false':
                row_override = q_stmt_overrides.get(str(qid)) or {}
                live_stmts_by_k = {
                    str(s.get('key', '')).lower(): s for s in (live_payload.get('statements') or [])
                }
                built_stmts = []
                for s in (vq.get('statements') or []):
                    sk = str(s.get('key', '')).lower()
                    st_entry = {
                        'key': sk,
                        'text': str(s.get('text', '')),
                        'is_true': bool(s.get('is_true', False)),
                    }
                    st_pt_raw = row_override.get(sk)
                    if st_pt_raw is None or str(st_pt_raw).strip() == '':
                        st_pt_raw = s.get('points')
                    if st_pt_raw is None or str(st_pt_raw).strip() == '':
                        st_pt_raw = (live_stmts_by_k.get(sk) or {}).get('points')
                    if st_pt_raw is not None and str(st_pt_raw).strip() != '':
                        try:
                            d_pt = Decimal(str(st_pt_raw).strip().replace(',', '.'))
                            if d_pt >= Decimal('0'):
                                st_entry['points'] = str(_q2(d_pt))
                        except (InvalidOperation, ValueError):
                            pass
                    if (live_stmts_by_k.get(sk) or {}).get('level'):
                        st_entry['level'] = str(live_stmts_by_k[sk]['level']).strip()
                    built_stmts.append(st_entry)
                snap_entry['statements'] = built_stmts

            elif qtype == 'short_answer':
                acc = vq.get('accepted_answers')
                if acc is None:
                    acc = live_payload.get('accepted_answers') or []
                snap_entry['accepted_answers'] = [str(a) for a in acc]
                snap_entry['numeric_tolerance'] = vq.get('numeric_tolerance', live_payload.get('numeric_tolerance'))
                snap_entry['case_sensitive'] = bool(vq.get('case_sensitive', live_payload.get('case_sensitive', False)))

            elif qtype == 'essay':
                snap_entry['model_answer'] = str(vq.get('model_answer') or live_payload.get('model_answer') or '')
                snap_entry['grading_guide'] = str(vq.get('grading_guide') or live_payload.get('grading_guide') or '')
                snap_entry['allow_attachment'] = bool(vq.get('allow_attachment', live_payload.get('allow_attachment', True)))

            elif qtype in COMPOSITE_QUESTION_TYPES:
                live_comp = normalize_composite_payload(live_payload) if live_payload else {}
                live_subs_by_id = {str(x.get('id')): x for x in (live_comp.get('sub_questions') or [])}
                sub_snaps = []
                for s_idx, vsq in enumerate(vq.get('sub_questions') or [], start=1):
                    sq_id = str(vsq.get('id') or f'sq{s_idx}')
                    lsq = live_subs_by_id.get(sq_id) or {}
                    sqt = vsq.get('question_type') or lsq.get('question_type') or 'mcq'
                    sq_copy = {
                        'id': sq_id,
                        'display_sub_index': vsq.get('sub_index') or s_idx,
                        'question_type': sqt,
                        'stem': vsq.get('stem') if vsq.get('stem') is not None else lsq.get('stem', ''),
                        'points': str(vsq.get('points') or lsq.get('points') or '1.00'),
                        'explanation': vsq.get('explanation') or lsq.get('explanation', ''),
                    }
                    if sqt == 'mcq':
                        sq_copy['choices'] = [
                            {
                                'key': str(c.get('key', '')).upper(),
                                'orig_key': str(c.get('orig_key') or c.get('key', '')).upper(),
                                'text': str(c.get('text', '')),
                            }
                            for c in (vsq.get('choices') or lsq.get('choices') or [])
                        ]
                        sq_copy['correct'] = str(vsq.get('correct') or vsq.get('answer_display') or lsq.get('correct') or '').strip().upper()
                    elif sqt == 'true_false':
                        sq_copy['statements'] = list(vsq.get('statements') or lsq.get('statements') or [])
                    elif sqt == 'short_answer':
                        sq_copy['accepted_answers'] = list(vsq.get('accepted_answers') or lsq.get('accepted_answers') or [])
                        sq_copy['numeric_tolerance'] = vsq.get('numeric_tolerance', lsq.get('numeric_tolerance'))
                        sq_copy['case_sensitive'] = bool(vsq.get('case_sensitive', lsq.get('case_sensitive', False)))
                    elif sqt == 'essay':
                        sq_copy['model_answer'] = str(vsq.get('model_answer') or lsq.get('model_answer') or '')
                        sq_copy['grading_guide'] = str(vsq.get('grading_guide') or lsq.get('grading_guide') or '')
                        sq_copy['allow_attachment'] = bool(vsq.get('allow_attachment', lsq.get('allow_attachment', False)))
                    sub_snaps.append(sq_copy)
                snap_entry['passage_title'] = vq.get('passage_title') or live_comp.get('passage_title', '')
                snap_entry['shuffle_sub_questions'] = bool(vq.get('shuffle_sub_questions', live_comp.get('shuffle_sub_questions', False)))
                snap_entry['shuffle_sub_choices'] = bool(vq.get('shuffle_sub_choices', live_comp.get('shuffle_sub_choices', True)))
                snap_entry['sub_questions'] = sub_snaps

            questions_snap.append(snap_entry)

        sections_meta.append({
            'code': sec_code,
            'roman': roman,
            'title': sec_full_title,
            'subtitle': base_sub,
            'question_count': len(sec_qs),
            'start_index': sec_start,
            'end_index': global_idx,
            'points': str(_q2(sec_pts)),
        })

    return {
        'quiz_id': quiz.id,
        'quiz_title': quiz.title,
        'exam_code': str(variant.get('exam_code') or ''),
        'paper_batch_id': batch.id,
        'paper_batch_title': batch.title,
        'tf_scoring_mode': quiz.tf_scoring_mode,
        'tf_scoring_config': tf_cfg,
        'display_config': get_quiz_display_config(quiz),
        'review_policy': quiz.review_policy,
        'total_points': str(total_points),
        'sections': sections_meta,
        'questions': questions_snap,
    }


def _relabel_mcq_choices(raw_choices, orig_correct, do_shuffle=False, rng=None):
    """Shuffle MCQ choice contents if requested, while strictly fixing display labels A, B, C, D... top-to-bottom.

    Each relabeled choice preserves `orig_key` (server-side only, stripped by `sanitize_snapshot_for_client`)
    so `regrade_course_item_quiz` can accurately remap updated live answer keys to the student's display letter.
    """
    choices = [dict(c) for c in (raw_choices or [])]
    if do_shuffle and len(choices) > 1:
        (rng or random).shuffle(choices)
    orig_c = str(orig_correct or '').strip().upper()
    relabeled = []
    mapped_correct = orig_c
    for idx, c in enumerate(choices):
        orig_k = str(c.get('key', '')).strip().upper()
        new_k = chr(65 + idx) if idx < 26 else str(idx + 1)
        relabeled.append({
            'key': new_k,
            'orig_key': orig_k or new_k,
            'text': str(c.get('text', '')),
        })
        if orig_c and orig_k == orig_c:
            mapped_correct = new_k
    return relabeled, mapped_correct


def _map_live_correct_to_snapshot(choices_snap, live_correct):
    """Map a live Question's canonical correct letter (e.g. 'C') to the student's shuffled display letter ('A'..'D')."""
    live_c = str(live_correct or '').strip().upper()
    if not live_c:
        return ''
    for ch in (choices_snap or []):
        orig_k = str(ch.get('orig_key') or ch.get('key') or '').strip().upper()
        if orig_k == live_c:
            return str(ch.get('key') or live_c).strip().upper()
    return live_c


def build_quiz_attempt_snapshot(quiz, *, exam_code=None, paper_batch=None):
    """Capture an immutable server-side snapshot of quiz questions grouped by CT 2018 sections (I-IV).

    - If `paper_batch` is passed OR `quiz` is synced to a saved `PaperExamBatch` (`mode='paper_batch'`),
      online students randomly draw one of that batch's exact shuffled exam codes (100% identical to the
      printed Word/PDF variants) and the snapshot is tagged with `paper_batch_id` for unified analysis.
    - Otherwise, when `exam_code` is given OR `mode='fixed'`, uses deterministic PRNG seeded by `(quiz.id, exam_code)`.
    """
    ec_cfg = get_quiz_exam_code_config(quiz)
    target_batch = paper_batch
    if target_batch is None and ec_cfg['mode'] == 'paper_batch' and ec_cfg.get('paper_batch_id'):
        from lms.models import PaperExamBatch
        target_batch = PaperExamBatch.objects.filter(pk=ec_cfg['paper_batch_id'], quiz=quiz).first()

    if target_batch is not None and (target_batch.variants_snapshot or []):
        variants = list(target_batch.variants_snapshot)
        chosen_var = None
        if exam_code is not None and str(exam_code).strip():
            want = str(exam_code).strip().upper()
            for v in variants:
                if str(v.get('exam_code', '')).strip().upper() == want:
                    chosen_var = v
                    break
        if chosen_var is None:
            chosen_var = random.choice(variants)
        return _build_attempt_snapshot_from_paper_variant(quiz, target_batch, chosen_var)

    qq_list = list(
        quiz.quiz_questions.select_related('question', 'question__topic').order_by('order', 'id')
    )

    resolved_code = ''
    if exam_code is not None and str(exam_code).strip():
        resolved_code = str(exam_code).strip().upper()
        rng = random.Random(f'csoj_quiz:{quiz.id}:code:{resolved_code}')
    else:
        if ec_cfg['mode'] == 'fixed' and ec_cfg['codes']:
            resolved_code = random.choice(ec_cfg['codes'])
            rng = random.Random(f'csoj_quiz:{quiz.id}:code:{resolved_code}')
        else:
            rng = random.Random()

    grouped = {code: [] for code, _, _ in QUIZ_SECTION_SPECS}
    other_qqs = []
    for qq in qq_list:
        qt = qq.question.question_type
        if qt in grouped:
            grouped[qt].append(qq)
        else:
            other_qqs.append(qq)

    ordered_sections = []
    for code, sec_title, sec_subtitle in QUIZ_SECTION_SPECS:
        items = list(grouped[code])
        if not items:
            continue
        if quiz.shuffle_questions and len(items) > 1:
            rng.shuffle(items)
        ordered_sections.append((code, sec_title, sec_subtitle, items))
    if other_qqs:
        if quiz.shuffle_questions and len(other_qqs) > 1:
            rng.shuffle(other_qqs)
        ordered_sections.append(('other', 'Câu hỏi khác', '', other_qqs))

    tf_cfg = get_quiz_tf_scoring_config(quiz)
    q_stmt_overrides = tf_cfg.get('question_statement_points') or {}

    questions_snap = []
    sections_meta = []
    total_points = Decimal('0.00')
    global_idx = 0

    for sec_pos, (sec_code, sec_title, sec_subtitle, items) in enumerate(ordered_sections):
        roman = _ROMAN_NUMERALS[sec_pos] if sec_pos < len(_ROMAN_NUMERALS) else str(sec_pos + 1)
        sec_full_title = f'PHẦN {roman}. {sec_title}'
        sec_start = global_idx + 1
        sec_pts = Decimal('0.00')

        for local_idx, qq in enumerate(items, start=1):
            global_idx += 1
            q = qq.question
            payload = dict(q.payload or {})
            pts = _q2(qq.points)
            total_points += pts
            sec_pts += pts

            snap_entry = {
                'question_id': q.id,
                'display_index': global_idx,
                'section_code': sec_code,
                'section_roman': roman,
                'section_title': sec_full_title,
                'section_subtitle': sec_subtitle,
                'section_index': local_idx,
                'question_type': q.question_type,
                'cognitive_level': q.cognitive_level,
                'topic_name': q.topic.name if q.topic else '',
                'stem': q.stem,
                'points': str(pts),
                'explanation': q.explanation or '',
            }

            if q.question_type == 'mcq':
                relabeled, mapped_correct = _relabel_mcq_choices(
                    payload.get('choices') or [],
                    payload.get('correct', ''),
                    do_shuffle=bool(quiz.shuffle_choices),
                    rng=rng,
                )
                snap_entry['choices'] = relabeled
                snap_entry['correct'] = mapped_correct
            elif q.question_type == 'true_false':
                statements = list(payload.get('statements') or [])
                row_override = q_stmt_overrides.get(str(q.id)) or {}
                built_stmts = []
                for s in statements:
                    sk = str(s.get('key', '')).lower()
                    st_entry = {
                        'key': sk,
                        'text': str(s.get('text', '')),
                        'is_true': bool(s.get('is_true', False)),
                    }
                    # Priority: Matrix/Quiz row override > Question-level statement points
                    st_pt_raw = row_override.get(sk)
                    if st_pt_raw is None or str(st_pt_raw).strip() == '':
                        st_pt_raw = s.get('points')
                    if st_pt_raw is not None and str(st_pt_raw).strip() != '':
                        try:
                            d_pt = Decimal(str(st_pt_raw).strip().replace(',', '.'))
                            if d_pt >= Decimal('0'):
                                st_entry['points'] = str(_q2(d_pt))
                        except (InvalidOperation, ValueError):
                            pass
                    if s.get('level'):
                        st_entry['level'] = str(s.get('level')).strip()
                    built_stmts.append(st_entry)
                snap_entry['statements'] = built_stmts
            elif q.question_type == 'short_answer':
                snap_entry['accepted_answers'] = [str(a) for a in (payload.get('accepted_answers') or [])]
                snap_entry['numeric_tolerance'] = payload.get('numeric_tolerance')
                snap_entry['case_sensitive'] = bool(payload.get('case_sensitive', False))
            elif q.question_type == 'essay':
                snap_entry['model_answer'] = str(payload.get('model_answer', ''))
                snap_entry['grading_guide'] = str(payload.get('grading_guide', ''))
                snap_entry['allow_attachment'] = bool(payload.get('allow_attachment', True))
            elif q.question_type in COMPOSITE_QUESTION_TYPES:
                comp = normalize_composite_payload(payload)
                sub_list = list(comp['sub_questions'])
                # Respect per-question setting: keep exact order by default, or shuffle when configured!
                if comp['shuffle_sub_questions'] and len(sub_list) > 1:
                    rng.shuffle(sub_list)
                do_shuffle_choices = bool(comp['shuffle_sub_choices']) and bool(quiz.shuffle_choices)
                sub_snaps = []
                for s_idx, sq in enumerate(sub_list, start=1):
                    sq_copy = dict(sq)
                    sq_copy['display_sub_index'] = s_idx
                    if sq_copy['question_type'] == 'mcq':
                        relabeled_sub, mapped_sub_correct = _relabel_mcq_choices(
                            sq_copy.get('choices') or [],
                            sq_copy.get('correct', ''),
                            do_shuffle=do_shuffle_choices,
                            rng=rng,
                        )
                        sq_copy['choices'] = relabeled_sub
                        sq_copy['correct'] = mapped_sub_correct
                    sub_snaps.append(sq_copy)
                snap_entry['passage_title'] = comp['passage_title']
                snap_entry['shuffle_sub_questions'] = comp['shuffle_sub_questions']
                snap_entry['shuffle_sub_choices'] = comp['shuffle_sub_choices']
                snap_entry['sub_questions'] = sub_snaps

            questions_snap.append(snap_entry)

        sections_meta.append({
            'code': sec_code,
            'roman': roman,
            'title': sec_full_title,
            'subtitle': sec_subtitle,
            'question_count': len(items),
            'start_index': sec_start,
            'end_index': global_idx,
            'points': str(_q2(sec_pts)),
        })

    return {
        'quiz_id': quiz.id,
        'quiz_title': quiz.title,
        'exam_code': resolved_code,
        'tf_scoring_mode': quiz.tf_scoring_mode,
        'tf_scoring_config': tf_cfg,
        'display_config': get_quiz_display_config(quiz),
        'review_policy': quiz.review_policy,
        'total_points': str(total_points),
        'sections': sections_meta,
        'questions': questions_snap,
    }


def sanitize_snapshot_for_client(snapshot):
    """Return a student-safe copy of attempt_snapshot with ALL answer keys, orig_key, explanations & metadata stripped."""
    if not snapshot:
        return {'questions': [], 'sections': [], 'exam_code': '', 'total_points': '0.00'}
    safe_qs = []
    for q in snapshot.get('questions', []):
        item = {
            'question_id': q['question_id'],
            'display_index': q['display_index'],
            'section_code': q.get('section_code', ''),
            'section_roman': q.get('section_roman', ''),
            'section_title': q.get('section_title', ''),
            'section_subtitle': q.get('section_subtitle', ''),
            'section_index': q.get('section_index', q['display_index']),
            'question_type': q['question_type'],
            'stem': q['stem'],
            'points': q['points'],
        }
        if q['question_type'] == 'mcq':
            item['choices'] = [{'key': c['key'], 'text': c['text']} for c in q.get('choices', [])]
        elif q['question_type'] == 'true_false':
            item['statements'] = [{'key': s['key'], 'text': s['text']} for s in q.get('statements', [])]
        elif q['question_type'] == 'essay':
            item['allow_attachment'] = bool(q.get('allow_attachment', True))
        elif q['question_type'] in COMPOSITE_QUESTION_TYPES:
            item['passage_title'] = q.get('passage_title', '')
            safe_subs = []
            for sq in q.get('sub_questions', []):
                s_item = {
                    'id': sq['id'],
                    'display_sub_index': sq.get('display_sub_index', 1),
                    'question_type': sq['question_type'],
                    'stem': sq.get('stem', ''),
                    'points': sq.get('points', '1.00'),
                }
                if sq['question_type'] == 'mcq':
                    s_item['choices'] = [{'key': c['key'], 'text': c['text']} for c in sq.get('choices', [])]
                elif sq['question_type'] == 'true_false':
                    s_item['statements'] = [{'key': s['key'], 'text': s['text']} for s in sq.get('statements', [])]
                elif sq['question_type'] == 'essay':
                    s_item['allow_attachment'] = bool(sq.get('allow_attachment', False))
                safe_subs.append(s_item)
            item['sub_questions'] = safe_subs
        safe_qs.append(item)
    return {
        'quiz_id': snapshot.get('quiz_id'),
        'quiz_title': snapshot.get('quiz_title', ''),
        'exam_code': snapshot.get('exam_code', ''),
        'tf_scoring_mode': snapshot.get('tf_scoring_mode', 'progressive'),
        'display_config': snapshot.get('display_config') or {
            'mode': 'all', 'group_by': 'section', 'page_size': 5, 'allow_student_switch': True
        },
        'total_points': snapshot.get('total_points', '0.00'),
        'sections': snapshot.get('sections') or [],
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


def grade_true_false_question(q_snap, student_answer, tf_scoring_mode='progressive', tf_scoring_config=None):
    points = Decimal(str(q_snap.get('points', '1.00')))
    statements = q_snap.get('statements', [])
    ans_map = student_answer if isinstance(student_answer, dict) else {}
    tf_cfg = tf_scoring_config if isinstance(tf_scoring_config, dict) else {}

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

    if tf_scoring_mode == 'per_statement':
        default_stmt_pts = tf_cfg.get('statement_points') if isinstance(tf_cfg.get('statement_points'), dict) else {}
        weights = {}
        has_any_weight = False
        for st in statements:
            key = str(st['key']).lower()
            raw_w = st.get('points')
            if raw_w is None or str(raw_w).strip() == '':
                raw_w = default_stmt_pts.get(key)
            if raw_w is not None and str(raw_w).strip() != '':
                try:
                    dw = Decimal(str(raw_w).strip().replace(',', '.'))
                    if dw >= Decimal('0'):
                        weights[key] = dw
                        has_any_weight = True
                        continue
                except (InvalidOperation, ValueError):
                    pass
            weights[key] = None

        if has_any_weight:
            # Fill any unset statement with 0 if explicit weights exist on siblings
            resolved_w = {k: (w if w is not None else Decimal('0.00')) for k, w in weights.items()}
            total_w = sum(resolved_w.values(), Decimal('0.00'))
            if total_w > Decimal('0.00'):
                earned_sum = Decimal('0.00')
                for st in statements:
                    key = str(st['key']).lower()
                    w_k = resolved_w[key]
                    # Scale proportionally if total_w != question points, exact when equal
                    st_max = w_k if total_w == points else (points * (w_k / total_w))
                    st_earned = st_max if per_stmt[key]['is_correct'] else Decimal('0.00')
                    earned_sum += st_earned
                    per_stmt[key]['max_points'] = str(_q2(st_max))
                    per_stmt[key]['earned'] = str(_q2(st_earned))
                earned = _q2(min(points, max(Decimal('0.00'), earned_sum)))
            else:
                earned = Decimal('0.00')
        else:
            total_stmts = max(len(statements), 1)
            each = points / Decimal(total_stmts)
            for st in statements:
                key = str(st['key']).lower()
                per_stmt[key]['max_points'] = str(_q2(each))
                per_stmt[key]['earned'] = str(_q2(each if per_stmt[key]['is_correct'] else Decimal('0.00')))
            earned = _q2(points * (Decimal(correct_count) / Decimal(total_stmts)))
    elif tf_scoring_mode == 'custom_count':
        count_pcts = tf_cfg.get('count_pcts') if isinstance(tf_cfg.get('count_pcts'), dict) else {}
        if correct_count <= 0:
            ratio = Decimal('0.00')
        else:
            raw_pct = count_pcts.get(str(correct_count), count_pcts.get(correct_count))
            if raw_pct is not None and str(raw_pct).strip() != '':
                try:
                    pct_val = max(Decimal('0'), min(Decimal('100'), Decimal(str(raw_pct).strip().replace(',', '.'))))
                    ratio = pct_val / Decimal('100')
                except (InvalidOperation, ValueError):
                    ratio = PROGRESSIVE_TF_RATIOS.get(correct_count, Decimal('0.00'))
            else:
                ratio = PROGRESSIVE_TF_RATIOS.get(correct_count, Decimal('0.00'))
        earned = _q2(points * ratio)
    elif tf_scoring_mode == 'equal':
        total_stmts = max(len(statements), 1)
        ratio = Decimal(correct_count) / Decimal(total_stmts)
        earned = _q2(points * ratio)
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


def grade_composite_question(q_snap, student_answer, *, tf_scoring_mode='progressive', tf_scoring_config=None, existing_sub_bd=None):
    """Score a `reading_passage` or `cluster` question across all its sub_questions with exact scaling."""
    target_pts = Decimal(str(q_snap.get('points', '1.00')))
    sub_qs = q_snap.get('sub_questions') or []
    ans_map = student_answer if isinstance(student_answer, dict) else {}
    prev_subs = existing_sub_bd if isinstance(existing_sub_bd, dict) else {}

    raw_auto = Decimal('0.00')
    raw_manual = Decimal('0.00')
    raw_max = Decimal('0.00')
    needs_manual = False
    correct_count = 0
    sub_breakdown = {}

    for sq in sub_qs:
        sqid = str(sq['id'])
        sqt = sq['question_type']
        sq_pts = Decimal(str(sq.get('points', '1.00')))
        raw_max += sq_pts
        sq_ans = ans_map.get(sqid)

        if sqt == 'mcq':
            r = grade_mcq_question(sq, sq_ans)
            raw_auto += Decimal(r['earned'])
            if r.get('is_correct'):
                correct_count += 1
            sub_breakdown[sqid] = r
        elif sqt == 'true_false':
            r = grade_true_false_question(sq, sq_ans, tf_scoring_mode=tf_scoring_mode, tf_scoring_config=tf_scoring_config)
            raw_auto += Decimal(r['earned'])
            if r.get('is_correct'):
                correct_count += 1
            sub_breakdown[sqid] = r
        elif sqt == 'short_answer':
            r = grade_short_answer_question(sq, sq_ans)
            raw_auto += Decimal(r['earned'])
            if r.get('is_correct'):
                correct_count += 1
            sub_breakdown[sqid] = r
        elif sqt == 'essay':
            prev = prev_subs.get(sqid) or {}
            if prev.get('manually_graded'):
                em = _q2(Decimal(str(prev.get('earned', '0.00'))))
                raw_manual += em
                sub_breakdown[sqid] = {
                    'earned': str(em),
                    'max_points': str(_q2(sq_pts)),
                    'manually_graded': True,
                    'teacher_comment': prev.get('teacher_comment', ''),
                    'student_answer': str(sq_ans or ''),
                }
            else:
                needs_manual = True
                sub_breakdown[sqid] = {
                    'earned': '0.00',
                    'max_points': str(_q2(sq_pts)),
                    'manually_graded': False,
                    'teacher_comment': '',
                    'student_answer': str(sq_ans or ''),
                }

    if raw_max > 0:
        scale = target_pts / raw_max
        scaled_auto = _q2(raw_auto * scale)
        scaled_manual = _q2(raw_manual * scale)
    else:
        scaled_auto = Decimal('0.00')
        scaled_manual = Decimal('0.00')
    total_earned = _q2(min(target_pts, scaled_auto + scaled_manual))

    return {
        'earned': str(total_earned),
        'auto_earned': str(scaled_auto),
        'manual_earned': str(scaled_manual),
        'max_points': str(_q2(target_pts)),
        'correct_count': correct_count,
        'total_sub_questions': len(sub_qs),
        'is_correct': bool(sub_qs) and (correct_count == len(sub_qs)) and not needs_manual,
        'needs_manual': needs_manual,
        'sub_breakdown': sub_breakdown,
    }


@transaction.atomic
def grade_quiz_attempt(attempt, answers_dict, *, quiz=None, is_auto_expire=False):
    """Score a quiz attempt strictly from its immutable `attempt_snapshot` and sync GradeEntry."""
    from lms.models import Quiz

    snapshot = attempt.attempt_snapshot or {}
    questions = snapshot.get('questions', [])
    tf_mode = snapshot.get('tf_scoring_mode', 'progressive')
    tf_cfg = snapshot.get('tf_scoring_config') or {}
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
            res = grade_true_false_question(q_snap, ans, tf_scoring_mode=tf_mode, tf_scoring_config=tf_cfg)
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
        elif qtype in COMPOSITE_QUESTION_TYPES:
            prev_sub_bd = (existing_bd.get(qid) or {}).get('sub_breakdown')
            res = grade_composite_question(
                q_snap, ans, tf_scoring_mode=tf_mode, tf_scoring_config=tf_cfg, existing_sub_bd=prev_sub_bd
            )
            auto_score += Decimal(res['auto_earned'])
            manual_score += Decimal(res['manual_earned'])
            if res.get('needs_manual'):
                needs_manual = True
            breakdown[qid] = res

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
                    q_copy['correct'] = _map_live_correct_to_snapshot(
                        q_copy.get('choices') or [], lp.get('correct', '')
                    )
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
                elif live.question_type in COMPOSITE_QUESTION_TYPES:
                    live_norm = normalize_composite_payload(lp)
                    live_sub_map = {sq['id']: sq for sq in live_norm.get('sub_questions', [])}
                    updated_subs = []
                    for sq in q_copy.get('sub_questions', []):
                        sq_copy = dict(sq)
                        live_sq = live_sub_map.get(sq_copy.get('id'))
                        if live_sq:
                            sqt = sq_copy.get('question_type')
                            if sqt == 'mcq':
                                sq_copy['correct'] = _map_live_correct_to_snapshot(
                                    sq_copy.get('choices') or [], live_sq.get('correct', '')
                                )
                            elif sqt == 'true_false':
                                lmap = {str(s.get('key', '')).lower(): bool(s.get('is_true', False)) for s in (live_sq.get('statements') or [])}
                                sq_copy['statements'] = [
                                    {**s, 'is_true': lmap.get(str(s['key']).lower(), s.get('is_true', False))}
                                    for s in sq_copy.get('statements', [])
                                ]
                            elif sqt == 'short_answer':
                                sq_copy['accepted_answers'] = [str(a) for a in (live_sq.get('accepted_answers') or [])]
                                sq_copy['numeric_tolerance'] = live_sq.get('numeric_tolerance')
                                sq_copy['case_sensitive'] = bool(live_sq.get('case_sensitive', False))
                            sq_copy['explanation'] = live_sq.get('explanation', '')
                        updated_subs.append(sq_copy)
                    q_copy['sub_questions'] = updated_subs
                q_copy['explanation'] = live.explanation or ''
            updated_qs.append(q_copy)
        snap['questions'] = updated_qs
        att.attempt_snapshot = snap
        att.save(update_fields=['attempt_snapshot'])
        grade_quiz_attempt(att, att.answers or {})
        regraded += 1
    return regraded


REVIEW_POLICY_META = {
    'never': {
        'label': 'Khóa điểm & đáp án',
        'short': 'Khóa điểm & đáp án',
        'badge_class': 'lms-badge-warning',
        'btn_class': 'lms-btn-warning',
        'icon': 'fa-lock',
    },
    'score_only': {
        'label': 'Chỉ công bố điểm (ẩn đáp án)',
        'short': 'Chỉ xem điểm',
        'badge_class': 'lms-badge-info',
        'btn_class': 'lms-btn-info',
        'icon': 'fa-eye',
    },
    'after_due': {
        'label': 'Điểm ngay · Đáp án sau hạn nộp',
        'short': 'Đáp án sau hạn',
        'badge_class': 'lms-badge-primary',
        'btn_class': 'lms-btn-outline-primary',
        'icon': 'fa-clock-o',
    },
    'after_submit': {
        'label': 'Công bố cả điểm & đáp án',
        'short': 'Điểm & Đáp án',
        'badge_class': 'lms-badge-success',
        'btn_class': 'lms-btn-success',
        'icon': 'fa-unlock',
    },
}


def evaluate_review_visibility(course_item, quiz, *, is_staff=False):
    """Determine what a student can see after submission using CourseItem override > Quiz default.

    Priority:
      1. `is_staff=True` -> always full access.
      2. `CourseItem.config['scores_published'] == False` -> locked ('never', source='item').
      3. `CourseItem.config['review_policy']` (if set: 'never'|'score_only'|'after_due'|'after_submit')
         -> classroom-scoped override (never requires editing root Quiz!).
      4. Fallback to `Quiz.review_policy` (source='quiz') or `'after_submit'`.
    """
    if is_staff:
        return {'show_score': True, 'show_answers': True, 'policy': 'after_submit', 'source': 'staff'}
    if course_item is not None and not course_item.scores_published:
        return {'show_score': False, 'show_answers': False, 'locked_by_teacher': True, 'policy': 'never', 'source': 'item'}

    item_cfg = (course_item.config or {}) if course_item is not None else {}
    item_policy = (item_cfg.get('review_policy') or '').strip()
    if item_policy in ('never', 'score_only', 'after_due', 'after_submit'):
        policy = item_policy
        source = 'item'
    else:
        policy = quiz.review_policy if quiz else 'after_submit'
        source = 'quiz' if quiz else 'default'

    if policy == 'never':
        return {'show_score': False, 'show_answers': False, 'policy': 'never', 'source': source}
    if policy == 'score_only':
        return {'show_score': True, 'show_answers': False, 'policy': 'score_only', 'source': source}
    if policy == 'after_due':
        due_passed = bool(course_item and course_item.due_at and timezone.now() >= course_item.due_at)
        return {'show_score': True, 'show_answers': due_passed, 'policy': 'after_due', 'source': source}
    return {'show_score': True, 'show_answers': True, 'policy': 'after_submit', 'source': source}


def evaluate_open_share_review_visibility(share, quiz=None, *, is_staff=False):
    """Determine what a student/guest can see on an Open QR receipt using OpenAccessShare override > Quiz default."""
    if is_staff:
        return {'show_score': True, 'show_answers': True, 'policy': 'after_submit', 'source': 'staff'}
    if not share.show_result_after_submit or share.review_policy == 'never':
        return {'show_score': False, 'show_answers': False, 'locked_by_teacher': True, 'policy': 'never', 'source': 'share'}

    share_policy = (share.review_policy or '').strip()
    if share_policy in ('score_only', 'after_due', 'after_submit'):
        policy = share_policy
        source = 'share'
    else:
        q = quiz if quiz is not None else share.effective_quiz
        policy = q.review_policy if q else 'after_submit'
        source = 'quiz' if q else 'default'

    if policy == 'never':
        return {'show_score': False, 'show_answers': False, 'policy': 'never', 'source': source}
    if policy == 'score_only':
        return {'show_score': True, 'show_answers': False, 'policy': 'score_only', 'source': source}
    if policy == 'after_due':
        close_passed = bool(share.close_at and timezone.now() >= share.close_at)
        return {'show_score': True, 'show_answers': close_passed, 'policy': 'after_due', 'source': source}
    return {'show_score': True, 'show_answers': True, 'policy': 'after_submit', 'source': source}


@transaction.atomic
def generate_quiz_from_matrix(quiz, matrix_rows, visible_questions_qs, *, tf_scoring_mode=None, tf_scoring_config=None):
    """Populate `quiz` by drawing random non-duplicate questions matching CT 2018 matrix rows.

    Each row in `matrix_rows`:
        {
            'topic_id': int|None, 'cognitive_level': 'NB'|'TH'|'VD'|'', 'question_type': str|'',
            'count': int, 'points': Decimal,
            'statement_points': {'a': '0.20', 'b': '0.20', 'c': '0.30', 'd': '0.30'}  # optional for true_false
        }
    Returns:
        dict: {'added': int, 'shortfalls': list[str]}
    """
    used_ids = set(quiz.quiz_questions.values_list('question_id', flat=True))
    next_order = quiz.quiz_questions.count()
    added = 0
    shortfalls = []

    mc = dict(quiz.matrix_config or {})
    tf_cfg = dict(mc.get('tf_scoring_config') or {})
    if isinstance(tf_scoring_config, dict):
        if tf_scoring_config.get('count_pcts'):
            tf_cfg['count_pcts'] = dict(tf_scoring_config['count_pcts'])
        if tf_scoring_config.get('statement_points'):
            tf_cfg['statement_points'] = dict(tf_scoring_config['statement_points'])
    q_stmt_map = dict(tf_cfg.get('question_statement_points') or {})

    for row in matrix_rows:
        count = int(row.get('count') or 0)
        if count <= 0:
            continue
        row_stmt_pts = parse_statement_points_map(row.get('statement_points') or {})
        if row_stmt_pts and (row.get('question_type') == 'true_false'):
            row_sum = sum((Decimal(v) for v in row_stmt_pts.values()), Decimal('0.00'))
            pts = _q2(row_sum if row_sum > Decimal('0.00') else Decimal(str(row.get('points') or '1.00')))
        else:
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
            if q.question_type == 'true_false' and row_stmt_pts:
                q_stmt_map[str(q.id)] = row_stmt_pts
            used_ids.add(q.id)
            next_order += 1
            added += 1

    if q_stmt_map:
        tf_cfg['question_statement_points'] = q_stmt_map
    if tf_cfg:
        mc['tf_scoring_config'] = tf_cfg
    mc['rows'] = matrix_rows
    quiz.matrix_config = mc
    update_fields = ['matrix_config', 'updated_at']
    if tf_scoring_mode in ('progressive', 'equal', 'custom_count', 'per_statement'):
        quiz.tf_scoring_mode = tf_scoring_mode
        update_fields.append('tf_scoring_mode')
    quiz.save(update_fields=update_fields)
    return {'added': added, 'shortfalls': shortfalls}
