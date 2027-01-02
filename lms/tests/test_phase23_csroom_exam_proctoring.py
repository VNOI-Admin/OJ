"""Phase 23 Tests: Teacher Catalog RBAC Sync + Isolated Lab Exam Proctoring (Quiz / HTML-AI / Programming)."""

import json

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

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


class CSRoomCatalogAndExamProctoringTests(TestCase):
    def setUp(self):
        self.teacher1 = User.objects.create_user(username='gv_owner', password='pw', is_staff=True)
        self.teacher2 = User.objects.create_user(username='gv_other', password='pw', is_staff=True)
        self.student = User.objects.create_user(username='hs_exam_01', password='pw')

        self.p_t1 = Profile.objects.create(user=self.teacher1, display_rank='teacher')
        self.p_t2 = Profile.objects.create(user=self.teacher2, display_rank='teacher')
        self.p_stu = Profile.objects.create(user=self.student, display_rank='user')

        subj = Subject.objects.create(name='Tin học', code='TIN')
        c1 = Course.objects.create(title='Tin 11A1', slug='tin-11a1', owner=self.p_t1, subject=subj)
        c2 = Course.objects.create(title='Tin 11A2', slug='tin-11a2', owner=self.p_t2, subject=subj)

        self.cls1 = Classroom.objects.create(name='Lớp 11A1', code='11A1_LAB', course=c1, created_by=self.p_t1)
        self.cls2 = Classroom.objects.create(name='Lớp 11A2', code='11A2_OTHER', course=c2, created_by=self.p_t2)

        ClassEnrollment.objects.create(classroom=self.cls1, profile=self.p_t1, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls1, profile=self.p_stu, role='student', status='active')
        ClassEnrollment.objects.create(classroom=self.cls2, profile=self.p_t2, role='teacher', status='active')

        m1 = Module.objects.create(course=c1, title='Chương 1', order=1, is_visible=True)
        m2 = Module.objects.create(course=c2, title='Chương 2', order=1, is_visible=True)

        r_quiz = Resource.objects.create(title='Kiểm tra 15p SQL', owner=self.p_t1, handler_code='quiz')
        r_html = Resource.objects.create(title='Bài học tương tác HTML/AI', owner=self.p_t1, handler_code='interactive_html')
        r_code = Resource.objects.create(title='Thi lập trình C++', owner=self.p_t1, handler_code='problem')
        r_other = Resource.objects.create(title='Đề bí mật lớp khác', owner=self.p_t2, handler_code='quiz')

        self.it_quiz = CourseItem.objects.create(module=m1, resource=r_quiz, order=1, is_visible=True)
        self.it_html = CourseItem.objects.create(module=m1, resource=r_html, order=2, is_visible=True)
        self.it_code = CourseItem.objects.create(module=m1, resource=r_code, order=3, is_visible=True)
        CourseItem.objects.create(module=m2, resource=r_other, order=1, is_visible=True)

        self.client = Client()

    def _get_teacher_token(self, username, password):
        resp = self.client.post(
            reverse('lms:api_csroom_auth_token'),
            data=json.dumps({'username': username, 'password': password}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()['token']

    def test_teacher_catalog_strict_rbac_and_item_categories(self):
        tok1 = self._get_teacher_token('gv_owner', 'pw')
        resp = self.client.get(reverse('lms:api_csroom_teacher_catalog'), HTTP_X_CSROOM_TOKEN=tok1)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        codes = [c['code'] for c in payload['classrooms']]
        self.assertEqual(codes, ['11A1_LAB'])
        self.assertNotIn('11A2_OTHER', codes)

        cls_data = payload['classrooms'][0]
        self.assertEqual(cls_data['student_count'], 1)
        self.assertEqual(cls_data['students'][0]['username'], 'hs_exam_01')
        cats = {it['title']: it['category'] for it in cls_data['open_items']}
        self.assertEqual(cats['Kiểm tra 15p SQL'], 'quiz')
        self.assertEqual(cats['Bài học tương tác HTML/AI'], 'html_ai')
        self.assertEqual(cats['Thi lập trình C++'], 'programming')

        # Unauthenticated or student access must be rejected
        resp_unauth = self.client.get(reverse('lms:api_csroom_teacher_catalog'))
        self.assertEqual(resp_unauth.status_code, 401)

    def test_exam_hub_creation_and_violation_evidence_sync(self):
        self.client.force_login(self.teacher1)
        hub_resp = self.client.get(reverse('lms:lab_exam_hub', args=[self.cls1.code]))
        self.assertEqual(hub_resp.status_code, 200)

        create_resp = self.client.post(reverse('lms:lab_session_create', args=[self.cls1.code]), {
            'session_mode': 'exam',
            'title': 'Kiểm tra giữa kỳ Lập trình',
            'room_name': 'LAB-01',
            'exam_type': 'programming',
            'isolation_mode': 'strict_csoj_only',
            'duration_minutes': '60',
            'monitor_interval_sec': '2',
            'block_clipboard': '1',
            'auto_snapshot_on_violation': '1',
            'assigned_item_ids': [str(self.it_code.id)],
        })
        self.assertEqual(create_resp.status_code, 302)

        exam = LabSession.objects.get(classroom=self.cls1, session_mode='exam')
        self.assertEqual(exam.exam_type, 'programming')
        self.assertEqual(exam.isolation_mode, 'strict_csoj_only')
        self.assertEqual(exam.duration_minutes, 60)

        # Sync isolated status + violation with evidence thumbnail via teacher token
        tok1 = self._get_teacher_token('gv_owner', 'pw')
        sync_resp = self.client.post(
            reverse('lms:api_csroom_session_sync', args=[exam.id]),
            data=json.dumps({
                'sync_seq': 1,
                'records': [{
                    'username': 'hs_exam_01',
                    'machine_name': 'MINT-01',
                    'lan_ip': '192.168.1.88',
                    'attendance_status': 'present',
                    'exam_isolated': True,
                    'active_seconds': 300,
                    'violations': [{
                        'violation_type': 'ai_tool',
                        'severity': 'critical',
                        'app_name': 'chrome.exe',
                        'window_title': 'ChatGPT - OpenAI',
                        'detail': 'Phát hiện mở công cụ AI trong giờ thi',
                        'evidence_image_b64': 'FAKE_SMALL_JPEG_BASE64',
                    }],
                }],
            }),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=tok1,
        )
        self.assertEqual(sync_resp.status_code, 200)
        rec = LabStudentRecord.objects.get(lab_session=exam, profile=self.p_stu)
        self.assertTrue(rec.exam_isolated)
        self.assertEqual(LabExamViolation.objects.filter(lab_session=exam, profile=self.p_stu).count(), 1)

        # Verify dashboard JSON exposes isolation & violations
        dash_resp = self.client.get(reverse('lms:lab_session_dashboard_data', args=[self.cls1.code, exam.id]))
        self.assertEqual(dash_resp.status_code, 200)
        dj = dash_resp.json()
        self.assertEqual(dj['session']['session_mode'], 'exam')
        self.assertEqual(dj['summary']['isolated_count'], 1)
        self.assertEqual(dj['summary']['violations_count'], 1)
