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

    ext_low = os.path.splitext(src_abs)[1].lower()
    if ext_low in ('.pptx', '.ppt', '.odp'):
        has_impress = (
            os.path.exists('/usr/lib/libreoffice/program/libsdlo.so')
            or os.path.exists('/usr/lib64/libreoffice/program/libsdlo.so')
        )
        if not has_impress:
            return None, 'Máy chủ chưa cài module LibreOffice Impress (libreoffice-impress-nogui) để chuyển đổi PowerPoint sang PDF.'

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


def extract_pptx_slides_fallback(pptx_abs, *, max_slides=60):
    """Pure-Python safe PPTX slide extractor (title, bullets, tables, embedded images) when LibreOffice Impress is absent."""
    import base64
    import xml.etree.ElementTree as ET

    if not pptx_abs or not os.path.isfile(pptx_abs):
        return []

    A_NS = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
    P_NS = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
    R_NS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    IMG_MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp'}

    slides_out = []
    total_img_bytes = 0
    try:
        with zipfile.ZipFile(pptx_abs, 'r') as zf:
            names = set(zf.namelist())
            slide_files = sorted(
                [n for n in names if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)],
                key=lambda x: int(re.search(r'(\d+)', x).group(1)),
            )[:max_slides]

            for s_idx, s_path in enumerate(slide_files, start=1):
                info = zf.getinfo(s_path)
                if info.file_size > 4 * 1024 * 1024:
                    continue
                try:
                    root = ET.fromstring(zf.read(s_path))
                except ET.ParseError:
                    continue

                # Parse slide relationships for embedded images
                rel_map = {}
                rel_path = s_path.replace('ppt/slides/', 'ppt/slides/_rels/') + '.rels'
                if rel_path in names and zf.getinfo(rel_path).file_size <= 512 * 1024:
                    try:
                        r_root = ET.fromstring(zf.read(rel_path))
                        for rel in r_root:
                            rid = rel.attrib.get('Id', '')
                            tgt = rel.attrib.get('Target', '')
                            if rid and tgt:
                                resolved = posixpath.normpath(posixpath.join('ppt/slides', tgt))
                                rel_map[rid] = resolved
                    except ET.ParseError:
                        pass

                title = ''
                paragraphs = []
                tables = []
                images = []

                # Extract text shapes (skip table cells handled separately)
                for sp in root.iter(f'{P_NS}sp'):
                    ph = sp.find(f'.//{P_NS}ph')
                    ph_type = (ph.attrib.get('type', '') if ph is not None else '').lower()
                    sp_lines = []
                    for p_el in sp.iter(f'{A_NS}p'):
                        line = ''.join((t.text or '') for t in p_el.iter(f'{A_NS}t')).strip()
                        if line:
                            sp_lines.append(line)
                    if not sp_lines:
                        continue
                    if not title and ph_type in ('title', 'ctrtitle'):
                        title = ' '.join(sp_lines)
                    else:
                        paragraphs.extend(sp_lines)

                # Extract tables
                for tbl in root.iter(f'{A_NS}tbl'):
                    rows = []
                    for tr in tbl.findall(f'{A_NS}tr'):
                        cells = []
                        for tc in tr.findall(f'{A_NS}tc'):
                            cell_txt = ' '.join(
                                ''.join((t.text or '') for t in p_el.iter(f'{A_NS}t')).strip()
                                for p_el in tc.iter(f'{A_NS}p')
                            ).strip()
                            cells.append(cell_txt)
                        if any(cells):
                            rows.append(cells)
                    if rows:
                        tables.append(rows)

                # Extract embedded raster images safely (capped to prevent memory bloat)
                for blip in root.iter(f'{A_NS}blip'):
                    rid = blip.attrib.get(f'{R_NS}embed', '')
                    media_path = rel_map.get(rid, '')
                    if not media_path or media_path not in names:
                        continue
                    m_ext = os.path.splitext(media_path)[1].lower()
                    mime = IMG_MIME.get(m_ext)
                    if not mime:
                        continue
                    m_info = zf.getinfo(media_path)
                    if m_info.file_size > 600 * 1024 or (total_img_bytes + m_info.file_size) > 4 * 1024 * 1024:
                        continue
                    raw_img = zf.read(media_path)
                    total_img_bytes += len(raw_img)
                    images.append(f'data:{mime};base64,{base64.b64encode(raw_img).decode("ascii")}')

                if not title and paragraphs:
                    title = paragraphs.pop(0)

                slides_out.append({
                    'number': s_idx,
                    'title': title or f'Slide {s_idx}',
                    'paragraphs': paragraphs[:40],
                    'tables': tables[:6],
                    'images': images[:4],
                })
    except Exception:
        return []
    return slides_out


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
        'listening': None,
        'quiz_review': None,
    }

    handler_code = (
        attempt.course_item.resource.handler_code
        if (attempt.course_item and attempt.course_item.resource) else ''
    )

    # Special case: HTML+JS AI interactive attempt (per-question breakdown + live HTML review + anti-cheat + regrade history)
    if handler_code == 'html_ai':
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

    # Special case: English Multi-Part Listening attempt (per-question review/regrade + transcripts)
    if handler_code == 'english_listening':
        det = attempt.result_detail or {}
        raw_items = det.get('items') if isinstance(det.get('items'), list) else []
        norm_items = []
        for idx, it in enumerate(raw_items):
            if not isinstance(it, dict):
                continue
            pts = it.get('points', it.get('max_score', 1))
            earned = it.get('earned', it.get('score', 0))
            norm_items.append({
                'idx': idx,
                'number': it.get('number') or (idx + 1),
                'label': f"Câu {it.get('number') or (idx + 1)}",
                'prompt': str(it.get('prompt') or ''),
                'student_answer': '' if it.get('student_answer') is None else str(it.get('student_answer')),
                'correct_answer': '' if it.get('correct_answer') is None else str(it.get('correct_answer')),
                'explanation': str(it.get('explanation') or ''),
                'is_correct': bool(it.get('is_correct')),
                'score': earned,
                'max_score': pts,
                'teacher_adjusted': bool(it.get('teacher_adjusted')),
            })
        parts_snap = (attempt.attempt_snapshot or {}).get('parts') or []
        transcripts = [
            {'title': p.get('title') or f'Part {i + 1}', 'transcript': (p.get('transcript') or '').strip()}
            for i, p in enumerate(parts_snap)
            if isinstance(p, dict) and (p.get('transcript') or '').strip()
        ]
        info['mode'] = 'listening_attempt'
        info['display_filename'] = f'Bài thi Nghe Tiếng Anh (Lần #{attempt.attempt_number})'
        info['listening'] = {
            'correct_count': det.get('correct_count', 0),
            'total_questions': det.get('total_questions') or len(norm_items),
            'accuracy_pct': det.get('accuracy_pct'),
            'original_auto_score': det.get('original_auto_score'),
            'regrade_history': det.get('regrade_history') or [],
            'items': norm_items,
            'transcripts': transcripts,
            'play_counts': (answers.get('play_counts') or {}) if isinstance(answers, dict) else {},
        }
        return info

    # Special case: CT 2018 Quiz attempt (MCQ, True/False 4 ý, Short Answer, Essay + Attachments, Reading Passage / Cluster)
    if handler_code == 'quiz':
        det = attempt.result_detail or {}
        snap_questions = (attempt.attempt_snapshot or {}).get('questions') or []
        qsub = getattr(attempt, 'quiz_submission', None)
        bd_all = (qsub.grading_breakdown or {}) if qsub else {}
        att_files_by_qid = {}
        if qsub:
            for ea in qsub.essay_attachments.all():
                att_files_by_qid.setdefault(str(ea.question_id_snapshot), []).append({
                    'id': ea.id,
                    'filename': ea.original_filename,
                    'url': reverse('lms:secure_essay_attachment', args=[ea.id]),
                })

        def _fmt_tf_answer(q_dict, ans_obj):
            stmts = q_dict.get('statements') or []
            if not isinstance(ans_obj, dict):
                return '—'
            parts_s = []
            for st in stmts:
                k = str(st.get('key', '')).lower()
                v = ans_obj.get(k)
                lbl = 'Đ' if v is True else ('S' if v is False else '—')
                parts_s.append(f'{k}) {lbl}')
            return ' · '.join(parts_s) if parts_s else '—'

        def _fmt_tf_correct(q_dict):
            stmts = q_dict.get('statements') or []
            return ' · '.join(
                f"{str(st.get('key', '')).lower()}) {'Đ' if st.get('is_true') else 'S'}"
                for st in stmts
            ) or '—'

        def _build_mcq_choices_preview(q_dict, chosen_key, correct_key):
            ch_k = str(chosen_key or '').strip().upper()
            co_k = str(correct_key or '').strip().upper()
            out = []
            for c in (q_dict.get('choices') or []):
                k = str(c.get('key', '')).strip().upper()
                out.append({
                    'key': k,
                    'text': str(c.get('text', '')),
                    'is_correct': bool(co_k and k == co_k),
                    'is_chosen': bool(ch_k and k == ch_k),
                })
            return out

        def _build_tf_statements_preview(q_dict, ans_obj):
            a_map = ans_obj if isinstance(ans_obj, dict) else {}
            out = []
            for st in (q_dict.get('statements') or []):
                k = str(st.get('key', '')).lower()
                exp = bool(st.get('is_true', False))
                giv = a_map.get(k)
                out.append({
                    'key': k,
                    'text': str(st.get('text', '')),
                    'expected': exp,
                    'given': giv if isinstance(giv, bool) else None,
                    'is_correct': (isinstance(giv, bool) and giv is exp),
                })
            return out

        q_rows = []
        row_idx = 0
        for q in snap_questions:
            qid = str(q.get('question_id', ''))
            qtype = q.get('question_type', 'mcq')
            bd = bd_all.get(qid) or {}
            disp_num = q.get('display_index') or (row_idx + 1)

            if qtype in ('reading_passage', 'cluster'):
                sub_bd_all = bd.get('sub_breakdown') or {}
                passage_stem = q.get('stem') or ''
                passage_title = q.get('passage_title') or ''
                sub_qs = q.get('sub_questions') or []
                q_ans_map = (answers.get(qid) or {}) if isinstance(answers, dict) else {}
                for s_i, sq in enumerate(sub_qs):
                    sqid = str(sq.get('id', f'sq{s_i + 1}'))
                    sqt = sq.get('question_type', 'mcq')
                    sbd = sub_bd_all.get(sqid) or {}
                    s_ans = q_ans_map.get(sqid) if isinstance(q_ans_map, dict) else None
                    ch_list = []
                    st_list = []
                    if sqt == 'mcq':
                        stu_txt = str(sbd.get('student_answer') or s_ans or '')
                        cor_txt = str(sq.get('correct') or '')
                        ch_list = _build_mcq_choices_preview(sq, stu_txt, cor_txt)
                    elif sqt == 'true_false':
                        stu_txt = _fmt_tf_answer(sq, s_ans)
                        cor_txt = _fmt_tf_correct(sq)
                        st_list = _build_tf_statements_preview(sq, s_ans)
                    elif sqt == 'short_answer':
                        stu_txt = str(sbd.get('student_answer') or s_ans or '')
                        cor_txt = ' | '.join(str(x) for x in (sq.get('accepted_answers') or []))
                    else:
                        stu_txt = str(sbd.get('student_answer') or s_ans or '')
                        cor_txt = str(sq.get('model_answer') or sq.get('grading_guide') or '')
                    sc_val = float(sbd.get('earned', 0) or 0)
                    mx_val = float(sbd.get('max_points', sq.get('points', 1)) or 0)
                    q_rows.append({
                        'idx': row_idx,
                        'key': f'{qid}::sub::{sqid}',
                        'label': f"Câu {disp_num}.{sq.get('display_sub_index') or (s_i + 1)}",
                        'question_type': sqt,
                        'passage_title': passage_title if s_i == 0 else '',
                        'passage_stem': passage_stem if s_i == 0 else '',
                        'stem': sq.get('stem') or '',
                        'choices': ch_list,
                        'statements': st_list,
                        'student_answer': stu_txt,
                        'correct_answer': cor_txt,
                        'explanation': sq.get('explanation') or '',
                        'attachments': [],
                        'is_correct': bool(sbd.get('is_correct')) if sqt != 'essay' else (mx_val > 0 and sc_val >= mx_val * 0.999),
                        'score': round(sc_val, 2),
                        'max_score': round(mx_val, 2),
                        'teacher_adjusted': bool(sbd.get('teacher_adjusted') or sbd.get('manually_graded')),
                    })
                    row_idx += 1
            else:
                raw_a = answers.get(qid) if isinstance(answers, dict) else None
                ch_list = []
                st_list = []
                if qtype == 'mcq':
                    stu_txt = str(bd.get('student_answer') or raw_a or '')
                    cor_txt = str(q.get('correct') or '')
                    ch_list = _build_mcq_choices_preview(q, stu_txt, cor_txt)
                elif qtype == 'true_false':
                    stu_txt = _fmt_tf_answer(q, raw_a)
                    cor_txt = _fmt_tf_correct(q)
                    st_list = _build_tf_statements_preview(q, raw_a)
                elif qtype == 'short_answer':
                    stu_txt = str(bd.get('student_answer') or raw_a or '')
                    cor_txt = ' | '.join(str(x) for x in (q.get('accepted_answers') or []))
                else:
                    stu_txt = str(bd.get('student_answer') or raw_a or '')
                    cor_txt = str(q.get('model_answer') or q.get('grading_guide') or '')
                sc_val = float(bd.get('earned', 0) or 0)
                mx_val = float(bd.get('max_points', q.get('points', 1)) or 0)
                q_rows.append({
                    'idx': row_idx,
                    'key': qid,
                    'label': f'Câu {disp_num}',
                    'question_type': qtype,
                    'passage_title': '',
                    'passage_stem': '',
                    'stem': q.get('stem') or '',
                    'choices': ch_list,
                    'statements': st_list,
                    'student_answer': stu_txt,
                    'correct_answer': cor_txt,
                    'explanation': q.get('explanation') or '',
                    'attachments': att_files_by_qid.get(qid, []),
                    'is_correct': bool(bd.get('is_correct')) if qtype != 'essay' else (mx_val > 0 and sc_val >= mx_val * 0.999),
                    'score': round(sc_val, 2),
                    'max_score': round(mx_val, 2),
                    'teacher_adjusted': bool(bd.get('teacher_adjusted') or bd.get('manually_graded')),
                })
                row_idx += 1

        logs = list(attempt.anti_cheat_logs.order_by('created_at'))
        info['mode'] = 'quiz_attempt'
        info['display_filename'] = f'Bài kiểm tra CT 2018 (Lần #{attempt.attempt_number})'
        info['quiz_review'] = {
            'total_questions': len(q_rows),
            'correct_count': sum(1 for r in q_rows if r['is_correct']),
            'needs_manual': bool(qsub and qsub.needs_manual_grading),
            'elapsed_seconds': attempt.elapsed_seconds,
            'original_auto_score': det.get('original_auto_score'),
            'regrade_history': det.get('regrade_history') or [],
            'items': q_rows,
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
                    elif ext == '.pptx':
                        slides = extract_pptx_slides_fallback(abs_path)
                        if slides:
                            blocks = []
                            for sl in slides:
                                blocks.append({'type': 'p', 'text': f'--- Slide {sl["number"]}: {sl["title"]} ---'})
                                for para in sl['paragraphs']:
                                    blocks.append({'type': 'p', 'text': f'• {para}'})
                                for tbl_rows in sl['tables']:
                                    blocks.append({'type': 'table', 'rows': tbl_rows})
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


def apply_per_item_regrade_overrides(attempt, raw_items_json, *, acting_user=None):
    """Apply teacher's per-question score edits uniformly across `html_ai`, `english_listening`, and `quiz`.

    Returns True if any per-item overrides were applied and saved onto `attempt` (and `QuizSubmission` for quiz).
    """
    import json as _json
    from decimal import Decimal, ROUND_HALF_UP
    from django.utils import timezone as _tz

    raw = (raw_items_json or '').strip()
    if not raw:
        return False
    try:
        overrides = _json.loads(raw)
    except ValueError:
        return False
    if not isinstance(overrides, dict) or not overrides:
        return False

    handler_code = (
        attempt.course_item.resource.handler_code
        if (attempt.course_item and attempt.course_item.resource) else ''
    )
    det = dict(attempt.result_detail or {})
    if attempt.score is not None and det.get('original_auto_score') is None and not det.get('regrade_history'):
        det['original_auto_score'] = str(attempt.score)

    if handler_code in ('html_ai', 'english_listening') and isinstance(det.get('items'), list):
        updated_items = []
        new_correct = 0
        for idx, it in enumerate(det['items']):
            item_copy = dict(it) if isinstance(it, dict) else {'label': f'Câu {idx + 1}'}
            k = str(idx)
            if k in overrides:
                try:
                    mx = float(item_copy.get('max_score', item_copy.get('points', 1)) or 0)
                    nv = max(0.0, min(mx if mx > 0 else 999.0, float(overrides[k])))
                    old_v = float(item_copy.get('score', item_copy.get('earned', 0)) or 0)
                    if abs(nv - old_v) > 1e-6:
                        item_copy['teacher_adjusted'] = True
                    item_copy['score'] = round(nv, 2)
                    if handler_code == 'english_listening' or 'earned' in item_copy:
                        item_copy['earned'] = round(nv, 2)
                    item_copy['is_correct'] = (nv >= mx * 0.999) if mx > 0 else (nv > 0)
                except (TypeError, ValueError):
                    pass
            if item_copy.get('is_correct'):
                new_correct += 1
            updated_items.append(item_copy)

        det['items'] = updated_items
        total_q = len(updated_items)
        if total_q > 0:
            det['correct_count'] = new_correct
            det['wrong_count'] = max(0, total_q - new_correct)
            det['total_questions'] = total_q
            det['accuracy_pct'] = round((new_correct / total_q) * 100)
            if handler_code == 'html_ai':
                det['summary'] = f'Đúng {new_correct}/{total_q} mục (GV đã rà soát)'
        attempt.result_detail = det
        attempt.save(update_fields=['result_detail', 'updated_at'])
        return True

    if handler_code == 'quiz':
        qsub = getattr(attempt, 'quiz_submission', None)
        snap_qs = (attempt.attempt_snapshot or {}).get('questions') or []
        if not qsub or not snap_qs:
            return False

        def _q2(v):
            return Decimal(str(v)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        bd = dict(qsub.grading_breakdown or {})
        row_idx = 0
        total_auto = Decimal('0.00')
        total_manual = Decimal('0.00')

        for q in snap_qs:
            qid = str(q.get('question_id', ''))
            qtype = q.get('question_type', 'mcq')
            q_entry = dict(bd.get(qid) or {})

            if qtype in ('reading_passage', 'cluster'):
                sub_bd = dict(q_entry.get('sub_breakdown') or {})
                sub_qs = q.get('sub_questions') or []
                sub_sum = Decimal('0.00')
                sub_raw_max = Decimal('0.00')
                sub_correct = 0
                for s_i, sq in enumerate(sub_qs):
                    sqid = str(sq.get('id', f'sq{s_i + 1}'))
                    se = dict(sub_bd.get(sqid) or {})
                    mx = float(se.get('max_points', sq.get('points', 1)) or 0)
                    sub_raw_max += Decimal(str(mx))
                    k = str(row_idx)
                    if k in overrides:
                        try:
                            nv = max(0.0, min(mx if mx > 0 else 999.0, float(overrides[k])))
                            old_v = float(se.get('earned', 0) or 0)
                            if abs(nv - old_v) > 1e-6:
                                se['teacher_adjusted'] = True
                            se['earned'] = str(_q2(nv))
                            se['max_points'] = str(_q2(mx))
                            if sq.get('question_type') == 'essay':
                                se['manually_graded'] = True
                            else:
                                se['is_correct'] = (nv >= mx * 0.999) if mx > 0 else (nv > 0)
                        except (TypeError, ValueError):
                            pass
                    earned_d = _q2(Decimal(str(se.get('earned', '0') or '0')))
                    sub_sum += earned_d
                    if se.get('is_correct'):
                        sub_correct += 1
                    sub_bd[sqid] = se
                    row_idx += 1
                target_pts = _q2(Decimal(str(q.get('points', sub_raw_max or 1))))
                scaled = _q2(sub_sum * target_pts / sub_raw_max) if (sub_raw_max > 0 and abs(sub_raw_max - target_pts) > Decimal('0.01')) else _q2(sub_sum)
                q_entry['sub_breakdown'] = sub_bd
                q_entry['earned'] = str(scaled)
                q_entry['correct_count'] = sub_correct
                q_entry['needs_manual'] = False
                total_auto += scaled
                bd[qid] = q_entry
            else:
                mx = float(q_entry.get('max_points', q.get('points', 1)) or 0)
                k = str(row_idx)
                if k in overrides:
                    try:
                        nv = max(0.0, min(mx if mx > 0 else 999.0, float(overrides[k])))
                        old_v = float(q_entry.get('earned', 0) or 0)
                        if abs(nv - old_v) > 1e-6:
                            q_entry['teacher_adjusted'] = True
                        q_entry['earned'] = str(_q2(nv))
                        q_entry['max_points'] = str(_q2(mx))
                        if qtype == 'essay':
                            q_entry['manually_graded'] = True
                        else:
                            q_entry['is_correct'] = (nv >= mx * 0.999) if mx > 0 else (nv > 0)
                    except (TypeError, ValueError):
                        pass
                earned_d = _q2(Decimal(str(q_entry.get('earned', '0') or '0')))
                if qtype == 'essay':
                    total_manual += earned_d
                else:
                    total_auto += earned_d
                bd[qid] = q_entry
                row_idx += 1

        qsub.grading_breakdown = bd
        qsub.auto_score = _q2(total_auto)
        qsub.manual_score = _q2(total_manual)
        qsub.total_score = _q2(total_auto + total_manual)
        qsub.needs_manual_grading = False
        if acting_user and getattr(acting_user, 'profile', None):
            qsub.graded_by = acting_user.profile
            qsub.graded_at = _tz.now()
        qsub.save()
        attempt.result_detail = det
        attempt.save(update_fields=['result_detail', 'updated_at'])
        return True

    return False
