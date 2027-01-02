import io
import re
import secrets
import unicodedata

from django.contrib.auth import get_user_model
from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from judge.models import Profile
from official_contest.models import OfficialContestConfig, OfficialContestParticipant
from official_contest.services.security import invalidate_official_contest_caches

PASSWORD_ALPHABET = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'


class AccountGenerationError(Exception):
    """Raised when bulk account generation input is invalid."""


def _generate_password(length: int = 8) -> str:
    length = max(6, min(24, int(length)))
    return ''.join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))


def _sanitize_username_part(raw: str) -> str:
    s = (raw or '').strip().lower().replace('đ', 'd')
    s = unicodedata.normalize('NFD', s)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = re.sub(r'[^a-z0-9_]+', '_', s).strip('_')
    return s


def _normalize_header(val) -> str:
    if val is None:
        return ''
    return _sanitize_username_part(str(val))


def _clean_cell(val) -> str:
    if val is None:
        return ''
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _create_single_exam_account(
    config: OfficialContestConfig,
    username_base: str,
    password: str,
    student_code: str = '',
    full_name: str = '',
    class_school: str = '',
):
    User = get_user_model()
    base = _sanitize_username_part(username_base) or 'thi'
    base = base[:24]
    candidate = base
    suffix = 1
    while User.objects.filter(username=candidate).exists():
        candidate = f'{base[:20]}_{suffix}'
        suffix += 1

    pwd = (password or '').strip() or _generate_password(8)

    user = User.objects.create_user(
        username=candidate,
        password=pwd,
        first_name=(full_name or student_code or candidate)[:150],
        is_active=True,
    )
    profile, _created = Profile.objects.get_or_create(
        user=user,
        defaults={
            'is_unlisted': True,
            'username_display_override': (full_name or student_code or '')[:100],
        },
    )
    if not profile.is_unlisted:
        profile.is_unlisted = True
        profile.save(update_fields=['is_unlisted'])

    contest = config.contest
    contest.private_contestants.add(profile)
    if not contest.is_private:
        contest.is_private = True
        contest.save(update_fields=['is_private'])

    participant, _ = OfficialContestParticipant.objects.update_or_create(
        config=config,
        profile=profile,
        defaults={
            'student_code': student_code[:64],
            'full_name': full_name[:255],
            'class_school': class_school[:255],
            'is_generated_account': True,
        },
    )
    return {
        'student_code': participant.student_code,
        'username': user.username,
        'password': pwd,
        'full_name': participant.full_name,
        'class_school': participant.class_school,
    }


def generate_accounts_by_count(
    config: OfficialContestConfig,
    prefix: str,
    count: int,
    start_number: int = 1,
    class_school: str = '',
    password_length: int = 8,
):
    """Generate `count` exam accounts quickly (e.g. hsg26_001 .. hsg26_050)."""
    clean_prefix = _sanitize_username_part(prefix)
    if not clean_prefix:
        raise AccountGenerationError('Tiền tố tài khoản không hợp lệ (chỉ gồm chữ cái/số).')
    if count < 1 or count > 500:
        raise AccountGenerationError('Số lượng tài khoản tạo mỗi lần phải từ 1 đến 500.')

    pad_width = max(3, len(str(start_number + count - 1)))
    created_rows = []
    with transaction.atomic():
        for i in range(count):
            num = start_number + i
            sbd = f'{clean_prefix.upper()}{num:0{pad_width}d}'
            uname = f'{clean_prefix}_{num:0{pad_width}d}'
            row = _create_single_exam_account(
                config=config,
                username_base=uname,
                password=_generate_password(password_length),
                student_code=sbd,
                full_name=f'Thí sinh {sbd}',
                class_school=class_school,
            )
            created_rows.append(row)

    invalidate_official_contest_caches()
    return created_rows


def generate_accounts_from_excel(
    config: OfficialContestConfig,
    uploaded_file,
    prefix: str = 'thi',
    password_length: int = 8,
):
    """Create exam accounts in bulk from an uploaded .xlsx roster."""
    clean_prefix = _sanitize_username_part(prefix) or 'thi'
    try:
        wb = load_workbook(uploaded_file, data_only=True, read_only=True)
    except Exception as exc:
        raise AccountGenerationError(f'Không thể đọc file Excel (.xlsx): {exc}')

    aliases = {
        'student_code': {'sbd', 'so_bao_danh', 'student_code', 'ma_thi_sinh', 'ma_hs', 'mssv'},
        'full_name': {'ho_ten', 'ho_va_ten', 'full_name', 'fullname', 'ten', 'ten_thi_sinh'},
        'class_school': {'lop_truong', 'lop', 'truong', 'don_vi', 'class_school', 'school'},
        'username': {'username', 'tai_khoan', 'ten_dang_nhap', 'user'},
        'password': {'password', 'mat_khau', 'pass'},
    }

    created_rows = []
    try:
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        col_map = {}

        for _ in range(10):
            try:
                cand = next(rows_iter)
            except StopIteration:
                break
            detected = {}
            for idx, val in enumerate(cand):
                norm = _normalize_header(val)
                for field, keys in aliases.items():
                    if norm in keys and field not in detected:
                        detected[field] = idx
            if detected and any(k in detected for k in ('student_code', 'full_name', 'username')):
                col_map = detected
                break

        if not col_map:
            raise AccountGenerationError(
                'Không nhận diện được dòng tiêu đề Excel. Cần có ít nhất cột SBD hoặc Họ tên hoặc Username.'
            )

        def get_col(row, field):
            idx = col_map.get(field)
            if idx is None or idx >= len(row):
                return ''
            return _clean_cell(row[idx])

        parsed_entries = []
        for row in rows_iter:
            if not row or all(v is None or str(v).strip() == '' for v in row):
                continue
            sbd = get_col(row, 'student_code')
            fname = get_col(row, 'full_name')
            school = get_col(row, 'class_school')
            uname = get_col(row, 'username')
            pwd = get_col(row, 'password')
            if not (sbd or fname or uname):
                continue
            parsed_entries.append((sbd, fname, school, uname, pwd))

        if not parsed_entries:
            raise AccountGenerationError('File Excel không có dòng thí sinh nào hợp lệ.')
        if len(parsed_entries) > 500:
            raise AccountGenerationError('Giới hạn tối đa 500 tài khoản mỗi lần nhập Excel.')

        with transaction.atomic():
            for idx, (sbd, fname, school, uname, pwd) in enumerate(parsed_entries, start=1):
                if uname:
                    u_base = uname
                elif sbd:
                    u_base = f'{clean_prefix}_{sbd}'
                else:
                    u_base = f'{clean_prefix}_{idx:03d}'
                row = _create_single_exam_account(
                    config=config,
                    username_base=u_base,
                    password=pwd or _generate_password(password_length),
                    student_code=sbd or f'{clean_prefix.upper()}{idx:03d}',
                    full_name=fname,
                    class_school=school,
                )
                created_rows.append(row)
    finally:
        wb.close()

    invalidate_official_contest_caches()
    return created_rows


def generate_account_import_template_excel() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = 'Mau_Tao_Tai_Khoan'
    headers = ['SBD', 'Họ và tên', 'Lớp / Trường', 'Username (tùy chọn)', 'Mật khẩu (tùy chọn)']
    ws.append(headers)
    ws.append(['SBD001', 'Nguyễn Văn An', '12A1 - THPT Chuyên', '', ''])
    ws.append(['SBD002', 'Trần Thị Bình', '12A2 - THPT Chuyên', '', ''])

    header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')
    for idx, w in enumerate([16, 26, 26, 22, 22], start=1):
        c = ws.cell(row=1, column=idx)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal='center', vertical='center')
        ws.column_dimensions[get_column_letter(idx)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_credentials_excel(config: OfficialContestConfig, rows) -> bytes:
    """Build printable .xlsx exam account slips for proctors."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'Phieu_Tai_Khoan_Thi'

    ws.merge_cells('A1:F1')
    ws['A1'] = f'DANH SÁCH TÀI KHOẢN DỰ THI - {config.contest.name}'
    ws['A1'].font = Font(bold=True, size=13)
    ws['A1'].alignment = Alignment(horizontal='center', vertical='center')
    ws.row_dimensions[1].height = 24

    headers = ['STT', 'SBD', 'Tài khoản (Username)', 'Mật khẩu', 'Họ và tên', 'Lớp / Trường']
    header_fill = PatternFill(start_color='2C3E50', end_color='2C3E50', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')
    thin = Side(style='thin', color='CCCCCC')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for c_idx, h in enumerate(headers, start=1):
        c = ws.cell(row=3, column=c_idx, value=h)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal='center', vertical='center')
        c.border = border

    for idx, r in enumerate(rows, start=1):
        r_idx = 3 + idx
        vals = [idx, r.get('student_code', ''), r.get('username', ''), r.get('password', ''), r.get('full_name', ''), r.get('class_school', '')]
        for c_idx, val in enumerate(vals, start=1):
            c = ws.cell(row=r_idx, column=c_idx, value=val)
            c.border = border
            c.alignment = Alignment(horizontal='center' if c_idx in (1, 2, 3, 4) else 'left', vertical='center')
            if c_idx in (3, 4):
                c.font = Font(bold=True, name='Consolas')

    for c_idx, w in enumerate([8, 16, 22, 16, 26, 26], start=1):
        ws.column_dimensions[get_column_letter(c_idx)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def toggle_generated_accounts_lock(config: OfficialContestConfig, lock: bool = True) -> int:
    """Lock (is_active=False) or unlock (is_active=True) all generated accounts for this contest."""
    User = get_user_model()
    user_ids = list(
        OfficialContestParticipant.objects.filter(
            config=config,
            is_generated_account=True,
        ).values_list('profile__user_id', flat=True)
    )
    if not user_ids:
        return 0
    updated = User.objects.filter(id__in=user_ids, is_staff=False, is_superuser=False).update(is_active=not lock)
    invalidate_official_contest_caches()
    return updated
