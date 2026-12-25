"""Open Access Learning service: offline SVG/PNG QR, class normalization, grading, filtering & Excel export."""

from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import io
import re

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from PIL import Image, ImageDraw, ImageFont
import qrcode
from qrcode.image.svg import SvgPathImage

from lms.services.anti_cheat import (
    COUNTED_VIOLATION_EVENTS,
    resolve_open_share_policy,
    sanitize_event_type,
)
from lms.models.quiz import COMPOSITE_QUESTION_TYPES
from lms.services.scoring import (
    grade_composite_question,
    grade_mcq_question,
    grade_short_answer_question,
    grade_true_false_question,
)
from lms.templatetags.lms_tags import format_vn_datetime


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def normalize_class_name(raw):
    """Normalize student-typed class names like 'lớp 10 a 1', '10a1' -> '10A1' to prevent filter fragmentation."""
    s = (raw or '').strip()
    if not s:
        return ''
    s = re.sub(r'^(?:lớp|lop|class)\s*[:.-]?\s*', '', s, flags=re.IGNORECASE).strip()
    # Collapse spaces in compact school class codes like "10 a 1" or "11 tin 1"
    compact = re.sub(r'\s+', ' ', s).upper()
    if re.fullmatch(r'\d{1,2}\s*[A-Z]\s*\d{1,2}', compact):
        compact = re.sub(r'\s+', '', compact)
    return compact[:64]


def detect_device_type(user_agent):
    ua = (user_agent or '').lower()
    if any(k in ua for k in ('ipad', 'tablet', 'playbook', 'silk')):
        return 'tablet'
    if any(k in ua for k in ('iphone', 'android', 'mobile', 'windows phone', 'ipod')):
        return 'mobile'
    return 'desktop'


def hash_client_ip(request):
    ip = (
        request.META.get('HTTP_CF_CONNECTING_IP')
        or (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
        or request.META.get('REMOTE_ADDR')
        or ''
    )
    salt = (getattr(settings, 'SECRET_KEY', 'csoj') or 'csoj')[:16]
    return hashlib.sha256(f'{salt}:{ip}'.encode('utf-8')).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Offline QR Code Generation (SVG vector for Projector + PNG Card for Slides/Print)
# ---------------------------------------------------------------------------

def generate_qr_svg(url):
    """Return a clean inline SVG string for `url` (100% offline, sharp at any projector resolution)."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(image_factory=SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    svg_text = buf.getvalue().decode('utf-8', errors='replace')
    # Ensure responsive scaling inside containers
    svg_text = svg_text.replace('<svg ', '<svg style="width:100%; height:100%; display:block;" ', 1)
    return svg_text


def generate_qr_card_png(url, title, access_code):
    """Generate a high-contrast downloadable PNG card with QR + Title + Access Code + short URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color='#0f172a', back_color='#ffffff').convert('RGB')
    qr_size = 460
    qr_img = qr_img.resize((qr_size, qr_size), Image.Resampling.NEAREST)

    card_w = 600
    card_h = 700
    card = Image.new('RGB', (card_w, card_h), '#ffffff')
    draw = ImageDraw.Draw(card)

    # Outer accent border & top header strip
    draw.rectangle([0, 0, card_w - 1, 78], fill='#1e3a8a')
    draw.rectangle([0, 0, card_w - 1, card_h - 1], outline='#cbd5e1', width=4)

    def _load_font(size):
        for fpath in (
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
            '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
        ):
            try:
                return ImageFont.truetype(fpath, size)
            except Exception:
                continue
        return ImageFont.load_default()

    font_hdr = _load_font(22)
    font_code = _load_font(38)
    font_sub = _load_font(16)

    clean_title = (title or 'CSOJ LMS - Hoc lieu mo')[:44]
    draw.text((card_w // 2, 39), clean_title, fill='#ffffff', font=font_hdr, anchor='mm')

    # Paste QR centered
    card.paste(qr_img, ((card_w - qr_size) // 2, 98))

    # Big access code pill
    draw.rounded_rectangle([120, 574, card_w - 120, 636], radius=12, fill='#eff6ff', outline='#2563eb', width=3)
    draw.text((card_w // 2, 605), f'MA: {access_code}', fill='#1d4ed8', font=font_code, anchor='mm')

    # Short URL footer
    short_url = url.replace('https://', '').replace('http://', '')[:58]
    draw.text((card_w // 2, 668), short_url, fill='#475569', font=font_sub, anchor='mm')

    out = io.BytesIO()
    card.save(out, format='PNG')
    return out.getvalue()


# ---------------------------------------------------------------------------
# Grading & Anti-Cheat for Open Submissions
# ---------------------------------------------------------------------------

def submit_open_html_score(sub, *, raw_score, raw_max_score, answers=None, detail=None, grace_seconds=15):
    """Server-side validation & rich telemetry capture for an Open HTML+JS submission."""
    if sub.status == 'locked':
        return False, 'Bài làm đã bị khóa do vi phạm quy chế.'
    if sub.status in ('submitted', 'graded', 'expired'):
        return False, 'Lượt làm bài này đã kết thúc trước đó.'
    if sub.is_expired_server_side(grace_seconds=grace_seconds):
        sub.status = 'expired'
        sub.submitted_at = sub.expires_at
        sub.save(update_fields=['status', 'submitted_at', 'updated_at'])
        return False, 'Đã quá thời gian làm bài theo đồng hồ máy chủ.'

    try:
        score_dec = Decimal(str(raw_score))
        max_dec = Decimal(str(raw_max_score))
    except Exception:
        return False, 'Điểm số không hợp lệ.'

    if max_dec <= 0 or score_dec < 0 or score_dec > max_dec:
        return False, f'Điểm không hợp lệ (phải nằm trong [0, {max_dec}]).'

    now = timezone.now()
    elapsed = max(0, int((now - sub.started_at).total_seconds()))
    suspicious = bool(elapsed < 3 and score_dec > 0)

    # Normalize to share.max_score if iframe reported a different scale
    target_max = sub.share.max_score or Decimal('10.00')
    ratio = min(Decimal('1'), max(Decimal('0'), score_dec / max_dec))
    norm_score = _q2(ratio * target_max)

    norm_detail = dict(detail) if isinstance(detail, dict) else {'detail': detail}
    items_list = norm_detail.get('items')
    if isinstance(items_list, list) and items_list:
        if 'total_questions' not in norm_detail:
            norm_detail['total_questions'] = len(items_list)
        if 'correct_count' not in norm_detail:
            norm_detail['correct_count'] = sum(1 for it in items_list if isinstance(it, dict) and it.get('is_correct'))
        if 'wrong_count' not in norm_detail:
            norm_detail['wrong_count'] = norm_detail['total_questions'] - norm_detail['correct_count']
        if 'accuracy_pct' not in norm_detail and norm_detail['total_questions'] > 0:
            norm_detail['accuracy_pct'] = round((norm_detail['correct_count'] / norm_detail['total_questions']) * 100, 1)
    norm_detail['raw_score'] = str(_q2(score_dec))
    norm_detail['raw_max_score'] = str(_q2(max_dec))
    norm_detail['server_elapsed_seconds'] = elapsed
    norm_detail['violation_count'] = sub.violation_count

    sub.score = norm_score
    sub.max_score = _q2(target_max)
    sub.progress_pct = _q2(ratio * Decimal('100'))
    sub.answers = answers if isinstance(answers, dict) else {'raw': answers}
    sub.result_detail = norm_detail
    sub.elapsed_seconds = elapsed
    sub.submitted_at = now
    sub.status = 'graded'
    if suspicious:
        sub.cheat_flag = True
        evts = list(sub.anti_cheat_events or [])
        evts.append({
            'time': format_vn_datetime(now, '%H:%M:%S'),
            'event_type': 'suspicious_speed',
            'detail': f'Nộp đạt {norm_score}/{target_max} chỉ sau {elapsed} giây.',
        })
        sub.anti_cheat_events = evts
    sub.save()
    return True, 'Đã ghi nhận kết quả làm bài.'


def grade_open_quiz_submission(sub, answers_dict, *, is_auto_expire=False):
    """Grade an Open Access CT 2018 Quiz submission using the canonical scoring rules."""
    snapshot = sub.attempt_snapshot or {}
    questions = snapshot.get('questions') or []
    tf_mode = snapshot.get('tf_scoring_mode', 'progressive')
    tf_cfg = snapshot.get('tf_scoring_config') or {}

    auto_score = Decimal('0.00')
    max_total = Decimal('0.00')
    has_essay = False
    breakdown = {}
    items_summary = []

    for q in questions:
        qid = str(q['question_id'])
        qtype = q['question_type']
        pts = _q2(q.get('points', '1.00'))
        max_total += pts
        ans = (answers_dict or {}).get(qid)

        if qtype == 'mcq':
            det = grade_mcq_question(q, ans)
            earned = Decimal(str(det.get('earned', '0.00')))
            auto_score += earned
            breakdown[qid] = det
            items_summary.append({
                'id': qid,
                'label': f'Câu {q["display_index"]}',
                'student_answer': det.get('student_answer', ''),
                'correct_answer': q.get('correct', ''),
                'is_correct': bool(det.get('is_correct')),
                'score': str(earned),
                'max_score': str(pts),
            })
        elif qtype == 'true_false':
            det = grade_true_false_question(q, ans, tf_scoring_mode=tf_mode, tf_scoring_config=tf_cfg)
            earned = Decimal(str(det.get('earned', '0.00')))
            auto_score += earned
            breakdown[qid] = det
            items_summary.append({
                'id': qid,
                'label': f'Câu {q["display_index"]} (Đ/S)',
                'student_answer': f'Đúng {det.get("correct_count", 0)}/4 ý',
                'is_correct': det.get('correct_count') == 4,
                'score': str(earned),
                'max_score': str(pts),
            })
        elif qtype == 'short_answer':
            det = grade_short_answer_question(q, ans)
            earned = Decimal(str(det.get('earned', '0.00')))
            auto_score += earned
            breakdown[qid] = det
            items_summary.append({
                'id': qid,
                'label': f'Câu {q["display_index"]}',
                'student_answer': det.get('student_answer', ''),
                'correct_answer': ' | '.join(q.get('accepted_answers') or []),
                'is_correct': bool(det.get('is_correct')),
                'score': str(earned),
                'max_score': str(pts),
            })
        elif qtype == 'essay':
            has_essay = True
            breakdown[qid] = {
                'type': 'essay',
                'student_answer': str(ans or ''),
                'earned': '0.00',
                'max': str(pts),
                'needs_manual': True,
            }
            items_summary.append({
                'id': qid,
                'label': f'Câu {q["display_index"]} (Tự luận)',
                'student_answer': str(ans or '')[:120],
                'is_correct': False,
                'score': '0.00',
                'max_score': str(pts),
            })
        elif qtype in COMPOSITE_QUESTION_TYPES:
            det = grade_composite_question(q, ans, tf_scoring_mode=tf_mode, tf_scoring_config=tf_cfg)
            earned = Decimal(str(det.get('earned', '0.00')))
            auto_score += earned
            if det.get('needs_manual'):
                has_essay = True
            breakdown[qid] = det
            tag_lbl = 'Đọc hiểu' if qtype == 'reading_passage' else 'Câu hỏi chùm'
            items_summary.append({
                'id': qid,
                'label': f'Câu {q["display_index"]} ({tag_lbl})',
                'student_answer': f'Đúng {det.get("correct_count", 0)}/{det.get("total_sub_questions", 0)} ý',
                'is_correct': bool(det.get('is_correct')),
                'score': str(earned),
                'max_score': str(pts),
            })

    now = timezone.now()
    elapsed = max(0, int((now - sub.started_at).total_seconds()))
    target_max = sub.share.max_score or max_total or Decimal('10.00')
    if max_total > 0:
        ratio = min(Decimal('1'), max(Decimal('0'), auto_score / max_total))
    else:
        ratio = Decimal('0')
    norm_score = _q2(ratio * target_max)

    correct_cnt = sum(1 for it in items_summary if it.get('is_correct'))
    total_cnt = len(items_summary)

    sub.answers = answers_dict or {}
    sub.score = norm_score
    sub.max_score = _q2(target_max)
    sub.progress_pct = _q2(ratio * Decimal('100'))
    sub.elapsed_seconds = elapsed
    sub.submitted_at = now
    sub.needs_manual_grading = has_essay
    sub.status = 'expired' if is_auto_expire else ('submitted' if has_essay else 'graded')
    sub.result_detail = {
        'auto_score_raw': str(_q2(auto_score)),
        'raw_max_score': str(_q2(max_total)),
        'summary': f'Đúng {correct_cnt}/{total_cnt} câu' + (' (có câu tự luận chờ chấm)' if has_essay else ''),
        'total_questions': total_cnt,
        'correct_count': correct_cnt,
        'wrong_count': total_cnt - correct_cnt,
        'accuracy_pct': round((correct_cnt / total_cnt) * 100, 1) if total_cnt else 0,
        'breakdown': breakdown,
        'items': items_summary,
        'server_elapsed_seconds': elapsed,
        'violation_count': sub.violation_count,
    }
    sub.save()
    return sub


def record_open_anticheat(sub, event_type, detail=''):
    """Log an anti-cheat event on OpenSubmission and auto-lock using monotonic source+share policy."""
    now = timezone.now()
    clean_ev = sanitize_event_type(event_type)
    events = list(sub.anti_cheat_events or [])
    events.append({
        'time': format_vn_datetime(now, '%H:%M:%S'),
        'event_type': clean_ev,
        'detail': str(detail or '')[:300],
    })
    sub.anti_cheat_events = events[-50:]  # cap to last 50 events
    if clean_ev in COUNTED_VIOLATION_EVENTS:
        sub.violation_count += 1
        sub.cheat_flag = True
    elif clean_ev in ('copy_paste', 'suspicious_speed'):
        sub.cheat_flag = True

    policy = resolve_open_share_policy(sub.share)
    max_sw = int(policy.max_tab_switches or 0)
    locked = False
    if sub.status == 'in_progress' and max_sw > 0 and sub.violation_count >= max_sw:
        sub.status = 'locked'
        sub.cheat_flag = True
        sub.submitted_at = now
        sub.elapsed_seconds = max(0, int((now - sub.started_at).total_seconds()))
        events.append({
            'time': format_vn_datetime(now, '%H:%M:%S'),
            'event_type': 'auto_locked',
            'detail': f'Tự động khóa bài sau {sub.violation_count}/{max_sw} lần vi phạm.',
        })
        sub.anti_cheat_events = events[-50:]
        locked = True

    sub.save(update_fields=['anti_cheat_events', 'violation_count', 'cheat_flag', 'status', 'submitted_at', 'elapsed_seconds', 'updated_at'])
    return {'violation_count': sub.violation_count, 'max_tab_switches': max_sw, 'locked': locked}


# ---------------------------------------------------------------------------
# Teacher Gradebook Filtering, Deduplication, Statistics & Excel (.xlsx) Export
# ---------------------------------------------------------------------------

def filter_open_submissions(qs, params):
    """Apply multi-dimensional teacher filters (time, class, school, cohort, user type, status, score, cheat)."""
    q = (params.get('q') or '').strip()
    if q:
        qs = qs.filter(
            Q(full_name__icontains=q)
            | Q(class_name__icontains=q)
            | Q(student_code__icontains=q)
            | Q(school_name__icontains=q)
            | Q(cohort_label__icontains=q)
            | Q(profile__user__username__icontains=q)
        )

    share_id = (params.get('share_id') or '').strip()
    if share_id.isdigit():
        qs = qs.filter(share_id=int(share_id))

    class_name = (params.get('class_name') or '').strip()
    if class_name:
        qs = qs.filter(class_name__iexact=class_name)

    school_name = (params.get('school_name') or '').strip()
    if school_name:
        qs = qs.filter(school_name__icontains=school_name)

    cohort = (params.get('cohort') or '').strip()
    if cohort:
        qs = qs.filter(cohort_label__iexact=cohort)

    account_type = (params.get('account_type') or '').strip()
    if account_type == 'csoj':
        qs = qs.filter(profile__isnull=False)
    elif account_type == 'guest':
        qs = qs.filter(profile__isnull=True)

    status = (params.get('status') or '').strip()
    if status:
        qs = qs.filter(status=status)

    if params.get('cheat_only') == '1':
        qs = qs.filter(Q(cheat_flag=True) | Q(violation_count__gt=0))

    # Date preset or custom date_from / date_to
    now = timezone.now()
    date_preset = (params.get('date_preset') or '').strip()
    if date_preset == 'today':
        start_dt = timezone.make_aware(datetime.combine(timezone.localdate(), time.min))
        qs = qs.filter(started_at__gte=start_dt)
    elif date_preset == '7d':
        qs = qs.filter(started_at__gte=now - timedelta(days=7))
    elif date_preset == '30d':
        qs = qs.filter(started_at__gte=now - timedelta(days=30))

    date_from = (params.get('date_from') or '').strip()
    if date_from:
        try:
            d_from = datetime.strptime(date_from, '%Y-%m-%d').date()
            qs = qs.filter(started_at__gte=timezone.make_aware(datetime.combine(d_from, time.min)))
        except ValueError:
            pass

    date_to = (params.get('date_to') or '').strip()
    if date_to:
        try:
            d_to = datetime.strptime(date_to, '%Y-%m-%d').date()
            qs = qs.filter(started_at__lte=timezone.make_aware(datetime.combine(d_to, time.max)))
        except ValueError:
            pass

    score_band = (params.get('score_band') or '').strip()
    if score_band == 'lt5':
        qs = qs.filter(score__isnull=False, score__lt=Decimal('5.00'))
    elif score_band == '5to8':
        qs = qs.filter(score__isnull=False, score__gte=Decimal('5.00'), score__lt=Decimal('8.00'))
    elif score_band == 'gte8':
        qs = qs.filter(score__isnull=False, score__gte=Decimal('8.00'))

    return qs


def deduplicate_open_submissions(submissions, mode='all'):
    """Optionally collapse multiple attempts per student ('highest' or 'latest')."""
    if mode not in ('highest', 'latest'):
        return list(submissions)
    grouped = {}
    for sub in submissions:
        key = (sub.share_id, sub.student_identity_key)
        prev = grouped.get(key)
        if prev is None:
            grouped[key] = sub
            continue
        if mode == 'highest':
            cur_val = sub.score if sub.score is not None else Decimal('-1')
            prev_val = prev.score if prev.score is not None else Decimal('-1')
            if (cur_val, sub.id) > (prev_val, prev.id):
                grouped[key] = sub
        else:  # latest
            if (sub.submitted_at or sub.started_at, sub.id) > (prev.submitted_at or prev.started_at, prev.id):
                grouped[key] = sub
    result = list(grouped.values())
    result.sort(key=lambda s: (s.submitted_at or s.started_at, s.id), reverse=True)
    return result


def compute_open_stats(submissions):
    """Compute teacher summary KPIs, score distribution, and per-class averages."""
    total_attempts = len(submissions)
    unique_students = len({(s.share_id, s.student_identity_key) for s in submissions})
    scored = [s for s in submissions if s.score is not None]
    scores = [s.score for s in scored]
    avg_score = _q2(sum(scores) / Decimal(len(scores))) if scores else None
    max_score = max(scores) if scores else None
    min_score = min(scores) if scores else None

    dist = {'lt5': 0, 'b5_65': 0, 'b65_8': 0, 'gte8': 0}
    for s in scored:
        pct10 = (s.score / s.max_score * Decimal('10')) if (s.max_score and s.max_score > 0) else s.score
        if pct10 < Decimal('5'):
            dist['lt5'] += 1
        elif pct10 < Decimal('6.5'):
            dist['b5_65'] += 1
        elif pct10 < Decimal('8'):
            dist['b65_8'] += 1
        else:
            dist['gte8'] += 1

    cheated = sum(1 for s in submissions if s.cheat_flag or s.violation_count > 0)
    in_progress = sum(1 for s in submissions if s.status == 'in_progress')
    completed = sum(1 for s in submissions if s.status in ('submitted', 'graded', 'expired', 'locked'))

    by_class = defaultdict(list)
    for s in submissions:
        by_class[s.class_name or '(Chưa ghi lớp)'].append(s)

    class_summary = []
    for cls_name, rows in sorted(by_class.items()):
        cls_scores = [r.score for r in rows if r.score is not None]
        class_summary.append({
            'class_name': cls_name,
            'count': len(rows),
            'unique_count': len({r.student_identity_key for r in rows}),
            'avg_score': _q2(sum(cls_scores) / Decimal(len(cls_scores))) if cls_scores else None,
            'max_score': max(cls_scores) if cls_scores else None,
            'cheated': sum(1 for r in rows if r.cheat_flag or r.violation_count > 0),
        })

    return {
        'total_attempts': total_attempts,
        'unique_students': unique_students,
        'in_progress': in_progress,
        'completed': completed,
        'avg_score': avg_score,
        'max_score': max_score,
        'min_score': min_score,
        'dist': dist,
        'cheated': cheated,
        'class_summary': class_summary,
    }


def export_open_submissions_xlsx(title, submissions, stats):
    """Export filtered Open Access submissions into a formatted 2-sheet Excel workbook (.xlsx)."""
    wb = openpyxl.Workbook()

    hdr_fill = PatternFill(start_color='1E3A8A', end_color='1E3A8A', fill_type='solid')
    hdr_font = Font(color='FFFFFF', bold=True)

    # Sheet 1: Chi tiết học sinh
    ws = wb.active
    ws.title = 'ChiTietHocSinh'
    ws.append([f'BẢNG ĐIỂM HỌC LIỆU MỞ: {title}'])
    ws['A1'].font = Font(size=13, bold=True)
    ws.append([f'Xuất lúc: {timezone.localtime().strftime("%d/%m/%Y %H:%M")} · Tổng lượt: {stats["total_attempts"]} · HS duy nhất: {stats["unique_students"]}'])
    ws.append([])

    headers = [
        'STT', 'Mã biên nhận', 'Mã học liệu', 'Họ và tên', 'Lớp', 'Mã HS/SBD',
        'Trường / Đơn vị', 'Đối tượng', 'Tài khoản CSOJ', 'Lần', 'Trạng thái',
        'Điểm', 'Thang điểm', 'Thời gian làm (giây)', 'Thiết bị', 'Vi phạm',
        'Tóm tắt kết quả', 'Thời điểm nộp',
    ]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=4, column=col_idx)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal='center')

    for idx, s in enumerate(submissions, start=1):
        det = s.result_detail or {}
        ws.append([
            idx,
            s.receipt_code,
            s.share.access_code,
            s.full_name,
            s.class_name or '',
            s.student_code or '',
            s.school_name or '',
            s.cohort_label or '',
            s.profile.user.username if s.profile_id else 'Khách',
            s.attempt_number,
            s.get_status_display(),
            float(s.score) if s.score is not None else '',
            float(s.max_score),
            s.elapsed_seconds,
            s.get_device_type_display(),
            s.violation_count,
            det.get('summary', ''),
            timezone.localtime(s.submitted_at).strftime('%d/%m/%Y %H:%M:%S') if s.submitted_at else '',
        ])

    for col in ws.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

    # Sheet 2: Tổng hợp theo Lớp
    ws2 = wb.create_sheet(title='TongHopTheoLop')
    ws2.append(['Lớp', 'Tổng lượt làm', 'Số HS duy nhất', 'Điểm trung bình', 'Điểm cao nhất', 'Lượt có vi phạm'])
    for col_idx in range(1, 7):
        cell = ws2.cell(row=1, column=col_idx)
        cell.fill = hdr_fill
        cell.font = hdr_font
    for crow in stats['class_summary']:
        ws2.append([
            crow['class_name'],
            crow['count'],
            crow['unique_count'],
            float(crow['avg_score']) if crow['avg_score'] is not None else '',
            float(crow['max_score']) if crow['max_score'] is not None else '',
            crow['cheated'],
        ])
    for col in ws2.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=12)
        ws2.column_dimensions[col[0].column_letter].width = min(max_len + 4, 34)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
