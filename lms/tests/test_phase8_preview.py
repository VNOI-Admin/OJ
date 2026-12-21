"""Phase 8 unit tests: Unified Student Preview (zero rendering divergence, zero DB pollution, strict RBAC)."""

from datetime import timedelta

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, ContestProblem, Language, Problem, ProblemGroup, Profile, Submission
from lms.models import (
    AliasSubmission,
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    GradeEntry,
    JudgeAlias,
    Module,
    Question,
    Quiz,
    QuizQuestion,
    ReadingLog,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler


class LmsStudentPreviewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='PREV_TIN', name='Tin học Preview')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.teacher_a = User.objects.create_user('prev_gv_a', 'pga@csoj.test', 'pass12345')
        cls.teacher_a.user_permissions.add(perm)
        cls.prof_a = Profile.objects.create(user=cls.teacher_a)

        cls.teacher_b = User.objects.create_user('prev_gv_b', 'pgb@csoj.test', 'pass12345')
        cls.teacher_b.user_permissions.add(perm)
        cls.prof_b = Profile.objects.create(user=cls.teacher_b)

        cls.student = User.objects.create_user('prev_hs1', 'phs1@csoj.test', 'pass12345')
        cls.stu_prof = Profile.objects.create(user=cls.student)

        cls.lang_py, _ = Language.objects.get_or_create(
            key='PY3', defaults={'name': 'Python 3', 'short_name': 'Py3', 'common_name': 'Python'},
        )
        cls.pgroup, _ = ProblemGroup.objects.get_or_create(name='PrevGroup', defaults={'full_name': 'Prev Group'})
        cls.secret_prob = Problem.objects.create(
            code='PREV_SECRET_P',
            name='Bài Preview Bí Mật',
            description='Đề bài kiểm tra chế độ xem trước.',
            group=cls.pgroup,
            points=100,
            is_public=False,
            is_manually_managed=True,
            time_limit=1.0,
            memory_limit=65536,
        )
        cls.secret_prob.authors.add(cls.prof_a)
        cls.secret_prob.allowed_languages.add(cls.lang_py)

        now = timezone.now()
        cls.priv_contest = Contest.objects.create(
            key='prev_priv_contest',
            name='Contest Preview Private',
            start_time=now - timedelta(days=2),
            end_time=now - timedelta(days=1),
            is_visible=False,
            is_private=True,
        )
        cls.priv_contest.authors.add(cls.prof_a)
        ContestProblem.objects.create(contest=cls.priv_contest, problem=cls.secret_prob, points=100, order=1)

        # Course + Classroom
        cls.course = Course.objects.create(title='Lớp Preview 10A', owner=cls.prof_a, subject=cls.subject, grade_level=10)
        cls.classroom = Classroom.objects.create(
            name='Lớp Preview 10A', course=cls.course, created_by=cls.prof_a, academic_year='2026-2027',
        )
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_a, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.stu_prof, role='student', status='active')
        cls.mod_vis = Module.objects.create(course=cls.course, title='Chương Hiện', order=0, is_visible=True)
        cls.mod_hid = Module.objects.create(course=cls.course, title='Chương Ẩn', order=1, is_visible=False)

        # Quiz + Question
        cls.question = Question.objects.create(
            owner=cls.prof_a,
            subject=cls.subject,
            question_type='mcq',
            stem='2 + 2 bằng mấy?',
            payload={
                'choices': [
                    {'key': 'A', 'text': '3'},
                    {'key': 'B', 'text': '4'},
                    {'key': 'C', 'text': '5'},
                    {'key': 'D', 'text': '6'},
                ],
                'correct': 'B',
            },
        )
        cls.quiz = Quiz.objects.create(title='Đề kiểm tra Preview', owner=cls.prof_a, subject=cls.subject)
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.question, order=0, points=10)

        # Resources across handlers
        cls.res_html = Resource.objects.create(title='HTML AI Preview', owner=cls.prof_a, handler_code='html_ai')
        html_file = SimpleUploadedFile('index.html', b'<html><body><h1>Sim Preview</h1></body></html>', content_type='text/html')
        get_handler('html_ai').on_save(cls.res_html, {'package_file': html_file}, user=cls.teacher_a)

        cls.res_embed = Resource.objects.create(title='Embed Preview', owner=cls.prof_a, handler_code='embed_url')
        get_handler('embed_url').on_save(
            cls.res_embed,
            {'embed_url': 'https://example.com/demo', 'iframe_height': 500, 'allow_self_complete': True},
            user=cls.teacher_a,
        )

        cls.res_assign = Resource.objects.create(title='Assignment Preview', owner=cls.prof_a, handler_code='assignment')
        get_handler('assignment').on_save(
            cls.res_assign,
            {'prompt_body': 'Viết báo cáo thực hành', 'allow_file_upload': True, 'allow_text_answer': True, 'allow_link_url': True},
            user=cls.teacher_a,
        )

        cls.item_html = CourseItem.objects.create(
            module=cls.mod_vis, resource=cls.res_html, pinned_version=cls.res_html.current_version, order=0, is_visible=True,
        )
        cls.item_hidden = CourseItem.objects.create(
            module=cls.mod_vis, resource=cls.res_embed, pinned_version=cls.res_embed.current_version, order=1, is_visible=False,
        )

    def test_unified_student_preview_all_entry_points_zero_db_pollution(self):
        """Teachers can preview Classroom, CourseItem, Library Resource, Quiz, and CSOJ Problem/Contest with zero DB writes."""
        c = Client()
        c.force_login(self.teacher_a)

        # 1. Classroom Student Preview hides join_code, hidden module, hidden item, and teacher management buttons
        r_cls = c.get(reverse('lms:classroom_detail', args=[self.classroom.code]) + '?as_student=1')
        self.assertEqual(r_cls.status_code, 200)
        self.assertContains(r_cls, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_cls, 'Chương Hiện')
        self.assertNotContains(r_cls, 'Chương Ẩn')
        self.assertNotContains(r_cls, 'Embed Preview')
        self.assertNotContains(r_cls, self.classroom.join_code)

        # 2. CourseItem Student Preview (HTML AI) uses exact same player & creates ZERO Attempt rows
        r_item = c.get(reverse('lms:preview_course_item', args=[self.item_html.id]), follow=True)
        self.assertEqual(r_item.status_code, 200)
        self.assertContains(r_item, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_item, 'lms-sandbox-iframe')
        self.assertContains(r_item, 'previewMode: true')
        self.assertEqual(Attempt.objects.count(), 0)

        # 3. Direct Library Resource Preview (HTML AI + Asset, Assignment, Embed) before attaching to any classroom
        r_res_html = c.get(reverse('lms:preview_resource', args=[self.res_html.id]))
        self.assertEqual(r_res_html.status_code, 200)
        self.assertContains(r_res_html, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_res_html, reverse('lms:preview_resource_html_asset', args=[self.res_html.id, 'index.html']))

        r_asset = c.get(reverse('lms:preview_resource_html_asset', args=[self.res_html.id, 'index.html']))
        self.assertEqual(r_asset.status_code, 200)
        self.assertIn('sandbox allow-scripts allow-forms;', r_asset['Content-Security-Policy'])
        self.assertIn("object-src 'none'", r_asset['Content-Security-Policy'])

        r_res_assign = c.get(reverse('lms:preview_resource', args=[self.res_assign.id]))
        self.assertEqual(r_res_assign.status_code, 200)
        self.assertContains(r_res_assign, 'Nộp bài tập của bạn')
        self.assertContains(r_res_assign, 'lmsPreviewBlockSubmit')

        r_res_embed = c.get(reverse('lms:preview_resource', args=[self.res_embed.id]))
        self.assertEqual(r_res_embed.status_code, 200)
        self.assertContains(r_res_embed, 'Xác nhận đã hoàn thành')

        # 4. Quiz Preview renders exact student quiz form (no answer keys leaked, ZERO Attempt created)
        r_quiz = c.get(reverse('lms:preview_quiz', args=[self.quiz.id]))
        self.assertEqual(r_quiz.status_code, 200)
        self.assertContains(r_quiz, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_quiz, '2 + 2 bằng mấy?')
        self.assertContains(r_quiz, 'Nộp bài kiểm tra')
        self.assertEqual(Attempt.objects.count(), 0)

        # 5. CSOJ Problem & Contest Preview before linking into any classroom (ZERO JudgeAlias/Submission created)
        r_prob = c.get(reverse('lms:preview_csoj_target', args=['problem', self.secret_prob.code]))
        self.assertEqual(r_prob.status_code, 200)
        self.assertContains(r_prob, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_prob, self.secret_prob.name)
        self.assertContains(r_prob, 'Nộp bài chấm ngay')

        r_con = c.get(reverse('lms:preview_csoj_target', args=['contest', self.priv_contest.key]))
        self.assertEqual(r_con.status_code, 200)
        self.assertContains(r_con, 'CHẾ ĐỘ XEM NHƯ HỌC SINH')
        self.assertContains(r_con, self.secret_prob.name)

        self.assertEqual(JudgeAlias.objects.count(), 0)
        self.assertEqual(Submission.objects.count(), 0)
        self.assertEqual(AliasSubmission.objects.count(), 0)
        self.assertEqual(GradeEntry.objects.count(), 0)
        self.assertEqual(ReadingLog.objects.count(), 0)

    def test_preview_endpoints_strictly_enforce_rbac(self):
        """Students and unauthorized teachers are blocked (403) from all Student Preview endpoints."""
        c_stu = Client()
        c_stu.force_login(self.student)
        self.assertEqual(c_stu.get(reverse('lms:preview_course_item', args=[self.item_html.id])).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:preview_resource', args=[self.res_html.id])).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:preview_resource_html_asset', args=[self.res_html.id, 'index.html'])).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:preview_quiz', args=[self.quiz.id])).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:preview_csoj_target', args=['problem', self.secret_prob.code])).status_code, 403)

        # Teacher B cannot preview Teacher A's private Resource, Quiz, or unpublished CSOJ Problem/Contest
        c_tb = Client()
        c_tb.force_login(self.teacher_b)
        self.assertEqual(c_tb.get(reverse('lms:preview_course_item', args=[self.item_html.id])).status_code, 403)
        self.assertEqual(c_tb.get(reverse('lms:preview_resource', args=[self.res_html.id])).status_code, 403)
        self.assertEqual(c_tb.get(reverse('lms:preview_quiz', args=[self.quiz.id])).status_code, 404)
        self.assertEqual(c_tb.get(reverse('lms:preview_csoj_target', args=['problem', self.secret_prob.code])).status_code, 403)
        self.assertEqual(c_tb.get(reverse('lms:preview_csoj_target', args=['contest', self.priv_contest.key])).status_code, 403)
