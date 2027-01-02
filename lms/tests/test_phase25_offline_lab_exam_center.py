"""Phase 25 tests: Global Offline Lab Exam Control Center, Live Extend Time, Manual Violation & Word (.docx) Report."""

from io import BytesIO

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from docx import Document

from judge.models import Profile
from lms.models import (
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    LabExamViolation,
    LabSession,
    LabStudentRecord,
    Module,
    Resource,
    Subject,
)


class OfflineLabExamCenterTests(TestCase):
    def setUp(self):
        self.gv_a = User.objects.create_user(username='gv_exam_a', password='pw', first_name='An', last_name='Nguyen', is_staff=True)
        self.gv_b = User.objects.create_user(username='gv_exam_b', password='pw', first_name='Binh', last_name='Tran', is_staff=True)
        self.stu = User.objects.create_user(username='hs_exam_u', password='pw', first_name='Chi', last_name='Le')

        self.pa = Profile.objects.create(user=self.gv_a, display_rank='teacher')
        self.pb = Profile.objects.create(user=self.gv_b, display_rank='teacher')
        self.ps = Profile.objects.create(user=self.stu, display_rank='user')

        subj = Subject.objects.create(name='Tin 11 Exam', code='TIN11EX')
        c1 = Course.objects.create(title='Tin 11A1 Exam', slug='tin-11a1-exam', owner=self.pa, subject=subj)
        self.cls_a = Classroom.objects.create(code='EX11A1', name='11A1 Thi', course=c1, created_by=self.pa)
        ClassEnrollment.objects.create(classroom=self.cls_a, profile=self.pa, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls_a, profile=self.ps, role='student', status='active')

        m1 = Module.objects.create(course=c1, title='Kiểm tra HK1', order=1, is_visible=True)
        r_quiz = Resource.objects.create(title='Đề Trắc nghiệm HK1', owner=self.pa, handler_code='quiz')
        r_html = Resource.objects.create(title='Đề Tương tác HTML/AI', owner=self.pa, handler_code='interactive_html')
        r_code = Resource.objects.create(title='Đề Lập trình C++', owner=self.pa, handler_code='problem')
        self.it_quiz = CourseItem.objects.create(module=m1, resource=r_quiz, order=1, is_visible=True)
        self.it_html = CourseItem.objects.create(module=m1, resource=r_html, order=2, is_visible=True)
        self.it_code = CourseItem.objects.create(module=m1, resource=r_code, order=3, is_visible=True)

        self.exam = LabSession.objects.create(
            classroom=self.cls_a,
            created_by=self.pa,
            title='Thi Học kỳ 1 Phòng máy',
            room_name='LAB-01',
            session_mode='exam',
            exam_type='programming',
            isolation_mode='strict_csoj_only',
            duration_minutes=45,
        )
        self.exam.assigned_items.set([self.it_code])
        self.rec = LabStudentRecord.objects.create(
            lab_session=self.exam,
            profile=self.ps,
            attendance_status='present',
            machine_name='LAB01-PC09',
            lan_ip='192.168.1.99',
            exam_isolated=True,
        )

    def test_global_exam_hub_assessment_card_and_rbac(self):
        ca = Client()
        ca.force_login(self.gv_a)

        # Assessment Hub shows the Offline Lab Exam card
        r_hub = ca.get(reverse('lms:assessment_hub'))
        self.assertEqual(r_hub.status_code, 200)
        self.assertContains(r_hub, 'Kiểm tra Offline Phòng máy')

        # Global Lab Exam Hub shows Teacher A's exam
        r_glob = ca.get(reverse('lms:lab_exam_global_hub'))
        self.assertEqual(r_glob.status_code, 200)
        self.assertContains(r_glob, 'Thi Học kỳ 1 Phòng máy')

        # Dynamic exam-items JSON returns categorized quiz / html_ai / programming
        r_items = ca.get(reverse('lms:api_classroom_exam_items', args=[self.cls_a.code]))
        self.assertEqual(r_items.status_code, 200)
        cats = {it['category'] for it in r_items.json()['items']}
        self.assertEqual(cats, {'quiz', 'html_ai', 'programming'})

        # Teacher B cannot view Teacher A's exams or exam items
        cb = Client()
        cb.force_login(self.gv_b)
        r_b_glob = cb.get(reverse('lms:lab_exam_global_hub'))
        self.assertEqual(r_b_glob.status_code, 200)
        self.assertNotContains(r_b_glob, 'Thi Học kỳ 1 Phòng máy')
        self.assertEqual(cb.get(reverse('lms:api_classroom_exam_items', args=[self.cls_a.code])).status_code, 403)
        self.assertEqual(cb.get(reverse('lms:lab_exam_export_docx', args=[self.cls_a.code, self.exam.id])).status_code, 403)

        # Student cannot access Global Lab Exam Hub
        cs = Client()
        cs.force_login(self.stu)
        self.assertEqual(cs.get(reverse('lms:lab_exam_global_hub')).status_code, 403)

    def test_extend_time_manual_violation_and_word_report_docx(self):
        ca = Client()
        ca.force_login(self.gv_a)

        # Extend exam time by +10 minutes via AJAX
        r_ext = ca.post(
            reverse('lms:lab_exam_extend_time', args=[self.cls_a.code, self.exam.id]),
            {'delta_minutes': '10', 'ajax': '1'},
        )
        self.assertEqual(r_ext.status_code, 200)
        self.assertEqual(r_ext.json()['duration_minutes'], 55)
        self.exam.refresh_from_db()
        self.assertEqual(self.exam.duration_minutes, 55)

        # Record manual proctor violation
        r_viol = ca.post(
            reverse('lms:lab_exam_record_violation', args=[self.cls_a.code, self.exam.id]),
            {
                'record_id': str(self.rec.id),
                'violation_type': 'ai_tool',
                'severity': 'critical',
                'app_name': 'Điện thoại di động',
                'detail': 'Phát hiện thí sinh sử dụng điện thoại tra cứu AI trong phòng máy.',
            },
        )
        self.assertEqual(r_viol.status_code, 302)
        self.assertEqual(LabExamViolation.objects.filter(lab_session=self.exam).count(), 1)
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.flagged_events_count, 1)

        # Export official Word (.docx) proctoring report and verify content
        r_doc = ca.get(reverse('lms:lab_exam_export_docx', args=[self.cls_a.code, self.exam.id]))
        self.assertEqual(r_doc.status_code, 200)
        self.assertIn('wordprocessingml.document', r_doc['Content-Type'])

        doc = Document(BytesIO(r_doc.content))
        all_text = '\n'.join(p.text for p in doc.paragraphs)
        for tbl in doc.tables:
            for row in tbl.rows:
                all_text += '\n' + ' | '.join(c.text for c in row.cells)
        self.assertIn('BIÊN BẢN COI THI', all_text)
        self.assertIn('Thi Học kỳ 1 Phòng máy', all_text)
        self.assertIn('LAB01-PC09', all_text)
        self.assertIn('Điện thoại di động', all_text)

    def test_realtime_policy_api_sync_intervals_and_hard_block_flag(self):
        import json
        from lms.services.lab_sessions import issue_csroom_teacher_token

        tok_a = issue_csroom_teacher_token(self.gv_a)
        tok_b = issue_csroom_teacher_token(self.gv_b)
        c = Client()

        # Teacher B cannot update Teacher A's session policy (403)
        r_forb = c.post(
            reverse('lms:api_csroom_session_policy', args=[self.exam.id]),
            data=json.dumps({'monitor_interval_sec': 2, 'sync_interval_sec': 8, 'enforce_app_blocking': True}),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=tok_b,
        )
        self.assertEqual(r_forb.status_code, 403)

        # Teacher A updates monitor_interval_sec, sync_interval_sec, enforce_app_blocking, flagged_apps & extend_minutes
        r_ok = c.post(
            reverse('lms:api_csroom_session_policy', args=[self.exam.id]),
            data=json.dumps({
                'monitor_interval_sec': 2,
                'sync_interval_sec': 7,
                'enforce_app_blocking': True,
                'flagged_apps': ['chatgpt', 'gemini', 'zalo'],
                'extend_minutes': 5,
            }),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=tok_a,
        )
        self.assertEqual(r_ok.status_code, 200)
        body = r_ok.json()
        self.assertEqual(body['monitor_interval_sec'], 2)
        self.assertEqual(body['sync_interval_sec'], 7)
        self.assertTrue(body['enforce_app_blocking'])
        self.assertEqual(body['duration_minutes'], 50)

        # Verify api_csroom_sessions exposes the exact real-time intervals & dashboard_url
        r_list = c.get(reverse('lms:api_csroom_sessions'), HTTP_X_CSROOM_TOKEN=tok_a)
        self.assertEqual(r_list.status_code, 200)
        sess_data = r_list.json()['sessions'][0]
        self.assertEqual(sess_data['monitor_interval_sec'], 2)
        self.assertEqual(sess_data['sync_interval_sec'], 7)
        self.assertTrue(sess_data['enforce_app_blocking'])
        self.assertIn('/dashboard/', sess_data['dashboard_url'])
