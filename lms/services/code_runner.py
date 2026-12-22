"""Sandboxed Code Execution Service & CSOJ Sample Extractor for the reusable LMS Monaco IDE.

Supports:
  - Languages: C++ (g++ -O2 -std=c++17), C (gcc -O2 -std=c11), Python 3 (python3 -I), JavaScript (node)
  - I/O modes: Standard IO (stdin/stdout) AND File IO (custom input_file / output_file in isolated temp dir)
  - Batch execution: compiles C/C++ once and executes multiple sample/custom test cases cleanly
  - Defense-in-depth: strict size/rate/CPU/memory/file/process limits, stripped environment,
    optional automatic bubblewrap (`bwrap`) isolation if installed on the host, and static pre-flight guard.
"""

import os
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import time

from django.conf import settings
from django.core.cache import cache


MAX_SOURCE_BYTES = 64 * 1024
MAX_STDIN_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 65536
MAX_CASES_PER_BATCH = 10
DEFAULT_MAX_TIME_LIMIT_SEC = 2.0
DEFAULT_MAX_CONCURRENT = 3
DEFAULT_CPP_OPT_LEVEL = '-O0'
SLOT_CACHE_PREFIX = 'lms_ide_run_slot_'
SLOT_TTL_SEC = 25

SAFE_FILENAME_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')

# Static pre-flight guard blocking obvious host-escape / network / shell patterns while allowing normal File I/O
DANGEROUS_PATTERNS = {
    'python': [
        re.compile(r'\b(subprocess|socket|urllib|http\.client|requests|ftplib|smtplib|shutil|ctypes|multiprocessing|pty)\b'),
        re.compile(r'\bos\s*\.\s*(system|popen|exec\w*|spawn\w*|fork|kill|remove|unlink|rmdir|chmod|chown|environ)\b'),
        re.compile(r'["\'](?:/etc/|/proc/|/root/|/home/|/var/|\.\./)'),
    ],
    'cpp': [
        re.compile(r'\b(system|popen|fork|vfork|execv\w*|execl\w*|socket|connect)\s*\('),
        re.compile(r'#\s*include\s*["<](?:/|\.\.|sys/socket|netinet/|arpa/)'),
        re.compile(r'["\'](?:/etc/|/proc/|/root/|/home/|/var/|\.\./)'),
    ],
    'c': [
        re.compile(r'\b(system|popen|fork|vfork|execv\w*|execl\w*|socket|connect)\s*\('),
        re.compile(r'#\s*include\s*["<](?:/|\.\.|sys/socket|netinet/|arpa/)'),
        re.compile(r'["\'](?:/etc/|/proc/|/root/|/home/|/var/|\.\./)'),
    ],
    'javascript': [
        re.compile(r'\b(child_process|net|http|https|dgram|tls|cluster|worker_threads)\b'),
        re.compile(r'\bprocess\s*\.\s*env\b'),
        re.compile(r'["\'](?:/etc/|/proc/|/root/|/home/|/var/|\.\./)'),
    ],
}

STARTER_TEMPLATES = {
    'cpp': '#include <bits/stdc++.h>\nusing namespace std;\n\nint main() {\n    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n\n    return 0;\n}\n',
    'c': '#include <stdio.h>\n\nint main(void) {\n    \n    return 0;\n}\n',
    'python': 'import sys\n\ndef solve():\n    data = sys.stdin.read().split()\n    if not data:\n        return\n\nif __name__ == "__main__":\n    solve()\n',
    'javascript': 'const fs = require("fs");\nconst input = fs.readFileSync(0, "utf8").trim().split(/\\s+/);\n\n',
}


def normalize_runner_language(lang_hint):
    """Map CSOJ language key / ACE mode / Monaco ID -> canonical runner key ('cpp'|'c'|'python'|'javascript'|'')."""
    s = str(lang_hint or '').strip().lower()
    if not s:
        return ''
    if s in ('cpp', 'c_cpp', 'c++', 'g++') or s.startswith('cpp') or 'c++' in s:
        return 'cpp'
    if s in ('c', 'gcc', 'clang') or re.match(r'^c(89|99|11|17|23)$', s):
        return 'c'
    if s in ('python', 'python3', 'py', 'py3', 'pypy', 'pypy3') or s.startswith('py'):
        return 'python'
    if s in ('javascript', 'js', 'node', 'nodejs', 'v8js') or s.startswith('node'):
        return 'javascript'
    return ''


def _clean_io_filename(name, default_name):
    raw = os.path.basename(str(name or '').strip())
    if not raw or not SAFE_FILENAME_RE.match(raw) or '..' in raw:
        return default_name
    return raw


def _normalize_output_for_compare(text):
    lines = [ln.rstrip() for ln in str(text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    while lines and lines[-1] == '':
        lines.pop()
    return '\n'.join(lines)


def _check_static_safety(source, lang):
    for pat in DANGEROUS_PATTERNS.get(lang, ()):
        if pat.search(source):
            return 'Mã nguồn chứa lệnh hệ thống / truy cập mạng hoặc đường dẫn tuyệt đối không được phép trong chế độ Chạy thử.'
    return ''


def _make_rlimit_preexec(cpu_sec, mem_bytes, enforce_as=True, fsize_bytes=4 * 1024 * 1024, nofile=64):
    def _apply():
        try:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_sec, cpu_sec))
        except Exception:
            pass
        if enforce_as and mem_bytes:
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
            except Exception:
                pass
        if fsize_bytes:
            try:
                resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
            except Exception:
                pass
        if nofile:
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
            except Exception:
                pass
    return _apply


def _kill_process_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except Exception:
        pass


def _run_isolated_subprocess(cmd, *, stdin_bytes, cwd, env, timeout_sec, preexec_fn):
    """Run subprocess in its own process group and deterministically kill the whole group on timeout/exit."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        start_new_session=True,
        preexec_fn=preexec_fn,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(input=stdin_bytes, timeout=timeout_sec)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_group(proc.pid)
        try:
            out_b, err_b = proc.communicate(timeout=2)
        except Exception:
            out_b, err_b = b'', b''
        rc = -9
    finally:
        _kill_process_group(proc.pid)
    return rc, out_b or b'', err_b or b'', timed_out


_BWRAP_PROBE_CACHE = None


def _bwrap_is_usable():
    """Probe once whether bwrap unprivileged namespaces actually work on this host (Ubuntu 24.04 AppArmor may block it)."""
    global _BWRAP_PROBE_CACHE
    if _BWRAP_PROBE_CACHE is not None:
        return _BWRAP_PROBE_CACHE
    bwrap = shutil.which('bwrap')
    if not bwrap:
        _BWRAP_PROBE_CACHE = False
        return False
    try:
        probe = [
            bwrap,
            '--unshare-net',
            '--ro-bind', '/usr', '/usr',
            '--ro-bind', '/lib', '/lib',
            '--ro-bind', '/bin', '/bin',
            '--dev', '/dev',
        ]
        if os.path.isdir('/lib64'):
            probe.extend(['--ro-bind', '/lib64', '/lib64'])
        probe.extend(['--', '/bin/true'])
        res = subprocess.run(probe, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        _BWRAP_PROBE_CACHE = (res.returncode == 0)
    except Exception:
        _BWRAP_PROBE_CACHE = False
    return _BWRAP_PROBE_CACHE


def _wrap_with_bwrap_if_available(cmd, workdir):
    backend = getattr(settings, 'LMS_CODE_RUNNER_BACKEND', 'auto')
    bwrap = shutil.which('bwrap')
    use_bwrap = (backend == 'bwrap' and bool(bwrap)) or (backend == 'auto' and _bwrap_is_usable())
    if use_bwrap and bwrap:
        wrapped = [
            bwrap,
            '--unshare-net',
            '--die-with-parent',
            '--ro-bind', '/usr', '/usr',
            '--ro-bind', '/lib', '/lib',
            '--ro-bind', '/bin', '/bin',
            '--proc', '/proc',
            '--dev', '/dev',
            '--bind', workdir, '/work',
            '--chdir', '/work',
        ]
        if os.path.isdir('/lib64'):
            wrapped.extend(['--ro-bind', '/lib64', '/lib64'])
        wrapped.append('--')
        wrapped.extend(cmd)
        return wrapped, True
    return cmd, False


def _clean_env(tmpdir=''):
    env = {
        'PATH': '/usr/bin:/bin',
        'LANG': 'C.UTF-8',
        'LC_ALL': 'C.UTF-8',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    if tmpdir:
        env['TMPDIR'] = tmpdir
    return env


def acquire_runner_slot(max_slots=DEFAULT_MAX_CONCURRENT, wait_sec=1.2):
    """Acquire an atomic numbered concurrency slot via Django cache (works on Redis & LocMemCache)."""
    cap = max(1, min(16, int(max_slots or DEFAULT_MAX_CONCURRENT)))
    deadline = time.monotonic() + max(0.0, float(wait_sec or 0.0))
    while True:
        for i in range(cap):
            key = f'{SLOT_CACHE_PREFIX}{i}'
            if cache.add(key, 1, timeout=SLOT_TTL_SEC):
                return key
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.15)


def release_runner_slot(slot_key):
    if slot_key:
        try:
            cache.delete(slot_key)
        except Exception:
            pass


def count_active_runner_slots(max_slots=DEFAULT_MAX_CONCURRENT):
    cap = max(1, min(16, int(max_slots or DEFAULT_MAX_CONCURRENT)))
    active = 0
    for i in range(cap):
        if cache.get(f'{SLOT_CACHE_PREFIX}{i}') is not None:
            active += 1
    return active


def run_code_cases(
    source,
    language,
    cases,
    *,
    io_mode='stdio',
    input_file='',
    output_file='',
    time_limit_sec=2.0,
    memory_limit_mb=256,
    cpp_opt_level=DEFAULT_CPP_OPT_LEVEL,
    max_time_limit_sec=DEFAULT_MAX_TIME_LIMIT_SEC,
    max_concurrent=DEFAULT_MAX_CONCURRENT,
    use_slot_cap=True,
    slot_wait_sec=1.2,
):
    """Compile (if C/C++) and execute code against 1..N test cases inside an ephemeral sandbox directory."""
    if getattr(settings, 'LMS_CODE_RUNNER_BACKEND', 'auto') == 'disabled':
        return {'ok': False, 'error': 'Tính năng Chạy thử trực tiếp đang bị tắt bởi quản trị viên.'}

    lang = normalize_runner_language(language)
    if not lang:
        return {
            'ok': False,
            'error': f'Ngôn ngữ "{language}" hiện chưa hỗ trợ chạy thử nhanh trên trình duyệt (hiện hỗ trợ C++, C, Python 3, Node.js/JS). Bạn vẫn có thể bấm Nộp bài chấm trực tiếp trên CSOJ.',
        }

    src = str(source or '')
    if not src.strip():
        return {'ok': False, 'error': 'Vui lòng nhập mã nguồn trước khi chạy thử.'}
    if len(src.encode('utf-8')) > MAX_SOURCE_BYTES:
        return {'ok': False, 'error': 'Mã nguồn vượt quá giới hạn 64KB cho chế độ chạy thử.'}

    safety_err = _check_static_safety(src, lang)
    if safety_err:
        return {'ok': False, 'error': safety_err}

    if not isinstance(cases, list) or not cases:
        cases = [{'name': 'Sample 1', 'input': '', 'expected': ''}]
    cases = cases[:MAX_CASES_PER_BATCH]

    tl_cap = max(0.5, min(5.0, float(max_time_limit_sec or DEFAULT_MAX_TIME_LIMIT_SEC)))
    tl = max(0.5, min(tl_cap, float(time_limit_sec or tl_cap)))
    cpu_lim = max(1, int(tl + 1))
    mem_mb = max(64, min(512, int(memory_limit_mb or 256)))
    opt_flag = cpp_opt_level if cpp_opt_level in ('-O0', '-O1', '-O2') else DEFAULT_CPP_OPT_LEVEL
    io_mode = 'file' if str(io_mode).lower() == 'file' else 'stdio'
    in_fname = _clean_io_filename(input_file, 'input.txt')
    out_fname = _clean_io_filename(output_file, 'output.txt')

    compiler_bin = {
        'cpp': shutil.which('g++'),
        'c': shutil.which('gcc'),
        'python': shutil.which('python3'),
        'javascript': shutil.which('node'),
    }.get(lang)
    if not compiler_bin:
        return {'ok': False, 'error': f'Máy chủ chưa cài đặt trình biên dịch/thực thi cho ngôn ngữ {lang.upper()}.'}

    slot_key = None
    if use_slot_cap:
        slot_key = acquire_runner_slot(max_slots=max_concurrent, wait_sec=slot_wait_sec)
        if not slot_key:
            cap_n = max(1, min(16, int(max_concurrent or DEFAULT_MAX_CONCURRENT)))
            return {
                'ok': False,
                'busy': True,
                'error': f'Hệ thống chạy thử đang xử lý tối đa ({cap_n}/{cap_n} luồng). Vui lòng đợi 2–3 giây rồi bấm Chạy thử lại (nút Nộp bài CSOJ vẫn hoạt động bình thường).',
            }

    tmpdir = tempfile.mkdtemp(prefix='csoj_ide_')
    try:
        # 1. Write source & compile if needed
        if lang in ('cpp', 'c'):
            ext = 'cpp' if lang == 'cpp' else 'c'
            src_path = os.path.join(tmpdir, f'main.{ext}')
            bin_path = os.path.join(tmpdir, 'main.out')
            with open(src_path, 'w', encoding='utf-8') as fh:
                fh.write(src)

            compile_cmd = (
                [compiler_bin, opt_flag, '-std=c++17', src_path, '-o', bin_path]
                if lang == 'cpp'
                else [compiler_bin, opt_flag, '-std=c11', src_path, '-o', bin_path, '-lm']
            )
            c_rc, _c_out, c_err, c_timed_out = _run_isolated_subprocess(
                compile_cmd,
                stdin_bytes=b'',
                cwd=tmpdir,
                env=_clean_env(tmpdir),
                timeout_sec=12,
                preexec_fn=_make_rlimit_preexec(10, 0, enforce_as=False, fsize_bytes=32 * 1024 * 1024, nofile=256),
            )
            if c_timed_out:
                return {
                    'ok': True,
                    'compiled': False,
                    'status': 'CE',
                    'compile_error': 'Quá thời gian biên dịch (12s).',
                    'results': [],
                }
            if c_rc != 0:
                cerr = c_err.decode('utf-8', errors='replace')[:MAX_OUTPUT_CHARS]
                cerr = cerr.replace(tmpdir + os.sep, '')
                return {
                    'ok': True,
                    'compiled': False,
                    'status': 'CE',
                    'compile_error': cerr or 'Lỗi biên dịch không xác định.',
                    'results': [],
                }
            base_run_cmd = ['./main.out']
            enforce_as = True
        elif lang == 'python':
            src_path = os.path.join(tmpdir, 'main.py')
            with open(src_path, 'w', encoding='utf-8') as fh:
                fh.write(src)
            base_run_cmd = [compiler_bin, '-I', 'main.py']
            enforce_as = False  # Python allocates large virtual address arenas on 64-bit Linux
        else:
            src_path = os.path.join(tmpdir, 'main.js')
            with open(src_path, 'w', encoding='utf-8') as fh:
                fh.write(src)
            base_run_cmd = [compiler_bin, '--max-old-space-size=' + str(mem_mb), 'main.js']
            enforce_as = False

        # 2. Execute each test case cleanly
        results = []
        for idx, case in enumerate(cases):
            cname = str(case.get('name') or f'Test {idx + 1}')[:40]
            raw_in = str(case.get('input') or '')
            if len(raw_in.encode('utf-8')) > MAX_STDIN_BYTES:
                raw_in = raw_in[:MAX_STDIN_BYTES]
            expected = str(case.get('expected') or '')

            in_file_path = os.path.join(tmpdir, in_fname)
            out_file_path = os.path.join(tmpdir, out_fname)
            if io_mode == 'file':
                with open(in_file_path, 'w', encoding='utf-8') as fh:
                    fh.write(raw_in)
                if os.path.exists(out_file_path):
                    try:
                        os.remove(out_file_path)
                    except OSError:
                        pass

            cmd, used_bwrap = _wrap_with_bwrap_if_available(base_run_cmd, tmpdir)
            t0 = time.monotonic()
            rc, out_b, err_b, timed_out = _run_isolated_subprocess(
                cmd,
                stdin_bytes=b'' if io_mode == 'file' else raw_in.encode('utf-8'),
                cwd=tmpdir,
                env=_clean_env(tmpdir),
                timeout_sec=tl,
                preexec_fn=None if used_bwrap else _make_rlimit_preexec(cpu_lim, mem_mb * 1024 * 1024, enforce_as=enforce_as),
            )
            stdout_str = out_b.decode('utf-8', errors='replace')[:MAX_OUTPUT_CHARS]
            stderr_str = err_b.decode('utf-8', errors='replace')[:MAX_OUTPUT_CHARS]

            elapsed_ms = int(round((time.monotonic() - t0) * 1000))
            stderr_str = stderr_str.replace(tmpdir + os.sep, '')

            # Determine output according to Standard IO vs File IO
            final_output = stdout_str
            file_note = ''
            if io_mode == 'file' and not timed_out:
                if os.path.isfile(out_file_path):
                    with open(out_file_path, 'rb') as fh:
                        final_output = fh.read(MAX_OUTPUT_CHARS).decode('utf-8', errors='replace')
                else:
                    file_note = f'Không tìm thấy tệp kết quả "{out_fname}".'
                    if stdout_str:
                        file_note += ' (Hiển thị stdout bên dưới)'

            matched = None
            if timed_out:
                status = 'TLE'
                label = f'Quá thời gian ({tl:g}s)'
            elif rc != 0:
                status = 'RE'
                label = f'Lỗi thực thi (exit {rc})'
            else:
                if expected.strip():
                    matched = (_normalize_output_for_compare(final_output) == _normalize_output_for_compare(expected))
                    status = 'AC' if matched else 'WA'
                    label = f'Đạt (AC) · {elapsed_ms}ms' if matched else f'Sai kết quả (WA) · {elapsed_ms}ms'
                else:
                    status = 'OK'
                    label = f'Thành công · {elapsed_ms}ms'

            results.append({
                'name': cname,
                'status': status,
                'label': label,
                'output': final_output,
                'stderr': stderr_str,
                'file_note': file_note,
                'expected': expected,
                'matched': matched,
                'time_ms': elapsed_ms,
                'exit_code': rc,
            })

        return {
            'ok': True,
            'compiled': True,
            'language': lang,
            'opt_level': opt_flag if lang in ('cpp', 'c') else '',
            'io_mode': io_mode,
            'input_file': in_fname if io_mode == 'file' else '',
            'output_file': out_fname if io_mode == 'file' else '',
            'results': results,
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        release_runner_slot(slot_key)


def extract_problem_samples(problem):
    """Best-effort extract sample Input/Output pairs and File I/O config from a CSOJ Problem."""
    samples = []
    io_info = {'io_mode': 'stdio', 'input_file': '', 'output_file': ''}
    if not problem:
        return samples, io_info

    # 1. Check CSOJ Problem.io_method (dict: {'method': 'file', 'input': ..., 'output': ...}) & ProblemData
    try:
        io_method = getattr(problem, 'io_method', None)
        if isinstance(io_method, dict) and io_method.get('method') == 'file':
            io_info = {
                'io_mode': 'file',
                'input_file': (io_method.get('input') or '').strip() or 'input.txt',
                'output_file': (io_method.get('output') or '').strip() or 'output.txt',
            }
        else:
            pdata = getattr(problem, 'data_files', None)
            if pdata:
                in_f = (getattr(pdata, 'input_file', '') or '').strip()
                out_f = (getattr(pdata, 'output_file', '') or '').strip()
                if in_f or out_f:
                    io_info = {
                        'io_mode': 'file',
                        'input_file': in_f or 'input.txt',
                        'output_file': out_f or 'output.txt',
                    }
    except Exception:
        pass

    text = (getattr(problem, 'i18n_description', '') or getattr(problem, 'description', '') or '')
    if not text:
        return samples, io_info

    # 2. Extract markdown fenced code blocks preceded by Sample / Input / Output headings
    # Pattern A: pairs of fenced code blocks (``` or ~~~) in Sample/Ví dụ section
    sample_start = re.search(r'(?im)^#{1,6}\s*(?:sample|ví\s*dụ|example|dữ\s*liệu\s*mẫu)', text)
    search_zone = text[sample_start.start():] if sample_start else text

    fenced = re.findall(r'(?:```|~~~)[^\n]*\n(.*?)(?:```|~~~)', search_zone, flags=re.DOTALL)
    if len(fenced) >= 2:
        for i in range(0, min(len(fenced) - 1, 10), 2):
            samples.append({
                'name': f'Sample {len(samples) + 1}',
                'input': fenced[i].rstrip('\n'),
                'expected': fenced[i + 1].rstrip('\n'),
                'is_sample': True,
            })

    # Pattern B: HTML <pre>...</pre> pairs if markdown fences weren't found
    if not samples:
        pres = re.findall(r'<pre[^>]*>(?:<code[^>]*>)?(.*?)(?:</code>)?</pre>', search_zone, flags=re.DOTALL | re.IGNORECASE)
        if len(pres) >= 2:
            for i in range(0, min(len(pres) - 1, 10), 2):
                inp = re.sub(r'<[^>]+>', '', pres[i]).strip('\n')
                out = re.sub(r'<[^>]+>', '', pres[i + 1]).strip('\n')
                samples.append({
                    'name': f'Sample {len(samples) + 1}',
                    'input': inp,
                    'expected': out,
                    'is_sample': True,
                })

    return samples, io_info
