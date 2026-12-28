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
