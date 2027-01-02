"""Phase 27 (i18n Phase 2): Bilingual end-user LMS UI, Players, Open Access, JS catalog & Safety invariants."""

import os
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation.trans_real import DjangoTranslation

from judge.models import Profile
from lms.models import Classroom, ClassEnrollment, Course, CourseItem, Module, Resource
from lms.services import ai_prompts
from lms.templatetags.lms_tags import lms_breadcrumbs


class LmsI18nPhase2Tests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.teacher_user = User.objects.create_user(
            username='i18n_teacher',
            password='pw',
            first_name='Alice',
            last_name='Teacher',
            is_staff=True,
        )
        self.teacher_profile, _ = Profile.objects.get_or_create(user=self.teacher_user)

        self.student_user = User.objects.create_user(
            username='i18n_student',
            password='pw',
            first_name='Bob',
            last_name='Student',
        )
        self.student_profile, _ = Profile.objects.get_or_create(user=self.student_user)

        self.course = Course.objects.create(
            title='Khóa Tin học 10',
            slug='khoa-tin-hoc-10-i18n',
            owner=self.teacher_profile,
        )
        self.classroom = Classroom.objects.create(
            name='10A1 Tin học',
            code='I18N10A1',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(
            classroom=self.classroom,
            profile=self.teacher_profile,
            role='teacher',
        )
        ClassEnrollment.objects.create(
            classroom=self.classroom,
            profile=self.student_profile,
            role='student',
        )
        self.module = Module.objects.create(
            course=self.course,
            title='Chương 1',
            order=1,
        )
        self.html_res = Resource.objects.create(
            title='Trắc nghiệm tương tác HTML AI',
            handler_code='html_ai',
            owner=self.teacher_profile,
            config={},
        )
        self.html_item = CourseItem.objects.create(
            module=self.module,
            resource=self.html_res,
            title_override='Bài HTML AI thử nghiệm',
            order=1,
        )

    def _req(self, path='/lms/', user=None):
        req = self.factory.get(path)
        req.user = user or AnonymousUser()
        req.profile = getattr(req.user, 'profile', None) if req.user.is_authenticated else None
        req.misc_config = SimpleNamespace()
        req.in_contest = False
        return req

    def test_breadcrumbs_bilingual(self):
        req = self._req(f'/lms/classes/{self.classroom.code}/', user=self.teacher_user)

        with translation.override('en'):
            bc_en = lms_breadcrumbs(req, classroom=self.classroom)
            labels_en = [c['label'] for c in bc_en['crumbs']]
            self.assertIn('Classrooms', labels_en)
            dash_en = lms_breadcrumbs(self._req('/lms/', user=self.teacher_user))
            self.assertIn('LMS Overview', [c['label'] for c in dash_en['crumbs']])

        with translation.override('vi'):
            bc_vi = lms_breadcrumbs(req, classroom=self.classroom)
            labels_vi = [c['label'] for c in bc_vi['crumbs']]
            self.assertIn('Lớp học', labels_vi)
            dash_vi = lms_breadcrumbs(self._req('/lms/', user=self.teacher_user))
            self.assertIn('Tổng quan LMS', [c['label'] for c in dash_vi['crumbs']])

    def test_dynamic_handler_and_choice_labels_translate(self):
        with translation.override('en'):
            self.assertEqual(_('Chào buổi sáng'), 'Good morning')
            self.assertEqual(_('Chào buổi chiều'), 'Good afternoon')
            self.assertEqual(_('Chào buổi tối'), 'Good evening')
            self.assertEqual(_('Học liệu tương tác HTML+JS (AI)'), 'Interactive HTML+JS Learning Resource (AI)')
            self.assertEqual(_('Bài tập Lập trình nhanh (LMS IDE)'), 'Quick Coding Exercise (LMS IDE)')
            self.assertEqual(_('Đang làm bài'), 'In progress')
            self.assertEqual(_('Đã chấm điểm'), 'Graded')
            self.assertEqual(_('Giáo viên'), 'Teacher')
            self.assertEqual(_('Học sinh'), 'Student')

        with translation.override('vi'):
            self.assertEqual(_('Chào buổi sáng'), 'Chào buổi sáng')
            self.assertEqual(_('Học liệu tương tác HTML+JS (AI)'), 'Học liệu tương tác HTML+JS (AI)')
            self.assertEqual(_('Đã chấm điểm'), 'Đã chấm điểm')

    def test_dashboard_and_classroom_views_render_bilingual(self):
        self.client.force_login(self.student_user)

        # English mode via standard Django language cookie (same as CSOJ language switcher)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        resp_en = self.client.get('/lms/')
        self.assertEqual(resp_en.status_code, 200)
        html_en = resp_en.content.decode('utf-8')
        self.assertIn('<html lang="en">', html_en)
        self.assertIn('Student Workspace', html_en)
        self.assertIn('Join Class', html_en)
        self.assertIn('Back to CSOJ', html_en)

        cls_en = self.client.get(f'/lms/classes/{self.classroom.code}/')
        self.assertEqual(cls_en.status_code, 200)
        cls_html_en = cls_en.content.decode('utf-8')
        self.assertIn('Completion progress', cls_html_en)
        self.assertIn('Interactive HTML+JS Learning Resource (AI)', cls_html_en)

        # Vietnamese mode
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'vi'
        resp_vi = self.client.get('/lms/')
        self.assertEqual(resp_vi.status_code, 200)
        html_vi = resp_vi.content.decode('utf-8')
        self.assertIn('<html lang="vi">', html_vi)
        self.assertIn('Không gian Học tập', html_vi)
        self.assertIn('Tham gia lớp', html_vi)
        self.assertIn('Về CSOJ', html_vi)

    def test_open_access_code_portal_bilingual(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        resp_en = self.client.get('/lms/go/')
        self.assertEqual(resp_en.status_code, 200)
        html_en = resp_en.content.decode('utf-8')
        self.assertIn('<html lang="en">', html_en)
        self.assertIn('Join Open Resource by Code', html_en)
        self.assertIn('Continue to Activity', html_en)

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'vi'
        resp_vi = self.client.get('/lms/go/')
        self.assertEqual(resp_vi.status_code, 200)
        html_vi = resp_vi.content.decode('utf-8')
        self.assertIn('<html lang="vi">', html_vi)
        self.assertIn('Vào Học liệu mở bằng mã', html_vi)
        self.assertIn('Tiếp tục vào bài học', html_vi)

    def test_quiz_exam_room_renders_bilingual_without_broken_html_or_js(self):
        req = self._req('/lms/play/1/', user=self.student_user)
        snapshot = {
            'exam_code': '101',
            'total_points': 10,
            'display_config': {'mode': 'all', 'group_by': 'section', 'page_size': 5, 'allow_student_switch': True},
            'sections': [
                {'code': 'mcq', 'roman': 'I', 'title': 'Phần I', 'subtitle': '', 'question_count': 1, 'points': 10},
            ],
            'questions': [
                {
                    'question_id': 1,
                    'display_index': 1,
                    'question_type': 'mcq',
                    'section_code': 'mcq',
                    'section_roman': 'I',
                    'points': 10,
                    'stem': '2 + 2 = ?',
                    'choices': [{'key': 'A', 'text': '3'}, {'key': 'B', 'text': '4'}],
                },
            ],
        }
        ctx = {
            'request': req,
            'client_snapshot': snapshot,
            'saved_answers': {},
            'qroom_action_url': '/lms/submit/',
            'qroom_submit_label': _('Nộp bài kiểm tra'),
            'qroom_student_name': 'Bob Student',
            'qroom_student_sub': 'i18n_student',
            'qroom_class_label': '10A1',
            'qroom_attempt_num': 1,
            'qroom_has_timer': True,
            'qroom_preview_mode': False,
            'qroom_multipart': False,
            'qroom_show_group_checkin': False,
            'qroom_flag_storage_key': 'test_flags',
            'qroom_autosave_cb': '',
        }
        with translation.override('en'):
            html_en = render_to_string('lms/partials/quiz_exam_room.html', ctx, request=req)
            self.assertIn('Time remaining', html_en)
            self.assertIn('Question Navigator', html_en)
            self.assertIn('Review Before Submitting', html_en)
            self.assertIn('Confirm Submit', html_en)
            self.assertIn("'100% done'", html_en)
            self.assertNotIn('&#x27;', html_en)

        with translation.override('vi'):
            html_vi = render_to_string('lms/partials/quiz_exam_room.html', ctx, request=req)
            self.assertIn('Thời gian còn lại', html_vi)
            self.assertIn('Chuyển nhanh câu hỏi', html_vi)
            self.assertIn('Rà soát trước khi nộp bài', html_vi)

    def test_html_ai_player_preserves_postmessage_protocol_and_bilingual_ui(self):
        self.client.force_login(self.student_user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        resp_en = self.client.get(f'/lms/play/{self.html_item.id}/')
        self.assertEqual(resp_en.status_code, 200)
        html_en = resp_en.content.decode('utf-8')
        self.assertIn('Interactive HTML+JS Learning Resource (AI)', html_en)
        self.assertIn('This resource does not have an HTML+JS file yet.', html_en)

        # Verify html_ai template source still keeps postMessage contract intact
        html_ai_tpl = os.path.join(settings.BASE_DIR, 'lms_templates', 'lms', 'players', 'html_ai.html')
        with open(html_ai_tpl, 'r', encoding='utf-8') as f:
            tpl_src = f.read()
        self.assertIn('lms-html-review-data', tpl_src)
        self.assertIn('review_payload_json|safe', tpl_src)
        self.assertIn("ifr.contentWindow.postMessage(payload, '*')", tpl_src)

    def test_lms_shell_js_preserves_postmessage_and_db_json_contracts(self):
        shell_js_path = os.path.join(settings.BASE_DIR, 'lms', 'static', 'lms', 'js', 'lms_shell.js')
        with open(shell_js_path, 'r', encoding='utf-8') as f:
            src = f.read()

        # All iframe postMessage event names must remain 100% unchanged
        for event_name in (
            'CSOJ_LMS_INIT',
            'CSOJ_LMS_TIME_UPDATE',
            'CSOJ_LMS_SUBMIT',
            'CSOJ_LMS_FORCE_SUBMIT',
            'CSOJ_LMS_PROGRESS',
            'CSOJ_LMS_SAVE_STATE',
            'CSOJ_LMS_SUBMIT_ACK',
            'CSOJ_LMS_REVIEW',
            'CSOJ_LMS_VIOLATION',
        ):
            self.assertIn(event_name, src, f'Missing critical postMessage token: {event_name}')

        # DB-stored timeout summary string must stay untranslated Vietnamese for compatibility
        self.assertIn("summary: 'Hết giờ làm bài — hệ thống tự động thu bài'", src)

    def test_djangojs_catalog_resolves_lms_js_strings(self):
        js_trans = DjangoTranslation('en', domain='djangojs')
        self.assertEqual(js_trans.gettext('Toàn màn hình'), 'Fullscreen')
        self.assertEqual(js_trans.gettext('Hết giờ — đang thu bài...'), 'Time is up — collecting submission...')
        self.assertEqual(js_trans.gettext('Thu gọn menu chỉ hiện icon'), 'Collapse menu to icons only')

        # Compiled static file in /var/tmp/static/jsi18n/en/djangojs.js must exist and include LMS entries
        js_en_file = os.path.join(settings.STATICI18N_ROOT, 'jsi18n', 'en', 'djangojs.js')
        self.assertTrue(os.path.isfile(js_en_file))
        with open(js_en_file, 'r', encoding='utf-8') as f:
            js_bundle = f.read()
        self.assertIn('Time is up', js_bundle)
        self.assertIn('Switch to full text menu', js_bundle)

    def test_ai_prompts_remain_untouched(self):
        # Ensure AI prompt generation services still produce valid Vietnamese prompts untouched by i18n
        prompt_text = ai_prompts.DEFAULT_HTML_AI_TEMPLATE
        self.assertIn('CSOJ_LMS_SUBMIT', prompt_text)
        self.assertIn('csoj-manifest', prompt_text)
        # Verify Data Exchange JSON prompt template still preserves Vietnamese schema instructions
        self.assertIn('mảng JSON hợp lệ', ai_prompts.DEFAULT_DATA_EXCHANGE_MASTER_TEMPLATE)

    def test_lms_t_filter_handles_percent_signs_safely(self):
        from django.template import engines
        jinja_env = [e for e in engines.all() if hasattr(e, 'env')][0].env
        tmpl = jinja_env.from_string('{{ label|lms_t }}')
        raw = 'Lũy tiến CT 2018 (1 ý=10%, 2 ý=25%, 3 ý=50%, 4 ý=100%)'
        with translation.override('en'):
            self.assertEqual(tmpl.render({'label': raw}), 'CT 2018 Progressive (1=10%, 2=25%, 3=50%, 4=100%)')
        with translation.override('vi'):
            self.assertEqual(tmpl.render({'label': raw}), raw)
