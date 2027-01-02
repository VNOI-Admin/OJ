import os
import re
import shutil
import time
import unicodedata
import zipfile

import pyzipper
from django.conf import settings
from django.core.cache import cache
from django.db.models import F, Q
from django.utils import timezone

from judge.models import ProblemData, ProblemTestCase, Submission
from offline_judge.bot import exclude_offline_submissions
from offline_judge.models import (
    OfflineExam,
    OfflineExamPackageLog,
    OfflineExamPaper,
    OfflineExamPaperDefaults,
    OfflineExamProblem,
)
from offline_judge.services.document_builder import (
    build_voi_docx,
    build_voi_pdf,
    encrypt_docx_file,
    encrypt_pdf_file,
    format_vn_points,
    format_vn_time,
)
from offline_judge.services.progress_store import (
    delete_shared_progress,
    get_shared_progress,
    set_shared_progress,
)

SAFE_NAME_RE = re.compile(r'[^A-Za-z0-9._-]+')
CPP_MAIN_RE = re.compile(r'(\b(?:signed|int)\s+main\s*\([^)]*\)\s*\{)')

DEFAULT_MAX_PACKAGE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB safety cap
PROGRESS_CACHE_TTL = 3600


def progress_cache_key(exam_id: int) -> str:
    return f'offline_judge:pkg_progress:{exam_id}'


def set_build_progress(exam_id: int, percent: int, stage: str, status: str = 'RUNNING', message: str = ''):
    return set_shared_progress(
        progress_cache_key(exam_id),
        percent=percent,
        stage=stage,
        status=status,
        message=message,
        ttl=PROGRESS_CACHE_TTL,
    )


def get_build_progress(exam_id: int):
    return get_shared_progress(progress_cache_key(exam_id))


def sanitize_safe_name(raw: str, fallback: str = 'item', max_len: int = 80) -> str:
    """
    Strictly sanitize folder/file names to [A-Za-z0-9._-], blocking path traversal (.., /).
    """
    s = (raw or '').strip().replace('đ', 'd').replace('Đ', 'D')
    s = unicodedata.normalize('NFD', s)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = SAFE_NAME_RE.sub('_', s)
    s = s.replace('..', '_').strip('._-')
    if not s:
        s = fallback
    return s[:max_len]


def _lang_priority_score(lang_key: str, common_name: str) -> int:
    key = (lang_key or '').upper()
    cn = (common_name or '').lower()
    if 'cpp' in cn or key.startswith('CPP'):
        return 0
    if 'python' in cn or key.startswith('PY'):
        return 1
    if 'pascal' in cn or key.startswith('PAS'):
        return 2
    if cn == 'c' or key.startswith('C'):
        return 3
    if 'java' in cn or key.startswith('JAVA'):
        return 4
    return 9


def _guess_extension_for_submission(submission: Submission) -> str:
    ext = (getattr(submission.language, 'extension', '') or '').strip().lstrip('.')
    if ext:
        return ext.lower()
    key = (getattr(submission.language, 'key', '') or '').upper()
    if key.startswith('CPP'):
        return 'cpp'
    if key.startswith('PY'):
        return 'py'
    if key.startswith('PAS'):
        return 'pas'
    if key.startswith('JAVA'):
        return 'java'
    if key.startswith('C'):
        return 'c'
    return 'txt'


def find_ac_submissions_for_problem(problem, limit: int = 25):
    """
    Return candidate 100%-score AC submissions for a problem, prioritized by:
      1. Staff / Superuser / Problem Authors & Curators first
      2. Preferred language (C++, Python, Pascal, C, Java)
      3. Fastest execution time & most recent
    """
    qs = exclude_offline_submissions(
        Submission.objects.filter(
            problem=problem,
            status='D',
            result='AC',
            source__isnull=False,
        )
        .filter(
            Q(case_total__gt=0, case_points__gte=F('case_total'))
            | Q(case_total__lte=0, points__gte=problem.points)
        )
        .select_related('user__user', 'language', 'source')
        .order_by('-user__user__is_superuser', '-user__user__is_staff', 'time', '-date')
    )

    author_ids = set(problem.authors.values_list('id', flat=True))
    curator_ids = set(problem.curators.values_list('id', flat=True))
    privileged_profile_ids = author_ids | curator_ids

    candidates = list(qs[: max(limit * 3, 60)])

    def sort_key(sub):
        is_priv = 0 if (
            sub.user_id in privileged_profile_ids
            or sub.user.user.is_superuser
            or sub.user.user.is_staff
        ) else 1
        l_prio = _lang_priority_score(sub.language.key, sub.language.common_name)
        t_val = sub.time if sub.time is not None else 999.0
        return (is_priv, l_prio, t_val, -sub.id)

    candidates.sort(key=sort_key)
    return candidates[:limit]


def pick_best_ac_submission(exam_problem: OfflineExamProblem):
    """Pick the configured 100% AC submission or auto-select the best one."""
    if exam_problem.solution_submission_id:
        sub = (
            Submission.objects.filter(pk=exam_problem.solution_submission_id, problem=exam_problem.problem)
            .select_related('user__user', 'language', 'source')
            .first()
        )
        if sub and hasattr(sub, 'source'):
            return sub
    cands = find_ac_submissions_for_problem(exam_problem.problem, limit=1)
    return cands[0] if cands else None


def _inject_cpp_freopen_if_needed(source_code: str, input_file: str, output_file: str) -> str:
    """Safely inject freopen(...) into C/C++ main() when requested and not already using file I/O."""
    if not source_code or not input_file or not output_file:
        return source_code
    if re.search(r'\bfreopen\s*\(|\bifstream\b|\bofstream\b|\bfstream\b', source_code):
        return source_code
    inp = sanitize_safe_name(input_file, fallback='INPUT.INP')
    out = sanitize_safe_name(output_file, fallback='OUTPUT.OUT')
    snippet = (
        f'\n    freopen("{inp}", "r", stdin);\n'
        f'    freopen("{out}", "w", stdout);\n'
    )
    new_code, count = CPP_MAIN_RE.subn(lambda m: m.group(1) + snippet, source_code, count=1)
    return new_code if count else source_code


def scan_exam_security(exam: OfflineExam):
    """
    Audit security & packaging readiness for an OfflineExam:
      - Public problems / public editorials leakage risk
      - Council isolation status
      - Missing ProblemData / test cases
      - Missing 100% AC reference code or non-staff AC source warning
    """
    exam_problems = list(
        exam.exam_problems.select_related(
            'problem',
            'problem__data_files',
            'problem__solution',
            'solution_submission__user__user',
            'solution_submission__language',
        ).order_by('order', 'id')
    )
    warnings = []
    public_problem_ids = []
    public_solution_ids = []
    problem_reports = []

    if not exam.restrict_to_council:
        warnings.append({
            'level': 'warning',
            'code': 'COUNCIL_OPEN',
            'text': 'Chế độ "Cô lập đề thi theo Hội đồng ra đề" đang TẮT: mọi tài khoản quản trị/giáo viên khác trên CSOJ đều có thể thấy và tải gói đề này.',
        })

    if not exam_problems:
        warnings.append({
            'level': 'danger',
            'code': 'NO_PROBLEMS',
            'text': 'Kỳ thi chưa có bài tập nào. Hãy vào tab "Cấu hình" để thêm bài thi trước khi đóng gói.',
        })

    for ep in exam_problems:
        p = ep.problem
        has_pub_prob = bool(p.is_public)
        if has_pub_prob:
            public_problem_ids.append(p.id)
            warnings.append({
                'level': 'danger',
                'code': 'PUBLIC_PROBLEM',
                'text': f'Bài [{p.code}] ({ep.effective_title}) đang CÔNG KHAI (is_public=True) trên CSOJ! Học sinh có thể tìm thấy đề trước giờ thi.',
            })

        sol = getattr(p, 'solution', None)
        has_editorial = bool(sol and (sol.content or '').strip())
        has_pub_sol = bool(sol and sol.is_public)
        if has_pub_sol:
            public_solution_ids.append(sol.id)
            warnings.append({
                'level': 'danger',
                'code': 'PUBLIC_SOLUTION',
                'text': f'Lời giải (Editorial) của bài [{p.code}] đang CÔNG KHAI trên CSOJ!',
            })

        tc_count = ProblemTestCase.objects.filter(dataset=p, type='C').count()
        if tc_count == 0:
            warnings.append({
                'level': 'warning',
                'code': 'NO_TESTS',
                'text': f'Bài [{p.code}] chưa có test case (ProblemTestCase type=C) trong kho test CSOJ.',
            })

        ac_cands = find_ac_submissions_for_problem(p, limit=15)
        chosen_sub = pick_best_ac_submission(ep)
        ac_is_staff = False
        if chosen_sub is None:
            warnings.append({
                'level': 'warning',
                'code': 'NO_AC_CODE',
                'text': f'Bài [{p.code}] chưa có bài nộp đạt 100% (AC) nào trên CSOJ để đóng gói vào 02_Code_Chuan/.',
            })
        else:
            u = chosen_sub.user.user
            ac_is_staff = bool(u.is_superuser or u.is_staff)
            if not ac_is_staff:
                warnings.append({
                    'level': 'info',
                    'code': 'STUDENT_AC_CODE',
                    'text': f'Code chuẩn bài [{p.code}] hiện đang lấy từ tài khoản thường "{u.username}" (Sub #{chosen_sub.id}). Khuyến nghị kiểm tra lại hoặc chọn bài của Admin/Tác giả.',
                })

        problem_reports.append({
            'ep': ep,
            'is_public': has_pub_prob,
            'has_editorial': has_editorial,
            'editorial_is_public': has_pub_sol,
            'testcase_count': tc_count,
            'chosen_sub': chosen_sub,
            'ac_is_staff': ac_is_staff,
            'ac_candidates': ac_cands,
        })

    return {
        'warnings': warnings,
        'public_problem_ids': public_problem_ids,
        'public_solution_ids': public_solution_ids,
        'has_public_leak_risk': bool(public_problem_ids or public_solution_ids),
        'problem_reports': problem_reports,
    }


def _open_zip_writer(zip_path: str, password: str = ''):
    """Open either an AES-256 encrypted pyzipper archive or a standard ZipFile."""
    if password:
        zf = pyzipper.AESZipFile(
            zip_path,
            mode='w',
            compression=pyzipper.ZIP_DEFLATED,
            encryption=pyzipper.WZ_AES,
        )
        zf.setpassword(password.encode('utf-8'))
        return zf
    return zipfile.ZipFile(zip_path, mode='w', compression=zipfile.ZIP_DEFLATED)


def _locate_zip_member(src_zf: zipfile.ZipFile, member_map_lower: dict, target_name: str):
    """Find a member inside a ProblemData zip even with minor path/case variations."""
    if not target_name:
        return None
    norm = target_name.replace('\\', '/').lstrip('./')
    if norm in src_zf.namelist():
        return norm
    low = norm.lower()
    if low in member_map_lower:
        return member_map_lower[low]
    return None


def _pack_problem_testcases(
    out_zf,
    exam_problem: OfflineExamProblem,
    folder_prefix: str = 'Test',
    index_digits: int = 3,
    bytes_counter=None,
    max_bytes: int = DEFAULT_MAX_PACKAGE_BYTES,
):
    """
    Stream test cases for one OfflineExamProblem into:
      03_Bo_Test/<SAFE_CODE>/<folder_prefix><001>/<SAFE_INPUT_FILE>
      03_Bo_Test/<SAFE_CODE>/<folder_prefix><001>/<SAFE_OUTPUT_FILE>
    Returns (packed_count, missing_count, note_str).
    """
    problem = exam_problem.problem
    pd = getattr(problem, 'data_files', None)
    cases = list(ProblemTestCase.objects.filter(dataset=problem, type='C').order_by('order', 'id'))
    if not cases:
        return 0, 0, 'Không có ProblemTestCase (type=C)'

    safe_code = sanitize_safe_name(exam_problem.effective_code_upper, fallback=f'BAI_{exam_problem.order}')
    safe_inp = sanitize_safe_name(exam_problem.effective_input_file, fallback=f'{safe_code}.INP')
    safe_out = sanitize_safe_name(exam_problem.effective_output_file, fallback=f'{safe_code}.OUT')
    safe_prefix = sanitize_safe_name(folder_prefix or 'Test', fallback='Test', max_len=24)
    digits = max(1, min(6, int(index_digits or 3)))

    prob_root = os.path.join(getattr(settings, 'DMOJ_PROBLEM_DATA_ROOT', '/mnt/problems'), problem.code)
    zip_disk_path = None
    if pd is not None and pd.zipfile and pd.zipfile.name:
        try:
            cand = pd.zipfile.path
            if os.path.isfile(cand):
                zip_disk_path = cand
        except Exception:
            cand = os.path.join(getattr(settings, 'DMOJ_PROBLEM_DATA_ROOT', '/mnt/problems'), pd.zipfile.name)
            if os.path.isfile(cand):
                zip_disk_path = cand

    packed = 0
    missing = 0

    def check_cap(added_len):
        if bytes_counter is None:
            return
        bytes_counter[0] += added_len
        if bytes_counter[0] > max_bytes:
            raise RuntimeError(
                f'Dung lượng bộ test vượt giới hạn an toàn ({max_bytes // (1024 * 1024)} MB).'
            )

    if zip_disk_path:
        with zipfile.ZipFile(zip_disk_path, 'r') as src_zf:
            member_map_lower = {
                name.replace('\\', '/').lstrip('./').lower(): name
                for name in src_zf.namelist()
            }
            for idx, tc in enumerate(cases, start=1):
                t_folder = f'{safe_prefix}{idx:0{digits}d}'
                inp_member = _locate_zip_member(src_zf, member_map_lower, tc.input_file)
                out_member = _locate_zip_member(src_zf, member_map_lower, tc.output_file)
                if not inp_member and not out_member:
                    missing += 1
                    continue
                if inp_member:
                    data = src_zf.read(inp_member)
                    check_cap(len(data))
                    out_zf.writestr(f'03_Bo_Test/{safe_code}/{t_folder}/{safe_inp}', data)
                if out_member:
                    data = src_zf.read(out_member)
                    check_cap(len(data))
                    out_zf.writestr(f'03_Bo_Test/{safe_code}/{t_folder}/{safe_out}', data)
                packed += 1
        return packed, missing, f'Từ {os.path.basename(zip_disk_path)}'

    # Fallback: unpacked files directly under /mnt/problems/<problem.code>/
    if os.path.isdir(prob_root):
        prob_root_real = os.path.realpath(prob_root)
        for idx, tc in enumerate(cases, start=1):
            t_folder = f'{safe_prefix}{idx:0{digits}d}'
            inp_abs = os.path.realpath(os.path.join(prob_root_real, (tc.input_file or '').lstrip('/'))) if tc.input_file else ''
            out_abs = os.path.realpath(os.path.join(prob_root_real, (tc.output_file or '').lstrip('/'))) if tc.output_file else ''
            has_any = False
            if inp_abs and inp_abs.startswith(prob_root_real + os.sep) and os.path.isfile(inp_abs):
                check_cap(os.path.getsize(inp_abs))
                out_zf.write(inp_abs, arcname=f'03_Bo_Test/{safe_code}/{t_folder}/{safe_inp}')
                has_any = True
            if out_abs and out_abs.startswith(prob_root_real + os.sep) and os.path.isfile(out_abs):
                check_cap(os.path.getsize(out_abs))
                out_zf.write(out_abs, arcname=f'03_Bo_Test/{safe_code}/{t_folder}/{safe_out}')
                has_any = True
            if has_any:
                packed += 1
            else:
                missing += 1
        return packed, missing, 'Từ thư mục test giải nén'

    return 0, len(cases), 'Không tìm thấy file test trên ổ đĩa'


def cleanup_stale_exam_packages(max_age_hours: int = 24) -> int:
    """Auto-remove expired exam package directories older than `max_age_hours`."""
    base_dir = getattr(settings, 'OFFLINE_EXAM_PACKAGE_ROOT', '/var/tmp/csoj_exam_packages')
    if not os.path.isdir(base_dir):
        return 0
    cutoff = time.time() - max(1, int(max_age_hours)) * 3600
    removed = 0
    for entry in os.listdir(base_dir):
        full = os.path.join(base_dir, entry)
        if not os.path.isdir(full) or not entry.startswith('exam_'):
            continue
        try:
            mtime = os.path.getmtime(full)
            if mtime < cutoff:
                shutil.rmtree(full, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def purge_exam_packages(exam: OfflineExam) -> bool:
    """Immediately delete all generated exam package artifacts on disk and clear DB pointers."""
    pkg_dir = exam.get_private_package_dir()
    existed = os.path.isdir(pkg_dir)
    if existed:
        shutil.rmtree(pkg_dir, ignore_errors=True)
    paper = getattr(exam, 'paper', None)
    if paper is not None:
        paper.last_full_zip_name = ''
        paper.last_full_zip_size = 0
        paper.last_full_zip_encrypted = False
        paper.last_paper_zip_name = ''
        paper.last_paper_zip_size = 0
        paper.last_docx_name = ''
        paper.last_pdf_name = ''
        paper.last_build_status = OfflineExamPaper.BUILD_IDLE
        paper.last_build_message = 'Đã xóa toàn bộ file gói đề trên server để đảm bảo bảo mật.'
        paper.save(
            update_fields=[
                'last_full_zip_name',
                'last_full_zip_size',
                'last_full_zip_encrypted',
                'last_paper_zip_name',
                'last_paper_zip_size',
                'last_docx_name',
                'last_pdf_name',
                'last_build_status',
                'last_build_message',
                'updated_at',
            ]
        )
    delete_shared_progress(progress_cache_key(exam.pk))
    return existed


def build_exam_package(exam_id: int, actor_id=None, zip_password: str = ''):
    """
    Full exam package pipeline (safe to run in Celery or synchronously):
      1. Generate VOI Word (.docx) with native OMML math + PDF (.pdf) + optional watermark
      2. Optionally generate Editorial Word & PDF (Dap_An.docx / Dap_An.pdf)
      3. Package Paper-Only ZIP (01_De_Thi/ only - for printing room)
      4. Package Full Council ZIP (01_De_Thi/ + 02_Code_Chuan/ + 03_Bo_Test/ + README_ThongTinDe.txt)
      5. Encrypt with AES-256 if `zip_password` is provided (never saved to DB)
      6. Store strictly in private directory outside MEDIA_ROOT with mode 0700
    """
    from django.contrib.auth import get_user_model

    User = get_user_model()
    exam = OfflineExam.objects.get(pk=exam_id)
    paper, _created = OfflineExamPaper.objects.get_or_create(
        exam=exam,
        defaults=OfflineExamPaperDefaults.get_solo().to_paper_defaults(exam),
    )
    actor = User.objects.filter(pk=actor_id).first() if actor_id else None

    # Clean up old expired packages from other exams
    cleanup_stale_exam_packages(max_age_hours=24)

    exam_problems = list(
        exam.exam_problems.select_related(
            'problem',
            'problem__data_files',
            'problem__solution',
            'solution_submission__user__user',
            'solution_submission__language',
            'solution_submission__source',
        ).order_by('order', 'id')
    )
    if not exam_problems:
        msg = 'Kỳ thi chưa có bài tập nào để đóng gói.'
        paper.last_build_status = OfflineExamPaper.BUILD_FAILED
        paper.last_build_message = msg
        paper.save(update_fields=['last_build_status', 'last_build_message', 'updated_at'])
        set_build_progress(exam_id, 100, 'Lỗi', status='FAILED', message=msg)
        raise RuntimeError(msg)

    set_build_progress(exam_id, 5, 'Khởi tạo thư mục đóng gói bảo mật...')
    paper.last_build_status = OfflineExamPaper.BUILD_RUNNING
    paper.last_build_message = 'Đang tạo đề Word/PDF và đóng gói bộ test...'
    paper.save(update_fields=['last_build_status', 'last_build_message', 'updated_at'])

    base_root = getattr(settings, 'OFFLINE_EXAM_PACKAGE_ROOT', '/var/tmp/csoj_exam_packages')
    os.makedirs(base_root, mode=0o700, exist_ok=True)
    pkg_dir = exam.get_private_package_dir()
    if os.path.isdir(pkg_dir):
        shutil.rmtree(pkg_dir, ignore_errors=True)
    os.makedirs(pkg_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(base_root, 0o700)
        os.chmod(pkg_dir, 0o700)
    except OSError:
        pass

    slug = sanitize_safe_name(exam.name, fallback=f'ky_thi_{exam.pk}', max_len=48)
    date_tag = (exam.exam_date or timezone.localdate()).strftime('%Y%m%d')

    docx_name = f'De_Thi_{slug}_{date_tag}.docx'
    pdf_name = f'De_Thi_{slug}_{date_tag}.pdf'
    ed_docx_name = f'Dap_An_{slug}_{date_tag}.docx'
    ed_pdf_name = f'Dap_An_{slug}_{date_tag}.pdf'
    paper_zip_name = f'Goi_Phat_De_{slug}_{date_tag}.zip'
    full_zip_name = f'Goi_Hoi_Dong_{slug}_{date_tag}.zip'

    docx_path = os.path.join(pkg_dir, docx_name)
    pdf_path = os.path.join(pkg_dir, pdf_name)
    ed_docx_path = os.path.join(pkg_dir, ed_docx_name)
    ed_pdf_path = os.path.join(pkg_dir, ed_pdf_name)
    paper_zip_path = os.path.join(pkg_dir, paper_zip_name)
    full_zip_path = os.path.join(pkg_dir, full_zip_name)

    readme_lines = [
        f'GÓI ĐỀ THI & CHẤM BÀI OFFLINE - {paper.effective_exam_title}',
        f'Đơn vị chủ quản : {paper.governing_org}',
        f'Đơn vị trực thuộc: {paper.subordinate_org}',
        f'Môn thi          : {paper.subject_name}',
        f'Thời gian làm bài: {paper.duration_text}',
        f'Ngày xuất gói    : {timezone.localtime(timezone.now()).strftime("%d/%m/%Y %H:%M:%S")}',
        f'Người đóng gói   : {actor.username if actor else "system"}',
        f'Mã hóa bảo vệ    : {"AES-256 (ZIP + Word .docx + PDF .pdf)" if zip_password else "Không mã hóa"}',
        '',
        '=== TỔNG QUAN DANH SÁCH BÀI THI ===',
    ]

    try:
        # 1. Build Exam Paper DOCX & PDF
        set_build_progress(exam_id, 15, 'Đang tạo file đề Word (.docx) với công thức toán OMML...')
        build_voi_docx(paper, exam_problems, docx_path, is_editorial=False)

        set_build_progress(exam_id, 30, 'Đang xuất file đề PDF (.pdf)...')
        pdf_engine = build_voi_pdf(paper, exam_problems, docx_path, pdf_path, is_editorial=False)

        # 2. Optional Editorial DOCX & PDF
        has_editorial_docs = False
        if paper.include_editorial:
            any_sol = any(
                getattr(ep.problem, 'solution', None)
                and (ep.problem.solution.content or '').strip()
                for ep in exam_problems
            )
            if any_sol:
                set_build_progress(exam_id, 42, 'Đang tạo file Đáp án & Hướng dẫn giải (Word + PDF)...')
                build_voi_docx(paper, exam_problems, ed_docx_path, is_editorial=True)
                build_voi_pdf(paper, exam_problems, ed_docx_path, ed_pdf_path, is_editorial=True)
                has_editorial_docs = True

        # 2b. If password provided, encrypt standalone Word (.docx) and PDF (.pdf) with AES-256
        #     (performed AFTER LibreOffice DOCX->PDF conversion so conversion reads plaintext)
        if zip_password:
            set_build_progress(exam_id, 47, 'Đang gắn mật khẩu bảo vệ AES-256 cho file Word (.docx) và PDF...')
            encrypt_pdf_file(pdf_path, zip_password)
            encrypt_docx_file(docx_path, zip_password)
            if has_editorial_docs:
                encrypt_pdf_file(ed_pdf_path, zip_password)
                encrypt_docx_file(ed_docx_path, zip_password)

        # 3. Build Paper-Only ZIP (safe for printing room - contains ONLY exam paper Word + PDF)
        set_build_progress(exam_id, 50, 'Đang nén Gói Phát đề (chỉ Word + PDF đề thi)...')
        with _open_zip_writer(paper_zip_path, password=zip_password) as pzf:
            pzf.write(docx_path, arcname=f'01_De_Thi/{docx_name}')
            pzf.write(pdf_path, arcname=f'01_De_Thi/{pdf_name}')

        # 4. Build Full Council ZIP
        set_build_progress(exam_id, 58, 'Đang đóng gói Gói Hội đồng (Đề + Code chuẩn + Bộ test)...')
        bytes_counter = [0]
        max_bytes = getattr(settings, 'OFFLINE_EXAM_MAX_PACKAGE_BYTES', DEFAULT_MAX_PACKAGE_BYTES)
        total_probs = len(exam_problems)
        total_tests_packed = 0
        total_codes_packed = 0

        with _open_zip_writer(full_zip_path, password=zip_password) as fzf:
            fzf.write(docx_path, arcname=f'01_De_Thi/{docx_name}')
            fzf.write(pdf_path, arcname=f'01_De_Thi/{pdf_name}')
            if has_editorial_docs:
                fzf.write(ed_docx_path, arcname=f'01_De_Thi/{ed_docx_name}')
                fzf.write(ed_pdf_path, arcname=f'01_De_Thi/{ed_pdf_name}')

            for idx, ep in enumerate(exam_problems, start=1):
                pct = 58 + int((idx - 1) / max(1, total_probs) * 36)
                safe_code = sanitize_safe_name(ep.effective_code_upper, fallback=f'BAI_{idx}')
                set_build_progress(exam_id, pct, f'Đang đóng gói bài {idx}/{total_probs}: {safe_code}...')

                code_note = 'Không đóng gói'
                if paper.include_reference_code:
                    best_sub = pick_best_ac_submission(ep)
                    if best_sub and hasattr(best_sub, 'source'):
                        src_code = best_sub.source.source or ''
                        ext = _guess_extension_for_submission(best_sub)
                        if paper.sync_code_freopen and ext in ('cpp', 'cc', 'cxx', 'c'):
                            src_code = _inject_cpp_freopen_if_needed(
                                src_code, ep.effective_input_file, ep.effective_output_file
                            )
                        fzf.writestr(f'02_Code_Chuan/{safe_code}.{ext}', src_code.encode('utf-8'))
                        total_codes_packed += 1
                        code_note = (
                            f'{safe_code}.{ext} (CSOJ Sub #{best_sub.id}, '
                            f'user={best_sub.user.username}, lang={best_sub.language.key})'
                        )
                    else:
                        code_note = 'CẢNH BÁO: Không tìm thấy bài nộp 100% AC'

                test_note = 'Không đóng gói'
                if paper.include_testcases:
                    packed_cnt, missing_cnt, src_info = _pack_problem_testcases(
                        fzf,
                        ep,
                        folder_prefix=paper.test_folder_prefix,
                        index_digits=paper.test_index_digits,
                        bytes_counter=bytes_counter,
                        max_bytes=max_bytes,
                    )
                    total_tests_packed += packed_cnt
                    test_note = f'{packed_cnt} test'
                    if missing_cnt:
                        test_note += f' (thiếu {missing_cnt})'
                    test_note += f' [{src_info}]'

                readme_lines.append(
                    f'Bài {idx}: [{safe_code}] {ep.effective_title} | Điểm: {format_vn_points(ep.max_points)} | '
                    f'I/O: {ep.effective_input_file} / {ep.effective_output_file} | '
                    f'TL: {format_vn_time(ep.effective_time_limit)} | ML: {ep.effective_memory_mb} MB'
                )
                readme_lines.append(f'   - Code chuẩn: {code_note}')
                readme_lines.append(f'   - Bộ test   : {test_note}')

            readme_lines.extend([
                '',
                f'Tổng kết: {total_probs} bài, {total_codes_packed}/{total_probs} code chuẩn 100%, {total_tests_packed} bộ test.',
                f'Engine xuất PDF: {pdf_engine}.',
            ])
            fzf.writestr('README_ThongTinDe.txt', '\n'.join(readme_lines).encode('utf-8'))

        # 5. Update paper metadata
        summary_msg = (
            f'Đóng gói thành công {total_probs} bài ({total_codes_packed} code chuẩn 100%, '
            f'{total_tests_packed} test, PDF engine: {pdf_engine}'
            f'{", đã gắn mật khẩu AES-256 cho ZIP + Word + PDF" if zip_password else ""}).'
        )
        paper.last_build_status = OfflineExamPaper.BUILD_SUCCESS
        paper.last_build_message = summary_msg
        paper.last_build_at = timezone.now()
        paper.last_build_by = actor
        paper.last_full_zip_name = full_zip_name
        paper.last_full_zip_size = os.path.getsize(full_zip_path)
        paper.last_full_zip_encrypted = bool(zip_password)
        paper.last_paper_zip_name = paper_zip_name
        paper.last_paper_zip_size = os.path.getsize(paper_zip_path)
        paper.last_docx_name = docx_name
        paper.last_pdf_name = pdf_name
        paper.last_pdf_engine = pdf_engine
        paper.save(
            update_fields=[
                'last_build_status',
                'last_build_message',
                'last_build_at',
                'last_build_by',
                'last_full_zip_name',
                'last_full_zip_size',
                'last_full_zip_encrypted',
                'last_paper_zip_name',
                'last_paper_zip_size',
                'last_docx_name',
                'last_pdf_name',
                'last_pdf_engine',
                'updated_at',
            ]
        )

        OfflineExamPackageLog.objects.create(
            exam=exam,
            action=OfflineExamPackageLog.ACT_BUILD_OK,
            actor=actor,
            detail=summary_msg,
        )
        set_build_progress(exam_id, 100, 'Hoàn tất đóng gói!', status='SUCCESS', message=summary_msg)
        return {
            'full_zip_path': full_zip_path,
            'paper_zip_path': paper_zip_path,
            'docx_path': docx_path,
            'pdf_path': pdf_path,
            'pdf_engine': pdf_engine,
            'total_codes': total_codes_packed,
            'total_tests': total_tests_packed,
        }

    except Exception as exc:
        err_msg = f'Lỗi đóng gói: {exc}'
        paper.last_build_status = OfflineExamPaper.BUILD_FAILED
        paper.last_build_message = err_msg[:1500]
        paper.save(update_fields=['last_build_status', 'last_build_message', 'updated_at'])
        OfflineExamPackageLog.objects.create(
            exam=exam,
            action=OfflineExamPackageLog.ACT_BUILD_FAIL,
            actor=actor,
            detail=err_msg[:1500],
        )
        set_build_progress(exam_id, 100, 'Đóng gói thất bại', status='FAILED', message=err_msg[:500])
        raise
