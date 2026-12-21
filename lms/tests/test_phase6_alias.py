"""Phase 6 unit tests: LMS JudgeAlias for unpublished Problems & private/ended Contests (Zero-Touch Core)."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import (
    Contest,
    ContestParticipation,
    ContestProblem,
    Language,
    Organization,
    Problem,
    ProblemGroup,
    Profile,
    Submission,
    SubmissionTestCase,
)
from lms.models import (
    AliasSubmission,
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Department,
    DepartmentMembership,
    GradeEntry,
    JudgeAlias,
    Module,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.blueprint import clone_blueprint_to_course
from lms.services.judge_alias import ensure_judge_alias, reconcile_alias_grades


class LmsJudgeAliasTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject_tin = Subject.objects.create(code='TIN_ALIAS', name='Tin học Alias')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        # Teacher A (owns/authors secret CSOJ problem & private contest)
        cls.teacher_a = User.objects.create_user('gv_alias_a', 'gva@csoj.test', 'pass12345')
        cls.teacher_a.user_permissions.add(perm)
        cls.teacher_a_profile = Profile.objects.create(user=cls.teacher_a)

        # Teacher B (another LMS teacher with NO access to Teacher A's secret CSOJ objects)
        cls.teacher_b = User.objects.create_user('gv_alias_b', 'gvb@csoj.test', 'pass12345')
        cls.teacher_b.user_permissions.add(perm)
        cls.teacher_b_profile = Profile.objects.create(user=cls.teacher_b)

        # Students
        cls.student_a1 = User.objects.create_user('hs_alias_a1', 'a1@csoj.test', 'pass12345')
        cls.student_a1_profile = Profile.objects.create(user=cls.student_a1)

        cls.student_a2 = User.objects.create_user('hs_alias_a2', 'a2@csoj.test', 'pass12345')
        cls.student_a2_profile = Profile.objects.create(user=cls.student_a2)

        cls.outsider = User.objects.create_user('hs_alias_out', 'out@csoj.test', 'pass12345')
        cls.outsider_profile = Profile.objects.create(user=cls.outsider)

        cls.org = Organization.objects.create(name='NTMK Alias', slug='ntmk-alias', short_name='NTMKA')
        cls.dept = Department.objects.create(name='Tổ Tin Alias', slug='to-tin-alias', organization=cls.org)
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.teacher_a_profile, role='head')
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.teacher_b_profile, role='member')

        # Languages & ProblemGroup
        cls.lang_py, _ = Language.objects.get_or_create(
            key='PY3', defaults={'name': 'Python 3', 'short_name': 'Py3', 'common_name': 'Python', 'ace': 'python'},
        )
        cls.lang_cpp, _ = Language.objects.get_or_create(
            key='CPP17', defaults={'name': 'C++17', 'short_name': 'C++17', 'common_name': 'C++', 'ace': 'c_cpp'},
        )
        cls.prob_group, _ = ProblemGroup.objects.get_or_create(
            name='AliasGroup', defaults={'full_name': 'Alias Group'},
        )

        # Secret UNPUBLISHED problem (is_public=False) authored by Teacher A
        cls.secret_problem = Problem.objects.create(
            code='SECRET_PROB_1',
            name='Bài toán bí mật chưa public',
            description='Tính tổng $a + b$ trong bài ẩn.',
            group=cls.prob_group,
            points=100,
            partial=True,
            is_public=False,
            is_manually_managed=True,
            time_limit=1.0,
            memory_limit=65536,
        )
        cls.secret_problem.authors.add(cls.teacher_a_profile)
        cls.secret_problem.allowed_languages.add(cls.lang_py, cls.lang_cpp)

        # Second secret unpublished problem for Contest
        cls.secret_problem_2 = Problem.objects.create(
            code='SECRET_PROB_2',
            name='Bài toán bí mật số 2',
            description='Tìm hiệu $a - b$.',
            group=cls.prob_group,
            points=100,
            partial=True,
            is_public=False,
            is_manually_managed=True,
            time_limit=1.0,
            memory_limit=65536,
        )
        cls.secret_problem_2.authors.add(cls.teacher_a_profile)
        cls.secret_problem_2.allowed_languages.add(cls.lang_py, cls.lang_cpp)

        # Private, ALREADY ENDED Contest on CSOJ authored by Teacher A
        now = timezone.now()
        cls.ended_start = now - timedelta(days=10)
        cls.ended_end = now - timedelta(days=9)
        cls.private_contest = Contest.objects.create(
            key='secret_ended_contest',
            name='Kỳ thi Private đã kết thúc trên CSOJ',
            start_time=cls.ended_start,
            end_time=cls.ended_end,
            is_visible=False,
            is_private=True,
        )
        cls.private_contest.authors.add(cls.teacher_a_profile)
        ContestProblem.objects.create(contest=cls.private_contest, problem=cls.secret_problem, points=100, order=1)
        ContestProblem.objects.create(contest=cls.private_contest, problem=cls.secret_problem_2, points=100, order=2)

    def _make_classroom(self, name, teacher_profile, students=()):
        course = Course.objects.create(title=name, owner=teacher_profile, subject=self.subject_tin, grade_level=11)
        classroom = Classroom.objects.create(
            name=name, course=course, department=self.dept, organization=self.org,
            academic_year='2026-2027', created_by=teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=classroom, profile=teacher_profile, role='teacher', status='active')
        for sp in students:
            ClassEnrollment.objects.create(classroom=classroom, profile=sp, role='student', status='active')
        mod = Module.objects.create(course=course, title='Chương 1', order=0)
        return classroom, mod

    @patch.object(Submission, 'judge')
    def test_unpublished_problem_alias_full_flow_without_mutating_csoj_core(self, mock_judge):
        """Linking unpublished Problem auto-creates Alias, lets enrolled student view/submit/grade, never mutates is_public."""
        classroom, mod = self._make_classroom(
            'Lớp Alias 11A1', self.teacher_a_profile,
            students=[self.student_a1_profile, self.student_a2_profile],
        )

        # 1. Teacher A links unpublished problem via Course Builder
        c_teacher = Client()
        c_teacher.force_login(self.teacher_a)
        resp = c_teacher.post(reverse('lms:item_link_csoj', args=[classroom.course.id]), {
            'kind': 'problem',
            'code': self.secret_problem.code,
            'module_id': mod.id,
        })
        self.assertEqual(resp.status_code, 302)

        item = CourseItem.objects.get(module=mod)
        alias = JudgeAlias.objects.get(course_item=item)
        self.assertEqual(alias.target_type, 'problem')
        self.assertEqual(alias.problem_id, self.secret_problem.id)

        # Core Problem MUST stay unpublished
        self.secret_problem.refresh_from_db()
        self.assertFalse(self.secret_problem.is_public)

        # 2. Enrolled student views statement & submits code directly via LMS Alias
        c_stu1 = Client()
        c_stu1.force_login(self.student_a1)
        play_resp = c_stu1.get(reverse('lms:alias_entry', args=[alias.alias_slug]))
        self.assertEqual(play_resp.status_code, 200)
        self.assertContains(play_resp, self.secret_problem.name)

        sub_resp = c_stu1.post(reverse('lms:alias_submit', args=[alias.alias_slug]), {
            'language': self.lang_py.key,
            'source': 'print(sum(map(int, input().split())))',
        })
        self.assertEqual(sub_resp.status_code, 302)

        asub = AliasSubmission.objects.get(alias=alias, profile=self.student_a1_profile)
        sub = asub.submission
        self.assertTrue(mock_judge.called)
        self.assertEqual(sub.problem_id, self.secret_problem.id)
        self.assertEqual(sub.source.source, 'print(sum(map(int, input().split())))')

        # 3. Simulate CSOJ judge completing grading (75/100) -> signal updates GradeEntry
        sub.status = 'D'
        sub.result = 'WA'
        sub.points = 75.0
        sub.save()

        ge = GradeEntry.objects.get(course_item=item, profile=self.student_a1_profile)
        self.assertEqual(ge.final_score, Decimal('7.50'))
        self.assertEqual(ge.detail.get('via_alias'), alias.alias_slug)

        # Simulate rejudge to AC (100/100) -> idempotent update, no duplicates
        sub.result = 'AC'
        sub.points = 100.0
        sub.save()
        SubmissionTestCase.objects.create(
            submission=sub, case=1, status='AC', points=100, total=100,
            feedback='Secret Judge Feedback XYZ',
        )
        self.assertEqual(GradeEntry.objects.filter(course_item=item, profile=self.student_a1_profile).count(), 1)
        ge.refresh_from_db()
        self.assertEqual(ge.final_score, Decimal('10.00'))

        # 4. Submission detail respects show_testcase_details ('verdict_only' hides feedback, 'full' shows it, 'none' hides tests)
        detail_url = reverse('lms:alias_submission_detail', args=[alias.alias_slug, sub.id])
        r_verdict = c_stu1.get(detail_url)
        self.assertEqual(r_verdict.status_code, 200)
        self.assertContains(r_verdict, '#1')
        self.assertNotContains(r_verdict, 'Secret Judge Feedback XYZ')

        alias.show_testcase_details = 'full'
        alias.save(update_fields=['show_testcase_details'])
        r_full = c_stu1.get(detail_url)
        self.assertContains(r_full, 'Secret Judge Feedback XYZ')

        alias.show_testcase_details = 'none'
        alias.save(update_fields=['show_testcase_details'])
        r_none = c_stu1.get(detail_url)
        self.assertNotContains(r_none, 'Secret Judge Feedback XYZ')

        # 5. Cross-student IDOR & outsider blocked
        c_stu2 = Client()
        c_stu2.force_login(self.student_a2)
        self.assertEqual(c_stu2.get(detail_url).status_code, 403)

        c_out = Client()
        c_out.force_login(self.outsider)
        self.assertEqual(c_out.get(reverse('lms:alias_entry', args=[alias.alias_slug])).status_code, 403)
        self.assertEqual(c_out.post(reverse('lms:alias_submit', args=[alias.alias_slug]), {
            'language': self.lang_py.key, 'source': 'print(1)',
        }).status_code, 403)

        # 6. Teacher deactivates Alias directly in LMS -> student blocked, core Problem still untouched
        cfg_resp = c_teacher.post(reverse('lms:alias_config_update', args=[alias.alias_slug]), {
            'show_testcase_details': 'verdict_only',
            'max_submissions_per_problem': '2',
        })
        self.assertEqual(cfg_resp.status_code, 302)
        alias.refresh_from_db()
        self.assertFalse(alias.is_active)
        self.assertEqual(c_stu1.get(reverse('lms:alias_entry', args=[alias.alias_slug])).status_code, 403)

        self.secret_problem.refresh_from_db()
        self.assertFalse(self.secret_problem.is_public)

    @patch.object(Submission, 'judge')
    def test_private_ended_contest_alias_isolated_per_classroom_with_timer_and_scoreboard(self, mock_judge):
        """Private ended CSOJ Contest works independently across 2 classes with own timer/scoreboard & zero core mutation."""
        cls_a, mod_a = self._make_classroom('Lớp Thi A', self.teacher_a_profile, students=[self.student_a1_profile])
        cls_b, mod_b = self._make_classroom('Lớp Thi B', self.teacher_a_profile, students=[self.student_a2_profile])

        c_teacher = Client()
        c_teacher.force_login(self.teacher_a)
        c_teacher.post(reverse('lms:item_link_csoj', args=[cls_a.course.id]), {
            'kind': 'contest', 'code': self.private_contest.key, 'module_id': mod_a.id,
        })
        c_teacher.post(reverse('lms:item_link_csoj', args=[cls_b.course.id]), {
            'kind': 'contest', 'code': self.private_contest.key, 'module_id': mod_b.id,
        })

        item_a = CourseItem.objects.get(module=mod_a)
        item_b = CourseItem.objects.get(module=mod_b)
        alias_a = JudgeAlias.objects.get(course_item=item_a)
        alias_b = JudgeAlias.objects.get(course_item=item_b)
        self.assertNotEqual(alias_a.alias_slug, alias_b.alias_slug)

        # Verify core Contest is 100% untouched (still private, still ended, 0 private_contestants added!)
        self.private_contest.refresh_from_db()
        self.assertTrue(self.private_contest.is_private)
        self.assertFalse(self.private_contest.is_visible)
        self.assertEqual(self.private_contest.start_time, self.ended_start)
        self.assertEqual(self.private_contest.end_time, self.ended_end)
        self.assertEqual(self.private_contest.private_contestants.count(), 0)

        # Configure 30-minute timer & max 2 submissions/problem on Class A ONLY
        item_a.config = {'time_limit_minutes': 30, 'max_attempts': 1}
        item_a.save(update_fields=['config'])
        alias_a.max_submissions_per_problem = 2
        alias_a.save(update_fields=['max_submissions_per_problem'])

        # Student A1 cannot view contest problem statement before starting timed Attempt
        c_stu1 = Client()
        c_stu1.force_login(self.student_a1)
        prob1_url = reverse('lms:alias_contest_problem', args=[alias_a.alias_slug, self.secret_problem.code])
        self.assertEqual(c_stu1.get(prob1_url).status_code, 302)

        # Student A1 starts timed Attempt
        self.assertEqual(c_stu1.post(reverse('lms:alias_contest_start', args=[alias_a.alias_slug])).status_code, 302)
        attempt = Attempt.objects.get(course_item=item_a, profile=self.student_a1_profile)
        self.assertEqual(attempt.status, 'in_progress')
        self.assertIsNotNone(attempt.expires_at)

        # Now Student A1 can read unpublished problem inside ended private contest & submit
        r_p1 = c_stu1.get(prob1_url)
        self.assertEqual(r_p1.status_code, 200)
        self.assertContains(r_p1, self.secret_problem.name)

        submit_p1_url = reverse('lms:alias_contest_problem_submit', args=[alias_a.alias_slug, self.secret_problem.code])
        submit_p2_url = reverse('lms:alias_contest_problem_submit', args=[alias_a.alias_slug, self.secret_problem_2.code])

        c_stu1.post(submit_p1_url, {'language': self.lang_py.key, 'source': 'print(1+2)'})
        c_stu1.post(submit_p2_url, {'language': self.lang_py.key, 'source': 'print(1-2)'})

        # Grade Problem 1 = AC (100/100), Problem 2 = WA (40/100) -> IOI total 140/200 -> 7.00/10.00
        asub1 = AliasSubmission.objects.get(alias=alias_a, problem=self.secret_problem)
        asub1.submission.status = 'D'
        asub1.submission.result = 'AC'
        asub1.submission.points = 100.0
        asub1.submission.save()

        asub2 = AliasSubmission.objects.get(alias=alias_a, problem=self.secret_problem_2)
        asub2.submission.status = 'D'
        asub2.submission.result = 'WA'
        asub2.submission.points = 40.0
        asub2.submission.save()

        ge_a = GradeEntry.objects.get(course_item=item_a, profile=self.student_a1_profile)
        self.assertEqual(ge_a.raw_score, Decimal('140.00'))
        self.assertEqual(ge_a.final_score, Decimal('7.00'))

        # Classroom B is completely isolated and NO core ContestParticipation was ever created
        self.assertFalse(GradeEntry.objects.filter(course_item=item_b).exists())
        self.assertEqual(ContestParticipation.objects.filter(contest=self.private_contest).count(), 0)

        # Scoreboard for Class A renders properly
        sb_resp = c_stu1.get(reverse('lms:alias_scoreboard', args=[alias_a.alias_slug]))
        self.assertEqual(sb_resp.status_code, 200)
        self.assertContains(sb_resp, '140.00')

        # Switch Class A Alias to ICPC mode & reconcile -> 1/2 AC = 5.00/10.00
        alias_a.contest_scoring_mode = 'icpc'
        alias_a.save(update_fields=['contest_scoring_mode'])
        reconcile_alias_grades(alias_a)
        ge_a.refresh_from_db()
        self.assertEqual(ge_a.raw_score, Decimal('1.00'))
        self.assertEqual(ge_a.final_score, Decimal('5.00'))

        # Enforce max_submissions_per_problem (2nd succeeds, 3rd rejected)
        c_stu1.post(submit_p1_url, {'language': self.lang_py.key, 'source': 'print(2)'})
        self.assertEqual(AliasSubmission.objects.filter(alias=alias_a, problem=self.secret_problem).count(), 2)
        c_stu1.post(submit_p1_url, {'language': self.lang_py.key, 'source': 'print(3)'})
        self.assertEqual(AliasSubmission.objects.filter(alias=alias_a, problem=self.secret_problem).count(), 2)

        # Enforce server-side timer expiry on Contest Alias submission
        attempt.expires_at = timezone.now() - timedelta(seconds=30)
        attempt.save(update_fields=['expires_at'])
        c_stu1.post(submit_p2_url, {'language': self.lang_py.key, 'source': 'print(99)'})
        self.assertEqual(AliasSubmission.objects.filter(alias=alias_a, problem=self.secret_problem_2).count(), 1)
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, 'expired')

    def test_teacher_authorization_guard_and_blueprint_alias_provisioning(self):
        """Unauthorized teacher cannot alias someone else's unpublished Problem; Blueprint clone creates fresh Aliases."""
        # Teacher B has NO CSOJ permission on Teacher A's unpublished secret_problem
        cls_b, mod_b = self._make_classroom('Lớp GV B', self.teacher_b_profile)
        c_tb = Client()
        c_tb.force_login(self.teacher_b)

        # Lookup API must NOT expose Teacher A's unpublished problem to Teacher B
        lk = c_tb.get(reverse('lms:lookup_problems'), {'q': 'SECRET_PROB_1'})
        self.assertEqual(lk.status_code, 200)
        self.assertEqual(lk.json()['options'], [])

        # Direct POST to link unauthorized secret problem -> 403 Forbidden
        link_resp = c_tb.post(reverse('lms:item_link_csoj', args=[cls_b.course.id]), {
            'kind': 'problem', 'code': self.secret_problem.code, 'module_id': mod_b.id,
        })
        self.assertEqual(link_resp.status_code, 403)
        self.assertEqual(CourseItem.objects.filter(module=mod_b).count(), 0)

        # Blueprint cloning automatically creates isolated JudgeAlias for cloned items
        bp = Course.objects.create(
            title='Blueprint Alias', owner=self.teacher_a_profile,
            subject=self.subject_tin, is_blueprint=True,
        )
        bp_mod = Module.objects.create(course=bp, title='Ch1', order=0)
        res = Resource.objects.create(
            title='Bài bí mật', owner=self.teacher_a_profile,
            subject=self.subject_tin, handler_code='vnoj_problem',
        )
        ver = get_handler('vnoj_problem').on_save(res, {'problem_code': self.secret_problem.code}, user=self.teacher_a)
        bp_item = CourseItem.objects.create(module=bp_mod, resource=res, pinned_version=ver, order=0)
        bp_alias = ensure_judge_alias(bp_item)

        target_cls, _ = self._make_classroom('Lớp Clone', self.teacher_a_profile)
        clone_blueprint_to_course(bp, target_cls.course)
        cloned_item = CourseItem.objects.get(module__course=target_cls.course)
        cloned_alias = JudgeAlias.objects.get(course_item=cloned_item)
        self.assertNotEqual(cloned_alias.alias_slug, bp_alias.alias_slug)
        self.assertEqual(cloned_alias.problem_id, self.secret_problem.id)
