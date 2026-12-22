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
        self.assertContains(r_spk, 'Ngân hàng Phiếu đề bốc thăm Speaking')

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

        # 3. Audio stream RBAC check
        au_url = reverse('lms:secure_listening_audio', args=[ci.id, 'part1'])
        self.assertEqual(c_stu.get(au_url).status_code, 200)
        c_out = Client()
        c_out.force_login(self.outsider)
        self.assertEqual(c_out.get(au_url).status_code, 403)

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

        r_lsub = g_lst.post(
            reverse('lms:open_api_submit', args=[share_lst.access_code]),
            data=json.dumps({'responses': {'q1': '204'}}),
            content_type='application/json',
        )
        self.assertEqual(r_lsub.status_code, 200)
        self.assertEqual(r_lsub.json()['score'], '10.00')
