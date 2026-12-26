"""Phase 1 unit tests: RBAC/IDOR, Resource version locking & delete guard, Prerequisites, Blueprint clone, VNOJ Sync."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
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
)
from lms.models import (
    ClassEnrollment,
    ClassGroup,
    Classroom,
    Course,
    CourseItem,
    Department,
    DepartmentMembership,
    GradeEntry,
    Module,
    Prerequisite,
    PrerequisiteOverride,
    Resource,
    Subject,
    Topic,
)
from lms.permissions import can_access_course_item, can_view_resource, is_lms_teacher
from lms.resources.registry import get_handler
from lms.services.blueprint import clone_blueprint_to_course
from lms.services.enrollment import join_classroom_by_code, sync_students_from_organization
from lms.services.prerequisites import check_item_unlocked
from lms.services.sync_vnoj import reconcile_course_item, sync_contest_private_contestants


class LmsPhase1TestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject_tin = Subject.objects.create(code='TIN', name='Tin học')
        cls.topic_loop = Topic.objects.create(
            subject=cls.subject_tin, code='TIN10_LOOP', name='Cấu trúc lặp', grade_level=10,
        )

        # Users & Profiles
        cls.teacher_user = User.objects.create_user('gv_binh', 'gv@csoj.test', 'pass12345')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        cls.teacher_user.user_permissions.add(perm)
        cls.teacher_profile = Profile.objects.create(user=cls.teacher_user)

        cls.other_teacher_user = User.objects.create_user('gv_an', 'gvan@csoj.test', 'pass12345')
        cls.other_teacher_user.user_permissions.add(perm)
        cls.other_teacher_profile = Profile.objects.create(user=cls.other_teacher_user)

        cls.student1_user = User.objects.create_user('hs_1', 'hs1@csoj.test', 'pass12345')
        cls.student1_profile = Profile.objects.create(user=cls.student1_user)

        cls.student2_user = User.objects.create_user('hs_2', 'hs2@csoj.test', 'pass12345')
        cls.student2_profile = Profile.objects.create(user=cls.student2_user)

        cls.org = Organization.objects.create(name='Chuyên NTMK', slug='ntmk-test', short_name='NTMK')
        cls.org.admins.add(cls.teacher_profile)
        cls.student1_profile.organizations.add(cls.org)
        cls.student2_profile.organizations.add(cls.org)

        cls.dept = Department.objects.create(name='Tổ Tin học', slug='to-tin-test', organization=cls.org)
        cls.dept.subjects.add(cls.subject_tin)
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.teacher_profile, role='head')
        DepartmentMembership.objects.create(department=cls.dept, profile=cls.other_teacher_profile, role='member')

        # Judge Problem & Contest
        cls.lang, _ = Language.objects.get_or_create(
            key='PY3', defaults={'name': 'Python 3', 'short_name': 'Py3', 'common_name': 'Python'},
        )
        cls.prob_group, _ = ProblemGroup.objects.get_or_create(name='Uncategorized', defaults={'full_name': 'Uncategorized'})
        cls.problem = Problem.objects.create(
            code='TEST_APLB',
            name='A plus B',
            group=cls.prob_group,
            points=100,
            partial=True,
            is_public=True,
            time_limit=1.0,
            memory_limit=65536,
        )
        now = timezone.now()
        cls.contest = Contest.objects.create(
            key='test_contest_1',
            name='Test Contest 1',
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=2),
            is_visible=True,
            is_private=True,
        )
        cls.contest.authors.add(cls.teacher_profile)
        ContestProblem.objects.create(contest=cls.contest, problem=cls.problem, points=100, order=1)

    def _create_classroom(self, name='Lớp 10A1', owner=None):
        owner = owner or self.teacher_profile
        course = Course.objects.create(title=name, owner=owner, subject=self.subject_tin, grade_level=10)
        classroom = Classroom.objects.create(
            name=name, course=course, department=self.dept, organization=self.org,
            academic_year='2026-2027', created_by=owner,
        )
        ClassEnrollment.objects.create(classroom=classroom, profile=owner, role='teacher', status='active')
        return classroom

    def _create_problem_resource(self, owner=None, share_scope='department'):
        owner = owner or self.teacher_profile
        res = Resource.objects.create(
            title='Bài tập A+B',
            owner=owner,
            subject=self.subject_tin,
            topic=self.topic_loop,
            grade_level=10,
            handler_code='vnoj_problem',
            share_scope=share_scope,
        )
        if share_scope == 'department':
            res.shared_departments.add(self.dept)
        handler = get_handler('vnoj_problem')
        handler.on_save(res, {'problem_code': self.problem.code}, user=owner.user)
        return res

    def test_plugin_registry_autodiscovery(self):
        self.assertIsNotNone(get_handler('vnoj_problem'))
        self.assertIsNotNone(get_handler('vnoj_contest'))
        self.assertTrue(get_handler('vnoj_problem').supports_auto_grade)

    def test_rbac_department_isolation_and_cross_class_idor(self):
        # Students are never LMS teachers and cannot view Library resources directly
        self.assertTrue(is_lms_teacher(self.teacher_user))
        self.assertFalse(is_lms_teacher(self.student1_user))

        dept_res = self._create_problem_resource(share_scope='department')
        self.assertTrue(can_view_resource(self.teacher_user, dept_res))
        self.assertTrue(can_view_resource(self.other_teacher_user, dept_res))
        self.assertFalse(can_view_resource(self.student1_user, dept_res))

        # Cross-class IDOR protection
        cls_a = self._create_classroom('Lớp A')
        cls_b = self._create_classroom('Lớp B')
        ClassEnrollment.objects.create(classroom=cls_a, profile=self.student1_profile, role='student', status='active')
        ClassEnrollment.objects.create(classroom=cls_b, profile=self.student2_profile, role='student', status='active')

        mod_a = Module.objects.create(course=cls_a.course, title='Chương 1')
        item_a = CourseItem.objects.create(module=mod_a, resource=dept_res)

        self.assertTrue(can_access_course_item(self.student1_user, item_a))
        self.assertFalse(can_access_course_item(self.student2_user, item_a))

        # HTTP check: student2 gets 403 on class A item & class A detail
        client = Client()
        client.force_login(self.student2_user)
        resp_detail = client.get(reverse('lms:classroom_detail', args=[cls_a.code]))
        resp_play = client.get(reverse('lms:course_item_play', args=[item_a.id]))
        self.assertEqual(resp_detail.status_code, 403)
        self.assertEqual(resp_play.status_code, 403)

    def test_version_locking_and_hard_delete_protection(self):
        res = self._create_problem_resource()
        v1 = res.current_version
        cls_a = self._create_classroom('Lớp A')
        mod = Module.objects.create(course=cls_a.course, title='C1')
        item = CourseItem.objects.create(module=mod, resource=res)

        # Item is pinned to v1
        self.assertEqual(item.pinned_version_id, v1.id)
        self.assertFalse(item.has_newer_version)

        # Publish v2 -> item remains locked on v1 and flags newer version available
        v2 = res.create_new_version(payload={'problem_code': self.problem.code}, changelog='v2 update')
        item.refresh_from_db()
        self.assertEqual(item.pinned_version_id, v1.id)
        self.assertTrue(item.has_newer_version)
        self.assertEqual(res.current_version_id, v2.id)

        # Reverse reference count & hard-delete blocked while referenced
        stats = res.usage_stats()
        self.assertEqual(stats['classroom_count'], 1)
        self.assertEqual(stats['course_count'], 1)
        with self.assertRaises(ValidationError):
            res.delete()

        # Archive succeeds
        res.archive()
        self.assertTrue(res.is_archived)

    def test_blueprint_clone_preserves_canonical_resource_and_prerequisites(self):
        res1 = self._create_problem_resource()
        res2 = Resource.objects.create(
            title='Contest cuối chương', owner=self.teacher_profile, handler_code='vnoj_contest',
        )
        get_handler('vnoj_contest').on_save(res2, {'contest_key': self.contest.key}, user=self.teacher_user)

        bp = Course.objects.create(title='Khóa mẫu Tin 10', owner=self.teacher_profile, is_blueprint=True)
        bp_mod = Module.objects.create(course=bp, title='Chương 1')
        bp_i1 = CourseItem.objects.create(module=bp_mod, resource=res1, due_at=timezone.now())
        bp_i2 = CourseItem.objects.create(module=bp_mod, resource=res2, due_at=timezone.now())
        Prerequisite.objects.create(course_item=bp_i2, required_item=bp_i1, rule_type='min_score_pct', threshold=Decimal('70'))

        cls = self._create_classroom('10A2')
        cloned_count = clone_blueprint_to_course(bp, cls.course, clear_schedule=True)
        self.assertEqual(cloned_count, 2)

        cloned_items = list(CourseItem.objects.filter(module__course=cls.course).order_by('id'))
        # Same canonical Resource (not duplicated), schedule cleared
        self.assertEqual(cloned_items[0].resource_id, res1.id)
        self.assertEqual(cloned_items[1].resource_id, res2.id)
        self.assertIsNone(cloned_items[0].due_at)
        # Prerequisite remapped to cloned items
        prereq = cloned_items[1].prerequisites.first()
        self.assertIsNotNone(prereq)
        self.assertEqual(prereq.required_item_id, cloned_items[0].id)

        # Cycle detection blocks adding reverse prerequisite
        with self.assertRaises(ValidationError):
            Prerequisite.objects.create(course_item=cloned_items[0], required_item=cloned_items[1])

    def test_vnoj_submission_and_contest_signals_idempotent_with_rejudge(self):
        cls = self._create_classroom('Lớp Đội Tuyển')
        ClassEnrollment.objects.create(classroom=cls, profile=self.student1_profile, role='student', status='active')
        mod = Module.objects.create(course=cls.course, title='Tuần 1')

        # Problem item (max_score = 10, problem.points = 100)
        res_prob = self._create_problem_resource()
        item_prob = CourseItem.objects.create(module=mod, resource=res_prob, max_score=Decimal('10.00'))

        # Contest item
        res_contest = Resource.objects.create(
            title='Thi thử 1', owner=self.teacher_profile, handler_code='vnoj_contest',
        )
        get_handler('vnoj_contest').on_save(res_contest, {'contest_key': self.contest.key}, user=self.teacher_user)
        item_contest = CourseItem.objects.create(module=mod, resource=res_contest, max_score=Decimal('10.00'))

        # Sync private contestants
        sync_res = sync_contest_private_contestants(item_contest)
        self.assertEqual(sync_res['synced'], 1)
        self.assertTrue(self.contest.private_contestants.filter(pk=self.student1_profile.pk).exists())

        # Submission signal: 60/100 -> 6.00/10.00
        sub = Submission.objects.create(
            user=self.student1_profile,
            problem=self.problem,
            language=self.lang,
            status='D',
            result='WA',
            points=60.0,
        )
        entry = GradeEntry.objects.get(course_item=item_prob, profile=self.student1_profile)
        self.assertEqual(entry.final_score, Decimal('6.00'))
        self.assertEqual(GradeEntry.objects.filter(course_item=item_prob, profile=self.student1_profile).count(), 1)

        # Rejudge updates same GradeEntry idempotently (no duplicate rows): 100/100 -> 10.00/10.00
        sub.points = 100.0
        sub.result = 'AC'
        sub.save()
        entry.refresh_from_db()
        self.assertEqual(entry.final_score, Decimal('10.00'))
        self.assertEqual(GradeEntry.objects.filter(course_item=item_prob, profile=self.student1_profile).count(), 1)

        # ContestParticipation signal: spectating (-1) ignored, live (0) synced
        ContestParticipation.objects.create(
            contest=self.contest, user=self.student1_profile, virtual=-1, score=90.0,
        )
        self.assertFalse(GradeEntry.objects.filter(course_item=item_contest, profile=self.student1_profile).exists())

        part = ContestParticipation.objects.create(
            contest=self.contest, user=self.student1_profile, virtual=0, score=75.0,
        )
        c_entry = GradeEntry.objects.get(course_item=item_contest, profile=self.student1_profile)
        self.assertEqual(c_entry.final_score, Decimal('7.50'))

        # Manual reconcile stays idempotent
        synced_count = reconcile_course_item(item_contest)
        self.assertEqual(synced_count, 1)
        self.assertEqual(GradeEntry.objects.filter(course_item=item_contest, profile=self.student1_profile).count(), 1)

        # Disqualified zeroes score
        part.is_disqualified = True
        part.save()
        c_entry.refresh_from_db()
        self.assertEqual(c_entry.status, 'disqualified')
        self.assertEqual(c_entry.final_score, Decimal('0.00'))

    def test_enrollment_join_code_org_sync_and_prereq_override(self):
        cls = self._create_classroom('Lớp 10A3')
        joined_cls, _msg = join_classroom_by_code(self.student1_profile, cls.join_code)
        self.assertEqual(joined_cls.id, cls.id)
        self.assertTrue(ClassEnrollment.objects.filter(classroom=cls, profile=self.student1_profile, status='active').exists())

        org_sync = sync_students_from_organization(cls, self.org)
        # student1 already active (skipped), student2 newly added, teacher is org admin (excluded)
        self.assertEqual(org_sync['added'], 1)
        self.assertTrue(ClassEnrollment.objects.filter(classroom=cls, profile=self.student2_profile, status='active').exists())

        # Prerequisite unlock check & manual override
        res = self._create_problem_resource()
        mod = Module.objects.create(course=cls.course, title='C1')
        i1 = CourseItem.objects.create(module=mod, resource=res)
        i2 = CourseItem.objects.create(module=mod, resource=res)
        Prerequisite.objects.create(course_item=i2, required_item=i1, rule_type='completed')

        unlocked, unmet = check_item_unlocked(self.student1_profile, i2)
        self.assertFalse(unlocked)
        self.assertEqual(len(unmet), 1)

        PrerequisiteOverride.objects.create(
            course_item=i2, profile=self.student1_profile, unlocked_by=self.teacher_profile, reason='Học sinh chuyển lớp',
        )
        unlocked2, unmet2 = check_item_unlocked(self.student1_profile, i2)
        self.assertTrue(unlocked2)
        self.assertEqual(len(unmet2), 0)

    def test_jinja2_views_render_cleanly_for_teacher_and_student(self):
        cls = self._create_classroom('Lớp 10A4')
        ClassEnrollment.objects.create(classroom=cls, profile=self.student1_profile, role='student', status='active')
        res = self._create_problem_resource()
        mod = Module.objects.create(course=cls.course, title='Chương 1')
        item = CourseItem.objects.create(module=mod, resource=res)

        t_client = Client()
        t_client.force_login(self.teacher_user)
        for url in [
            reverse('lms:dashboard'),
            reverse('lms:classroom_list'),
            reverse('lms:classroom_detail', args=[cls.code]),
            reverse('lms:classroom_roster', args=[cls.code]),
            reverse('lms:course_builder', args=[cls.course_id]),
            reverse('lms:item_config_panel', args=[item.id]),
            reverse('lms:library_list'),
            reverse('lms:library_detail', args=[res.id]),
            reverse('lms:blueprint_list'),
            reverse('lms:organization_hub'),
            reverse('lms:course_item_play', args=[item.id]),
        ]:
            resp = t_client.get(url)
            self.assertEqual(resp.status_code, 200, f'Failed rendering {url}')

        # Student sees dashboard, classroom, player, but gets 403 on Library & Builder
        s_client = Client()
        s_client.force_login(self.student1_user)
        self.assertEqual(s_client.get(reverse('lms:dashboard')).status_code, 200)
        self.assertEqual(s_client.get(reverse('lms:classroom_detail', args=[cls.code])).status_code, 200)
        self.assertEqual(s_client.get(reverse('lms:course_item_play', args=[item.id])).status_code, 200)
        self.assertEqual(s_client.get(reverse('lms:library_list')).status_code, 403)
        self.assertEqual(s_client.get(reverse('lms:course_builder', args=[cls.course_id])).status_code, 403)

    def test_library_view_modes_group_and_all(self):
        r1 = self._create_problem_resource()
        r2 = Resource.objects.create(
            title='Video Bài giảng 1',
            owner=self.teacher_profile,
            subject=self.subject_tin,
            grade_level=11,
            handler_code='embed_url',
            share_scope='private',
        )
        t_client = Client()
        t_client.force_login(self.teacher_user)
        base = reverse('lms:library_list')
        for qs, expect_group in [
            ('', False),
            ('?all=1', False),
            ('?group=type', True),
            ('?group=subject', True),
            ('?group=topic', True),
        ]:
            resp = t_client.get(base + qs)
            self.assertEqual(resp.status_code, 200, f'Failed {qs}')
            html = resp.content.decode('utf-8')
            self.assertIn(r1.title, html)
            self.assertIn(r2.title, html)
            if expect_group:
                self.assertIn('lms-lib-group', html)
            else:
                self.assertNotIn('class="lms-lib-group"', html)
