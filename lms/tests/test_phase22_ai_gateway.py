"""Phase 22 Tests: Per-User Encrypted API Key Isolation, Granular Sharing, Model-Force, Live Model Refresh & 4 AI Tasks."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import ClassEnrollment, Classroom, Course, Subject
from lms.models.ai_gateway import AiGatewaySetting, AiRequestLog, UserAiApiKey
from lms.services.ai_gateway import (
    AIRequest,
    AIResponse,
    BaseAiTaskHandler,
    PROTOCOL_VERSION,
    ai_evaluate_speaking,
    ai_ocr_image,
    ai_test_connection,
    ai_text_to_speech,
    ai_transcribe_audio,
    delete_user_gemini_api_key,
    dispatch_ai_request,
    fetch_live_gemini_models,
    get_user_api_key_status,
    list_ai_task_handlers,
    mask_api_key,
    register_ai_task,
    resolve_api_key_for_user,
    set_user_gemini_api_key,
)


User = get_user_model()


def _make_fake_interaction(*, text='', audio_bytes=None, audio_mime='audio/wav', in_tok=12, out_tok=24):
    audio_obj = None
    if audio_bytes is not None:
        audio_obj = SimpleNamespace(
            data=base64.b64encode(audio_bytes).decode('ascii'),
            mime_type=audio_mime,
        )
    return SimpleNamespace(
        id='int_test_001',
        output_text=text,
        output_audio=audio_obj,
        usage=SimpleNamespace(
            total_input_tokens=in_tok,
            total_output_tokens=out_tok,
            total_tokens=in_tok + out_tok,
        ),
    )


class AiGatewayPerUserIsolationAndModelForceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser(username='ai_admin', email='a@t.local', password='pw')
        self.prof_admin = Profile.objects.create(user=self.admin)

        self.teacher_a = User.objects.create_user(username='ai_gv_a', password='pw')
        self.prof_a = Profile.objects.create(user=self.teacher_a)
        self.teacher_b = User.objects.create_user(username='ai_gv_b', password='pw')
        self.prof_b = Profile.objects.create(user=self.teacher_b)
        perms = Permission.objects.filter(content_type__app_label='lms', codename__in=['create_course', 'manage_library'])
        self.teacher_a.user_permissions.add(*perms)
        self.teacher_b.user_permissions.add(*perms)

        self.student_in = User.objects.create_user(username='ai_hs_in', password='pw')
        self.prof_stu_in = Profile.objects.create(user=self.student_in)
        self.student_out = User.objects.create_user(username='ai_hs_out', password='pw')
        self.prof_stu_out = Profile.objects.create(user=self.student_out)

        self.subj = Subject.objects.create(code='AI_TEST', name='Tin học')
        self.course = Course.objects.create(title='Lop AI', owner=self.prof_a, subject=self.subj, grade_level=12)
        self.cls = Classroom.objects.create(name='12A_AI', course=self.course, created_by=self.prof_a, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_a, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_stu_in, role='student', status='active')

    def test_strict_per_user_api_key_isolation_and_granular_sharing(self):
        """Teacher A's private key MUST NEVER be usable by Teacher B or Students unless explicitly shared."""
        key_a = 'AIzaSyTeacherA_PrivateKey_11112222'
        rec_a = set_user_gemini_api_key(self.teacher_a, key_a)
        self.assertNotIn('TeacherA_PrivateKey', rec_a.encrypted_key)
        self.assertEqual(rec_a.masked_key, mask_api_key(key_a))
        self.assertEqual(rec_a.share_mode, 'private')

        # Teacher A resolves own key; Teacher B & Students get ZERO access!
        self.assertEqual(resolve_api_key_for_user(self.teacher_a)['api_key'], key_a)
        self.assertEqual(resolve_api_key_for_user(self.teacher_b)['api_key'], '')
        self.assertEqual(resolve_api_key_for_user(self.student_in)['api_key'], '')
        self.assertEqual(resolve_api_key_for_user(self.student_out)['api_key'], '')

        # Teacher B calling AI gets NO_API_KEY
        r_b = ai_text_to_speech('Hello', user=self.teacher_b)
        self.assertFalse(r_b.ok)
        self.assertEqual(r_b.error_code, 'NO_API_KEY')

        # 1. Explicit share by specific user -> Teacher B gets access, student still blocked
        rec_a.share_mode = 'shared'
        rec_a.save(update_fields=['share_mode'])
        rec_a.shared_users.add(self.teacher_b)
        res_b = resolve_api_key_for_user(self.teacher_b)
        self.assertEqual(res_b['api_key'], key_a)
        self.assertEqual(res_b['key_owner'], self.teacher_a)
        self.assertEqual(res_b['source'], 'shared_key')
        self.assertEqual(resolve_api_key_for_user(self.student_in)['api_key'], '')

        # 2. If Teacher B saves their OWN key, own key ALWAYS takes priority over Teacher A's shared key!
        key_b = 'AIzaSyTeacherB_OwnKey_33334444'
        set_user_gemini_api_key(self.teacher_b, key_b)
        res_b_own = resolve_api_key_for_user(self.teacher_b)
        self.assertEqual(res_b_own['api_key'], key_b)
        self.assertEqual(res_b_own['key_owner'], self.teacher_b)
        self.assertEqual(res_b_own['source'], 'own_key')
        delete_user_gemini_api_key(self.teacher_b)

        # 3. Explicit share by Group
        grp = Group.objects.create(name='To Tieng Anh')
        self.student_out.groups.add(grp)
        rec_a.shared_groups.add(grp)
        self.assertEqual(resolve_api_key_for_user(self.student_out)['api_key'], key_a)
        self.assertEqual(resolve_api_key_for_user(self.student_in)['api_key'], '')

        # 4. Explicit share by Classroom
        rec_a.shared_classrooms.add(self.cls)
        self.assertEqual(resolve_api_key_for_user(self.student_in)['api_key'], key_a)

        # 5. Revoking share (back to private) immediately cuts off everyone except Teacher A
        rec_a.share_mode = 'private'
        rec_a.save(update_fields=['share_mode'])
        self.assertEqual(resolve_api_key_for_user(self.teacher_b)['api_key'], '')
        self.assertEqual(resolve_api_key_for_user(self.student_in)['api_key'], '')
        self.assertEqual(resolve_api_key_for_user(self.student_out)['api_key'], '')
        self.assertEqual(resolve_api_key_for_user(self.teacher_a)['api_key'], key_a)

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_model_force_and_live_refresh_models(self, mock_get_client):
        """Verify live `client.models.list()` refresh filters legacy models and Model-Force overrides per task."""
        set_user_gemini_api_key(self.teacher_a, 'AIzaSyTeacherA_ModelForce_99990000')
        fake_client = MagicMock()
        mock_get_client.return_value = fake_client

        # 1. Live refresh models from Google AI Studio (mix of current + deprecated legacy models)
        fake_client.models.list.return_value = [
            SimpleNamespace(name='models/gemini-4-neon', display_name='Gemini 4 Neon', input_token_limit=1000000, output_token_limit=65536),
            SimpleNamespace(name='models/gemini-helium', display_name='Gemini Helium', input_token_limit=1000000, output_token_limit=65536),
            SimpleNamespace(name='models/gemini-transcribe-1', display_name='Gemini Transcribe 1', input_token_limit=1000000, output_token_limit=65536),
            SimpleNamespace(name='models/gemini-3.8-flash-lite-tts', display_name='Gemini 3.8 Flash-Lite TTS', input_token_limit=65536, output_token_limit=65536),
            SimpleNamespace(name='models/gemini-1.5-pro', display_name='Legacy 1.5 Pro', input_token_limit=1000000, output_token_limit=8192),
            SimpleNamespace(name='models/gemini-2.0-flash', display_name='Legacy 2.0 Flash', input_token_limit=1000000, output_token_limit=8192),
        ]
        c_gv = Client()
        c_gv.force_login(self.teacher_a)
        r_ref = c_gv.post(reverse('lms:api_ai_gateway_refresh_models'))
        self.assertEqual(r_ref.status_code, 200)
        d_ref = r_ref.json()
        self.assertTrue(d_ref['ok'])
        ids = {m['id'] for m in d_ref['models']}
        self.assertIn('gemini-4-neon', ids)
        self.assertIn('gemini-transcribe-1', ids)
        self.assertIn('gemini-3.8-flash-lite-tts', ids)
        # Legacy deprecated models must be excluded
        self.assertNotIn('gemini-1.5-pro', ids)
        self.assertNotIn('gemini-2.0-flash', ids)

        # Persisted on UserAiApiKey
        uk = UserAiApiKey.objects.get(owner=self.teacher_a)
        self.assertIsNotNone(uk.models_refreshed_at)
        self.assertEqual(len(uk.cached_models_json), 4)

        # 2. Save Model-Force via UI POST
        r_save = c_gv.post(reverse('lms:ai_gateway_settings'), {
            'action': 'save_model_force',
            'force_model_ocr': 'gemini-4-neon',
            'force_model_stt': 'gemini-transcribe-1',
            'force_model_speaking_eval': 'gemini-4-neon',
            'force_model_tts': 'gemini-3.8-flash-lite-tts',
            'force_model_general': 'gemini-helium',
            'tts_voice': 'Puck',
        })
        self.assertEqual(r_save.status_code, 302)

        # 3. Verify OCR & TTS use the forced models + forced voice!
        fake_client.interactions.create.return_value = _make_fake_interaction(
            text=json.dumps({'text_markdown': 'OK', 'plain_text': 'OK', 'detected_language': 'vi', 'has_math': False})
        )
        r_ocr = ai_ocr_image(data_bytes=b'\x89PNG\r\n\x1a\nimg', mime_type='image/png', filename='a.png', user=self.teacher_a)
        self.assertTrue(r_ocr.ok)
        self.assertEqual(r_ocr.model, 'gemini-4-neon')

        fake_client.interactions.create.return_value = _make_fake_interaction(audio_bytes=b'RIFFxxxxWAVEfmt ', audio_mime='audio/wav')
        r_tts = ai_text_to_speech('Hello', user=self.teacher_a)
        self.assertTrue(r_tts.ok)
        self.assertEqual(r_tts.model, 'gemini-3.8-flash-lite-tts')
        self.assertEqual(r_tts.data['voice'], 'Puck')

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_builtin_tasks_and_audit_key_owner_tracking(self, mock_get_client):
        set_user_gemini_api_key(self.teacher_a, 'AIzaSyTeacherA_SharedAudit_55556666')
        rec_a = UserAiApiKey.objects.get(owner=self.teacher_a)
        rec_a.share_mode = 'shared'
        rec_a.save(update_fields=['share_mode'])
        rec_a.shared_users.add(self.teacher_b)

        fake_client = MagicMock()
        mock_get_client.return_value = fake_client

        # Teacher B runs STT & Speaking Eval using Teacher A's shared key -> key_owner logged as Teacher A
        fake_client.files.upload.return_value = SimpleNamespace(
            uri='https://generativelanguage.googleapis.com/v1beta/files/xyz',
            name='files/xyz',
            mime_type='audio/mpeg',
        )
        fake_client.interactions.create.return_value = _make_fake_interaction(text='I love learning English at school.')
        r_stt = ai_transcribe_audio(data_bytes=b'ID3\x03\x00\x00\x00mp3', mime_type='audio/mpeg', filename='a.mp3', user=self.teacher_b)
        self.assertTrue(r_stt.ok)
        self.assertEqual(r_stt.data['word_count'], 6)

        eval_json = {
            'transcript': 'Yesterday I go to school.',
            'language': 'en',
            'cefr_estimate': 'A2',
            'suggested_score_10': 7.0,
            'lexical_assessment': {'vocabulary_level': 'A2', 'good_phrases': [], 'repeated_words': [], 'filler_words': [], 'summary_vi': 'Ổn'},
            'grammar_errors': [{'original': 'I go', 'correction': 'I went', 'category': 'Thì', 'explanation_vi': 'Quá khứ đơn'}],
            'fluency_and_pronunciation_vi': 'Tốt',
            'task_achievement_vi': 'Đúng đề',
            'strengths_vi': ['Rõ'],
            'improvements_vi': ['Chia thì'],
        }
        fake_client.interactions.create.return_value = _make_fake_interaction(text=json.dumps(eval_json))
        r_ev = ai_evaluate_speaking(transcript='Yesterday I go to school.', user=self.teacher_b)
        self.assertTrue(r_ev.ok)
        self.assertEqual(r_ev.data['quantitative_metrics']['word_count'], 5)

        log = AiRequestLog.objects.filter(user=self.teacher_b, task_type='evaluate_speaking').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.key_owner, self.teacher_a)

    def test_rbac_on_views_and_student_isolation(self):
        c_stu = Client()
        c_stu.force_login(self.student_in)
        c_gv = Client()
        c_gv.force_login(self.teacher_a)
        c_adm = Client()
        c_adm.force_login(self.admin)

        # Teachers & Admins can open /lms/ai-gateway/ to manage their own key; Students get 403
        self.assertEqual(c_adm.get(reverse('lms:ai_gateway_settings')).status_code, 200)
        self.assertEqual(c_gv.get(reverse('lms:ai_gateway_settings')).status_code, 200)
        self.assertEqual(c_stu.get(reverse('lms:ai_gateway_settings')).status_code, 403)

        # Teacher cannot modify site-wide admin settings
        self.assertEqual(c_gv.post(reverse('lms:ai_gateway_settings'), {'action': 'save_site_settings'}).status_code, 403)

        # Student without shared key gets 403 on OCR & TTS endpoints
        img = SimpleUploadedFile('t.png', b'\x89PNG\r\n\x1a\n123', content_type='image/png')
        self.assertEqual(c_stu.post(reverse('lms:api_ai_gateway_ocr'), {'image': img}).status_code, 403)
        self.assertEqual(c_stu.post(reverse('lms:api_ai_gateway_tts'), {'text': 'Hello'}).status_code, 403)
        self.assertEqual(c_stu.post(reverse('lms:api_ai_gateway_refresh_models')).status_code, 403)

        # Built-in tasks & custom task extensibility
        codes = {t['task_type'] for t in list_ai_task_handlers()}
        self.assertTrue({'ping', 'generate_text', 'ocr_image', 'transcribe_audio', 'evaluate_speaking', 'text_to_speech'}.issubset(codes))

        set_user_gemini_api_key(self.admin, 'AIzaSyAdminExtTestKey_77778888')
        @register_ai_task
        class _DummyEchoTask2(BaseAiTaskHandler):
            task_type = '_test_echo_ext2'
            label = 'Test Echo 2'
            api_version = 'v1'

            def execute(self, req, ctx):
                return AIResponse(ok=True, model=ctx.model, text=f'ECHO:{req.prompt}')

        r_ext = dispatch_ai_request(AIRequest(task_type='_test_echo_ext2', prompt='CSOJ', user=self.admin))
        self.assertTrue(r_ext.ok)
        self.assertEqual(r_ext.text, 'ECHO:CSOJ')

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_full_history_payload_media_access_rbac_and_delete(self, mock_get_client):
        """Verify sent payload, response text/JSON, saved input/output media, strict RBAC, and deletion."""
        import os
        from lms.services.storage import safe_resolve_private_path

        secret_k = 'AIzaSyHistorySecretKey_44445555'
        set_user_gemini_api_key(self.teacher_a, secret_k)
        fake_client = MagicMock()
        mock_get_client.return_value = fake_client

        # 1. OCR call saves input image + response text/JSON & scrubs key if echoed
        fake_client.interactions.create.return_value = _make_fake_interaction(
            text=json.dumps({
                'text_markdown': f'Đề bài $x+1=2$ (leaked? {secret_k})',
                'plain_text': 'Đề bài x+1=2',
                'detected_language': 'vi',
                'has_math': True,
            })
        )
        r_ocr = ai_ocr_image(
            data_bytes=b'\x89PNG\r\n\x1a\nfake_png_bytes',
            mime_type='image/png',
            filename='de_toan.png',
            extra_prompt='Trích xuất công thức',
            user=self.teacher_a,
        )
        self.assertTrue(r_ocr.ok)
        log_ocr = AiRequestLog.objects.filter(request_id=r_ocr.request_id).first()
        self.assertIsNotNone(log_ocr)
        self.assertEqual(log_ocr.request_payload['prompt'], 'Trích xuất công thức')
        self.assertIn('$x+1=2$', log_ocr.response_text)
        self.assertNotIn(secret_k, log_ocr.response_text)
        self.assertIn('[REDACTED_KEY]', log_ocr.response_text)
        self.assertTrue(log_ocr.input_file_path)

        # 2. TTS call saves generated WAV output file
        fake_wav = b'RIFF\x24\x00\x00\x00WAVEfmt_test_wav'
        fake_client.interactions.create.return_value = _make_fake_interaction(audio_bytes=fake_wav, audio_mime='audio/wav')
        r_tts = ai_text_to_speech('Good morning class!', voice='Kore', user=self.teacher_a)
        self.assertTrue(r_tts.ok)
        log_tts = AiRequestLog.objects.filter(request_id=r_tts.request_id).first()
        self.assertIsNotNone(log_tts)
        self.assertEqual(log_tts.request_payload['prompt'], 'Good morning class!')
        self.assertTrue(log_tts.output_file_path)

        # 3. RBAC: Teacher A & Admin can inspect detail & download media; Teacher B & Student get 403!
        c_a = Client()
        c_a.force_login(self.teacher_a)
        c_b = Client()
        c_b.force_login(self.teacher_b)
        c_stu = Client()
        c_stu.force_login(self.student_in)
        c_adm = Client()
        c_adm.force_login(self.admin)

        det_url = reverse('lms:api_ai_gateway_log_detail', args=[log_ocr.id])
        media_in_url = reverse('lms:ai_gateway_log_media', args=[log_ocr.id, 'input'])
        media_out_url = reverse('lms:ai_gateway_log_media', args=[log_tts.id, 'output'])

        r_det_a = c_a.get(det_url)
        self.assertEqual(r_det_a.status_code, 200)
        self.assertEqual(r_det_a.json()['log']['request_payload']['prompt'], 'Trích xuất công thức')
        self.assertEqual(c_adm.get(det_url).status_code, 200)
        self.assertEqual(c_b.get(det_url).status_code, 403)
        self.assertEqual(c_stu.get(det_url).status_code, 403)

        r_in = c_a.get(media_in_url)
        self.assertEqual(r_in.status_code, 200)
        self.assertEqual(b''.join(r_in.streaming_content), b'\x89PNG\r\n\x1a\nfake_png_bytes')
        self.assertEqual(c_b.get(media_in_url).status_code, 403)

        r_out = c_a.get(media_out_url)
        self.assertEqual(r_out.status_code, 200)
        self.assertEqual(b''.join(r_out.streaming_content), fake_wav)
        self.assertEqual(c_stu.get(media_out_url).status_code, 403)

        # 4. Delete removes DB record AND cleans up private disk file
        abs_out = safe_resolve_private_path(log_tts.output_file_path)
        self.assertTrue(os.path.isfile(abs_out))
        del_url = reverse('lms:api_ai_gateway_log_delete', args=[log_tts.id])
        self.assertEqual(c_b.post(del_url).status_code, 403)
        self.assertEqual(c_a.post(del_url).status_code, 200)
        self.assertFalse(AiRequestLog.objects.filter(pk=log_tts.id).exists())
        self.assertFalse(os.path.isfile(abs_out))

        # Cleanup OCR temp file
        c_a.post(reverse('lms:api_ai_gateway_log_delete', args=[log_ocr.id]))

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_per_task_prompt_configuration_priority_and_reset(self, mock_get_client):
        """Verify personal prompt > site default prompt > built-in prompt, and reset restores defaults."""
        set_user_gemini_api_key(self.teacher_a, 'AIzaSyPromptConfigKey_11223344')
        fake_client = MagicMock()
        mock_get_client.return_value = fake_client
        fake_client.interactions.create.return_value = _make_fake_interaction(
            text=json.dumps({'text_markdown': 'OK', 'plain_text': 'OK', 'detected_language': 'vi', 'has_math': False})
        )

        # 1. Admin sets site-wide default OCR prompt
        c_adm = Client()
        c_adm.force_login(self.admin)
        r_site = c_adm.post(reverse('lms:ai_gateway_settings'), {
            'action': 'save_task_prompts',
            'save_as_site_default': '1',
            'prompt_ocr_image': 'SITE_OCR_CUSTOM {{language_hint}}',
            'prompt_text_to_speech': 'warm academic lecturer',
        })
        self.assertEqual(r_site.status_code, 302)

        ai_ocr_image(data_bytes=b'\x89PNG\r\n\x1a\n123', mime_type='image/png', filename='x.png', language_hint='Tiếng Việt', user=self.teacher_a)
        sent_parts = fake_client.interactions.create.call_args.kwargs['input']
        self.assertIn('SITE_OCR_CUSTOM Tiếng Việt', sent_parts[-1]['text'])

        # 2. Teacher A overrides with personal OCR prompt -> takes priority over site default!
        c_a = Client()
        c_a.force_login(self.teacher_a)
        r_pers = c_a.post(reverse('lms:ai_gateway_settings'), {
            'action': 'save_task_prompts',
            'prompt_ocr_image': 'PERSONAL_OCR_PROMPT {{language_hint}}',
            'prompt_text_to_speech': 'cheerful story teller',
        })
        self.assertEqual(r_pers.status_code, 302)

        ai_ocr_image(data_bytes=b'\x89PNG\r\n\x1a\n123', mime_type='image/png', filename='x.png', language_hint='English', user=self.teacher_a)
        sent_parts2 = fake_client.interactions.create.call_args.kwargs['input']
        self.assertIn('PERSONAL_OCR_PROMPT English', sent_parts2[-1]['text'])

        # 3. TTS uses personal default style when no per-call style is passed
        fake_client.interactions.create.return_value = _make_fake_interaction(audio_bytes=b'RIFF1234WAVEfmt ', audio_mime='audio/wav')
        r_tts = ai_text_to_speech('Hello world', user=self.teacher_a)
        self.assertTrue(r_tts.ok)
        self.assertEqual(r_tts.data['style'], 'cheerful story teller')

        # 4. Reset personal prompts falls back to site default
        self.assertEqual(c_a.post(reverse('lms:ai_gateway_settings'), {'action': 'reset_task_prompts', 'scope': 'personal'}).status_code, 302)
        uk = UserAiApiKey.objects.get(owner=self.teacher_a)
        self.assertEqual(uk.task_prompts_json, {})

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_speaking_attempt_ai_evaluate_single_audio_recognition_rubric_and_reeval(self, mock_get_client):
        """Verify Speaking + Rubric AI evaluation: audio recognized ONCE, cached on repeat, text-only re-eval with extra_prompt."""
        import os
        from decimal import Decimal
        from lms.models import Attempt, CourseItem, Module, Resource, Rubric, RubricCriterion
        from lms.resources.registry import get_handler
        from lms.services.rubric_matrix import build_default_levels_for_criterion
        from lms.services.storage import safe_resolve_private_path

        set_user_gemini_api_key(self.teacher_a, 'AIzaSySpeakingRubricKey_66778899')
        fake_client = MagicMock()
        mock_get_client.return_value = fake_client

        # Setup Speaking Resource + 2-criterion Rubric + Student Attempt with real private audio file
        rubric = Rubric.objects.create(title='Rubric Nói CT 2018', owner=self.prof_a)
        c1 = RubricCriterion.objects.create(
            rubric=rubric, title='Fluency & Coherence', order=1, max_points=Decimal('5.00'),
            levels=build_default_levels_for_criterion(Decimal('5.00')),
        )
        c2 = RubricCriterion.objects.create(
            rubric=rubric, title='Grammar & Vocabulary', order=2, max_points=Decimal('5.00'),
            levels=build_default_levels_for_criterion(Decimal('5.00')),
        )
        res = Resource.objects.create(title='Speaking Test AI', owner=self.prof_a, subject=self.subj, handler_code='english_speaking')
        get_handler('english_speaking').on_save(
            res,
            {
                'speaking_mode': 'random_draw',
                'rubric': rubric,
                'default_max_score': Decimal('10.00'),
                'prompts_raw': '[DE01] Green Living\nTalk about protecting the environment.\n- What the problem is\n- Solutions',
            },
            user=self.teacher_a,
        )
        mod = Module.objects.create(course=self.course, title='Unit 1')
        ci = CourseItem.objects.create(
            module=mod, resource=res, pinned_version=res.current_version,
            max_score=Decimal('10.00'), config={'rubric_id': rubric.id},
        )

        audio_rel = 'speaking/test_ai_eval_sample.mp3'
        abs_audio = safe_resolve_private_path(audio_rel)
        os.makedirs(os.path.dirname(abs_audio), exist_ok=True)
        with open(abs_audio, 'wb') as fh:
            fh.write(b'ID3\x03\x00\x00\x00fake_student_speaking_mp3')

        att = Attempt.objects.create(
            course_item=ci, profile=self.prof_stu_in, resource_version=res.current_version,
            status='submitted', max_score=Decimal('10.00'),
            attempt_snapshot={'drawn_prompt': {'code': 'DE01', 'title': 'Green Living', 'body': 'Talk about protecting the environment.'}},
            answers={'audio_path': audio_rel, 'audio_mime': 'audio/mpeg', 'duration_sec': 65},
        )

        try:
            # 1. Split grading screen renders AI Examiner Panel & Rubric criterion data attributes
            c_a = Client()
            c_a.force_login(self.teacher_a)
            r_page = c_a.get(reverse('lms:assignment_grade_split', args=[att.id]))
            self.assertEqual(r_page.status_code, 200)
            self.assertContains(r_page, 'id="lms-ai-spk-panel"')
            self.assertContains(r_page, f'data-crit-id="{c1.id}"')
            self.assertContains(r_page, 'data-level-key="L3"')

            # 2. Student & non-staff teacher blocked (403)
            eval_url = reverse('lms:api_speaking_attempt_ai_evaluate', args=[att.id])
            c_stu = Client()
            c_stu.force_login(self.student_in)
            c_b = Client()
            c_b.force_login(self.teacher_b)
            self.assertEqual(c_stu.post(eval_url, '{}', content_type='application/json').status_code, 403)
            self.assertEqual(c_b.post(eval_url, '{}', content_type='application/json').status_code, 403)

            # 3. Run #1: Audio sent to Gemini ONCE -> returns transcript + sentence_structures + grammar_errors + rubric_suggestions
            ai_payload_1 = {
                'transcript': 'Students who recycle plastic bottles can protect the environment. Yesterday I go to a clean-up event.',
                'language': 'en',
                'cefr_estimate': 'B1',
                'suggested_score_10': 7.5,
                'lexical_assessment': {
                    'vocabulary_level': 'B1',
                    'good_phrases': ['recycle plastic bottles'],
                    'repeated_words': ['the'],
                    'filler_words': [],
                    'summary_vi': 'Từ vựng đúng chủ đề môi trường.',
                },
                'sentence_structures': [
                    {
                        'structure_type': 'Câu phức (Mệnh đề quan hệ)',
                        'example_quote': 'Students who recycle plastic bottles can protect the environment.',
                        'quality': 'Tốt',
                        'note_vi': 'Dùng đúng mệnh đề quan hệ xác định với who.',
                    }
                ],
                'grammar_errors': [
                    {
                        'original': 'Yesterday I go',
                        'correction': 'Yesterday I went',
                        'category': 'Thì động từ',
                        'explanation_vi': 'Cần chia quá khứ đơn với Yesterday.',
                    }
                ],
                'fluency_and_pronunciation_vi': 'Trôi chảy khá tốt.',
                'task_achievement_vi': 'Trả lời sát đề.',
                'strengths_vi': ['Dùng được mệnh đề quan hệ'],
                'improvements_vi': ['Chú ý thì quá khứ đơn'],
                'rubric_suggestions': [
                    {
                        'criterion_id': c1.id,
                        'criterion_title': 'Fluency & Coherence',
                        'suggested_level_key': 'L3',
                        'suggested_level_label': 'Khá',
                        'suggested_points': 3.75,
                        'evidence_quote': 'Students who recycle plastic bottles...',
                        'reason_vi': 'Mạch lạc, có liên kết ý rõ.',
                    },
                    {
                        'criterion_id': c2.id,
                        'criterion_title': 'Grammar & Vocabulary',
                        'suggested_level_key': 'L3',
                        'suggested_level_label': 'Khá',
                        'suggested_points': 3.75,
                        'evidence_quote': 'Yesterday I go to a clean-up event.',
                        'reason_vi': 'Có cấu trúc phức nhưng còn 1 lỗi thì quá khứ.',
                    },
                ],
            }
            fake_client.interactions.create.return_value = _make_fake_interaction(text=json.dumps(ai_payload_1))
            r1 = c_a.post(eval_url, '{}', content_type='application/json')
            self.assertEqual(r1.status_code, 200)
            d1 = r1.json()
            self.assertTrue(d1['ok'])
            self.assertFalse(d1['cached'])
            self.assertEqual(d1['eval']['run_count'], 1)
            self.assertEqual(len(d1['eval']['data']['sentence_structures']), 1)
            self.assertEqual(len(d1['eval']['data']['rubric_suggestions']), 2)
            self.assertEqual(fake_client.interactions.create.call_count, 1)
            # Confirm audio block WAS included in Run #1
            run1_input = fake_client.interactions.create.call_args.kwargs['input']
            self.assertTrue(any(p.get('type') == 'audio' for p in run1_input))

            # 4. Calling again without re_evaluate returns CACHED result (0 extra API calls!)
            r_cached = c_a.post(eval_url, '{}', content_type='application/json')
            self.assertEqual(r_cached.status_code, 200)
            self.assertTrue(r_cached.json()['cached'])
            self.assertEqual(fake_client.interactions.create.call_count, 1)

            # 5. Re-evaluate WITHOUT extra_prompt is rejected (400 EXTRA_PROMPT_REQUIRED)
            r_no_extra = c_a.post(eval_url, json.dumps({'re_evaluate': True, 'extra_prompt': ''}), content_type='application/json')
            self.assertEqual(r_no_extra.status_code, 400)
            self.assertEqual(r_no_extra.json()['error_code'], 'EXTRA_PROMPT_REQUIRED')
            self.assertEqual(fake_client.interactions.create.call_count, 1)

            # 6. Re-evaluate WITH extra_prompt reuses saved transcript (NO audio block re-sent!)
            ai_payload_2 = dict(ai_payload_1, suggested_score_10=6.25)
            fake_client.interactions.create.return_value = _make_fake_interaction(text=json.dumps(ai_payload_2))
            r2 = c_a.post(
                eval_url,
                json.dumps({'re_evaluate': True, 'extra_prompt': 'Chấm chặt hơn lỗi thì quá khứ.'}),
                content_type='application/json',
            )
            self.assertEqual(r2.status_code, 200)
            d2 = r2.json()
            self.assertTrue(d2['ok'])
            self.assertTrue(d2['re_evaluated'])
            self.assertEqual(d2['eval']['run_count'], 2)
            self.assertEqual(len(d2['eval']['re_eval_history']), 1)
            self.assertEqual(fake_client.interactions.create.call_count, 2)
            # Confirm audio block was NOT re-sent in Run #2 (text-only reuse of saved transcript!)
            run2_input = fake_client.interactions.create.call_args.kwargs['input']
            self.assertFalse(any(p.get('type') == 'audio' for p in run2_input))
            self.assertIn('Chấm chặt hơn lỗi thì quá khứ.', run2_input[-1]['text'])

            # 7. Reopening grade-split AFTER AI evaluation succeeds (200, no NameError: json) and preserves AI eval + ratio-40
            r_reopen = c_a.get(reverse('lms:assignment_grade_split', args=[att.id]))
            self.assertEqual(r_reopen.status_code, 200)
            self.assertContains(r_reopen, 'lms-split-workspace ratio-40')
            self.assertContains(r_reopen, 'Students who recycle plastic bottles')

            # 8. Saving grade with rubric_selections_json persists selections and restores them on reload
            sel_payload = {
                str(c1.id): {'level_key': 'L3', 'label': 'Khá', 'points': '3.75', 'crit_title': 'Fluency & Coherence'},
                str(c2.id): {'level_key': 'L4', 'label': 'Xuất sắc', 'points': '5.00', 'crit_title': 'Grammar & Vocabulary'},
            }
            r_save_grade = c_a.post(reverse('lms:assignment_grade_split', args=[att.id]), {
                'score': '8.75',
                'feedback': 'Bài nói tốt, rõ ý.',
                'rubric_selections_json': json.dumps(sel_payload, ensure_ascii=False),
                'publish_ai_feedback_present': '1',
                'publish_ai_feedback': '1',
            })
            self.assertEqual(r_save_grade.status_code, 302)
            att.refresh_from_db()
            self.assertEqual(att.result_detail['rubric_selections'][str(c1.id)]['level_key'], 'L3')
            self.assertEqual(att.result_detail['rubric_selections'][str(c2.id)]['level_key'], 'L4')

            r_reopen2 = c_a.get(reverse('lms:assignment_grade_split', args=[att.id]))
            self.assertEqual(r_reopen2.status_code, 200)
            self.assertContains(r_reopen2, '"level_key": "L4"')

            # 9. Teacher list shows Batch AI buttons; Student sees Rubric + AI feedback ONLY when scores_published=True
            r_gv_list = c_a.get(reverse('lms:course_item_play', args=[ci.id]))
            self.assertEqual(r_gv_list.status_code, 200)
            self.assertContains(r_gv_list, 'id="lms-spk-batch-ai-unrun"')
            self.assertContains(r_gv_list, 'id="lms-spk-batch-ai-selected"')

            # Published (default True) -> student sees feedback, Rubric breakdown & AI transcript/errors
            r_stu_pub = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
            self.assertEqual(r_stu_pub.status_code, 200)
            self.assertContains(r_stu_pub, 'Bài nói tốt, rõ ý.')
            self.assertContains(r_stu_pub, 'Fluency &amp; Coherence')
            self.assertContains(r_stu_pub, 'Yesterday I went')

            # Locked (scores_published=False) -> student sees NONE of score/feedback/Rubric/AI
            ci.config = {**(ci.config or {}), 'scores_published': False}
            ci.save(update_fields=['config'])
            r_stu_lock = c_stu.get(reverse('lms:course_item_play', args=[ci.id]))
            self.assertEqual(r_stu_lock.status_code, 200)
            self.assertNotContains(r_stu_lock, 'Bài nói tốt, rõ ý.')
            self.assertNotContains(r_stu_lock, 'Yesterday I went')

            # 10. Rubric Auto-Lock & 2-step confirmation when editing structure of a graded Rubric
            from lms.models import GradeEntry
            r_rb_list = c_a.get(reverse('lms:rubric_list'))
            self.assertEqual(r_rb_list.status_code, 200)
            self.assertContains(r_rb_list, 'Đang khoá')

            r_rb_det = c_a.get(reverse('lms:rubric_detail', args=[rubric.id]))
            self.assertEqual(r_rb_det.status_code, 200)
            self.assertContains(r_rb_det, 'lms-rubric-unlock-btn')

            # Attempting structural edit WITHOUT 2-step confirmation MUST be blocked
            c_a.post(reverse('lms:rubric_detail', args=[rubric.id]), {
                'action': 'add_criterion',
                'title': 'Pronunciation',
                'max_points': '2.00',
            })
            self.assertEqual(rubric.criteria.count(), 2)
            att.refresh_from_db()
            self.assertIsNotNone(att.score)
            self.assertIn('ai_speaking_eval', att.result_detail)

            # Structural edit WITH full 2-step confirmation MUST succeed & reset scores + AI + GradeEntry
            c_a.post(reverse('lms:rubric_detail', args=[rubric.id]), {
                'action': 'add_criterion',
                'title': 'Pronunciation',
                'max_points': '2.00',
                'rubric_reset_ack': '1',
                'rubric_reset_confirm1': '1',
                'rubric_reset_confirm2': '1',
            })
            self.assertEqual(rubric.criteria.count(), 3)
            att.refresh_from_db()
            self.assertIsNone(att.score)
            self.assertEqual(att.status, 'submitted')
            self.assertNotIn('ai_speaking_eval', att.result_detail)
            self.assertNotIn('rubric_selections', att.result_detail)
            self.assertTrue(len(att.result_detail.get('rubric_reset_history') or []) >= 1)
            ge = GradeEntry.objects.filter(course_item=ci, profile=self.prof_stu_in).first()
            if ge:
                self.assertIsNone(ge.final_score)
                self.assertIsNone(ge.raw_score)

            # After reset, AI Run #1 MUST re-recognize audio fresh (call_count increases)
            prev_calls = fake_client.interactions.create.call_count
            r_run_fresh = c_a.post(eval_url, data=json.dumps({}), content_type='application/json')
            self.assertEqual(r_run_fresh.status_code, 200)
            self.assertFalse(r_run_fresh.json()['cached'])
            self.assertEqual(fake_client.interactions.create.call_count, prev_calls + 1)

            # 11. Switching Rubric on Speaking CourseItem with graded/AI data requires 2-step confirm & resets
            rubric2 = Rubric.objects.create(title='Speaking Rubric V2', owner=self.prof_a, share_scope='private')
            set_rb_url = reverse('lms:speaking_set_item_rubric', args=[ci.id])
            # Without confirmation -> blocked, rubric unchanged, ai_speaking_eval kept
            c_a.post(set_rb_url, {'rubric_id': str(rubric2.id)})
            att.refresh_from_db()
            self.assertIn('ai_speaking_eval', att.result_detail)

            # With full 2-step confirmation -> switched & reset
            c_a.post(set_rb_url, {
                'rubric_id': str(rubric2.id),
                'rubric_reset_ack': '1',
                'rubric_reset_confirm1': '1',
                'rubric_reset_confirm2': '1',
            })
            att.refresh_from_db()
            self.assertNotIn('ai_speaking_eval', att.result_detail)
            self.assertIsNone(att.score)
        finally:
            if os.path.exists(abs_audio):
                os.remove(abs_audio)
