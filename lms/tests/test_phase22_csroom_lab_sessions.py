"""Phase 22 Tests: Offline Lab Sessions (CSRoom <-> CSOJ LMS)
- Teacher-only Bearer token issuance (blocks students with 403)
- Anti-IDOR classroom staff check on sync/close APIs (other teacher gets 403)
- Gzip batch telemetry sync, URL/title sanitization, flagged app detection & anti-stale sync_seq
- Idempotent +/- score adjustment applied to LMS GradeEntry (single, bulk & group grading with skip_absent)
- Excel export & Classroom UI rendering
"""

from decimal import Decimal
import gzip
import json

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import (
    ClassEnrollment,
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    Course,
    CourseItem,
    GradeEntry,
    LabSession,
    LabStudentRecord,
    Module,
    Resource,
    Subject,
)


class LmsCsroomLabSessionsTestCase(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user('gv_lab', 'gvlab@csoj.test', 'pass1234', is_staff=True)
        self.teacher_profile = Profile.objects.create(user=self.teacher)

        self.other_teacher = User.objects.create_user('gv_other', 'gvother@csoj.test', 'pass1234', is_staff=True)
        self.other_teacher_profile = Profile.objects.create(user=self.other_teacher)

        self.students = []
        for i in range(1, 5):
            u = User.objects.create_user(
                f'hs_lab{i}', f'hslab{i}@csoj.test', 'pass1234',
                first_name=f'An {i}', last_name='Nguyễn',
            )
            p = Profile.objects.create(user=u)
            self.students.append((u, p))

        self.subject = Subject.objects.create(code='TIN22', name='Tin học 10')
        self.course = Course.objects.create(title='Thực hành C++ 10', owner=self.teacher_profile, subject=self.subject)
        self.classroom = Classroom.objects.create(
            code='LAB10A1',
            name='Lớp 10A1 - Phòng máy',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.teacher_profile, role='teacher', status='active')
        for _u, p in self.students:
            ClassEnrollment.objects.create(classroom=self.classroom, profile=p, role='student', status='active')

        # Create 2 class groups (Nhóm 1: hs1, hs2; Nhóm 2: hs3, hs4)
        g1 = ClassGroup.objects.create(classroom=self.classroom, name='Nhóm 1')
        g1.members.set([self.students[0][1], self.students[1][1]])
        g2 = ClassGroup.objects.create(classroom=self.classroom, name='Nhóm 2')
        g2.members.set([self.students[2][1], self.students[3][1]])

        self.module = Module.objects.create(course=self.course, title='Tuần 5: Vòng lặp', order=1)
        res = Resource.objects.create(
            title='Bài tập thực hành Vòng lặp',
            owner=self.teacher_profile,
            handler_code='assignment',
            subject=self.subject,
        )
        ver = res.create_new_version(payload={'prompt_body': 'Làm bài tập vòng lặp.'}, created_by=self.teacher_profile)
        self.item = CourseItem.objects.create(
            module=self.module,
            resource=res,
            pinned_version=ver,
            max_score=Decimal('10.00'),
        )

        # Give hs1 and hs2 existing LMS assignment score 7.50
        for idx in (0, 1, 2):
            GradeEntry.objects.create(
                classroom=self.classroom,
                course_item=self.item,
                profile=self.students[idx][1],
                normalized_score=Decimal('7.50'),
                max_score=Decimal('10.00'),
                status='graded',
            )

    def test_teacher_only_token_and_anti_idor_sync(self):
        client = Client()

        # 1. Student MUST be rejected with 403 when requesting CSRoom teacher sync token
        resp_stu = client.post(
            reverse('lms:api_csroom_auth_token'),
            data=json.dumps({'username': 'hs_lab1', 'password': 'pass1234'}),
            content_type='application/json',
        )
        self.assertEqual(resp_stu.status_code, 403)

        # 1b. Student CAN verify identity via student/verify (never returns a sync token)
        resp_sver = client.post(
            reverse('lms:api_csroom_student_verify'),
            data=json.dumps({'username': 'hs_lab1', 'password': 'pass1234'}),
            content_type='application/json',
        )
        self.assertEqual(resp_sver.status_code, 200)
        self.assertTrue(resp_sver.json()['verified'])
        self.assertNotIn('token', resp_sver.json())

        # 2. Teacher gets signed Bearer token
        resp_gv = client.post(
            reverse('lms:api_csroom_auth_token'),
            data=json.dumps({'username': 'gv_lab', 'password': 'pass1234'}),
            content_type='application/json',
        )
        self.assertEqual(resp_gv.status_code, 200)
        gv_token = resp_gv.json()['token']
        self.assertTrue(len(gv_token) > 20)

        # Other teacher also gets token, but CANNOT sync into classroom LAB10A1
        resp_other = client.post(
            reverse('lms:api_csroom_auth_token'),
            data=json.dumps({'username': 'gv_other', 'password': 'pass1234'}),
            content_type='application/json',
        )
        other_token = resp_other.json()['token']

        # Create session via web view as teacher
        client.force_login(self.teacher)
        create_resp = client.post(reverse('lms:lab_session_create', args=[self.classroom.code]), {
            'title': 'Thực hành Tuần 5',
            'room_name': 'LAB-01',
            'assigned_item_ids': [str(self.item.id)],
            'primary_grade_item_id': str(self.item.id),
        })
        self.assertEqual(create_resp.status_code, 302)
        session = LabSession.objects.get(classroom=self.classroom)
        self.assertEqual(LabStudentRecord.objects.filter(lab_session=session).count(), 4)

        # Verify anonymous sync -> 401
        anon = Client()
        r_401 = anon.post(
            reverse('lms:api_csroom_session_sync', args=[session.id]),
            data=json.dumps({'records': []}),
            content_type='application/json',
        )
        self.assertEqual(r_401.status_code, 401)

        # Verify other teacher sync -> 403 (Anti-IDOR)
        r_403 = anon.post(
            reverse('lms:api_csroom_session_sync', args=[session.id]),
            data=json.dumps({'records': []}),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=other_token,
        )
        self.assertEqual(r_403.status_code, 403, f'body={r_403.content!r}')

        # Verify owner teacher lists sessions via API
        r_list = anon.get(
            reverse('lms:api_csroom_sessions'),
            HTTP_X_CSROOM_TOKEN=gv_token,
        )
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(r_list.json()['count'], 1)
        self.assertEqual(len(r_list.json()['sessions'][0]['assigned_items']), 1)

        # Verify gzip-compressed batch sync + title sanitization + flagged detection
        payload = {
            'sync_seq': 5,
            'records': [
                {
                    'username': 'hs_lab1',
                    'machine_id': 'm-01',
                    'machine_name': 'LAB01-PC01',
                    'lan_ip': '192.168.1.101',
                    'attendance_status': 'present',
                    'active_seconds': 1800,
                    'app_usage_summary': {'code.exe': 1500, 'chrome.exe': 300},
                    'activity_timeline': [
                        {'ts': '2026-12-28T08:05:00Z', 'app': 'code.exe', 'title': 'main.cpp - VS Code', 'duration_sec': 1500},
                        {'ts': '2026-12-28T08:30:00Z', 'app': 'chrome.exe', 'title': 'https://csoj.edu.vn/problem/aplusb?token=secret123&session=xyz', 'duration_sec': 300},
                    ],
                },
                {
                    'username': 'hs_lab3',
                    'machine_id': 'm-03',
                    'machine_name': 'LAB01-PC03',
                    'lan_ip': '192.168.1.103',
                    'attendance_status': 'present',
                    'active_seconds': 1600,
                    'app_usage_summary': {'chrome.exe': 1000, 'zalo.exe': 600},
                    'activity_timeline': [
                        {'ts': '2026-12-28T08:10:00Z', 'app': 'zalo.exe', 'title': 'Zalo Chat', 'duration_sec': 600},
                    ],
                },
            ],
        }
        gz_body = gzip.compress(json.dumps(payload).encode('utf-8'))
        r_sync = anon.post(
            reverse('lms:api_csroom_session_sync', args=[session.id]),
            data=gz_body,
            content_type='application/json',
            HTTP_CONTENT_ENCODING='gzip',
            HTTP_X_CSROOM_TOKEN=gv_token,
        )
        self.assertEqual(r_sync.status_code, 200)
        self.assertEqual(r_sync.json()['synced'], 2)

        rec1 = LabStudentRecord.objects.get(lab_session=session, profile=self.students[0][1])
        self.assertEqual(rec1.machine_name, 'LAB01-PC01')
        self.assertEqual(rec1.group_name, 'Nhóm 1')
        self.assertEqual(rec1.flagged_events_count, 0)
        # Verify URL query token was stripped from timeline title!
        self.assertNotIn('secret123', json.dumps(rec1.activity_timeline))
        self.assertNotIn('session=xyz', json.dumps(rec1.activity_timeline))

        rec3 = LabStudentRecord.objects.get(lab_session=session, profile=self.students[2][1])
        self.assertEqual(rec3.flagged_events_count, 1)

        # Anti-stale check: older sync_seq=2 must be skipped
        r_stale = anon.post(
            reverse('lms:api_csroom_session_sync', args=[session.id]),
            data=json.dumps({'sync_seq': 2, 'records': [{'username': 'hs_lab1', 'machine_name': 'OLD-PC'}]}),
            content_type='application/json',
            HTTP_X_CSROOM_TOKEN=gv_token,
        )
        self.assertEqual(r_stale.status_code, 200)
        self.assertEqual(r_stale.json()['skipped_stale'], 1)
        rec1.refresh_from_db()
        self.assertEqual(rec1.machine_name, 'LAB01-PC01')

    def test_bulk_group_and_idempotent_gradebook_evaluation(self):
        client = Client()
        client.force_login(self.teacher)

        session = LabSession.objects.create(
            classroom=self.classroom,
            created_by=self.teacher_profile,
            title='Thực hành Nhóm C++',
            room_name='LAB-02',
            primary_grade_item=self.item,
        )
        session.assigned_items.add(self.item)

        # Mark hs1 (Nhóm 1) present, hs2 (Nhóm 1) absent, hs3 (Nhóm 2) present with flag
        r1 = LabStudentRecord.objects.create(lab_session=session, profile=self.students[0][1], group_name='Nhóm 1', attendance_status='present', active_seconds=2100)
        r2 = LabStudentRecord.objects.create(lab_session=session, profile=self.students[1][1], group_name='Nhóm 1', attendance_status='absent', active_seconds=0)
        r3 = LabStudentRecord.objects.create(lab_session=session, profile=self.students[2][1], group_name='Nhóm 2', attendance_status='present', active_seconds=1500, flagged_events_count=2)

        # 1. Group grading on Nhóm 1 with skip_absent=1 (+1.00): hs1 becomes 7.50 + 1.00 = 8.50, hs2 stays untouched (7.50)
        resp_grp = client.post(reverse('lms:lab_session_evaluate', args=[self.classroom.code, session.id]), {
            'mode': 'group',
            'group_name': 'Nhóm 1',
            'score_adjustment': '+1.00',
            'teacher_comment': 'Nhóm làm việc tốt',
            'target_item_id': str(self.item.id),
            'apply_to_gradebook': '1',
            'skip_absent': '1',
        })
        self.assertEqual(resp_grp.status_code, 302)

        g1 = GradeEntry.objects.get(course_item=self.item, profile=self.students[0][1])
        g2 = GradeEntry.objects.get(course_item=self.item, profile=self.students[1][1])
        self.assertEqual(g1.final_score, Decimal('8.50'))
        self.assertEqual(g2.final_score, Decimal('7.50'))

        # 2. Idempotency: re-evaluating hs1 with +0.50 MUST produce 8.00 (7.50 + 0.50), NOT 9.00!
        client.post(reverse('lms:lab_session_evaluate', args=[self.classroom.code, session.id]), {
            'mode': 'single',
            'record_id': str(r1.id),
            'score_adjustment': '+0.50',
            'teacher_comment': 'Điều chỉnh lại +0.5',
            'target_item_id': str(self.item.id),
            'apply_to_gradebook': '1',
        })
        g1.refresh_from_db()
        self.assertEqual(g1.final_score, Decimal('8.00'))

        # 3. Bulk penalty (-1.00) on hs3 + participation log
        client.post(reverse('lms:lab_session_evaluate', args=[self.classroom.code, session.id]), {
            'mode': 'bulk',
            'record_ids': [str(r3.id)],
            'score_adjustment': '-1.00',
            'teacher_comment': 'Mở Zalo trong giờ thực hành',
            'target_item_id': str(self.item.id),
            'apply_to_gradebook': '1',
            'record_participation': '1',
        })
        g3 = GradeEntry.objects.get(course_item=self.item, profile=self.students[2][1])
        self.assertEqual(g3.final_score, Decimal('6.50'))
        self.assertEqual(ClassroomParticipationLog.objects.filter(classroom=self.classroom, profile=self.students[2][1]).count(), 1)

        # 4. Page rendering & Excel export work cleanly for teacher, forbidden for student
        self.assertEqual(client.get(reverse('lms:lab_session_list', args=[self.classroom.code])).status_code, 200)
        self.assertEqual(client.get(reverse('lms:lab_session_detail', args=[self.classroom.code, session.id])).status_code, 200)
        xlsx = client.get(reverse('lms:lab_session_export_xlsx', args=[self.classroom.code, session.id]))
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn('spreadsheetml', xlsx['Content-Type'])

        stu_client = Client()
        stu_client.force_login(self.students[0][0])
        self.assertEqual(stu_client.get(reverse('lms:lab_session_detail', args=[self.classroom.code, session.id])).status_code, 403)

    def test_live_practice_dashboard_and_json_api(self):
        from django.utils import timezone

        client = Client()
        client.force_login(self.teacher)

        session = LabSession.objects.create(
            classroom=self.classroom,
            created_by=self.teacher_profile,
            title='Thực hành Live Dashboard',
            room_name='LAB-01',
            primary_grade_item=self.item,
        )
        session.assigned_items.add(self.item)

        now = timezone.now()
        LabStudentRecord.objects.create(
            lab_session=session,
            profile=self.students[0][1],
            group_name='Nhóm 1',
            machine_name='LAB01-PC01',
            lan_ip='192.168.1.101',
            attendance_status='present',
            first_login_at=now,
            last_seen_at=now,
            active_seconds=1200,
            app_usage_summary={'code.exe': 900, 'chrome.exe': 300},
            activity_timeline=[
                {'ts': now.isoformat(), 'app': 'code.exe', 'title': 'bai14.cpp - VS Code', 'duration_sec': 900, 'flag': 'allowed'},
            ],
            flagged_events_count=0,
        )
        LabStudentRecord.objects.create(
            lab_session=session,
            profile=self.students[2][1],
            group_name='Nhóm 2',
            machine_name='LAB01-PC03',
            lan_ip='192.168.1.103',
            attendance_status='present',
            first_login_at=now,
            last_seen_at=now,
            active_seconds=600,
            app_usage_summary={'zalo.exe': 600},
            activity_timeline=[
                {'ts': now.isoformat(), 'app': 'zalo.exe', 'title': 'Zalo', 'duration_sec': 600, 'flag': 'flagged'},
            ],
            flagged_events_count=1,
        )

        # 1. Dashboard HTML renders cleanly for teacher
        dash_html = client.get(reverse('lms:lab_session_dashboard', args=[self.classroom.code, session.id]))
        self.assertEqual(dash_html.status_code, 200)

        # 2. Dashboard live JSON returns accurate counts, live apps & submission progress
        dash_json = client.get(reverse('lms:lab_session_dashboard_data', args=[self.classroom.code, session.id]))
        self.assertEqual(dash_json.status_code, 200)
        payload = dash_json.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['summary']['total_students'], 4)
        self.assertEqual(payload['summary']['present_count'], 2)
        self.assertEqual(payload['summary']['online_now_count'], 2)
        self.assertEqual(payload['summary']['flagged_students_count'], 1)
        # 3 students already had GradeEntry status='graded' in setUp
        self.assertEqual(payload['summary']['submitted_pairs'], 3)
        self.assertEqual(payload['items_summary'][0]['submitted'], 3)
        apps_by_name = {a['app']: a['count'] for a in payload['top_live_apps']}
        self.assertEqual(apps_by_name.get('code.exe'), 1)
        self.assertEqual(apps_by_name.get('zalo.exe'), 1)

        # 3. Student is strictly forbidden from viewing live dashboard HTML & JSON
        stu_client = Client()
        stu_client.force_login(self.students[0][0])
        self.assertEqual(stu_client.get(reverse('lms:lab_session_dashboard', args=[self.classroom.code, session.id])).status_code, 403)
        self.assertEqual(stu_client.get(reverse('lms:lab_session_dashboard_data', args=[self.classroom.code, session.id])).status_code, 403)

    def test_assign_multiple_resources_and_exercises_to_session(self):
        client = Client()
        client.force_login(self.teacher)

        # Create 2 more items (1 lesson/doc + 1 extra exercise) in the same classroom
        res_doc = Resource.objects.create(
            title='Slide Bài giảng Vòng lặp',
            owner=self.teacher_profile,
            handler_code='interactive_lesson',
            subject=self.subject,
        )
        ver_doc = res_doc.create_new_version(payload={'body': 'Bài giảng'}, created_by=self.teacher_profile)
        item_doc = CourseItem.objects.create(module=self.module, resource=res_doc, pinned_version=ver_doc, max_score=Decimal('10.00'))

        res_ex2 = Resource.objects.create(
            title='Bài tập 2: Đệ quy',
            owner=self.teacher_profile,
            handler_code='code_exercise',
            subject=self.subject,
        )
        ver_ex2 = res_ex2.create_new_version(payload={'prompt': 'Tính giai thừa'}, created_by=self.teacher_profile)
        item_ex2 = CourseItem.objects.create(module=self.module, resource=res_ex2, pinned_version=ver_ex2, max_score=Decimal('10.00'))

        # Create an item in ANOTHER classroom to verify anti-IDOR filtering
        other_course = Course.objects.create(title='Khóa khác', owner=self.other_teacher_profile, subject=self.subject)
        other_mod = Module.objects.create(course=other_course, title='Chương khác', order=1)
        other_item = CourseItem.objects.create(module=other_mod, resource=res_ex2, pinned_version=ver_ex2)

        session = LabSession.objects.create(
            classroom=self.classroom,
            created_by=self.teacher_profile,
            title='Thực hành đa học liệu',
            room_name='LAB-01',
        )

        # Assign all 3 valid items + attempt to smuggle other_item (must be ignored!)
        resp = client.post(reverse('lms:lab_session_update_items', args=[self.classroom.code, session.id]), {
            'assigned_item_ids': [str(self.item.id), str(item_doc.id), str(item_ex2.id), str(other_item.id)],
            'primary_grade_item_id': str(item_ex2.id),
        })
        self.assertEqual(resp.status_code, 302)

        session.refresh_from_db()
        assigned_ids = set(session.assigned_items.values_list('id', flat=True))
        self.assertEqual(assigned_ids, {self.item.id, item_doc.id, item_ex2.id})
        self.assertNotIn(other_item.id, assigned_ids)
        self.assertEqual(session.primary_grade_item_id, item_ex2.id)

        # Verify Live Dashboard JSON reflects all 3 items
        dash = client.get(reverse('lms:lab_session_dashboard_data', args=[self.classroom.code, session.id])).json()
        self.assertEqual(dash['summary']['total_items'], 3)
        self.assertEqual(len(dash['items_summary']), 3)

        # Verify CSRoom-Master API returns all 3 assigned items with play_url
        tok = client.post(
            reverse('lms:api_csroom_auth_token'),
            data=json.dumps({'username': 'gv_lab', 'password': 'pass1234'}),
            content_type='application/json',
        ).json()['token']
        api_res = Client().get(reverse('lms:api_csroom_sessions'), HTTP_X_CSROOM_TOKEN=tok).json()
        sess_data = [s for s in api_res['sessions'] if s['id'] == session.id][0]
        self.assertEqual(len(sess_data['assigned_items']), 3)
