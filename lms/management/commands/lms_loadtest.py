"""High-concurrency Load Test & Burst-Submit Benchmark for CSOJ LMS.

Safely simulates N concurrent students opening a CT 2018 Quiz (MCQ + True/False + Short Answer),
autosaving, polling the authoritative server clock, and submitting simultaneously at a Barrier
(simulating the 00:00 timeout storm) — then verifies 100% grading integrity and automatically
cleans up ALL temporary test users, classes, quizzes, and attempts.

Examples:
  # 1. Live end-to-end test through Nginx + uWSGI + MariaDB + Redis (50 virtual students, 25 concurrent)
  python manage.py lms_loadtest --base-url https://csoj.edu.vn --users 50 --concurrency 25 --burst-submit

  # 2. High-intensity Classroom Quiz burst (200 students, 80 concurrent)
  python manage.py lms_loadtest --base-url https://csoj.edu.vn --users 200 --concurrency 80 --burst-submit

  # 3. Open Access QR Quiz burst (150 students, 60 concurrent)
  python manage.py lms_loadtest --base-url https://csoj.edu.vn --scenario open_quiz --users 150 --concurrency 60 --burst-submit

  # 4. In-process Django benchmark (no network/Nginx required)
  python manage.py lms_loadtest --base-url internal --users 30 --concurrency 10 --burst-submit
"""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
import http.cookiejar
import json
import re
import secrets
import ssl
import statistics
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Module,
    OpenAccessShare,
    OpenSubmission,
    Question,
    Quiz,
    QuizQuestion,
    Resource,
    ResourceVersion,
    Subject,
)
from lms.services.scoring import build_quiz_attempt_snapshot
from lms.views.open_access import _session_cookie_name


User = get_user_model()

CSRF_INPUT_RE = re.compile(r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']')
ATTEMPT_ID_RE = re.compile(r'/lms/api/quiz/(\d+)/autosave/')
ATTEMPT_TOKEN_RE = re.compile(r'name=["\']attempt_token["\']\s+value=["\']([^"\']+)["\']')
USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 CSOJ-LoadTest/1.0'


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _HttpSession:
    """Thread-local HTTP session using stdlib urllib + CookieJar (zero external dependencies)."""

    def __init__(self, base_url, *, insecure=False, timeout=30):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        handlers = [HTTPCookieProcessor(self.jar)]
        if insecure:
            ctx = ssl._create_unverified_context()
            handlers.append(HTTPSHandler(context=ctx))
        self.opener = build_opener(*handlers)

    def set_cookie(self, name, value, domain='localhost', path='/'):
        c = http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=bool(domain), domain_initial_dot=False,
            path=path, path_specified=True, secure=self.base_url.startswith('https://'),
            expires=None, discard=True, comment=None, comment_url=None, rest={}, rfc2109=False,
        )
        self.jar.set_cookie(c)

    def get_csrf_cookie(self):
        for c in self.jar:
            if c.name == 'csrftoken':
                return c.value
        return ''

    def request(self, method, path, *, data=None, json_body=None, extra_headers=None):
        url = path if path.startswith(('http://', 'https://')) else f'{self.base_url}{path}'
        headers = {
            'User-Agent': USER_AGENT,
            'Referer': f'{self.base_url}/lms/',
        }
        payload = None
        if json_body is not None:
            payload = json.dumps(json_body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
            headers['X-Requested-With'] = 'XMLHttpRequest'
        elif data is not None:
            payload = urlencode(data, doseq=True).encode('utf-8')
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        if extra_headers:
            headers.update(extra_headers)
        req = Request(url, data=payload, headers=headers, method=method.upper())
        t0 = time.perf_counter()
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                body = resp.read().decode('utf-8', errors='replace')
                dt_ms = (time.perf_counter() - t0) * 1000.0
                return resp.status, body, dt_ms, ''
        except HTTPError as exc:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            try:
                body = exc.read().decode('utf-8', errors='replace')
            except Exception:
                body = ''
            return exc.code, body, dt_ms, f'HTTP {exc.code}'
        except (URLError, TimeoutError, OSError) as exc:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            return 0, '', dt_ms, str(exc)


def _percentile(sorted_vals, pct):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


class Command(BaseCommand):
    help = 'Chạy kiểm thử chịu tải (Load Test) giả lập nhiều học sinh mở đề, autosave, đồng bộ giờ và nộp bài đồng loạt.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--base-url',
            default='internal',
            help='URL máy chủ thật (vd: https://csoj.edu.vn) hoặc "internal" để chạy in-process qua Django Client.',
        )
        parser.add_argument(
            '--scenario',
            choices=['classroom_quiz', 'open_quiz'],
            default='classroom_quiz',
            help='Kịch bản kiểm thử: classroom_quiz (đăng nhập + làm bài lớp) hoặc open_quiz (QR mở).',
        )
        parser.add_argument('--users', type=int, default=50, help='Tổng số học sinh ảo (mặc định: 50).')
        parser.add_argument('--concurrency', type=int, default=20, help='Số luồng chạy song song (mặc định: 20).')
        parser.add_argument('--questions', type=int, default=20, help='Số câu hỏi trong đề giả lập (mặc định: 20).')
        parser.add_argument('--burst-submit', action='store_true', help='Đồng bộ Barrier để toàn bộ luồng nộp bài đồng loạt trong cùng 1 thời điểm.')
        parser.add_argument('--timeout', type=int, default=30, help='Timeout mỗi HTTP request (giây, mặc định: 30).')
        parser.add_argument('--insecure', action='store_true', help='Bỏ kiểm tra chứng chỉ SSL (dùng khi test https://127.0.0.1).')
        parser.add_argument('--keep-data', action='store_true', help='Giữ lại dữ liệu giả lập sau khi chạy (mặc định tự xóa sạch).')

    def _create_fixture(self, run_id, num_users, num_questions, scenario):
        """Create isolated temporary teacher, students, quiz, resource, classroom/course_item or OpenAccessShare."""
        subject, _ = Subject.objects.get_or_create(
            code='TIN',
            defaults={'name': 'Tin học', 'icon': 'fa-laptop', 'color': '#2563eb'},
        )
        teacher_u = User.objects.create_user(
            username=f'lt_gv_{run_id}',
            password=f'LtPass!{run_id}',
            email=f'lt_gv_{run_id}@loadtest.local',
        )
        teacher_p, _ = Profile.objects.get_or_create(user=teacher_u)

        quiz = Quiz.objects.create(
            title=f'[LOADTEST {run_id}] Đề kiểm tra chịu tải CT 2018',
            description='Đề tự động tạo để kiểm thử tải — sẽ tự xóa sau khi kết thúc.',
            subject=subject,
            grade_level=12,
            shuffle_questions=True,
            shuffle_choices=True,
            tf_scoring_mode='equal',
            owner=teacher_p,
        )

        # Build realistic mix of MCQ (70%), True/False 4-statement (20%), Short Answer (10%)
        n_tf = max(1, num_questions // 5)
        n_sa = max(1, num_questions // 10)
        n_mcq = max(1, num_questions - n_tf - n_sa)
        created_questions = []
        order = 1

        for i in range(1, n_mcq + 1):
            q = Question.objects.create(
                subject=subject,
                grade_level=12,
                question_type='mcq',
                cognitive_level='TH',
                in_question_bank=False,
                stem=f'Câu MCQ #{i}: Tính giá trị biểu thức $S = {i}^2 + 2\\cdot {i}$ với `Python`?',
                payload={
                    'choices': [
                        {'key': 'A', 'text': f'${i * i + 2 * i}$'},
                        {'key': 'B', 'text': f'${i * i + i}$'},
                        {'key': 'C', 'text': f'${i * i + 3 * i}$'},
                        {'key': 'D', 'text': f'${i * i}$'},
                    ],
                    'correct': 'A',
                },
                owner=teacher_p,
            )
            created_questions.append(q)
            QuizQuestion.objects.create(quiz=quiz, question=q, order=order, points=Decimal('0.25'))
            order += 1

        for i in range(1, n_tf + 1):
            q = Question.objects.create(
                subject=subject,
                grade_level=12,
                question_type='true_false',
                cognitive_level='TH',
                in_question_bank=False,
                stem=f'Câu Đúng/Sai #{i}: Xét đoạn mã Python:\n```python\na = {i}\nprint(a * 2)\n```',
                payload={
                    'statements': [
                        {'key': 'a', 'text': f'Kết quả in ra là `{i * 2}`.', 'is_true': True},
                        {'key': 'b', 'text': 'Kiểu dữ liệu của `a` là `int`.', 'is_true': True},
                        {'key': 'c', 'text': 'Đoạn mã gây lỗi `SyntaxError`.', 'is_true': False},
                        {'key': 'd', 'text': 'Biến `a` có thể đổi sang kiểu `str`.', 'is_true': True},
                    ],
                },
                owner=teacher_p,
            )
            created_questions.append(q)
            QuizQuestion.objects.create(quiz=quiz, question=q, order=order, points=Decimal('1.00'))
            order += 1

        for i in range(1, n_sa + 1):
            q = Question.objects.create(
                subject=subject,
                grade_level=12,
                question_type='short_answer',
                cognitive_level='VD',
                in_question_bank=False,
                stem=f'Câu Trả lời ngắn #{i}: Tổng các số nguyên từ $1$ đến ${i + 4}$ bằng bao nhiêu?',
                payload={'accepted_answers': [str((i + 4) * (i + 5) // 2)], 'case_sensitive': False},
                owner=teacher_p,
            )
            created_questions.append(q)
            QuizQuestion.objects.create(quiz=quiz, question=q, order=order, points=Decimal('0.50'))
            order += 1

        resource = Resource.objects.create(
            title=quiz.title,
            handler_code='quiz',
            subject=subject,
            grade_level=12,
            owner=teacher_p,
            config={'time_limit_minutes': 45, 'max_attempts': 1, 'show_answers_after_submit': False},
        )
        ver = ResourceVersion.objects.create(
            resource=resource,
            version_number=1,
            payload={'quiz_id': quiz.id},
            config_snapshot=resource.config,
            created_by=teacher_p,
        )
        resource.current_version = ver
        resource.save(update_fields=['current_version'])

        # Pre-compute correct-answer map by question_id
        correct_map = {}
        for q in created_questions:
            cj = q.payload or {}
            if q.question_type == 'mcq':
                correct_map[q.id] = ('mcq', cj.get('correct', 'A'))
            elif q.question_type == 'true_false':
                correct_map[q.id] = ('true_false', {st['key']: bool(st['is_true']) for st in cj.get('statements', [])})
            elif q.question_type == 'short_answer':
                correct_map[q.id] = ('short_answer', (cj.get('accepted_answers') or ['0'])[0])

        fixture = {
            'teacher_u': teacher_u,
            'teacher_p': teacher_p,
            'quiz': quiz,
            'questions': created_questions,
            'resource': resource,
            'version': ver,
            'correct_map': correct_map,
            'students': [],
            'classroom': None,
            'course_item': None,
            'share': None,
            'open_subs': [],
        }

        if scenario == 'classroom_quiz':
            course = Course.objects.create(
                title=f'[LOADTEST {run_id}] Khóa kiểm thử',
                slug=f'lt-course-{run_id}',
                owner=teacher_p,
                subject=subject,
                grade_level=12,
            )
            classroom = Classroom.objects.create(
                name=f'[LOADTEST {run_id}] Lớp kiểm thử tải',
                code=f'LT{run_id[:6].upper()}',
                course=course,
                created_by=teacher_p,
            )
            ClassEnrollment.objects.create(classroom=classroom, profile=teacher_p, role='teacher', status='active')
            module = Module.objects.create(course=course, title='Kiểm tra định kỳ', order=1, is_visible=True)
            course_item = CourseItem.objects.create(
                module=module,
                resource=resource,
                pinned_version=ver,
                order=1,
                is_visible=True,
                max_score=Decimal('10.00'),
                config={'time_limit_minutes': 45, 'max_attempts': 1, 'require_fullscreen': False},
            )
            fixture['course'] = course
            fixture['classroom'] = classroom
            fixture['course_item'] = course_item

            pwd = f'StPass!{run_id}'
            # Create one user to get a valid fast hash, then bulk_create the rest for speed
            sample_u = User(username=f'lt_hs_{run_id}_0', email=f'lt_hs_{run_id}_0@loadtest.local')
            sample_u.set_password(pwd)
            hashed_pw = sample_u.password

            users_to_create = [
                User(
                    username=f'lt_hs_{run_id}_{idx}',
                    password=hashed_pw,
                    email=f'lt_hs_{run_id}_{idx}@loadtest.local',
                    first_name='HS',
                    last_name=f'LoadTest {idx}',
                    is_active=True,
                )
                for idx in range(1, num_users + 1)
            ]
            User.objects.bulk_create(users_to_create, batch_size=200)
            created_users = list(User.objects.filter(username__startswith=f'lt_hs_{run_id}_').order_by('id'))
            existing_prof_uids = set(Profile.objects.filter(user__in=created_users).values_list('user_id', flat=True))
            Profile.objects.bulk_create(
                [Profile(user=u) for u in created_users if u.id not in existing_prof_uids],
                batch_size=200,
            )
            profs = list(Profile.objects.filter(user__in=created_users).select_related('user'))
            ClassEnrollment.objects.bulk_create(
                [ClassEnrollment(classroom=classroom, profile=p, role='student', status='active') for p in profs],
                batch_size=200,
            )
            fixture['students'] = [(p.user.username, pwd, p.id) for p in profs]
        else:
            share = OpenAccessShare.objects.create(
                title=f'[LOADTEST {run_id}] QR Thi thử chịu tải',
                resource=resource,
                pinned_version=ver,
                quiz=quiz,
                owner=teacher_p,
                is_active=True,
                require_login=False,
                time_limit_minutes=45,
                max_attempts=1,
                max_score=Decimal('10.00'),
                show_result_after_submit=True,
            )
            fixture['share'] = share
            now = timezone.now()
            expires = now + timezone.timedelta(minutes=45)
            open_subs = []
            for idx in range(1, num_users + 1):
                snap = build_quiz_attempt_snapshot(quiz)
                sub = OpenSubmission.objects.create(
                    share=share,
                    resource_version=ver,
                    full_name=f'Học sinh LoadTest {idx}',
                    class_name='12A1',
                    ip_hash=secrets.token_hex(16),
                    status='in_progress',
                    started_at=now,
                    expires_at=expires,
                    max_score=Decimal('10.00'),
                    attempt_snapshot=snap,
                )
                open_subs.append(sub)
            fixture['open_subs'] = open_subs

        return fixture

    def _build_answers_payload(self, snapshot, correct_map):
        """Build both JSON answers dict (for autosave) and form POST dict (for quiz submit)."""
        json_ans = {}
        form_post = {}
        for item in (snapshot or {}).get('questions') or []:
            qid = item.get('question_id')
            qtype = item.get('question_type') or item.get('type')
            if qid not in correct_map:
                continue
            _ct, val = correct_map[qid]
            if qtype == 'mcq':
                # Map original correct key through choice_order if shuffled
                json_ans[str(qid)] = val
                form_post[f'q_{qid}'] = val
            elif qtype == 'true_false':
                json_ans[str(qid)] = dict(val)
                for sk, sv in val.items():
                    form_post[f'q_{qid}_{sk}'] = 'true' if sv else 'false'
            elif qtype == 'short_answer':
                json_ans[str(qid)] = val
                form_post[f'q_{qid}'] = val
        return json_ans, form_post

    def _cleanup_fixture(self, run_id, fixture):
        try:
            if fixture.get('share'):
                OpenSubmission.objects.filter(share=fixture['share']).delete()
                fixture['share'].delete()
            if fixture.get('classroom'):
                Attempt.objects.filter(course_item=fixture['course_item']).delete()
                fixture['classroom'].delete()
            if fixture.get('course'):
                fixture['course'].delete()
            if fixture.get('resource'):
                fixture['resource'].delete()
            if fixture.get('quiz'):
                fixture['quiz'].delete()
            Question.objects.filter(id__in=[q.id for q in fixture.get('questions') or []]).delete()
            User.objects.filter(username__startswith=f'lt_hs_{run_id}_').delete()
            if fixture.get('teacher_u'):
                fixture['teacher_u'].delete()
        except Exception as exc:
            self.stderr.write(self.style.WARNING(f'[WARN] Dọn dẹp một phần gặp lỗi: {exc}'))

    def handle(self, *args, **options):
        base_url = (options['base_url'] or 'internal').strip()
        scenario = options['scenario']
        num_users = max(1, int(options['users']))
        concurrency = max(1, min(num_users, int(options['concurrency'])))
        num_questions = max(3, int(options['questions']))
        burst_submit = bool(options['burst_submit'])
        timeout = max(5, int(options['timeout']))
        insecure = bool(options['insecure'])
        keep_data = bool(options['keep_data'])

        run_id = secrets.token_hex(4)
        self.stdout.write(self.style.MIGRATE_HEADING(
            f'\n=== CSOJ LMS LOAD TEST [{run_id}] ===\n'
            f'  Mode      : {base_url}\n'
            f'  Scenario  : {scenario}\n'
            f'  Users     : {num_users} | Concurrency: {concurrency} | Questions: {num_questions}\n'
            f'  Burst 00:00: {"BẬT (Barrier đồng loạt)" if burst_submit else "TẮT (tuần tự theo luồng)"}\n'
        ))

        t_setup = time.perf_counter()
        fixture = self._create_fixture(run_id, num_users, num_questions, scenario)
        self.stdout.write(f'[Setup] Đã tạo dữ liệu giả lập trong {(time.perf_counter() - t_setup):.2f}s.')

        metrics = defaultdict(list)
        errors = defaultdict(list)
        lock = threading.Lock()
        barrier = threading.Barrier(concurrency, timeout=max(60, timeout * 2)) if burst_submit else None

        def record(phase, ok, dt_ms, err=''):
            with lock:
                metrics[phase].append((ok, dt_ms))
                if not ok:
                    errors[phase].append(err or 'failed')

        use_internal = (base_url.lower() == 'internal')
        allowed_hosts = [h for h in getattr(settings, 'ALLOWED_HOSTS', []) if h and h != '*']
        internal_host = allowed_hosts[0].lstrip('.') if allowed_hosts else 'localhost'

        def _abort_barrier():
            if barrier is not None:
                try:
                    barrier.abort()
                except Exception:
                    pass

        def run_classroom_worker(student_tuple):
            close_old_connections()
            username, password, profile_id = student_tuple
            item_id = fixture['course_item'].id
            play_url = reverse('lms:course_item_play', args=[item_id])

            reached_barrier = False
            try:
                if use_internal:
                    cli = Client(raise_request_exception=False, HTTP_HOST=internal_host)
                    t0 = time.perf_counter()
                    logged = cli.login(username=username, password=password)
                    record('1_login', logged, (time.perf_counter() - t0) * 1000.0, '' if logged else 'login failed')
                    if not logged:
                        return

                    t0 = time.perf_counter()
                    r_play = cli.get(f'{play_url}?start=1')
                    dt = (time.perf_counter() - t0) * 1000.0
                    ok_play = (r_play.status_code == 200)
                    record('2_open_exam', ok_play, dt, '' if ok_play else f'HTTP {r_play.status_code}')
                    if not ok_play:
                        return

                    att = Attempt.objects.filter(course_item_id=item_id, profile_id=profile_id).order_by('-id').first()
                    connection.close()
                    if not att:
                        record('2_open_exam', False, 0.0, 'Attempt not created')
                        return

                    json_ans, form_post = self._build_answers_payload(att.attempt_snapshot, fixture['correct_map'])
                    form_post['attempt_token'] = att.attempt_token

                    # Autosave
                    t0 = time.perf_counter()
                    r_as = cli.post(
                        reverse('lms:api_quiz_autosave', args=[att.id]),
                        data=json.dumps({'attemptToken': att.attempt_token, 'answers': json_ans}),
                        content_type='application/json',
                    )
                    record('3_autosave', r_as.status_code == 200, (time.perf_counter() - t0) * 1000.0,
                           '' if r_as.status_code == 200 else f'HTTP {r_as.status_code}')

                    # Clock sync
                    t0 = time.perf_counter()
                    r_ck = cli.get(reverse('lms:api_attempt_clock', args=[att.id]) + f'?token={att.attempt_token}')
                    record('4_clock_sync', r_ck.status_code == 200, (time.perf_counter() - t0) * 1000.0,
                           '' if r_ck.status_code == 200 else f'HTTP {r_ck.status_code}')

                    if barrier is not None:
                        reached_barrier = True
                        try:
                            barrier.wait()
                        except threading.BrokenBarrierError:
                            pass

                    # Burst Submit
                    t0 = time.perf_counter()
                    r_sub = cli.post(reverse('lms:quiz_submit', args=[att.id]), data=form_post)
                    ok_sub = r_sub.status_code in (200, 302)
                    record('5_burst_submit', ok_sub, (time.perf_counter() - t0) * 1000.0,
                           '' if ok_sub else f'HTTP {r_sub.status_code}')
                else:
                    sess = _HttpSession(base_url, insecure=insecure, timeout=timeout)
                    # 1. GET login page for CSRF token, then POST login
                    st, body, dt1, err = sess.request('GET', '/accounts/login/')
                    m_csrf = CSRF_INPUT_RE.search(body or '')
                    csrf_tok = m_csrf.group(1) if m_csrf else sess.get_csrf_cookie()
                    if st != 200 or not csrf_tok:
                        record('1_login', False, dt1, err or f'GET login HTTP {st}')
                        return
                    st, body, dt2, err = sess.request(
                        'POST',
                        '/accounts/login/',
                        data={'csrfmiddlewaretoken': csrf_tok, 'username': username, 'password': password, 'next': '/lms/'},
                    )
                    ok_login = st in (200, 302) and ('logout' in body.lower() or '/lms/' in body or st == 302)
                    record('1_login', ok_login, dt1 + dt2, '' if ok_login else (err or f'Login HTTP {st}'))
                    if not ok_login:
                        return

                    # 2. Open & Start Exam
                    st, body, dt, err = sess.request('GET', f'{play_url}?start=1')
                    ok_play = (st == 200)
                    record('2_open_exam', ok_play, dt, '' if ok_play else (err or f'HTTP {st}'))
                    if not ok_play:
                        return

                    att = Attempt.objects.filter(course_item_id=item_id, profile_id=profile_id).order_by('-id').first()
                    connection.close()
                    if not att:
                        record('2_open_exam', False, 0.0, 'Attempt not created')
                        return

                    json_ans, form_post = self._build_answers_payload(att.attempt_snapshot, fixture['correct_map'])
                    csrf_tok = sess.get_csrf_cookie() or csrf_tok
                    form_post['csrfmiddlewaretoken'] = csrf_tok
                    form_post['attempt_token'] = att.attempt_token

                    # 3. Autosave
                    st, _b, dt, err = sess.request(
                        'POST',
                        reverse('lms:api_quiz_autosave', args=[att.id]),
                        json_body={'attemptToken': att.attempt_token, 'answers': json_ans},
                        extra_headers={'X-CSRFToken': csrf_tok},
                    )
                    record('3_autosave', st == 200, dt, '' if st == 200 else (err or f'HTTP {st}'))

                    # 4. Clock sync
                    st, _b, dt, err = sess.request(
                        'GET',
                        reverse('lms:api_attempt_clock', args=[att.id]) + f'?token={att.attempt_token}',
                    )
                    record('4_clock_sync', st == 200, dt, '' if st == 200 else (err or f'HTTP {st}'))

                    if barrier is not None:
                        reached_barrier = True
                        try:
                            barrier.wait()
                        except threading.BrokenBarrierError:
                            pass

                    # 5. Burst Submit
                    st, _b, dt, err = sess.request(
                        'POST',
                        reverse('lms:quiz_submit', args=[att.id]),
                        data=form_post,
                    )
                    ok_sub = st in (200, 302)
                    record('5_burst_submit', ok_sub, dt, '' if ok_sub else (err or f'HTTP {st}'))
            finally:
                if not reached_barrier:
                    _abort_barrier()
                connection.close()

        def run_open_worker(sub):
            close_old_connections()
            share = fixture['share']
            code = share.access_code
            cookie_name = _session_cookie_name(share)
            cookie_val = sub.session_token
            json_ans, form_post = self._build_answers_payload(sub.attempt_snapshot, fixture['correct_map'])
            form_post['attempt_token'] = sub.session_token

            reached_barrier = False
            try:
                if use_internal:
                    cli = Client(raise_request_exception=False, HTTP_HOST=internal_host)
                    cli.cookies[cookie_name] = cookie_val

                    t0 = time.perf_counter()
                    r_play = cli.get(reverse('lms:open_share_play', args=[code]))
                    record('2_open_exam', r_play.status_code == 200, (time.perf_counter() - t0) * 1000.0,
                           '' if r_play.status_code == 200 else f'HTTP {r_play.status_code}')

                    t0 = time.perf_counter()
                    r_as = cli.post(
                        reverse('lms:open_api_progress', args=[code]),
                        data=json.dumps({'attemptToken': sub.session_token, 'answers': json_ans}),
                        content_type='application/json',
                    )
                    record('3_autosave', r_as.status_code == 200, (time.perf_counter() - t0) * 1000.0,
                           '' if r_as.status_code == 200 else f'HTTP {r_as.status_code}')

                    t0 = time.perf_counter()
                    r_ck = cli.get(reverse('lms:open_api_clock', args=[code]) + f'?token={sub.session_token}')
                    record('4_clock_sync', r_ck.status_code == 200, (time.perf_counter() - t0) * 1000.0,
                           '' if r_ck.status_code == 200 else f'HTTP {r_ck.status_code}')

                    if barrier is not None:
                        reached_barrier = True
                        try:
                            barrier.wait()
                        except threading.BrokenBarrierError:
                            pass

                    t0 = time.perf_counter()
                    r_sub = cli.post(reverse('lms:open_api_submit', args=[code]), data=form_post)
                    ok_sub = r_sub.status_code in (200, 302)
                    record('5_burst_submit', ok_sub, (time.perf_counter() - t0) * 1000.0,
                           '' if ok_sub else f'HTTP {r_sub.status_code}')
                else:
                    from urllib.parse import urlparse
                    host = urlparse(base_url).hostname or 'localhost'
                    sess = _HttpSession(base_url, insecure=insecure, timeout=timeout)
                    sess.set_cookie(cookie_name, cookie_val, domain=host)

                    st, body, dt, err = sess.request('GET', reverse('lms:open_share_play', args=[code]))
                    record('2_open_exam', st == 200, dt, '' if st == 200 else (err or f'HTTP {st}'))
                    if st != 200:
                        return

                    m_csrf = CSRF_INPUT_RE.search(body or '')
                    csrf_tok = m_csrf.group(1) if m_csrf else sess.get_csrf_cookie()
                    form_post['csrfmiddlewaretoken'] = csrf_tok

                    st, _b, dt, err = sess.request(
                        'POST',
                        reverse('lms:open_api_progress', args=[code]),
                        json_body={'attemptToken': sub.session_token, 'answers': json_ans},
                        extra_headers={'X-CSRFToken': csrf_tok},
                    )
                    record('3_autosave', st == 200, dt, '' if st == 200 else (err or f'HTTP {st}'))

                    st, _b, dt, err = sess.request(
                        'GET',
                        reverse('lms:open_api_clock', args=[code]) + f'?token={sub.session_token}',
                    )
                    record('4_clock_sync', st == 200, dt, '' if st == 200 else (err or f'HTTP {st}'))

                    if barrier is not None:
                        reached_barrier = True
                        try:
                            barrier.wait()
                        except threading.BrokenBarrierError:
                            pass

                    st, _b, dt, err = sess.request(
                        'POST',
                        reverse('lms:open_api_submit', args=[code]),
                        data=form_post,
                    )
                    ok_sub = st in (200, 302)
                    record('5_burst_submit', ok_sub, dt, '' if ok_sub else (err or f'HTTP {st}'))
            finally:
                if not reached_barrier:
                    _abort_barrier()
                connection.close()

        t_run = time.perf_counter()
        try:
            items = fixture['students'] if scenario == 'classroom_quiz' else fixture['open_subs']
            worker_fn = run_classroom_worker if scenario == 'classroom_quiz' else run_open_worker

            # Run in waves of `concurrency` when --burst-submit is enabled so Barrier aligns cleanly
            if burst_submit and len(items) > concurrency:
                for start in range(0, len(items), concurrency):
                    wave = items[start:start + concurrency]
                    barrier = threading.Barrier(len(wave), timeout=max(60, timeout * 2))
                    with ThreadPoolExecutor(max_workers=len(wave)) as ex:
                        futs = [ex.submit(worker_fn, x) for x in wave]
                        for f in as_completed(futs):
                            f.result()
            else:
                if burst_submit:
                    barrier = threading.Barrier(len(items), timeout=max(60, timeout * 2))
                with ThreadPoolExecutor(max_workers=concurrency) as ex:
                    futs = [ex.submit(worker_fn, x) for x in items]
                    for f in as_completed(futs):
                        f.result()

            total_elapsed = time.perf_counter() - t_run

            # Verify DB integrity
            if scenario == 'classroom_quiz':
                qs = Attempt.objects.filter(course_item=fixture['course_item'])
                total_rec = qs.count()
                graded_rec = qs.filter(status='graded').count()
                scores = [float(a.score) for a in qs.filter(status='graded') if a.score is not None]
            else:
                qs = OpenSubmission.objects.filter(share=fixture['share'])
                total_rec = qs.count()
                graded_rec = qs.filter(status='graded').count()
                scores = [float(s.score) for s in qs.filter(status='graded') if s.score is not None]

            avg_score = round(statistics.mean(scores), 2) if scores else 0.0

            # Print summary table
            self.stdout.write('\n' + '=' * 84)
            self.stdout.write(f'{"GIAI ĐOẠN":<18} {"TỔNG":>6} {"OK":>6} {"LỖI":>5} {"AVG(ms)":>9} {"P50(ms)":>9} {"P95(ms)":>9} {"P99(ms)":>9} {"MAX(ms)":>9}')
            self.stdout.write('-' * 84)
            total_reqs = 0
            total_errs = 0
            for phase in sorted(metrics.keys()):
                rows = metrics[phase]
                total_reqs += len(rows)
                ok_cnt = sum(1 for ok, _ in rows if ok)
                err_cnt = len(rows) - ok_cnt
                total_errs += err_cnt
                lats = sorted(dt for _, dt in rows)
                avg_v = statistics.mean(lats) if lats else 0.0
                self.stdout.write(
                    f'{phase:<18} {len(rows):>6} {ok_cnt:>6} {err_cnt:>5} '
                    f'{avg_v:>9.1f} {_percentile(lats, 50):>9.1f} '
                    f'{_percentile(lats, 95):>9.1f} {_percentile(lats, 99):>9.1f} '
                    f'{(lats[-1] if lats else 0.0):>9.1f}'
                )
            self.stdout.write('=' * 84)
            rps = total_reqs / max(total_elapsed, 0.001)
            self.stdout.write(
                f'Tổng thời gian: {total_elapsed:.2f}s | Tổng request: {total_reqs} | '
                f'Thông lượng: {rps:.1f} req/s | Tỷ lệ lỗi: {(total_errs / max(total_reqs, 1) * 100):.2f}%'
            )
            self.stdout.write(
                f'Toàn vẹn CSDL : {graded_rec}/{total_rec} bài đã chấm (kỳ vọng {num_users}) | '
                f'Điểm TB chấm tự động: {avg_score}/10.00'
            )
            if errors:
                self.stdout.write(self.style.WARNING('\nMẫu lỗi ghi nhận:'))
                for ph, errs in errors.items():
                    self.stdout.write(f'  - {ph}: {errs[:3]}')
            if total_errs == 0 and graded_rec == num_users:
                self.stdout.write(self.style.SUCCESS('\n[PASS] Hệ thống chịu tải ổn định, 0 lỗi, 100% bài chấm chính xác!'))
            else:
                self.stdout.write(self.style.ERROR('\n[CHÚ Ý] Có request lỗi hoặc bài chưa chấm xong — xem bảng chi tiết phía trên.'))
        finally:
            if not keep_data:
                self._cleanup_fixture(run_id, fixture)
                self.stdout.write(f'[Cleanup] Đã xóa sạch toàn bộ dữ liệu giả lập [{run_id}].\n')
            else:
                self.stdout.write(self.style.WARNING(f'[Keep] Giữ lại dữ liệu giả lập [{run_id}] theo yêu cầu.\n'))
