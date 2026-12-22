"""Phase 12 tests: Super Admin AI Prompt Management (RBAC, live override, safe JSON braces, toggle & reset)."""

import json

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import AiPromptTemplate, Subject
from lms.services.ai_prompts import ensure_default_ai_prompts
from lms.services.ai_question_import import build_ai_question_prompt
from lms.services.data_exchange import get_exchange_spec


class LmsAiPromptManagementTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.superuser = User.objects.create_superuser('prompt_sa', 'sa@csoj.test', 'pass12345')
        cls.prof_sa = Profile.objects.create(user=cls.superuser)

        cls.staff_non_super = User.objects.create_user('prompt_staff', 'staff@csoj.test', 'pass12345', is_staff=True)
        cls.staff_non_super.user_permissions.add(perm)
        cls.prof_staff = Profile.objects.create(user=cls.staff_non_super)

        cls.teacher = User.objects.create_user('prompt_gv', 'gv@csoj.test', 'pass12345')
        cls.teacher.user_permissions.add(perm)
        cls.prof_gv = Profile.objects.create(user=cls.teacher)

        cls.student = User.objects.create_user('prompt_hs', 'hs@csoj.test', 'pass12345')
        cls.prof_hs = Profile.objects.create(user=cls.student)

        cls.subj = Subject.objects.create(code='PR_TIN', name='Tin học Prompt')

    def test_strict_superuser_only_rbac_blocks_staff_teacher_and_student(self):
        ensure_default_ai_prompts()
        urls_get = [
            reverse('lms:ai_prompt_list'),
            reverse('lms:ai_prompt_create'),
            reverse('lms:ai_prompt_edit', args=['html_ai_resource']),
        ]
        for user in (self.student, self.teacher, self.staff_non_super):
            c = Client()
            c.force_login(user)
            for u in urls_get:
                self.assertEqual(c.get(u).status_code, 403, f'{user.username} should be blocked from {u}')
            self.assertEqual(c.post(reverse('lms:ai_prompt_sync')).status_code, 403)
            self.assertEqual(
                c.post(reverse('lms:ai_prompt_preview_api'), data='{}', content_type='application/json').status_code,
                403,
            )
            self.assertEqual(
                c.post(reverse('lms:ai_prompt_edit', args=['html_ai_resource']), {'action': 'save', 'title': 'Hack', 'template_body': 'Hack'}).status_code,
                403,
            )

        # Non-superuser teacher does NOT see "Prompt AI" nav link or "Sửa mẫu Prompt" shortcut
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_lib = c_gv.get(reverse('lms:library_create_handler', args=['html_ai']))
        self.assertEqual(r_lib.status_code, 200)
        self.assertNotContains(r_lib, reverse('lms:ai_prompt_list'))
        self.assertNotContains(r_lib, 'Sửa mẫu Prompt')

    def test_superuser_edit_live_effect_across_html_ai_qbank_and_data_exchange(self):
        c_sa = Client()
        c_sa.force_login(self.superuser)

        # List auto-seeds all system prompts (core + per-spec data exchange hints)
        r_list = c_sa.get(reverse('lms:ai_prompt_list'))
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, 'html_ai_resource')
        self.assertContains(r_list, 'qbank_convert_json')
        self.assertContains(r_list, 'qbank_generate_matrix')
        self.assertContains(r_list, 'data_exchange_master')
        self.assertContains(r_list, 'data_exchange_hint_subjects')

        # 1) Edit qbank_convert_json -> preserves JSON braces & applies immediately
        qbank_url = reverse('lms:ai_prompt_edit', args=['qbank_convert_json'])
        r_save_qb = c_sa.post(qbank_url, {
            'action': 'save',
            'title': 'Số hóa đề tùy chỉnh Super Admin',
            'description': 'Bản tùy chỉnh trường THPT',
            'template_body': 'CUSTOM_QBANK_HEADER {{subject_label}} {{grade_label}} {"schema_version": "{{schema_version}}"}',
            'is_active': 'on',
        })
        self.assertEqual(r_save_qb.status_code, 302)
        rendered_qb = build_ai_question_prompt(mode='convert', subject=self.subj, grade_level=11)
        self.assertIn('CUSTOM_QBANK_HEADER Tin học Prompt (PR_TIN) Khối 11', rendered_qb)
        self.assertIn('{"schema_version": "csoj_qbank_v1"}', rendered_qb)

        # Toggle inactive -> safely falls back to code default while preserving custom body in DB!
        c_sa.post(qbank_url, {'action': 'toggle'})
        fallback_qb = build_ai_question_prompt(mode='convert', subject=self.subj, grade_level=11)
        self.assertNotIn('CUSTOM_QBANK_HEADER', fallback_qb)
        self.assertIn('BÓC TÁCH VÀ SỐ HÓA', fallback_qb)

        # Reset to default -> restores canonical default & sets is_active=True
        c_sa.post(qbank_url, {'action': 'reset'})
        p_qb = AiPromptTemplate.objects.get(code='qbank_convert_json')
        self.assertTrue(p_qb.is_active)
        self.assertIn('BÓC TÁCH VÀ SỐ HÓA', p_qb.template_body)

        # System prompt cannot be hard-deleted
        c_sa.post(qbank_url, {'action': 'delete'})
        self.assertTrue(AiPromptTemplate.objects.filter(code='qbank_convert_json').exists())

        # 2) Edit Data Exchange master + per-spec hint -> applies immediately in build_ai_prompt()
        c_sa.post(reverse('lms:ai_prompt_edit', args=['data_exchange_hint_subjects']), {
            'action': 'save',
            'title': 'Gợi ý Môn học',
            'template_body': 'UU_TIEN_MA_MON_CSOJ_2026',
            'is_active': 'on',
        })
        spec = get_exchange_spec('subjects')
        dx_prompt = spec.build_ai_prompt(count=3, user_note='Tin và Toán')
        self.assertIn('UU_TIEN_MA_MON_CSOJ_2026', dx_prompt)
        self.assertIn('Tin và Toán', dx_prompt)

        # 3) Edit html_ai_resource with </script> inside -> rendered safely on library_create_handler
        c_sa.post(reverse('lms:ai_prompt_edit', args=['html_ai_resource']), {
            'action': 'save',
            'title': 'Prompt HTML+JS tùy chỉnh',
            'template_body': 'CUSTOM_HTML_AI {{subject}} <script id="csoj-manifest">{{manifest_json}}</script>',
            'is_active': 'on',
        })
        r_html = c_sa.get(reverse('lms:library_create_handler', args=['html_ai']))
        self.assertEqual(r_html.status_code, 200)
        self.assertContains(r_html, 'CUSTOM_HTML_AI')
        self.assertContains(r_html, '\\u003c/script\\u003e')
        self.assertContains(r_html, 'Sửa mẫu Prompt')

        # 4) Live preview API & custom prompt create/delete lifecycle
        r_prev = c_sa.post(
            reverse('lms:ai_prompt_preview_api'),
            data=json.dumps({'code': 'html_ai_resource', 'template_body': 'Xin chào {{subject}} - {{max_score}}đ'}),
            content_type='application/json',
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.json()['preview'], 'Xin chào Tin học (TIN) - 10đ')

        r_create = c_sa.post(reverse('lms:ai_prompt_create'), {
            'code': 'custom_tin10_demo',
            'title': 'Prompt mẫu Tin 10',
            'category': 'custom',
            'template_body': 'Soạn bài thực hành {{topic}}',
        })
        self.assertEqual(r_create.status_code, 302)
        self.assertTrue(AiPromptTemplate.objects.filter(code='custom_tin10_demo', is_system=False).exists())

        c_sa.post(reverse('lms:ai_prompt_edit', args=['custom_tin10_demo']), {'action': 'delete'})
        self.assertFalse(AiPromptTemplate.objects.filter(code='custom_tin10_demo').exists())
