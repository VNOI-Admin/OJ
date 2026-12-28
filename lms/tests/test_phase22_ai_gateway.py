"""Phase 22 Tests: Google AI Studio Gateway Protocol, Fernet Secret Vault, 4 Built-in Tasks & RBAC."""

import base64
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models.ai_gateway import AiGatewaySetting, AiRequestLog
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
    delete_gemini_api_key,
    dispatch_ai_request,
    get_api_key_status,
    get_gemini_api_key,
    list_ai_task_handlers,
    mask_api_key,
    register_ai_task,
    set_gemini_api_key,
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


class AiGatewaySecretVaultTests(TestCase):
    def tearDown(self):
        delete_gemini_api_key()

    def test_fernet_encrypt_decrypt_mask_and_0600_perms(self):
        delete_gemini_api_key()
        self.assertFalse(get_api_key_status()['configured'])

        fake_key = 'AIzaSyTestSecretKey_1234567890ABCD'
        masked = set_gemini_api_key(fake_key)
        self.assertTrue(masked.startswith('AIza'))
        self.assertTrue(masked.endswith('ABCD'))
        self.assertNotIn('TestSecretKey', masked)

        self.assertEqual(get_gemini_api_key(), fake_key)
        status = get_api_key_status()
        self.assertTrue(status['configured'])
        self.assertEqual(status['source'], 'encrypted_file')
        self.assertEqual(status['masked_key'], mask_api_key(fake_key))

        # File on disk must be encrypted (never plaintext) and mode 0600
        from lms.services.ai_gateway.secrets import _key_file_path
        path = _key_file_path()
        raw_disk = open(path, 'rb').read()
        self.assertNotIn(b'AIzaSyTestSecretKey', raw_disk)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

        self.assertTrue(delete_gemini_api_key())
        self.assertFalse(get_api_key_status()['configured'])


class AiGatewayProtocolAndViewsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser(username='ai_admin', email='a@t.local', password='pw')
        Profile.objects.create(user=self.admin)

        self.teacher = User.objects.create_user(username='ai_teacher', password='pw')
        Profile.objects.create(user=self.teacher)
        perms = Permission.objects.filter(content_type__app_label='lms', codename__in=['create_course', 'manage_library'])
        self.teacher.user_permissions.add(*perms)

        self.student = User.objects.create_user(username='ai_student', password='pw')
        Profile.objects.create(user=self.student)

        set_gemini_api_key('AIzaSyUnitTestingKey_9876543210WXYZ')

    def tearDown(self):
        delete_gemini_api_key()

    def test_builtin_tasks_registered(self):
        codes = {t['task_type'] for t in list_ai_task_handlers()}
        for expected in ('ping', 'generate_text', 'ocr_image', 'transcribe_audio', 'evaluate_speaking', 'text_to_speech'):
            self.assertIn(expected, codes)

    @patch('lms.services.ai_gateway.client.AiExecutionContext.get_client')
    def test_ping_ocr_stt_speaking_eval_and_tts_protocol(self, mock_get_client):
        fake_client = MagicMock()
        mock_get_client.return_value = fake_client

        # 1. Ping
        fake_client.interactions.create.return_value = _make_fake_interaction(text='PONG')
        r_ping = ai_test_connection(user=self.admin)
        self.assertTrue(r_ping.ok)
        self.assertEqual(r_ping.text, 'PONG')
        self.assertEqual(r_ping.protocol_version, PROTOCOL_VERSION)

        # 2. OCR Image
        ocr_payload = {
            'text_markdown': 'Giải phương trình $x^2 - 4 = 0$.',
            'plain_text': 'Giải phương trình x^2 - 4 = 0.',
            'detected_language': 'vi',
            'has_math': True,
            'confidence_note': '',
        }
        fake_client.interactions.create.return_value = _make_fake_interaction(text=json.dumps(ocr_payload))
        r_ocr = ai_ocr_image(
            data_bytes=b'\x89PNG\r\n\x1a\nfakeimg',
            mime_type='image/png',
            filename='math.png',
            user=self.teacher,
        )
        self.assertTrue(r_ocr.ok)
        self.assertTrue(r_ocr.data['has_math'])
        self.assertIn('$x^2 - 4 = 0$', r_ocr.text)

        # 3. Transcribe Audio (gemini-transcribe-1 via Files API upload + cleanup)
        fake_client.files.upload.return_value = SimpleNamespace(
            uri='https://generativelanguage.googleapis.com/v1beta/files/abc',
            name='files/abc',
            mime_type='audio/mpeg',
        )
        fake_client.interactions.create.return_value = _make_fake_interaction(
            text='Hello teacher, today I want to talk about protecting the environment.'
        )
        r_stt = ai_transcribe_audio(
            data_bytes=b'ID3\x03\x00\x00\x00fakeaudio',
            mime_type='audio/mpeg',
            filename='talk.mp3',
            user=self.teacher,
        )
        self.assertTrue(r_stt.ok)
        self.assertEqual(r_stt.model, 'gemini-transcribe-1')
        self.assertEqual(r_stt.data['word_count'], 11)
        fake_client.files.delete.assert_called_with(name='files/abc')

        # 4. Evaluate Speaking (quantitative metrics + grammar error list)
        eval_payload = {
            'transcript': 'Yesterday I go to school and I see many plastic bottle.',
            'language': 'en',
            'cefr_estimate': 'A2',
            'suggested_score_10': 6.5,
            'lexical_assessment': {
                'vocabulary_level': 'A2 cơ bản',
                'good_phrases': ['plastic bottle'],
                'repeated_words': ['I'],
                'filler_words': [],
                'summary_vi': 'Từ vựng ở mức cơ bản, cần đa dạng hóa thêm.',
            },
            'grammar_errors': [
                {
                    'original': 'Yesterday I go',
                    'correction': 'Yesterday I went',
                    'category': 'Thì động từ',
                    'explanation_vi': 'Có trạng từ quá khứ "Yesterday" nên động từ phải chia quá khứ đơn.',
                }
            ],
            'fluency_and_pronunciation_vi': 'Tốc độ ổn định.',
            'task_achievement_vi': 'Đúng chủ đề.',
            'strengths_vi': ['Diễn đạt dễ hiểu'],
            'improvements_vi': ['Chú ý chia thì quá khứ và danh từ số nhiều'],
        }
        fake_client.interactions.create.return_value = _make_fake_interaction(text=json.dumps(eval_payload))
        r_eval = ai_evaluate_speaking(
            data_bytes=b'ID3\x03\x00\x00\x00fakeaudio',
            mime_type='audio/mpeg',
            filename='student_speaking.mp3',
            topic_prompt='Talk about environment',
            user=self.teacher,
        )
        self.assertTrue(r_eval.ok)
        self.assertEqual(r_eval.data['cefr_estimate'], 'A2')
        self.assertEqual(len(r_eval.data['grammar_errors']), 1)
        self.assertEqual(r_eval.data['quantitative_metrics']['word_count'], 11)

        # 5. Gemini TTS (WAV bytes returned)
        fake_wav = b'RIFF\x24\x00\x00\x00WAVEfmt '
        fake_client.interactions.create.return_value = _make_fake_interaction(audio_bytes=fake_wav, audio_mime='audio/wav')
        r_tts = ai_text_to_speech('Welcome to CSOJ LMS.', voice='Kore', style='friendly', user=self.teacher)
        self.assertTrue(r_tts.ok)
        self.assertEqual(r_tts.model, 'gemini-3.8-flash-tts')
        self.assertEqual(r_tts.audio_bytes, fake_wav)
        self.assertEqual(r_tts.audio_mime, 'audio/wav')

        # Audit logs recorded for all 5 calls
        self.assertGreaterEqual(AiRequestLog.objects.filter(status='ok').count(), 5)

    def test_disabled_gateway_and_rbac_views(self):
        c_stu = Client()
        c_stu.force_login(self.student)
        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_adm = Client()
        c_adm.force_login(self.admin)

        # Settings page: admin 200, teacher & student 403
        self.assertEqual(c_adm.get(reverse('lms:ai_gateway_settings')).status_code, 200)
        self.assertEqual(c_gv.get(reverse('lms:ai_gateway_settings')).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:ai_gateway_settings')).status_code, 403)

        # Student strictly blocked on all AI endpoints (403)
        img = SimpleUploadedFile('t.png', b'\x89PNG\r\n\x1a\n123', content_type='image/png')
        self.assertEqual(c_stu.post(reverse('lms:api_ai_gateway_ocr'), {'image': img}).status_code, 403)
        self.assertEqual(c_stu.post(reverse('lms:api_ai_gateway_tts'), {'text': 'Hello'}).status_code, 403)

        # Disable gateway -> protocol returns AI_DISABLED without calling SDK
        s = AiGatewaySetting.get_solo()
        s.enabled = False
        s.save()
        r_dis = ai_text_to_speech('Hello', user=self.teacher)
        self.assertFalse(r_dis.ok)
        self.assertEqual(r_dis.error_code, 'AI_DISABLED')
        self.assertTrue(AiRequestLog.objects.filter(status='disabled', error_code='AI_DISABLED').exists())

    def test_custom_task_extensibility(self):
        @register_ai_task
        class _DummyEchoTask(BaseAiTaskHandler):
            task_type = '_test_echo_ext'
            label = 'Test Echo'
            api_version = 'v1'

            def execute(self, req, ctx):
                return AIResponse(ok=True, model=ctx.model, text=f'ECHO:{req.prompt}')

        resp = dispatch_ai_request(AIRequest(task_type='_test_echo_ext', prompt='CSOJ', user=self.admin))
        self.assertTrue(resp.ok)
        self.assertEqual(resp.text, 'ECHO:CSOJ')
