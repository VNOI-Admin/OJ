"""Phase 9 unit tests: Open Access Learning (offline QR, Projector Live Counter, Guest/CSOJ check-in & multi-filter gradebook)."""

from datetime import timedelta
from decimal import Decimal
import io
import json

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
import openpyxl

from judge.models import Profile
from lms.models import (
    OpenAccessShare,
    OpenSubmission,
    Question,
    Quiz,
    QuizQuestion,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.open_access import normalize_class_name


class LmsOpenAccessTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='OPEN_TIN', name='Tin học Mở')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.teacher_a = User.objects.create_user('open_gv_a', 'oga@csoj.test', 'pass12345')
        cls.teacher_a.user_permissions.add(perm)
        cls.prof_a = Profile.objects.create(user=cls.teacher_a)

        cls.teacher_b = User.objects.create_user('open_gv_b', 'ogb@csoj.test', 'pass12345')
        cls.teacher_b.user_permissions.add(perm)
        cls.prof_b = Profile.objects.create(user=cls.teacher_b)

        cls.student_user = User.objects.create_user(
            'open_hs1', 'ohs1@csoj.test', 'pass12345', first_name='Nguyễn', last_name='An',
        )
        cls.stu_prof = Profile.objects.create(user=cls.student_user)

        # HTML+JS AI Resource
        cls.res_html = Resource.objects.create(
            title='Mô phỏng Thuật toán Sắp xếp',
            owner=cls.prof_a,
            subject=cls.subject,
            handler_code='html_ai',
            config={'default_max_score': 10, 'time_limit_minutes': 20, 'lockdown_anti_inspect': True},
        )
        html_file = SimpleUploadedFile(
            'index.html',
            b'<!DOCTYPE html><html><body><h1>Sort Sim</h1><script>console.log("ok");</script></body></html>',
            content_type='text/html',
        )
        get_handler('html_ai').on_save(cls.res_html, {'package_file': html_file}, user=cls.teacher_a)

        # Embed URL Resource
        cls.res_embed = Resource.objects.create(
            title='GeoGebra Hàm số',
            owner=cls.prof_a,
            subject=cls.subject,
            handler_code='embed_url',
        )
        get_handler('embed_url').on_save(
            cls.res_embed,
            {'embed_url': 'https://example.com/geogebra', 'iframe_height': 520, 'allow_self_complete': True},
            user=cls.teacher_a,
        )

        # Standalone CT 2018 Quiz (MCQ + True/False + Short Answer + Essay)
        cls.q_mcq = Question.objects.create(
            owner=cls.prof_a,
            subject=cls.subject,
            question_type='mcq',
            stem='Độ phức tạp tìm kiếm nhị phân là gì?',
            payload={
                'choices': [
                    {'key': 'A', 'text': 'O(N)'},
                    {'key': 'B', 'text': 'O(log N)'},
                    {'key': 'C', 'text': 'O(N^2)'},
                    {'key': 'D', 'text': 'O(1)'},
                ],
                'correct': 'B',
            },
        )
        cls.q_tf = Question.objects.create(
            owner=cls.prof_a,
            subject=cls.subject,
            question_type='true_false',
            stem='Xét các mệnh đề về Python:',
            payload={
                'statements': [
                    {'key': 'a', 'text': 'List có thể thay đổi', 'is_true': True},
                    {'key': 'b', 'text': 'Tuple có thể thay đổi', 'is_true': False},
                    {'key': 'c', 'text': 'Dict lưu cặp key-value', 'is_true': True},
                    {'key': 'd', 'text': 'Set cho phép trùng lặp', 'is_true': False},
                ],
            },
        )
        cls.q_short = Question.objects.create(
            owner=cls.prof_a,
            subject=cls.subject,
            question_type='short_answer',
            stem='Giá trị 2^10 bằng bao nhiêu?',
            payload={'accepted_answers': ['1024'], 'case_sensitive': False},
        )
        cls.q_essay = Question.objects.create(
            owner=cls.prof_a,
            subject=cls.subject,
            question_type='essay',
            stem='Giải thích ngắn gọn ưu điểm của quy hoạch động.',
            payload={'sample_answer': 'Ghi nhớ bài toán con gối nhau SECRET_RUBRIC_KEY'},
        )
        cls.quiz = Quiz.objects.create(
            title='Kiểm tra 15 phút CT 2018',
            owner=cls.prof_a,
            subject=cls.subject,
            tf_scoring_mode='progressive',
            shuffle_questions=False,
            shuffle_choices=False,
        )
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q_mcq, order=0, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q_tf, order=1, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q_short, order=2, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q_essay, order=3, points=Decimal('2.50'))

    # ------------------------------------------------------------------
    # 1. Normalization & 1-click Quick-Create (multiple shares per item)
    # ------------------------------------------------------------------
    def test_class_name_normalization(self):
        self.assertEqual(normalize_class_name('lớp 10 a 1'), '10A1')
        self.assertEqual(normalize_class_name('Lop: 11B2'), '11B2')
        self.assertEqual(normalize_class_name('  12 a 10  '), '12A10')
        self.assertEqual(normalize_class_name('Class 10 Tin'), '10 TIN')
        self.assertEqual(normalize_class_name(''), '')

    def test_quick_create_multiple_shares_for_resource_and_quiz(self):
        c = Client()
        c.force_login(self.teacher_a)

        # Create 2 distinct shares for the same HTML resource (e.g., 2 classes)
        r1 = c.post(reverse('lms:open_share_quick_create'), {
            'resource_id': self.res_html.id,
            'title': 'Phiên 10A1',
            'suggested_classes': '10A1, 10A2',
        })
        self.assertEqual(r1.status_code, 302)

        r2 = c.post(reverse('lms:open_share_quick_create'), {
            'resource_id': self.res_html.id,
            'title': 'Phiên 10A3',
            'open_projector': '1',
        })
        self.assertEqual(r2.status_code, 302)
        self.assertIn('/projector/', r2['Location'])

        # Create share for standalone Quiz
        r3 = c.post(reverse('lms:open_share_quick_create'), {
            'quiz_id': self.quiz.id,
            'title': 'Thi mở CT 2018',
        })
        self.assertEqual(r3.status_code, 302)

        shares = list(OpenAccessShare.objects.filter(owner=self.prof_a))
        self.assertEqual(len(shares), 3)
        codes = {s.access_code for s in shares}
        self.assertEqual(len(codes), 3)
        for code in codes:
            self.assertEqual(len(code), 6)

    # ------------------------------------------------------------------
    # 2. Public Portal (/lms/go/), Guest Check-in, Honeypot, Passcode, Auto-Resume
    # ------------------------------------------------------------------
    def test_code_portal_and_guest_checkin_guards(self):
        share = OpenAccessShare.objects.create(
            resource=self.res_html,
            owner=self.prof_a,
            passcode='2026',
            suggested_classes='10A1, 10A2',
            collect_student_code=True,
            max_attempts=2,
        )
        guest = Client()

        # GET /lms/go/ stays inside LMS nav with Back-to-CSOJ button & breadcrumb
        resp_go = guest.get(reverse('lms:open_code_portal'))
        self.assertEqual(resp_go.status_code, 200)
        self.assertContains(resp_go, 'lms-subnav')
        self.assertContains(resp_go, 'Về CSOJ')
        self.assertContains(resp_go, 'lms-breadcrumb-bar')

        # Logged-in student visiting /lms/go/ retains full LMS student navigation
        c_stu = Client()
        c_stu.force_login(self.student_user)
        resp_go_stu = c_stu.get(reverse('lms:open_code_portal'))
        self.assertEqual(resp_go_stu.status_code, 200)
        self.assertContains(resp_go_stu, 'Tổng quan')
        self.assertContains(resp_go_stu, 'Lớp học')
        self.assertContains(resp_go_stu, 'Về CSOJ')
        self.assertNotContains(resp_go_stu, 'Kho học liệu')

        # Unknown code
        resp_bad = guest.post(reverse('lms:open_code_portal'), {'access_code': 'ZZZZZZ'})
        self.assertEqual(resp_bad.status_code, 200)
        self.assertContains(resp_bad, 'Không tìm thấy học liệu mở')

        # Valid code (lowercase + spaces) -> redirect to checkin
        resp_ok = guest.post(reverse('lms:open_code_portal'), {'access_code': f' {share.access_code.lower()} '})
        self.assertRedirects(resp_ok, reverse('lms:open_share_checkin', args=[share.access_code]))

        checkin_url = reverse('lms:open_share_checkin', args=[share.access_code])
        # Honeypot triggered -> rejected
        resp_hp = guest.post(checkin_url, {
            'full_name': 'Bot Spam',
            'class_name': '10A1',
            'student_code': 'HS001',
            'passcode': '2026',
            'website': 'http://spam.invalid',
        })
        self.assertEqual(resp_hp.status_code, 200)
        self.assertEqual(OpenSubmission.objects.filter(share=share).count(), 0)

        # Wrong passcode -> rejected
        resp_wp = guest.post(checkin_url, {
            'full_name': 'Trần Bình',
            'class_name': 'lớp 10 a 1',
            'student_code': 'HS001',
            'passcode': 'WRONG',
        })
        self.assertEqual(resp_wp.status_code, 200)
        self.assertContains(resp_wp, 'Mật khẩu phòng không chính xác')
        self.assertEqual(OpenSubmission.objects.filter(share=share).count(), 0)

        # Valid guest check-in -> creates 1 OpenSubmission, normalizes class name, sets HttpOnly cookie
        resp_in = guest.post(checkin_url, {
            'full_name': 'Trần Bình',
            'class_name': 'lớp 10 a 1',
            'student_code': 'HS001',
            'passcode': '2026',
        })
        self.assertRedirects(resp_in, reverse('lms:open_share_play', args=[share.access_code]))
        sub = OpenSubmission.objects.get(share=share)
        self.assertEqual(sub.class_name, '10A1')
        self.assertEqual(sub.student_code, 'HS001')
        self.assertIsNone(sub.profile)
        cookie_key = f'lms_open_sess_{share.id}'
        self.assertIn(cookie_key, guest.cookies)
        self.assertTrue(guest.cookies[cookie_key]['httponly'])

        # Revisiting checkin while in_progress auto-resumes directly to play (no duplicate!)
        resp_resume = guest.get(checkin_url)
        self.assertRedirects(resp_resume, reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(OpenSubmission.objects.filter(share=share).count(), 1)

    def test_require_login_enforced_for_anonymous(self):
        share = OpenAccessShare.objects.create(
            resource=self.res_embed,
            owner=self.prof_a,
            require_login=True,
        )
        anon = Client()
        resp = anon.get(reverse('lms:open_share_checkin', args=[share.access_code]))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp['Location'])

        # Logged-in CSOJ student enters smoothly & links Profile
        stu_client = Client()
        stu_client.force_login(self.student_user)
        resp_in = stu_client.post(reverse('lms:open_share_checkin', args=[share.access_code]), {
            'full_name': 'Nguyễn An',
            'class_name': '11A2',
        })
        self.assertRedirects(resp_in, reverse('lms:open_share_play', args=[share.access_code]))
        sub = OpenSubmission.objects.get(share=share)
        self.assertEqual(sub.profile_id, self.stu_prof.id)

    # ------------------------------------------------------------------
    # 3. Guest HTML+JS Play, Strict CSP + Anti-Inspect, Rich Submit & Receipt IDOR
    # ------------------------------------------------------------------
    def test_guest_html_ai_play_submit_and_receipt_isolation(self):
        share = OpenAccessShare.objects.create(
            resource=self.res_html,
            owner=self.prof_a,
            max_score=Decimal('10.00'),
            time_limit_minutes=15,
            lockdown_anti_inspect=True,
        )
        guest1 = Client()
        guest1.post(reverse('lms:open_share_checkin', args=[share.access_code]), {
            'full_name': 'Lê Minh',
            'class_name': '10A2',
        })
        sub = OpenSubmission.objects.get(share=share)
        # Backdate started_at by 30s so suspicious_speed isn't triggered
        OpenSubmission.objects.filter(pk=sub.pk).update(started_at=timezone.now() - timedelta(seconds=30))

        # Play view renders clean HTML shell
        resp_play = guest1.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(resp_play.status_code, 200)
        self.assertContains(resp_play, 'Mô phỏng Thuật toán Sắp xếp')

        # Serving HTML asset injects anti-inspect guard & origin-locked CSP
        asset_url = reverse('lms:open_html_ai_asset', args=[share.access_code, 'index.html'])
        resp_asset = guest1.get(asset_url)
        self.assertEqual(resp_asset.status_code, 200)
        self.assertIn('CSOJ_LMS_VIOLATION', resp_asset.content.decode('utf-8'))
        self.assertIn('Content-Security-Policy', resp_asset)
        self.assertNotIn('https:', resp_asset['Content-Security-Policy'])

        # Another anonymous browser cannot fetch asset without valid cookie
        guest2 = Client()
        self.assertEqual(guest2.get(asset_url).status_code, 403)

        # Submit rich HTML+JS payload
        submit_url = reverse('lms:open_api_submit', args=[share.access_code])
        payload = {
            'attemptToken': sub.session_token,
            'score': 8,
            'maxScore': 10,
            'summary': 'Hoàn thành 4/5 bước sắp xếp',
            'hints_used': 1,
            'items': [
                {'label': 'Bước 1', 'is_correct': True, 'score': 2, 'max_score': 2},
                {'label': 'Bước 2', 'is_correct': True, 'score': 2, 'max_score': 2},
                {'label': 'Bước 3', 'is_correct': True, 'score': 2, 'max_score': 2},
                {'label': 'Bước 4', 'is_correct': True, 'score': 2, 'max_score': 2},
                {'label': 'Bước 5', 'is_correct': False, 'score': 0, 'max_score': 2},
            ],
        }
        resp_sub = guest1.post(submit_url, data=json.dumps(payload), content_type='application/json')
        self.assertEqual(resp_sub.status_code, 200)
        body = resp_sub.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['score'], '8.00')

        sub.refresh_from_db()
        self.assertEqual(sub.status, 'graded')
        self.assertEqual(sub.score, Decimal('8.00'))
        self.assertEqual(sub.result_detail['correct_count'], 4)
        self.assertEqual(sub.result_detail['total_questions'], 5)

        # Guest1 sees own receipt; Guest2 gets 403 IDOR block; Teacher A (owner) can view
        receipt_url = reverse('lms:open_share_receipt', args=[share.access_code, sub.id])
        resp_r1 = guest1.get(receipt_url)
        self.assertEqual(resp_r1.status_code, 200)
        self.assertContains(resp_r1, sub.receipt_code)

        self.assertEqual(guest2.get(receipt_url).status_code, 403)

        c_t = Client()
        c_t.force_login(self.teacher_a)
        self.assertEqual(c_t.get(receipt_url).status_code, 200)

    # ------------------------------------------------------------------
    # 4. Guest CT 2018 Quiz Play (No Answer Leak) + Auto Grading + Teacher Manual Grade
    # ------------------------------------------------------------------
    def test_guest_quiz_no_leak_and_manual_essay_grade(self):
        share = OpenAccessShare.objects.create(
            quiz=self.quiz,
            owner=self.prof_a,
            max_score=Decimal('10.00'),
        )
        guest = Client()
        guest.post(reverse('lms:open_share_checkin', args=[share.access_code]), {
            'full_name': 'Phạm Hoa',
            'class_name': '12A1',
            'cohort_label': 'Đội tuyển',
        })
        sub = OpenSubmission.objects.get(share=share)

        # Play page must NEVER leak essay sample answer or short_answer accepted key
        resp_play = guest.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(resp_play.status_code, 200)
        html_text = resp_play.content.decode('utf-8')
        self.assertNotIn('SECRET_RUBRIC_KEY', html_text)
        self.assertNotIn('1024', html_text)

        # Submit all 4 CT 2018 question types:
        # MCQ right (2.5), TF 4/4 right (2.5), Short right (2.5), Essay text (needs manual)
        post_data = {
            f'q_{self.q_mcq.id}': 'B',
            f'q_{self.q_tf.id}_a': 'true',
            f'q_{self.q_tf.id}_b': 'false',
            f'q_{self.q_tf.id}_c': 'true',
            f'q_{self.q_tf.id}_d': 'false',
            f'q_{self.q_short.id}': '1024',
            f'q_{self.q_essay.id}': 'Tránh tính lặp lại bài toán con.',
        }
        resp_sub = guest.post(reverse('lms:open_api_submit', args=[share.access_code]), post_data)
        self.assertRedirects(resp_sub, reverse('lms:open_share_receipt', args=[share.access_code, sub.id]))

        sub.refresh_from_db()
        self.assertEqual(sub.score, Decimal('7.50'))
        self.assertTrue(sub.needs_manual_grading)
        self.assertEqual(sub.status, 'submitted')

        # Teacher manually updates total score after grading essay -> 9.50
        c_t = Client()
        c_t.force_login(self.teacher_a)
        resp_mg = c_t.post(reverse('lms:open_submission_manual_grade', args=[share.id, sub.id]), {
            'score': '9.50',
            'feedback': 'Bài tự luận giải thích rõ ràng.',
        })
        self.assertRedirects(resp_mg, reverse('lms:open_share_detail', args=[share.id]))
        sub.refresh_from_db()
        self.assertEqual(sub.score, Decimal('9.50'))
        self.assertEqual(sub.status, 'graded')
        self.assertFalse(sub.needs_manual_grading)
        self.assertEqual(sub.result_detail['teacher_feedback'], 'Bài tự luận giải thích rõ ràng.')

    # ------------------------------------------------------------------
    # 5. Anti-Cheat Auto-Lock
    # ------------------------------------------------------------------
    def test_open_anticheat_auto_locks_at_threshold(self):
        share = OpenAccessShare.objects.create(
            resource=self.res_html,
            owner=self.prof_a,
            max_tab_switches=2,
        )
        guest = Client()
        guest.post(reverse('lms:open_share_checkin', args=[share.access_code]), {
            'full_name': 'Ngô Vi Phạm',
            'class_name': '10A5',
        })
        ac_url = reverse('lms:open_api_anti_cheat', args=[share.access_code])
        sub = OpenSubmission.objects.get(share=share)
        r1 = guest.post(
            ac_url,
            data=json.dumps({'event_type': 'tab_switch', 'detail': 'Lần 1', 'attemptToken': sub.session_token}),
            content_type='application/json',
        )
        self.assertEqual(r1.status_code, 200)
        self.assertFalse(r1.json()['locked'])

        r2 = guest.post(
            ac_url,
            data=json.dumps({'event_type': 'exit_fullscreen', 'detail': 'Lần 2', 'attemptToken': sub.session_token}),
            content_type='application/json',
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()['locked'])

        sub.refresh_from_db()
        self.assertEqual(sub.status, 'locked')
        self.assertTrue(sub.cheat_flag)
        self.assertEqual(sub.violation_count, 2)

    # ------------------------------------------------------------------
    # 6. Projector QR SVG/PNG, Live Stats HTMX, Multi-Filter, Deduplication, XLSX & Cross-Teacher RBAC
    # ------------------------------------------------------------------
    def test_teacher_projector_filters_xlsx_and_cross_teacher_isolation(self):
        share = OpenAccessShare.objects.create(
            resource=self.res_html,
            owner=self.prof_a,
            title='Kiểm tra diện rộng khối 10',
            max_score=Decimal('10.00'),
        )
        now = timezone.now()
        # Same student 2 attempts (6.00 then 9.00) in 10A1
        s1 = OpenSubmission.objects.create(
            share=share, full_name='Học sinh A', class_name='10A1', cohort_label='Đội tuyển',
            attempt_number=1, status='graded', score=Decimal('6.00'), max_score=Decimal('10.00'),
            started_at=now - timedelta(hours=2), submitted_at=now - timedelta(hours=1, minutes=50),
        )
        s2 = OpenSubmission.objects.create(
            share=share, full_name='Học sinh A', class_name='10A1', cohort_label='Đội tuyển',
            attempt_number=2, status='graded', score=Decimal('9.00'), max_score=Decimal('10.00'),
            started_at=now - timedelta(minutes=30), submitted_at=now - timedelta(minutes=20),
        )
        # CSOJ logged-in student in 10A2 with cheat flag & low score
        s3 = OpenSubmission.objects.create(
            share=share, profile=self.stu_prof, full_name='Nguyễn An', class_name='10A2', cohort_label='Đại trà',
            attempt_number=1, status='locked', score=Decimal('4.00'), max_score=Decimal('10.00'),
            violation_count=3, cheat_flag=True,
            started_at=now - timedelta(days=10), submitted_at=now - timedelta(days=10),
        )

        c_a = Client()
        c_a.force_login(self.teacher_a)

        # Dashboard & Detail render cleanly
        resp_dash = c_a.get(reverse('lms:open_manage_dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertContains(resp_dash, share.access_code)

        # Projector renders inline SVG + Live Stats HTMX partial + QR PNG card
        resp_proj = c_a.get(reverse('lms:open_share_projector', args=[share.id]))
        self.assertEqual(resp_proj.status_code, 200)
        self.assertContains(resp_proj, '<svg')
        self.assertContains(resp_proj, share.access_code)

        resp_live = c_a.get(reverse('lms:open_share_live_stats', args=[share.id]))
        self.assertEqual(resp_live.status_code, 200)

        resp_png = c_a.get(reverse('lms:open_share_qr_png', args=[share.id]))
        self.assertEqual(resp_png.status_code, 200)
        self.assertEqual(resp_png['Content-Type'], 'image/png')
        self.assertTrue(resp_png.content.startswith(b'\x89PNG\r\n\x1a\n'))

        # Filter by class_name + dedup=highest (only s2 should appear, NOT s1 or s3)
        detail_url = reverse('lms:open_share_detail', args=[share.id])
        resp_f1 = c_a.get(detail_url, {'class_name': '10A1', 'dedup': 'highest'})
        self.assertEqual(resp_f1.status_code, 200)
        html_f1 = resp_f1.content.decode('utf-8')
        self.assertIn(s2.receipt_code, html_f1)
        self.assertNotIn(s1.receipt_code, html_f1)
        self.assertNotIn(s3.receipt_code, html_f1)

        # Filter by account_type=csoj & cheat_only=1 & score_band=lt5 (only s3)
        resp_f2 = c_a.get(detail_url, {'account_type': 'csoj', 'cheat_only': '1', 'score_band': 'lt5'})
        self.assertEqual(resp_f2.status_code, 200)
        html_f2 = resp_f2.content.decode('utf-8')
        self.assertIn(s3.receipt_code, html_f2)
        self.assertNotIn(s1.receipt_code, html_f2)
        self.assertNotIn(s2.receipt_code, html_f2)

        # Filter by date_preset=today excludes s3 (10 days ago)
        resp_f3 = c_a.get(detail_url, {'date_preset': 'today'})
        self.assertEqual(resp_f3.status_code, 200)
        html_f3 = resp_f3.content.decode('utf-8')
        self.assertIn(s1.receipt_code, html_f3)
        self.assertIn(s2.receipt_code, html_f3)
        self.assertNotIn(s3.receipt_code, html_f3)

        # Export XLSX (verify valid 2-sheet workbook)
        resp_xls = c_a.get(reverse('lms:open_share_export_xlsx', args=[share.id]), {'dedup': 'highest'})
        self.assertEqual(resp_xls.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp_xls.content))
        self.assertEqual(wb.sheetnames, ['ChiTietHocSinh', 'TongHopTheoLop'])
        # Header rows (4) + 2 unique students = 6 rows in Sheet 1
        self.assertEqual(wb['ChiTietHocSinh'].max_row, 6)

        # Toggle active & regenerate code
        old_code = share.access_code
        c_a.post(reverse('lms:open_share_toggle', args=[share.id]))
        share.refresh_from_db()
        self.assertFalse(share.is_active)

        c_a.post(reverse('lms:open_share_regen_code', args=[share.id]))
        share.refresh_from_db()
        self.assertNotEqual(share.access_code, old_code)

        # Cross-Teacher RBAC isolation: Teacher B MUST get 403 on all Teacher A's share endpoints
        c_b = Client()
        c_b.force_login(self.teacher_b)
        self.assertEqual(c_b.get(detail_url).status_code, 403)
        self.assertEqual(c_b.get(reverse('lms:open_share_projector', args=[share.id])).status_code, 403)
        self.assertEqual(c_b.get(reverse('lms:open_share_qr_png', args=[share.id])).status_code, 403)
        self.assertEqual(c_b.get(reverse('lms:open_share_export_xlsx', args=[share.id])).status_code, 403)
        self.assertEqual(c_b.post(reverse('lms:open_share_toggle', args=[share.id])).status_code, 403)
        self.assertEqual(c_b.post(reverse('lms:open_submission_delete', args=[share.id, s1.id])).status_code, 403)

        # Teacher A deletes spam submission
        resp_del = c_a.post(reverse('lms:open_submission_delete', args=[share.id, s1.id]))
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(OpenSubmission.objects.filter(pk=s1.id).exists())

    # ------------------------------------------------------------------
    # 7. Monotonic Preservation of Source Anti-Cheat & Anti-Bypass Guards
    # ------------------------------------------------------------------
    def test_open_access_preserves_source_anticheat_and_blocks_bypass(self):
        from lms.models import Classroom, Course, CourseItem, Module
        from lms.services.anti_cheat import resolve_open_share_policy

        # Source HTML resource with strict anti-cheat enabled
        strict_res = Resource.objects.create(
            title='Đề HTML Thi Nghiêm Ngặt',
            owner=self.prof_a,
            subject=self.subject,
            handler_code='html_ai',
        )
        html_file = SimpleUploadedFile('index.html', b'<html><body><h1>Strict Exam</h1></body></html>', content_type='text/html')
        get_handler('html_ai').on_save(
            strict_res,
            {
                'package_file': html_file,
                'suggested_minutes': 15,
                'default_max_score': Decimal('10.00'),
                'require_fullscreen': True,
                'lockdown_anti_inspect': True,
                'max_tab_switches': 2,
            },
            user=self.teacher_a,
        )

        # Even if a share was created with weaker flags (e.g. legacy share), monotonic policy preserves source rules!
        weak_share = OpenAccessShare.objects.create(
            resource=strict_res,
            owner=self.prof_a,
            require_fullscreen=False,
            lockdown_anti_inspect=False,
            max_tab_switches=0,
            time_limit_minutes=0,
        )
        eff = resolve_open_share_policy(weak_share)
        self.assertTrue(eff.require_fullscreen)
        self.assertTrue(eff.lockdown_anti_inspect)
        self.assertTrue(eff.block_copy_paste)
        self.assertTrue(eff.monitor_tab_switches)
        self.assertEqual(eff.max_tab_switches, 2)
        self.assertEqual(eff.time_limit_minutes, 15)
        self.assertTrue(eff.inherited_from_source)

        # Guest checks in -> server enforces inherited 15-min timer
        guest = Client()
        checkin_url = reverse('lms:open_share_checkin', args=[weak_share.access_code])
        guest.post(checkin_url, {'full_name': '  Đặng   Thị   Lan ', 'class_name': 'lớp 10 a 5'})
        sub = OpenSubmission.objects.get(share=weak_share)
        self.assertEqual(sub.full_name, 'Đặng Thị Lan')
        self.assertEqual(sub.class_name, '10A5')
        self.assertIsNotNone(sub.expires_at)

        # ?new=1 MUST NOT reset an in_progress session/timer/strikes!
        r_new = guest.get(checkin_url + '?new=1')
        self.assertRedirects(r_new, reverse('lms:open_share_play', args=[weak_share.access_code]))
        self.assertEqual(OpenSubmission.objects.filter(share=weak_share).count(), 1)

        # Play page masks exam content until fullscreen & enforces anti-cheat flags
        r_play = guest.get(reverse('lms:open_share_play', args=[weak_share.access_code]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'lms-exam-masked')
        self.assertContains(r_play, 'requireFullscreen: true')
        self.assertContains(r_play, 'antiCheatEnabled: true')
        self.assertContains(r_play, 'blockCopyPaste: true')

        # Anti-cheat with wrong attemptToken is rejected (403)
        ac_url = reverse('lms:open_api_anti_cheat', args=[weak_share.access_code])
        r_bad_tok = guest.post(
            ac_url,
            data=json.dumps({'attemptToken': 'FORGED', 'event_type': 'tab_switch'}),
            content_type='application/json',
        )
        self.assertEqual(r_bad_tok.status_code, 403)

        # 2 violations auto-lock using inherited source threshold (2) even though weak_share.max_tab_switches==0!
        guest.post(ac_url, data=json.dumps({'attemptToken': sub.session_token, 'event_type': 'tab_switch'}), content_type='application/json')
        r_lock = guest.post(ac_url, data=json.dumps({'attemptToken': sub.session_token, 'event_type': 'exit_fullscreen'}), content_type='application/json')
        self.assertTrue(r_lock.json()['locked'])
        sub.refresh_from_db()
        self.assertEqual(sub.status, 'locked')

        # Locked submission CANNOT access HTML asset anymore (403!)
        asset_url = reverse('lms:open_html_ai_asset', args=[weak_share.access_code, 'index.html'])
        self.assertEqual(guest.get(asset_url).status_code, 403)

        # Clearing cookies (new incognito Client) & using extra spaces in name still blocked from bypassing lock!
        incognito = Client()
        r_bypass = incognito.post(checkin_url, {'full_name': 'đặng   thị lan', 'class_name': '10A5'})
        self.assertEqual(r_bypass.status_code, 200)
        self.assertContains(r_bypass, 'đã bị khóa do vi phạm')
        self.assertEqual(OpenSubmission.objects.filter(share=weak_share).count(), 1)

        # Teacher explicitly unlocks submission -> now student may retry
        c_t = Client()
        c_t.force_login(self.teacher_a)
        r_unlock = c_t.post(reverse('lms:open_submission_unlock', args=[weak_share.id, sub.id]))
        self.assertEqual(r_unlock.status_code, 302)
        sub.refresh_from_db()
        self.assertEqual(sub.status, 'expired')

        r_retry = incognito.post(checkin_url, {'full_name': 'Đặng Thị Lan', 'class_name': '10A5'})
        self.assertRedirects(r_retry, reverse('lms:open_share_play', args=[weak_share.access_code]))
        sub2 = OpenSubmission.objects.filter(share=weak_share).order_by('-id').first()
        self.assertNotEqual(sub2.id, sub.id)

        # Server-side expire endpoint finalizes expired session cleanly
        OpenSubmission.objects.filter(pk=sub2.pk).update(expires_at=timezone.now() - timedelta(seconds=10))
        r_exp = incognito.post(
            reverse('lms:open_api_expire', args=[weak_share.access_code]),
            data=json.dumps({'attemptToken': sub2.session_token}),
            content_type='application/json',
        )
        self.assertEqual(r_exp.status_code, 200)
        self.assertEqual(r_exp.json()['status'], 'expired')
        sub2.refresh_from_db()
        self.assertEqual(sub2.status, 'expired')

        # Quick-create QR directly from a Classroom CourseItem inherits CourseItem's anti-cheat overrides!
        course = Course.objects.create(title='Lớp AntiCheat', owner=self.prof_a, subject=self.subject)
        Classroom.objects.create(name='Lớp AntiCheat', course=course, created_by=self.prof_a)
        mod = Module.objects.create(course=course, title='Chương 1')
        ci = CourseItem.objects.create(
            module=mod,
            resource=strict_res,
            pinned_version=strict_res.current_version,
            max_score=Decimal('10.00'),
            config={'time_limit_minutes': 25, 'max_attempts': 1, 'require_fullscreen': True, 'max_tab_switches': 3},
        )
        r_ci_qr = c_t.post(reverse('lms:open_share_quick_create'), {'course_item_id': ci.id})
        self.assertEqual(r_ci_qr.status_code, 302)
        ci_share = OpenAccessShare.objects.order_by('-id').first()
        self.assertEqual(ci_share.time_limit_minutes, 25)
        self.assertEqual(ci_share.max_attempts, 1)
        self.assertTrue(ci_share.require_fullscreen)
        self.assertEqual(ci_share.max_tab_switches, 3)
