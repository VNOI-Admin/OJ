"""Celery tasks for CSOJ LMS (LibreOffice headless DOCX/PPTX -> PDF with isolated profiles)."""

import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid

from celery import shared_task

from lms.services.storage import safe_resolve_private_path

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


def convert_office_version_sync(version_id):
    """Synchronously convert a DOCX/PPTX ResourceVersion to PDF using an isolated LibreOffice profile."""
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
    ext_low = os.path.splitext(src_abs)[1].lower()
    lo_profile_dir = tempfile.mkdtemp(prefix=f'lo_lms_{uuid.uuid4().hex[:8]}_')
    tmp_out_dir = tempfile.mkdtemp(prefix=f'lo_out_{uuid.uuid4().hex[:8]}_')

    try:
        if ext_low in ('.pptx', '.ppt', '.odp'):
            has_impress = (
                os.path.exists('/usr/lib/libreoffice/program/libsdlo.so')
                or os.path.exists('/usr/lib64/libreoffice/program/libsdlo.so')
            )
            if not has_impress:
                raise RuntimeError(
                    'Máy chủ chưa cài module LibreOffice Impress để chuyển đổi PowerPoint (.pptx/.ppt) sang PDF. '
                    'Quản trị viên vui lòng chạy: sudo apt-get update && sudo apt-get install -y libreoffice-impress-nogui '
                    'rồi chạy: python manage.py lms_reconvert_docs'
                )

        cmd = [
            soffice,
            '--headless',
            '--nologo',
            '--nofirststartwizard',
            f'-env:UserInstallation=file://{lo_profile_dir}',
            '--convert-to',
            'pdf',
            '--outdir',
            tmp_out_dir,
            src_abs,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or f'LibreOffice exit code {proc.returncode}')

        stem = os.path.splitext(os.path.basename(src_abs))[0]
        gen_pdf = os.path.join(tmp_out_dir, f'{stem}.pdf')
        if not os.path.isfile(gen_pdf):
            pdfs = [f for f in os.listdir(tmp_out_dir) if f.lower().endswith('.pdf')]
            if not pdfs:
                extra_err = (proc.stderr or proc.stdout or '').strip()[:260]
                hint = f' ({extra_err})' if extra_err else ''
                raise RuntimeError(f'LibreOffice chạy xong nhưng không tạo ra tệp PDF đích.{hint}')
            gen_pdf = os.path.join(tmp_out_dir, pdfs[0])

        pdf_abs = os.path.join(out_dir_abs, f'{stem}.pdf')
        shutil.copy2(gen_pdf, pdf_abs)
        pdf_rel = os.path.join(os.path.dirname(version.file_path), f'{stem}.pdf')
        page_count = count_pdf_pages(pdf_abs)

        payload = dict(version.payload or {})
        payload['pdf_path'] = pdf_rel
        version.payload = payload
        version.page_count = page_count
        version.conversion_status = 'ready'
        version.conversion_error = ''
        version.save(update_fields=['payload', 'page_count', 'conversion_status', 'conversion_error'])
        return {'ok': True, 'pdf_path': pdf_rel, 'page_count': page_count}
    except Exception as exc:
        logger.exception('Failed to convert ResourceVersion #%s to PDF', version_id)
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
    """Queue Celery conversion task, falling back gracefully if Celery broker is unreachable."""
    try:
        convert_office_to_pdf_task.delay(version.id)
        return True
    except Exception:
        logger.warning('Celery broker unavailable; running LibreOffice conversion inline for version #%s', version.id)
        convert_office_version_sync(version.id)
        return False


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
