"""Phase 26 (i18n Phase 1): Foundation, CSOJ core overrides, Monaco IDE & standalone projectors."""

import os
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.utils import translation
from django.utils.translation import gettext as _

from lms.models.ide import IdeRunnerSetting, is_ide_runner_allowed_for_request


class LmsI18nPhase1Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()

    def _req(self, path='/lms/'):
        req = self.factory.get(path)
        req.user = AnonymousUser()
        req.profile = None
        req.misc_config = SimpleNamespace()
        req.in_contest = False
        return req

    def test_lms_locale_path_and_compiled_catalogs_exist(self):
        expected_dir = os.path.join(settings.BASE_DIR, 'lms', 'locale')
        self.assertIn(expected_dir, settings.LOCALE_PATHS)
        for lang in ('en', 'vi'):
            for domain in ('django', 'djangojs'):
                mo_path = os.path.join(expected_dir, lang, 'LC_MESSAGES', f'{domain}.mo')
                self.assertTrue(os.path.isfile(mo_path), f'Missing compiled catalog: {mo_path}')

    def test_navbar_and_csoj_core_translations_coexist(self):
        with translation.override('en'):
            self.assertEqual(_('Khóa học'), 'Courses')
            self.assertEqual(_('Nộp bài'), 'Submit')
            self.assertEqual(_('Archived problem'), 'Archived problem')

        with translation.override('vi'):
            self.assertEqual(_('Khóa học'), 'Khóa học')
            self.assertEqual(_('Nộp bài'), 'Nộp bài')
            # CSOJ core translation in root locale/vi must NOT be shadowed by lms/locale/vi
            self.assertNotEqual(_('Submit!'), '')

    def test_ide_runner_messages_translate_dynamically(self):
        cfg = IdeRunnerSetting.get_solo()
        cfg.enabled = False
        cfg.disabled_message = 'Chức năng Chạy thử (F9) đang tạm khóa.'
        cfg.save()

        req = self._req('/problem/aplusb')
        with translation.override('en'):
            allowed, reason, _ = is_ide_runner_allowed_for_request(req)
            self.assertFalse(allowed)
            self.assertEqual(reason, 'Try Run (F9) is temporarily disabled.')

        with translation.override('vi'):
            allowed, reason, _ = is_ide_runner_allowed_for_request(req)
            self.assertFalse(allowed)
            self.assertEqual(reason, 'Chức năng Chạy thử (F9) đang tạm khóa.')

        # Contest lockdown message
        cfg.enabled = True
        cfg.disable_in_contest = True
        cfg.save()
        req.in_contest = True
        with translation.override('en'):
            allowed, reason, _ = is_ide_runner_allowed_for_request(req)
            self.assertFalse(allowed)
            self.assertIn('CSOJ Contest in progress', reason)

        # Custom admin message should be preserved verbatim
        cfg.enabled = False
        cfg.disabled_message = 'Custom maintenance notice 10:00'
        cfg.save()
        with translation.override('en'):
            allowed, reason, _ = is_ide_runner_allowed_for_request(req)
            self.assertFalse(allowed)
            self.assertEqual(reason, 'Custom maintenance notice 10:00')

    def test_monaco_ide_runner_renders_bilingual(self):
        req = self._req('/problem/aplusb')
        ctx = {
            'request': req,
            'ide_id': 'test-ide',
            'ide_submit_form_selector': '#problem_submit',
            'ide_samples_json': '[]',
        }
        with translation.override('en'):
            html_en = render_to_string('lms/partials/monaco_ide_runner.html', ctx, request=req)
            self.assertIn('Run (F9)', html_en)
            self.assertIn('Run all sample tests', html_en)
            self.assertIn('Add test', html_en)
            self.assertIn('Expected Output:', html_en)
            self.assertIn('Submit', html_en)

        with translation.override('vi'):
            html_vi = render_to_string('lms/partials/monaco_ide_runner.html', ctx, request=req)
            self.assertIn('Chạy thử (F9)', html_vi)
            self.assertIn('Chạy tất cả test mẫu', html_vi)
            self.assertIn('Thêm test', html_vi)
            self.assertIn('Nộp bài', html_vi)

    def test_submit_js_override_renders_safe_js_strings_bilingual(self):
        req = self._req('/problem/aplusb/submit')
        with translation.override('en'):
            js_en = render_to_string('problem/submit-js.html', {}, request=req)
            self.assertIn("'Compiler:'", js_en)
            self.assertIn("'Language:'", js_en)
            self.assertIn('Maximum file size is __SIZE__MB.', js_en)
            self.assertNotIn('&#x27;', js_en)

        with translation.override('vi'):
            js_vi = render_to_string('problem/submit-js.html', {}, request=req)
            self.assertIn("'Trình biên dịch:'", js_vi)
            self.assertIn("'Ngôn ngữ:'", js_vi)

    def test_standalone_projectors_respect_language_code(self):
        req = self._req('/lms/')
        classroom = SimpleNamespace(code='10A1', name='10A1')
        qr_ctx = {
            'title': 'QR Projector',
            'back_url': '/lms/',
            'classroom': classroom,
            'play_url': '/lms/play/1/',
            'png_url': '/lms/qr.png',
            'qr_svg': '<svg></svg>',
            'mode': 'classroom_join',
            'badge_label': 'QR',
            'heading': 'Join 10A1',
            'subtitle': 'Scan QR',
            'course_item': None,
            'short_url': 'https://csoj.edu.vn/lms/j/10A1',
            'stats': SimpleNamespace(entered_count=0, submitted_count=0, total_students=30),
            'live_stats_url': '',
        }
        with translation.override('en'):
            html_en = render_to_string('lms/classroom_qr_projector.html', qr_ctx, request=req)
            self.assertIn('<html lang="en">', html_en)
            self.assertIn('Back to class 10A1', html_en)
            self.assertIn('Download QR card (.png)', html_en)
            self.assertIn("'Copied!'", html_en)

        with translation.override('vi'):
            html_vi = render_to_string('lms/classroom_qr_projector.html', qr_ctx, request=req)
            self.assertIn('<html lang="vi">', html_vi)
            self.assertIn('Quay lại lớp 10A1', html_vi)
            self.assertIn("'Đã sao chép!'", html_vi)

        poll_ctx = {
            'title': 'Quick Poll',
            'poll': SimpleNamespace(id=1, question_text='2+2=?', is_active=True, code='123456'),
            'classroom': classroom,
            'qr_svg': '<svg></svg>',
            'vote_url': 'https://csoj.edu.vn/lms/poll/123456',
            'results': {'total_votes': 0, 'options': [], 'text_responses': []},
        }
        with translation.override('en'):
            poll_en = render_to_string('lms/teaching/poll_projector.html', poll_ctx, request=req)
            self.assertIn('<html lang="en">', poll_en)
            self.assertIn('LIVE QUICK POLL', poll_en)
            self.assertIn('Close voting', poll_en)
            self.assertIn('Live results', poll_en)
            self.assertIn('0 responses', poll_en)

        open_ctx = {
            'title': 'Open Share',
            'share': SimpleNamespace(id=1, is_active=True, display_title='Demo', access_code='ABCDEF', passcode='9999'),
            'qr_svg': '<svg></svg>',
            'go_url': 'csoj.edu.vn/lms/go',
            'public_url': 'https://csoj.edu.vn/lms/open/demo/',
            'stats': {'in_progress': 2, 'completed': 5, 'avg_score': 8.5},
            'recent': [],
        }
        with translation.override('en'):
            open_en = render_to_string('lms/open_access/projector.html', open_ctx, request=req)
            self.assertIn('<html lang="en">', open_en)
            self.assertIn('OPEN FOR SUBMISSIONS', open_en)
            self.assertIn('Pause room', open_en)
            self.assertIn('Room passcode:', open_en)
            self.assertIn('Average score', open_en)
