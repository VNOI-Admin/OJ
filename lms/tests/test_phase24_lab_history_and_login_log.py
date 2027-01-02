"""Phase 24 tests: Persistent LabMachineLoginLog, Teacher/Student Lab History Logbook & 2-Sheet Violations Excel."""

import json

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import (
    ClassEnrollment,
    Classroom,
    Course,
    LabExamViolation,
    LabMachineLoginLog,
    LabSession,
    LabStudentRecord,
    Subject,
)
from lms.services.lab_sessions import issue_csroom_teacher_token


class LabHistoryAndMachineLoginLogTests(TestCase):
    def setUp(self):
        self.teacher_a = User.objects.create_user(username='gv_log_a', password='pw', first_name='An', last_name='Nguyen', is_staff=True)
        self.prof_a = Profile.objects.create(user=self.teacher_a, display_rank='teacher')

        self.teacher_b = User.objects.create_user(username='gv_log_b', password='pw', first_name='Binh', last_name='Tran', is_staff=True)
        self.prof_b = Profile.objects.create(user=self.teacher_b, display_rank='teacher')

        self.stu1 = User.objects.create_user(username='hs_log_1', password='student_pw', first_name='Chi', last_name='Le')
        self.prof_s1 = Profile.objects.create(user=self.stu1, display_rank='user')

        self.stu2 = User.objects.create_user(username='hs_log_2', password='student_pw', first_name='Dung', last_name='Pham')
        self.prof_s2 = Profile.objects.create(user=self.stu2, display_rank='user')

        subj = Subject.objects.create(name='Tin học Log', code='TINLOG')
        self.course_a = Course.objects.create(title='Tin 11 Log', slug='tin-11-log', owner=self.prof_a, subject=subj)
        self.cls_a = Classroom.objects.create(code='LOG11A1', name='11A1 Log', course=self.course_a, created_by=self.prof_a)
        ClassEnrollment.objects.create(classroom=self.cls_a, profile=self.prof_a, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls_a, profile=self.prof_s1, role='student', status='active')

        self.course_b = Course.objects.create(title='Tin 12 Log', slug='tin-12-log', owner=self.prof_b, subject=subj)
        self.cls_b = Classroom.objects.create(code='LOG12B1', name='12B1 Log', course=self.course_b, created_by=self.prof_b)
        ClassEnrollment.objects.create(classroom=self.cls_b, profile=self.prof_b, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls_b, profile=self.prof_s2, role='student', status='active')

    def test_student_verify_logs_login_and_signed_logout_closes_it(self):
        c = Client()
        # Student logs into LAB-02 PC07 even when NO LabSession exists yet
        r = c.post(
            reverse('lms:api_csroom_student_verify'),
            data=json.dumps({
                'username': 'hs_log_1',
                'password': 'student_pw',
                'room_name': 'LAB-02',
                'machine_id': 'm-pc07',
                'machine_name': 'LAB02-PC07',
                'lan_ip': '192.168.10.27',
                'os_name': 'Linux Mint 22.1',
                'class_code': 'LOG11A1',
            }),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body['ok'])
        self.assertTrue(body['logout_token'])
        log_id = body['login_log_id']

        log = LabMachineLoginLog.objects.get(pk=log_id)
        self.assertEqual(log.profile_id, self.prof_s1.id)
        self.assertEqual(log.classroom_id, self.cls_a.id)
        self.assertEqual(log.room_name, 'LAB-02')
        self.assertEqual(log.machine_name, 'LAB02-PC07')
        self.assertIsNone(log.logout_at)

        # Forged logout token must be rejected
        r_bad = c.post(
            reverse('lms:api_csroom_student_logout'),
            data=json.dumps({'logout_token': 'forged-token-123'}),
            content_type='application/json',
        )
        self.assertEqual(r_bad.status_code, 401)

        # Valid signed logout token closes the login log cleanly
        r_out = c.post(
            reverse('lms:api_csroom_student_logout'),
            data=json.dumps({'logout_token': body['logout_token']}),
            content_type='application/json',
        )
        self.assertEqual(r_out.status_code, 200)
        log.refresh_from_db()
        self.assertIsNotNone(log.logout_at)

    def test_teacher_history_rbac_student_self_history_and_excel_sheets(self):
        sess = LabSession.objects.create(
            classroom=self.cls_a,
            created_by=self.prof_a,
            title='Thi giữa kỳ lập trình',
            room_name='LAB-01',
            session_mode='exam',
            exam_type='programming',
            isolation_mode='strict_csoj_only',
        )
        token_a = issue_csroom_teacher_token(self.teacher_a)
        c = Client()
        r_sync = c.post(
            reverse('lms:api_csroom_session_sync', args=[sess.id]),
            data=json.dumps({
                'sync_seq': 1,
                'records': [{
                    'username': 'hs_log_1',
                    'machine_name': 'LAB01-PC05',
                    'lan_ip': '192.168.1.55',
                    'attendance_status': 'present',
                    'active_seconds': 900,
                    'exam_isolated': True,
                    'app_usage_summary': {'codeblocks': 700, 'chrome': 200},
                    'violations': [{
                        'violation_type': 'ai_tool',
                        'severity': 'critical',
                        'app_name': 'chrome',
                        'window_title': 'ChatGPT',
                        'detail': 'Phát hiện mở ChatGPT',
                        'evidence_image_b64': 'ZmFrZWpwZWc=',
                    }],
                }],
            }),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=token_a,
        )
        self.assertEqual(r_sync.status_code, 200)
        self.assertEqual(LabExamViolation.objects.filter(lab_session=sess).count(), 1)
        self.assertTrue(LabMachineLoginLog.objects.filter(lab_session=sess, profile=self.prof_s1).exists())

        # Teacher A sees their class history, detail violations, and 3-sheet Excel
        ca = Client()
        ca.force_login(self.teacher_a)
        r_hist = ca.get(reverse('lms:lab_history_global'))
        self.assertEqual(r_hist.status_code, 200)
        self.assertContains(r_hist, 'LAB01-PC05')
        self.assertContains(r_hist, 'Thi giữa kỳ lập trình')

        r_det = ca.get(reverse('lms:lab_session_detail', args=[self.cls_a.code, sess.id]))
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, 'Biên bản Vi phạm')
        self.assertContains(r_det, 'ChatGPT')

        r_xlsx = ca.get(reverse('lms:lab_session_export_xlsx', args=[self.cls_a.code, sess.id]))
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', r_xlsx['Content-Type'])

        r_hxlsx = ca.get(reverse('lms:lab_history_classroom_export_xlsx', args=[self.cls_a.code]))
        self.assertEqual(r_hxlsx.status_code, 200)

        # Teacher B CANNOT see Teacher A's classroom history (403) and global history omits Teacher A's records
        cb = Client()
        cb.force_login(self.teacher_b)
        r_b_forb = cb.get(reverse('lms:lab_history_classroom', args=[self.cls_a.code]))
        self.assertEqual(r_b_forb.status_code, 403)
        r_b_glob = cb.get(reverse('lms:lab_history_global'))
        self.assertEqual(r_b_glob.status_code, 200)
        self.assertNotContains(r_b_glob, 'LAB01-PC05')

        # Student 1 sees their own history; Student 2 sees ZERO of Student 1's records; Student cannot access teacher logbook
        cs1 = Client()
        cs1.force_login(self.stu1)
        r_s1 = cs1.get(reverse('lms:student_lab_history'))
        self.assertEqual(r_s1.status_code, 200)
        self.assertContains(r_s1, 'LAB01-PC05')
        self.assertEqual(cs1.get(reverse('lms:lab_history_global')).status_code, 403)

        cs2 = Client()
        cs2.force_login(self.stu2)
        r_s2 = cs2.get(reverse('lms:student_lab_history'))
        self.assertEqual(r_s2.status_code, 200)
        self.assertNotContains(r_s2, 'LAB01-PC05')

    def test_teacher_token_safe_refresh_and_revocation_guard(self):
        c = Client()
        token_a = issue_csroom_teacher_token(self.teacher_a)

        # Valid teacher token rotates cleanly
        r_ok = c.post(
            reverse('lms:api_csroom_auth_refresh'),
            data='{}',
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=token_a,
        )
        self.assertEqual(r_ok.status_code, 200)
        body = r_ok.json()
        self.assertTrue(body['ok'])
        self.assertTrue(body['token'])

        # Forged/expired token is rejected with 401
        r_bad = c.post(
            reverse('lms:api_csroom_auth_refresh'),
            data='{}',
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN='invalid-token',
        )
        self.assertEqual(r_bad.status_code, 401)

        # Deactivated teacher is rejected immediately even with previously issued token
        self.teacher_a.is_active = False
        self.teacher_a.save(update_fields=['is_active'])
        r_revoked = c.post(
            reverse('lms:api_csroom_auth_refresh'),
            data='{}',
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=body['token'],
        )
        self.assertEqual(r_revoked.status_code, 401)
