import io
import zipfile
from collections import defaultdict

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from judge.models import ContestParticipation, ContestProblem, ContestSubmission
from official_contest.models import OfficialContestAuditLog, OfficialContestConfig, OfficialContestParticipant


def _fmt_cumtime(seconds: int) -> str:
    sec = int(seconds or 0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f'{h:02d}:{m:02d}:{s:02d}'
    return f'{m:02d}:{s:02d}'


def build_live_scoreboard_data(config: OfficialContestConfig, bypass_freeze: bool = False):
    """
    Build structured live scoreboard payload for both the redesigned Public Live Ranking page
    (/live/<slug>/) and post-exam Excel reporting.
    Respects `contest.is_frozen` & `contest.frozen_time` when `respect_freeze_public` is True.
    """
    contest = config.contest
    now = timezone.now()

    is_frozen = (not bypass_freeze) and config.respect_freeze_public and contest.is_frozen
    frozen_time = contest.frozen_time if is_frozen else None

    contest_problems = list(
        ContestProblem.objects.filter(contest=contest)
        .select_related('problem')
        .order_by('order', 'id')
    )
    problem_headers = []
    for idx, cp in enumerate(contest_problems):
        try:
            label = contest.get_label_for_problem(idx)
        except Exception:
            label = str(idx + 1)
        problem_headers.append({
            'id': cp.id,
            'problem_id': cp.problem_id,
            'code': cp.problem.code,
            'name': cp.problem.name,
            'label': str(label),
            'max_points': cp.points,
        })

    participations = list(
        ContestParticipation.objects.filter(contest=contest, virtual=ContestParticipation.LIVE)
        .select_related('user', 'user__user')
        .prefetch_related('user__organizations')
    )
    official_meta = {
        op.profile_id: op
        for op in OfficialContestParticipant.objects.filter(config=config)
    }

    # Load all contest submissions for live participants
    part_ids = [p.id for p in participations]
    c_subs = list(
        ContestSubmission.objects.filter(participation_id__in=part_ids)
        .select_related('submission', 'problem')
        .order_by('submission__date', 'submission_id')
    )

    # Group submissions by (participation_id, contest_problem_id)
    cell_subs = defaultdict(list)
    total_submissions = len(c_subs)
    for cs in c_subs:
        cell_subs[(cs.participation_id, cs.problem_id)].append(cs)

    precision = contest.points_precision if contest.points_precision is not None else 3
    organizations_set = set()
    rows = []

    for part in participations:
        if part.is_disqualified and not bypass_freeze:
            # Hide disqualified contestants on public live ranking
            continue

        prof = part.user
        meta = official_meta.get(prof.id)
        sbd = (meta.student_code if meta else '') or ''
        real_name = (
            (meta.full_name if meta and meta.full_name else '')
            or prof.username_display_override
            or prof.user.get_full_name()
            or ''
        )
        org_label = (meta.class_school if meta and meta.class_school else '')
        if not org_label:
            org_names = [o.short_name or o.name for o in prof.organizations.all()]
            org_label = ', '.join(org_names)
        if org_label:
            organizations_set.add(org_label)

        cells = []
        calc_total_score = 0.0
        solved_count = 0
        # For per-problem time sum (for tiebreak fallback when frozen)
        for cp in contest_problems:
            subs_for_cell = cell_subs.get((part.id, cp.id), [])
            best_points = None
            attempts = 0
            frozen_attempts = 0
            best_status = ''

            for cs in subs_for_cell:
                sub = cs.submission
                if is_frozen and frozen_time and sub.date >= frozen_time:
                    frozen_attempts += 1
                    continue
                attempts += 1
                pts = cs.points if cs.points is not None else 0.0
                if best_points is None or pts > best_points:
                    best_points = pts
                    best_status = sub.short_status or ''

            if best_points is not None:
                best_points = round(best_points, precision)
                calc_total_score += best_points
                if best_points >= cp.points and cp.points > 0:
                    solved_count += 1
                    state = 'AC'
                elif best_points > 0:
                    state = 'PAC'
                else:
                    state = 'FAIL'
            elif frozen_attempts > 0:
                state = 'FROZEN'
            else:
                state = 'NONE'

            if frozen_attempts > 0 and state != 'AC':
                state = 'FROZEN'

            cells.append({
                'cp_id': cp.id,
                'points': best_points,
                'max_points': cp.points,
                'attempts': attempts,
                'frozen_attempts': frozen_attempts,
                'state': state,
                'status': best_status,
            })

        # Use ContestParticipation's official score/cumtime when available (handles ICPC/IOI/VNOJ accurately)
        if is_frozen:
            score_val = round(part.frozen_score if part.frozen_score is not None else calc_total_score, precision)
            cumtime_val = int(part.frozen_cumtime or 0)
            tiebreaker_val = float(part.frozen_tiebreaker or 0.0)
        else:
            score_val = round(part.score if not part.is_disqualified else 0.0, precision)
            cumtime_val = int(part.cumtime or 0)
            tiebreaker_val = float(part.tiebreaker or 0.0)

        rows.append({
            'participation_id': part.id,
            'profile_id': prof.id,
            'username': prof.username,
            'student_code': sbd,
            'full_name': real_name if (bypass_freeze or config.show_real_name_public) else '',
            'class_school': org_label if (bypass_freeze or config.show_organization_public) else '',
            'score': score_val,
            'cumtime': cumtime_val,
            'cumtime_formatted': _fmt_cumtime(cumtime_val),
            'tiebreaker': tiebreaker_val,
            'solved_count': solved_count,
            'is_disqualified': part.is_disqualified,
            'is_suspended': bool(meta.is_suspended) if meta else False,
            'warning_count': int(meta.warning_count) if meta else 0,
            'cells': cells,
            'rank': 0,
        })

    # Sort: non-disqualified first, highest score, lowest cumtime, tiebreaker, username
    rows.sort(
        key=lambda r: (
            1 if r['is_disqualified'] else 0,
            -r['score'],
            r['cumtime'],
            r['tiebreaker'],
            (r['student_code'] or r['username']).lower(),
        )
    )

    prev_key = None
    prev_rank = 0
    for idx, row in enumerate(rows, start=1):
        if row['is_disqualified']:
            row['rank'] = 'DQ'
            continue
        cur_key = (row['score'], row['cumtime'])
        if prev_key is not None and cur_key == prev_key:
            row['rank'] = prev_rank
        else:
            row['rank'] = idx
            prev_rank = idx
            prev_key = cur_key

    # Determine phase & countdown seconds
    if now < contest.start_time:
        phase = 'UPCOMING'
        seconds_left = int((contest.start_time - now).total_seconds())
    elif now <= contest.end_time:
        phase = 'FROZEN' if is_frozen else 'RUNNING'
        seconds_left = int((contest.end_time - now).total_seconds())
    else:
        phase = 'FROZEN' if is_frozen else 'ENDED'
        seconds_left = 0

    return {
        'contest_key': contest.key,
        'title': config.public_ranking_title or contest.name,
        'subtitle': config.public_ranking_subtitle,
        'phase': phase,
        'is_frozen': is_frozen,
        'seconds_left': max(0, seconds_left),
        'start_time': timezone.localtime(contest.start_time).strftime('%Y-%m-%d %H:%M'),
        'end_time': timezone.localtime(contest.end_time).strftime('%Y-%m-%d %H:%M'),
        'updated_at': timezone.localtime(now).strftime('%H:%M:%S'),
        'total_participants': len(rows),
        'total_submissions': total_submissions,
        'show_real_name': bypass_freeze or config.show_real_name_public,
        'show_organization': bypass_freeze or config.show_organization_public,
        'problems': problem_headers,
        'organizations': sorted(organizations_set),
        'rows': rows,
    }


def export_official_contest_excel(config: OfficialContestConfig) -> bytes:
    """Export official post-exam 2-sheet Excel report (Bang_diem_chinh_thuc + Thong_ke_va_Nhat_ky)."""
    data = build_live_scoreboard_data(config, bypass_freeze=True)
    problems = data['problems']
    rows = data['rows']

    wb = Workbook()
    header_fill = PatternFill(start_color='1E3A5F', end_color='1E3A5F', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF', size=10)
    title_font = Font(bold=True, size=14)
    section_font = Font(bold=True, size=11)
    bold_font = Font(bold=True, size=10)
    fill_ac = PatternFill(start_color='D1FAE5', end_color='D1FAE5', fill_type='solid')
    fill_pac = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    fill_dq = PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid')
    thin = Side(style='thin', color='D1D5DB')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left = Alignment(horizontal='left', vertical='center')
    right = Alignment(horizontal='right', vertical='center')

    # === Sheet 1: Bảng điểm chính thức ===
    ws1 = wb.active
    ws1.title = 'Bang_diem_chinh_thuc'
    total_cols = 9 + len(problems)

    ws1.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    ws1['A1'] = f'BIÊN BẢN KẾT QUẢ KỲ THI CHÍNH THỨC - {config.contest.name}'
    ws1['A1'].font = title_font
    ws1['A1'].alignment = center
    ws1.row_dimensions[1].height = 26

    ws1.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
    ws1['A2'] = f'Thời gian: {data["start_time"]} → {data["end_time"]} | Thí sinh: {len(rows)} | Xuất lúc: {timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M:%S")}'
    ws1['A2'].alignment = center

    headers1 = ['Hạng', 'SBD', 'Tài khoản', 'Họ và tên', 'Lớp / Trường']
    for p in problems:
        headers1.append(f'{p["label"]} ({p["code"]})\n[{p["max_points"]}]')
    headers1.extend(['Tổng điểm', 'Thời gian', 'Trạng thái', 'Cảnh báo'])

    ws1.row_dimensions[4].height = 28
    for c_idx, h in enumerate(headers1, start=1):
        c = ws1.cell(row=4, column=c_idx, value=h)
        c.fill = header_fill
        c.font = header_font
        c.alignment = center
        c.border = border

    for r_off, row in enumerate(rows, start=1):
        r_idx = 4 + r_off
        status_txt = 'Bị loại (DQ)' if row['is_disqualified'] else ('Tạm đình chỉ' if row['is_suspended'] else 'Hợp lệ')
        vals = [row['rank'], row['student_code'], row['username'], row['full_name'], row['class_school']]
        for cell_info in row['cells']:
            vals.append(cell_info['points'] if cell_info['points'] is not None else 0.0)
        vals.extend([row['score'], row['cumtime_formatted'], status_txt, row['warning_count']])

        for c_idx, val in enumerate(vals, start=1):
            c = ws1.cell(row=r_idx, column=c_idx, value=val)
            c.border = border
            if c_idx in (1, total_cols - 2, total_cols - 1, total_cols):
                c.alignment = center
            elif c_idx in (2, 3, 4, 5):
                c.alignment = left
            else:
                c.alignment = right
                if isinstance(val, (int, float)):
                    c.number_format = '0.###'
            if c_idx == total_cols - 3:
                c.font = bold_font
            if row['is_disqualified']:
                c.fill = fill_dq

        if not row['is_disqualified']:
            for p_idx, cell_info in enumerate(row['cells']):
                pc = ws1.cell(row=r_idx, column=6 + p_idx)
                if cell_info['state'] == 'AC':
                    pc.fill = fill_ac
                elif cell_info['state'] == 'PAC':
                    pc.fill = fill_pac

    ws1.freeze_panes = 'F5'
    widths1 = [8, 14, 18, 24, 22] + [14] * len(problems) + [12, 12, 14, 11]
    for c_idx, w in enumerate(widths1, start=1):
        ws1.column_dimensions[get_column_letter(c_idx)].width = w

    # === Sheet 2: Thống kê & Nhật ký bảo mật ===
    ws2 = wb.create_sheet(title='Thong_ke_va_Nhat_ky')
    ws2['A1'] = f'THỐNG KÊ BÀI THI & NHẬT KÝ BẢO MẬT - {config.contest.name}'
    ws2['A1'].font = title_font

    ws2['A3'] = '1. Thống kê theo bài thi'
    ws2['A3'].font = section_font
    sh2 = ['Bài', 'Mã bài', 'Tên bài', 'Điểm tối đa', 'Số thí sinh có điểm', 'Số AC', 'Tỷ lệ AC (%)', 'Điểm trung bình']
    for c_idx, h in enumerate(sh2, start=1):
        c = ws2.cell(row=4, column=c_idx, value=h)
        c.fill = header_fill
        c.font = header_font
        c.alignment = center
        c.border = border

    valid_rows = [r for r in rows if not r['is_disqualified']]
    denom = len(valid_rows) or 1
    for idx, p in enumerate(problems):
        r_idx = 5 + idx
        pts_list = [(r['cells'][idx]['points'] or 0.0) for r in valid_rows]
        nonzero = sum(1 for x in pts_list if x > 0)
        ac_cnt = sum(1 for r in valid_rows if r['cells'][idx]['state'] == 'AC')
        avg = round(sum(pts_list) / denom, 2) if valid_rows else 0.0
        ac_rate = round((ac_cnt / denom) * 100.0, 1) if valid_rows else 0.0
        for c_idx, val in enumerate([p['label'], p['code'], p['name'], p['max_points'], nonzero, ac_cnt, ac_rate, avg], start=1):
            c = ws2.cell(row=r_idx, column=c_idx, value=val)
            c.border = border
            c.alignment = left if c_idx in (2, 3) else center

    log_start = 5 + len(problems) + 2
    ws2.cell(row=log_start, column=1, value='2. Nhật ký bảo mật & bất thường (tối đa 500 bản ghi gần nhất)').font = section_font
    lh = ['Thời gian', 'Mức độ', 'Thí sinh', 'Loại sự kiện', 'IP', 'Đường dẫn', 'Chi tiết', 'Giám thị']
    for c_idx, h in enumerate(lh, start=1):
        c = ws2.cell(row=log_start + 1, column=c_idx, value=h)
        c.fill = header_fill
        c.font = header_font
        c.alignment = center
        c.border = border

    logs = list(
        OfficialContestAuditLog.objects.filter(config=config)
        .select_related('profile__user', 'actor')
        .order_by('-created_at')[:500]
    )
    for idx, lg in enumerate(logs, start=1):
        r_idx = log_start + 1 + idx
        vals = [
            timezone.localtime(lg.created_at).strftime('%Y-%m-%d %H:%M:%S'),
            lg.severity,
            lg.profile.username if lg.profile_id else '—',
            lg.get_event_type_display(),
            lg.ip_address or '—',
            lg.path or '—',
            lg.detail or '—',
            lg.actor.username if lg.actor_id else '—',
        ]
        for c_idx, val in enumerate(vals, start=1):
            c = ws2.cell(row=r_idx, column=c_idx, value=val)
            c.border = border
            c.alignment = center if c_idx in (1, 2, 5) else left
            if lg.severity == OfficialContestAuditLog.SEV_CRITICAL:
                c.fill = fill_dq
            elif lg.severity == OfficialContestAuditLog.SEV_WARNING:
                c.fill = fill_pac

    for c_idx, w in enumerate([19, 12, 18, 22, 16, 26, 40, 14], start=1):
        ws2.column_dimensions[get_column_letter(c_idx)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_official_contest_sources_zip(config: OfficialContestConfig) -> bytes:
    """Export a ZIP archive of the highest-scoring submission source per (contestant, problem)."""
    contest = config.contest
    official_meta = {
        op.profile_id: op
        for op in OfficialContestParticipant.objects.filter(config=config)
    }

    c_subs = (
        ContestSubmission.objects.filter(participation__contest=contest, participation__virtual=ContestParticipation.LIVE)
        .select_related('participation__user__user', 'problem__problem', 'submission', 'submission__language', 'submission__source')
        .order_by('submission__date', 'submission_id')
    )

    best_map = {}  # (profile_id, problem_code) -> ContestSubmission
    for cs in c_subs:
        key = (cs.participation.user_id, cs.problem.problem.code)
        prev = best_map.get(key)
        if prev is None or (cs.points or 0.0) >= (prev.points or 0.0):
            best_map[key] = cs

    buf = io.BytesIO()
    manifest_lines = [f'Contest: {contest.name} ({contest.key})', '']
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for (profile_id, prob_code), cs in sorted(best_map.items(), key=lambda x: (x[0][0], x[0][1])):
            prof = cs.participation.user
            meta = official_meta.get(profile_id)
            folder = (meta.student_code if meta and meta.student_code else prof.username)
            folder = ''.join(ch for ch in folder if ch.isalnum() or ch in ('_', '-', '.')) or f'user_{profile_id}'
            sub = cs.submission
            ext = (sub.language.extension or 'txt').lstrip('.')
            arcname = f'{contest.key}_sources/{folder}/{prob_code}.{ext}'
            try:
                src_text = sub.source.source or ''
            except Exception:
                src_text = ''
            zf.writestr(arcname, src_text.encode('utf-8'))
            manifest_lines.append(
                f'{folder}\t{prof.username}\t{prob_code}\t#{sub.id}\t{sub.short_status}\t{cs.points:g}pts\t{sub.language.key}'
            )
        zf.writestr(f'{contest.key}_sources/manifest.txt', '\n'.join(manifest_lines).encode('utf-8'))
    return buf.getvalue()
