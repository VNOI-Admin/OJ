"""English Speaking & Multi-Part Listening helpers: JSON/text parsing, auto-grading, sanitization & Range audio streaming."""

from decimal import Decimal, ROUND_HALF_UP
import json
import mimetypes
import os
import re

from django.core import signing
from django.http import FileResponse, HttpResponse

LISTENING_SCHEMA_VERSION = 'csoj_listening_v1'
VALID_LISTENING_QTYPES = {'mcq', 'tf', 'tfng', 'fill_blank', 'short_answer'}
_LISTENING_LEASE_SALT = 'lms-listening-lease'


def sign_listening_lease(*, scope, record_id, part_id, play_no):
    """Issue a short-lived signed playback lease token bound to (scope, record_id, part_id, play_no)."""
    signer = signing.TimestampSigner(salt=_LISTENING_LEASE_SALT)
    return signer.sign(f'{scope}:{int(record_id)}:{part_id}:{int(play_no)}')


def verify_listening_lease(token, *, scope, record_id, part_id, max_age=1800):
    """Verify a signed playback lease token matches the caller's attempt/submission & part."""
    if not token or not isinstance(token, str):
        return False
    signer = signing.TimestampSigner(salt=_LISTENING_LEASE_SALT)
    try:
        raw = signer.unsign(token.strip(), max_age=max_age)
    except (signing.BadSignature, signing.SignatureExpired):
        return False
    parts = raw.split(':', 3)
    if len(parts) != 4:
        return False
    t_scope, t_id, t_part, _t_play = parts
    return t_scope == str(scope) and t_id == str(int(record_id)) and t_part == str(part_id)


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _strip_json_fences(raw_text):
    text = (raw_text or '').lstrip('\ufeff').strip()
    if not text:
        return ''
    m_open = re.match(r'^```(?:json)?\s*\r?\n', text, re.IGNORECASE)
    if m_open:
        inner = text[m_open.end():]
        last_fence = inner.rfind('```')
        if last_fence != -1:
            inner = inner[:last_fence]
        text = inner.strip()
    elif not text.startswith(('{', '[')):
        first_brace = text.find('{')
        first_bracket = text.find('[')
        starts = [p for p in (first_brace, first_bracket) if p != -1]
        if starts:
            start = min(starts)
            end = text.rfind('}' if text[start] == '{' else ']')
            if end > start:
                text = text[start:end + 1].strip()
    text = re.sub(r',\s*([}\]])', r'\1', text)
    return text


def parse_speaking_prompts(raw_text):
    """Parse Speaking prompt pool from either JSON (`{"prompts": [...]}` / `[...]`) or `---`-separated text blocks.

    Each prompt gets a clean unique exam `code` (e.g. 'DE01', 'DE02' or teacher-supplied '[DE01] Title' / JSON `code`)
    so `choose_code` mode lets students pick a specific exam code before revealing the topic.
    """
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        return []

    def _clean_code(raw_code, idx, used_codes):
        c = re.sub(r'[^A-Za-z0-9_-]', '', str(raw_code or '').strip()).upper()
        base = c[:24] if c else f'DE{idx:02d}'
        cand = base
        suffix = 2
        while cand in used_codes:
            cand = f'{base[:20]}_{suffix}'
            suffix += 1
        used_codes.add(cand)
        return cand

    # 1. Try JSON first
    if cleaned.startswith('{') or cleaned.startswith('['):
        try:
            data = json.loads(cleaned)
            raw_list = data.get('prompts', []) if isinstance(data, dict) else data
            if isinstance(raw_list, list):
                out = []
                used_codes = set()
                for idx, item in enumerate(raw_list, start=1):
                    if isinstance(item, str) and item.strip():
                        code = _clean_code('', idx, used_codes)
                        out.append({
                            'id': f'p{idx}',
                            'code': code,
                            'title': f'Phiếu số {idx}',
                            'body': item.strip(),
                            'cue_points': [],
                            'sample_vocab': [],
                        })
                    elif isinstance(item, dict):
                        body = str(item.get('body') or item.get('prompt') or item.get('description') or '').strip()
                        title = str(item.get('title') or f'Phiếu số {idx}').strip()
                        if not body and not title:
                            continue
                        code = _clean_code(item.get('code'), idx, used_codes)
                        cues = [str(c).strip() for c in (item.get('cue_points') or item.get('cues') or []) if str(c).strip()]
                        vocab = [str(v).strip() for v in (item.get('sample_vocab') or item.get('vocab') or []) if str(v).strip()]
                        out.append({
                            'id': str(item.get('id') or f'p{idx}'),
                            'code': code,
                            'title': title,
                            'body': body or title,
                            'cue_points': cues[:10],
                            'sample_vocab': vocab[:15],
                        })
                if out:
                    return out
        except Exception:
            pass

    # 2. Fallback: human-friendly `---`-separated prompt blocks (optional `[DE01] Title` on line 1, `- ...` = cue points)
    blocks = [b.strip() for b in re.split(r'\n\s*---+\s*\n', raw_text.strip()) if b.strip()]
    prompts = []
    used_codes = set()
    for idx, blk in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        first = lines[0]
        m_code = re.match(r'^\[([A-Za-z0-9_-]{1,24})\]\s*(.*)$', first)
        if m_code:
            code = _clean_code(m_code.group(1), idx, used_codes)
            title = m_code.group(2).strip() or f'Đề {code}'
        else:
            code = _clean_code('', idx, used_codes)
            title = first
        body_lines = []
        cues = []
        for ln in lines[1:]:
            if ln.startswith(('-', '*', '•')):
                cues.append(ln.lstrip('-*• ').strip())
            else:
                body_lines.append(ln)
        body = '\n'.join(body_lines).strip()
        if not body and not cues:
            body = title
            title = f'Phiếu số {idx}'
        prompts.append({
            'id': f'p{idx}',
            'code': code,
            'title': title,
            'body': body or title,
            'cue_points': cues,
            'sample_vocab': [],
        })
    return prompts


def normalize_listening_parts(raw_json_or_list, *, default_max_plays=2, default_allow_seek=False):
    """Parse and normalize multi-part Listening test JSON (`csoj_listening_v1` or raw list of parts)."""
    if isinstance(raw_json_or_list, str):
        cleaned = _strip_json_fences(raw_json_or_list)
        if not cleaned:
            return []
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValueError(f'JSON cấu trúc đề nghe không hợp lệ: {exc}')
    else:
        data = raw_json_or_list

    raw_parts = data.get('parts', []) if isinstance(data, dict) else data
    if not isinstance(raw_parts, list):
        raise ValueError('Dữ liệu đề nghe phải chứa danh sách "parts".')

    parts = []
    q_counter = 0
    for pidx, rp in enumerate(raw_parts, start=1):
        if not isinstance(rp, dict):
            continue
        part_id = str(rp.get('id') or f'part{pidx}').strip()
        part_id = re.sub(r'[^a-zA-Z0-9_-]', '', part_id) or f'part{pidx}'
        title = str(rp.get('title') or f'Part {pidx}').strip()
        instructions = str(rp.get('instructions') or '').strip()
        transcript = str(rp.get('transcript') or '').strip()
        try:
            max_plays = max(0, int(rp.get('max_plays', default_max_plays)))
        except (TypeError, ValueError):
            max_plays = int(default_max_plays or 0)
        allow_seek = bool(rp.get('allow_seek', default_allow_seek))

        questions = []
        for rq in (rp.get('questions') or []):
            if not isinstance(rq, dict):
                continue
            q_counter += 1
            qid = str(rq.get('id') or f'q{q_counter}').strip()
            qtype = str(rq.get('type') or 'mcq').strip().lower()
            if qtype not in VALID_LISTENING_QTYPES:
                qtype = 'mcq'
            prompt = str(rq.get('prompt') or rq.get('stem') or '').strip()
            if not prompt:
                continue
            try:
                pts = float(rq.get('points', 1.0))
                if pts <= 0:
                    pts = 1.0
            except (TypeError, ValueError):
                pts = 1.0

            choices = []
            if qtype == 'mcq':
                raw_ch = rq.get('choices') or []
                for cidx, ch in enumerate(raw_ch):
                    if isinstance(ch, dict):
                        ck = str(ch.get('key') or chr(65 + cidx)).strip().upper()
                        ct = str(ch.get('text') or '').strip()
                        if ct:
                            choices.append({'key': ck, 'text': ct})
                    elif isinstance(ch, str) and ch.strip():
                        choices.append({'key': chr(65 + cidx), 'text': ch.strip()})
                answer = str(rq.get('answer') or rq.get('correct') or '').strip().upper()
                accepted = [answer] if answer else []
            elif qtype == 'tf':
                choices = [{'key': 'True', 'text': 'True'}, {'key': 'False', 'text': 'False'}]
                raw_ans = str(rq.get('answer') or rq.get('correct') or '').strip().lower()
                answer = 'True' if raw_ans in ('true', 't', '1', 'yes') else 'False'
                accepted = [answer]
            elif qtype == 'tfng':
                choices = [
                    {'key': 'True', 'text': 'True'},
                    {'key': 'False', 'text': 'False'},
                    {'key': 'Not Given', 'text': 'Not Given'},
                ]
                raw_ans = str(rq.get('answer') or rq.get('correct') or '').strip().lower()
                if raw_ans in ('true', 't'):
                    answer = 'True'
                elif raw_ans in ('false', 'f'):
                    answer = 'False'
                else:
                    answer = 'Not Given'
                accepted = [answer]
            else:
                # fill_blank / short_answer
                raw_acc = rq.get('accepted_answers')
                if isinstance(raw_acc, list):
                    accepted = [str(x).strip() for x in raw_acc if str(x).strip()]
                elif isinstance(raw_acc, str) and raw_acc.strip():
                    accepted = [x.strip() for x in raw_acc.split('|') if x.strip()]
                else:
                    single = str(rq.get('answer') or rq.get('correct') or '').strip()
                    accepted = [x.strip() for x in single.split('|') if x.strip()] if single else []
                answer = accepted[0] if accepted else ''

            questions.append({
                'id': qid,
                'number': q_counter,
                'type': qtype,
                'prompt': prompt,
                'choices': choices,
                'answer': answer,
                'accepted_answers': accepted,
                'points': pts,
                'explanation': str(rq.get('explanation') or '').strip(),
            })

        parts.append({
            'id': part_id,
            'title': title,
            'instructions': instructions,
            'audio_path': str(rp.get('audio_path') or '').strip(),
            'audio_filename': str(rp.get('audio_filename') or '').strip(),
            'max_plays': max_plays,
            'allow_seek': allow_seek,
            'transcript': transcript,
            'questions': questions,
        })
    return parts


def enrich_speaking_prompt_html(prompt):
    """Attach server-sanitized Markdown+LaTeX HTML fields (`body_html`, `cue_points_html`) to a Speaking prompt dict."""
    if not isinstance(prompt, dict):
        return prompt
    from lms.services.markdown_render import render_lms_markdown

    out = dict(prompt)
    out['body_html'] = str(render_lms_markdown(out.get('body', ''), inline=False))
    out['cue_points_html'] = [str(render_lms_markdown(c, inline=True)) for c in (out.get('cue_points') or [])]
    return out


def sanitize_listening_parts_for_student(parts, *, audio_url_builder):
    """Strip ALL answers, accepted_answers, explanations & transcripts before sending Listening test to student."""
    from lms.services.markdown_render import render_lms_markdown

    safe_parts = []
    for p in (parts or []):
        safe_qs = []
        for q in (p.get('questions') or []):
            safe_choices = []
            for ch in (q.get('choices') or []):
                c_obj = dict(ch)
                c_obj['text_html'] = str(render_lms_markdown(c_obj.get('text', ''), inline=True))
                safe_choices.append(c_obj)
            safe_qs.append({
                'id': q['id'],
                'number': q.get('number'),
                'type': q['type'],
                'prompt': q['prompt'],
                'prompt_html': str(render_lms_markdown(q['prompt'], inline=False)),
                'choices': safe_choices,
                'points': q.get('points', 1.0),
            })
        safe_parts.append({
            'id': p['id'],
            'title': p['title'],
            'instructions': p.get('instructions', ''),
            'instructions_html': str(render_lms_markdown(p.get('instructions', ''), inline=False)),
            'has_audio': bool(p.get('audio_path')),
            'audio_url': audio_url_builder(p['id']) if p.get('audio_path') else '',
            'max_plays': int(p.get('max_plays', 2)),
            'allow_seek': bool(p.get('allow_seek', False)),
            'questions': safe_qs,
        })
    return safe_parts


def _norm_answer_text(val):
    s = str(val or '').strip().lower()
    s = re.sub(r'[\s]+', ' ', s)
    s = s.strip(' .,!?;:\'"')
    return s


def grade_listening_submission(parts, submitted_answers, *, target_max_score=Decimal('10.00')):
    """Auto-grade all parts of an English Listening test and scale cleanly to `target_max_score`."""
    from lms.services.markdown_render import render_lms_markdown

    submitted = submitted_answers or {}
    raw_earned = Decimal('0.00')
    raw_max = Decimal('0.00')
    total_q = 0
    correct_q = 0
    items_detail = []

    for p in (parts or []):
        for q in (p.get('questions') or []):
            total_q += 1
            qpts = Decimal(str(q.get('points', 1.0)))
            raw_max += qpts
            stu_raw = submitted.get(q['id'], '')
            stu_norm = _norm_answer_text(stu_raw)
            qtype = q['type']

            if qtype in ('mcq', 'tf', 'tfng'):
                expected = _norm_answer_text(q.get('answer', ''))
                is_ok = bool(expected and stu_norm == expected)
                display_correct = q.get('answer', '')
            else:
                acc_list = q.get('accepted_answers') or ([q['answer']] if q.get('answer') else [])
                acc_norms = {_norm_answer_text(a) for a in acc_list if _norm_answer_text(a)}
                is_ok = bool(stu_norm and stu_norm in acc_norms)
                display_correct = ' / '.join(acc_list)

            q_earned = qpts if is_ok else Decimal('0.00')
            if is_ok:
                correct_q += 1
                raw_earned += q_earned

            items_detail.append({
                'part_id': p['id'],
                'part_title': p['title'],
                'id': q['id'],
                'number': q.get('number', total_q),
                'type': qtype,
                'prompt': q['prompt'],
                'prompt_html': str(render_lms_markdown(q['prompt'], inline=True)),
                'student_answer': str(stu_raw or '').strip(),
                'correct_answer': display_correct,
                'is_correct': is_ok,
                'score': float(q_earned),
                'max_score': float(qpts),
                'explanation': q.get('explanation', ''),
                'explanation_html': str(render_lms_markdown(q.get('explanation', ''), inline=False)),
            })

    target_max = Decimal(str(target_max_score or '10.00'))
    if raw_max > 0:
        scaled_score = _q2((raw_earned / raw_max) * target_max)
    else:
        scaled_score = Decimal('0.00')

    return {
        'score': scaled_score,
        'max_score': _q2(target_max),
        'raw_earned': float(raw_earned),
        'raw_max': float(raw_max),
        'total_questions': total_q,
        'correct_count': correct_q,
        'accuracy_pct': round((correct_q / total_q) * 100) if total_q else 0,
        'items': items_detail,
    }


def stream_private_audio_response(request, abs_path, *, mime_override=''):
    """Stream an audio file inline with HTTP Range support & strict anti-download headers.

    When `LMS_USE_X_ACCEL_REDIRECT` is enabled, delegates byte-range streaming directly to Nginx
    while keeping 100% of Django RBAC, active-attempt, lease-token, and anti-cache headers intact.
    """
    from django.conf import settings as dj_settings
    from lms.services.storage import build_private_file_response

    ctype = mime_override or (mimetypes.guess_type(abs_path)[0] or 'audio/mpeg')
    if getattr(dj_settings, 'LMS_USE_X_ACCEL_REDIRECT', False):
        resp = build_private_file_response(abs_path, content_type=ctype, inline=True)
        resp['Accept-Ranges'] = 'bytes'
        resp['X-Content-Type-Options'] = 'nosniff'
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
        resp['Pragma'] = 'no-cache'
        return resp

    file_size = os.path.getsize(abs_path)
    range_header = request.META.get('HTTP_RANGE', '').strip()

    if range_header.startswith('bytes='):
        m = re.match(r'bytes=(\d*)-(\d*)', range_header)
        if m:
            start_s, end_s = m.group(1), m.group(2)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else file_size - 1
            start = max(0, min(start, file_size - 1))
            end = max(start, min(end, file_size - 1))
            length = end - start + 1
            with open(abs_path, 'rb') as fh:
                fh.seek(start)
                data = fh.read(length)
            resp = HttpResponse(data, status=206, content_type=ctype)
            resp['Content-Range'] = f'bytes {start}-{end}/{file_size}'
            resp['Content-Length'] = str(length)
        else:
            resp = FileResponse(open(abs_path, 'rb'), content_type=ctype)
            resp['Content-Length'] = str(file_size)
    else:
        resp = FileResponse(open(abs_path, 'rb'), content_type=ctype)
        resp['Content-Length'] = str(file_size)

    resp['Accept-Ranges'] = 'bytes'
    resp['Content-Disposition'] = 'inline'
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
    resp['Pragma'] = 'no-cache'
    return resp
