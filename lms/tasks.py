"""Celery tasks for CSOJ LMS (LibreOffice headless DOCX/PPTX -> PDF with isolated profiles)."""

import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid

from celery import shared_task

from lms.services.storage import get_private_storage_root, safe_resolve_private_path

logger = logging.getLogger(__name__)


def count_pdf_pages(pdf_abs_path):
    """Best-effort PDF page count without heavy external dependencies."""
    pdfinfo = shutil.which('pdfinfo')
    if pdfinfo:
        try:
            out = subprocess.check_output([pdfinfo, pdf_abs_path], timeout=15, stderr=subprocess.DEVNULL).decode('utf-8', errors='ignore')
            m = re.search(r'^Pages:\s+(\d+)', out, re.MULTILINE)
            if m:
                return int(m.group(1))
        except Exception:
            pass
    try:
        with open(pdf_abs_path, 'rb') as f:
            data = f.read()
        pages = len(re.findall(rb'/Type\s*/Page\b', data))
        return max(pages, 1) if data.startswith(b'%PDF') else 0
    except OSError:
        return 0


_SVG_BRIDGE_MARKER = 'CSOJ_LMS_SVG_BRIDGE_V1'
_SVG_BRIDGE_SCRIPT = r"""
<script type="text/ecmascript"><![CDATA[
/* CSOJ_LMS_SVG_BRIDGE_V1 */
(function () {
    var downloadLocked = false;
    var lastCur = -1, lastTot = -1;
    function getState() {
        var cur = (typeof nCurSlide === 'number' && nCurSlide >= 0) ? (nCurSlide + 1) : 1;
        var tot = (typeof theMetaDoc !== 'undefined' && theMetaDoc && typeof theMetaDoc.nNumberOfSlides === 'number')
            ? theMetaDoc.nNumberOfSlides : 1;
        return { currentSlide: cur, totalSlides: tot };
    }
    function reportState(force) {
        try {
            var st = getState();
            if (force || st.currentSlide !== lastCur || st.totalSlides !== lastTot) {
                lastCur = st.currentSlide;
                lastTot = st.totalSlides;
                if (window.parent && window.parent !== window) {
                    window.parent.postMessage({
                        type: 'LMS_SVG_STATE',
                        currentSlide: st.currentSlide,
                        totalSlides: st.totalSlides
                    }, '*');
                }
            }
        } catch (e) {}
    }
    function applyLockDownload() {
        if (downloadLocked) return;
        downloadLocked = true;
        document.addEventListener('contextmenu', function (e) { e.preventDefault(); }, true);
        document.addEventListener('keydown', function (e) {
            var k = (e.key || '').toLowerCase();
            if ((e.ctrlKey || e.metaKey) && (k === 's' || k === 'p' || k === 'u')) {
                e.preventDefault();
                e.stopPropagation();
            }
        }, true);
        try {
            var st = document.createElementNS('http://www.w3.org/2000/svg', 'style');
            st.textContent = '@media print { svg { display: none !important; } }';
            document.documentElement.appendChild(st);
        } catch (e) {}
    }
    window.addEventListener('message', function (ev) {
        var d = ev && ev.data;
        if (!d || typeof d !== 'object' || d.type !== 'LMS_SVG_CMD') return;
        try {
            if (d.cmd === 'lockDownload') {
                applyLockDownload();
                return;
            }
            if (d.cmd === 'next' && typeof dispatchEffects === 'function') {
                dispatchEffects(1);
            } else if (d.cmd === 'prev' && typeof dispatchEffects === 'function') {
                dispatchEffects(-1);
            } else if (d.cmd === 'goto' && typeof aSlideShow !== 'undefined' && aSlideShow && typeof aSlideShow.displaySlide === 'function') {
                var idx = Math.max(0, parseInt(d.index, 10) || 0);
                aSlideShow.displaySlide(idx, true);
            } else if (d.cmd === 'first' && typeof aSlideShow !== 'undefined' && aSlideShow) {
                aSlideShow.displaySlide(0, true);
            } else if (d.cmd === 'last' && typeof aSlideShow !== 'undefined' && aSlideShow && typeof theMetaDoc !== 'undefined' && theMetaDoc) {
                aSlideShow.displaySlide(Math.max(0, theMetaDoc.nNumberOfSlides - 1), true);
            } else if (d.cmd === 'ping') {
                reportState(true);
                return;
            }
            setTimeout(function () { reportState(true); }, 60);
        } catch (e) {}
    });
    document.addEventListener('click', function () { setTimeout(function () { reportState(false); }, 80); }, true);
    document.addEventListener('keydown', function () { setTimeout(function () { reportState(false); }, 80); }, true);
    window.addEventListener('load', function () {
        setTimeout(function () { reportState(true); }, 250);
    });
    setInterval(function () { reportState(false); }, 1200);
})();
]]></script>
"""


def count_svg_slides(svg_abs_path):
    """Extract slide count from a LibreOffice impress_svg_Export file."""
    try:
        with open(svg_abs_path, 'r', encoding='utf-8', errors='ignore') as f:
            head = f.read(65536)
        m = re.search(r'number-of-slides="(\d+)"', head)
        if m:
            return max(1, int(m.group(1)))
        with open(svg_abs_path, 'r', encoding='utf-8', errors='ignore') as f:
            full = f.read()
        cnt = len(re.findall(r'class="Slide"', full))
        return max(1, cnt) if cnt else 0
    except OSError:
        return 0


def inject_svg_lms_bridge(svg_abs_path):
    """Idempotently inject postMessage slide navigation & reading-tracker bridge before </svg>."""
    try:
        with open(svg_abs_path, 'r', encoding='utf-8', errors='ignore') as f:
            text = f.read()
        if _SVG_BRIDGE_MARKER in text:
            return True
        idx = text.rfind('</svg>')
        if idx == -1:
            return False
        patched = text[:idx] + _SVG_BRIDGE_SCRIPT + text[idx:]
        with open(svg_abs_path, 'w', encoding='utf-8') as f:
            f.write(patched)
        return True
    except OSError:
        return False


def convert_office_version_sync(version_id, *, include_pdf_for_pptx=False):
    """Synchronously convert a DOCX/PPTX ResourceVersion via an isolated LibreOffice profile.

    - Presentations (.pptx/.ppt/.odp): exports Interactive SVG Slideshow (`impress_svg_Export`,
      preserving animations, transitions & multi-layer stepping) in ~2-3s. Falls back to PDF
      only if SVG export fails or `include_pdf_for_pptx=True`.
    - Documents (.docx/.doc/.odt): exports static PDF.
    - Handles mixed uWSGI/Celery UIDs cleanly by falling back to `doc_converted/v_<id>/` when
      the source upload folder is not writable by the current OS user.
    """
    from lms.models import ResourceVersion

    version = ResourceVersion.objects.filter(pk=version_id).first()
    if not version or not version.file_path:
        return {'ok': False, 'error': 'Không tìm thấy phiên bản tệp nguồn.'}

    soffice = shutil.which('soffice') or shutil.which('libreoffice')
    if not soffice:
        msg = (
            'Máy chủ chưa cài đặt LibreOffice (soffice). '
            'Vui lòng cài đặt: sudo apt-get install -y libreoffice-writer libreoffice-impress. '
            'Học sinh vẫn có thể tải tệp gốc.'
        )
        version.conversion_status = 'failed'
        version.conversion_error = msg
        version.save(update_fields=['conversion_status', 'conversion_error'])
        return {'ok': False, 'error': msg}

    version.conversion_status = 'processing'
    version.conversion_error = ''
    version.save(update_fields=['conversion_status', 'conversion_error'])

    src_abs = safe_resolve_private_path(version.file_path)
    out_dir_abs = os.path.dirname(src_abs)
    out_rel_dir = os.path.dirname(version.file_path)
    if not os.access(out_dir_abs, os.W_OK):
        # Fallback to a writable converted-output directory inside LMS_PRIVATE_STORAGE_ROOT
        # (avoids PermissionError when uWSGI and Celery/CLI run under different OS users)
        out_rel_dir = os.path.join('doc_converted', f'v_{version.id}')
        out_dir_abs = os.path.join(get_private_storage_root(), out_rel_dir)
        os.makedirs(out_dir_abs, mode=0o755, exist_ok=True)

    ext_low = os.path.splitext(src_abs)[1].lower()
    is_presentation = ext_low in ('.pptx', '.ppt', '.odp')
    lo_profile_dir = tempfile.mkdtemp(prefix=f'lo_lms_{uuid.uuid4().hex[:8]}_')
    tmp_out_dir = tempfile.mkdtemp(prefix=f'lo_out_{uuid.uuid4().hex[:8]}_')

    try:
        if is_presentation:
            has_impress = (
                os.path.exists('/usr/lib/libreoffice/program/libsdlo.so')
                or os.path.exists('/usr/lib64/libreoffice/program/libsdlo.so')
            )
            if not has_impress:
                raise RuntimeError(
                    'Máy chủ chưa cài module LibreOffice Impress để chuyển đổi PowerPoint (.pptx/.ppt). '
                    'Quản trị viên vui lòng chạy: sudo apt-get update && sudo apt-get install -y libreoffice-impress-nogui '
                    'rồi chạy: python manage.py lms_reconvert_docs'
                )

        stem = os.path.splitext(os.path.basename(src_abs))[0]
        lo_env = os.environ.copy()
        lo_env['HOME'] = lo_profile_dir

        # 1. For Presentations (.pptx/.ppt/.odp), export fast Interactive SVG Slideshow (~2-3s, keeps animations & layers!)
        svg_rel = ''
        svg_slides = 0
        proc_svg = None
        if is_presentation:
            cmd_svg = [
                soffice,
                '--headless',
                '--nologo',
                '--nodefault',
                '--nofirststartwizard',
                f'-env:UserInstallation=file://{lo_profile_dir}',
                '--convert-to',
                'svg:impress_svg_Export',
                '--outdir',
                tmp_out_dir,
                src_abs,
            ]
            proc_svg = subprocess.run(cmd_svg, capture_output=True, text=True, timeout=120, env=lo_env)
            if proc_svg.returncode == 0:
                gen_svg = os.path.join(tmp_out_dir, f'{stem}.svg')
                if not os.path.isfile(gen_svg):
                    svgs = [f for f in os.listdir(tmp_out_dir) if f.lower().endswith('.svg')]
                    gen_svg = os.path.join(tmp_out_dir, svgs[0]) if svgs else ''
                if gen_svg and os.path.isfile(gen_svg):
                    svg_abs = os.path.join(out_dir_abs, f'{stem}.svg')
                    shutil.copy2(gen_svg, svg_abs)
                    try:
                        os.chmod(svg_abs, 0o644)
                    except OSError:
                        pass
                    inject_svg_lms_bridge(svg_abs)
                    svg_rel = os.path.join(out_rel_dir, f'{stem}.svg')
                    svg_slides = count_svg_slides(svg_abs)

        # 2. Export PDF for DOCX/ODT, OR as fallback if SVG failed, OR when explicitly requested
        pdf_rel = ''
        page_count = 0
        proc_pdf = None
        need_pdf = (not is_presentation) or (not svg_rel) or include_pdf_for_pptx
        if need_pdf:
            cmd_pdf = [
                soffice,
                '--headless',
                '--nologo',
                '--nodefault',
                '--nofirststartwizard',
                f'-env:UserInstallation=file://{lo_profile_dir}',
                '--convert-to',
                'pdf',
                '--outdir',
                tmp_out_dir,
                src_abs,
            ]
            proc_pdf = subprocess.run(cmd_pdf, capture_output=True, text=True, timeout=120, env=lo_env)
            if proc_pdf.returncode == 0:
                gen_pdf = os.path.join(tmp_out_dir, f'{stem}.pdf')
                if not os.path.isfile(gen_pdf):
                    pdfs = [f for f in os.listdir(tmp_out_dir) if f.lower().endswith('.pdf')]
                    gen_pdf = os.path.join(tmp_out_dir, pdfs[0]) if pdfs else ''
                if gen_pdf and os.path.isfile(gen_pdf):
                    pdf_abs = os.path.join(out_dir_abs, f'{stem}.pdf')
                    shutil.copy2(gen_pdf, pdf_abs)
                    try:
                        os.chmod(pdf_abs, 0o644)
                    except OSError:
                        pass
                    pdf_rel = os.path.join(out_rel_dir, f'{stem}.pdf')
                    page_count = count_pdf_pages(pdf_abs)

        if not pdf_rel and not svg_rel:
            last_proc = proc_pdf or proc_svg
            extra_err = ((last_proc.stderr or last_proc.stdout or '').strip()[:260]) if last_proc else ''
            hint = f' ({extra_err})' if extra_err else ''
            raise RuntimeError(f'LibreOffice chạy xong nhưng không tạo ra tệp trình chiếu/PDF đích.{hint}')

        payload = dict(version.payload or {})
        if pdf_rel:
            payload['pdf_path'] = pdf_rel
        if svg_rel:
            payload['svg_path'] = svg_rel
            payload['svg_slide_count'] = svg_slides
        version.payload = payload
        version.page_count = svg_slides or page_count
        version.conversion_status = 'ready'
        version.conversion_error = ''
        version.save(update_fields=['payload', 'page_count', 'conversion_status', 'conversion_error'])
        return {
            'ok': True,
            'pdf_path': pdf_rel,
            'svg_path': svg_rel,
            'page_count': version.page_count,
        }
    except Exception as exc:
        logger.exception('Failed to convert ResourceVersion #%s', version_id)
        version.conversion_status = 'failed'
        version.conversion_error = str(exc)[:1000]
        version.save(update_fields=['conversion_status', 'conversion_error'])
        return {'ok': False, 'error': str(exc)}
    finally:
        shutil.rmtree(lo_profile_dir, ignore_errors=True)
        shutil.rmtree(tmp_out_dir, ignore_errors=True)


@shared_task(bind=True, name='lms.convert_office_to_pdf')
def convert_office_to_pdf_task(self, version_id):
    return convert_office_version_sync(version_id)


def enqueue_office_conversion(version):
    """Run LibreOffice conversion reliably inline (2-3s for PPTX -> Interactive SVG) so it NEVER
    gets stuck in 'pending' due to @transaction.atomic races, stale Celery workers, or UID mismatches."""
    res = convert_office_version_sync(version.id)
    return bool(res.get('ok'))


IDE_JOB_CACHE_PREFIX = 'lms_ide_job_'
IDE_JOB_CACHE_TTL = 180
CELERY_ONLINE_CACHE_KEY = 'lms_ide_celery_online_v1'
CELERY_ONLINE_CACHE_TTL = 30


def is_celery_worker_online(force_refresh=False):
    """Fast cached probe checking whether at least 1 Celery worker responds to ping (never blocks normal requests)."""
    from django.conf import settings as dj_settings
    from django.core.cache import cache

    if getattr(dj_settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        return False
    if not getattr(dj_settings, 'CELERY_BROKER_URL', ''):
        return False
    if not force_refresh:
        cached = cache.get(CELERY_ONLINE_CACHE_KEY)
        if cached is not None:
            return bool(cached)
    online = False
    try:
        from celery import current_app
        ping_res = current_app.control.inspect(timeout=0.45).ping()
        online = bool(ping_res)
    except Exception:
        online = False
    cache.set(CELERY_ONLINE_CACHE_KEY, online, timeout=CELERY_ONLINE_CACHE_TTL)
    return online


@shared_task(bind=True, name='lms.run_ide_code', soft_time_limit=22, time_limit=28)
def run_ide_code_task(self, job_id, owner_id, run_kwargs):
    """Execute Monaco IDE try-run inside a Celery worker so uWSGI web workers stay 100% free."""
    from django.core.cache import cache
    from lms.services.code_runner import run_code_cases

    cache_key = f'{IDE_JOB_CACHE_PREFIX}{job_id}'
    try:
        result = run_code_cases(**run_kwargs)
    except Exception as exc:
        logger.exception('Celery IDE code runner failed for job %s', job_id)
        result = {'ok': False, 'error': f'Lỗi thực thi trên Celery worker: {exc}'}
    cache.set(
        cache_key,
        {'owner_id': owner_id, 'done': True, 'result': result},
        timeout=IDE_JOB_CACHE_TTL,
    )
    return result


@shared_task(name='lms.finalize_expired_quiz_attempts')
def finalize_expired_quiz_attempts_task():
    from lms.services.scoring import finalize_expired_quiz_attempts
    return finalize_expired_quiz_attempts()
