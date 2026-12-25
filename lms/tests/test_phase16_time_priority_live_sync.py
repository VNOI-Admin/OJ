"""Phase 16 Tests: 5-Tier Server Time Priority, Zero-Reload Live Clock Sync (/clock/),
Teacher Live Extension (Whole Class / Per Student / Reopen Expired), Auto-Sync on Config Edit,
CT 2018 Official Quiz & HTML AI (Classroom + Open QR), RBAC Anti-IDOR, and HTML AI Prompt Rules.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client, TestCase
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
    Subject,
)
from lms.services.grading import get_or_create_attempt, submit_attempt_score
from lms.services.time_control import resolve_effective_time_limit


class LmsTimePriorityAndLiveSyncTestCase(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user('gv_time', 'gvt@csoj.test', 'pass1234', is_staff=True)
        self.teacher_profile = Profile.objects.create(user=self.teacher)
        self.other_teacher = User.objects.create_user('gv_other_t', 'gvot@csoj.test', 'pass1234', is_staff=True)
        self.other_teacher_profile = Profile.objects.create(user=self.other_teacher)

        self.stu1 = User.objects.create_user('hs_t1', 'hst1@csoj.test', 'pass1234')
        self.stu1_profile = Profile.objects.create(user=self.stu1)
        self.stu2 = User.objects.create_user('hs_t2', 'hst2@csoj.test', 'pass1234')
        self.stu2_profile = Profile.objects.create(user=self.stu2)

        self.subject = Subject.objects.create(code='TIN16', name='Tin học 12')
        self.course = Course.objects.create(title='Kỳ thi CT 2018', owner=self.teacher_profile, subject=self.subject)
        self.classroom = Classroom.objects.create(
            code='THI2018',
            name='Lớp 12A1 - Thi CT 2018',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.teacher_profile, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.stu1_profile, role='student', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.stu2_profile, role='student', status='active')
        self.module = Module.objects.create(course=self.course, title='Kiểm tra chính thức', order=1)

        # Create a CT 2018 Quiz Resource with default 15 minutes
        self.quiz = Quiz.objects.create(title='Đề thi chính thức CT 2018', owner=self.teacher_profile, subject=self.subject)
        q1 = Question.objects.create(
            owner=self.teacher_profile,
            subject=self.subject,
            question_type='mcq',
            stem='1 Byte bằng bao nhiêu bit?',
            payload={'choices': [{'key': 'A', 'text': '4'}, {'key': 'B', 'text': '8'}], 'correct': 'B'},
            default_points=Decimal('1.00'),
        )
        QuizQuestion.objects.create(quiz=self.quiz, question=q1, order=1, points=Decimal('1.00'))

        self.res_quiz = Resource.objects.create(
            title='Đề thi CT 2018 gốc',
            owner=self.teacher_profile,
            subject=self.subject,
            handler_code='quiz',
            config={'quiz_id': self.quiz.id, 'time_limit_minutes': 15},
        )
        self.res_quiz.create_new_version(
            payload={'quiz_id': self.quiz.id},
            config_snapshot={'quiz_id': self.quiz.id, 'time_limit_minutes': 15},
            created_by=self.teacher_profile,
        )

        # Create an HTML AI Resource with suggested_minutes=15
        self.res_html = Resource.objects.create(
            title='Bài kiểm tra HTML AI gốc',
            owner=self.teacher_profile,
            subject=self.subject,
            handler_code='html_ai',
            config={'suggested_minutes': 15, 'default_max_score': 10},
        )
        self.res_html.create_new_version(
            payload={'entry_file': 'index.html'},
            config_snapshot={'suggested_minutes': 15, 'default_max_score': 10},
            created_by=self.teacher_profile,
        )

    def test_five_tier_time_priority_hierarchy_classroom_and_qr(self):
        # 1. CourseItem without override -> inherits Tier 3 (Root Resource: 15 min)
        ci = CourseItem.objects.create(
            module=self.module,
            resource=self.res_html,
            pinned_version=self.res_html.current_version,
            config={},
        )
        eff1 = resolve_effective_time_limit(course_item=ci)
        self.assertEqual(eff1['minutes'], 15)
        self.assertEqual(eff1['source'], 'resource')

        # 2. CourseItem custom time_limit_minutes=25 -> Tier 2 overrides Tier 3!
        ci.config = {'time_limit_minutes': 25}
        ci.save()
        eff2 = resolve_effective_time_limit(course_item=ci)
        self.assertEqual(eff2['minutes'], 25)
        self.assertEqual(eff2['source'], 'course_item')

        # 3. CourseItem explicit time_limit_unlimited=True -> Tier 2 overrides Tier 3 to 0 (unlimited)!
        ci.config = {'time_limit_minutes': 0, 'time_limit_unlimited': True}
        ci.save()
        eff3 = resolve_effective_time_limit(course_item=ci)
        self.assertEqual(eff3['minutes'], 0)
        self.assertEqual(eff3['source'], 'course_item_unlimited')

        # 4. OpenAccessShare (QR): 0 inherits resource (15m), >0 overrides resource (30m)
        share = OpenAccessShare.objects.create(
            title='QR HTML AI',
            resource=self.res_html,
            owner=self.teacher_profile,
            time_limit_minutes=0,
        )
        self.assertEqual(resolve_effective_time_limit(share=share)['minutes'], 15)
        share.time_limit_minutes = 30
        share.save()
        eff_qr = resolve_effective_time_limit(share=share)
        self.assertEqual(eff_qr['minutes'], 30)
        self.assertEqual(eff_qr['source'], 'open_share')

    def test_teacher_editing_course_item_config_auto_syncs_active_attempts_and_clock_api(self):
        ci = CourseItem.objects.create(
            module=self.module,
            resource=self.res_quiz,
            pinned_version=self.res_quiz.current_version,
            config={'time_limit_minutes': 15},
            due_at=timezone.now() + timedelta(minutes=20),
        )
        att, err = get_or_create_attempt(ci, self.stu1_profile)
        self.assertIsNone(err)
        self.assertIsNotNone(att.expires_at)
        orig_exp = att.expires_at

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)

        # Teacher updates CourseItem time from 15 -> 30 minutes via Slide-over Config Panel (keeping existing due_at)
        r_upd = c_gv.post(reverse('lms:item_config_panel', args=[ci.id]), {
            'title_override': '',
            'instructions': '',
            'target_scope': 'all',
            'due_at': timezone.localtime(ci.due_at).strftime('%Y-%m-%dT%H:%M'),
            'max_score': '10.00',
            'weight': '1.00',
            'grade_category': 'regular',
            'scoring_mode': 'highest',
            'is_visible': 'on',
            'scores_published': 'on',
            'time_limit_minutes': '30',
            'max_attempts': '1',
            'auto_submit_on_timeout': 'on',
            'max_tab_switches': '3',
        })
        self.assertEqual(r_upd.status_code, 302)

        att.refresh_from_db()
        ci.refresh_from_db()
        # Active attempt expires_at automatically increased by ~15 minutes!
        self.assertGreater(att.expires_at, orig_exp + timedelta(minutes=14))
        # CourseItem.due_at also auto-extended so student isn't blocked!
        self.assertGreaterEqual(ci.due_at, att.expires_at)

        # Student browser polls /clock/ -> gets updated remaining_seconds (~1800s) with ZERO reload!
        r_clk = c_stu1.get(reverse('lms:api_attempt_clock', args=[att.id]) + f'?token={att.attempt_token}')
        self.assertEqual(r_clk.status_code, 200)
        data = r_clk.json()
        self.assertTrue(data['ok'])
        self.assertFalse(data['is_unlimited'])
        self.assertGreater(data['remaining_seconds'], 1700)
        self.assertGreaterEqual(data['extension_count'], 1)

        # Teacher switches to Unlimited -> student clock immediately becomes is_unlimited=True!
        c_gv.post(reverse('lms:item_config_panel', args=[ci.id]), {
            'title_override': '',
            'instructions': '',
            'target_scope': 'all',
            'max_score': '10.00',
            'weight': '1.00',
            'grade_category': 'regular',
            'scoring_mode': 'highest',
            'is_visible': 'on',
            'scores_published': 'on',
            'time_limit_minutes': '0',
            'time_limit_unlimited': 'on',
            'max_attempts': '1',
            'auto_submit_on_timeout': 'on',
            'max_tab_switches': '3',
        })
        r_clk2 = c_stu1.get(reverse('lms:api_attempt_clock', args=[att.id]) + f'?token={att.attempt_token}')
        self.assertTrue(r_clk2.json()['is_unlimited'])
        self.assertIsNone(r_clk2.json()['remaining_seconds'])

    def test_live_extension_whole_class_and_per_student_reopen_expired_and_submit_after_original_deadline(self):
        ci = CourseItem.objects.create(
            module=self.module,
            resource=self.res_html,
            pinned_version=self.res_html.current_version,
            config={'time_limit_minutes': 10},
            due_at=timezone.now() + timedelta(minutes=12),
        )
        # Student 1: actively taking exam, 1 minute left
        att1, _ = get_or_create_attempt(ci, self.stu1_profile)
        Attempt.objects.filter(pk=att1.pk).update(expires_at=timezone.now() + timedelta(minutes=1))
        att1.refresh_from_db()

        # Student 2: just expired 2 minutes ago!
        att2, _ = get_or_create_attempt(ci, self.stu2_profile)
        Attempt.objects.filter(pk=att2.pk).update(
            status='expired',
            expires_at=timezone.now() - timedelta(minutes=2),
            submitted_at=timezone.now() - timedelta(minutes=2),
        )
        att2.refresh_from_db()

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)

        # Teacher clicks "+10 minutes" for WHOLE CLASS (with reopen_expired + update_default)
        r_all = c_gv.post(reverse('lms:course_item_extend_time', args=[ci.id]), {
            'add_minutes': '10',
            'reopen_expired': '1',
            'update_default': '1',
            'reason': 'Sự cố đường truyền phòng máy',
        })
        self.assertEqual(r_all.status_code, 302)

        att1.refresh_from_db()
        att2.refresh_from_db()
        ci.refresh_from_db()

        # Student 1 now has ~11 minutes left; Student 2 reopened to in_progress with ~10 minutes left!
        self.assertEqual(att1.status, 'in_progress')
        self.assertGreater(att1.expires_at, timezone.now() + timedelta(minutes=10))
        self.assertEqual(att2.status, 'in_progress')
        self.assertIsNone(att2.submitted_at)
        self.assertGreater(att2.expires_at, timezone.now() + timedelta(minutes=9))
        # CourseItem default updated from 10 -> 20 minutes for future entrants, and due_at pushed forward
        self.assertEqual(ci.config.get('time_limit_minutes'), 20)
        self.assertGreaterEqual(ci.due_at, att1.expires_at)

        # Teacher grants an EXTRA +5 minutes specifically to Student 1 ONLY
        r_one = c_gv.post(reverse('lms:attempt_extend_time', args=[att1.id]), {
            'add_minutes': '5',
            'reason': 'Máy HS bị treo chuột',
        })
        self.assertEqual(r_one.status_code, 302)
        att1.refresh_from_db()
        att2.refresh_from_db()
        self.assertEqual(att1.result_detail.get('total_extra_minutes'), 15)
        self.assertEqual(att2.result_detail.get('total_extra_minutes'), 10)

        # Student 1 polls /clock/ and submits successfully under the extended server deadline
        clk = c_stu1.get(reverse('lms:api_attempt_clock', args=[att1.id]) + f'?token={att1.attempt_token}').json()
        self.assertEqual(clk['total_extra_minutes'], 15)
        self.assertGreater(clk['remaining_seconds'], 850)

        ok, _msg = submit_attempt_score(att1, raw_score=9, raw_max_score=10, answers={'q1': 'A'})
        self.assertTrue(ok)
        att1.refresh_from_db()
        self.assertEqual(att1.status, 'graded')

        # Quiz play page for teacher shows the Live Time Control Bar & per-student controls
        ci_quiz = CourseItem.objects.create(
            module=self.module,
            resource=self.res_quiz,
            pinned_version=self.res_quiz.current_version,
            config={'time_limit_minutes': 20},
        )
        get_or_create_attempt(ci_quiz, self.stu1_profile)
        r_qstaff = c_gv.get(reverse('lms:course_item_play', args=[ci_quiz.id]))
        self.assertEqual(r_qstaff.status_code, 200)
        self.assertIn('Điều khiển Thời gian thi trực tiếp', r_qstaff.content.decode('utf-8'))

    def test_open_qr_exam_live_extension_config_sync_and_clock_api(self):
        share = OpenAccessShare.objects.create(
            title='Thi CT 2018 qua QR',
            quiz=self.quiz,
            owner=self.teacher_profile,
            time_limit_minutes=15,
            close_at=timezone.now() + timedelta(minutes=16),
            is_active=True,
        )
        c_guest = Client()
        r_in = c_guest.post(
            reverse('lms:open_share_checkin', args=[share.access_code]),
            {'full_name': 'Trần Thị Thi', 'class_name': '12A1'},
            follow=True,
        )
        self.assertEqual(r_in.status_code, 200)
        self.assertIn('/api/clock/', r_in.content.decode('utf-8'))

        sub = OpenSubmission.objects.filter(share=share).first()
        self.assertIsNotNone(sub)
        orig_exp = sub.expires_at

        c_gv = Client()
        c_gv.force_login(self.teacher)

        # 1. Teacher edits share time_limit_minutes from 15 -> 25 (keeping close_at) -> auto-syncs active QR submission!
        r_cfg = c_gv.post(reverse('lms:open_share_detail', args=[share.id]), {
            'title': share.title,
            'is_active': '1',
            'close_at': timezone.localtime(share.close_at).strftime('%Y-%m-%dT%H:%M'),
            'max_score': '10.00',
            'time_limit_minutes': '25',
            'max_attempts': '1',
            'max_tab_switches': '3',
            'show_result_after_submit': '1',
        })
        self.assertEqual(r_cfg.status_code, 302)
        sub.refresh_from_db()
        self.assertGreater(sub.expires_at, orig_exp + timedelta(minutes=9))

        # 2. Teacher adds +10 minutes live to whole QR share & +5 minutes to specific student
        c_gv.post(reverse('lms:open_share_extend_time', args=[share.id]), {
            'add_minutes': '10',
            'update_default': '1',
        })
        c_gv.post(reverse('lms:open_submission_extend_time', args=[share.id, sub.id]), {
            'add_minutes': '5',
        })
        share.refresh_from_db()
        sub.refresh_from_db()
        self.assertEqual(share.time_limit_minutes, 35)
        self.assertGreaterEqual(share.close_at, sub.expires_at)

        # 3. Guest polls /open/<code>/api/clock/ -> sees updated remaining_seconds (~40m) with zero reload!
        r_clk = c_guest.get(reverse('lms:open_api_clock', args=[share.access_code]))
        self.assertEqual(r_clk.status_code, 200)
        clk = r_clk.json()
        self.assertTrue(clk['ok'])
        self.assertEqual(clk['total_extra_minutes'], 15)
        self.assertGreater(clk['remaining_seconds'], 2300)

    def test_rbac_blocks_students_and_other_teachers_from_extending_time_or_snooping_clocks(self):
        ci = CourseItem.objects.create(
            module=self.module,
            resource=self.res_quiz,
            pinned_version=self.res_quiz.current_version,
            config={'time_limit_minutes': 20},
        )
        att1, _ = get_or_create_attempt(ci, self.stu1_profile)
        share = OpenAccessShare.objects.create(title='QR RBAC', quiz=self.quiz, owner=self.teacher_profile, time_limit_minutes=20)
        sub = OpenSubmission.objects.create(share=share, full_name='HS A', status='in_progress', expires_at=timezone.now() + timedelta(minutes=10))

        c_stu2 = Client()
        c_stu2.force_login(self.stu2)
        c_other_gv = Client()
        c_other_gv.force_login(self.other_teacher)

        # Student 2 cannot read Student 1's clock or extend time
        self.assertEqual(c_stu2.get(reverse('lms:api_attempt_clock', args=[att1.id])).status_code, 403)
        self.assertEqual(c_stu2.post(reverse('lms:course_item_extend_time', args=[ci.id]), {'add_minutes': '10'}).status_code, 403)
        self.assertEqual(c_stu2.post(reverse('lms:attempt_extend_time', args=[att1.id]), {'add_minutes': '10'}).status_code, 403)

        # Unrelated teacher cannot extend another teacher's Classroom or QR exam
        self.assertEqual(c_other_gv.post(reverse('lms:course_item_extend_time', args=[ci.id]), {'add_minutes': '10'}).status_code, 403)
        self.assertEqual(c_other_gv.post(reverse('lms:attempt_extend_time', args=[att1.id]), {'add_minutes': '10'}).status_code, 403)
        self.assertEqual(c_other_gv.post(reverse('lms:open_share_extend_time', args=[share.id]), {'add_minutes': '10'}).status_code, 403)
        self.assertEqual(c_other_gv.post(reverse('lms:open_submission_extend_time', args=[share.id, sub.id]), {'add_minutes': '10'}).status_code, 403)

    def test_html_ai_prompt_enforces_server_controlled_timer_and_time_update_event(self):
        from lms.services.ai_prompts import ensure_default_ai_prompts, get_prompt_template_body

        ensure_default_ai_prompts(sync_unmodified=True)
        body = get_prompt_template_body('html_ai_resource')
        self.assertIn('TUYỆT ĐỐI KHÔNG TẠO ĐỒNG HỒ ĐẾM NGƯỢC TRONG HTML', body)
        self.assertIn('CSOJ_LMS_TIME_UPDATE', body)
        self.assertIn('serverControlledTimer', body)
        self.assertIn('CSOJ_LMS_FORCE_SUBMIT', body)

    def test_ho_chi_minh_timezone_display_forms_and_zero_raw_template_strftime(self):
        """All LMS datetime displays & datetime-local form fields strictly use Asia/Ho_Chi_Minh (+07:00),
        never raw UTC, even when request timezone is overridden to UTC or America/New_York."""
        from datetime import datetime, timezone as dt_tz
        import glob
        from lms.forms.core import CourseItemConfigForm
        from lms.templatetags.lms_tags import VN_TZ, format_vn_datetime, lms_dt
        from lms.views.open_access import _parse_datetime_local

        utc_dt = datetime(2026, 12, 25, 14, 30, 0, tzinfo=dt_tz.utc)  # 21:30 Asia/Ho_Chi_Minh

        with timezone.override('UTC'):
            self.assertEqual(lms_dt(utc_dt), '25/12/2026 21:30')
            self.assertEqual(lms_dt(utc_dt, '%Y-%m-%dT%H:%M'), '2026-12-25T21:30')
            self.assertEqual(format_vn_datetime(None, empty='-'), '-')

            # _parse_datetime_local must interpret 2026-12-25T21:30 as Asia/Ho_Chi_Minh (14:30 UTC)
            parsed = _parse_datetime_local('2026-12-25T21:30')
            self.assertEqual(parsed, utc_dt)

            # OpenAccessShare status message must show +07:00 local time
            share = OpenAccessShare.objects.create(
                title='QR TZ Check',
                quiz=self.quiz,
                owner=self.teacher_profile,
                open_at=utc_dt,
                is_active=True,
            )
            ok, msg = share.is_currently_open(now=datetime(2026, 12, 25, 10, 0, 0, tzinfo=dt_tz.utc))
            self.assertFalse(ok)
            self.assertIn('25/12/2026 21:30', msg)

            # CourseItemConfigForm renders initial in +07:00 and cleans posted datetime-local as +07:00
            ci = CourseItem.objects.create(
                module=self.module,
                resource=self.res_quiz,
                pinned_version=self.res_quiz.current_version,
                open_at=utc_dt,
                due_at=datetime(2026, 12, 25, 15, 15, 0, tzinfo=dt_tz.utc),
            )
            form_init = CourseItemConfigForm(instance=ci, classroom=self.classroom)
            self.assertEqual(form_init.initial['open_at'], '2026-12-25T21:30')
            self.assertEqual(form_init.initial['due_at'], '2026-12-25T22:15')

            form_post = CourseItemConfigForm(
                data={
                    'title_override': '',
                    'instructions': '',
                    'target_scope': 'all',
                    'open_at': '2026-12-25T21:30',
                    'due_at': '2026-12-25T22:15',
                    'max_score': '10.00',
                    'weight': '1.00',
                    'grade_category': 'regular',
                    'scoring_mode': 'highest',
                    'is_visible': 'on',
                    'scores_published': 'on',
                },
                instance=ci,
                classroom=self.classroom,
            )
            self.assertTrue(form_post.is_valid(), form_post.errors)
            self.assertEqual(form_post.cleaned_data['open_at'].astimezone(VN_TZ).strftime('%Y-%m-%d %H:%M'), '2026-12-25 21:30')
            self.assertEqual(form_post.cleaned_data['due_at'].astimezone(dt_tz.utc).strftime('%Y-%m-%d %H:%M'), '2026-12-25 15:15')

        # Guard: ZERO raw `.strftime(` calls remain in any LMS template!
        raw_hits = []
        for tpl_path in glob.glob('/home/diepbinh/OJ/lms_templates/**/*.html', recursive=True):
            with open(tpl_path, 'r', encoding='utf-8') as f:
                if '.strftime(' in f.read():
                    raw_hits.append(tpl_path)
        self.assertEqual(raw_hits, [], f'Raw .strftime() found in LMS templates: {raw_hits}')

