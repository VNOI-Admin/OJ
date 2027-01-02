import os
import posixpath
import stat
import unicodedata
import zipfile
from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from judge.models import Language
from offline_judge.models import OfflineExam, OfflineExamProblem, OfflineStudent, OfflineSubmission

# Security limits (Zip Bomb protection)
MAX_ZIP_FILES = 20000
MAX_TOTAL_UNCOMPRESSED_BYTES = 500 * 1024 * 1024  # 500 MB
MAX_SINGLE_FILE_BYTES = 5 * 1024 * 1024  # 5 MB hard read limit
MAX_SOURCE_CHARS = 65536  # judge.SubmissionSource.source max_length

# Junk directories / filenames / extensions to filter out automatically
JUNK_DIR_NAMES = {
    '__macosx',
    '.git',
    '.svn',
    '.hg',
    '.vscode',
    '.idea',
    '__pycache__',
    'node_modules',
    'bin',
    'obj',
    'debug',
    'release',
    '.vs',
}

JUNK_FILE_NAMES = {
    '.ds_store',
    'thumbs.db',
    'desktop.ini',
}

JUNK_EXTENSIONS = {
    '.exe', '.o', '.obj', '.out', '.inp', '.in', '.ans', '.res', '.log',
    '.class', '.jar', '.pyc', '.pyo', '.pyd', '.dll', '.so', '.dylib',
    '.bin', '.bak', '.tmp', '.swp', '.swo', '.orig',
    '.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.ico', '.svg', '.webp',
    '.cbp', '.layout', '.depend', '.dev', '.sln', '.vcxproj', '.vcproj',
    '.tpu', '.ppu', '.dcu', '.a', '.lib', '.pdb', '.ilk', '.suo', '.user',
}


class ZipImportError(Exception):
    """Raised when an uploaded archive is invalid or fails security checks."""


def decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Fix Vietnamese filename encoding issues (UTF-8 / CP437 / CP1258 / macOS NFD)."""
    name = info.filename
    if (info.flag_bits & 0x800) == 0:
        try:
            raw_bytes = name.encode('cp437')
        except UnicodeEncodeError:
            raw_bytes = None
        if raw_bytes is not None:
            for enc in ('utf-8', 'cp1258', 'cp1252'):
                try:
                    name = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
    # Normalize slashes and Unicode NFC (fixes macOS decomposed Vietnamese diacritics)
    name = name.replace('\\', '/')
    name = unicodedata.normalize('NFC', name)
    return name


def sanitize_zip_parts(raw_path: str):
    """
    Validate a normalized ZIP entry path against Zip Slip.
    Returns a list of clean path segments, or raises ZipImportError if malicious.
    """
    if not raw_path or '\x00' in raw_path:
        raise ZipImportError(f'Đường dẫn file không hợp lệ trong ZIP: {raw_path!r}')

    if raw_path.startswith('/') or (len(raw_path) >= 2 and raw_path[1] == ':'):
        raise ZipImportError(f'Phát hiện đường dẫn tuyệt đối nguy hiểm (Zip Slip): {raw_path}')

    normalized = posixpath.normpath(raw_path)
    if normalized in ('.', '') or normalized.startswith('../') or normalized == '..':
        raise ZipImportError(f'Phát hiện đường dẫn thoát thư mục (Zip Slip): {raw_path}')

    parts = [p.strip() for p in normalized.split('/') if p and p != '.']
    for part in parts:
        if part == '..' or part.startswith('/') or ':' in part:
            raise ZipImportError(f'Phát hiện thành phần đường dẫn không an toàn: {raw_path}')
    return parts


def is_junk_entry(parts) -> bool:
    """Return True if path segments represent a junk/system/build artifact."""
    if not parts:
        return True
    for seg in parts[:-1]:
        if seg.lower() in JUNK_DIR_NAMES:
            return True
    filename = parts[-1]
    lower_name = filename.lower()
    if lower_name in JUNK_FILE_NAMES or lower_name.startswith('._') or lower_name.startswith('~$'):
        return True
    _, ext = os.path.splitext(lower_name)
    if ext in JUNK_EXTENSIONS:
        return True
    return False


def is_symlink_zipinfo(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def decode_source_bytes(raw_bytes: bytes):
    """
    Safely decode raw source file bytes.
    Returns (source_text, error_note). If error_note is non-empty, source should be marked EMPTY_OR_ERROR.
    """
    if not raw_bytes:
        return '', 'File mã nguồn rỗng (0 bytes).'

    if len(raw_bytes) > MAX_SINGLE_FILE_BYTES:
        return '', f'File quá lớn ({len(raw_bytes) // 1024} KB, giới hạn đọc {MAX_SINGLE_FILE_BYTES // 1024} KB).'

    # Detect binary file via null byte check
    if b'\x00' in raw_bytes[:8192]:
        return '', 'File nhị phân (không phải mã nguồn văn bản).'

    text = None
    for enc in ('utf-8-sig', 'utf-8', 'cp1258', 'latin-1'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue

    if text is None:
        return '', 'Không thể giải mã ký tự file mã nguồn.'

    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if not text.strip():
        return '', 'File chỉ chứa khoảng trắng / nội dung rỗng.'

    if len(text) > MAX_SOURCE_CHARS:
        return text[:MAX_SOURCE_CHARS], f'Mã nguồn vượt quá giới hạn {MAX_SOURCE_CHARS} ký tự của CSOJ.'

    return text, ''


def extract_file_stem_and_ext(filename: str):
    base = os.path.basename(filename)
    stem, ext = os.path.splitext(base)
    return stem.strip(), ext.strip().lower()


def build_exam_lookup_maps(exam: OfflineExam):
    """Build lookup maps for matching problem codes and file extensions."""
    problem_map = {}
    for ep in exam.exam_problems.select_related('problem').prefetch_related('problem__allowed_languages'):
        problem_map[ep.effective_code_upper] = ep
        # Also allow matching by CSOJ problem.code if custom_code is different
        prob_code_upper = ep.problem.code.strip().upper()
        if prob_code_upper not in problem_map:
            problem_map[prob_code_upper] = ep

    ext_to_lang_key = exam.get_normalized_ext_mapping()
    lang_keys = set(ext_to_lang_key.values())
    lang_by_key = {
        lang.key: lang
        for lang in Language.objects.filter(key__in=lang_keys, is_disabled=False)
    }
    ext_to_lang = {
        ext: lang_by_key[key]
        for ext, key in ext_to_lang_key.items()
        if key in lang_by_key
    }
    return problem_map, ext_to_lang


def check_language_allowed_on_problem(exam_problem: OfflineExamProblem, language: Language) -> str:
    """Return a warning note if language is not enabled on the underlying CSOJ problem."""
    if not exam_problem or not language:
        return ''
    allowed_ids = set(exam_problem.problem.allowed_languages.values_list('id', flat=True))
    if allowed_ids and language.id not in allowed_ids:
        return f'Cảnh báo: Ngôn ngữ {language.key} chưa được bật trong danh sách ngôn ngữ của bài {exam_problem.problem.code}.'
    return ''


def reconcile_student_problem_duplicates(exam: OfflineExam, student_id: int, exam_problem_id: int):
    """
    Ensure duplicate detection is accurate for a (student, exam_problem) pair.
    - Non-error submissions (match_status != EMPTY_OR_ERROR) are grouped:
      * If count == 1: status = MATCHED, is_active = True.
      * If count >= 2:
          - If user already resolved one (exactly 1 is MATCHED & is_active=True and others DUPLICATE & is_active=False), keep that resolution!
          - Otherwise mark all in group as DUPLICATE; keep 1 active (preferring judged one) so admin sees the conflict clearly.
    """
    if not exam_problem_id:
        return

    subs = list(
        OfflineSubmission.objects.filter(
            exam=exam,
            student_id=student_id,
            exam_problem_id=exam_problem_id,
        )
        .exclude(match_status=OfflineSubmission.MATCH_EMPTY_OR_ERROR)
        .order_by('-dmoj_submission_id', '-is_active', 'id')
    )
    if not subs:
        return

    if len(subs) == 1:
        sub = subs[0]
        changed = False
        if sub.match_status != OfflineSubmission.MATCH_MATCHED:
            sub.match_status = OfflineSubmission.MATCH_MATCHED
            changed = True
        if not sub.is_active:
            sub.is_active = True
            changed = True
        if changed:
            sub.save(update_fields=['match_status', 'is_active', 'updated_at'])
        return

    # Multiple candidates exist
    active_matched = [
        s for s in subs
        if s.match_status == OfflineSubmission.MATCH_MATCHED and s.is_active
    ]
    if len(active_matched) == 1 and all(
        (s.pk == active_matched[0].pk) or (s.match_status == OfflineSubmission.MATCH_DUPLICATE and not s.is_active)
        for s in subs
    ):
        # Already explicitly resolved by admin
        return

    # Otherwise flag all as DUPLICATE, keeping the best single candidate active
    primary_pk = subs[0].pk
    for s in subs:
        new_active = (s.pk == primary_pk)
        if s.match_status != OfflineSubmission.MATCH_DUPLICATE or s.is_active != new_active:
            s.match_status = OfflineSubmission.MATCH_DUPLICATE
            s.is_active = new_active
            s.save(update_fields=['match_status', 'is_active', 'updated_at'])


def import_exam_zip(exam: OfflineExam, uploaded_file, skip_judged: bool = True):
    """
    Safely extract and import student submissions from an uploaded ZIP archive.
    Supports incremental uploads without overwriting previously judged submissions.
    Returns a summary dict with counts.
    """
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED), không thể tải lên thêm bài thi.')

    temp_root = exam.get_temp_storage_dir()
    uploads_dir = os.path.join(temp_root, 'uploads')
    extracted_root = os.path.join(temp_root, 'extracted')
    os.makedirs(uploads_dir, exist_ok=True)
    os.makedirs(extracted_root, exist_ok=True)

    timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
    safe_zip_name = f'upload_{timestamp}_{os.path.basename(uploaded_file.name)}'
    saved_zip_path = os.path.join(uploads_dir, safe_zip_name)

    with open(saved_zip_path, 'wb') as dest:
        for chunk in uploaded_file.chunks():
            dest.write(chunk)

    if not zipfile.is_zipfile(saved_zip_path):
        try:
            os.remove(saved_zip_path)
        except OSError:
            pass
        raise ZipImportError('File tải lên không phải là định dạng nén .zip hợp lệ.')

    stats = {
        'students_created': 0,
        'submissions_created': 0,
        'submissions_updated': 0,
        'skipped_existing': 0,
        'junk_filtered': 0,
        'matched': 0,
        'unmatched': 0,
        'duplicates': 0,
        'errors': 0,
        'stripped_root': '',
    }

    valid_entries = []  # list of (ZipInfo, parts)
    total_uncompressed = 0

    with zipfile.ZipFile(saved_zip_path, 'r') as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_FILES:
            raise ZipImportError(f'File ZIP chứa quá nhiều mục ({len(infos)} > {MAX_ZIP_FILES}).')

        for info in infos:
            if info.is_dir():
                continue
            if is_symlink_zipinfo(info):
                stats['junk_filtered'] += 1
                continue

            decoded_name = decode_zip_filename(info)
            parts = sanitize_zip_parts(decoded_name)

            if is_junk_entry(parts):
                stats['junk_filtered'] += 1
                continue

            total_uncompressed += info.file_size
            if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
                raise ZipImportError(
                    f'Tổng dung lượng giải nén vượt quá giới hạn an toàn ({MAX_TOTAL_UNCOMPRESSED_BYTES // (1024 * 1024)} MB).'
                )

            valid_entries.append((info, parts))

        if not valid_entries:
            raise ZipImportError('File ZIP không chứa file bài làm hợp lệ nào sau khi lọc file rác.')

        # Auto-strip outer wrapper folder(s) if ALL valid entries share a single top directory
        # and every entry still has at least [student_folder, filename] beneath it (depth >= 3).
        stripped_wrappers = []
        while valid_entries:
            top_dirs = {parts[0] for _, parts in valid_entries}
            min_depth = min(len(parts) for _, parts in valid_entries)
            if len(top_dirs) == 1 and min_depth >= 3:
                wrapper = next(iter(top_dirs))
                stripped_wrappers.append(wrapper)
                valid_entries = [(info, parts[1:]) for info, parts in valid_entries]
            else:
                break
        if stripped_wrappers:
            stats['stripped_root'] = '/'.join(stripped_wrappers)

        problem_map, ext_to_lang = build_exam_lookup_maps(exam)
        extract_batch_dir = os.path.join(extracted_root, f'batch_{timestamp}')
        os.makedirs(extract_batch_dir, exist_ok=True)
        real_batch_dir = os.path.realpath(extract_batch_dir)

        affected_pairs = set()

        with transaction.atomic():
            existing_students = {
                s.folder_name: s for s in OfflineStudent.objects.filter(exam=exam)
            }
            existing_subs = {
                (sub.student_id, sub.original_filename): sub
                for sub in OfflineSubmission.objects.filter(exam=exam)
            }

            for info, parts in valid_entries:
                if len(parts) == 1:
                    # File sitting directly at root without a student folder
                    student_folder = '_UNGROUPED_'
                    rel_filename = parts[0]
                else:
                    student_folder = parts[0]
                    # Preserve subfolder prefix only if nested beyond student_folder/file
                    rel_filename = '/'.join(parts[1:])

                # Truncate overly long names safely
                student_folder_db = student_folder[:255]
                rel_filename_db = rel_filename[:255]

                student = existing_students.get(student_folder_db)
                if student is None:
                    student = OfflineStudent.objects.create(
                        exam=exam,
                        folder_name=student_folder_db,
                    )
                    existing_students[student_folder_db] = student
                    stats['students_created'] += 1

                # Extract safely to disk inside real_batch_dir
                dest_path = os.path.join(extract_batch_dir, student_folder_db, *parts[1:] if len(parts) > 1 else parts)
                real_dest = os.path.realpath(dest_path)
                if not (real_dest == real_batch_dir or real_dest.startswith(real_batch_dir + os.sep)):
                    raise ZipImportError(f'Phát hiện đường dẫn giải nén thoát thư mục: {rel_filename}')

                raw_bytes = zf.read(info)
                os.makedirs(os.path.dirname(real_dest), exist_ok=True)
                with open(real_dest, 'wb') as out_f:
                    out_f.write(raw_bytes)

                source_text, decode_err = decode_source_bytes(raw_bytes)
                stem, ext = extract_file_stem_and_ext(rel_filename_db)
                language = ext_to_lang.get(ext)
                exam_problem = problem_map.get(stem.upper())

                error_notes = []
                if decode_err:
                    match_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
                    is_active = False
                    error_notes.append(decode_err)
                elif language is None:
                    match_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
                    is_active = False
                    error_notes.append(f'Đuôi file "{ext or "(không có)"}" chưa được ánh xạ ngôn ngữ.')
                elif exam_problem is None:
                    match_status = OfflineSubmission.MATCH_UNMATCHED
                    is_active = True
                    error_notes.append(f'Không tìm thấy bài khớp với tên "{stem}".')
                else:
                    match_status = OfflineSubmission.MATCH_MATCHED
                    is_active = True
                    lang_warn = check_language_allowed_on_problem(exam_problem, language)
                    if lang_warn:
                        error_notes.append(lang_warn)

                error_note_str = ' '.join(error_notes)[:255]

                existing = existing_subs.get((student.pk, rel_filename_db))
                if existing is not None:
                    # Incremental upload safety: NEVER overwrite previously judged submissions when skip_judged=True
                    if skip_judged and existing.dmoj_submission_id is not None:
                        stats['skipped_existing'] += 1
                        continue
                    if existing.source_code == source_text and existing.match_status == match_status:
                        stats['skipped_existing'] += 1
                        continue

                    new_ep_id = exam_problem.pk if exam_problem else None
                    new_lang_id = language.pk if language else None
                    content_or_target_changed = (
                        existing.source_code != source_text
                        or existing.exam_problem_id != new_ep_id
                        or existing.language_id != new_lang_id
                    )

                    existing.file_path = real_dest
                    existing.source_code = source_text
                    existing.language = language
                    existing.exam_problem = exam_problem
                    existing.match_status = match_status
                    existing.error_note = error_note_str
                    existing.is_active = is_active
                    update_fields = [
                        'file_path', 'source_code', 'language', 'exam_problem',
                        'match_status', 'error_note', 'is_active', 'updated_at',
                    ]
                    if content_or_target_changed and (existing.dmoj_submission_id is not None or existing.score != 0.0):
                        existing.dmoj_submission = None
                        existing.score = 0.0
                        update_fields.extend(['dmoj_submission', 'score'])
                    existing.save(update_fields=update_fields)
                    stats['submissions_updated'] += 1
                    if exam_problem:
                        affected_pairs.add((student.pk, exam_problem.pk))
                else:
                    sub = OfflineSubmission.objects.create(
                        exam=exam,
                        student=student,
                        exam_problem=exam_problem,
                        original_filename=rel_filename_db,
                        file_path=real_dest,
                        source_code=source_text,
                        language=language,
                        match_status=match_status,
                        error_note=error_note_str,
                        is_active=is_active,
                    )
                    existing_subs[(student.pk, rel_filename_db)] = sub
                    stats['submissions_created'] += 1
                    if exam_problem:
                        affected_pairs.add((student.pk, exam_problem.pk))

            # Reconcile duplicates for every touched (student, exam_problem) pair
            for student_id, ep_id in affected_pairs:
                reconcile_student_problem_duplicates(exam, student_id, ep_id)

    # Refresh status counts across exam for display
    stats['matched'] = OfflineSubmission.objects.filter(exam=exam, match_status=OfflineSubmission.MATCH_MATCHED).count()
    stats['unmatched'] = OfflineSubmission.objects.filter(exam=exam, match_status=OfflineSubmission.MATCH_UNMATCHED).count()
    stats['duplicates'] = OfflineSubmission.objects.filter(exam=exam, match_status=OfflineSubmission.MATCH_DUPLICATE).count()
    stats['errors'] = OfflineSubmission.objects.filter(exam=exam, match_status=OfflineSubmission.MATCH_EMPTY_OR_ERROR).count()
    return stats


def remap_single_submission(
    sub: OfflineSubmission,
    exam_problem_id=None,
    language_id=None,
):
    """
    Update exam_problem and/or language for a single OfflineSubmission,
    recalculating match_status and reconciling duplicates cleanly.
    """
    exam = sub.exam
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED).')

    old_ep_id = sub.exam_problem_id
    old_lang_id = sub.language_id

    if exam_problem_id is not None:
        if exam_problem_id == '' or exam_problem_id == 0:
            sub.exam_problem = None
        else:
            sub.exam_problem = OfflineExamProblem.objects.get(pk=int(exam_problem_id), exam=exam)

    if language_id is not None:
        if language_id == '' or language_id == 0:
            sub.language = None
        else:
            sub.language = Language.objects.get(pk=int(language_id), is_disabled=False)

    # Re-evaluate status
    if not sub.source_code or not sub.source_code.strip():
        sub.match_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
        sub.is_active = False
        sub.error_note = sub.error_note or 'File mã nguồn rỗng.'
    elif len(sub.source_code) > MAX_SOURCE_CHARS:
        sub.match_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
        sub.is_active = False
        sub.error_note = f'Mã nguồn vượt quá giới hạn {MAX_SOURCE_CHARS} ký tự của CSOJ.'
    elif sub.language is None:
        sub.match_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
        sub.is_active = False
        sub.error_note = 'Chưa chọn ngôn ngữ chấm.'
    elif sub.exam_problem is None:
        sub.match_status = OfflineSubmission.MATCH_UNMATCHED
        sub.is_active = True
        stem, _ = extract_file_stem_and_ext(sub.original_filename)
        sub.error_note = f'Chưa ánh xạ bài thi cho file "{stem}".'
    else:
        sub.match_status = OfflineSubmission.MATCH_MATCHED
        sub.is_active = True
        sub.error_note = check_language_allowed_on_problem(sub.exam_problem, sub.language)[:255]

    update_fields = ['exam_problem', 'language', 'match_status', 'error_note', 'is_active', 'updated_at']
    target_changed = (
        sub.exam_problem_id != old_ep_id
        or sub.language_id != old_lang_id
        or sub.match_status == OfflineSubmission.MATCH_EMPTY_OR_ERROR
    )
    if target_changed and (sub.dmoj_submission_id is not None or sub.score != 0.0):
        # Clear stale judging result; historical records remain intact in OfflineJudgeHistory
        sub.dmoj_submission = None
        sub.score = 0.0
        update_fields.extend(['dmoj_submission', 'score'])

    with transaction.atomic():
        sub.save(update_fields=update_fields)
        if old_ep_id and old_ep_id != sub.exam_problem_id:
            reconcile_student_problem_duplicates(exam, sub.student_id, old_ep_id)
        if sub.exam_problem_id:
            reconcile_student_problem_duplicates(exam, sub.student_id, sub.exam_problem_id)

    sub.refresh_from_db()
    return sub


def batch_remap_submissions(exam: OfflineExam, source_stem: str, target_exam_problem: OfflineExamProblem, include_matched: bool = False):
    """
    Batch remap all submissions in `exam` whose filename stem matches `source_stem` (case-insensitive)
    to `target_exam_problem`.
    Returns count of updated submissions.
    """
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED).')

    clean_stem = source_stem.strip().upper()
    if not clean_stem:
        raise ZipImportError('Vui lòng nhập tên bài nguồn cần ánh xạ lại.')

    qs = OfflineSubmission.objects.filter(exam=exam).exclude(match_status=OfflineSubmission.MATCH_EMPTY_OR_ERROR)
    if not include_matched:
        qs = qs.filter(match_status=OfflineSubmission.MATCH_UNMATCHED)

    updated = 0
    affected_pairs = set()

    with transaction.atomic():
        for sub in qs.select_related('language'):
            stem, _ = extract_file_stem_and_ext(sub.original_filename)
            if stem.upper() != clean_stem:
                continue
            old_ep_id = sub.exam_problem_id
            sub.exam_problem = target_exam_problem
            if sub.language is not None and sub.source_code.strip():
                sub.match_status = OfflineSubmission.MATCH_MATCHED
                sub.is_active = True
                sub.error_note = check_language_allowed_on_problem(target_exam_problem, sub.language)[:255]
            update_fields = ['exam_problem', 'match_status', 'error_note', 'is_active', 'updated_at']
            if old_ep_id != target_exam_problem.pk and (sub.dmoj_submission_id is not None or sub.score != 0.0):
                sub.dmoj_submission = None
                sub.score = 0.0
                update_fields.extend(['dmoj_submission', 'score'])
            sub.save(update_fields=update_fields)
            updated += 1
            if old_ep_id:
                affected_pairs.add((sub.student_id, old_ep_id))
            affected_pairs.add((sub.student_id, target_exam_problem.pk))

        for student_id, ep_id in affected_pairs:
            reconcile_student_problem_duplicates(exam, student_id, ep_id)

    return updated


def select_primary_submission(sub: OfflineSubmission):
    """
    Designate `sub` as the single primary (active, MATCHED) file for its (student, exam_problem),
    marking sibling duplicates as DUPLICATE & is_active=False.
    """
    exam = sub.exam
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED).')
    if not sub.exam_problem_id:
        raise ZipImportError('Bài nộp chưa được ánh xạ vào bài thi nào.')
    if sub.match_status == OfflineSubmission.MATCH_EMPTY_OR_ERROR:
        raise ZipImportError('Không thể chọn file rỗng/lỗi làm file chính.')

    with transaction.atomic():
        siblings = OfflineSubmission.objects.filter(
            exam=exam,
            student_id=sub.student_id,
            exam_problem_id=sub.exam_problem_id,
        ).exclude(pk=sub.pk).exclude(match_status=OfflineSubmission.MATCH_EMPTY_OR_ERROR)
        siblings.update(
            is_active=False,
            match_status=OfflineSubmission.MATCH_DUPLICATE,
            updated_at=timezone.now(),
        )
        sub.is_active = True
        sub.match_status = OfflineSubmission.MATCH_MATCHED
        sub.error_note = check_language_allowed_on_problem(sub.exam_problem, sub.language)[:255]
        sub.save(update_fields=['is_active', 'match_status', 'error_note', 'updated_at'])


def rematch_exam_submissions(exam: OfflineExam):
    """
    Re-run automatic filename & extension matching on all unjudged submissions in `exam`.
    Useful after admin modifies custom_code or ext_mapping.
    """
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED).')

    problem_map, ext_to_lang = build_exam_lookup_maps(exam)
    updated = 0
    affected_pairs = set()

    with transaction.atomic():
        for sub in OfflineSubmission.objects.filter(exam=exam, dmoj_submission__isnull=True):
            old_ep_id = sub.exam_problem_id
            if not sub.source_code or not sub.source_code.strip():
                continue
            if len(sub.source_code) > MAX_SOURCE_CHARS:
                continue

            stem, ext = extract_file_stem_and_ext(sub.original_filename)
            lang = ext_to_lang.get(ext) or sub.language
            ep = problem_map.get(stem.upper())

            new_status = sub.match_status
            new_active = sub.is_active
            new_note = ''

            if lang is None:
                new_status = OfflineSubmission.MATCH_EMPTY_OR_ERROR
                new_active = False
                new_note = f'Đuôi file "{ext or "(không có)"}" chưa được ánh xạ ngôn ngữ.'
            elif ep is None:
                new_status = OfflineSubmission.MATCH_UNMATCHED
                new_active = True
                new_note = f'Không tìm thấy bài khớp với tên "{stem}".'
            else:
                new_status = OfflineSubmission.MATCH_MATCHED
                new_active = True
                new_note = check_language_allowed_on_problem(ep, lang)[:255]

            if (
                sub.exam_problem_id != (ep.pk if ep else None)
                or sub.language_id != (lang.pk if lang else None)
                or sub.match_status != new_status
                or sub.error_note != new_note
            ):
                sub.exam_problem = ep
                sub.language = lang
                sub.match_status = new_status
                sub.is_active = new_active
                sub.error_note = new_note
                sub.save(update_fields=['exam_problem', 'language', 'match_status', 'is_active', 'error_note', 'updated_at'])
                updated += 1
                if old_ep_id:
                    affected_pairs.add((sub.student_id, old_ep_id))
                if ep:
                    affected_pairs.add((sub.student_id, ep.pk))

        for student_id, ep_id in affected_pairs:
            reconcile_student_problem_duplicates(exam, student_id, ep_id)

    return updated


def delete_offline_submissions(exam: OfflineExam, submission_ids):
    """Delete specified OfflineSubmissions (skipping locked exams) and reconcile remaining duplicates."""
    if exam.is_locked:
        raise ZipImportError('Kỳ thi đang bị khóa (LOCKED).')

    subs = list(OfflineSubmission.objects.filter(exam=exam, pk__in=submission_ids))
    if not subs:
        return 0

    affected_pairs = {(s.student_id, s.exam_problem_id) for s in subs if s.exam_problem_id}
    count = len(subs)
    with transaction.atomic():
        OfflineSubmission.objects.filter(exam=exam, pk__in=[s.pk for s in subs]).delete()
        for student_id, ep_id in affected_pairs:
            reconcile_student_problem_duplicates(exam, student_id, ep_id)
    return count
