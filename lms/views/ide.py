"""Universal Monaco Code Runner API & Standalone Practice IDE view."""

import json
import time

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from lms.services.code_runner import STARTER_TEMPLATES, run_code_cases


RATE_LIMIT_WINDOW_SEC = 60
RATE_LIMIT_MAX_RUNS = 20


def _check_rate_limit(user_id):
    key = f'lms_ide_run_rl_{user_id}'
    now = time.time()
    timestamps = cache.get(key) or []
    timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW_SEC]
    if len(timestamps) >= RATE_LIMIT_MAX_RUNS:
        return False
    timestamps.append(now)
    cache.set(key, timestamps, timeout=RATE_LIMIT_WINDOW_SEC + 5)
    return True


@login_required
@require_POST
def api_ide_run(request):
    """Universal JSON endpoint executing code against 1..N test cases (Standard IO or File IO)."""
    if not _check_rate_limit(request.user.id):
        return JsonResponse(
            {'ok': False, 'error': 'Bạn chạy thử quá nhanh (tối đa 20 lần/phút). Vui lòng đợi vài giây rồi thử lại.'},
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

    result = run_code_cases(
        source=source,
        language=language,
        cases=cases,
        io_mode=payload.get('io_mode', 'stdio'),
        input_file=payload.get('input_file', ''),
        output_file=payload.get('output_file', ''),
        time_limit_sec=payload.get('time_limit', 2.0),
        memory_limit_mb=payload.get('memory_limit', 256),
    )
    status_code = 200 if result.get('ok') else 400
    return JsonResponse(result, status=status_code)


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
