"""Universal Monaco Code Runner API (Celery async + slot-capped sync fallback), Standalone IDE & Admin Control Panel."""

import json
import time
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from lms.models.ide import (
    CPP_OPT_CHOICES,
    EXECUTION_MODE_CHOICES,
    IdeRunnerSetting,
    is_ide_runner_allowed_for_request,
)
from lms.permissions import is_lms_admin
from lms.services.code_runner import (
    STARTER_TEMPLATES,
    count_active_runner_slots,
    run_code_cases,
)
from lms.tasks import (
    IDE_JOB_CACHE_PREFIX,
    IDE_JOB_CACHE_TTL,
    is_celery_worker_online,
    run_ide_code_task,
)


RATE_LIMIT_WINDOW_SEC = 60


def _check_rate_limit(user_id, max_runs=20):
    limit = max(3, min(120, int(max_runs or 20)))
    key = f'lms_ide_run_rl_{user_id}'
    now = time.time()
    timestamps = cache.get(key) or []
    timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW_SEC]
    if len(timestamps) >= limit:
        return False, limit
    timestamps.append(now)
    cache.set(key, timestamps, timeout=RATE_LIMIT_WINDOW_SEC + 5)
    return True, limit


@login_required
@require_POST
def api_ide_run(request):
    """Universal JSON endpoint executing code against 1..N test cases (Standard IO or File IO).

    Protections:
      1. Authoritative server-side enable/contest lock (`IdeRunnerSetting` + `request.in_contest`).
      2. Per-user sliding-window rate limit.
      3. Offloads to Celery worker (`lms.run_ide_code`) when `execution_mode == 'celery'` and worker is online,
         freeing uWSGI web workers immediately (<10ms).
      4. Global atomic concurrency slot cap (`max_concurrent`) protecting CPU/RAM in BOTH Celery & sync fallback modes.
      5. Fast C/C++ compile flag (`-O0` default) and capped try-run timeout (`2.0s` default).
    """
    allowed, reason, cfg = is_ide_runner_allowed_for_request(request)
    if not allowed:
        return JsonResponse({'ok': False, 'disabled': True, 'error': reason}, status=403)

    ok_rl, limit = _check_rate_limit(request.user.id, cfg.get('rate_limit_per_min', 20))
    if not ok_rl:
        return JsonResponse(
            {'ok': False, 'error': f'Bạn chạy thử quá nhanh (tối đa {limit} lần/phút). Vui lòng đợi vài giây rồi thử lại.'},
            status=429,
        )

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Dữ liệu JSON không hợp lệ.'}, status=400)

    source = payload.get('source', '')
    language = payload.get('language', 'cpp')
    cases = payload.get('cases')
    if not isinstance(cases, list):
        cases = [{
            'name': payload.get('name', 'Sample 1'),
            'input': payload.get('input', ''),
            'expected': payload.get('expected', ''),
        }]

    run_kwargs = {
        'source': source,
        'language': language,
        'cases': cases,
        'io_mode': payload.get('io_mode', 'stdio'),
        'input_file': payload.get('input_file', ''),
        'output_file': payload.get('output_file', ''),
        'time_limit_sec': payload.get('time_limit', cfg['max_time_limit_sec']),
        'memory_limit_mb': payload.get('memory_limit', 256),
        'cpp_opt_level': cfg['cpp_opt_level'],
        'max_time_limit_sec': cfg['max_time_limit_sec'],
        'max_concurrent': cfg['max_concurrent'],
        'use_slot_cap': True,
    }

    # Mode 1: Async Celery Worker offload (frees uWSGI web worker in <10ms!)
    if cfg.get('execution_mode') == 'celery' and is_celery_worker_online():
        job_id = uuid.uuid4().hex
        cache.set(
            f'{IDE_JOB_CACHE_PREFIX}{job_id}',
            {'owner_id': request.user.id, 'done': False, 'result': None},
            timeout=IDE_JOB_CACHE_TTL,
        )
        try:
            run_ide_code_task.delay(job_id, request.user.id, run_kwargs)
            return JsonResponse(
                {
                    'ok': True,
                    'queued': True,
                    'job_id': job_id,
                    'poll_url': reverse('lms:api_ide_result', args=[job_id]),
                },
                status=202,
            )
        except Exception:
            # Broker blip -> fall back cleanly to slot-capped synchronous execution
            cache.delete(f'{IDE_JOB_CACHE_PREFIX}{job_id}')

    # Mode 2: Slot-capped synchronous execution (fallback or explicit sync mode)
    result = run_code_cases(**run_kwargs)
    if result.get('busy'):
        return JsonResponse(result, status=503)
    status_code = 200 if result.get('ok') else 400
    return JsonResponse(result, status=status_code)


@login_required
@require_GET
def api_ide_result(request, job_id):
    """Anti-IDOR polling endpoint returning the result of a Celery-queued IDE code run."""
    entry = cache.get(f'{IDE_JOB_CACHE_PREFIX}{job_id}')
    if not entry:
        return JsonResponse({'ok': False, 'done': True, 'error': 'Phiên chạy thử đã hết hạn hoặc không tồn tại.'}, status=404)
    if entry.get('owner_id') != request.user.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền truy cập kết quả của người dùng khác.'}, status=403)
    if not entry.get('done'):
        return JsonResponse({'ok': True, 'done': False, 'status': 'pending'})
    return JsonResponse({'ok': True, 'done': True, 'result': entry.get('result') or {'ok': False, 'error': 'Không có dữ liệu kết quả.'}})


@login_required
def ide_playground(request):
    """Standalone reusable Monaco IDE Playground (also serves as reference integration for future views)."""
    default_samples = [
        {'name': 'Sample 1', 'input': '5 5\n2 4 1 3 5', 'expected': '', 'is_sample': True},
    ]
    return render(request, 'lms/ide/playground.html', {
        'title': 'Trình soạn & Chạy code (Monaco IDE)',
        'nav_tab': ['lms'],
        'ide_samples_json': json.dumps(default_samples, ensure_ascii=False),
        'starter_templates_json': json.dumps(STARTER_TEMPLATES, ensure_ascii=False),
    })


@login_required
def web_studio_playground(request):
    """Standalone reusable Monaco Web Studio (HTML + External CSS + JS + Live & Fullscreen Preview)."""
    return render(request, 'lms/ide/web_studio.html', {
        'title': 'Web Studio — Soạn thảo HTML + CSS + Xem trước trực tiếp',
        'nav_tab': ['lms'],
    })


@login_required
def ide_runner_settings(request):
    """Admin live control panel to toggle Try-Run (F9), contest lock, Celery offload, -O0 & concurrency cap."""
    if not is_lms_admin(request.user):
        return HttpResponseForbidden('Chỉ Quản trị viên LMS / Staff mới có quyền cấu hình hệ thống Chạy thử IDE.')

    cfg_obj = IdeRunnerSetting.get_solo()

    if request.method == 'POST':
        action = (request.POST.get('action') or 'save').strip()
        if action == 'toggle_enabled':
            cfg_obj.enabled = not cfg_obj.enabled
            cfg_obj.updated_by = request.user
            cfg_obj.save()
            messages.success(
                request,
                'Đã BẬT chức năng Chạy thử (F9) toàn hệ thống.' if cfg_obj.enabled else 'Đã TẮT chức năng Chạy thử (F9) toàn hệ thống.',
            )
            return redirect('lms:ide_runner_settings')

        if action == 'toggle_contest':
            cfg_obj.disable_in_contest = not cfg_obj.disable_in_contest
            cfg_obj.updated_by = request.user
            cfg_obj.save()
            messages.success(
                request,
                'Đã BẬT tự động khóa Chạy thử (F9) khi HS thi Contest CSOJ.'
                if cfg_obj.disable_in_contest
                else 'Đã TẮT tự động khóa Chạy thử (F9) trong Contest CSOJ.',
            )
            return redirect('lms:ide_runner_settings')

        cfg_obj.enabled = (request.POST.get('enabled') == 'on')
        cfg_obj.disable_in_contest = (request.POST.get('disable_in_contest') == 'on')
        cfg_obj.execution_mode = request.POST.get('execution_mode', 'celery')
        cfg_obj.cpp_opt_level = request.POST.get('cpp_opt_level', '-O0')
        try:
            cfg_obj.max_concurrent = int(request.POST.get('max_concurrent', 3))
        except (TypeError, ValueError):
            cfg_obj.max_concurrent = 3
        try:
            cfg_obj.max_time_limit_sec = float(request.POST.get('max_time_limit_sec', 2.0))
        except (TypeError, ValueError):
            cfg_obj.max_time_limit_sec = 2.0
        try:
            cfg_obj.rate_limit_per_min = int(request.POST.get('rate_limit_per_min', 20))
        except (TypeError, ValueError):
            cfg_obj.rate_limit_per_min = 20
        msg_txt = (request.POST.get('disabled_message') or '').strip()
        if msg_txt:
            cfg_obj.disabled_message = msg_txt[:255]
        cfg_obj.updated_by = request.user
        cfg_obj.save()
        messages.success(request, 'Đã lưu cấu hình hiệu năng & bảo mật Monaco IDE Runner (áp dụng ngay không cần restart).')
        return redirect('lms:ide_runner_settings')

    celery_online = is_celery_worker_online(force_refresh=(request.GET.get('refresh') == '1'))
    active_slots = count_active_runner_slots(cfg_obj.max_concurrent)

    return render(request, 'lms/ide/settings.html', {
        'title': 'Cấu hình Chạy thử Monaco IDE',
        'nav_tab': ['lms'],
        'cfg': cfg_obj,
        'celery_online': celery_online,
        'active_slots': active_slots,
        'execution_mode_choices': EXECUTION_MODE_CHOICES,
        'cpp_opt_choices': CPP_OPT_CHOICES,
    })
