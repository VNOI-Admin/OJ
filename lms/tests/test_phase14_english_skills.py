"""Phase 14 tests: English Speaking (Mic/Fullscreen/Locked Draw/Anti-Download/Split Grade) & Multi-Part Listening."""

from decimal import Decimal
import json

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import (
    AiPromptTemplate,
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    GradeEntry,
    Module,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.ai_prompts import ensure_default_ai_prompts


class LmsEnglishSkillsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        cls.teacher = User.objects.create_user('en_gv', 'engv@csoj.test', 'pass12345')
        cls.teacher.user_permissions.add(perm)
        cls.prof_gv = Profile.objects.create(user=cls.teacher)

        cls.stu1 = User.objects.create_user('en_hs1', 'enhs1@csoj.test', 'pass12345')
        cls.prof_s1 = Profile.objects.create(user=cls.stu1)

        cls.outsider = User.objects.create_user('en_out', 'enout@csoj.test', 'pass12345')
        cls.prof_out = Profile.objects.create(user=cls.outsider)

        cls.subj = Subject.objects.create(code='EN_TEST', name='Tiếng Anh')
        cls.course = Course.objects.create(title='Tiếng Anh 11A1', owner=cls.prof_gv, subject=cls.subj, grade_level=11)
        cls.classroom = Classroom.objects.create(name='Tiếng Anh 11A1', course=cls.course, created_by=cls.prof_gv, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_s1, role='student', status='active')
        cls.mod = Module.objects.create(course=cls.course, title='Unit 1: Skills')

    def test_handlers_registered_ai_prompts_seeded_and_builder_pages_render(self):
        self.assertIsNotNone(get_handler('english_speaking'))
        self.assertIsNotNone(get_handler('english_listening'))

        ensure_default_ai_prompts()
        self.assertTrue(AiPromptTemplate.objects.filter(code='english_speaking_prompts').exists())
        self.assertTrue(AiPromptTemplate.objects.filter(code='english_listening_json').exists())

        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_spk = c_gv.get(reverse('lms:library_create_handler', args=['english_speaking']))
        self.assertEqual(r_spk.status_code, 200)
        self.assertContains(r_spk, 'Hình thức tổ chức thi / nộp bài Nói')
        self.assertContains(r_spk, 'Tạo nhanh Rubric Nói CT 2018')

        r_lst = c_gv.get(reverse('lms:library_create_handler', args=['english_listening']))
        self.assertEqual(r_lst.status_code, 200)
        self.assertContains(r_lst, 'Danh sách Part, File nghe')

    def test_english_speaking_full_flow_locked_draw_antidownload_and_split_grader(self):
        prompts_json = json.dumps({
            'prompts': [
                {'title': 'Topic 1: Green Living', 'body': 'Talk about eco-friendly habits.', 'cue_points': ['What habit', 'Why useful']},
                {'title': 'Topic 2: Future Cities', 'body': 'Describe a smart city.', 'cue_points': ['Transport', 'Energy']},
                {'title': 'Topic 3: Cultural Heritage', 'body': 'Talk about a historic place.', 'cue_points': ['Location', 'History']},
            ]
        })
        res = Resource.objects.create(title='Speaking Midterm 11', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'prep_seconds': 45,
                'speak_seconds': 90,
                'warn_seconds': 15,
                'draw_mode': 'random',
                'allow_playback': True,
                'allow_early_start': True,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': prompts_json,
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'Bước 1: Chuẩn bị máy')
        self.assertContains(r_play, 'lms_audio_recorder.js')
        self.assertContains(r_play, 'spk-gain-slider')
        self.assertContains(r_play, 'spk-noise-chk')
        self.assertContains(r_play, 'controlsList="nodownload noplaybackrate"')

        # 1. Draw topic -> locked server-side; second call (F5 reload) MUST return exact same prompt & attempt!
        draw_url = reverse('lms:api_speaking_draw', args=[ci.id])
        r_d1 = c_stu.post(draw_url)
        self.assertEqual(r_d1.status_code, 200)
        d1 = r_d1.json()
        self.assertTrue(d1['ok'])
        att_id = d1['attempt_id']

        r_d2 = c_stu.post(draw_url)
        d2 = r_d2.json()
        self.assertEqual(d2['attempt_id'], att_id)
        self.assertEqual(d2['drawn_prompt']['title'], d1['drawn_prompt']['title'])

        # 2. Reject 0-byte audio upload; accept Safari/Chrome/WAV audio with DSP metadata
        empty_blob = SimpleUploadedFile('empty.webm', b'', content_type='audio/webm')
        self.assertEqual(
            c_stu.post(reverse('lms:api_speaking_upload', args=[att_id]), {'audio': empty_blob}).status_code,
            400,
        )

        fake_webm = SimpleUploadedFile('rec.webm', b'\x1a\x45\xdf\xa3' + b'0' * 128, content_type='audio/webm;codecs=opus')
        r_up = c_stu.post(
            reverse('lms:api_speaking_upload', args=[att_id]),
            {
                'audio': fake_webm,
                'duration_sec': '72',
                'dsp_gain': '2.5',
                'dsp_noise_filter': '1',
                'outline_text': '- Intro: Green living\n- Point 1: Recycle plastic bottles',
            },
        )
        self.assertEqual(r_up.status_code, 200)
        up_data = r_up.json()
        self.assertTrue(up_data['ok'])
        att_mid = Attempt.objects.get(pk=att_id)
        self.assertEqual(att_mid.answers['audio_mime'], 'audio/webm')
        self.assertEqual(att_mid.answers['audio_dsp']['gain'], '2.5')
        self.assertTrue(att_mid.answers['audio_dsp']['noise_filter'])
        self.assertIn('Recycle plastic bottles', att_mid.answers['outline_text'])

        # 3. Anti-download inline stream + Range 206 support
        audio_url = up_data['audio_url']
        r_au = c_stu.get(audio_url)
        self.assertEqual(r_au.status_code, 200)
        self.assertEqual(r_au['Content-Disposition'], 'inline')
        self.assertIn('no-store', r_au['Cache-Control'])

        r_rng = c_stu.get(audio_url, HTTP_RANGE='bytes=0-15')
        self.assertEqual(r_rng.status_code, 206)
        self.assertEqual(len(r_rng.content), 16)

        # Outsider blocked (403)
        c_out = Client()
        c_out.force_login(self.outsider)
        self.assertEqual(c_out.post(draw_url).status_code, 403)
        self.assertEqual(c_out.get(audio_url).status_code, 403)

        # 4. Final Submit -> pushes to Grading Queue & Teacher Split-Screen Grader
        r_sub = c_stu.post(reverse('lms:api_speaking_submit', args=[att_id]))
        self.assertEqual(r_sub.status_code, 200)
        self.assertTrue(r_sub.json()['ok'])
        att = Attempt.objects.get(pk=att_id)
        self.assertEqual(att.status, 'submitted')

        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_q = c_gv.get(reverse('lms:grading_queue'))
        self.assertContains(r_q, 'Speaking Midterm 11')
        self.assertContains(r_q, 'Bài thi Nói (Speaking)')

        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att_id]))
        self.assertEqual(r_split.status_code, 200)
        self.assertContains(r_split, d1['drawn_prompt']['title'])
        self.assertContains(r_split, 'Recycle plastic bottles')
        self.assertContains(r_split, 'Bản ghi âm bài nói của học sinh')

    def test_english_listening_multipart_play_limits_no_leak_and_autograde(self):
        parts_payload = json.dumps({
            'schema_version': 'csoj_listening_v1',
            'parts': [
                {
                    'id': 'part1',
                    'title': 'Part 1: Dialogue',
                    'instructions': 'Choose A, B, C or D.',
                    'max_plays': 2,
                    'allow_seek': False,
                    'transcript': 'SECRET_TRANSCRIPT_PART1_NEVER_LEAK',
                    'questions': [
                        {
                            'id': 'q1',
                            'type': 'mcq',
                            'prompt': 'Where are they meeting?',
                            'choices': [
                                {'key': 'A', 'text': 'Library'},
                                {'key': 'B', 'text': 'Station'},
                            ],
                            'answer': 'A',
                            'points': 2.0,
                            'explanation': 'SECRET_EXPLANATION_Q1',
                        },
                        {
                            'id': 'q2',
                            'type': 'tf',
                            'prompt': 'The meeting starts at 8 AM.',
                            'answer': 'False',
                            'points': 2.0,
                        },
                    ],
                },
                {
                    'id': 'part2',
                    'title': 'Part 2: Gap Filling',
                    'instructions': 'Write a number or word.',
                    'max_plays': 1,
                    'allow_seek': False,
                    'transcript': 'SECRET_TRANSCRIPT_PART2_UNLOCK_AFTER',
                    'questions': [
                        {
                            'id': 'q3',
                            'type': 'fill_blank',
                            'prompt': 'The ticket costs ___ dollars.',
                            'accepted_answers': ['15', 'fifteen'],
                            'points': 6.0,
                        },
                    ],
                },
            ],
        })
        res = Resource.objects.create(title='Listening Unit 1', owner=self.prof_gv, subject=self.subj, handler_code='english_listening')
        get_handler('english_listening').on_save(
            res,
            {
                'default_max_score': Decimal('10.00'),
                'suggested_minutes': 20,
                'default_max_plays': 2,
                'default_allow_seek': False,
                'show_transcript_after': True,
                'show_answers_after': True,
                'parts_json': parts_payload,
            },
            uploaded_files={
                'part_audio_part1': SimpleUploadedFile('p1.mp3', b'ID3' + b'\x00' * 100, content_type='audio/mpeg'),
                'part_audio_part2': SimpleUploadedFile('p2.mp3', b'ID3' + b'\x01' * 100, content_type='audio/mpeg'),
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Player & Start API MUST NOT leak transcript or explanation/answers before submit!
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertNotContains(r_play, 'SECRET_TRANSCRIPT_PART1_NEVER_LEAK')
        self.assertNotContains(r_play, 'SECRET_EXPLANATION_Q1')

        r_start = c_stu.post(reverse('lms:api_listening_start', args=[ci.id]))
        self.assertEqual(r_start.status_code, 200)
        start_data = r_start.json()
        self.assertNotIn('SECRET_TRANSCRIPT_PART1_NEVER_LEAK', r_start.content.decode('utf-8'))
        att_id = start_data['attempt_id']

        # 2. Server-side max_plays enforcement (part2 max_plays=1 -> 1st ok, 2nd blocked 400!)
        tick_url = reverse('lms:api_listening_play_tick', args=[att_id])
        r_t1 = c_stu.post(tick_url, data=json.dumps({'part_id': 'part2'}), content_type='application/json')
        self.assertEqual(r_t1.status_code, 200)
        self.assertEqual(r_t1.json()['remaining'], 0)

        r_t2 = c_stu.post(tick_url, data=json.dumps({'part_id': 'part2'}), content_type='application/json')
        self.assertEqual(r_t2.status_code, 400)
        self.assertFalse(r_t2.json()['allowed'])

        # 3. Audio stream RBAC + signed playback lease check (part1 has max_plays > 0)
        au_url = reverse('lms:secure_listening_audio', args=[ci.id, 'part1'])
        self.assertEqual(c_stu.get(au_url).status_code, 403)
        r_p1 = c_stu.post(tick_url, data=json.dumps({'part_id': 'part1'}), content_type='application/json')
        self.assertEqual(r_p1.status_code, 200)
        au_leased_url = r_p1.json()['audio_url']
        self.assertEqual(c_stu.get(au_leased_url).status_code, 200)
        c_out = Client()
        c_out.force_login(self.outsider)
        self.assertEqual(c_out.get(au_leased_url).status_code, 403)

        # 4. Submit Listening answers (alternate accepted answer "Fifteen" with spaces!) -> 10.00/10.00 + transcript unlocked!
        r_sub = c_stu.post(
            reverse('lms:api_listening_submit', args=[att_id]),
            data=json.dumps({'responses': {'q1': 'A', 'q2': 'False', 'q3': '  Fifteen. '}}),
            content_type='application/json',
        )
        self.assertEqual(r_sub.status_code, 200)
        sdata = r_sub.json()
        self.assertEqual(sdata['score'], '10.00')
        self.assertEqual(sdata['correct_count'], 3)
        self.assertEqual(len(sdata['transcripts']), 2)
        self.assertIn('SECRET_TRANSCRIPT_PART2_UNLOCK_AFTER', sdata['transcripts'][1]['transcript'])

        ge = GradeEntry.objects.get(course_item=ci, profile=self.prof_s1)
        self.assertEqual(ge.normalized_score, Decimal('10.00'))

    def test_open_access_qr_for_speaking_with_outline_and_multipart_listening(self):
        from lms.models import OpenAccessShare, OpenSubmission

        # 1. Create Speaking & Listening resources and enable QR Open Access for BOTH
        res_spk = Resource.objects.create(title='QR Speaking Test', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res_spk,
            {
                'prep_seconds': 30, 'speak_seconds': 60, 'warn_seconds': 10,
                'draw_mode': 'random', 'allow_playback': True, 'allow_early_start': True,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': 'Topic A: AI in Daily Life\nExplain benefits of AI.\n- Education\n- Healthcare',
            },
            user=self.teacher,
        )
        res_lst = Resource.objects.create(title='QR Listening Test', owner=self.prof_gv, subject=self.subj, handler_code='english_listening')
        get_handler('english_listening').on_save(
            res_lst,
            {
                'default_max_score': Decimal('10.00'), 'suggested_minutes': 15,
                'default_max_plays': 1, 'default_allow_seek': False,
                'show_transcript_after': True, 'show_answers_after': True,
                'parts_json': json.dumps({
                    'parts': [{
                        'id': 'p1', 'title': 'Part 1', 'max_plays': 1, 'transcript': 'OPEN_SECRET_TRANSCRIPT',
                        'questions': [{'id': 'q1', 'type': 'fill_blank', 'prompt': 'Room ___', 'accepted_answers': ['204'], 'points': 1}],
                    }]
                }),
            },
            uploaded_files={'part_audio_p1': SimpleUploadedFile('open_p1.mp3', b'ID3' + b'\x00' * 80, content_type='audio/mpeg')},
            user=self.teacher,
        )

        c_gv = Client()
        c_gv.force_login(self.teacher)
        self.assertEqual(c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res_spk.id}).status_code, 302)
        self.assertEqual(c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res_lst.id}).status_code, 302)

        share_spk = OpenAccessShare.objects.get(resource=res_spk)
        share_lst = OpenAccessShare.objects.get(resource=res_lst)

        # 2. Anonymous Guest completes QR Speaking (Check-in -> Draw -> Upload Audio + Outline -> Submit)
        g_spk = Client()
        r_ci = g_spk.post(reverse('lms:open_share_checkin', args=[share_spk.access_code]), {'full_name': 'Nguyễn Minh', 'class_name': '11A2'})
        self.assertEqual(r_ci.status_code, 302)
        r_pl = g_spk.get(reverse('lms:open_share_play', args=[share_spk.access_code]))
        self.assertEqual(r_pl.status_code, 200)
        self.assertContains(r_pl, 'spk-outline-input')

        r_dr = g_spk.post(reverse('lms:open_api_speaking_draw', args=[share_spk.access_code]))
        self.assertEqual(r_dr.status_code, 200)
        self.assertEqual(r_dr.json()['drawn_prompt']['title'], 'Topic A: AI in Daily Life')

        fake_au = SimpleUploadedFile('guest.webm', b'\x1a\x45\xdf\xa3' + b'1' * 96, content_type='audio/webm')
        r_up = g_spk.post(reverse('lms:open_api_speaking_upload', args=[share_spk.access_code]), {
            'audio': fake_au, 'duration_sec': '44', 'outline_text': 'Outline guest: AI helps students learn faster.',
        })
        self.assertEqual(r_up.status_code, 200)
        au_url = r_up.json()['audio_url']

        # Session owner & teacher can stream audio; stranger without cookie gets 403!
        self.assertEqual(g_spk.get(au_url).status_code, 200)
        self.assertEqual(c_gv.get(au_url).status_code, 200)
        self.assertEqual(Client().get(au_url).status_code, 403)

        r_sub = g_spk.post(
            reverse('lms:open_api_speaking_submit', args=[share_spk.access_code]),
            data=json.dumps({'outline_text': 'Outline guest: AI helps students learn faster.'}),
            content_type='application/json',
        )
        self.assertEqual(r_sub.status_code, 200)
        sub_spk = OpenSubmission.objects.get(share=share_spk)
        self.assertEqual(sub_spk.status, 'submitted')
        self.assertTrue(sub_spk.needs_manual_grading)

        # Teacher sees Outline + Audio Player in Open Access Gradebook
        r_det = c_gv.get(reverse('lms:open_share_detail', args=[share_spk.id]))
        self.assertContains(r_det, 'Outline guest: AI helps students learn faster.')
        self.assertContains(r_det, au_url)

        # 3. Anonymous Guest completes QR Listening (No transcript leak -> Play limit enforced -> Auto-graded 10/10)
        g_lst = Client()
        g_lst.post(reverse('lms:open_share_checkin', args=[share_lst.access_code]), {'full_name': 'Trần Lan', 'class_name': '11A2'})
        r_lpl = g_lst.get(reverse('lms:open_share_play', args=[share_lst.access_code]))
        self.assertEqual(r_lpl.status_code, 200)
        self.assertNotContains(r_lpl, 'OPEN_SECRET_TRANSCRIPT')

        tick_u = reverse('lms:open_api_listening_play_tick', args=[share_lst.access_code])
        self.assertEqual(g_lst.post(tick_u, data=json.dumps({'part_id': 'p1'}), content_type='application/json').status_code, 200)
        self.assertEqual(g_lst.post(tick_u, data=json.dumps({'part_id': 'p1'}), content_type='application/json').status_code, 400)

        r_lsub = c_stu_open_sub = g_lst.post(
            reverse('lms:open_api_submit', args=[share_lst.access_code]),
            data=json.dumps({'responses': {'q1': '204'}}),
            content_type='application/json',
        )
        self.assertEqual(r_lsub.status_code, 200)
        self.assertEqual(r_lsub.json()['score'], '10.00')

    def test_speaking_choose_code_mode_locked_server_side_classroom_and_qr(self):
        from lms.models import OpenAccessShare, OpenSubmission

        prompts_raw = (
            '[MA101] Topic Alpha: Space Travel\n'
            'SECRET_BODY_ALPHA_HIDDEN_UNTIL_CHOSEN\n'
            '- Point A1\n'
            '---\n'
            '[MA202] Topic Beta: Ocean Life\n'
            'SECRET_BODY_BETA_HIDDEN_UNTIL_CHOSEN\n'
            '- Point B1'
        )
        res = Resource.objects.create(title='Speaking Choose Code', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'speaking_mode': 'choose_code',
                'prep_seconds': 30,
                'speak_seconds': 60,
                'warn_seconds': 10,
                'allow_playback': True,
                'allow_early_start': True,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': prompts_raw,
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        # 1. Classroom player renders sealed codes (MA101, MA202) and does NOT leak prompt bodies before pick
        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'MA101')
        self.assertContains(r_play, 'MA202')
        self.assertNotContains(r_play, 'SECRET_BODY_ALPHA_HIDDEN_UNTIL_CHOSEN')
        self.assertNotContains(r_play, 'SECRET_BODY_BETA_HIDDEN_UNTIL_CHOSEN')

        # Missing code -> 400
        draw_url = reverse('lms:api_speaking_draw', args=[ci.id])
        self.assertEqual(c_stu.post(draw_url, data=json.dumps({}), content_type='application/json').status_code, 400)

        # Pick MA202 -> locked server-side; trying to pick MA101 afterwards still returns MA202!
        r_pick1 = c_stu.post(draw_url, data=json.dumps({'code': 'MA202'}), content_type='application/json')
        self.assertEqual(r_pick1.status_code, 200)
        self.assertEqual(r_pick1.json()['drawn_prompt']['code'], 'MA202')
        self.assertIn('SECRET_BODY_BETA_HIDDEN_UNTIL_CHOSEN', r_pick1.json()['drawn_prompt']['body'])

        r_pick2 = c_stu.post(draw_url, data=json.dumps({'code': 'MA101'}), content_type='application/json')
        self.assertEqual(r_pick2.status_code, 200)
        self.assertEqual(r_pick2.json()['drawn_prompt']['code'], 'MA202')
        self.assertEqual(r_pick2.json()['attempt_id'], r_pick1.json()['attempt_id'])

        # 2. Open Access QR choose_code mode
        c_gv = Client()
        c_gv.force_login(self.teacher)
        self.assertEqual(c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res.id}).status_code, 302)
        share = OpenAccessShare.objects.get(resource=res)

        g = Client()
        g.post(reverse('lms:open_share_checkin', args=[share.access_code]), {'full_name': 'Lê An', 'class_name': '11A3'})
        r_qplay = g.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(r_qplay.status_code, 200)
        self.assertContains(r_qplay, 'MA101')
        self.assertContains(r_qplay, 'MA202')
        self.assertNotContains(r_qplay, 'SECRET_BODY_ALPHA_HIDDEN_UNTIL_CHOSEN')

        q_draw = reverse('lms:open_api_speaking_draw', args=[share.access_code])
        self.assertEqual(g.post(q_draw, data=json.dumps({}), content_type='application/json').status_code, 400)
        r_qp1 = g.post(q_draw, data=json.dumps({'code': 'MA101'}), content_type='application/json')
        self.assertEqual(r_qp1.status_code, 200)
        self.assertEqual(r_qp1.json()['drawn_prompt']['code'], 'MA101')

        # Re-requesting MA202 still returns locked MA101
        r_qp2 = g.post(q_draw, data=json.dumps({'code': 'MA202'}), content_type='application/json')
        self.assertEqual(r_qp2.status_code, 200)
        self.assertEqual(r_qp2.json()['drawn_prompt']['code'], 'MA101')
        self.assertEqual(OpenSubmission.objects.get(share=share).attempt_snapshot['drawn_prompt']['code'], 'MA101')

    def test_speaking_external_upload_mode_classroom_and_qr(self):
        from lms.models import OpenAccessShare, OpenSubmission

        res = Resource.objects.create(title='Speaking External Upload', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'speaking_mode': 'external_upload',
                'prep_seconds': 0,
                'speak_seconds': 120,
                'warn_seconds': 15,
                'allow_playback': True,
                'allow_early_start': True,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': '[EXT01] My Favorite Book\nRecord a 2-minute summary at home.',
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        # 1. Classroom student sees external upload form & submits external .mp3 + outline
        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'Nộp tệp ghi âm Bài Nói (Ghi âm bên ngoài)')
        self.assertContains(r_play, 'EXT01')

        ext_mp3 = SimpleUploadedFile('homework_talk.mp3', b'ID3' + b'\x02' * 256, content_type='audio/mpeg')
        r_ext = c_stu.post(
            reverse('lms:api_speaking_external_submit', args=[ci.id]),
            {'audio_file': ext_mp3, 'prompt_code': 'EXT01', 'outline_text': 'Book: Atomic Habits'},
        )
        self.assertEqual(r_ext.status_code, 302)

        att = Attempt.objects.get(course_item=ci, profile=self.prof_s1)
        self.assertEqual(att.status, 'submitted')
        self.assertEqual(att.answers['upload_source'], 'external_file')
        self.assertEqual(att.answers['outline_text'], 'Book: Atomic Habits')
        self.assertTrue(GradeEntry.objects.filter(course_item=ci, profile=self.prof_s1).exists())

        # 2. Open Access QR external upload mode
        c_gv = Client()
        c_gv.force_login(self.teacher)
        self.assertEqual(c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res.id}).status_code, 302)
        share = OpenAccessShare.objects.get(resource=res)

        g = Client()
        g.post(reverse('lms:open_share_checkin', args=[share.access_code]), {'full_name': 'Phạm Hoa', 'class_name': '11A4'})
        r_qplay = g.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(r_qplay.status_code, 200)
        self.assertContains(r_qplay, 'Nộp tệp ghi âm Bài Nói (Ghi âm bên ngoài)')

        ext_m4a = SimpleUploadedFile('phone_voice.m4a', b'\x00\x00\x00\x20ftypM4A ' + b'\x03' * 256, content_type='audio/mp4')
        r_qext = g.post(
            reverse('lms:open_api_speaking_external_submit', args=[share.access_code]),
            {'audio_file': ext_m4a, 'prompt_code': 'EXT01', 'outline_text': 'Phone recording outline'},
        )
        self.assertEqual(r_qext.status_code, 302)
        sub = OpenSubmission.objects.get(share=share)
        self.assertEqual(sub.status, 'submitted')
        self.assertTrue(sub.needs_manual_grading)
        self.assertEqual(sub.answers['upload_source'], 'external_file')
        self.assertEqual(sub.answers['outline_text'], 'Phone recording outline')

    def test_speaking_quick_rubric_direct_attach_split_grader_and_qr_rubric_modal(self):
        from lms.models import OpenAccessShare, OpenSubmission, Rubric

        # 1. Student blocked from creating quick rubric (403); teacher creates standard 4x4 CT 2018 rubric
        c_stu = Client()
        c_stu.force_login(self.stu1)
        self.assertEqual(c_stu.post(reverse('lms:api_speaking_quick_rubric')).status_code, 403)

        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_qr1 = c_gv.post(reverse('lms:api_speaking_quick_rubric'))
        self.assertEqual(r_qr1.status_code, 200)
        d_qr1 = r_qr1.json()
        self.assertTrue(d_qr1['ok'])
        self.assertTrue(d_qr1['created'])
        rubric = Rubric.objects.get(pk=d_qr1['id'])
        self.assertEqual(rubric.criteria.count(), 4)
        self.assertEqual(rubric.total_max_points(), Decimal('10.00'))

        # Idempotent 2nd call reuses existing rubric
        r_qr2 = c_gv.post(reverse('lms:api_speaking_quick_rubric'))
        self.assertEqual(r_qr2.json()['id'], rubric.id)
        self.assertFalse(r_qr2.json()['created'])

        # 2. Create Speaking Resource with rubric attached directly (NO PeerReviewConfig!)
        res = Resource.objects.create(title='Speaking With Rubric', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'speaking_mode': 'external_upload',
                'rubric': rubric,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': '[R01] Healthy Lifestyle\nDiscuss daily exercise.',
            },
            user=self.teacher,
        )
        self.assertEqual(res.config.get('rubric_id'), rubric.id)
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        # Student submits audio -> Teacher Split-Screen Grader automatically shows the 2D Speaking Rubric + instant audio loader
        ext_mp3 = SimpleUploadedFile('talk.mp3', b'ID3' + b'\x05' * 256, content_type='audio/mpeg')
        c_stu.post(reverse('lms:api_speaking_external_submit', args=[ci.id]), {'audio_file': ext_mp3, 'prompt_code': 'R01'})
        att = Attempt.objects.get(course_item=ci, profile=self.prof_s1)

        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        self.assertContains(r_split, 'Pronunciation &amp; Intonation')
        self.assertContains(r_split, 'csojPrepareAudioPlayback')

        # 3. Direct CourseItem Rubric switch (student blocked 403, teacher allowed 302)
        set_rubric_url = reverse('lms:speaking_set_item_rubric', args=[ci.id])
        self.assertEqual(c_stu.post(set_rubric_url, {'rubric_id': rubric.id}).status_code, 403)
        self.assertEqual(c_gv.post(set_rubric_url, {'rubric_id': rubric.id}).status_code, 302)

        # 4. Open Access QR Gradebook renders Rubric Quick-Grader modal + instant-play audio button
        c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res.id})
        share = OpenAccessShare.objects.get(resource=res)
        g = Client()
        g.post(reverse('lms:open_share_checkin', args=[share.access_code]), {'full_name': 'Ngô Nam', 'class_name': '11A5'})
        g.post(
            reverse('lms:open_api_speaking_external_submit', args=[share.access_code]),
            {'audio_file': SimpleUploadedFile('qr.mp3', b'ID3' + b'\x06' * 256, content_type='audio/mpeg'), 'prompt_code': 'R01'},
        )
        self.assertTrue(OpenSubmission.objects.filter(share=share).exists())

        r_det = c_gv.get(reverse('lms:open_share_detail', args=[share.id]))
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, 'Chấm Rubric')
        self.assertContains(r_det, 'lmsOpenSharePlayAudio')
        self.assertContains(r_det, 'Pronunciation &amp; Intonation')

    def test_library_edit_prepopulates_and_saves_all_ai_json_and_core_resources(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)

        # 1. English Speaking: pre-populates prompts & settings, saves v2, syncs ONLY unattempted items!
        res_spk = Resource.objects.create(title='Spk Edit Test', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        v1_spk = get_handler('english_speaking').on_save(
            res_spk,
            {
                'speaking_mode': 'choose_code',
                'prep_seconds': 40,
                'speak_seconds': 80,
                'warn_seconds': 15,
                'allow_playback': True,
                'allow_early_start': True,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': '[SP01] Original Speaking Prompt\nTalk about original topic.',
            },
            user=self.teacher,
        )
        ci_unattempted = CourseItem.objects.create(module=self.mod, resource=res_spk, pinned_version=v1_spk)
        ci_attempted = CourseItem.objects.create(module=self.mod, resource=res_spk, pinned_version=v1_spk)
        Attempt.objects.create(course_item=ci_attempted, profile=self.prof_s1, resource_version=v1_spk, status='submitted')

        r_get_spk = c_gv.get(reverse('lms:library_edit', args=[res_spk.id]))
        self.assertEqual(r_get_spk.status_code, 200)
        self.assertContains(r_get_spk, 'Original Speaking Prompt')
        self.assertContains(r_get_spk, 'Trình biên tập trực quan Ngân hàng Phiếu đề')
        self.assertContains(r_get_spk, 'id="new-version-box" style="display:block;')

        r_post_spk = c_gv.post(
            reverse('lms:library_edit', args=[res_spk.id]),
            {
                'title': 'Spk Edit Test Updated',
                'description': 'Đã sửa đề',
                'subject': self.subj.id,
                'grade_level': 11,
                'share_scope': 'private',
                'publish_new_version': 'on',
                'sync_unattempted_items': 'on',
                'speaking_mode': 'choose_code',
                'prep_seconds': 50,
                'speak_seconds': 100,
                'warn_seconds': 15,
                'allow_playback': 'on',
                'allow_early_start': 'on',
                'default_max_score': '10.00',
                'prompts_raw': json.dumps({
                    'prompts': [{'code': 'SP01', 'title': 'Edited Speaking Prompt v2', 'body': 'Updated body text.'}]
                }),
            },
        )
        self.assertEqual(r_post_spk.status_code, 302)
        res_spk.refresh_from_db()
        ci_unattempted.refresh_from_db()
        ci_attempted.refresh_from_db()
        self.assertEqual(res_spk.current_version.version_number, 2)
        self.assertEqual(res_spk.current_version.payload['prompts'][0]['title'], 'Edited Speaking Prompt v2')
        self.assertEqual(ci_unattempted.pinned_version_id, res_spk.current_version_id)
        self.assertEqual(ci_attempted.pinned_version_id, v1_spk.id)

        # 2. English Listening: pre-populates parts_json and preserves existing audio on v2 edit!
        res_lst = Resource.objects.create(title='Lst Edit Test', owner=self.prof_gv, subject=self.subj, handler_code='english_listening')
        get_handler('english_listening').on_save(
            res_lst,
            {
                'default_max_score': Decimal('10.00'), 'suggested_minutes': 25,
                'default_max_plays': 2, 'default_allow_seek': False,
                'show_transcript_after': True, 'show_answers_after': True,
                'parts_json': json.dumps({
                    'parts': [{
                        'id': 'p1', 'title': 'Original Listening Part', 'max_plays': 2,
                        'questions': [{'id': 'q1', 'type': 'fill_blank', 'prompt': 'Old Q ___', 'accepted_answers': ['cat'], 'points': 1}],
                    }]
                }),
            },
            uploaded_files={'part_audio_p1': SimpleUploadedFile('track1.mp3', b'ID3' + b'\x09' * 128, content_type='audio/mpeg')},
            user=self.teacher,
        )
        r_get_lst = c_gv.get(reverse('lms:library_edit', args=[res_lst.id]))
        self.assertEqual(r_get_lst.status_code, 200)
        self.assertContains(r_get_lst, 'Original Listening Part')
        self.assertContains(r_get_lst, 'track1.mp3')

        r_post_lst = c_gv.post(
            reverse('lms:library_edit', args=[res_lst.id]),
            {
                'title': 'Lst Edit Test',
                'subject': self.subj.id, 'grade_level': 11, 'share_scope': 'private',
                'publish_new_version': 'on',
                'default_max_score': '10.00', 'suggested_minutes': '30', 'default_max_plays': '2',
                'show_transcript_after': 'on', 'show_answers_after': 'on',
                'parts_json': json.dumps({
                    'parts': [{
                        'id': 'p1', 'title': 'Updated Listening Part v2', 'max_plays': 2,
                        'questions': [{'id': 'q1', 'type': 'fill_blank', 'prompt': 'New Q ___', 'accepted_answers': ['dog'], 'points': 1}],
                    }]
                }),
            },
        )
        self.assertEqual(r_post_lst.status_code, 302)
        res_lst.refresh_from_db()
        self.assertEqual(res_lst.current_version.version_number, 2)
        p1_v2 = res_lst.current_version.payload['parts'][0]
        self.assertEqual(p1_v2['title'], 'Updated Listening Part v2')
        self.assertEqual(p1_v2['audio_filename'], 'track1.mp3')
        self.assertTrue(bool(p1_v2['audio_path']))

        # 3. HTML+JS AI: pre-populates inline html_source & saves edited HTML to immutable v2 without re-uploading!
        res_html = Resource.objects.create(title='HTML Edit Test', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        html_v1_bytes = b'<!doctype html><html><body><h1>ORIGINAL_HTML_V1</h1></body></html>'
        v1_html = get_handler('html_ai').on_save(
            res_html,
            {
                'package_file': SimpleUploadedFile('lesson.html', html_v1_bytes, content_type='text/html'),
                'suggested_minutes': 20, 'default_max_score': Decimal('10.00'),
                'require_fullscreen': True, 'lockdown_anti_inspect': True, 'max_tab_switches': 3,
            },
            user=self.teacher,
        )
        r_get_html = c_gv.get(reverse('lms:library_edit', args=[res_html.id]))
        self.assertEqual(r_get_html.status_code, 200)
        self.assertContains(r_get_html, 'ORIGINAL_HTML_V1')

        r_post_html = c_gv.post(
            reverse('lms:library_edit', args=[res_html.id]),
            {
                'title': 'HTML Edit Test',
                'subject': self.subj.id, 'grade_level': 11, 'share_scope': 'private',
                'publish_new_version': 'on',
                'html_source': '<!doctype html><html><body><h1>UPDATED_HTML_V2</h1></body></html>',
                'suggested_minutes': '25', 'default_max_score': '10.00',
                'require_fullscreen': 'on', 'lockdown_anti_inspect': 'on', 'max_tab_switches': '2',
            },
        )
        self.assertEqual(r_post_html.status_code, 302)
        res_html.refresh_from_db()
        self.assertEqual(res_html.current_version.version_number, 2)
        self.assertNotEqual(res_html.current_version.file_path, v1_html.file_path)
        self.assertIn('UPDATED_HTML_V2', get_handler('html_ai').get_initial_data(res_html)['html_source'])

        # 4. Assignment & Doc/PDF pre-population + doc_pdf config-only edit without re-upload
        res_asg = Resource.objects.create(title='Asg Edit', owner=self.prof_gv, subject=self.subj, handler_code='assignment')
        get_handler('assignment').on_save(res_asg, {'prompt_body': 'EXISTING_ASG_PROMPT_TEXT', 'allow_file_upload': True}, user=self.teacher)
        self.assertContains(c_gv.get(reverse('lms:library_edit', args=[res_asg.id])), 'EXISTING_ASG_PROMPT_TEXT')

        res_doc = Resource.objects.create(title='Doc Edit', owner=self.prof_gv, subject=self.subj, handler_code='doc_pdf')
        get_handler('doc_pdf').on_save(
            res_doc,
            {'document_file': SimpleUploadedFile('slides.pdf', b'%PDF-1.4\n%%EOF\n', content_type='application/pdf'), 'min_reading_minutes': 5, 'min_pages_pct': 75},
            user=self.teacher,
        )
        r_doc_post = c_gv.post(
            reverse('lms:library_edit', args=[res_doc.id]),
            {
                'title': 'Doc Edit', 'subject': self.subj.id, 'grade_level': 11, 'share_scope': 'private',
                'publish_new_version': 'on', 'min_reading_minutes': '8', 'min_pages_pct': '90',
            },
        )
        self.assertEqual(r_doc_post.status_code, 302)
        res_doc.refresh_from_db()
        self.assertEqual(res_doc.current_version.version_number, 2)
        self.assertEqual(res_doc.current_version.original_filename, 'slides.pdf')
        self.assertEqual(res_doc.config['min_reading_minutes'], 8)

    def test_max_attempts_config_and_enforcement_for_speaking_assignment_and_qr(self):
        from lms.models import OpenAccessShare

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Speaking Resource with max_attempts=1 (set on Resource, inherited by CourseItem & QR!)
        res_spk = Resource.objects.create(title='Speaking 1-Try', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res_spk,
            {
                'speaking_mode': 'random_draw',
                'max_attempts': 1,
                'prep_seconds': 30,
                'speak_seconds': 60,
                'warn_seconds': 10,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': '[T01] One Try Topic\nSpeak once only.',
            },
            user=self.teacher,
        )
        ci_spk = CourseItem.objects.create(module=self.mod, resource=res_spk, pinned_version=res_spk.current_version)

        # Course Builder Slide-over Panel MUST expose max_attempts for Speaking (even though supports_timer=False!)
        r_panel_spk = c_gv.get(reverse('lms:item_config_panel', args=[ci_spk.id]))
        self.assertEqual(r_panel_spk.status_code, 200)
        self.assertContains(r_panel_spk, 'name="max_attempts"')

        # Quick QR inherits max_attempts=1 from Resource!
        c_gv.post(reverse('lms:open_share_quick_create'), {'resource_id': res_spk.id})
        share_spk = OpenAccessShare.objects.get(resource=res_spk)
        self.assertEqual(share_spk.max_attempts, 1)

        # Student completes 1 attempt -> 2nd draw blocked (400) & player shows quota exhausted banner
        d1 = c_stu.post(reverse('lms:api_speaking_draw', args=[ci_spk.id])).json()
        att_id = d1['attempt_id']
        c_stu.post(
            reverse('lms:api_speaking_upload', args=[att_id]),
            {'audio': SimpleUploadedFile('a.wav', b'RIFF' + b'\x00' * 128, content_type='audio/wav'), 'duration_sec': '12'},
        )
        c_stu.post(reverse('lms:api_speaking_submit', args=[att_id]))

        self.assertEqual(c_stu.post(reverse('lms:api_speaking_draw', args=[ci_spk.id])).status_code, 400)
        r_after_spk = c_stu.get(reverse('lms:course_item_play', args=[ci_spk.id]))
        self.assertContains(r_after_spk, 'Bạn đã hoàn thành đủ 1 / 1 lượt làm bài thi Nói')

        # 2. Assignment with max_attempts=1: exposed in Slide-over Panel AND enforced server-side & UI!
        res_asg = Resource.objects.create(title='Asg 1-Try', owner=self.prof_gv, subject=self.subj, handler_code='assignment')
        get_handler('assignment').on_save(
            res_asg,
            {'prompt_body': 'Submit once.', 'allow_text_answer': True, 'max_attempts': 1},
            user=self.teacher,
        )
        ci_asg = CourseItem.objects.create(module=self.mod, resource=res_asg, pinned_version=res_asg.current_version)
        self.assertContains(c_gv.get(reverse('lms:item_config_panel', args=[ci_asg.id])), 'name="max_attempts"')

        # 1st submit succeeds; 2nd submit is rejected (Attempt count stays 1!)
        c_stu.post(reverse('lms:assignment_submit', args=[ci_asg.id]), {'text_answer': 'First answer'})
        self.assertEqual(Attempt.objects.filter(course_item=ci_asg, profile=self.prof_s1).count(), 1)
        c_stu.post(reverse('lms:assignment_submit', args=[ci_asg.id]), {'text_answer': 'Second answer blocked'})
        self.assertEqual(Attempt.objects.filter(course_item=ci_asg, profile=self.prof_s1).count(), 1)
        self.assertContains(c_stu.get(reverse('lms:course_item_play', args=[ci_asg.id])), 'lượt nộp bài cho phép')

    def test_score_publish_lock_scoped_per_classroom_and_per_qr_not_root_resource(self):
        from lms.models import OpenAccessShare, OpenSubmission

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)
        c_out = Client()
        c_out.force_login(self.outsider)

        # Shared root Resource used across 2 separate Classrooms & 2 separate QR shares
        res = Resource.objects.create(title='Shared Speaking Exam', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {'speaking_mode': 'external_upload', 'default_max_score': Decimal('10.00'), 'prompts_raw': '[P1] Topic\nSpeak.'},
            user=self.teacher,
        )
        ci_a = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        course_b = Course.objects.create(title='Tiếng Anh 11A2', owner=self.prof_gv, subject=self.subj, grade_level=11)
        cls_b = Classroom.objects.create(name='Tiếng Anh 11A2', course=course_b, created_by=self.prof_gv, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=cls_b, profile=self.prof_gv, role='teacher', status='active')
        mod_b = Module.objects.create(course=course_b, title='Unit 1')
        ci_b = CourseItem.objects.create(module=mod_b, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        # Create graded attempt + GradeEntry in Classroom A
        att = Attempt.objects.create(
            course_item=ci_a, profile=self.prof_s1, resource_version=res.current_version,
            status='graded', score=Decimal('8.75'), max_score=Decimal('10.00'),
            result_detail={'teacher_feedback': 'SECRET_SPEAKING_FEEDBACK_HIDDEN_WHEN_LOCKED'},
            answers={'audio_path': 'speaking/fake.wav', 'duration_sec': 30},
        )
        GradeEntry.objects.create(
            classroom=self.classroom, course_item=ci_a, profile=self.prof_s1,
            source_type='english_speaking', raw_score=Decimal('8.75'), max_score=Decimal('10.00'),
            normalized_score=Decimal('8.75'), status='graded',
        )

        # 1. RBAC: Student & outsider cannot toggle score publishing (403)
        toggle_item_url = reverse('lms:item_toggle_publish_scores', args=[ci_a.id])
        toggle_cls_url = reverse('lms:classroom_toggle_publish_scores', args=[self.classroom.code])
        self.assertEqual(c_stu.post(toggle_item_url).status_code, 403)
        self.assertEqual(c_stu.post(toggle_cls_url, {'action': 'lock_all'}).status_code, 403)
        self.assertEqual(c_out.post(toggle_item_url).status_code, 403)

        # 2. Teacher locks ci_a -> ci_b & root Resource stay untouched; student sees locked badge, NOT 8.75 / feedback!
        self.assertEqual(c_gv.post(toggle_item_url, {'publish': '0'}).status_code, 302)
        ci_a.refresh_from_db()
        ci_b.refresh_from_db()
        res.refresh_from_db()
        self.assertFalse(ci_a.scores_published)
        self.assertTrue(ci_b.scores_published)
        self.assertNotIn('scores_published', res.config or {})

        r_cls_stu = c_stu.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertNotContains(r_cls_stu, '8.75')
        self.assertContains(r_cls_stu, 'Chờ công bố điểm')

        r_play_stu = c_stu.get(reverse('lms:course_item_play', args=[ci_a.id]))
        self.assertNotContains(r_play_stu, '8.75')
        self.assertNotContains(r_play_stu, 'SECRET_SPEAKING_FEEDBACK_HIDDEN_WHEN_LOCKED')
        self.assertContains(r_play_stu, 'Chờ công bố điểm')

        # Teacher STILL sees 8.75 in gradebook & split grader + toggle button
        r_gb = c_gv.get(reverse('lms:classroom_gradebook', args=[self.classroom.code]))
        self.assertContains(r_gb, '8.75')
        self.assertContains(r_gb, 'Đang khóa')
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertContains(r_split, 'Đang khóa điểm')

        # 3. Teacher bulk-publishes Classroom A -> Student immediately sees 8.75 & feedback!
        self.assertEqual(c_gv.post(toggle_cls_url, {'action': 'publish_all'}).status_code, 302)
        ci_a.refresh_from_db()
        self.assertTrue(ci_a.scores_published)
        r_play_after = c_stu.get(reverse('lms:course_item_play', args=[ci_a.id]))
        self.assertContains(r_play_after, '8.75')
        self.assertContains(r_play_after, 'SECRET_SPEAKING_FEEDBACK_HIDDEN_WHEN_LOCKED')

        # 4. Per-QR isolation (2 QR shares from SAME root Resource) + QR controls right inside Grading Queue!
        sh1 = OpenAccessShare.objects.create(resource=res, owner=self.prof_gv, title='QR Lớp 11A1', show_result_after_submit=True)
        sh2 = OpenAccessShare.objects.create(resource=res, owner=self.prof_gv, title='QR Lớp 11A2', show_result_after_submit=True)

        # Guest submits on sh1 and gets graded 9.25
        g = Client()
        g.post(reverse('lms:open_share_checkin', args=[sh1.access_code]), {'full_name': 'Bùi Khang', 'class_name': '11A1'})
        sub1 = OpenSubmission.objects.get(share=sh1)
        sub1.status = 'graded'
        sub1.score = Decimal('9.25')
        sub1.max_score = Decimal('10.00')
        sub1.result_detail = {'summary': 'QR_SECRET_SUMMARY_925'}
        sub1.save()

        # Outsider blocked from toggling sh1 (403); teacher locks sh1 -> sh2 remains published!
        toggle_qr1 = reverse('lms:open_share_toggle_publish_scores', args=[sh1.id])
        self.assertEqual(c_out.post(toggle_qr1).status_code, 403)
        self.assertEqual(c_gv.post(toggle_qr1, {'publish': '0'}).status_code, 302)
        sh1.refresh_from_db()
        sh2.refresh_from_db()
        self.assertFalse(sh1.scores_published)
        self.assertTrue(sh2.scores_published)

        # Receipt hides 9.25 & summary while locked, reveals after teacher publishes sh1!
        rcpt_url = reverse('lms:open_share_receipt', args=[sh1.access_code, sub1.id])
        r_rcpt_locked = g.get(rcpt_url)
        self.assertNotContains(r_rcpt_locked, '9.25')
        self.assertNotContains(r_rcpt_locked, 'QR_SECRET_SUMMARY_925')
        self.assertContains(r_rcpt_locked, 'tạm khóa công bố điểm')

        # Grading Queue shows QR shares & Classroom publish controls right inside Grading workspace!
        r_gq = c_gv.get(reverse('lms:grading_queue'))
        self.assertEqual(r_gq.status_code, 200)
        self.assertContains(r_gq, 'Học liệu mở QR — Chấm bài &amp; Công bố điểm')
        self.assertContains(r_gq, sh1.access_code)
        self.assertContains(r_gq, self.classroom.name)

        self.assertEqual(c_gv.post(toggle_qr1, {'publish': '1'}).status_code, 302)
        r_rcpt_pub = g.get(rcpt_url)
        self.assertContains(r_rcpt_pub, '9.25')
        self.assertContains(r_rcpt_pub, 'QR_SECRET_SUMMARY_925')

    def test_reusable_monaco_ide_widget_and_code_views_integration(self):
        from lms.forms.widgets import LmsMonacoEditorWidget

        # 1. Reusable Django Form widget emits clean declarative data-lms-monaco attributes
        w = LmsMonacoEditorWidget(language='python', height=500, show_lang_picker=True, storage_key='demo_py')
        rendered = w.render('code', 'print("hello")')
        self.assertIn('data-lms-monaco="1"', rendered)
        self.assertIn('data-monaco-lang="python"', rendered)
        self.assertIn('data-monaco-height="500"', rendered)
        self.assertIn('data-monaco-lang-picker="1"', rendered)
        self.assertIn('data-monaco-storage-key="demo_py"', rendered)

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 2. HTML+JS AI Resource edit renders Monaco IDE widget + global lazy loader in base_lms.html
        res_html = Resource.objects.create(title='Monaco HTML Test', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res_html,
            {
                'package_file': SimpleUploadedFile('index.html', b'<html><body>Hi</body></html>', content_type='text/html'),
                'suggested_minutes': 15, 'default_max_score': Decimal('10.00'),
            },
            user=self.teacher,
        )
        r_edit_html = c_gv.get(reverse('lms:library_edit', args=[res_html.id]))
        self.assertEqual(r_edit_html.status_code, 200)
        self.assertContains(r_edit_html, 'lms_monaco.js')
        self.assertContains(r_edit_html, 'LMS_MONACO_VS_URL')
        self.assertContains(r_edit_html, 'data-lms-monaco="1"')
        self.assertContains(r_edit_html, 'data-monaco-lang="html"')

        # 3. Assignment player has 1-click Monaco IDE toggle & Split-Screen Review uses read-only Monaco viewer
        res_asg = Resource.objects.create(title='Monaco Code Asg', owner=self.prof_gv, subject=self.subj, handler_code='assignment')
        get_handler('assignment').on_save(res_asg, {'prompt_body': 'Write Python.', 'allow_text_answer': True, 'allow_file_upload': True}, user=self.teacher)
        ci_asg = CourseItem.objects.create(module=self.mod, resource=res_asg, pinned_version=res_asg.current_version)
        r_asg = c_stu.get(reverse('lms:course_item_play', args=[ci_asg.id]))
        self.assertContains(r_asg, 'lmsToggleAssignmentMonaco')

        py_file = SimpleUploadedFile('sol.py', b'def solve():\n    return 42\n', content_type='text/x-python')
        c_stu.post(reverse('lms:assignment_submit', args=[ci_asg.id]), {'attachment': py_file})
        att = Attempt.objects.filter(course_item=ci_asg, profile=self.prof_s1).first()
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertContains(r_split, 'data-lms-monaco="1"')
        self.assertContains(r_split, 'data-monaco-readonly="1"')
        self.assertContains(r_split, 'data-monaco-lang="sol.py"')

    def test_monaco_ide_code_runner_stdio_fileio_samples_and_playground(self):
        from types import SimpleNamespace
        from lms.services.code_runner import extract_problem_samples

        run_url = reverse('lms:api_ide_run')

        # 1. Anonymous user blocked (redirected to login)
        c_anon = Client()
        r_anon = c_anon.post(run_url, data='{}', content_type='application/json')
        self.assertEqual(r_anon.status_code, 302)

        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 2. Python 3 Standard IO batch run: 1 AC + 1 WA
        py_src = 'a, b = map(int, input().split())\nprint(a + b)\n'
        r_py = c_stu.post(
            run_url,
            data=json.dumps({
                'language': 'python',
                'source': py_src,
                'io_mode': 'stdio',
                'cases': [
                    {'name': 'Sample 1', 'input': '3 4\n', 'expected': '7'},
                    {'name': 'Sample 2', 'input': '10 20\n', 'expected': '999'},
                ],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_py.status_code, 200)
        py_data = r_py.json()
        self.assertTrue(py_data['ok'])
        self.assertTrue(py_data['compiled'])
        self.assertEqual(len(py_data['results']), 2)
        self.assertEqual(py_data['results'][0]['status'], 'AC')
        self.assertEqual(py_data['results'][0]['output'].strip(), '7')
        self.assertEqual(py_data['results'][1]['status'], 'WA')
        self.assertEqual(py_data['results'][1]['output'].strip(), '30')

        # 3. C++ File IO (BAI.INP -> BAI.OUT)
        cpp_file_src = (
            '#include <iostream>\n'
            '#include <cstdio>\n'
            'using namespace std;\n'
            'int main() {\n'
            '    freopen("BAI.INP", "r", stdin);\n'
            '    freopen("BAI.OUT", "w", stdout);\n'
            '    long long a, b;\n'
            '    if (cin >> a >> b) cout << a * b << "\\n";\n'
            '    return 0;\n'
            '}\n'
        )
        r_cpp_file = c_stu.post(
            run_url,
            data=json.dumps({
                'language': 'cpp',
                'source': cpp_file_src,
                'io_mode': 'file',
                'input_file': 'BAI.INP',
                'output_file': 'BAI.OUT',
                'cases': [{'name': 'Sample 1', 'input': '6 7\n', 'expected': '42'}],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_cpp_file.status_code, 200)
        file_data = r_cpp_file.json()
        self.assertTrue(file_data['ok'])
        self.assertTrue(file_data['compiled'])
        self.assertEqual(file_data['io_mode'], 'file')
        self.assertEqual(file_data['results'][0]['status'], 'AC')
        self.assertEqual(file_data['results'][0]['output'].strip(), '42')

        # 4. C++ Compile Error -> compiled=False, status='CE'
        r_ce = c_stu.post(
            run_url,
            data=json.dumps({
                'language': 'cpp',
                'source': 'int main() { undeclared_var = 1; }',
                'cases': [{'name': 'Sample 1', 'input': ''}],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_ce.status_code, 200)
        ce_data = r_ce.json()
        self.assertTrue(ce_data['ok'])
        self.assertFalse(ce_data['compiled'])
        self.assertEqual(ce_data['status'], 'CE')
        self.assertTrue(bool(ce_data['compile_error']))

        # 5. Dangerous code rejected by static safety guard (400)
        r_bad = c_stu.post(
            run_url,
            data=json.dumps({
                'language': 'python',
                'source': 'import subprocess\nsubprocess.run(["id"])',
                'cases': [{'name': 'Sample 1', 'input': ''}],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertFalse(r_bad.json()['ok'])

        # 6. Auto-extract Sample Input/Output & File IO metadata from CSOJ Problem
        fake_problem = SimpleNamespace(
            description=(
                '### Đề bài\nTính tổng.\n\n'
                '### Ví dụ\n'
                '```text\n5 5\n2 4 1 3 5\n```\n'
                '```text\n15\n```\n'
                '```text\n3 1\n1 2 3\n```\n'
                '```text\n6\n```\n'
            ),
            data_files=SimpleNamespace(input_file='SUM.INP', output_file='SUM.OUT'),
        )
        samples, io_info = extract_problem_samples(fake_problem)
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0]['input'], '5 5\n2 4 1 3 5')
        self.assertEqual(samples[0]['expected'], '15')
        self.assertEqual(io_info['io_mode'], 'file')
        self.assertEqual(io_info['input_file'], 'SUM.INP')
        self.assertEqual(io_info['output_file'], 'SUM.OUT')

        # 7. Standalone reusable IDE Playground view renders full screenshot-matched runner dock
        r_pg = c_stu.get(reverse('lms:ide_playground'))
        self.assertEqual(r_pg.status_code, 200)
        self.assertContains(r_pg, 'data-lms-ide-runner="1"')
        self.assertContains(r_pg, 'Chạy thử (F9)')
        self.assertContains(r_pg, 'Chạy tất cả test mẫu')
        self.assertContains(r_pg, 'Standard IO')
        self.assertContains(r_pg, 'File IO')
        self.assertContains(r_pg, 'data-monaco-presets="480,580,720,max"')
        self.assertContains(r_pg, 'data-monaco-starter="1"')

    def test_csoj_native_problem_submit_and_submission_source_use_zero_touch_monaco_ide(self):
        from judge.models import Judge, Language, Problem, ProblemData, ProblemGroup, ProblemType, Submission, SubmissionSource

        lang = Language.objects.create(key='CPP17', name='C++17', ace='c_cpp', extension='cpp', common_name='C++')
        ptype = ProblemType.objects.create(name='Impl', full_name='Implementation')
        pgroup = ProblemGroup.objects.create(name='General', full_name='General')
        prob = Problem.objects.create(
            code='CSOJIDE1',
            name='CSOJ Monaco IDE Test Problem',
            description='### Đề bài\nTính tổng.\n\n### Ví dụ\n```text\n2 3\n```\n```text\n5\n```\n',
            time_limit=1.0,
            memory_limit=65536,
            points=10,
            is_public=True,
            group=pgroup,
        )
        prob.types.add(ptype)
        prob.allowed_languages.add(lang)
        ProblemData.objects.create(
            problem=prob,
            grader='standard',
            grader_args=json.dumps({'io_method': 'file', 'io_input_file': 'ADD.INP', 'io_output_file': 'ADD.OUT'}),
        )
        j = Judge.objects.create(name='judge-ide-1', auth_key='secret', online=True)
        j.runtimes.add(lang)

        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Verify Zero-Touch template resolution & rendering of CSOJ problem/submit-form.html & submit-js.html
        from django.template.loader import get_template, render_to_string
        from django.test import RequestFactory
        from judge.forms import ProblemSubmitForm

        self.assertIn('lms_templates/problem/submit-form.html', get_template('problem/submit-form.html').origin.name)
        self.assertIn('lms_templates/problem/submit-js.html', get_template('problem/submit-js.html').origin.name)
        self.assertIn('lms_templates/submission/source.html', get_template('submission/source.html').origin.name)

        rf = RequestFactory()
        req = rf.get(reverse('problem_submit', args=[prob.code]))
        req.user = self.stu1
        req.profile = self.prof_s1
        req.in_contest = False
        req.misc_config = {}
        req.participation = None
        req.impersonator = None
        req.session = {}

        form = ProblemSubmitForm()
        form.fields['language'].queryset = Language.objects.filter(pk=lang.pk)

        html_form = render_to_string('problem/submit-form.html', {
            'problem': prob,
            'form': form,
            'default_lang': lang,
            'no_judges': False,
            'has_test_data': True,
            'submission_limit': None,
            'submissions_left': None,
        }, request=req)
        self.assertIn('data-lms-ide-runner="1"', html_form)
        self.assertIn('data-lms-monaco="1"', html_form)
        self.assertIn('id="id_source"', html_form)
        self.assertIn('id="id_language"', html_form)
        self.assertIn('Chạy thử (F9)', html_form)
        self.assertIn('Chạy tất cả test mẫu', html_form)
        self.assertIn('ADD.INP', html_form)
        self.assertIn('ADD.OUT', html_form)
        self.assertIn('2 3', html_form)

        html_js = render_to_string('problem/submit-js.html', {'problem': prob}, request=req)
        self.assertIn('lms_monaco.js', html_js)
        self.assertIn('LMS_MONACO_VS_URL', html_js)

        # 2. Native CSOJ /submission/<id>/src uses read-only Monaco viewer
        sub = Submission.objects.create(user=self.prof_s1, problem=prob, language=lang, status='AC', result='AC')
        SubmissionSource.objects.create(submission=sub, source='#include <iostream>\nint main(){return 0;}\n')
        r_src = c_stu.get(reverse('submission_source', args=[sub.id]))
        self.assertEqual(r_src.status_code, 200)
        self.assertContains(r_src, 'data-lms-monaco="1"')
        self.assertContains(r_src, 'data-monaco-readonly="1"')
        self.assertContains(r_src, 'int main(){return 0;}')

    def test_ide_runner_opt_o0_concurrency_cap_celery_offload_and_admin_toggle(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.core.cache import cache
        from lms.models.ide import IdeRunnerSetting, is_ide_runner_allowed_for_request
        from lms.services.code_runner import SLOT_CACHE_PREFIX, run_code_cases
        from lms.tasks import run_ide_code_task

        settings_url = reverse('lms:ide_runner_settings')
        run_url = reverse('lms:api_ide_run')

        # 1. Default settings use -O0, 2.0s cap, max_concurrent=3, celery mode, contest auto-lock
        cfg = IdeRunnerSetting.get_solo()
        self.assertTrue(cfg.enabled)
        self.assertTrue(cfg.disable_in_contest)
        self.assertEqual(cfg.cpp_opt_level, '-O0')
        self.assertEqual(cfg.max_concurrent, 3)
        self.assertEqual(cfg.max_time_limit_sec, 2.0)

        # Verify C++ run reports opt_level='-O0'
        res_cpp = run_code_cases(
            '#include <iostream>\nint main(){ std::cout << 123; }\n',
            'cpp',
            [{'name': 'S1', 'input': '', 'expected': '123'}],
            cpp_opt_level='-O0',
        )
        self.assertTrue(res_cpp['ok'])
        self.assertEqual(res_cpp['opt_level'], '-O0')
        self.assertEqual(res_cpp['results'][0]['status'], 'AC')

        # 2. Global concurrency slot cap blocks cleanly with busy=True when all slots are occupied
        slot0 = f'{SLOT_CACHE_PREFIX}0'
        cache.set(slot0, 1, timeout=30)
        try:
            res_busy = run_code_cases(
                'print(1)', 'python', [{'name': 'S1', 'input': ''}],
                max_concurrent=1, use_slot_cap=True, slot_wait_sec=0.0,
            )
            self.assertFalse(res_busy['ok'])
            self.assertTrue(res_busy.get('busy'))
        finally:
            cache.delete(slot0)

        # 3. Contest auto-lock check (server-side request.in_contest=True)
        allowed_c, reason_c, _ = is_ide_runner_allowed_for_request(SimpleNamespace(in_contest=True))
        self.assertFalse(allowed_c)
        self.assertIn('Contest CSOJ', reason_c)

        # 4. RBAC on /lms/ide/settings/ + Admin 1-click toggle disables Try-Run globally (403 + UI banner)
        c_stu = Client()
        c_stu.force_login(self.stu1)
        c_stu2 = Client()
        c_stu2.force_login(self.outsider)
        self.teacher.is_superuser = True
        self.teacher.save(update_fields=['is_superuser'])
        c_adm = Client()
        c_adm.force_login(self.teacher)

        self.assertEqual(c_stu.get(settings_url).status_code, 403)
        self.assertEqual(c_adm.get(settings_url).status_code, 200)

        r_off = c_adm.post(settings_url, {'action': 'toggle_enabled'})
        self.assertEqual(r_off.status_code, 302)
        self.assertFalse(IdeRunnerSetting.get_cached()['enabled'])

        r_blocked = c_stu.post(
            run_url,
            data=json.dumps({'language': 'python', 'source': 'print(1)', 'cases': [{'name': 'S1', 'input': ''}]}),
            content_type='application/json',
        )
        self.assertEqual(r_blocked.status_code, 403)
        self.assertTrue(r_blocked.json().get('disabled'))
        self.assertContains(c_stu.get(reverse('lms:ide_playground')), 'Chạy thử (F9) đang tạm khóa')

        # Re-enable
        c_adm.post(settings_url, {'action': 'toggle_enabled'})
        self.assertTrue(IdeRunnerSetting.get_cached()['enabled'])

        # 5. Async Celery offload + anti-IDOR polling endpoint
        dispatched = {}
        def fake_delay(job_id, owner_id, run_kwargs):
            dispatched['args'] = (job_id, owner_id, run_kwargs)

        with patch('lms.views.ide.is_celery_worker_online', return_value=True), \
             patch('lms.views.ide.run_ide_code_task.delay', side_effect=fake_delay):
            r_q = c_stu.post(
                run_url,
                data=json.dumps({
                    'language': 'python',
                    'source': 'print(int(input()) * 2)',
                    'cases': [{'name': 'S1', 'input': '21\n', 'expected': '42'}],
                }),
                content_type='application/json',
            )
        self.assertEqual(r_q.status_code, 202)
        qd = r_q.json()
        self.assertTrue(qd['ok'])
        self.assertTrue(qd['queued'])
        poll_url = qd['poll_url']

        # Before Celery worker runs: owner gets done=False, another student gets 403 (anti-IDOR!)
        self.assertEqual(c_stu2.get(poll_url).status_code, 403)
        r_pend = c_stu.get(poll_url)
        self.assertEqual(r_pend.status_code, 200)
        self.assertFalse(r_pend.json()['done'])

        # Execute Celery task -> owner immediately gets done=True with AC result!
        run_ide_code_task.apply(args=list(dispatched['args']))
        r_done = c_stu.get(poll_url)
        self.assertEqual(r_done.status_code, 200)
        dd = r_done.json()
        self.assertTrue(dd['done'])
        self.assertEqual(dd['result']['results'][0]['status'], 'AC')
        self.assertEqual(dd['result']['results'][0]['output'].strip(), '42')

    def test_post_submit_no_back_cache_and_exam_lock_all_resource_types(self):
        from lms.models import OpenAccessShare, OpenSubmission, Question, Quiz, QuizQuestion

        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. HTML+JS AI (Classroom): iframe & asset served ONLY while in_progress; blocked after submit even with unlimited attempts!
        res_html = Resource.objects.create(title='Sec HTML Exam', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res_html,
            {
                'package_file': SimpleUploadedFile('index.html', b'<html><body>SECRET_HTML_EXAM_Q1</body></html>', content_type='text/html'),
                'suggested_minutes': 15, 'default_max_score': Decimal('10.00'), 'max_attempts': 0,
            },
            user=self.teacher,
        )
        ci_html = CourseItem.objects.create(module=self.mod, resource=res_html, pinned_version=res_html.current_version)
        play_html_url = reverse('lms:course_item_play', args=[ci_html.id])
        asset_html_url = reverse('lms:secure_html_ai_asset', args=[ci_html.id, 'index.html'])

        r_h1 = c_stu.get(play_html_url)
        self.assertEqual(r_h1.status_code, 200)
        self.assertIn('no-store', r_h1['Cache-Control'])
        self.assertEqual(r_h1['Pragma'], 'no-cache')
        self.assertContains(r_h1, 'id="lms-sandbox-iframe"')
        self.assertEqual(c_stu.get(asset_html_url).status_code, 200)

        # Submit HTML attempt
        att_h = Attempt.objects.get(course_item=ci_html, profile=self.prof_s1, status='in_progress')
        r_hsub = c_stu.post(
            reverse('lms:api_attempt_submit', args=[att_h.id]),
            data=json.dumps({'attemptToken': att_h.attempt_token, 'score': 9, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_hsub.status_code, 200)

        # Hit Back / reload play URL -> NO iframe rendered & direct asset fetch returns 403!
        r_h_after = c_stu.get(play_html_url)
        self.assertEqual(r_h_after.status_code, 200)
        self.assertIn('no-store', r_h_after['Cache-Control'])
        self.assertNotContains(r_h_after, 'id="lms-sandbox-iframe"')
        self.assertEqual(c_stu.get(asset_html_url).status_code, 403)

        # 2. Quiz (Classroom): hitting Back onto ?start=1 after submit MUST NOT reopen or auto-create Attempt #2!
        q1 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, question_type='mcq',
            stem='SECRET_QUIZ_STEM_NEVER_ON_BACK',
            payload={'choices': [{'key': 'A', 'text': 'Ans A'}, {'key': 'B', 'text': 'Ans B'}], 'correct': 'A'},
        )
        quiz = Quiz.objects.create(title='Sec Quiz', owner=self.prof_gv, subject=self.subj, review_policy='never')
        QuizQuestion.objects.create(quiz=quiz, question=q1, order=1, points=Decimal('10.00'))
        res_q = Resource.objects.create(title='Sec Quiz Res', owner=self.prof_gv, subject=self.subj, handler_code='quiz')
        get_handler('quiz').on_save(res_q, {'quiz': quiz, 'time_limit_minutes': 15, 'max_attempts': 0}, user=self.teacher)
        ci_q = CourseItem.objects.create(module=self.mod, resource=res_q, pinned_version=res_q.current_version)
        play_q_url = reverse('lms:course_item_play', args=[ci_q.id])

        r_q_start = c_stu.get(play_q_url + '?start=1')
        self.assertEqual(r_q_start.status_code, 200)
        self.assertIn('no-store', r_q_start['Cache-Control'])
        self.assertContains(r_q_start, 'SECRET_QUIZ_STEM_NEVER_ON_BACK')
        att_q = Attempt.objects.get(course_item=ci_q, profile=self.prof_s1, status='in_progress')

        # Submit quiz
        r_q_sub = c_stu.post(reverse('lms:quiz_submit', args=[att_q.id]), {f'q_{q1.id}': 'A'})
        self.assertEqual(r_q_sub.status_code, 302)

        # Simulate pressing Browser Back to ?start=1 -> MUST NOT show stem & MUST NOT create Attempt #2!
        r_q_back = c_stu.get(play_q_url + '?start=1')
        self.assertEqual(r_q_back.status_code, 200)
        self.assertIn('no-store', r_q_back['Cache-Control'])
        self.assertNotContains(r_q_back, 'SECRET_QUIZ_STEM_NEVER_ON_BACK')
        self.assertEqual(Attempt.objects.filter(course_item=ci_q, profile=self.prof_s1).count(), 1)

        # 3. English Listening (Classroom + QR): ZERO questions leaked before start/after submit & audio 403!
        res_lst = Resource.objects.create(title='Sec Listening', owner=self.prof_gv, subject=self.subj, handler_code='english_listening')
        parts_json = json.dumps({
            'parts': [{
                'id': 'part1', 'title': 'Part 1', 'max_plays': 2, 'allow_seek': False, 'transcript': 'TR1',
                'questions': [{'id': 'q1', 'number': 1, 'type': 'mcq', 'prompt': 'SECRET_LISTENING_Q1_PROMPT', 'choices': [{'key': 'A', 'text': 'One'}], 'correct': 'A', 'points': 10}],
            }]
        })
        get_handler('english_listening').on_save(
            res_lst,
            {
                'parts_json': parts_json,
                'max_attempts': 1, 'default_max_score': Decimal('10.00'),
            },
            uploaded_files={'part_audio_part1': SimpleUploadedFile('p1.mp3', b'ID3' + b'\x00' * 128, content_type='audio/mpeg')},
            user=self.teacher,
        )
        ci_lst = CourseItem.objects.create(module=self.mod, resource=res_lst, pinned_version=res_lst.current_version)
        play_lst_url = reverse('lms:course_item_play', args=[ci_lst.id])
        au_lst_url = reverse('lms:secure_listening_audio', args=[ci_lst.id, 'part1'])

        # Before starting: NO question prompt in HTML & audio blocked (403)
        r_lst_pre = c_stu.get(play_lst_url)
        self.assertNotContains(r_lst_pre, 'SECRET_LISTENING_Q1_PROMPT')
        self.assertEqual(c_stu.get(au_lst_url).status_code, 403)

        # Start -> audio blocked without lease (403), allowed with play-tick lease (200) -> Submit -> audio blocked again (403) & NO prompt in HTML!
        att_l_id = c_stu.post(reverse('lms:api_listening_start', args=[ci_lst.id])).json()['attempt_id']
        self.assertEqual(c_stu.get(au_lst_url).status_code, 403)
        r_lst_tick = c_stu.post(reverse('lms:api_listening_play_tick', args=[att_l_id]), data=json.dumps({'part_id': 'part1'}), content_type='application/json')
        self.assertEqual(r_lst_tick.status_code, 200)
        au_lst_leased = r_lst_tick.json()['audio_url']
        self.assertEqual(c_stu.get(au_lst_leased).status_code, 200)
        c_stu.post(reverse('lms:api_listening_submit', args=[att_l_id]), data=json.dumps({'responses': {'q1': 'A'}}), content_type='application/json')
        self.assertEqual(c_stu.get(au_lst_leased).status_code, 403)
        self.assertNotContains(c_stu.get(play_lst_url), 'SECRET_LISTENING_Q1_PROMPT')

        # 4. Open Access QR (Listening): play/receipt have no-store, audio requires lease & blocked 403 after submit, Back to /play/ redirects 302!
        sh = OpenAccessShare.objects.create(resource=res_lst, owner=self.prof_gv, title='QR Sec Listening', max_attempts=1)
        g = Client()
        r_ci = g.get(reverse('lms:open_share_checkin', args=[sh.access_code]))
        self.assertIn('no-store', r_ci['Cache-Control'])
        g.post(reverse('lms:open_share_checkin', args=[sh.access_code]), {'full_name': 'Học Sinh A', 'class_name': '11A1'})
        r_op = g.get(reverse('lms:open_share_play', args=[sh.access_code]))
        self.assertEqual(r_op.status_code, 200)
        self.assertIn('no-store', r_op['Cache-Control'])
        self.assertEqual(g.get(reverse('lms:open_listening_audio', args=[sh.access_code, 'part1'])).status_code, 403)
        r_qr_tick = g.post(reverse('lms:open_api_listening_play_tick', args=[sh.access_code]), data=json.dumps({'part_id': 'part1'}), content_type='application/json')
        self.assertEqual(r_qr_tick.status_code, 200)
        qr_au_leased = r_qr_tick.json()['audio_url']
        self.assertEqual(g.get(qr_au_leased).status_code, 200)

        g.post(reverse('lms:open_api_submit', args=[sh.access_code]), data=json.dumps({'responses': {'q1': 'A'}}), content_type='application/json')
        sub = OpenSubmission.objects.get(share=sh)
        # Back to /play/ -> 302 redirect to receipt; audio -> 403; receipt -> no-store + sessionStorage lock!
        self.assertEqual(g.get(reverse('lms:open_share_play', args=[sh.access_code])).status_code, 302)
        self.assertEqual(g.get(qr_au_leased).status_code, 403)
        r_rc = g.get(reverse('lms:open_share_receipt', args=[sh.access_code, sub.id]))
        self.assertEqual(r_rc.status_code, 200)
        self.assertIn('no-store', r_rc['Cache-Control'])
        self.assertContains(r_rc, f'lms_exam_done_open_{sub.id}')

    def test_web_studio_html_external_css_zip_packaging_and_fullscreen_review(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Standalone Web Studio page renders reusable data-lms-web-studio partial
        r_ws = c_stu.get(reverse('lms:web_studio_playground'))
        self.assertEqual(r_ws.status_code, 200)
        self.assertContains(r_ws, 'data-lms-web-studio="1"')

        # 2. Assignment with enable_web_studio=True auto-mounts Web Studio + accepts multi-file HTML+CSS submission
        res_web = Resource.objects.create(title='BT Thiết kế Web CSS ngoài', owner=self.prof_gv, subject=self.subj, handler_code='assignment')
        get_handler('assignment').on_save(
            res_web,
            {'prompt_body': 'Tạo trang web dùng style.css ngoài.', 'allow_text_answer': True, 'enable_web_studio': True},
            user=self.teacher,
        )
        ci_web = CourseItem.objects.create(module=self.mod, resource=res_web, pinned_version=res_web.current_version)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci_web.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'lmsToggleAssignmentWebStudio')
        self.assertContains(r_play, 'name="web_project_json"')

        # Submit index.html + external style.css via web_project_json -> server packages web_project.zip automatically!
        wp_payload = {
            'index.html': '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><h1>WEB_STUDIO_HELLO</h1></body></html>',
            'style.css': 'h1 { color: #2563eb; }',
        }
        r_sub = c_stu.post(
            reverse('lms:assignment_submit', args=[ci_web.id]),
            {'text_answer': wp_payload['index.html'], 'web_project_json': json.dumps(wp_payload)},
        )
        self.assertEqual(r_sub.status_code, 302)
        att = Attempt.objects.filter(course_item=ci_web, profile=self.prof_s1).first()
        self.assertIsNotNone(att)
        self.assertEqual(att.answers.get('original_filename'), 'web_project.zip')
        self.assertEqual(att.answers.get('web_project_files'), ['index.html', 'style.css'])

        # 3. Teacher Split-Screen Review renders the packaged ZIP as live Web + Fullscreen + index.html & style.css tabs!
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        self.assertContains(r_split, 'Toàn màn hình')
        self.assertContains(r_split, 'index.html')
        self.assertContains(r_split, 'style.css')
        self.assertContains(r_split, 'WEB_STUDIO_HELLO')

        # 4. Library HTML+JS AI editor includes live Review & Fullscreen preview panel
        res_html = Resource.objects.create(title='HTML AI Live Review', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res_html,
            {
                'package_file': SimpleUploadedFile('index.html', b'<html><body><h1>LIVE_REVIEW_OK</h1></body></html>', content_type='text/html'),
                'suggested_minutes': 15, 'default_max_score': Decimal('10.00'),
            },
            user=self.teacher,
        )
        r_edit = c_gv.get(reverse('lms:library_edit', args=[res_html.id]))
        self.assertEqual(r_edit.status_code, 200)
        self.assertContains(r_edit, 'lms-lib-html-preview-pane')
        self.assertContains(r_edit, 'lms-lib-html-fs-rv')

    def test_csoj_style_markdown_editor_preview_upload_and_viewer_rendering(self):
        from lms.models import Question, Quiz, QuizQuestion
        from lms.services.markdown_render import render_lms_markdown
        from lms.services.shortcodes import render_lms_shortcodes

        # 1. Unified Markdown + LaTeX renderer: formats Markdown, preserves LaTeX, strips XSS!
        raw = '### Đề **quan trọng**\n\nCho $x_1 < x_2$ và `a + b`.\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n<script>alert("xss")</script>'
        out = str(render_lms_markdown(raw))
        self.assertIn('<h3>', out)
        self.assertIn('<strong>quan trọng</strong>', out)
        self.assertIn('$x_1 &lt; x_2$', out)
        self.assertIn('<code>a + b</code>', out)
        self.assertIn('<table>', out)
        self.assertNotIn('<script>', out)

        # Inline mode strips outer <p>
        out_in = str(render_lms_markdown('**Đáp án** $x^2$', inline=True))
        self.assertNotIn('<p>', out_in)
        self.assertIn('<strong>Đáp án</strong>', out_in)

        # Shortcode renderer also supports Markdown + LaTeX
        sc_html = str(render_lms_shortcodes('**Lưu ý:** dùng $O(n \\log n)$', self.teacher, self.classroom))
        self.assertIn('<strong>Lưu ý:</strong>', sc_html)
        self.assertIn('$O(n \\log n)$', sc_html)

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 2. Preview API & Image Upload API (rejects fake PNG, accepts valid PNG magic bytes)
        r_prev = c_gv.post(
            reverse('lms:api_markdown_preview'),
            data=json.dumps({'text': '**Xin chào** `$100` và $a_1 + b_1$', 'inline': False}),
            content_type='application/json',
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertIn('<strong>Xin chào</strong>', r_prev.json()['html'])

        r_bad_img = c_gv.post(
            reverse('lms:api_markdown_upload_image'),
            {'image': SimpleUploadedFile('evil.png', b'not-a-real-png', content_type='image/png')},
        )
        self.assertEqual(r_bad_img.status_code, 400)

        tiny_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        r_ok_img = c_gv.post(
            reverse('lms:api_markdown_upload_image'),
            {'image': SimpleUploadedFile('diagram.png', tiny_png, content_type='image/png')},
        )
        self.assertEqual(r_ok_img.status_code, 200)
        self.assertTrue(r_ok_img.json()['ok'])
        img_url = r_ok_img.json()['url']
        self.assertTrue(img_url.startswith('/lms/media/md/'), f'Unexpected image URL: {img_url}')

        # Uploaded image is immediately served with HTTP 200 + nosniff (even to guests on Open QR!)
        r_get_img = Client().get(img_url)
        self.assertEqual(r_get_img.status_code, 200)
        self.assertEqual(r_get_img['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(b''.join(r_get_img.streaming_content), tiny_png)

        # Invalid/traversal filename is rejected with 404
        self.assertEqual(Client().get('/lms/media/md/2026/12/not_hex.png').status_code, 404)

        # Legacy `/lms_md_uploads/YYYY/MM/<hex>.jpg` URLs auto-rewrite cleanly in Markdown preview
        from lms.services.markdown_render import render_lms_markdown
        rewritten_html = str(render_lms_markdown('![NTMK](/lms_md_uploads/2026/12/9689b4f00c2e45c5.jpg)'))
        self.assertIn('src="/lms/media/md/2026/12/9689b4f00c2e45c5.jpg"', rewritten_html)

        # 3. Question Form exposes CSOJ Markdown Editor on stem + compact Markdown on MCQ choices & T/F statements
        r_qf = c_gv.get(reverse('lms:question_create'))
        self.assertEqual(r_qf.status_code, 200)
        self.assertContains(r_qf, 'lms_markdown.js')
        self.assertContains(r_qf, 'name="stem" rows="6" data-lms-md="1"')
        self.assertContains(r_qf, 'name="opt_A" rows="2" data-lms-md="compact"')
        self.assertContains(r_qf, 'name="tf_text_a" rows="2" data-lms-md="compact"')

        # 4. Quiz Viewer renders Markdown in stem & choices cleanly
        q = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, question_type='mcq',
            stem='Cho **hàm số** $f(x) = x^2$:\n- Giá trị tại `x = 3`?',
            payload={'choices': [{'key': 'A', 'text': '**9** ($3^2$)'}, {'key': 'B', 'text': '6'}], 'correct': 'A'},
            explanation='Vì $3^2 = **9**$.',
        )
        quiz = Quiz.objects.create(title='MD Quiz', owner=self.prof_gv, subject=self.subj)
        QuizQuestion.objects.create(quiz=quiz, question=q, order=1, points=Decimal('10.00'))
        res_q = Resource.objects.create(title='MD Quiz Res', owner=self.prof_gv, subject=self.subj, handler_code='quiz')
        get_handler('quiz').on_save(res_q, {'quiz': quiz}, user=self.teacher)
        ci_q = CourseItem.objects.create(module=self.mod, resource=res_q, pinned_version=res_q.current_version)

        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci_q.id]) + '?start=1')
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, '<strong>hàm số</strong>')
        self.assertContains(r_play, '<code>x = 3</code>')
        self.assertContains(r_play, '<strong>9</strong>')

    def test_reading_passage_and_cluster_questions_order_shuffle_scoring_qr_and_ai_import(self):
        from lms.models import OpenAccessShare, OpenSubmission, Question, Quiz, QuizQuestion
        from lms.services.ai_question_import import (
            build_ai_question_prompt,
            commit_imported_questions,
            parse_and_validate_ai_json,
        )
        from lms.services.paper_exam import generate_shuffled_exam_variants
        from lms.services.scoring import build_quiz_attempt_snapshot, sanitize_snapshot_for_client

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Create a Reading Passage question via UI POST (shuffle_sub_questions=False -> keep exact order!)
        rp_payload = {
            'passage_title': 'Read the passage and answer questions 1-3',
            'shuffle_sub_questions': False,
            'shuffle_sub_choices': False,
            'sub_questions': [
                {
                    'id': 'sq1', 'question_type': 'mcq', 'points': '1.00',
                    'stem': 'What is the **main idea** of paragraph 1?',
                    'choices': [
                        {'key': 'A', 'text': 'Wind power'},
                        {'key': 'B', 'text': '**Solar energy**'},
                        {'key': 'C', 'text': 'Coal mining'},
                        {'key': 'D', 'text': 'Hydropower'},
                    ],
                    'correct': 'B', 'explanation': 'Paragraph 1 focuses on solar energy.',
                },
                {
                    'id': 'sq2', 'question_type': 'short_answer', 'points': '1.00',
                    'stem': 'Fill in one word for blank **(2)**: clean _______ energy.',
                    'accepted_answers': ['renewable'],
                    'explanation': 'Exact word from passage.',
                },
                {
                    'id': 'sq3', 'question_type': 'true_false', 'points': '2.00',
                    'stem': 'Decide True/False for statements about the passage:',
                    'statements': [
                        {'key': 'a', 'text': 'Solar energy is clean.', 'is_true': True},
                        {'key': 'b', 'text': 'The sun produces very little energy.', 'is_true': False},
                        {'key': 'c', 'text': 'Panels can generate electricity.', 'is_true': True},
                        {'key': 'd', 'text': 'Solar energy is non-renewable.', 'is_true': False},
                    ],
                    'explanation': 'Check facts in passage.',
                },
            ],
        }
        r_create = c_gv.post(reverse('lms:question_create'), {
            'question_type': 'reading_passage',
            'cognitive_level': 'TH',
            'subject': self.subj.id,
            'grade_level': 11,
            'default_points': '4.00',
            'share_scope': 'private',
            'passage_title': rp_payload['passage_title'],
            'stem': '**Solar energy** is one of the cleanest **(2)** energy sources on Earth.',
            'composite_payload_json': json.dumps(rp_payload),
            'tags_text': 'Reading, English',
        })
        self.assertEqual(r_create.status_code, 302)
        q_rp = Question.objects.filter(question_type='reading_passage').latest('id')
        self.assertEqual(len(q_rp.payload['sub_questions']), 3)
        self.assertFalse(q_rp.payload['shuffle_sub_questions'])

        # 2. Create a Cluster question with shuffle_sub_questions=True (6 sub-questions -> order shuffles!)
        q_cl = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, question_type='cluster',
            stem='Cho bảng số liệu dân số giai đoạn 2020–2025 ($N = 100$ triệu).',
            default_points=Decimal('6.00'),
            payload={
                'passage_title': 'Dữ kiện chung cho câu hỏi chùm',
                'shuffle_sub_questions': True,
                'shuffle_sub_choices': True,
                'sub_questions': [
                    {
                        'id': f'cl{i}', 'question_type': 'short_answer', 'points': '1.00',
                        'stem': f'Câu con {i}', 'accepted_answers': [str(i)],
                    }
                    for i in range(1, 7)
                ],
            },
        )

        # 3. Verify snapshot ordering & zero answer leakage
        quiz = Quiz.objects.create(
            title='Reading & Cluster Quiz', owner=self.prof_gv, subject=self.subj,
            shuffle_questions=True, shuffle_choices=True, tf_scoring_mode='equal',
        )
        QuizQuestion.objects.create(quiz=quiz, question=q_rp, order=1, points=Decimal('4.00'))
        QuizQuestion.objects.create(quiz=quiz, question=q_cl, order=2, points=Decimal('6.00'))

        cl_orders = set()
        for _ in range(12):
            snap = build_quiz_attempt_snapshot(quiz)
            q_by_id = {q['question_id']: q for q in snap['questions']}
            # Reading passage MUST strictly preserve [sq1, sq2, sq3] order every single time!
            self.assertEqual(
                [sq['id'] for sq in q_by_id[q_rp.id]['sub_questions']],
                ['sq1', 'sq2', 'sq3'],
            )
            cl_orders.add(tuple(sq['id'] for sq in q_by_id[q_cl.id]['sub_questions']))

            # Sanitized client snapshot MUST NOT leak any answer key or explanation
            client_snap = sanitize_snapshot_for_client(snap)
            raw_client = json.dumps(client_snap)
            self.assertNotIn('"correct"', raw_client)
            self.assertNotIn('"is_true"', raw_client)
            self.assertNotIn('"accepted_answers"', raw_client)
            self.assertNotIn('Paragraph 1 focuses', raw_client)
        self.assertGreater(len(cl_orders), 1, 'Cluster with shuffle_sub_questions=True should shuffle sub-questions')

        # 4. Classroom Quiz player render + POST submit + proportional grading + review breakdown
        quiz_rp = Quiz.objects.create(
            title='English Reading Only', owner=self.prof_gv, subject=self.subj,
            shuffle_questions=False, shuffle_choices=False, tf_scoring_mode='equal',
            review_policy='after_submit',
        )
        QuizQuestion.objects.create(quiz=quiz_rp, question=q_rp, order=1, points=Decimal('8.00'))  # 2x scale!
        res_q = Resource.objects.create(title='Reading Quiz Res', owner=self.prof_gv, subject=self.subj, handler_code='quiz')
        get_handler('quiz').on_save(res_q, {'quiz': quiz_rp}, user=self.teacher)
        ci_q = CourseItem.objects.create(module=self.mod, resource=res_q, pinned_version=res_q.current_version, max_score=Decimal('8.00'))

        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci_q.id]) + '?start=1')
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'Read the passage and answer questions 1-3')
        self.assertContains(r_play, '<strong>Solar energy</strong>')
        self.assertContains(r_play, f'name="q_{q_rp.id}_sub_sq1"')
        self.assertContains(r_play, f'name="q_{q_rp.id}_sub_sq2"')
        self.assertContains(r_play, f'name="q_{q_rp.id}_sub_sq3_a"')

        att = Attempt.objects.filter(course_item=ci_q, profile=self.prof_s1).latest('id')
        # Answer sq1=B (1/1), sq2="Renewable" (1/1), sq3: a=T(ok), b=F(ok), c=F(wrong), d=T(wrong) -> 2/4 = 1.0/2.0
        # Raw = 3.0 / 4.0 -> scaled to QuizQuestion.points=8.00 -> 6.00 / 8.00!
        r_sub = c_stu.post(reverse('lms:quiz_submit', args=[att.id]), {
            f'q_{q_rp.id}_sub_sq1': 'B',
            f'q_{q_rp.id}_sub_sq2': '  Renewable  ',
            f'q_{q_rp.id}_sub_sq3_a': 'true',
            f'q_{q_rp.id}_sub_sq3_b': 'false',
            f'q_{q_rp.id}_sub_sq3_c': 'false',
            f'q_{q_rp.id}_sub_sq3_d': 'true',
        })
        self.assertEqual(r_sub.status_code, 302)
        att.refresh_from_db()
        self.assertEqual(att.score, Decimal('6.00'))
        self.assertEqual(att.max_score, Decimal('8.00'))
        r_rev = c_stu.get(reverse('lms:course_item_play', args=[ci_q.id]) + f'?review={att.id}')
        self.assertContains(r_rev, 'Câu 1.1')
        self.assertContains(r_rev, 'Đúng 2/3 câu con')

        # 5. Open Access QR Quiz submit with reading_passage
        share = OpenAccessShare.objects.create(
            resource=res_q, owner=self.prof_gv, title='QR Reading',
            max_score=Decimal('10.00'), max_attempts=2, show_result_after_submit=True,
        )
        c_guest = Client()
        c_guest.post(reverse('lms:open_share_checkin', args=[share.access_code]), {
            'full_name': 'Nguyen Thi Reading', 'class_name': '11A1',
        })
        r_qplay = c_guest.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(r_qplay.status_code, 200)
        self.assertContains(r_qplay, 'Read the passage and answer questions 1-3')
        r_qsub = c_guest.post(reverse('lms:open_api_submit', args=[share.access_code]), {
            f'q_{q_rp.id}_sub_sq1': 'B',
            f'q_{q_rp.id}_sub_sq2': 'renewable',
            f'q_{q_rp.id}_sub_sq3_a': 'true',
            f'q_{q_rp.id}_sub_sq3_b': 'false',
            f'q_{q_rp.id}_sub_sq3_c': 'true',
            f'q_{q_rp.id}_sub_sq3_d': 'false',
        })
        self.assertEqual(r_qsub.status_code, 302)
        osub = OpenSubmission.objects.filter(share=share).latest('id')
        self.assertEqual(osub.score, Decimal('10.00'))

        # 6. AI Prompt -> JSON Import + Paper Exam support for reading_passage & cluster
        prompt_txt = build_ai_question_prompt(mode='convert', subject=self.subj, grade_level=11)
        self.assertIn('reading_passage', prompt_txt)
        self.assertIn('shuffle_sub_questions', prompt_txt)

        ai_json = json.dumps({
            'schema_version': 'csoj_qbank_v1',
            'questions': [
                {
                    'question_type': 'reading_passage',
                    'cognitive_level': 'TH',
                    'passage_title': 'AI Reading Test',
                    'shuffle_sub_questions': False,
                    'stem': 'AI generated English passage about **climate change**.',
                    'sub_questions': [
                        {
                            'id': 's1', 'question_type': 'mcq', 'points': 0.5,
                            'stem': 'What is discussed?',
                            'choices': [
                                {'key': 'A', 'text': 'Climate change'},
                                {'key': 'B', 'text': 'Cooking'},
                                {'key': 'C', 'text': 'Sports'},
                                {'key': 'D', 'text': 'Music'},
                            ],
                            'correct': 'A',
                        },
                        {
                            'id': 's2', 'question_type': 'short_answer', 'points': 0.5,
                            'stem': 'Key topic?', 'accepted_answers': ['climate change'],
                        },
                    ],
                },
                {
                    'question_type': 'cluster',
                    'cognitive_level': 'VD',
                    'shuffle_sub_questions': True,
                    'stem': 'Cho dữ kiện vật lý: $v_0 = 10\\text{ m/s}, g = 10\\text{ m/s}^2$.',
                    'sub_questions': [
                        {'id': 'c1', 'question_type': 'short_answer', 'points': 0.5, 'stem': 'Thời gian lên đỉnh?', 'accepted_answers': ['1']},
                        {'id': 'c2', 'question_type': 'short_answer', 'points': 0.5, 'stem': 'Độ cao cực đại?', 'accepted_answers': ['5']},
                    ],
                },
            ],
        })
        parsed = parse_and_validate_ai_json(ai_json, default_subject=self.subj, default_grade=11)
        self.assertEqual(parsed['errors'], [])
        self.assertEqual(len(parsed['valid']), 2)
        res_imp = commit_imported_questions(parsed['valid'], owner=self.prof_gv, subject=self.subj, default_grade=11)
        self.assertEqual(len(res_imp['questions']), 2)
        self.assertEqual(res_imp['questions'][0].question_type, 'reading_passage')
        self.assertEqual(res_imp['questions'][1].question_type, 'cluster')

        variants = generate_shuffled_exam_variants(quiz, num_variants=2)
        self.assertEqual(len(variants), 2)
        sec_types = [s['type'] for s in variants[0]['sections']]
        self.assertIn('reading_passage', sec_types)
        self.assertIn('cluster', sec_types)

    def test_web_project_assets_anti_idor_quota_hide_templates_zip_showcase_and_rubric(self):
        import zipfile
        from lms.models import Rubric, RubricCriterion, WebProjectAsset
        from lms.services.ai_prompts import render_ai_prompt
        from lms.services.storage import safe_resolve_private_path

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)
        stu2 = User.objects.create_user(username='en_stu2_wp', password='pw')
        prof_s2 = Profile.objects.create(user=stu2)
        ClassEnrollment.objects.create(classroom=self.classroom, profile=prof_s2, role='student', status='active')
        c_s2 = Client()
        c_s2.force_login(stu2)
        c_out = Client()
        c_out.force_login(self.outsider)

        tiny_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
        tiny_mp3 = b'ID3\x03\x00\x00\x00\x00\x00\x00' + b'\x00' * 64

        rubric = Rubric.objects.create(title='Rubric Web 12', owner=self.prof_gv, subject=self.subj)
        RubricCriterion.objects.create(rubric=rubric, title='Cấu trúc HTML5', max_points=Decimal('5.00'), order=1)
        RubricCriterion.objects.create(rubric=rubric, title='Trình bày CSS', max_points=Decimal('5.00'), order=2)

        # 1. Create Web Project Resource with reference mockup, shared starter media & Rubric
        res = Resource.objects.create(title='Web CLB Tin học', owner=self.prof_gv, subject=self.subj, handler_code='web_project')
        from django.utils.datastructures import MultiValueDict
        files_mv = MultiValueDict({
            'reference_images': [SimpleUploadedFile('mockup.png', tiny_png, content_type='image/png')],
            'shared_assets': [
                SimpleUploadedFile('bg.png', tiny_png, content_type='image/png'),
                SimpleUploadedFile('theme.mp3', tiny_mp3, content_type='audio/mpeg'),
            ],
        })
        get_handler('web_project').on_save(
            res,
            {
                'prompt_body': 'Thiết kế **trang CLB Tin học** dùng `shared/bg.png` và `shared/theme.mp3`.',
                'rubric': rubric,
                'allow_js': True,
                'allow_student_assets': True,
                'allow_audio_assets': True,
                'max_asset_mb': 1,
                'max_total_asset_mb': 1,
                'enable_class_showcase': False,
                'showcase_allow_code': False,
                'max_attempts': 0,
                'starter_html': '',
                'starter_css': '',
            },
            uploaded_files=files_mv,
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        ref_asset = WebProjectAsset.objects.get(resource=res, scope='teacher_reference')
        shared_png = WebProjectAsset.objects.get(resource=res, scope='teacher_shared', asset_kind='image')

        # 2. Student 1 opens player -> sees mockup, Rubric, hideTemplates: true; outsider blocked from shared asset
        r_play = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'hideTemplates: true')
        self.assertContains(r_play, 'Rubric Web 12')
        self.assertContains(r_play, 'mockup.png')
        self.assertEqual(c_s1.get(reverse('lms:web_project_asset', args=[ref_asset.id])).status_code, 200)
        self.assertEqual(c_s1.get(reverse('lms:web_project_asset', args=[shared_png.id])).status_code, 200)
        self.assertEqual(c_out.get(reverse('lms:web_project_asset', args=[shared_png.id])).status_code, 403)

        # 3. Student 1 uploads valid PNG -> OK; fake PNG -> 400; oversized >1MB -> 400
        up_url = reverse('lms:api_web_project_upload_asset', args=[ci.id])
        r_ok = c_s1.post(up_url, {'file': SimpleUploadedFile('hero.png', tiny_png, content_type='image/png')})
        self.assertEqual(r_ok.status_code, 200)
        s1_asset_id = r_ok.json()['asset']['id']
        self.assertEqual(r_ok.json()['asset']['virtual_path'], 'uploads/hero.png')

        r_fake = c_s1.post(up_url, {'file': SimpleUploadedFile('evil.png', b'<?php echo 1; ?>', content_type='image/png')})
        self.assertEqual(r_fake.status_code, 400)

        r_big = c_s1.post(up_url, {'file': SimpleUploadedFile('huge.png', tiny_png + b'\x00' * (1024 * 1024 + 100), content_type='image/png')})
        self.assertEqual(r_big.status_code, 400)

        # 4. STRICT ANTI-IDOR: Student 2 & Outsider CANNOT access or delete Student 1's private asset!
        s1_asset_url = reverse('lms:web_project_asset', args=[s1_asset_id])
        s1_signed_url = r_ok.json()['asset']['url']
        s1_del_url = reverse('lms:api_web_project_delete_asset', args=[s1_asset_id])
        self.assertEqual(c_s1.get(s1_asset_url).status_code, 200)
        self.assertEqual(c_gv.get(s1_asset_url).status_code, 200)
        self.assertEqual(c_s2.get(s1_asset_url).status_code, 403)
        self.assertEqual(c_out.get(s1_asset_url).status_code, 403)
        self.assertEqual(c_s2.post(s1_del_url).status_code, 403)
        # Sandboxed srcdoc iframe (no cookies) CAN load with valid signed ?tok=, NEVER without or with forged token!
        c_anon = Client()
        self.assertEqual(c_anon.get(s1_signed_url).status_code, 200)
        self.assertEqual(c_anon.get(s1_asset_url).status_code, 403)
        self.assertEqual(c_anon.get(f'{s1_asset_url}?tok=forged:token').status_code, 403)

        # 5. Student 1 submits project -> ZIP bundles HTML + CSS + shared/* + uploads/*
        r_sub = c_s1.post(reverse('lms:web_project_submit', args=[ci.id]), {
            'web_project_json': json.dumps({
                'index.html': '<!DOCTYPE html><html><head><link rel="stylesheet" href="style.css"></head><body><img src="uploads/hero.png"><audio src="shared/theme.mp3"></audio></body></html>',
                'style.css': 'body { background: url("shared/bg.png"); }',
            }),
            'student_note': 'Sản phẩm CLB Tin học',
        })
        self.assertEqual(r_sub.status_code, 302)
        att = Attempt.objects.filter(course_item=ci, profile=self.prof_s1).latest('id')
        zip_abs = safe_resolve_private_path(att.answers['file_path'])
        with zipfile.ZipFile(zip_abs, 'r') as zf:
            names = set(zf.namelist())
        self.assertIn('index.html', names)
        self.assertIn('style.css', names)
        self.assertIn('shared/bg.png', names)
        self.assertIn('shared/theme.mp3', names)
        self.assertIn('uploads/hero.png', names)

        # 6. Class Showcase: blocked when disabled -> enabled by teacher -> Student 2 sees live web, NOT source code!
        showcase_url = reverse('lms:web_project_showcase', args=[ci.id])
        self.assertEqual(c_s2.get(showcase_url).status_code, 403)
        self.assertEqual(c_s2.post(reverse('lms:web_project_toggle_showcase', args=[ci.id])).status_code, 403)

        self.assertEqual(c_gv.post(reverse('lms:web_project_toggle_showcase', args=[ci.id]), {'action': 'toggle_showcase'}).status_code, 302)
        r_sc = c_s2.get(showcase_url)
        self.assertEqual(r_sc.status_code, 200)
        self.assertContains(r_sc, 'Sản phẩm CLB Tin học')
        # showcase_allow_code=False -> Student 2 cannot open code review page directly!
        self.assertEqual(c_s2.get(reverse('lms:attempt_review', args=[att.id])).status_code, 403)
        # Outsider from outside classroom STILL blocked (403)!
        self.assertEqual(c_out.get(showcase_url).status_code, 403)

        # 7. AI Prompt for Web Project renders cleanly
        p_txt = render_ai_prompt('web_project_create', {'subject': 'Tin học', 'grade': 'Khối 12', 'title': 'CLB Tin học', 'tech_scope': 'HTML+CSS', 'media_note': 'Ảnh + Audio', 'desc_line': '', 'extra_note_line': ''})
        self.assertIn('Rubric', p_txt)
        self.assertIn('shared/', p_txt)

        # 8. Optional Teacher Starter Code: blank by default -> upload .zip starter -> student immediately sees starter code!
        self.assertContains(r_play, '<script type="application/json" id="lms-wp-init-files">null</script>')
        import io as _io
        zbuf = _io.BytesIO()
        with zipfile.ZipFile(zbuf, 'w') as zf:
            zf.writestr('index.html', '<h1>TEACHER_STARTER_HTML</h1>')
            zf.writestr('style.css', 'h1 { color: crimson; }')
            zf.writestr('script.js', 'console.log("STARTER_JS_OK");')
        res_st = Resource.objects.create(title='Web With Starter', owner=self.prof_gv, subject=self.subj, handler_code='web_project')
        get_handler('web_project').on_save(
            res_st,
            {
                'prompt_body': 'Sửa tiếp từ code khung GV.',
                'allow_js': True,
                'enable_starter_code': True,
                'starter_package': SimpleUploadedFile('starter.zip', zbuf.getvalue(), content_type='application/zip'),
            },
            user=self.teacher,
        )
        ci_st = CourseItem.objects.create(module=self.mod, resource=res_st, pinned_version=res_st.current_version)
        r_st_play = c_s1.get(reverse('lms:course_item_play', args=[ci_st.id]))
        self.assertEqual(r_st_play.status_code, 200)
        self.assertContains(r_st_play, 'TEACHER_STARTER_HTML')
        self.assertContains(r_st_play, 'color: crimson')
        self.assertContains(r_st_play, 'STARTER_JS_OK')

    def test_interactive_lesson_markdown_html_linked_resource_and_attendance_only_no_grade(self):
        from lms.models import ReadingLog
        from lms.services.ai_prompts import render_ai_prompt
        from lms.services.export_excel import build_gradebook_matrix

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)

        # Existing HTML demo in Library to integrate/link into the new lesson
        existing_demo = Resource.objects.create(title='Demo QuickSort cũ', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        get_handler('html_ai').on_save(
            existing_demo,
            {'package_file': SimpleUploadedFile('qs.html', b'<html><body><h1>QUICKSORT_LINKED_DEMO</h1></body></html>', content_type='text/html')},
            user=self.teacher,
        )

        # Create Interactive Lesson combining Markdown + HTML Slide + Linked existing resource (attendance-only!)
        res_lesson = Resource.objects.create(title='Bài giảng Sắp xếp', owner=self.prof_gv, subject=self.subj, handler_code='interactive_lesson')
        get_handler('interactive_lesson').on_save(
            res_lesson,
            {
                'lesson_mode': 'hybrid',
                'min_study_minutes': 1,
                'iframe_height': 580,
                'markdown_body': '## Thuật toán **QuickSort**\n\nĐộ phức tạp trung bình $O(n \\log n)$.',
                'html_source': '<!DOCTYPE html><html><body><h1>SLIDE_DEMO_HTML_OK</h1></body></html>',
                'linked_resource': existing_demo,
            },
            user=self.teacher,
        )

        # Adding via Course Builder auto-sets practice / weight=0 / max_score=0 (non-graded!)
        r_add = c_gv.post(reverse('lms:item_add_from_library', args=[self.course.id]), {
            'resource_id': res_lesson.id,
            'module_id': self.mod.id,
        })
        self.assertEqual(r_add.status_code, 302)
        ci = CourseItem.objects.get(module=self.mod, resource=res_lesson)
        self.assertEqual(ci.grade_category, 'practice')
        self.assertEqual(ci.weight, Decimal('0.00'))
        self.assertEqual(ci.max_score, Decimal('0.00'))

        # Student views player -> sees Markdown, Slide iframe URL, linked resource, and attendance badge
        r_play = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, '<strong>QuickSort</strong>')
        self.assertContains(r_play, 'Demo QuickSort cũ')
        self.assertContains(r_play, 'Không chấm điểm')

        # Student can freely fetch HTML slide asset & linked demo asset with sandbox CSP (no exam lockout!)
        r_asset = c_s1.get(reverse('lms:lesson_item_asset', args=[ci.id, 'index.html']))
        self.assertEqual(r_asset.status_code, 200)
        self.assertIn('sandbox allow-scripts', r_asset['Content-Security-Policy'])
        self.assertIn(b'SLIDE_DEMO_HTML_OK', b''.join(r_asset.streaming_content))

        r_linked = c_s1.get(reverse('lms:lesson_linked_asset', args=[ci.id, 'index.html']))
        self.assertEqual(r_linked.status_code, 200)
        self.assertIn(b'QUICKSORT_LINKED_DEMO', b''.join(r_linked.streaming_content))

        # Active reading heartbeat records online time & attendance ONLY (raw_score & normalized_score MUST stay None!)
        r_ping = c_s1.post(
            reverse('lms:api_reading_ping'),
            data=json.dumps({'course_item_id': ci.id, 'current_page': 1, 'total_pages': 1}),
            content_type='application/json',
        )
        self.assertEqual(r_ping.status_code, 200)
        self.assertTrue(r_ping.json()['ok'])

        ge = GradeEntry.objects.get(course_item=ci, profile=self.prof_s1)
        self.assertIsNone(ge.raw_score)
        self.assertIsNone(ge.normalized_score)
        self.assertEqual(ge.max_score, Decimal('0.00'))
        self.assertTrue(ge.detail.get('attendance_only'))
        self.assertFalse(ge.detail.get('completed'))  # 15s < 60s (1 minute threshold)

        # Simulate reaching 70s active study time -> marks "Đã học" (completed=True), STILL zero numeric grade!
        rl = ReadingLog.objects.get(course_item=ci, profile=self.prof_s1)
        rl.active_seconds = 70
        rl.save(update_fields=['active_seconds'])
        from lms.services.grading import sync_reading_to_grade_entry
        ge = sync_reading_to_grade_entry(ci, self.prof_s1, rl)
        self.assertTrue(ge.detail.get('completed'))
        self.assertIsNone(ge.normalized_score)

        # Gradebook matrix excludes interactive_lesson from GPA and displays attendance status!
        matrix = build_gradebook_matrix(self.classroom)
        s1_row = [row for row in matrix['rows'] if row['profile'].id == self.prof_s1.id][0]
        lesson_cell = [c for c in s1_row['cells'] if c['item'].id == ci.id][0]
        self.assertTrue(lesson_cell['is_attendance_only'])
        self.assertTrue(lesson_cell['attendance_completed'])
        self.assertIsNone(lesson_cell['score'])
        self.assertIsNone(s1_row['weighted_avg'])

        # Teacher player view displays Attendance summary table
        r_gv = c_gv.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_gv.status_code, 200)
        self.assertContains(r_gv, 'Thống kê Chuyên cần học bài')
        self.assertContains(r_gv, 'Đã học')

        # AI Prompt for Interactive Lesson renders cleanly
        p_txt = render_ai_prompt('interactive_lesson_create', {'subject': 'Tin học', 'grade': 'Khối 11', 'title': 'QuickSort', 'output_style': 'Demo thuật toán', 'desc_line': '', 'extra_note_line': ''})
        self.assertIn('CSOJ_LESSON_PING', p_txt)
        self.assertIn('KHÔNG chấm điểm', p_txt)

    def test_classroom_and_item_quick_access_qr_projector_login_redirect_and_rbac(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)
        c_out = Client()
        c_out.force_login(self.outsider)
        c_anon = Client()

        res = Resource.objects.create(title='Bài tập QR Lớp', owner=self.prof_gv, subject=self.subj, handler_code='assignment')
        get_handler('assignment').on_save(res, {'prompt_body': 'Làm bài qua QR lớp.'}, user=self.teacher)
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version)

        # 1. Teacher classroom page shows QR button on item & QR Vào lớp on header; Student does NOT see teacher QR buttons
        r_cls_gv = c_gv.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertEqual(r_cls_gv.status_code, 200)
        self.assertContains(r_cls_gv, f'lmsOpenItemQrModal({ci.id})')
        self.assertContains(r_cls_gv, 'QR Vào lớp')

        r_cls_s1 = c_s1.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertNotContains(r_cls_s1, 'lmsOpenItemQrModal')

        # 2. Teacher opens QR JSON, Projector, PNG & Live Stats -> 200 OK; Student & Outsider -> 403 Forbidden
        qr_json_url = reverse('lms:course_item_qr_json', args=[ci.id])
        qr_proj_url = reverse('lms:course_item_qr_projector', args=[ci.id])
        qr_png_url = reverse('lms:course_item_qr_png', args=[ci.id])
        qr_live_url = reverse('lms:course_item_qr_live_stats', args=[ci.id])
        cls_proj_url = reverse('lms:classroom_qr_projector', args=[self.classroom.code])
        cls_png_url = reverse('lms:classroom_qr_png', args=[self.classroom.code])

        r_json = c_gv.get(qr_json_url)
        self.assertEqual(r_json.status_code, 200)
        self.assertTrue(r_json.json()['ok'])
        self.assertIn('<svg', r_json.json()['svg'])
        self.assertIn(f'/lms/q/{ci.id}/', r_json.json()['short_url'])

        r_proj = c_gv.get(qr_proj_url)
        self.assertEqual(r_proj.status_code, 200)
        self.assertContains(r_proj, 'Bài tập QR Lớp')
        self.assertContains(r_proj, '<svg')

        r_png = c_gv.get(qr_png_url)
        self.assertEqual(r_png.status_code, 200)
        self.assertEqual(r_png['Content-Type'], 'image/png')
        self.assertTrue(r_png.content.startswith(b'\x89PNG'))

        self.assertEqual(c_gv.get(qr_live_url).status_code, 200)
        self.assertEqual(c_gv.get(cls_proj_url).status_code, 200)
        self.assertEqual(c_gv.get(cls_png_url).status_code, 200)

        for forbidden_client in (c_s1, c_out):
            self.assertEqual(forbidden_client.get(qr_json_url).status_code, 403)
            self.assertEqual(forbidden_client.get(qr_proj_url).status_code, 403)
            self.assertEqual(forbidden_client.get(qr_png_url).status_code, 403)
            self.assertEqual(forbidden_client.get(qr_live_url).status_code, 403)
            self.assertEqual(forbidden_client.get(cls_proj_url).status_code, 403)
            self.assertEqual(forbidden_client.get(cls_png_url).status_code, 403)

        # 3. Scanning /lms/q/<item_id>/:
        #    - Unauthenticated -> redirects to login preserving ?next=/lms/q/<item_id>/
        #    - Enrolled student -> redirects directly to /lms/items/<item_id>/play/
        #    - Outsider (not in classroom) -> redirected to dashboard with warning (never sees item!)
        enter_url = reverse('lms:course_item_quick_enter', args=[ci.id])
        r_anon = c_anon.get(enter_url)
        self.assertEqual(r_anon.status_code, 302)
        self.assertIn(f'next={enter_url}', r_anon['Location'])

        r_s1_enter = c_s1.get(enter_url)
        self.assertEqual(r_s1_enter.status_code, 302)
        self.assertEqual(r_s1_enter['Location'], reverse('lms:course_item_play', args=[ci.id]))

        r_out_enter = c_out.get(enter_url)
        self.assertEqual(r_out_enter.status_code, 302)
        self.assertEqual(r_out_enter['Location'], reverse('lms:dashboard'))

        # 4. Scanning /lms/join/<join_code>/ -> outsider joins classroom & lands on classroom_detail
        r_join = c_out.get(reverse('lms:classroom_quick_join', args=[self.classroom.join_code]))
        self.assertEqual(r_join.status_code, 302)
        self.assertEqual(r_join['Location'], reverse('lms:classroom_detail', args=[self.classroom.code]))

    def test_html_ai_delete_attempt_and_clear_violations_unlock_for_retry(self):
        from lms.models import AntiCheatLog

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)
        c_out = Client()
        c_out.force_login(self.outsider)

        res = Resource.objects.create(title='HTML AI 1-Try Lock Test', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res,
            {
                'package_file': SimpleUploadedFile('index.html', b'<html><body><h1>HTML_AI_RETRY_OK</h1></body></html>', content_type='text/html'),
                'suggested_minutes': 15,
                'default_max_score': Decimal('10.00'),
                'max_tab_switches': 2,
                'max_attempts': 1,
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'))

        # 1. Student starts 1 allowed attempt, then triggers 2 anti-cheat violations -> auto-locked!
        r_start = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_start.status_code, 200)
        att = Attempt.objects.get(course_item=ci, profile=self.prof_s1)
        old_token = att.attempt_token

        ac_url = reverse('lms:api_anti_cheat')
        c_s1.post(ac_url, data=json.dumps({'course_item_id': ci.id, 'attempt_id': att.id, 'event_type': 'tab_switch', 'detail': 'Glitch 1'}), content_type='application/json')
        r_ac2 = c_s1.post(ac_url, data=json.dumps({'course_item_id': ci.id, 'attempt_id': att.id, 'event_type': 'exit_fullscreen', 'detail': 'Glitch 2'}), content_type='application/json')
        self.assertTrue(r_ac2.json()['locked'])
        att.refresh_from_db()
        self.assertEqual(att.status, 'locked')
        self.assertTrue(att.cheat_flag)
        self.assertGreaterEqual(AntiCheatLog.objects.filter(attempt=att).count(), 2)

        # Student is now blocked from entering HTML AI iframe!
        r_blocked = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertContains(r_blocked, 'đã bị khóa do vi phạm')
        self.assertNotContains(r_blocked, 'id="lms-sandbox-iframe"')

        # 2. RBAC: student & outsider CANNOT clear violations or delete attempt (403)
        clear_url = reverse('lms:attempt_clear_violations', args=[att.id])
        del_url = reverse('lms:attempt_delete', args=[att.id])
        for bad_c in (c_s1, c_out):
            self.assertEqual(bad_c.post(clear_url).status_code, 403)
            self.assertEqual(bad_c.post(del_url).status_code, 403)

        # Teacher sees both action buttons on HTML AI player
        r_gv = c_gv.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertContains(r_gv, 'Xóa vi phạm &amp; Mở khóa')
        self.assertContains(r_gv, 'Xóa bài')

        # 3. Teacher clears violations (technical glitch confirmed) -> unlocked to in_progress, 0 logs, fresh token!
        self.assertEqual(c_gv.post(clear_url).status_code, 302)
        att.refresh_from_db()
        self.assertEqual(att.status, 'in_progress')
        self.assertFalse(att.cheat_flag)
        self.assertNotEqual(att.attempt_token, old_token)
        self.assertEqual(AntiCheatLog.objects.filter(attempt=att).count(), 0)

        # Student can IMMEDIATELY re-enter & see the active iframe even with max_attempts=1!
        r_unlocked = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_unlocked.status_code, 200)
        self.assertContains(r_unlocked, 'id="lms-sandbox-iframe"')

        # 4. Student submits attempt -> gets 8/10 synced to GradeEntry; then teacher DELETES attempt for full redo!
        r_sub = c_s1.post(
            reverse('lms:api_attempt_submit', args=[att.id]),
            data=json.dumps({'attemptToken': att.attempt_token, 'score': 8, 'maxScore': 10, 'answers': {}, 'detail': {'summary': '8/10'}}),
            content_type='application/json',
        )
        self.assertEqual(r_sub.status_code, 200)
        self.assertEqual(GradeEntry.objects.get(course_item=ci, profile=self.prof_s1).normalized_score, Decimal('8.00'))

        # Student exhausted max_attempts=1 before delete
        r_done = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertNotContains(r_done, 'id="lms-sandbox-iframe"')

        # Teacher deletes attempt -> Attempt & GradeEntry removed -> student gets brand-new attempt!
        self.assertEqual(c_gv.post(del_url).status_code, 302)
        self.assertFalse(Attempt.objects.filter(pk=att.id).exists())
        self.assertFalse(GradeEntry.objects.filter(course_item=ci, profile=self.prof_s1).exists())

        r_redo = c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_redo.status_code, 200)
        self.assertContains(r_redo, 'id="lms-sandbox-iframe"')
        self.assertEqual(Attempt.objects.filter(course_item=ci, profile=self.prof_s1, status='in_progress').count(), 1)

    def test_html_ai_review_after_submit_and_resource_version_preview_restore_delete(self):
        from lms.models import ResourceVersion
        from lms.services.ai_prompts import render_ai_prompt

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)
        c_out = Client()
        c_out.force_login(self.outsider)

        # 1. Create HTML AI v1 with keep_html_review -> submit -> review iframe + items table visible!
        res = Resource.objects.create(title='HTML AI Review & Versions', owner=self.prof_gv, subject=self.subj, handler_code='html_ai')
        v1 = get_handler('html_ai').on_save(
            res,
            {
                'package_file': SimpleUploadedFile('v1.html', b'<html><body><h1>VERSION_ONE_HTML</h1></body></html>', content_type='text/html'),
                'suggested_minutes': 15,
                'default_max_score': Decimal('10.00'),
                'review_after_submit': 'keep_html_review',
                'max_attempts': 1,
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(module=self.mod, resource=res, pinned_version=v1, max_score=Decimal('10.00'))

        # Student starts & submits with per-item breakdown
        c_s1.get(reverse('lms:course_item_play', args=[ci.id]))
        att = Attempt.objects.get(course_item=ci, profile=self.prof_s1)
        r_sub = c_s1.post(
            reverse('lms:api_attempt_submit', args=[att.id]),
            data=json.dumps({
                'attemptToken': att.attempt_token,
                'score': 9,
                'maxScore': 10,
                'answers': {'q1': 'B'},
                'detail': {
                    'summary': 'Đúng 9/10 câu',
                    'items': [{'id': 'q1', 'label': 'Câu 1', 'student_answer': 'B', 'correct_answer': 'B', 'is_correct': True, 'score': 1, 'max_score': 1}],
                },
            }),
            content_type='application/json',
        )
        self.assertEqual(r_sub.status_code, 200)
        self.assertIn(f'?review={att.id}', r_sub.json()['review_url'])

        # Student opens review -> sees review iframe, CSOJ_LMS_REVIEW payload, and items table; asset fetch returns 200!
        r_rev = c_s1.get(reverse('lms:course_item_play', args=[ci.id]) + f'?review={att.id}')
        self.assertEqual(r_rev.status_code, 200)
        self.assertContains(r_rev, 'lms-html-review-iframe')
        self.assertContains(r_rev, 'CSOJ_LMS_REVIEW')
        self.assertContains(r_rev, 'Câu 1')
        r_rev_asset = c_s1.get(reverse('lms:secure_html_ai_asset', args=[ci.id, 'index.html']) + f'?review={att.id}')
        self.assertEqual(r_rev_asset.status_code, 200)

        # If teacher locks score publication -> review asset MUST be blocked (403)!
        ci.set_scores_published(False, by_user=self.teacher)
        self.assertEqual(
            c_s1.get(reverse('lms:secure_html_ai_asset', args=[ci.id, 'index.html']) + f'?review={att.id}').status_code,
            403,
        )
        ci.set_scores_published(True, by_user=self.teacher)

        # Prompt template includes CSOJ_LMS_REVIEW
        self.assertIn('CSOJ_LMS_REVIEW', render_ai_prompt('html_ai_resource', {'subject': 'Tin', 'grade': '12', 'title': 'Test', 'max_score': '10', 'duration_text': '15p', 'manifest_json': '{}', 'topic_line': '', 'desc_line': '', 'extra_note_line': '', 'fullscreen_note': '', 'security_rule': ''}))

        # 2. ResourceVersion lifecycle: publish v2 -> preview v1 -> block delete v1 (in use) -> restore v1 -> delete unused v2!
        v2 = get_handler('html_ai').on_save(
            res,
            {
                'package_file': SimpleUploadedFile('v2.html', b'<html><body><h1>VERSION_TWO_HTML</h1></body></html>', content_type='text/html'),
                'suggested_minutes': 20,
                'default_max_score': Decimal('10.00'),
                'review_after_submit': 'keep_html_review',
            },
            user=self.teacher,
        )
        res.refresh_from_db()
        self.assertEqual(res.current_version_id, v2.id)

        # Preview v1 directly -> serves VERSION_ONE_HTML!
        r_pv1 = c_gv.get(reverse('lms:library_version_preview', args=[res.id, v1.id]))
        self.assertEqual(r_pv1.status_code, 200)
        self.assertContains(r_pv1, f'?ver={v1.id}')
        r_pv1_asset = c_gv.get(reverse('lms:preview_resource_html_asset', args=[res.id, 'index.html']) + f'?ver={v1.id}')
        self.assertEqual(r_pv1_asset.status_code, 200)
        self.assertIn(b'VERSION_ONE_HTML', b''.join(r_pv1_asset.streaming_content))

        # RBAC: outsider cannot restore or delete versions (403)
        self.assertEqual(c_out.post(reverse('lms:library_version_restore', args=[res.id, v1.id])).status_code, 403)
        self.assertEqual(c_out.post(reverse('lms:library_version_delete', args=[res.id, v1.id])).status_code, 403)

        # v1 is pinned by ci AND has attempt -> delete MUST be refused!
        c_gv.post(reverse('lms:library_version_delete', args=[res.id, v1.id]))
        self.assertTrue(ResourceVersion.objects.filter(pk=v1.id).exists())

        # Restore v1 as current_version -> now unused v2 CAN be deleted cleanly!
        self.assertEqual(c_gv.post(reverse('lms:library_version_restore', args=[res.id, v1.id])).status_code, 302)
        res.refresh_from_db()
        self.assertEqual(res.current_version_id, v1.id)

        self.assertEqual(c_gv.post(reverse('lms:library_version_delete', args=[res.id, v2.id])).status_code, 302)
        self.assertFalse(ResourceVersion.objects.filter(pk=v2.id).exists())

    def test_live_group_splitter_paste_roster_classroom_load_history_export_and_rbac(self):
        from lms.models import GroupingSession, SavedStudentRoster

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_s1 = Client()
        c_s1.force_login(self.stu1)
        c_out = Client()
        c_out.force_login(self.outsider)

        # 1. Standalone Group Splitter & Live Board accessible to teacher, forbidden to student (403)
        r_page = c_gv.get(reverse('lms:group_splitter'))
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, 'Chia Nhóm Ngay')
        self.assertEqual(c_s1.get(reverse('lms:group_splitter')).status_code, 403)

        r_live = c_gv.get(reverse('lms:live_teach_board', args=[self.classroom.code]))
        self.assertEqual(r_live.status_code, 200)
        self.assertContains(r_live, 'Lịch sử chia nhóm đã lưu')

        # 2. Load student roster from Classroom API (teacher 200, outsider/student 403)
        roster_api = reverse('lms:api_classroom_roster_json', args=[self.classroom.code])
        r_cls_roster = c_gv.get(roster_api)
        self.assertEqual(r_cls_roster.status_code, 200)
        self.assertTrue(r_cls_roster.json()['ok'])
        self.assertGreaterEqual(len(r_cls_roster.json()['students']), 1)
        self.assertEqual(c_s1.get(roster_api).status_code, 403)
        self.assertEqual(c_out.get(roster_api).status_code, 403)

        # 3. Save pasted roster ("7A") & verify owner-only delete
        r_save_roster = c_gv.post(
            reverse('lms:api_roster_save'),
            data=json.dumps({'name': '7A', 'students_text': 'Nguyễn Văn An\nTrần Thị Bình\nLê Hoàng Cường\nPhạm Minh Duy'}),
            content_type='application/json',
        )
        self.assertEqual(r_save_roster.status_code, 200)
        roster_id = r_save_roster.json()['roster']['id']
        self.assertEqual(SavedStudentRoster.objects.get(pk=roster_id).student_count, 4)
        self.assertEqual(c_s1.post(reverse('lms:api_roster_delete', args=[roster_id])).status_code, 403)

        # 4. Save GroupingSession history + Excel export + RBAC isolation + delete
        r_save_hist = c_gv.post(
            reverse('lms:api_grouping_session_save'),
            data=json.dumps({
                'title': 'Thảo luận Bài 5 - 7A',
                'classroom_code': self.classroom.code,
                'source_label': '7A',
                'split_mode': 'by_group_count',
                'split_value': 2,
                'groups_data': [
                    {'name': 'Nhóm 1', 'color': '#3b82f6', 'members': [{'name': 'Nguyễn Văn An'}, {'name': 'Trần Thị Bình'}]},
                    {'name': 'Nhóm 2', 'color': '#10b981', 'members': [{'name': 'Lê Hoàng Cường'}, {'name': 'Phạm Minh Duy'}]},
                ],
            }),
            content_type='application/json',
        )
        self.assertEqual(r_save_hist.status_code, 200)
        sess_id = r_save_hist.json()['session']['id']
        sess = GroupingSession.objects.get(pk=sess_id)
        self.assertEqual(sess.total_students, 4)
        self.assertEqual(sess.group_count, 2)

        # Export Excel works for teacher, 403 for student/outsider
        exp_url = reverse('lms:grouping_session_export_xlsx', args=[sess_id])
        r_xlsx = c_gv.get(exp_url)
        self.assertEqual(r_xlsx.status_code, 200)
        self.assertIn('spreadsheetml', r_xlsx['Content-Type'])
        self.assertEqual(c_s1.get(exp_url).status_code, 403)
        self.assertEqual(c_out.get(exp_url).status_code, 403)

        # Delete session & roster cleanly
        del_hist_url = reverse('lms:api_grouping_session_delete', args=[sess_id])
        self.assertEqual(c_out.post(del_hist_url).status_code, 403)
        self.assertEqual(c_gv.post(del_hist_url).status_code, 200)
        self.assertFalse(GroupingSession.objects.filter(pk=sess_id).exists())

        self.assertEqual(c_gv.post(reverse('lms:api_roster_delete', args=[roster_id])).status_code, 200)
        self.assertFalse(SavedStudentRoster.objects.filter(pk=roster_id).exists())


class Speaking40PromptsAndCompactPickerTests(TestCase):
    """Verify 40-prompt AI speaking import, code deduplication, and compact/searchable student picker UI."""

    def setUp(self):
        self.teacher = User.objects.create_user(username='gv_spk40', password='pw')
        self.prof_gv = Profile.objects.create(user=self.teacher)
        perms = Permission.objects.filter(content_type__app_label='lms', codename__in=['create_course', 'manage_library'])
        self.teacher.user_permissions.add(*perms)

        self.stu = User.objects.create_user(username='hs_spk40', password='pw')
        self.prof_s = Profile.objects.create(user=self.stu)

        self.subj = Subject.objects.create(code='ANH40', name='Tiếng Anh')
        self.course = Course.objects.create(title='Anh 12', owner=self.prof_gv, subject=self.subj, grade_level=12)
        self.cls = Classroom.objects.create(name='12A1', course=self.course, created_by=self.prof_gv, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_s, role='student', status='active')
        self.mod = Module.objects.create(course=self.course, title='Speaking Bank')

    def test_40_speaking_prompts_builder_limit_parse_and_compact_student_picker(self):
        from lms.models import OpenAccessShare, OpenSubmission
        from lms.services.english_skills import parse_speaking_prompts
        from lms.views.open_access import _session_cookie_name

        # 1. Builder UI allows up to 40 prompts via AI Prompt
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_new = c_gv.get(reverse('lms:library_create_handler', args=['english_speaking']))
        self.assertEqual(r_new.status_code, 200)
        self.assertContains(r_new, 'max="40"')

        # 2. Parse 40 prompts from AI JSON (including duplicate code auto-dedupe)
        prompts_list = [
            {
                'code': 'DE01' if i == 2 else f'DE{i:02d}',
                'title': f'Topic {i}: Speaking Card {i}',
                'body': f'Discuss topic #{i} in detail.',
                'cue_points': ['Point A', 'Point B'],
            }
            for i in range(1, 41)
        ]
        parsed = parse_speaking_prompts('```json\n' + json.dumps({'prompts': prompts_list}, ensure_ascii=False) + '\n```')
        self.assertEqual(len(parsed), 40)
        codes = [p['code'] for p in parsed]
        self.assertEqual(len(set(codes)), 40)
        self.assertIn('DE01_2', codes)
        self.assertIn('DE40', codes)

        # 3. Classroom choose_code player with 40 codes renders compact scrollable grid + live search
        res = Resource.objects.create(title='40 Speaking Codes', owner=self.prof_gv, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'speaking_mode': 'choose_code',
                'default_max_score': Decimal('10.00'),
                'prompts_raw': json.dumps({'prompts': prompts_list}, ensure_ascii=False),
            },
            user=self.teacher,
        )
        ci = CourseItem.objects.create(
            module=self.mod, resource=res, pinned_version=res.current_version,
            max_score=Decimal('10.00'), config={'speaking_mode': 'choose_code'},
        )
        c_stu = Client()
        c_stu.force_login(self.stu)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'id="spk-code-search"')
        self.assertContains(r_play, 'lms-spk-code-grid is-many')
        self.assertContains(r_play, 'data-code="DE40"')

        # 4. Open Access QR choose_code player with 40 codes also renders compact grid + search
        share = OpenAccessShare.objects.create(
            title='QR 40 Speaking Codes', resource=res, pinned_version=res.current_version,
            owner=self.prof_gv, is_active=True, require_login=False,
        )
        sub = OpenSubmission.objects.create(
            share=share, resource_version=res.current_version,
            full_name='Nguyen Van A', class_name='12A1', status='in_progress',
        )
        c_open = Client()
        c_open.cookies[_session_cookie_name(share)] = sub.session_token
        r_open = c_open.get(reverse('lms:open_share_play', args=[share.access_code]))
        self.assertEqual(r_open.status_code, 200)
        self.assertContains(r_open, 'id="ospk-code-search"')
        self.assertContains(r_open, 'lms-spk-code-grid is-many')
        self.assertContains(r_open, 'data-code="DE40"')

        # 5. External upload mode with 40 prompts renders compact <select> dropdown instead of 40 buttons
        ci_ext = CourseItem.objects.create(
            module=self.mod, resource=res, pinned_version=res.current_version,
            max_score=Decimal('10.00'), config={'speaking_mode': 'external_upload'},
        )
        r_ext = c_stu.get(reverse('lms:course_item_play', args=[ci_ext.id]))
        self.assertEqual(r_ext.status_code, 200)
        self.assertContains(r_ext, 'id="ext-topic-select"')
        self.assertContains(r_ext, 'id="ext-topic-filter"')
        self.assertContains(r_ext, '[DE40] Topic 40: Speaking Card 40')
