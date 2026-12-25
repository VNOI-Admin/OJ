"""Multi-format Student Submission Review engine (PDF, DOCX/PPTX->PDF, HTML Web+Code, ZIP Web+Code, Images, Code)."""

import logging
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile

from django.core.exceptions import ValidationError
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.urls import reverse

from lms.permissions import get_profile, is_class_staff
from lms.services.storage import (
    DANGEROUS_STUDENT_ZIP_EXTS,
    MAX_HTML_AI_SINGLE_FILE_BYTES,
    MAX_ZIP_DEPTH,
    get_private_storage_root,
    safe_resolve_private_path,
)

logger = logging.getLogger(__name__)

OFFICE_EXTS = {'.docx', '.doc', '.pptx', '.ppt'}
HTML_EXTS = {'.html', '.htm'}
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
CODE_EXTS = {
    '.py', '.cpp', '.cc', '.c', '.h', '.hpp', '.java',
    '.js', '.mjs', '.ts', '.css', '.scss', '.json', '.xml',
    '.md', '.txt', '.csv', '.sql', '.yaml', '.yml',
}
READABLE_ZIP_CODE_EXTS = HTML_EXTS | CODE_EXTS
SAFE_ZIP_PREVIEW_ASSET_EXTS = READABLE_ZIP_CODE_EXTS | IMAGE_EXTS | {'.svg', '.woff', '.woff2', '.ttf', '.mp3', '.wav', '.ogg', '.m4a', '.aac'}

MAX_CODE_PREVIEW_BYTES = 200 * 1024  # 200 KB per file
MAX_ZIP_PREVIEW_FILES = 200
MAX_ZIP_PREVIEW_TOTAL_BYTES = 40 * 1024 * 1024

_ZIP_SIGNER = TimestampSigner(salt='lms.attempt_zip_preview.v1')
_ZIP_TOKEN_MAX_AGE = 60 * 60 * 4  # 4 hours

_HTML_SNIPPET_RE = re.compile(r'<!doctype\s+html|<html\b|<head\b|<body\b|<(?:div|section|main|canvas|svg|table|form|style|script)\b', re.IGNORECASE)


def sign_attempt_zip_token(attempt_id):
    return _ZIP_SIGNER.sign(str(int(attempt_id)))


def verify_attempt_zip_token(attempt_id, token):
    if not token:
        return False
    try:
        raw = _ZIP_SIGNER.unsign(token, max_age=_ZIP_TOKEN_MAX_AGE)
        return str(raw) == str(int(attempt_id))
    except (BadSignature, SignatureExpired, ValueError):
        return False


def can_view_attempt_submission(user, attempt):
    """Return (allowed: bool, role: 'staff'|'owner'|'peer_reviewer'|'showcase'|None) for an Attempt."""
    if not user or not user.is_authenticated or not attempt:
        return False, None
    profile = get_profile(user)
    classroom = attempt.course_item.classroom
    if classroom and is_class_staff(user, classroom):
        return True, 'staff'
    if profile and attempt.profile_id == profile.id:
        return True, 'owner'
    if profile and attempt.task_group_id:
        from lms.models import CourseItemGroupMember
        if CourseItemGroupMember.objects.filter(group_id=attempt.task_group_id, profile=profile).exists():
            return True, 'teammate'
    if profile:
        from lms.models import ClassEnrollment, PeerReviewAssignment
        if PeerReviewAssignment.objects.filter(submission_attempt=attempt, reviewer=profile).exists():
            return True, 'peer_reviewer'
        # Classroom Project Showcase: active classmates in the SAME classroom can view submitted web projects
        if classroom and attempt.status in ('submitted', 'graded'):
            from lms.services.grading import effective_item_config
            if effective_item_config(attempt.course_item).get('enable_class_showcase'):
                if ClassEnrollment.objects.filter(classroom=classroom, profile=profile, status='active').exists():
                    return True, 'showcase'
    return False, None


def _ensure_office_preview_pdf(attempt, src_abs):
    """Convert student-submitted DOCX/PPTX to cached sibling PDF using isolated LibreOffice headless."""
    parent_dir = os.path.dirname(src_abs)
    stem = os.path.splitext(os.path.basename(src_abs))[0]
    cached_pdf_abs = os.path.join(parent_dir, f'{stem}__preview.pdf')

    if os.path.isfile(cached_pdf_abs) and os.path.getsize(cached_pdf_abs) > 100:
        return cached_pdf_abs, ''

    soffice = shutil.which('soffice') or shutil.which('libreoffice')
    if not soffice:
        return None, 'Máy chủ chưa cài LibreOffice (soffice) để chuyển đổi xem trước PDF.'

    lo_profile = tempfile.mkdtemp(prefix=f'lo_sub_{uuid.uuid4().hex[:8]}_')
    tmp_out = tempfile.mkdtemp(prefix=f'lo_out_{uuid.uuid4().hex[:8]}_')
    try:
        cmd = [
            soffice,
            '--headless',
            '--nologo',
            '--nofirststartwizard',
            f'-env:UserInstallation=file://{lo_profile}',
            '--convert-to',
            'pdf',
            '--outdir',
            tmp_out,
            src_abs,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or f'Exit {proc.returncode}')[:300])
        gen_pdf = os.path.join(tmp_out, f'{stem}.pdf')
        if not os.path.isfile(gen_pdf):
            # Fallback: find any generated .pdf inside tmp_out
            pdfs = [f for f in os.listdir(tmp_out) if f.lower().endswith('.pdf')]
            if not pdfs:
                raise RuntimeError('LibreOffice không sinh được tệp PDF xem trước.')
            gen_pdf = os.path.join(tmp_out, pdfs[0])
        shutil.copy2(gen_pdf, cached_pdf_abs)
        return cached_pdf_abs, ''
    except Exception as exc:
        logger.warning('Office preview conversion failed for Attempt #%s: %s', attempt.id, exc)
        return None, str(exc)
    finally:
        shutil.rmtree(lo_profile, ignore_errors=True)
        shutil.rmtree(tmp_out, ignore_errors=True)


def _extract_docx_fallback_blocks(docx_abs):
    """Extract clean paragraphs & tables from .docx as a graceful fallback if PDF conversion fails."""
    try:
        from docx import Document
        doc = Document(docx_abs)
        blocks = []
        for p in doc.paragraphs:
            txt = (p.text or '').strip()
            if txt:
                blocks.append({'type': 'p', 'text': txt})
        for tbl in doc.tables:
            rows = []
            for row in tbl.rows:
                rows.append([(cell.text or '').strip() for cell in row.cells])
            if rows:
                blocks.append({'type': 'table', 'rows': rows})
        return blocks[:200]
    except Exception:
        return []


def _read_text_file_safe(abs_path):
    try:
        size = os.path.getsize(abs_path)
        truncated = size > MAX_CODE_PREVIEW_BYTES
        with open(abs_path, 'rb') as fh:
            raw = fh.read(MAX_CODE_PREVIEW_BYTES)
        return raw.decode('utf-8', errors='replace'), truncated
    except OSError:
        return '', False


def get_attempt_zip_preview_dir(attempt):
    """Return absolute path of the private cached extraction directory for a student's .zip submission."""
    root = get_private_storage_root()
    return os.path.abspath(os.path.join(root, 'assignments', 'zip_previews', f'att_{attempt.id}'))


def _ensure_zip_extracted(attempt, zip_abs):
    """Safely extract student .zip submission (zip-slip & bomb guarded) into a private preview cache."""
    dest_dir = get_attempt_zip_preview_dir(attempt)
    marker = os.path.join(dest_dir, '.preview_ready')
    if os.path.isfile(marker):
        return dest_dir, ''

    os.makedirs(dest_dir, exist_ok=True)
    total_bytes = 0
    file_count = 0
    try:
        with zipfile.ZipFile(zip_abs, 'r') as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if info.filename.startswith('__MACOSX/') or os.path.basename(info.filename).startswith('._'):
                    continue
                # Reject symlinks
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    continue
                norm = posixpath.normpath(info.filename.replace('\\', '/')).lstrip('/')
                if not norm or norm.startswith('..') or '/../' in f'/{norm}/':
                    continue
                if norm.count('/') > MAX_ZIP_DEPTH:
                    continue
                ext = os.path.splitext(norm)[1].lower()
                if ext in DANGEROUS_STUDENT_ZIP_EXTS or ext not in SAFE_ZIP_PREVIEW_ASSET_EXTS:
                    continue
                file_count += 1
                if file_count > MAX_ZIP_PREVIEW_FILES:
                    break
                if info.file_size > MAX_HTML_AI_SINGLE_FILE_BYTES:
                    continue
                target_abs = os.path.abspath(os.path.join(dest_dir, *norm.split('/')))
                if not target_abs.startswith(dest_dir + os.sep):
                    continue
                os.makedirs(os.path.dirname(target_abs), exist_ok=True)
                with zf.open(info, 'r') as src, open(target_abs, 'wb') as dst:
                    written = 0
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        written += len(chunk)
                        total_bytes += len(chunk)
                        if written > MAX_HTML_AI_SINGLE_FILE_BYTES or total_bytes > MAX_ZIP_PREVIEW_TOTAL_BYTES:
                            raise ValidationError('Gói ZIP vượt quá giới hạn dung lượng giải nén xem trước.')
                        dst.write(chunk)
        with open(marker, 'w', encoding='utf-8') as mf:
            mf.write('ok')
        return dest_dir, ''
    except zipfile.BadZipFile:
        return None, 'Tệp ZIP không hợp lệ hoặc bị hỏng.'
    except Exception as exc:
        logger.warning('ZIP preview extraction error for Attempt #%s: %s', attempt.id, exc)
        return None, str(exc)


def _list_zip_preview_files(dest_dir):
    """List relative paths inside extracted zip directory, finding entry HTML + readable code files."""
    all_files = []
    for root, _dirs, files in os.walk(dest_dir):
        for fn in files:
            if fn == '.preview_ready':
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, dest_dir).replace(os.sep, '/')
            all_files.append(rel)
    all_files.sort()

    # Locate best entry HTML (prefer root index.html, then shallowest index.html, then any .html)
    html_files = [p for p in all_files if os.path.splitext(p)[1].lower() in HTML_EXTS]
    entry_html = ''
    if html_files:
        html_files.sort(key=lambda p: (
            0 if p.lower() == 'index.html' else (1 if os.path.basename(p).lower() == 'index.html' else 2),
            p.count('/'),
            p,
        ))
        entry_html = html_files[0]

    code_files = []
    readable = [p for p in all_files if os.path.splitext(p)[1].lower() in READABLE_ZIP_CODE_EXTS]
    # Put entry_html first, then other html, css, js, others
    def _sort_key(p):
        ext = os.path.splitext(p)[1].lower()
        prio = 0 if p == entry_html else (1 if ext in HTML_EXTS else (2 if ext == '.css' else (3 if ext == '.js' else 4)))
        return (prio, p)
    readable.sort(key=_sort_key)

    for rel in readable[:40]:
        abs_p = os.path.join(dest_dir, *rel.split('/'))
        txt, trunc = _read_text_file_safe(abs_p)
        ext = os.path.splitext(rel)[1].lower().lstrip('.')
        code_files.append({
            'path': rel,
            'lang': ext or 'text',
            'content': txt,
            'truncated': trunc,
        })

    return entry_html, code_files, all_files


def _build_embed_url(link_url):
    """Best-effort convert common share links (YouTube, Google Docs/Slides, Canva) into embeddable URL."""
    url = (link_url or '').strip()
    if not url:
        return ''
    m_yt = re.search(r'(?:youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})', url)
    if m_yt:
        return f'https://www.youtube.com/embed/{m_yt.group(1)}'
    if 'docs.google.com/' in url:
        return re.sub(r'/(edit|view)(\?.*)?$', '/preview', url)
    if 'drive.google.com/file/d/' in url:
        return re.sub(r'/(view|edit)(\?.*)?$', '/preview', url)
    return ''


def inspect_attempt_preview(attempt, *, anonymous=False):
    """Inspect an Attempt's submitted file, text_answer, and link_url and return rich preview metadata."""
    answers = attempt.answers or {}
    rel_path = (answers.get('file_path') or '').strip()
    orig_name = (answers.get('original_filename') or '').strip()
    text_answer = (answers.get('text_answer') or '').strip()
    link_url = (answers.get('link_url') or '').strip()

    ext = os.path.splitext(orig_name or rel_path)[1].lower()
    if anonymous and orig_name:
        display_name = f'bai_nop_an_danh_{attempt.id}{ext}'
    else:
        display_name = orig_name or (os.path.basename(rel_path) if rel_path else '')

    info = {
        'attempt_id': attempt.id,
        'mode': 'empty',
        'has_file': False,
        'display_filename': display_name,
        'ext': ext,
        'download_url': reverse('lms:secure_assignment_file', args=[attempt.id]) if rel_path else '',
        'pdf_url': '',
        'image_url': '',
        'web_preview_url': '',
        'can_live_web': False,
        'code_files': [],
        'all_zip_files': [],
        'docx_blocks': [],
        'error_note': '',
        'text_answer': text_answer,
        'text_is_html': bool(text_answer and _HTML_SNIPPET_RE.search(text_answer)),
        'link_url': link_url,
        'link_embed_url': _build_embed_url(link_url),
        'audio_url': '',
        'speaking_prompt': None,
        'speaking_outline': '',
        'speaking_duration_sec': 0,
        'html_ai': None,
    }

    # Special case: HTML+JS AI interactive attempt (per-question breakdown + live HTML review + anti-cheat + regrade history)
    if attempt.course_item and attempt.course_item.resource and attempt.course_item.resource.handler_code == 'html_ai':
        import json as _json
        det = attempt.result_detail or {}
        raw_items = det.get('items') if isinstance(det.get('items'), list) else []
        norm_items = []
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                continue
            sc_val = it.get('score', 0)
            mx_val = it.get('max_score', 1)
            norm_items.append({
                'idx': idx,
                'id': str(it.get('id') or f'q{idx + 1}'),
                'label': str(it.get('label') or it.get('id') or f'Câu {idx + 1}'),
                'student_answer': '' if it.get('student_answer') is None else str(it.get('student_answer')),
                'correct_answer': None if it.get('correct_answer') is None else str(it.get('correct_answer')),
                'is_correct': bool(it.get('is_correct')),
                'score': sc_val,
                'max_score': mx_val,
                'time_sec': it.get('time_sec'),
                'teacher_adjusted': bool(it.get('teacher_adjusted')),
            })
        version = attempt.resource_version or attempt.course_item.effective_version
        entry_file = (version.payload or {}).get('entry_file', 'index.html') if version else ''
        review_html_url = (
            f"{reverse('lms:secure_html_ai_asset', args=[attempt.course_item_id, entry_file])}?review={attempt.id}"
            if (version and entry_file) else ''
        )
        review_payload_json = _json.dumps({
            'type': 'CSOJ_LMS_REVIEW',
            'readOnly': True,
            'score': float(attempt.score) if attempt.score is not None else 0,
            'maxScore': float(attempt.max_score or attempt.course_item.max_score or 10),
            'answers': answers,
            'detail': det,
            'showCorrectAnswers': True,
        }, ensure_ascii=False).replace('<', '\\u003c')
        logs = list(attempt.anti_cheat_logs.order_by('created_at'))
        info['mode'] = 'html_ai_attempt'
        info['display_filename'] = f'Bài tương tác HTML+JS (Lần #{attempt.attempt_number})'
        info['html_ai'] = {
            'summary': det.get('summary') or '',
            'correct_count': det.get('correct_count'),
            'wrong_count': det.get('wrong_count'),
            'total_questions': det.get('total_questions') or len(norm_items),
            'accuracy_pct': det.get('accuracy_pct'),
            'hints_used': det.get('hints_used') or 0,
            'auto_submitted': bool(det.get('auto_submitted')),
            'elapsed_seconds': attempt.elapsed_seconds,
            'original_auto_score': det.get('original_auto_score'),
            'regrade_history': det.get('regrade_history') or [],
            'items': norm_items,
            'raw_answers': answers,
            'raw_answers_pretty': _json.dumps(answers, ensure_ascii=False, indent=2) if answers else '',
            'review_html_url': review_html_url,
            'review_payload_json': review_payload_json,
            'anti_cheat_logs': logs,
        }
        return info

    # Special case: English Speaking audio recording submission
    audio_rel = (answers.get('audio_path') or '').strip()
    if audio_rel:
        try:
            audio_abs = safe_resolve_private_path(audio_rel)
        except ValidationError:
            audio_abs = ''
        if audio_abs and os.path.isfile(audio_abs):
            info['mode'] = 'audio_speaking'
            info['has_file'] = True
            info['audio_url'] = reverse('lms:secure_speaking_audio', args=[attempt.id])
            info['download_url'] = ''  # Never expose raw download button for Speaking recordings
            info['speaking_prompt'] = (attempt.attempt_snapshot or {}).get('drawn_prompt')
            info['speaking_outline'] = (answers.get('outline_text') or '').strip()
            info['speaking_duration_sec'] = int(answers.get('duration_sec') or 0)
            info['display_filename'] = f'Bài ghi âm nói ({info["speaking_duration_sec"]}s)'
            return info

    if rel_path:
        try:
            abs_path = safe_resolve_private_path(rel_path)
        except ValidationError:
            abs_path = ''
        if abs_path and os.path.isfile(abs_path):
            info['has_file'] = True
            if ext == '.pdf':
                info['mode'] = 'pdf'
                info['pdf_url'] = reverse('lms:attempt_preview_pdf', args=[attempt.id])
            elif ext in OFFICE_EXTS:
                pdf_abs, err = _ensure_office_preview_pdf(attempt, abs_path)
                if pdf_abs:
                    info['mode'] = 'office_pdf'
                    info['pdf_url'] = reverse('lms:attempt_preview_pdf', args=[attempt.id])
                else:
                    info['error_note'] = err
                    if ext == '.docx':
                        blocks = _extract_docx_fallback_blocks(abs_path)
                        if blocks:
                            info['mode'] = 'office_docx_text'
                            info['docx_blocks'] = blocks
                        else:
                            info['mode'] = 'download_only'
                    else:
                        info['mode'] = 'download_only'
            elif ext in HTML_EXTS:
                txt, trunc = _read_text_file_safe(abs_path)
                info['mode'] = 'html_single'
                info['can_live_web'] = True
                info['web_preview_url'] = reverse('lms:attempt_preview_html', args=[attempt.id])
                info['code_files'] = [{
                    'path': display_name or 'index.html',
                    'lang': 'html',
                    'content': txt,
                    'truncated': trunc,
                }]
            elif ext == '.zip':
                dest_dir, err = _ensure_zip_extracted(attempt, abs_path)
                if dest_dir:
                    entry_html, code_files, all_files = _list_zip_preview_files(dest_dir)
                    info['code_files'] = code_files
                    info['all_zip_files'] = all_files
                    if entry_html:
                        token = sign_attempt_zip_token(attempt.id)
                        info['mode'] = 'html_zip'
                        info['can_live_web'] = True
                        info['web_preview_url'] = reverse(
                            'lms:attempt_preview_zip_asset',
                            args=[attempt.id, token, entry_html],
                        )
                    elif code_files:
                        info['mode'] = 'code'
                    else:
                        info['mode'] = 'download_only'
                else:
                    info['mode'] = 'download_only'
                    info['error_note'] = err
            elif ext in IMAGE_EXTS:
                info['mode'] = 'image'
                info['image_url'] = reverse('lms:attempt_preview_inline', args=[attempt.id])
            elif ext in CODE_EXTS:
                txt, trunc = _read_text_file_safe(abs_path)
                info['mode'] = 'code'
                info['code_files'] = [{
                    'path': display_name,
                    'lang': ext.lstrip('.') or 'text',
                    'content': txt,
                    'truncated': trunc,
                }]
            else:
                info['mode'] = 'download_only'

    # If no attached file, fall back cleanly to code_exercise / text_answer / link_url
    if info['mode'] == 'empty':
        if text_answer:
            code_lang = (answers.get('code_language') or '').strip().lower()
            if code_lang:
                code_ext = (answers.get('code_ext') or code_lang).strip().lstrip('.') or 'txt'
                info['mode'] = 'code'
                info['code_files'] = [{
                    'path': f'solution.{code_ext}',
                    'lang': code_lang,
                    'content': text_answer[:MAX_CODE_PREVIEW_BYTES],
                    'truncated': len(text_answer) > MAX_CODE_PREVIEW_BYTES,
                }]
            elif info['text_is_html']:
                info['mode'] = 'text_html'
                info['can_live_web'] = True
                info['web_preview_url'] = reverse('lms:attempt_preview_html', args=[attempt.id])
                info['code_files'] = [{
                    'path': 'bai_nop.html',
                    'lang': 'html',
                    'content': text_answer[:MAX_CODE_PREVIEW_BYTES],
                    'truncated': len(text_answer) > MAX_CODE_PREVIEW_BYTES,
                }]
            else:
                info['mode'] = 'text'
        elif link_url:
            info['mode'] = 'link'

    return info


def resolve_attempt_pdf_path(attempt):
    """Return absolute PDF path for direct PDF or LibreOffice-converted DOCX/PPTX preview."""
    rel_path = ((attempt.answers or {}).get('file_path') or '').strip()
    if not rel_path:
        return None
    abs_path = safe_resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        return None
    ext = os.path.splitext(abs_path)[1].lower()
    if ext == '.pdf':
        return abs_path
    if ext in OFFICE_EXTS:
        pdf_abs, _ = _ensure_office_preview_pdf(attempt, abs_path)
        return pdf_abs
    return None
