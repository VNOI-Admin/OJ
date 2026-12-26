"""Unit tests for Catalog CRUD, Official vs Personal Topic isolation & deduplication, Inline Quick-Add APIs, and Entity Edit/Publish-v2 flows."""

from decimal import Decimal
import json

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile
from lms.models import (
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Department,
    DepartmentMembership,
    Module,
    Question,
    Quiz,
    Resource,
    ResourceTag,
    Rubric,
    RubricCriterion,
    Subject,
    Topic,
)
from lms.permissions import visible_topics_queryset
from lms.resources.registry import get_handler


class LmsCatalogCrudAndQuickAddTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='TIN5', name='Tin học 5')
        perm_course = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        perm_dept = Permission.objects.get(content_type__app_label='lms', codename='manage_department')

        cls.admin_user = User.objects.create_user('lms_admin', 'adm@csoj.test', 'pass12345')
        cls.admin_user.user_permissions.add(perm_course, perm_dept)
        cls.admin_profile = Profile.objects.create(user=cls.admin_user)

        cls.gv1_user = User.objects.create_user('gv_mot', 'gv1@csoj.test', 'pass12345')
        cls.gv1_user.user_permissions.add(perm_course)
        cls.gv1_profile = Profile.objects.create(user=cls.gv1_user)

        cls.gv2_user = User.objects.create_user('gv_hai', 'gv2@csoj.test', 'pass12345')
        cls.gv2_user.user_permissions.add(perm_course)
        cls.gv2_profile = Profile.objects.create(user=cls.gv2_user)

        cls.student_user = User.objects.create_user('hs_cat', 'hsc@csoj.test', 'pass12345')
        cls.student_profile = Profile.objects.create(user=cls.student_user)

        cls.dept = Department.objects.create(name='Tổ Tin NTMK', slug='to-tin-ntmk-5')
        cls.dept.subjects.add(cls.subject)
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.admin_profile, role='head')
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.gv1_profile, role='member')

        cls.official_topic = Topic.objects.create(
            subject=cls.subject,
            name='Cấu trúc rẽ nhánh',
            grade_level=10,
            scope='official',
        )

    def test_topic_school_vs_personal_isolation_dedup_and_promote(self):
        gv1_client = Client()
        gv1_client.force_login(self.gv1_user)

        # 1. GV1 tries to quick-add a topic with same name as existing Official School topic (case/spaces differ)
        # -> MUST reuse official topic, NOT create a duplicate!
        r_dup = gv1_client.post(
            reverse('lms:api_quick_add_topic'),
            data=json.dumps({'name': '  cấu trúc   rẽ nhánh  ', 'subject_id': self.subject.id, 'grade_level': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_dup.status_code, 200)
        body_dup = r_dup.json()
        self.assertTrue(body_dup['ok'])
        self.assertFalse(body_dup['created'])
        self.assertTrue(body_dup['reused_official'])
        self.assertEqual(body_dup['id'], self.official_topic.id)

        # 2. GV1 quick-adds a genuinely new topic -> saved as personal (owned by gv1), isolated from gv2!
        r_new = gv1_client.post(
            reverse('lms:api_quick_add_topic'),
            data=json.dumps({'name': 'Chuyên đề QHĐ trên cây', 'subject_id': self.subject.id, 'grade_level': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_new.status_code, 200)
        body_new = r_new.json()
        self.assertTrue(body_new['created'])
        self.assertEqual(body_new['scope'], 'personal')
        personal_topic = Topic.objects.get(pk=body_new['id'])

        # GV1 sees official + own personal; GV2 sees official ONLY (not GV1's personal topic!)
        self.assertTrue(visible_topics_queryset(self.gv1_user).filter(pk=personal_topic.id).exists())
        self.assertFalse(visible_topics_queryset(self.gv2_user).filter(pk=personal_topic.id).exists())
        self.assertTrue(visible_topics_queryset(self.gv2_user).filter(pk=self.official_topic.id).exists())

        # 3. Student gets 403 on quick-add APIs
        s_client = Client()
        s_client.force_login(self.student_user)
        self.assertEqual(
            s_client.post(reverse('lms:api_quick_add_topic'), data='{}', content_type='application/json').status_code,
            403,
        )

        # 4. Admin promotes GV1's personal topic to Official -> now GV2 sees it too!
        adm_client = Client()
        adm_client.force_login(self.admin_user)
        resp_prom = adm_client.post(reverse('lms:topic_promote', args=[personal_topic.id]))
        self.assertEqual(resp_prom.status_code, 302)
        personal_topic.refresh_from_db()
        self.assertEqual(personal_topic.scope, 'official')
        self.assertIsNone(personal_topic.owner_id)
        self.assertTrue(visible_topics_queryset(self.gv2_user).filter(pk=personal_topic.id).exists())

    def test_quick_add_tag_and_rubric_apis(self):
        gv_client = Client()
        gv_client.force_login(self.gv1_user)

        # Tag quick-add & dedup
        r1 = gv_client.post(
            reverse('lms:api_quick_add_tag'),
            data=json.dumps({'name': 'HSG Quoc Gia'}),
            content_type='application/json',
        )
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()['created'])

        r2 = gv_client.post(
            reverse('lms:api_quick_add_tag'),
            data=json.dumps({'name': 'hsg quoc gia'}),
            content_type='application/json',
        )
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()['created'])
        self.assertEqual(r1.json()['id'], r2.json()['id'])

        # Rubric quick-add with inline criteria
        r_rb = gv_client.post(
            reverse('lms:api_quick_add_rubric'),
            data=json.dumps({
                'title': 'Rubric Nhanh Demo',
                'subject_id': self.subject.id,
                'criteria_lines': 'Thuật toán | 6\nTrình bày | 4',
            }),
            content_type='application/json',
        )
        self.assertEqual(r_rb.status_code, 200)
        rb_data = r_rb.json()
        self.assertEqual(rb_data['criteria_count'], 2)
        rb = Rubric.objects.get(pk=rb_data['id'])
        self.assertEqual(rb.total_max_points(), Decimal('10.00'))

    def test_full_edit_archive_and_publish_v2_ui_flows(self):
        adm_client = Client()
        adm_client.force_login(self.admin_user)

        # Edit Subject & Department & Tag
        self.assertEqual(adm_client.get(reverse('lms:subject_edit', args=[self.subject.id])).status_code, 200)
        self.assertEqual(adm_client.get(reverse('lms:department_edit', args=[self.dept.id])).status_code, 200)
        tag = ResourceTag.objects.create(name='CT2018-Test', is_official=True)
        self.assertEqual(adm_client.get(reverse('lms:tag_edit', args=[tag.id])).status_code, 200)

        # Edit Resource & Publish v2 while Classroom stays locked on v1!
        res = Resource.objects.create(title='Embed v1', owner=self.admin_profile, handler_code='embed_url')
        v1 = get_handler('embed_url').on_save(
            res, {'embed_url': 'https://example.com/v1', 'allow_self_complete': True}, user=self.admin_user,
        )
        course = Course.objects.create(title='Lớp Edit', owner=self.admin_profile, subject=self.subject, grade_level=10)
        cls = Classroom.objects.create(name='10A-Edit', course=course, created_by=self.admin_profile)
        ClassEnrollment.objects.create(classroom=cls, profile=self.admin_profile, role='teacher', status='active')
        mod = Module.objects.create(course=course, title='Chương cũ')
        ci = CourseItem.objects.create(module=mod, resource=res)
        self.assertEqual(ci.pinned_version_id, v1.id)

        # POST library_edit with publish_new_version=on
        resp_edit = adm_client.post(
            reverse('lms:library_edit', args=[res.id]),
            {
                'title': 'Embed v2 Updated',
                'description': 'Mô tả mới',
                'grade_level': 10,
                'share_scope': 'private',
                'tags_text': 'CT2018',
                'publish_new_version': 'on',
                'embed_url': 'https://example.com/v2',
                'iframe_height': 620,
                'allow_self_complete': 'on',
            },
        )
        self.assertEqual(resp_edit.status_code, 302)
        res.refresh_from_db()
        ci.refresh_from_db()
        self.assertEqual(res.title, 'Embed v2 Updated')
        self.assertEqual(res.current_version.version_number, 2)
        self.assertEqual(ci.pinned_version_id, v1.id)
        self.assertTrue(ci.has_newer_version)

        # Edit Module, Classroom edit + archive, Question archive, Rubric & Criterion edit
        adm_client.post(reverse('lms:module_edit', args=[mod.id]), {'title': 'Chương mới', 'is_visible': '1'})
        mod.refresh_from_db()
        self.assertEqual(mod.title, 'Chương mới')

        self.assertEqual(adm_client.get(reverse('lms:classroom_edit', args=[cls.code])).status_code, 200)
        adm_client.post(reverse('lms:classroom_archive', args=[cls.code]))
        cls.refresh_from_db()
        self.assertTrue(cls.is_archived)

        q = Question.objects.create(owner=self.admin_profile, question_type='short_answer', stem='2+2?', payload={'accepted_answers': ['4']})
        adm_client.post(reverse('lms:question_archive', args=[q.id]))
        q.refresh_from_db()
        self.assertTrue(q.is_archived)

        rb = Rubric.objects.create(title='RB Old', owner=self.admin_profile)
        crit = RubricCriterion.objects.create(rubric=rb, title='Crit Old', max_points=Decimal('5.00'))
        adm_client.post(
            reverse('lms:rubric_detail', args=[rb.id]),
            {'action': 'edit_rubric', 'title': 'RB New', 'description': '', 'share_scope': 'private'},
        )
        adm_client.post(
            reverse('lms:rubric_detail', args=[rb.id]),
            {'action': 'edit_criterion', 'criterion_id': crit.id, 'title': 'Crit New', 'description': 'OK', 'max_points': '6.00'},
        )
        rb.refresh_from_db()
        crit.refresh_from_db()
        self.assertEqual(rb.title, 'RB New')
        self.assertEqual(crit.title, 'Crit New')
        self.assertEqual(crit.max_points, Decimal('6.00'))

        # Safe quiz delete
        qz = Quiz.objects.create(title='Quiz Temp', owner=self.admin_profile)
        adm_client.post(reverse('lms:quiz_delete', args=[qz.id]))
        self.assertFalse(Quiz.objects.filter(pk=qz.id).exists())

    def test_reusable_searchable_select_widget_and_lookup_apis(self):
        from judge.models import Contest, Problem, ProblemGroup
        from django.utils import timezone
        from datetime import timedelta
        from lms.forms import ResourceMetaForm

        pg, _ = ProblemGroup.objects.get_or_create(name='Uncategorized', defaults={'full_name': 'Uncategorized'})
        Problem.objects.create(
            code='LOOK_PROB', name='Bài tìm kiếm nhị phân', group=pg, points=10,
            is_public=True, time_limit=1.0, memory_limit=65536,
        )
        now = timezone.now()
        Contest.objects.create(
            key='look_ct', name='Kỳ thi thử HSG', start_time=now, end_time=now + timedelta(hours=2), is_visible=True,
        )
        Question.objects.create(
            owner=self.gv1_profile, subject=self.subject, topic=self.official_topic,
            question_type='short_answer', stem='Tìm ước chung lớn nhất của 12 và 18',
            payload={'accepted_answers': ['6']},
        )

        # Widget renders reusable data-lms-select + optgroup
        form = ResourceMetaForm(topics_qs=visible_topics_queryset(self.gv1_user))
        html = form.as_p()
        self.assertIn('data-lms-select="1"', html)
        self.assertIn('data-remote-url="/lms/api/lookup/topics/"', html)
        self.assertIn('Chuẩn Trường / Tổ chuyên môn', html)

        gv_client = Client()
        gv_client.force_login(self.gv1_user)

        # Vietnamese diacritic-insensitive topic lookup ("re nhanh" matches "Cấu trúc rẽ nhánh")
        r_top = gv_client.get(reverse('lms:lookup_topics') + f'?q=re+nhanh&subject={self.subject.id}')
        self.assertEqual(r_top.status_code, 200)
        groups = r_top.json()['groups']
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['options'][0]['id'], str(self.official_topic.id))

        # Problem, Contest, User & Question lookup APIs
        r_prob = gv_client.get(reverse('lms:lookup_problems') + '?q=LOOK_PROB')
        self.assertEqual(r_prob.status_code, 200)
        self.assertEqual(len(r_prob.json()['options']), 1)

        r_ct = gv_client.get(reverse('lms:lookup_contests') + '?q=look_ct')
        self.assertEqual(r_ct.status_code, 200)
        self.assertEqual(len(r_ct.json()['options']), 1)

        r_usr = gv_client.get(reverse('lms:lookup_users') + '?q=gv_mot')
        self.assertEqual(r_usr.status_code, 200)
        self.assertTrue(any(o['id'] == 'gv_mot' for o in r_usr.json()['options']))

        r_q = gv_client.get(reverse('lms:lookup_questions') + '?q=uoc+chung')
        self.assertEqual(r_q.status_code, 200)
        self.assertEqual(len(r_q.json()['questions']), 1)

        # Student gets 403 on teacher lookup APIs
        s_client = Client()
        s_client.force_login(self.student_user)
        for name in ('lms:lookup_topics', 'lms:lookup_problems', 'lms:lookup_contests', 'lms:lookup_users', 'lms:lookup_questions'):
            self.assertEqual(s_client.get(reverse(name)).status_code, 403)

    def test_edit_views_parity_and_live_review_sections(self):
        """Verify create/edit field parity and embedded live review panels across Library, Question, Module, and Rubric."""
        from lms.models import Course, Module, Rubric

        c = Client()
        c.force_login(self.admin_user)

        # 1. Embed URL edit renders normalized YouTube live preview + Preview as Student button
        res_yt = Resource.objects.create(title='Video Edit Test', owner=self.admin_profile, handler_code='embed_url')
        get_handler('embed_url').on_save(
            res_yt, {'embed_url': 'https://youtu.be/tQPBNt5zdeg', 'iframe_height': 500, 'allow_self_complete': True},
            user=self.admin_user,
        )
        r_emb = c.get(reverse('lms:library_edit', args=[res_yt.id]))
        self.assertEqual(r_emb.status_code, 200)
        self.assertContains(r_emb, 'Xem trước như học sinh')
        self.assertContains(r_emb, 'https://www.youtube.com/embed/tQPBNt5zdeg?rel=0')
        self.assertContains(r_emb, 'id="lms-edit-embed-iframe"')

        # 2. Interactive Lesson edit renders Live HTML Preview + Fullscreen controls
        res_il = Resource.objects.create(title='Slide Demo Edit', owner=self.admin_profile, handler_code='interactive_lesson')
        get_handler('interactive_lesson').on_save(
            res_il, {'lesson_mode': 'html_demo', 'html_source': '<h1>Demo</h1>', 'markdown_body': 'Note'},
            user=self.admin_user,
        )
        r_il = c.get(reverse('lms:library_edit', args=[res_il.id]))
        self.assertEqual(r_il.status_code, 200)
        self.assertContains(r_il, 'id="lms-il-preview-iframe"')
        self.assertContains(r_il, 'Xem trước trực tiếp Slide / Demo HTML')

        # 3. Question edit renders shared_departments & Live Student-View Question Preview
        q = Question.objects.create(
            owner=self.admin_profile, subject=self.subject, question_type='mcq',
            stem='Câu hỏi $x^2 = 4$', share_scope='department',
            payload={'choices': [{'key': 'A', 'text': '2'}], 'correct': 'A'},
        )
        q.shared_departments.set([self.dept])
        r_qe = c.get(reverse('lms:question_edit', args=[q.id]))
        self.assertEqual(r_qe.status_code, 200)
        self.assertContains(r_qe, 'name="shared_departments"')
        self.assertContains(r_qe, 'id="qf-live-preview-box"')
        self.assertContains(r_qe, 'Xem trước câu hỏi hoàn chỉnh')

        # 4. Module edit persists description alongside title & is_visible
        course = Course.objects.create(title='Khóa Module Edit', owner=self.admin_profile, subject=self.subject)
        mod = Module.objects.create(course=course, title='Chương cũ', description='Mô tả cũ', is_visible=True)
        r_me = c.post(
            reverse('lms:module_edit', args=[mod.id]),
            {'title': 'Chương mới', 'description': 'Mô tả **mới**', 'is_visible': '1'},
        )
        self.assertEqual(r_me.status_code, 302)
        mod.refresh_from_db()
        self.assertEqual(mod.title, 'Chương mới')
        self.assertEqual(mod.description, 'Mô tả **mới**')

        # 5. Rubric edit persists shared_departments
        rb = Rubric.objects.create(title='Rubric Edit Test', owner=self.admin_profile, share_scope='private')
        r_rbe = c.post(
            reverse('lms:rubric_detail', args=[rb.id]),
            {
                'action': 'edit_rubric',
                'title': 'Rubric Tổ Tin',
                'description': 'Mô tả',
                'share_scope': 'department',
                'shared_departments_present': '1',
                'shared_departments': [str(self.dept.id)],
            },
        )
        self.assertEqual(r_rbe.status_code, 302)
        rb.refresh_from_db()
        self.assertEqual(rb.share_scope, 'department')
        self.assertEqual(list(rb.shared_departments.values_list('id', flat=True)), [self.dept.id])
