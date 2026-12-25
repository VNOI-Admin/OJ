"""Phase 7 comprehensive security & RBAC hardening regression tests (JudgeAlias, Backend APIs, Frontend visibility)."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import (
    Contest,
    ContestProblem,
    Language,
    Organization,
    Problem,
    ProblemGroup,
    Profile,
    Submission,
    SubmissionSource,
    SubmissionTestCase,
)
from lms.models import (
    AliasSubmission,
    Attempt,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    Course,
    CourseItem,
    Department,
    DepartmentMembership,
    Module,
    PeerReviewAssignment,
    PeerReviewConfig,
    Prerequisite,
    Quiz,
    Resource,
    Rubric,
    Subject,
)
from lms.resources.handlers.quiz import QuizResourceForm
from lms.resources.registry import get_handler
from lms.services.blueprint import clone_blueprint_to_course
from lms.services.judge_alias import ensure_judge_alias


class LmsSecurityAuditTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='SEC_TIN', name='Tin học Bảo mật')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        # Teacher A (owns secret problem, secret contest, private quiz, private rubric)
        cls.teacher_a = User.objects.create_user('sec_gv_a', 'sec_a@csoj.test', 'pass12345')
        cls.teacher_a.user_permissions.add(perm)
        cls.profile_a = Profile.objects.create(user=cls.teacher_a)

        # Teacher B (even has is_staff=True, but NO judge.see_private_problem / judge.edit_all_problem!)
        cls.teacher_b = User.objects.create_user('sec_gv_b', 'sec_b@csoj.test', 'pass12345', is_staff=True)
        cls.teacher_b.user_permissions.add(perm)
        cls.profile_b = Profile.objects.create(user=cls.teacher_b)

        # Non-teacher user accidentally linked to DepartmentMembership (must NOT escalate to teacher!)
        cls.teacher_c = User.objects.create_user('sec_gv_c', 'sec_c@csoj.test', 'pass12345')
        cls.profile_c = Profile.objects.create(user=cls.teacher_c)

        # Students
        cls.stu1 = User.objects.create_user('sec_hs1', 'hs1@csoj.test', 'pass12345')
        cls.stu1_prof = Profile.objects.create(user=cls.stu1)

        cls.stu2 = User.objects.create_user('sec_hs2', 'hs2@csoj.test', 'pass12345')
        cls.stu2_prof = Profile.objects.create(user=cls.stu2)

        cls.outsider = User.objects.create_user('sec_out', 'out@csoj.test', 'pass12345')
        cls.outsider_prof = Profile.objects.create(user=cls.outsider)

        cls.org_a = Organization.objects.create(name='Org A', slug='sec-org-a', short_name='ORGA')
        cls.org_a.admins.add(cls.profile_a)
        cls.org_b = Organization.objects.create(name='Org B', slug='sec-org-b', short_name='ORGB')
        cls.org_b.admins.add(cls.profile_b)

        cls.dept_a = Department.objects.create(name='Tổ A', slug='sec-dept-a', organization=cls.org_a)
        DepartmentMembership.objects.create(department=cls.dept_a, profile=cls.profile_a, role='head')
        DepartmentMembership.objects.create(department=cls.dept_a, profile=cls.profile_c, role='head')

        cls.lang_py, _ = Language.objects.get_or_create(
            key='PY3', defaults={'name': 'Python 3', 'short_name': 'Py3', 'common_name': 'Python'},
        )
        cls.pgroup, _ = ProblemGroup.objects.get_or_create(name='SecGroup', defaults={'full_name': 'Sec Group'})

        # Teacher A's unpublished secret Problem
        cls.secret_prob = Problem.objects.create(
            code='SEC_HIDDEN_P1',
            name='Bài bí mật GV A',
            description='Đề bí mật chỉ GV A có quyền.',
            group=cls.pgroup,
            points=100,
            is_public=False,
            is_manually_managed=True,
            time_limit=1.0,
            memory_limit=65536,
        )
        cls.secret_prob.authors.add(cls.profile_a)
        cls.secret_prob.allowed_languages.add(cls.lang_py)

        # Teacher A's private Contest where Teacher B was only a contestant (NOT author/curator/tester!)
        now = timezone.now()
        cls.secret_contest = Contest.objects.create(
            key='sec_priv_contest_a',
            name='Contest mật GV A',
            start_time=now - timedelta(days=5),
            end_time=now - timedelta(days=4),
            is_visible=False,
            is_private=True,
        )
        cls.secret_contest.authors.add(cls.profile_a)
        cls.secret_contest.private_contestants.add(cls.profile_b)
        ContestProblem.objects.create(contest=cls.secret_contest, problem=cls.secret_prob, points=100, order=1)

    def _make_class(self, name, teacher_prof, students=()):
        course = Course.objects.create(title=name, owner=teacher_prof, subject=self.subject, grade_level=11)
        cls = Classroom.objects.create(
            name=name, course=course, created_by=teacher_prof, academic_year='2026-2027',
        )
        ClassEnrollment.objects.create(classroom=cls, profile=teacher_prof, role='teacher', status='active')
        for sp in students:
            ClassEnrollment.objects.create(classroom=cls, profile=sp, role='student', status='active')
        mod = Module.objects.create(course=course, title='Ch 1', order=0)
        return cls, mod

    def test_cross_teacher_alias_escalation_blocked_even_with_is_staff_or_shared_library_or_blueprint(self):
        """Teacher B (even is_staff=True / private_contestant) cannot alias Teacher A's secret Problem/Contest via any path."""
        cls_a, mod_a = self._make_class('Lớp A', self.profile_a, students=[self.stu1_prof, self.stu2_prof])
        cls_b, mod_b = self._make_class('Lớp B', self.profile_b, students=[self.outsider_prof])

        c_b = Client()
        c_b.force_login(self.teacher_b)

        # 1. Direct CSOJ linking blocked for BOTH unpublished Problem & private Contest (even though teacher_b is_staff & contestant!)
        self.assertEqual(
            c_b.post(reverse('lms:item_link_csoj', args=[cls_b.course.id]), {
                'kind': 'problem', 'code': self.secret_prob.code, 'module_id': mod_b.id,
            }).status_code,
            403,
        )
        self.assertEqual(
            c_b.post(reverse('lms:item_link_csoj', args=[cls_b.course.id]), {
                'kind': 'contest', 'code': self.secret_contest.key, 'module_id': mod_b.id,
            }).status_code,
            403,
        )
        # Lookup APIs must NOT leak secret problem or private contest to Teacher B
        self.assertEqual(c_b.get(reverse('lms:lookup_problems'), {'q': 'SEC_HIDDEN_P1'}).json()['options'], [])
        self.assertEqual(c_b.get(reverse('lms:lookup_contests'), {'q': 'sec_priv_contest_a'}).json()['options'], [])

        # 2. Indirect Library / Fork / Blueprint escalation blocked even if Teacher A shared resource public_teachers
        shared_res = Resource.objects.create(
            title='Bài mật lỡ share', owner=self.profile_a, subject=self.subject,
            handler_code='vnoj_problem', share_scope='public_teachers',
        )
        ver = get_handler('vnoj_problem').on_save(shared_res, {'problem_code': self.secret_prob.code}, user=self.teacher_a)

        # Teacher B cannot attach from Library into Class B
        self.assertEqual(
            c_b.post(reverse('lms:item_add_from_library', args=[cls_b.course.id]), {
                'resource_id': shared_res.id, 'module_id': mod_b.id,
            }).status_code,
            403,
        )
        # Teacher B cannot fork it
        self.assertEqual(c_b.post(reverse('lms:library_fork', args=[shared_res.id])).status_code, 403)

        # Blueprint containing secret problem -> cloning as Teacher B SKIPS secret problem (0 items cloned)
        bp = Course.objects.create(
            title='BP Shared', owner=self.profile_a, subject=self.subject,
            is_blueprint=True, share_scope='public_teachers',
        )
        bp_mod = Module.objects.create(course=bp, title='Ch BP', order=0)
        CourseItem.objects.create(module=bp_mod, resource=shared_res, pinned_version=ver, order=0)

        cloned_count = clone_blueprint_to_course(bp, cls_b.course, acting_user=self.teacher_b)
        self.assertEqual(cloned_count, 0)
        self.assertEqual(CourseItem.objects.filter(module__course=cls_b.course).count(), 0)

        # 3. Teacher B cannot view Teacher A's classroom Alias or students' code; even as TA cannot see hidden judge feedback
        item_a = CourseItem.objects.create(module=mod_a, resource=shared_res, pinned_version=ver, order=0)
        alias_a = ensure_judge_alias(item_a, created_by=self.profile_a)
        sub = Submission.objects.create(user=self.stu1_prof, problem=self.secret_prob, language=self.lang_py, status='D', result='WA', points=50)
        SubmissionSource.objects.create(submission=sub, source='print("secret student code")')
        SubmissionTestCase.objects.create(submission=sub, case=1, status='WA', points=0, total=100, feedback='HIDDEN_JUDGE_SECRET_42')
        AliasSubmission.objects.create(alias=alias_a, profile=self.stu1_prof, problem=self.secret_prob, submission=sub)

        detail_url = reverse('lms:alias_submission_detail', args=[alias_a.alias_slug, sub.id])
        self.assertEqual(c_b.get(reverse('lms:alias_entry', args=[alias_a.alias_slug])).status_code, 403)
        self.assertEqual(c_b.get(detail_url).status_code, 403)

        # Even if Teacher B is added as TA in Class A, Teacher B MUST NOT see hidden judge feedback of Teacher A's unpublished problem
        ClassEnrollment.objects.create(classroom=cls_a, profile=self.profile_b, role='ta', status='active')
        r_ta = c_b.get(detail_url)
        self.assertEqual(r_ta.status_code, 200)
        self.assertNotContains(r_ta, 'HIDDEN_JUDGE_SECRET_42')

        # Whereas Teacher A (author of the problem) DOES see full feedback
        c_a = Client()
        c_a.force_login(self.teacher_a)
        r_owner = c_a.get(detail_url)
        self.assertEqual(r_owner.status_code, 200)
        self.assertContains(r_owner, 'HIDDEN_JUDGE_SECRET_42')

    def test_quiz_ownership_prerequisite_gating_and_cross_class_idor_blocked(self):
        """Quiz theft, direct API prereq/open_at bypass, removed student submit, gradebook/roster/peer IDOR are all blocked."""
        cls_a, mod_a = self._make_class('Lớp Secure A', self.profile_a, students=[self.stu1_prof, self.stu2_prof])

        # 1. Quiz isolation: Teacher B cannot see or attach Teacher A's private Quiz
        quiz_a = Quiz.objects.create(title='Đề mật GV A', owner=self.profile_a, subject=self.subject)
        form_b = QuizResourceForm(user=self.teacher_b)
        self.assertFalse(form_b.fields['quiz'].queryset.filter(pk=quiz_a.id).exists())
        res_q = Resource.objects.create(title='Trộm đề', owner=self.profile_b, handler_code='quiz')
        with self.assertRaises(PermissionDenied):
            get_handler('quiz').on_save(res_q, {'quiz': quiz_a, 'time_limit_minutes': 30}, user=self.teacher_b)

        # 2. Direct API bypass of open_at & Prerequisite blocked
        res_embed = Resource.objects.create(
            title='Embed khóa', owner=self.profile_a, handler_code='embed_url',
            config={'embed_url': 'https://example.com', 'allow_self_complete': True},
        )
        res_embed.create_new_version(payload={'embed_url': 'https://example.com'}, created_by=self.profile_a)
        item_future = CourseItem.objects.create(
            module=mod_a, resource=res_embed, pinned_version=res_embed.current_version,
            open_at=timezone.now() + timedelta(days=2), order=0,
        )
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)
        self.assertEqual(c_stu1.post(reverse('lms:api_embed_self_complete', args=[item_future.id])).status_code, 403)
        self.assertEqual(
            c_stu1.post(reverse('lms:api_reading_ping'), content_type='application/json', data={
                'course_item_id': item_future.id, 'current_page': 1, 'total_pages': 5,
            }).status_code,
            403,
        )

        # Prerequisite gate on assignment_submit_view
        res_asg = Resource.objects.create(title='Bài nộp sau', owner=self.profile_a, handler_code='assignment')
        res_asg.create_new_version(payload={'prompt_body': 'Làm bài'}, created_by=self.profile_a)
        item_locked = CourseItem.objects.create(
            module=mod_a, resource=res_asg, pinned_version=res_asg.current_version, order=1,
        )
        Prerequisite.objects.create(course_item=item_locked, required_item=item_future, rule_type='completed')
        self.assertEqual(
            c_stu1.post(reverse('lms:assignment_submit', args=[item_locked.id]), {'text_answer': 'hack'}).status_code,
            403,
        )

        # 3. Removed student blocked from submitting an already-opened Attempt
        item_open = CourseItem.objects.create(
            module=mod_a, resource=res_embed, pinned_version=res_embed.current_version, order=2,
        )
        att = Attempt.objects.create(course_item=item_open, profile=self.stu1_prof, status='in_progress')
        ClassEnrollment.objects.filter(classroom=cls_a, profile=self.stu1_prof).update(status='removed')
        self.assertEqual(
            c_stu1.post(reverse('lms:api_attempt_submit', args=[att.id]), content_type='application/json', data={
                'attemptToken': att.attempt_token, 'score': 10, 'maxScore': 10,
            }).status_code,
            403,
        )
        # Restore stu1 for remaining checks
        ClassEnrollment.objects.filter(classroom=cls_a, profile=self.stu1_prof).update(status='active')

        # 4. Cross-class IDOR blocked in Gradebook Override, Roster Group/Org Sync, PeerReview Rubric & Reassign
        c_a = Client()
        c_a.force_login(self.teacher_a)

        # Gradebook override with non-enrolled student -> 403
        self.assertEqual(
            c_a.post(reverse('lms:gradebook_override', args=[cls_a.code]), {
                'course_item_id': item_open.id, 'profile_id': self.outsider_prof.id, 'override_score': '9.5',
            }).status_code,
            403,
        )
        # Sync from unauthorized Organization -> 403
        self.assertEqual(
            c_a.post(reverse('lms:classroom_roster', args=[cls_a.code]), {
                'action': 'sync_org', 'organization_id': self.org_b.id,
            }).status_code,
            403,
        )
        # Create ClassGroup silently strips non-enrolled member_ids
        c_a.post(reverse('lms:classroom_roster', args=[cls_a.code]), {
            'action': 'create_group', 'group_name': 'Nhóm 1',
            'member_ids': [str(self.stu1_prof.id), str(self.outsider_prof.id)],
        })
        grp = ClassGroup.objects.get(classroom=cls_a, name='Nhóm 1')
        self.assertEqual(list(grp.members.values_list('id', flat=True)), [self.stu1_prof.id])

        # PeerReview: cannot attach Teacher B's private Rubric -> 403
        priv_rubric_b = Rubric.objects.create(title='Rubric mật GV B', owner=self.profile_b, share_scope='private')
        self.assertEqual(
            c_a.post(reverse('lms:peer_review_manage', args=[item_locked.id]), {
                'action': 'save_config', 'rubric_id': priv_rubric_b.id, 'is_enabled': 'on',
            }).status_code,
            403,
        )
        # PeerReview: cannot reassign reviewer to outsider -> 403
        PeerReviewConfig.objects.get_or_create(course_item=item_locked)
        sub_att = Attempt.objects.create(course_item=item_locked, profile=self.stu1_prof, status='submitted')
        asg = PeerReviewAssignment.objects.create(
            course_item=item_locked, submission_attempt=sub_att, reviewer=self.stu2_prof, anonymous_label='Bài #1',
        )
        self.assertEqual(
            c_a.post(reverse('lms:peer_review_manage', args=[item_locked.id]), {
                'action': 'reassign', 'assignment_id': asg.id, 'new_reviewer_id': self.outsider_prof.id,
            }).status_code,
            403,
        )

    def test_frontend_rbac_hides_join_code_and_syncs_teacher_nav(self):
        """Frontend hides classroom join_code & teacher nav from students and blocks DeptMembership escalation."""
        cls_a, _ = self._make_class('Lớp UI RBAC', self.profile_a, students=[self.stu1_prof])
        cls_b, _ = self._make_class('Lớp B có GV A làm HS', self.profile_b, students=[self.profile_a])

        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_stu = c_stu.get(reverse('lms:classroom_detail', args=[cls_a.code]))
        self.assertEqual(r_stu.status_code, 200)
        self.assertNotContains(r_stu, cls_a.join_code)
        self.assertNotContains(r_stu, 'Kho học liệu')
        self.assertNotContains(r_stu, 'Danh mục LMS')
        self.assertNotContains(r_stu, 'Nhập / Xuất')

        c_ta = Client()
        c_ta.force_login(self.teacher_a)
        r_ta = c_ta.get(reverse('lms:classroom_detail', args=[cls_a.code]))
        self.assertEqual(r_ta.status_code, 200)
        # Join code is masked by default in initial HTML (anti-projector leak); revealed only via staff-only API!
        self.assertNotContains(r_ta, cls_a.join_code)
        reveal_url = reverse('lms:classroom_reveal_join_code', args=[cls_a.code])
        self.assertContains(r_ta, reveal_url)
        self.assertContains(r_ta, 'Kho học liệu')
        self.assertContains(r_ta, 'Danh mục LMS')

        # Dashboard & Roster ALSO mask join_code by default
        r_dash = c_ta.get(reverse('lms:dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        self.assertNotContains(r_dash, cls_a.join_code)
        self.assertContains(r_dash, reveal_url)

        r_roster = c_ta.get(reverse('lms:classroom_roster', args=[cls_a.code]))
        self.assertEqual(r_roster.status_code, 200)
        self.assertNotContains(r_roster, cls_a.join_code)
        self.assertContains(r_roster, reveal_url)

        # Reveal endpoint RBAC: teacher of cls_a gets 200 + join_code; student & teacher of other class get 403!
        r_rev_ok = c_ta.get(reveal_url)
        self.assertEqual(r_rev_ok.status_code, 200)
        self.assertEqual(r_rev_ok.json().get('join_code'), cls_a.join_code)
        self.assertEqual(c_stu.get(reveal_url).status_code, 403)
        self.assertEqual(c_ta.get(reverse('lms:classroom_reveal_join_code', args=[cls_b.code])).status_code, 403)

        # In classroom_list, Teacher A sees Builder/Gradebook for cls_a, NOT for cls_b where Teacher A is a student
        r_list = c_ta.get(reverse('lms:classroom_list'))
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, reverse('lms:course_builder', args=[cls_a.course_id]))
        self.assertNotContains(r_list, reverse('lms:course_builder', args=[cls_b.course_id]))
        self.assertNotContains(r_list, reverse('lms:classroom_gradebook', args=[cls_b.code]))

        # Non-teacher user linked to DepartmentMembership (even role='head') MUST NOT gain teacher access!
        c_tc = Client()
        c_tc.force_login(self.teacher_c)
        r_tc = c_tc.get(reverse('lms:dashboard'))
        self.assertEqual(r_tc.status_code, 200)
        self.assertNotContains(r_tc, 'Kho học liệu')
        self.assertNotContains(r_tc, 'Danh mục LMS')
        self.assertNotContains(r_tc, 'Nhập / Xuất')
        self.assertEqual(c_tc.get(reverse('lms:library_list')).status_code, 403)
        self.assertEqual(c_tc.get(reverse('lms:organization_hub')).status_code, 403)
        self.assertEqual(c_tc.get(reverse('lms:department_edit', args=[self.dept_a.id])).status_code, 403)
        self.assertEqual(c_tc.get(reverse('lms:data_exchange_hub')).status_code, 403)
        self.assertEqual(c_tc.get(reverse('lms:open_manage_dashboard')).status_code, 403)

        # Department add_member rejects student accounts, and teacher lookup excludes students
        c_ta.post(reverse('lms:department_add_member', args=[self.dept_a.id]), {
            'username': self.stu1.username, 'role': 'member',
        })
        self.assertFalse(DepartmentMembership.objects.filter(department=self.dept_a, profile=self.stu1_prof).exists())

        r_lkp = c_ta.get(reverse('lms:lookup_users'), {'role': 'teacher', 'q': 'sec_'})
        self.assertEqual(r_lkp.status_code, 200)
        ids = [o['id'] for o in r_lkp.json()['options']]
        self.assertIn(self.teacher_a.username, ids)
        self.assertNotIn(self.stu1.username, ids)
        self.assertNotIn(self.teacher_c.username, ids)

        # Removed student cannot self-rejoin via join_code
        ClassEnrollment.objects.filter(classroom=cls_a, profile=self.stu1_prof).update(status='removed')
        c_stu.post(reverse('lms:classroom_join'), {'join_code': cls_a.join_code})
        enr = ClassEnrollment.objects.get(classroom=cls_a, profile=self.stu1_prof)
        self.assertEqual(enr.status, 'removed')

        # Non-owner teacher POST to public Rubric returns 403
        pub_rb = Rubric.objects.create(title='Pub Rubric', owner=self.profile_a, share_scope='public_teachers')
        c_tb = Client()
        c_tb.force_login(self.teacher_b)
        self.assertEqual(
            c_tb.post(reverse('lms:rubric_detail', args=[pub_rb.id]), {'action': 'edit_rubric', 'title': 'Hacked'}).status_code,
            403,
        )

    def test_lms_only_teacher_group_grants_lms_but_not_csoj_or_admin(self):
        """Dedicated 'Giáo viên LMS' group gives full LMS teacher access with ZERO CSOJ core or LMS Admin permissions."""
        from lms.management.commands.lms_setup import LMS_TEACHER_GROUP_NAME, ensure_lms_teacher_group
        from lms.permissions import is_lms_admin, is_lms_teacher

        grp, _created, perms = ensure_lms_teacher_group()
        self.assertEqual(grp.name, LMS_TEACHER_GROUP_NAME)
        self.assertEqual({p.codename for p in perms}, {'create_course', 'manage_library'})

        lms_gv = User.objects.create_user('gv_lms_only', 'gvlms@test.local', 'pass1234')
        Profile.objects.create(user=lms_gv)
        lms_gv.groups.add(grp)

        self.assertTrue(is_lms_teacher(lms_gv))
        self.assertFalse(is_lms_admin(lms_gv))
        self.assertFalse(lms_gv.is_staff)
        self.assertFalse(lms_gv.has_perm('judge.change_problem'))
        self.assertFalse(lms_gv.has_perm('judge.change_contest'))
        self.assertFalse(lms_gv.has_perm('auth.change_user'))
        self.assertFalse(lms_gv.has_perm('lms.manage_department'))

        c = Client()
        c.force_login(lms_gv)
        for url_name in (
            'lms:dashboard',
            'lms:classroom_list',
            'lms:library_list',
            'lms:question_bank_list',
            'lms:quiz_list',
            'lms:assessment_hub',
            'lms:open_manage_dashboard',
            'lms:rubric_list',
        ):
            self.assertEqual(c.get(reverse(url_name)).status_code, 200, f'Expected 200 for {url_name}')

        # Super Admin / LMS Admin endpoints remain strictly blocked (403)
        self.assertEqual(c.get(reverse('lms:ai_prompt_list')).status_code, 403)
        self.assertEqual(c.get(reverse('lms:ide_runner_settings')).status_code, 403)

        # Executive Dashboard renders teacher KPIs & 4 SVG chart containers (no anti-cheat alert leak on homepage)
        r_dash_t = c.get(reverse('lms:dashboard'))
        self.assertEqual(r_dash_t.status_code, 200)
        self.assertContains(r_dash_t, 'dash-chart-activity')
        self.assertContains(r_dash_t, 'dash-chart-scores')
        self.assertContains(r_dash_t, 'lms_dashboard_charts.js')
        self.assertNotContains(r_dash_t, 'Cảnh báo chống gian lận gần đây')

        # Student Dashboard renders personal progress ring & 7d chart WITHOUT teacher system KPIs
        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_dash_s = c_stu.get(reverse('lms:dashboard'))
        self.assertEqual(r_dash_s.status_code, 200)
        self.assertContains(r_dash_s, 'dash-stu-ring')
        self.assertContains(r_dash_s, 'dash-stu-chart-activity')
        self.assertNotContains(r_dash_s, 'dash-chart-activity')
        self.assertNotContains(r_dash_s, 'Hàng đợi chờ chấm')


