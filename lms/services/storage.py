"""Secure private file storage, zip-slip protection, and HTML AI manifest extraction."""

import json
import mimetypes
import os
import posixpath
import re
import secrets
import shutil
from urllib.parse import quote, unquote
import zipfile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import FileResponse, HttpResponse
from django.urls import reverse


HTML_AI_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp'}

HTML_AI_ALLOWED_EXTS = {
    '.html', '.htm', '.css', '.js',
    '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp',
    '.json', '.mp3', '.wav', '.ogg',
    '.woff', '.woff2', '.ttf', '.txt',
}

DOC_ALLOWED_EXTS = {'.pdf', '.docx', '.pptx'}

AUDIO_ALLOWED_EXTS = {'.mp3', '.wav', '.ogg', '.m4a', '.webm', '.mp4', '.aac'}
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per audio track / recording

WEB_PROJECT_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
WEB_PROJECT_AUDIO_EXTS = {'.mp3', '.wav', '.ogg', '.m4a', '.aac'}

ASSIGNMENT_ALLOWED_EXTS = {
    '.pdf', '.docx', '.pptx', '.xlsx', '.zip',
    '.py', '.cpp', '.c', '.h', '.java', '.js', '.html', '.htm', '.css',
    '.txt', '.md', '.csv', '.json',
    '.png', '.jpg', '.jpeg', '.gif', '.webp',
}

MAX_HTML_AI_UPLOAD_BYTES = 25 * 1024 * 1024       # 25 MB compressed
MAX_HTML_AI_UNZIPPED_BYTES = 60 * 1024 * 1024     # 60 MB actual extracted (zip-bomb guard)
MAX_HTML_AI_SINGLE_FILE_BYTES = 15 * 1024 * 1024  # 15 MB per extracted file
MAX_HTML_AI_FILE_COUNT = 300
MAX_ZIP_DEPTH = 8
MAX_ZIP_COMPRESSION_RATIO = 100                   # Reject >100x ratio on files > 5 MB
MAX_DOC_UPLOAD_BYTES = 30 * 1024 * 1024           # 30 MB
MAX_ASSIGNMENT_UPLOAD_BYTES = 20 * 1024 * 1024    # 20 MB

# Executable / script / nested-archive extensions blocked inside student-uploaded .zip files
DANGEROUS_STUDENT_ZIP_EXTS = {
    '.exe', '.dll', '.com', '.bat', '.cmd', '.msi', '.scr', '.pif',
    '.vbs', '.vbe', '.jse', '.wsf', '.wsh', '.ps1', '.psm1', '.psd1',
    '.sh', '.bash', '.zsh', '.csh', '.ksh',
    '.jar', '.war', '.ear', '.apk', '.ipa', '.dmg', '.pkg', '.app',
    '.lnk', '.hta', '.reg', '.inf', '.iso', '.img', '.vhd',
    '.php', '.phtml', '.php3', '.php4', '.php5', '.jsp', '.jspx', '.asp', '.aspx', '.cgi',
    '.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.cab',
}

SVG_DANGEROUS_TAG_RE = re.compile(
    r'<\s*(script|foreignObject|iframe|object|embed|applet|meta|link)\b[^>]*>.*?<\s*/\s*\1\s*>|'
    r'<\s*(script|foreignObject|iframe|object|embed|applet|meta|link)\b[^>]*/\s*>',
    re.IGNORECASE | re.DOTALL,
)
SVG_EVENT_ATTR_RE = re.compile(
    r'\s+on[a-z]+\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)',
    re.IGNORECASE,
)
SVG_BAD_URI_RE = re.compile(
    r'((?:xlink:)?href|src)\s*=\s*(["\'])\s*(?:javascript|vbscript|data\s*:\s*text/html)[^"\']*\2',
    re.IGNORECASE,
)

MANIFEST_SCRIPT_RE = re.compile(
    r'<script[^>]+id=["\']csoj-manifest["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)


def build_html_ai_csp(request):
    """Strict origin-locked sandbox CSP for HTML+JS AI lessons.

    - Enforces `sandbox allow-scripts allow-forms` (opaque origin `null` -> zero cookie/DOM access).
    - Blocks ALL external scripts, trackers, and fetch/XHR exfiltration to third-party domains.
    - Allows local CSOJ origin assets (sibling CSS/JS/JSON and auto-rewritten `/lms/media/html-ai/...` images).
    """
    origin = f'{request.scheme}://{request.get_host()}'
    return (
        f"sandbox allow-scripts allow-forms; "
        f"default-src {origin} 'unsafe-inline' 'unsafe-eval' data: blob:; "
        f"script-src {origin} 'unsafe-inline' 'unsafe-eval' blob:; "
        f"style-src {origin} 'unsafe-inline' data:; "
        f"img-src {origin} data: blob:; "
        f"media-src {origin} data: blob:; "
        f"font-src {origin} data:; "
        f"connect-src {origin} data: blob:; "
        f"object-src 'none'; "
        f"base-uri 'none';"
    )


def get_private_storage_root():
    root = getattr(settings, 'LMS_PRIVATE_STORAGE_ROOT', None)
    if not root:
        media_root = getattr(settings, 'MEDIA_ROOT', os.path.join(settings.BASE_DIR, 'media'))
        root = os.path.join(os.path.dirname(os.path.abspath(media_root)), 'lms_private')
    os.makedirs(root, exist_ok=True)
    return os.path.abspath(root)


def safe_resolve_private_path(relative_path):
    """Resolve `relative_path` under LMS_PRIVATE_STORAGE_ROOT, rejecting any path traversal."""
    root = get_private_storage_root()
    norm = os.path.normpath(relative_path.lstrip('/'))
    full = os.path.abspath(os.path.join(root, norm))
    if not (full == root or full.startswith(root + os.sep)):
        raise ValidationError('Đường dẫn tệp không hợp lệ.')
    return full


def build_private_file_response(
    abs_path,
    *,
    content_type=None,
    as_attachment=False,
    filename=None,
    inline=False,
):
    """Serve a file under LMS_PRIVATE_STORAGE_ROOT via Nginx X-Accel-Redirect when enabled,
    falling back transparently to Django FileResponse in dev/test or if outside private root.

    Security invariant: callers MUST perform all RBAC, active-attempt, lease-token, and
    download-policy checks BEFORE calling this helper, and attach CSP/Cache-Control headers
    to the returned response (Nginx preserves all response headers on X-Accel-Redirect).
    """
    ctype = content_type or mimetypes.guess_type(abs_path)[0] or 'application/octet-stream'
    if getattr(settings, 'LMS_USE_X_ACCEL_REDIRECT', False):
        root = get_private_storage_root()
        real_abs = os.path.abspath(abs_path)
        if real_abs.startswith(root + os.sep):
            rel = os.path.relpath(real_abs, root).replace(os.sep, '/')
            prefix = str(getattr(settings, 'LMS_X_ACCEL_PREFIX', '/_lms_internal') or '/_lms_internal').rstrip('/')
            encoded_rel = '/'.join(quote(seg, safe='') for seg in rel.split('/'))
            resp = HttpResponse(b'', content_type=ctype)
            resp['X-Accel-Redirect'] = f'{prefix}/{encoded_rel}'
            resp['X-Content-Type-Options'] = 'nosniff'
            if as_attachment:
                fname = filename or os.path.basename(real_abs)
                safe_ascii = _sanitize_filename(fname)
                utf8_quoted = quote(fname, safe='')
                resp['Content-Disposition'] = f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{utf8_quoted}'
            elif inline:
                resp['Content-Disposition'] = 'inline'
            elif filename:
                safe_ascii = _sanitize_filename(filename)
                utf8_quoted = quote(filename, safe='')
                resp['Content-Disposition'] = f'inline; filename="{safe_ascii}"; filename*=UTF-8\'\'{utf8_quoted}'
            return resp

    resp = FileResponse(
        open(abs_path, 'rb'),
        as_attachment=as_attachment,
        filename=filename if (as_attachment or filename) else '',
        content_type=ctype,
    )
    if inline and not as_attachment:
        resp['Content-Disposition'] = 'inline'
    return resp


def _sanitize_filename(name):
    base = os.path.basename(name or 'file')
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', base).strip('._')
    return cleaned[:120] or 'file'


def save_uploaded_private_file(uploaded_file, subdir, allowed_exts, max_bytes):
    """Validate extension & size, then store uploaded file under LMS_PRIVATE_STORAGE_ROOT."""
    orig_name = getattr(uploaded_file, 'name', 'upload')
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in allowed_exts:
        raise ValidationError(
            f'Định dạng "{ext or "(không có)"}" không được phép. '
            f'Các định dạng hợp lệ: {", ".join(sorted(allowed_exts))}.'
        )
    if uploaded_file.size and uploaded_file.size > max_bytes:
        mb = max_bytes // (1024 * 1024)
        raise ValidationError(f'Dung lượng tệp vượt quá giới hạn cho phép ({mb} MB).')

    # Inspect inside student/assignment .zip uploads to block zip-slip, zip-bombs, symlinks, encrypted & malware zips
    if ext == '.zip':
        validate_student_zip_upload(uploaded_file)

    token = secrets.token_hex(8)
    safe_name = _sanitize_filename(orig_name)
    rel_dir = os.path.join(subdir, token)
    abs_dir = safe_resolve_private_path(rel_dir)
    os.makedirs(abs_dir, exist_ok=True)

    rel_path = os.path.join(rel_dir, safe_name)
    abs_path = safe_resolve_private_path(rel_path)
    with open(abs_path, 'wb') as dst:
        for chunk in uploaded_file.chunks():
            dst.write(chunk)
    return rel_path, orig_name


def save_web_project_zip(
    files_map,
    subdir,
    *,
    max_total_bytes=512 * 1024,
    extra_binary_files=None,
    max_binary_total_bytes=25 * 1024 * 1024,
):
    """Package a student's multi-file HTML/CSS/JS Web Studio project (+ optional media assets) into a safe private .zip."""
    import io
    import uuid

    if not isinstance(files_map, dict):
        raise ValidationError('Dữ liệu dự án web không hợp lệ.')

    allowed_web_exts = {'.html', '.htm', '.css', '.js', '.json', '.txt', '.svg'}
    cleaned_files = {}
    total_bytes = 0

    for raw_name, raw_content in files_map.items():
        fname = os.path.basename(str(raw_name or '').strip().replace('\\', '/'))
        if not fname or fname.startswith('.') or '..' in fname:
            continue
        ext = os.path.splitext(fname)[1].lower()
        if ext not in allowed_web_exts:
            continue
        text = str(raw_content or '')
        if not text.strip() and fname != 'index.html':
            continue
        encoded = text.encode('utf-8')
        total_bytes += len(encoded)
        if total_bytes > max_total_bytes:
            raise ValidationError('Tổng dung lượng mã nguồn Web Studio vượt quá giới hạn 512KB.')
        cleaned_files[fname] = encoded

    if not cleaned_files:
        raise ValidationError('Dự án web chưa có nội dung mã nguồn.')
    if 'index.html' not in cleaned_files:
        cleaned_files['index.html'] = b'<!DOCTYPE html>\n<html lang="vi"><head><meta charset="UTF-8"></head><body></body></html>\n'

    bundled_names = sorted(cleaned_files.keys())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, data in sorted(cleaned_files.items()):
            zf.writestr(fname, data)

        bin_total = 0
        for rel_arc, disk_abs in sorted((extra_binary_files or {}).items()):
            norm_arc = posixpath.normpath(str(rel_arc or '').replace('\\', '/')).lstrip('/')
            if not norm_arc or norm_arc.startswith('..') or '/../' in f'/{norm_arc}/':
                continue
            if not disk_abs or not os.path.isfile(disk_abs):
                continue
            fsize = os.path.getsize(disk_abs)
            if bin_total + fsize > max_binary_total_bytes:
                continue
            bin_total += fsize
            zf.write(disk_abs, arcname=norm_arc)
            bundled_names.append(norm_arc)

    safe_name = f'{uuid.uuid4().hex[:12]}_web_project.zip'
    rel_path = os.path.join(subdir, safe_name)
    abs_path = safe_resolve_private_path(rel_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    with open(abs_path, 'wb') as dst:
        dst.write(buf.getvalue())
    return rel_path, 'web_project.zip', bundled_names


def sanitize_logical_asset_name(raw_name, existing_names=None):
    """Create a clean, URL-safe logical filename (e.g. 'hinh_nen.png') avoiding collisions."""
    base = os.path.basename((raw_name or 'asset').strip())
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    clean_stem = re.sub(r'[^a-zA-Z0-9._-]+', '_', stem).strip('._-') or 'file'
    clean_stem = clean_stem[:80]
    candidate = f'{clean_stem}{ext}'
    used = {str(n).lower() for n in (existing_names or [])}
    idx = 2
    while candidate.lower() in used:
        candidate = f'{clean_stem}_{idx}{ext}'
        idx += 1
    return candidate


def _validate_web_asset_magic(ext, head_bytes, filename):
    """Strictly verify image/audio magic headers and reject polyglot executables/scripts."""
    if head_bytes.startswith((b'MZ', b'\x7fELF', b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe')):
        raise ValidationError(f'Tệp "{filename}" chứa mã thực thi không hợp lệ.')
    low = head_bytes[:512].lower()
    if b'<?php' in low or b'<script' in low or b'<html' in low:
        raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh/âm thanh hợp lệ.')

    if ext == '.png':
        if not head_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh PNG.')
    elif ext in ('.jpg', '.jpeg'):
        if not head_bytes.startswith(b'\xff\xd8\xff'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh JPEG.')
    elif ext == '.gif':
        if not head_bytes.startswith((b'GIF87a', b'GIF89a')):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh GIF.')
    elif ext == '.webp':
        if not (len(head_bytes) >= 12 and head_bytes[:4] == b'RIFF' and head_bytes[8:12] == b'WEBP'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh WebP.')
    elif ext == '.wav':
        if not (len(head_bytes) >= 12 and head_bytes[:4] == b'RIFF' and head_bytes[8:12] == b'WAVE'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng âm thanh WAV.')
    elif ext == '.ogg':
        if not head_bytes.startswith(b'OggS'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng âm thanh OGG.')
    elif ext == '.mp3':
        if not (head_bytes.startswith(b'ID3') or (len(head_bytes) >= 2 and head_bytes[0] == 0xFF and (head_bytes[1] & 0xE0) == 0xE0)):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng âm thanh MP3.')
    elif ext == '.m4a':
        if not (len(head_bytes) >= 12 and head_bytes[4:8] == b'ftyp'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng âm thanh M4A.')
    elif ext == '.aac':
        if not (head_bytes.startswith(b'ID3') or (len(head_bytes) >= 2 and head_bytes[0] == 0xFF and (head_bytes[1] & 0xF0) == 0xF0)):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng âm thanh AAC.')


def save_web_project_media_asset(
    uploaded_file,
    *,
    subdir,
    allow_audio=True,
    max_file_bytes=2 * 1024 * 1024,
    existing_names=None,
):
    """Validate (ext + magic bytes + size) and store an image/audio asset privately for Web Project."""
    import mimetypes

    if not uploaded_file:
        raise ValidationError('Chưa chọn tệp tài nguyên.')
    orig_name = os.path.basename(getattr(uploaded_file, 'name', '') or 'asset')
    ext = os.path.splitext(orig_name)[1].lower()

    allowed = set(WEB_PROJECT_IMAGE_EXTS)
    if allow_audio:
        allowed |= set(WEB_PROJECT_AUDIO_EXTS)
    if ext not in allowed:
        allowed_txt = ', '.join(sorted(allowed))
        raise ValidationError(f'Định dạng "{ext or "(trống)"}" không được phép. Chỉ chấp nhận: {allowed_txt}.')

    size = int(getattr(uploaded_file, 'size', 0) or 0)
    if size <= 0:
        raise ValidationError(f'Tệp "{orig_name}" rỗng (0 byte).')
    if size > max_file_bytes:
        mb = round(max_file_bytes / (1024 * 1024), 2)
        raise ValidationError(f'Tệp "{orig_name}" ({round(size / (1024 * 1024), 2)} MB) vượt quá giới hạn {mb} MB/tệp.')

    head = uploaded_file.read(4096)
    uploaded_file.seek(0)
    _validate_web_asset_magic(ext, head, orig_name)

    asset_kind = 'audio' if ext in WEB_PROJECT_AUDIO_EXTS else 'image'
    logical_name = sanitize_logical_asset_name(orig_name, existing_names=existing_names)
    disk_name = f'{secrets.token_hex(12)}{ext}'
    rel_path = os.path.join(subdir, disk_name)
    abs_path = safe_resolve_private_path(rel_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    written = 0
    with open(abs_path, 'wb') as dst:
        for chunk in uploaded_file.chunks():
            written += len(chunk)
            if written > max_file_bytes:
                dst.close()
                try:
                    os.remove(abs_path)
                except OSError:
                    pass
                raise ValidationError(f'Tệp "{orig_name}" vượt quá giới hạn dung lượng cho phép.')
            dst.write(chunk)

    mime, _ = mimetypes.guess_type(orig_name)
    if not mime:
        mime = 'audio/mpeg' if asset_kind == 'audio' else 'application/octet-stream'
    return {
        'logical_name': logical_name,
        'original_filename': orig_name[:255],
        'file_path': rel_path,
        'mime_type': mime,
        'size_bytes': written,
        'asset_kind': asset_kind,
    }


def parse_manifest_from_html_text(html_text):
    """Extract optional JSON metadata from `<script type="application/json" id="csoj-manifest">`."""
    match = MANIFEST_SCRIPT_RE.search(html_text or '')
    if not match:
        return {}
    try:
        data = json.loads(match.group(1).strip())
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _validate_zip_member(info, *, allowed_exts=None, blocked_exts=None):
    """Prevent zip-slip, absolute paths, symlinks, encrypted entries, deep nesting & disallowed extensions."""
    raw_name = info.filename
    if info.is_dir():
        return None

    # Reject encrypted / password-protected zip entries (cannot be inspected for malware)
    if info.flag_bits & 0x1:
        raise ValidationError(f'Không cho phép tệp .zip có mật khẩu mã hóa: {raw_name}')

    # Reject null bytes or ASCII control characters in filenames
    if '\x00' in raw_name or any(ord(ch) < 32 for ch in raw_name):
        raise ValidationError('Tên tệp trong gói .zip chứa ký tự điều khiển không hợp lệ.')

    # Reject symlinks (0120000) and special Unix files (FIFO/char/block devices)
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode in (0o120000, 0o010000, 0o020000, 0o060000, 0o140000):
        raise ValidationError(f'Gói .zip chứa symlink hoặc tệp hệ thống không được phép: {raw_name}')

    # Normalize POSIX slashes and reject traversal / absolute / Windows drive paths
    if '\\' in raw_name:
        raise ValidationError(f'Đường dẫn không hợp lệ trong gói .zip: {raw_name}')
    if raw_name.startswith('/') or re.match(r'^[A-Za-z]:', raw_name):
        raise ValidationError(f'Phát hiện đường dẫn tuyệt đối (zip-slip): {raw_name}')

    parts = [p for p in raw_name.split('/') if p]
    if not parts:
        return None
    if any(p in ('..', '.') for p in parts):
        raise ValidationError(f'Phát hiện path traversal (zip-slip): {raw_name}')

    # Skip macOS metadata clutter
    if parts[0] == '__MACOSX' or parts[-1] == '.DS_Store' or parts[-1].startswith('._'):
        return None

    if len(parts) > MAX_ZIP_DEPTH:
        raise ValidationError(f'Cấu trúc thư mục trong gói .zip quá sâu (tối đa {MAX_ZIP_DEPTH} cấp): {raw_name}')

    clean_rel = posixpath.normpath('/'.join(parts))
    if clean_rel.startswith('..') or clean_rel.startswith('/'):
        raise ValidationError(f'Phát hiện path traversal (zip-slip): {raw_name}')

    ext = os.path.splitext(clean_rel)[1].lower()
    if allowed_exts is not None and ext not in allowed_exts:
        raise ValidationError(
            f'Tệp "{clean_rel}" có phần mở rộng "{ext}" không được phép trong gói .zip này.'
        )
    if blocked_exts is not None and ext in blocked_exts:
        raise ValidationError(
            f'Tệp "{clean_rel}" có định dạng nguy hiểm/không được phép ("{ext}") trong gói .zip.'
        )
    return clean_rel


def _read_zip_member_safely(zf, info, *, max_file_bytes, remaining_total_bytes):
    """Stream-read a ZIP entry counting ACTUAL decompressed bytes (immune to forged zip-bomb headers)."""
    chunks = []
    actual_bytes = 0
    limit = min(max_file_bytes, remaining_total_bytes)
    with zf.open(info, 'r') as src:
        while True:
            chunk = src.read(65536)
            if not chunk:
                break
            actual_bytes += len(chunk)
            if actual_bytes > limit:
                raise ValidationError(
                    'Phát hiện tệp nén vượt quá giới hạn dung lượng giải nén thực tế (nghi ngờ Zip Bomb).'
                )
            if actual_bytes > 5 * 1024 * 1024:
                ratio = actual_bytes / max(info.compress_size, 1024)
                if ratio > MAX_ZIP_COMPRESSION_RATIO:
                    raise ValidationError(
                        f'Phát hiện tỷ lệ nén bất thường ({int(ratio)}x — nghi ngờ Zip Bomb) ở tệp "{info.filename}".'
                    )
            chunks.append(chunk)
    return b''.join(chunks), actual_bytes


def sanitize_svg_bytes(raw_bytes, filename='image.svg'):
    """Verify SVG XML structure and strip all script/foreignObject/event-handler XSS vectors."""
    try:
        text = raw_bytes.decode('utf-8')
    except UnicodeDecodeError:
        raise ValidationError(f'Tệp SVG "{filename}" không đúng bảng mã UTF-8.')
    low = text.lstrip().lower()
    if not (low.startswith('<svg') or (low.startswith('<?xml') and '<svg' in low[:2048])):
        raise ValidationError(f'Tệp "{filename}" không phải ảnh SVG hợp lệ.')
    cleaned = SVG_DANGEROUS_TAG_RE.sub('', text)
    cleaned = SVG_EVENT_ATTR_RE.sub('', cleaned)
    cleaned = SVG_BAD_URI_RE.sub('', cleaned)
    return cleaned.encode('utf-8')


def _validate_extracted_member_content(ext, data, filename):
    """Verify binary magic bytes, reject executable/PHP polyglots, and sanitize SVGs."""
    head = data[:4096]
    # Reject binary executable magic headers (Windows PE, Linux ELF, Mach-O)
    if head.startswith((b'MZ', b'\x7fELF', b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe')):
        raise ValidationError(f'Phát hiện mã thực thi (binary executable) giả mạo trong tệp "{filename}".')
    if b'<?php' in head.lower():
        raise ValidationError(f'Phát hiện mã kịch bản máy chủ (<?php) không được phép trong tệp "{filename}".')

    if ext == '.png':
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh PNG thực sự (sai magic bytes).')
    elif ext in ('.jpg', '.jpeg'):
        if not data.startswith(b'\xff\xd8\xff'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh JPEG thực sự (sai magic bytes).')
    elif ext == '.gif':
        if not data.startswith((b'GIF87a', b'GIF89a')):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh GIF thực sự (sai magic bytes).')
    elif ext == '.webp':
        if len(data) < 12 or not (data[:4] == b'RIFF' and data[8:12] == b'WEBP'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng ảnh WebP thực sự.')
    elif ext == '.woff':
        if not data.startswith(b'wOFF'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng font WOFF.')
    elif ext == '.woff2':
        if not data.startswith(b'wOF2'):
            raise ValidationError(f'Tệp "{filename}" không đúng định dạng font WOFF2.')
    elif ext == '.svg':
        return sanitize_svg_bytes(data, filename=filename)

    if ext in ('.png', '.jpg', '.jpeg', '.gif', '.webp') and b'<script' in head.lower():
        raise ValidationError(f'Phát hiện mã script bất thường trong ảnh "{filename}".')
    return data


def validate_student_zip_upload(uploaded_file):
    """Deep-inspect a student-submitted .zip without extracting it to disk (anti zip-slip/zip-bomb/malware)."""
    uploaded_file.seek(0)
    if not zipfile.is_zipfile(uploaded_file):
        raise ValidationError('Tệp .zip nộp lên không hợp lệ hoặc bị hỏng.')
    uploaded_file.seek(0)

    total_actual = 0
    file_count = 0
    try:
        with zipfile.ZipFile(uploaded_file, 'r') as zf:
            for info in zf.infolist():
                clean_rel = _validate_zip_member(info, blocked_exts=DANGEROUS_STUDENT_ZIP_EXTS)
                if not clean_rel:
                    continue
                file_count += 1
                if file_count > MAX_HTML_AI_FILE_COUNT:
                    raise ValidationError(f'Tệp .zip chứa quá nhiều mục (tối đa {MAX_HTML_AI_FILE_COUNT}).')
                # Stream-inspect actual decompressed bytes & check binary executable headers
                remaining = MAX_HTML_AI_UNZIPPED_BYTES - total_actual
                actual_bytes = 0
                first_chunk = b''
                with zf.open(info, 'r') as src:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        if not first_chunk:
                            first_chunk = chunk[:64]
                        actual_bytes += len(chunk)
                        if actual_bytes > MAX_HTML_AI_SINGLE_FILE_BYTES or actual_bytes > remaining:
                            raise ValidationError(
                                'Tệp .zip vượt quá dung lượng giải nén cho phép (nghi ngờ Zip Bomb).'
                            )
                        if actual_bytes > 5 * 1024 * 1024:
                            ratio = actual_bytes / max(info.compress_size, 1024)
                            if ratio > MAX_ZIP_COMPRESSION_RATIO:
                                raise ValidationError('Phát hiện tỷ lệ nén bất thường (nghi ngờ Zip Bomb).')
                if first_chunk.startswith((b'MZ', b'\x7fELF', b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe')):
                    raise ValidationError(f'Không cho phép tệp thực thi nhị phân bên trong gói .zip ("{clean_rel}").')
                total_actual += actual_bytes
    except zipfile.BadZipFile:
        raise ValidationError('Tệp .zip bị hỏng hoặc cấu trúc không hợp lệ.')
    finally:
        uploaded_file.seek(0)


def _is_external_or_data_url(ref):
    low = (ref or '').strip().lower()
    return (
        not low
        or low.startswith(('http://', 'https://', '//', 'data:', 'blob:', 'mailto:', 'javascript:', '#'))
    )


def _resolve_zip_image_url(raw_ref, current_file_dir, image_url_by_rel, image_url_by_base):
    """Map a relative/rooted image reference inside HTML/CSS/JS to its newly generated server URL."""
    if _is_external_or_data_url(raw_ref):
        return None
    # Split off optional query/hash suffix
    path_only = raw_ref.strip().split('?', 1)[0].split('#', 1)[0]
    decoded = unquote(path_only).replace('\\', '/')
    if not decoded:
        return None

    candidates = []
    # 1. Exact relative resolution from current file's directory
    if decoded.startswith('/'):
        candidates.append(posixpath.normpath(decoded.lstrip('/')))
    else:
        joined = posixpath.join(current_file_dir, decoded) if current_file_dir else decoded
        candidates.append(posixpath.normpath(joined))
        candidates.append(posixpath.normpath(decoded.lstrip('./')))

    for cand in candidates:
        if cand in image_url_by_rel:
            return image_url_by_rel[cand]
        low_cand = cand.lower()
        for k, v in image_url_by_rel.items():
            if k.lower() == low_cand:
                return v

    # 2. Unambiguous basename fallback (if exact basename exists uniquely in the zip)
    base = posixpath.basename(decoded).lower()
    if base in image_url_by_base and image_url_by_base[base] is not None:
        return image_url_by_base[base]
    return None


def _rewrite_asset_image_links(text, file_ext, current_file_dir, image_url_by_rel, image_url_by_base):
    """Rewrite image URLs in HTML attributes, srcset, CSS url(...), and JS string literals."""
    if not image_url_by_rel:
        return text

    def _lookup(ref):
        return _resolve_zip_image_url(ref, current_file_dir, image_url_by_rel, image_url_by_base)

    # 1. CSS url(...) — works inside both .css files and <style> blocks in .html
    css_url_re = re.compile(r'url\(\s*(["\']?)([^)"\']+)\1\s*\)', re.IGNORECASE)

    def _repl_css_url(m):
        quote, ref = m.group(1), m.group(2)
        new_url = _lookup(ref)
        return f'url({quote}{new_url}{quote})' if new_url else m.group(0)

    text = css_url_re.sub(_repl_css_url, text)

    if file_ext in ('.html', '.htm'):
        # 2. HTML attributes: src, href, poster, data-src, data-image
        attr_re = re.compile(
            r'(\b(?:src|href|poster|data-src|data-image)\s*=\s*)(["\'])([^"\']+)\2',
            re.IGNORECASE,
        )

        def _repl_attr(m):
            prefix, quote, ref = m.group(1), m.group(2), m.group(3)
            new_url = _lookup(ref)
            return f'{prefix}{quote}{new_url}{quote}' if new_url else m.group(0)

        text = attr_re.sub(_repl_attr, text)

        # 3. HTML srcset="..."
        srcset_re = re.compile(r'(\bsrcset\s*=\s*)(["\'])([^"\']+)\2', re.IGNORECASE)

        def _repl_srcset(m):
            prefix, quote, val = m.group(1), m.group(2), m.group(3)
            parts = []
            changed = False
            for item in val.split(','):
                seg = item.strip()
                if not seg:
                    continue
                toks = seg.split(None, 1)
                new_url = _lookup(toks[0])
                if new_url:
                    changed = True
                    parts.append(f'{new_url} {toks[1]}' if len(toks) > 1 else new_url)
                else:
                    parts.append(seg)
            return f'{prefix}{quote}{", ".join(parts)}{quote}' if changed else m.group(0)

        text = srcset_re.sub(_repl_srcset, text)

    # 4. Quoted image literals in JS / inline <script> (only strings ending in image extensions)
    js_img_re = re.compile(
        r'(["\'`])([^"\'`\r\n<>]+?\.(?:png|jpe?g|gif|svg|webp)(?:\?[^"\'`\r\n<>]*)?)\1',
        re.IGNORECASE,
    )

    def _repl_js_img(m):
        quote, ref = m.group(1), m.group(2)
        new_url = _lookup(ref)
        return f'{quote}{new_url}{quote}' if new_url else m.group(0)

    text = js_img_re.sub(_repl_js_img, text)
    return text


def _extract_and_rewrite_zip_images(rel_dir, resource_id, media_token, extracted_files):
    """Store all image files from a ZIP under dedicated server media dir & rewrite HTML/CSS/JS references."""
    image_files = [f for f in extracted_files if os.path.splitext(f)[1].lower() in HTML_AI_IMAGE_EXTS]
    if not image_files:
        return []

    media_rel_dir = os.path.join('html_ai_media', f'res_{resource_id}', media_token)
    media_abs_dir = safe_resolve_private_path(media_rel_dir)
    os.makedirs(media_abs_dir, exist_ok=True)

    image_url_by_rel = {}
    image_url_by_base = {}
    used_names = set()
    saved_images = []

    for idx, img_rel in enumerate(image_files, start=1):
        src_abs = safe_resolve_private_path(os.path.join(rel_dir, img_rel))
        base_orig = posixpath.basename(img_rel)
        safe_base = _sanitize_filename(base_orig)
        stem, ext = os.path.splitext(safe_base)
        cand_name = safe_base
        if cand_name.lower() in used_names:
            cand_name = f'{stem}_{idx}{ext}'
        used_names.add(cand_name.lower())

        dst_abs = safe_resolve_private_path(os.path.join(media_rel_dir, cand_name))
        shutil.copy2(src_abs, dst_abs)

        try:
            public_url = reverse('lms:secure_html_ai_media', args=[resource_id, media_token, cand_name])
        except Exception:
            public_url = f'/lms/media/html-ai/{resource_id}/{media_token}/{cand_name}'

        image_url_by_rel[img_rel] = public_url
        base_low = base_orig.lower()
        if base_low in image_url_by_base:
            # Ambiguous duplicate filename in different subfolders -> disable basename fallback
            image_url_by_base[base_low] = None
        else:
            image_url_by_base[base_low] = public_url

        saved_images.append({
            'original': img_rel,
            'filename': cand_name,
            'url': public_url,
            'rel_path': os.path.join(media_rel_dir, cand_name),
        })

    # Rewrite links across every .html, .htm, .css, .js file in the package
    for rel_f in extracted_files:
        fext = os.path.splitext(rel_f)[1].lower()
        if fext not in ('.html', '.htm', '.css', '.js'):
            continue
        f_abs = safe_resolve_private_path(os.path.join(rel_dir, rel_f))
        try:
            with open(f_abs, 'r', encoding='utf-8', errors='replace') as fh:
                original_text = fh.read()
        except OSError:
            continue
        cur_dir = posixpath.dirname(rel_f)
        rewritten = _rewrite_asset_image_links(original_text, fext, cur_dir, image_url_by_rel, image_url_by_base)
        if rewritten != original_text:
            with open(f_abs, 'w', encoding='utf-8') as fh:
                fh.write(rewritten)

    return saved_images


def save_html_ai_upload(uploaded_file, resource_id):
    """Validate and save a single .html file or .zip HTML+JS package into private storage.

    Returns:
        dict: {
            'package_dir': rel_dir,
            'entry_file': relative entry html inside package_dir,
            'original_filename': orig_name,
            'manifest': dict,
            'file_count': int,
        }
    """
    orig_name = getattr(uploaded_file, 'name', 'lesson.html')
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in ('.html', '.htm', '.zip'):
        raise ValidationError('Học liệu HTML+JS chỉ chấp nhận tệp .html, .htm hoặc gói .zip.')
    if uploaded_file.size and uploaded_file.size > MAX_HTML_AI_UPLOAD_BYTES:
        raise ValidationError('Dung lượng gói HTML+JS vượt quá giới hạn 25 MB.')

    token = secrets.token_hex(8)
    media_token = secrets.token_hex(16)
    rel_dir = os.path.join('html_ai', f'res_{resource_id}', token)
    abs_dir = safe_resolve_private_path(rel_dir)
    os.makedirs(abs_dir, exist_ok=True)

    try:
        if ext in ('.html', '.htm'):
            content = uploaded_file.read()
            entry_name = 'index.html'
            target = safe_resolve_private_path(os.path.join(rel_dir, entry_name))
            with open(target, 'wb') as f:
                f.write(content)
            manifest = parse_manifest_from_html_text(content.decode('utf-8', errors='ignore'))
            return {
                'package_dir': rel_dir,
                'entry_file': entry_name,
                'original_filename': orig_name,
                'manifest': manifest,
                'file_count': 1,
                'images': [],
            }

        # Handle .zip package safely
        uploaded_file.seek(0)
        if not zipfile.is_zipfile(uploaded_file):
            raise ValidationError('Tệp tải lên không phải là gói .zip hợp lệ.')
        uploaded_file.seek(0)

        extracted_files = []
        total_uncompressed = 0
        with zipfile.ZipFile(uploaded_file, 'r') as zf:
            infos = zf.infolist()
            for info in infos:
                clean_rel = _validate_zip_member(info, allowed_exts=HTML_AI_ALLOWED_EXTS)
                if not clean_rel:
                    continue
                if len(extracted_files) >= MAX_HTML_AI_FILE_COUNT:
                    raise ValidationError(f'Gói .zip chứa quá nhiều tệp (tối đa {MAX_HTML_AI_FILE_COUNT}).')

                remaining = MAX_HTML_AI_UNZIPPED_BYTES - total_uncompressed
                if remaining <= 0:
                    raise ValidationError('Tổng dung lượng giải nén của gói .zip vượt quá giới hạn 60 MB.')

                raw_data, actual_size = _read_zip_member_safely(
                    zf,
                    info,
                    max_file_bytes=MAX_HTML_AI_SINGLE_FILE_BYTES,
                    remaining_total_bytes=remaining,
                )
                total_uncompressed += actual_size

                m_ext = os.path.splitext(clean_rel)[1].lower()
                safe_data = _validate_extracted_member_content(m_ext, raw_data, clean_rel)

                dest_abs = safe_resolve_private_path(os.path.join(rel_dir, clean_rel))
                os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
                with open(dest_abs, 'wb') as dst:
                    dst.write(safe_data)
                extracted_files.append(clean_rel)

        if not extracted_files:
            raise ValidationError('Gói .zip rỗng hoặc không có tệp hợp lệ.')

        # Locate entry HTML (prefer root index.html, then single top-folder index.html, then first .html)
        html_files = [f for f in extracted_files if f.lower().endswith(('.html', '.htm'))]
        if not html_files:
            raise ValidationError('Gói .zip không chứa tệp .html nào.')

        entry_file = None
        for cand in html_files:
            if cand.lower() in ('index.html', 'index.htm'):
                entry_file = cand
                break
        if not entry_file:
            index_cands = [f for f in html_files if os.path.basename(f).lower() in ('index.html', 'index.htm')]
            if index_cands:
                entry_file = sorted(index_cands, key=lambda x: x.count('/'))[0]
            else:
                entry_file = sorted(html_files, key=lambda x: (x.count('/'), x))[0]

        # Extract manifest.json if present alongside entry_file or at package root, else inline script
        manifest = {}
        entry_dir = posixpath.dirname(entry_file)
        for m_cand in [posixpath.join(entry_dir, 'manifest.json') if entry_dir else 'manifest.json', 'manifest.json']:
            if m_cand in extracted_files:
                m_abs = safe_resolve_private_path(os.path.join(rel_dir, m_cand))
                try:
                    with open(m_abs, 'r', encoding='utf-8') as mf:
                        parsed = json.load(mf)
                        if isinstance(parsed, dict):
                            manifest = parsed
                            break
                except (ValueError, OSError):
                    pass
        if not manifest:
            entry_abs = safe_resolve_private_path(os.path.join(rel_dir, entry_file))
            with open(entry_abs, 'r', encoding='utf-8', errors='ignore') as ef:
                manifest = parse_manifest_from_html_text(ef.read())

        saved_images = _extract_and_rewrite_zip_images(rel_dir, resource_id, media_token, extracted_files)

        return {
            'package_dir': rel_dir,
            'entry_file': entry_file,
            'original_filename': orig_name,
            'manifest': manifest,
            'file_count': len(extracted_files),
            'images': saved_images,
        }
    except Exception:
        shutil.rmtree(abs_dir, ignore_errors=True)
        media_dir_cleanup = safe_resolve_private_path(os.path.join('html_ai_media', f'res_{resource_id}', media_token))
        shutil.rmtree(media_dir_cleanup, ignore_errors=True)
        raise
