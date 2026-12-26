"""Phase 21 Security Hardening Regression Tests for CSOJ LMS Assessment & Evaluation."""

import ast
from datetime import timedelta
from decimal import Decimal
import io
import json
import os
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
import openpyxl

from judge.models import Profile
from lms.models import (
    AntiCheatLog,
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
    Subject,
)
from lms.resources import get_handler
from lms.services.english_skills import sign_listening_lease, verify_listening_lease
from lms.services.export_excel import export_gradebook_xlsx
from lms.services.grading import submit_attempt_score
from lms.services.scoring import build_quiz_attempt_snapshot
from lms.views.open_access import _session_cookie_name


class AssessmentSecurityHardeningTest(TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='lms_sec_test_')
        self.settings_ov = override_settings(LMS_PRIVATE_STORAGE_ROOT=self.tmpdir)
        self.settings_ov.enable()

        self.teacher = User.objects.create_user('sec_gv', password='pw', is_staff=True)
        self.prof_gv = Profile.objects.create(user=self.teacher)
        self.student = User.objects.create_user('sec_hs', password='pw', first_name='=CMD|', last_name='A0')
        self.prof_hs = Profile.objects.create(user=self.student)

        self.subj = Subject.objects.create(name='Tin học', code='SECTIN')
        self.course = Course.objects.create(title='Lớp Bảo mật', owner=self.prof_gv, subject=self.subj)
        self.classroom = Classroom.objects.create(name='12SEC', course=self.course, created_by=self.prof_gv)
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.prof_hs, role='student', status='active')
        self.mod = Module.objects.create(course=self.course, title='Module 1')

        # CT 2018 Quiz
        self.quiz = Quiz.objects.create(title='Đề CT2018 Bảo mật', owner=self.prof_gv, subject=self.subj)
        self.q1 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, question_type='mcq', cognitive_level='NB',
            stem='1 + 1 = ?',
            payload={'choices': [{'key': 'A', 'text': '1'}, {'key': 'B', 'text': '2'}], 'correct': 'B'},
            default_points=Decimal('10.00'),
        )
        QuizQuestion.objects.create(quiz=self.quiz, question=self.q1, order=0, points=Decimal('10.00'))
        self.res_quiz = Resource.objects.create(
            title=self.quiz.title, owner=self.prof_gv, subject=self.subj, handler_code='quiz',
        )
        get_handler('quiz').on_save(self.res_quiz, {'quiz': self.quiz}, user=self.teacher)
        self.ci_quiz = CourseItem.objects.create(
            module=self.mod, resource=self.res_quiz, pinned_version=self.res_quiz.current_version,
            max_score=Decimal('10.00'),
        )

        # HTML AI resource
        self.res_html = Resource.objects.create(
            title='HTML AI Test', owner=self.prof_gv, subject=self.subj, handler_code='html_ai',
        )
        self.res_html.create_new_version(payload={'entry_file': 'index.html'}, created_by=self.prof_gv)
        self.ci_html = CourseItem.objects.create(
            module=self.mod, resource=self.res_html, pinned_version=self.res_html.current_version,
            max_score=Decimal('10.00'),
        )

        # Listening resource with real dummy audio file & max_plays=1
        audio_dir = os.path.join(self.tmpdir, 'listening_audio')
        os.makedirs(audio_dir, exist_ok=True)
        self.audio_rel = os.path.join('listening_audio', 'p1.mp3')
        with open(os.path.join(self.tmpdir, self.audio_rel), 'wb') as fh:
            fh.write(b'ID3FAKEAUDIOBYTES' * 20)

        self.parts = [{
            'id': 'p1',
            'title': 'Part 1',
            'instructions': 'Listen carefully.',
            'audio_path': self.audio_rel,
            'audio_filename': 'p1.mp3',
            'max_plays': 1,
            'allow_seek': False,
            'transcript': 'SECRET TRANSCRIPT TEXT',
            'questions': [{
                'id': 'lq1',
                'number': 1,
                'type': 'mcq',
                'prompt': 'What is the answer?',
                'points': '1.00',
                'choices': [{'key': 'A', 'text': 'One'}, {'key': 'B', 'text': 'Two'}],
                'correct': 'A',
                'explanation': 'SECRET EXPLANATION',
            }],
        }]
        self.res_lst = Resource.objects.create(
            title='Listening Security', owner=self.prof_gv, subject=self.subj, handler_code='english_listening',
        )
        self.res_lst.create_new_version(payload={'parts': self.parts}, created_by=self.prof_gv)
        self.ci_lst = CourseItem.objects.create(
            module=self.mod, resource=self.res_lst, pinned_version=self.res_lst.current_version,
            max_score=Decimal('10.00'),
        )

    def tearDown(self):
        self.settings_ov.disable()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_critical_01_client_score_blocked_on_server_graded_quiz_classroom_and_open_qr(self):
        c = Client()
        c.force_login(self.student)

        # Classroom Quiz: forging JSON score=10 to api_attempt_submit MUST fail with 400
        snap = build_quiz_attempt_snapshot(self.quiz)
        att_quiz = Attempt.objects.create(
            course_item=self.ci_quiz, profile=self.prof_hs, attempt_number=1,
            status='in_progress', max_score=Decimal('10.00'), attempt_snapshot=snap,
        )
        resp = c.post(
            reverse('lms:api_attempt_submit', args=[att_quiz.id]),
            data=json.dumps({'attemptToken': att_quiz.attempt_token, 'score': 10, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 400)
        att_quiz.refresh_from_db()
        self.assertEqual(att_quiz.status, 'in_progress')
        self.assertIsNone(att_quiz.score)

        # Classroom HTML AI: legitimate JSON submission STILL succeeds (HTTP 200)
        att_html = Attempt.objects.create(
            course_item=self.ci_html, profile=self.prof_hs, attempt_number=1,
            status='in_progress', started_at=timezone.now() - timedelta(seconds=30),
            max_score=Decimal('10.00'),
        )
        ok_resp = c.post(
            reverse('lms:api_attempt_submit', args=[att_html.id]),
            data=json.dumps({'attemptToken': att_html.attempt_token, 'score': 8, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(ok_resp.status_code, 200)
        att_html.refresh_from_db()
        self.assertEqual(att_html.score, Decimal('8.00'))

        # Open QR Quiz: forging JSON score=10 to open_api_submit MUST fail with 400
        share_q = OpenAccessShare.objects.create(
            title='QR Quiz Sec', owner=self.prof_gv, quiz=self.quiz, max_score=Decimal('10.00'),
        )
        sub_q = OpenSubmission.objects.create(
            share=share_q, full_name='HS QR', class_name='12A',
            status='in_progress', max_score=Decimal('10.00'), attempt_snapshot=snap,
        )
        c_guest = Client()
        c_guest.cookies[_session_cookie_name(share_q)] = sub_q.session_token
        qr_resp = c_guest.post(
            reverse('lms:open_api_submit', args=[share_q.access_code]),
            data=json.dumps({'attemptToken': sub_q.session_token, 'score': 10, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(qr_resp.status_code, 400)
        sub_q.refresh_from_db()
        self.assertEqual(sub_q.status, 'in_progress')
        self.assertIsNone(sub_q.score)

    def test_medium_02_html_ai_score_mismatch_flagged(self):
        att = Attempt.objects.create(
            course_item=self.ci_html, profile=self.prof_hs, attempt_number=1,
            status='in_progress', started_at=timezone.now() - timedelta(seconds=60),
            max_score=Decimal('10.00'),
        )
        ok, _ = submit_attempt_score(
            att,
            raw_score=10,
            raw_max_score=10,
            detail={'items': [{'id': 'q1', 'score': 0, 'max_score': 5}, {'id': 'q2', 'score': 2, 'max_score': 5}]},
        )
        self.assertTrue(ok)
        att.refresh_from_db()
        self.assertTrue(att.cheat_flag)
        self.assertTrue((att.result_detail or {}).get('score_mismatch_flag'))
        self.assertTrue(AntiCheatLog.objects.filter(attempt=att).exists())

    def test_high_01_locked_listening_blocked_no_answer_or_transcript_leak(self):
        c = Client()
        c.force_login(self.student)
        att = Attempt.objects.create(
            course_item=self.ci_lst, profile=self.prof_hs, attempt_number=1,
            status='locked', max_score=Decimal('10.00'),
            attempt_snapshot={'parts': self.parts},
        )
        resp = c.post(
            reverse('lms:api_listening_submit', args=[att.id]),
            data=json.dumps({'responses': {'lq1': 'A'}}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn('SECRET TRANSCRIPT', resp.content.decode('utf-8'))

        # Open QR locked listening also returns 403
        share_l = OpenAccessShare.objects.create(
            title='QR Listening Sec', owner=self.prof_gv, resource=self.res_lst, max_score=Decimal('10.00'),
        )
        sub_l = OpenSubmission.objects.create(
            share=share_l, full_name='HS Locked', class_name='12A',
            status='locked', max_score=Decimal('10.00'),
            attempt_snapshot={'parts': self.parts},
        )
        c_guest = Client()
        c_guest.cookies[_session_cookie_name(share_l)] = sub_l.session_token
        r_qr = c_guest.post(
            reverse('lms:open_api_submit', args=[share_l.access_code]),
            data=json.dumps({'responses': {'lq1': 'A'}}),
            content_type='application/json',
        )
        self.assertEqual(r_qr.status_code, 403)
        self.assertNotIn('SECRET TRANSCRIPT', r_qr.content.decode('utf-8'))

    def test_high_02_listening_audio_enforces_signed_lease_for_max_plays(self):
        c = Client()
        c.force_login(self.student)
        att = Attempt.objects.create(
            course_item=self.ci_lst, profile=self.prof_hs, attempt_number=1,
            status='in_progress', max_score=Decimal('10.00'),
            attempt_snapshot={'parts': self.parts},
            answers={'play_counts': {}, 'responses': {}},
        )
        # 1. Direct request WITHOUT lease -> 403
        audio_url = reverse('lms:secure_listening_audio', args=[self.ci_lst.id, 'p1'])
        self.assertEqual(c.get(audio_url).status_code, 403)
        # 2. Tampered lease -> 403
        self.assertEqual(c.get(audio_url + '?lease=fake:token:1:1').status_code, 403)
        # 3. Wrong-scope lease -> 403
        bad_lease = sign_listening_lease(scope='open', record_id=att.id, part_id='p1', play_no=1)
        self.assertFalse(verify_listening_lease(bad_lease, scope='attempt', record_id=att.id, part_id='p1'))
        self.assertEqual(c.get(audio_url + f'?lease={bad_lease}').status_code, 403)
        # 4. Play tick grants valid lease -> audio streams HTTP 200
        tick1 = c.post(
            reverse('lms:api_listening_play_tick', args=[att.id]),
            data=json.dumps({'part_id': 'p1'}),
            content_type='application/json',
        )
        self.assertEqual(tick1.status_code, 200)
        d1 = tick1.json()
        self.assertTrue(d1['allowed'])
        self.assertTrue(d1['audio_url'].startswith(audio_url + '?lease='))
        self.assertEqual(c.get(d1['audio_url']).status_code, 200)
        # 5. Second play tick blocked (max_plays=1) -> 400
        tick2 = c.post(
            reverse('lms:api_listening_play_tick', args=[att.id]),
            data=json.dumps({'part_id': 'p1'}),
            content_type='application/json',
        )
        self.assertEqual(tick2.status_code, 400)

        # Open QR Listening lease enforcement
        share_l = OpenAccessShare.objects.create(
            title='QR Listening Lease', owner=self.prof_gv, resource=self.res_lst, max_score=Decimal('10.00'),
        )
        sub_l = OpenSubmission.objects.create(
            share=share_l, full_name='HS Lease', class_name='12A',
            status='in_progress', max_score=Decimal('10.00'),
            attempt_snapshot={'parts': self.parts},
            answers={'play_counts': {}, 'responses': {}},
        )
        c_guest = Client()
        c_guest.cookies[_session_cookie_name(share_l)] = sub_l.session_token
        qr_audio = reverse('lms:open_listening_audio', args=[share_l.access_code, 'p1'])
        self.assertEqual(c_guest.get(qr_audio).status_code, 403)
        t_qr = c_guest.post(
            reverse('lms:open_api_listening_play_tick', args=[share_l.access_code]),
            data=json.dumps({'part_id': 'p1'}),
            content_type='application/json',
        )
        self.assertEqual(t_qr.status_code, 200)
        self.assertEqual(c_guest.get(t_qr.json()['audio_url']).status_code, 200)

    def test_medium_03_gradebook_excel_formula_injection_sanitized(self):
        xlsx_bytes = export_gradebook_xlsx(self.classroom)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb['SoDiem']
        name_val = str(ws['C5'].value or '')
        self.assertTrue(name_val.startswith("'="), f'Expected formula neutralization, got {name_val!r}')

    def test_medium_04_and_low_02_token_mismatch_blocked(self):
        c = Client()
        c.force_login(self.student)
        snap = build_quiz_attempt_snapshot(self.quiz)
        att = Attempt.objects.create(
            course_item=self.ci_quiz, profile=self.prof_hs, attempt_number=1,
            status='in_progress', max_score=Decimal('10.00'), attempt_snapshot=snap,
        )
        # Wrong attempt_token on Quiz submit -> 403
        r_bad = c.post(reverse('lms:quiz_submit', args=[att.id]), {'attempt_token': 'WRONG'})
        self.assertEqual(r_bad.status_code, 403)
        # Open QR anti-cheat without attemptToken -> 403
        share_q = OpenAccessShare.objects.create(
            title='QR AC Token', owner=self.prof_gv, quiz=self.quiz, max_score=Decimal('10.00'),
        )
        sub_q = OpenSubmission.objects.create(
            share=share_q, full_name='HS AC', class_name='12A',
            status='in_progress', max_score=Decimal('10.00'),
        )
        c_guest = Client()
        c_guest.cookies[_session_cookie_name(share_q)] = sub_q.session_token
        r_ac_no_tok = c_guest.post(
            reverse('lms:open_api_anti_cheat', args=[share_q.access_code]),
            data=json.dumps({'event_type': 'tab_switch'}),
            content_type='application/json',
        )
        self.assertEqual(r_ac_no_tok.status_code, 403)
        r_ac_ok = c_guest.post(
            reverse('lms:open_api_anti_cheat', args=[share_q.access_code]),
            data=json.dumps({'event_type': 'tab_switch', 'attemptToken': sub_q.session_token}),
            content_type='application/json',
        )
        self.assertEqual(r_ac_ok.status_code, 200)

    def test_low_01_no_duplicate_functions_in_open_access_views(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'views', 'open_access.py')
        with open(path, 'r', encoding='utf-8') as fh:
            tree = ast.parse(fh.read())
        seen = {}
        dups = []
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                if node.name in seen:
                    dups.append((node.name, seen[node.name], node.lineno))
                else:
                    seen[node.name] = node.lineno
        self.assertEqual(dups, [], f'Duplicate functions found in open_access.py: {dups}')


class HighConcurrencyXAccelTests(TestCase):
    """Verify X-Accel-Redirect offload, safe FileResponse fallback, audio headers, and Markdown LRU cache."""

    def test_build_private_file_response_fallback_and_x_accel(self):
        import os
        from django.http import FileResponse
        from django.test import override_settings
        from lms.services.storage import build_private_file_response, safe_resolve_private_path

        rel = 'docs/test_xaccel_sample.pdf'
        abs_p = safe_resolve_private_path(rel)
        os.makedirs(os.path.dirname(abs_p), exist_ok=True)
        with open(abs_p, 'wb') as fh:
            fh.write(b'%PDF-1.4 sample')

        try:
            # Default: FileResponse fallback
            with override_settings(LMS_USE_X_ACCEL_REDIRECT=False):
                r_fb = build_private_file_response(abs_p, content_type='application/pdf', filename='đề thi.pdf')
                self.assertIsInstance(r_fb, FileResponse)
                self.assertNotIn('X-Accel-Redirect', r_fb)
                r_fb.close()

            # Enabled: Nginx X-Accel-Redirect offload with RFC 5987 filename & nosniff
            with override_settings(LMS_USE_X_ACCEL_REDIRECT=True, LMS_X_ACCEL_PREFIX='/_lms_internal'):
                r_xa = build_private_file_response(
                    abs_p,
                    content_type='application/pdf',
                    as_attachment=True,
                    filename='đề thi 2026.pdf',
                )
                self.assertEqual(r_xa['X-Accel-Redirect'], '/_lms_internal/docs/test_xaccel_sample.pdf')
                self.assertEqual(r_xa['X-Content-Type-Options'], 'nosniff')
                self.assertIn('attachment;', r_xa['Content-Disposition'])
                self.assertIn("filename*=UTF-8''", r_xa['Content-Disposition'])
                self.assertEqual(r_xa.content, b'')
        finally:
            if os.path.exists(abs_p):
                os.remove(abs_p)

    def test_stream_private_audio_x_accel_preserves_security_headers(self):
        import os
        from django.test import RequestFactory, override_settings
        from lms.services.english_skills import stream_private_audio_response
        from lms.services.storage import safe_resolve_private_path

        rel = 'audio/test_xaccel_track.mp3'
        abs_p = safe_resolve_private_path(rel)
        os.makedirs(os.path.dirname(abs_p), exist_ok=True)
        with open(abs_p, 'wb') as fh:
            fh.write(b'ID3\x03\x00\x00\x00\x00\x00\x00test')

        req = RequestFactory().get('/lms/secure/listening/1/part1/')
        try:
            with override_settings(LMS_USE_X_ACCEL_REDIRECT=True, LMS_X_ACCEL_PREFIX='/_lms_internal'):
                resp = stream_private_audio_response(req, abs_p)
                self.assertEqual(resp['X-Accel-Redirect'], '/_lms_internal/audio/test_xaccel_track.mp3')
                self.assertEqual(resp['Accept-Ranges'], 'bytes')
                self.assertEqual(resp['Content-Disposition'], 'inline')
                self.assertIn('no-store', resp['Cache-Control'])
                self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
        finally:
            if os.path.exists(abs_p):
                os.remove(abs_p)

    def test_markdown_render_lru_cache_consistency(self):
        from lms.services.markdown_render import _render_lms_markdown_cached, render_lms_markdown

        sample = 'Tính $a^2 + b^2$ với `a = 3` và <script>alert(1)</script>'
        _render_lms_markdown_cached.cache_clear()
        out1 = str(render_lms_markdown(sample))
        out2 = str(render_lms_markdown(sample))
        self.assertEqual(out1, out2)
        self.assertNotIn('<script>', out1)
        self.assertGreaterEqual(_render_lms_markdown_cached.cache_info().hits, 1)
