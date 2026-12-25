"""Phase 18 Tests: Per-Assignment Group Tasks, Strict Absent Student Exclusion,
Representative Submission, Team Read Access (Anti-IDOR), Peer-Review Team Guard,
and Mandatory Teacher Post-Submission Audit -> Gradebook Sync.
"""

from decimal import Decimal
import json

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    Course,
    CourseItem,
    CourseItemGroup,
    CourseItemGroupMember,
    GradeEntry,
    GroupingSession,
    Module,
    PeerReviewAssignment,
    PeerReviewConfig,
    Resource,
    Rubric,
    RubricCriterion,
    Subject,
    WebProjectAsset,
)
from lms.services.grading import get_or_create_attempt, submit_attempt_score
from lms.services.group_tasks import (
    approve_group_attempt_grades,
    auto_split_item_groups,
    get_effective_absent_ids,
    import_groups_from_class_groups,
    import_groups_from_session,
    move_student_to_item_group,
    save_item_absent_ids,
)
from lms.services.peer_review import assign_peer_reviews


class LmsGroupTasksAndAuditTestCase(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user('gv_grp', 'gvgrp@csoj.test', 'pass1234', is_staff=True)
        self.teacher_profile = Profile.objects.create(user=self.teacher)

        self.students = []
        for i in range(1, 7):
            u = User.objects.create_user(
                f'hs_grp{i}', f'hsgrp{i}@csoj.test', 'pass1234',
                first_name=f'Em {i}', last_name='Nguyễn',
            )
            p = Profile.objects.create(user=u)
            self.students.append((u, p))

        self.outsider = User.objects.create_user('hs_grp_out', 'outgrp@csoj.test', 'pass1234')
        self.outsider_profile = Profile.objects.create(user=self.outsider)

        self.subject = Subject.objects.create(code='TIN18', name='Tin học 11')
        self.course = Course.objects.create(title='Dự án Nhóm Tin 11', owner=self.teacher_profile, subject=self.subject)
        self.classroom = Classroom.objects.create(
            code='GRP11A',
            name='Lớp 11A - Nhóm',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.teacher_profile, role='teacher', status='active')
        for _u, p in self.students:
            ClassEnrollment.objects.create(classroom=self.classroom, profile=p, role='student', status='active')

        self.module = Module.objects.create(course=self.course, title='Tuần 1: Làm việc nhóm', order=1)

        # Assignment resource + item
        self.res_asg = Resource.objects.create(
            title='Báo cáo thực hành Nhóm',
            owner=self.teacher_profile,
            handler_code='assignment',
            subject=self.subject,
            config={'allow_text_answer': True, 'allow_file_upload': True, 'allow_link_url': True},
        )
        ver_asg = self.res_asg.create_new_version(payload={'prompt_body': 'Làm báo cáo nhóm.'}, created_by=self.teacher_profile)
        self.item_asg = CourseItem.objects.create(
            module=self.module,
            resource=self.res_asg,
            pinned_version=ver_asg,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )

    def _make_two_groups_excluding_6(self):
        """Place stu1,2,3 in Nhóm 1 (stu1 leader), stu4,5 in Nhóm 2 (stu4 leader), stu6 marked absent."""
        save_item_absent_ids(self.item_asg, [self.students[5][1].id])
        g1 = CourseItemGroup.objects.create(
            course_item=self.item_asg, name='Nhóm 1', leader=self.students[0][1], order=1,
        )
        for idx, (_u, p) in enumerate(self.students[:3]):
            CourseItemGroupMember.objects.create(
                group=g1, course_item=self.item_asg, profile=p,
                role='leader' if idx == 0 else 'member',
            )
        g2 = CourseItemGroup.objects.create(
            course_item=self.item_asg, name='Nhóm 2', leader=self.students[3][1], order=2,
        )
        for idx, (_u, p) in enumerate(self.students[3:5]):
            CourseItemGroupMember.objects.create(
                group=g2, course_item=self.item_asg, profile=p,
                role='leader' if idx == 0 else 'member',
            )
        return g1, g2

    def test_absent_students_strictly_excluded_from_all_grouping_paths(self):
        # 1. Mark stu6 absent on today's ClassroomParticipationLog (live teaching board)
        stu6_p = self.students[5][1]
        ClassroomParticipationLog.objects.create(
            classroom=self.classroom,
            profile=stu6_p,
            session_date=timezone.localdate(),
            record_type='absent',
            recorded_by=self.teacher_profile,
        )
        self.assertEqual(get_effective_absent_ids(self.item_asg), [stu6_p.id])

        # 2. Auto-split into 2 groups -> MUST exclude stu6 (only 5 present students grouped)
        res = auto_split_item_groups(
            self.item_asg,
            mode='by_group_count',
            value=2,
            acting_user=self.teacher,
            save_history=True,
        )
        self.assertTrue(res['ok'])
        self.assertEqual(res['present_count'], 5)
        self.assertEqual(res['absent_count'], 1)
        self.assertFalse(
            CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=stu6_p).exists(),
            'Absent student MUST NOT be placed into any group!',
        )
        self.assertEqual(CourseItemGroupMember.objects.filter(course_item=self.item_asg).count(), 5)

        # 3. Marking an already-grouped student (say leader of Nhóm 1) absent MUST remove them & promote new leader
        g1 = self.item_asg.task_groups.order_by('order').first()
        old_leader = g1.leader
        save_item_absent_ids(self.item_asg, [stu6_p.id, old_leader.id])
        self.assertFalse(CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=old_leader).exists())
        g1.refresh_from_db()
        self.assertNotEqual(g1.leader_id, old_leader.id)
        self.assertIsNotNone(g1.leader_id)

        # 4. Import from GroupingSession containing stu6 -> still skips absent students!
        sess = GroupingSession.objects.create(
            owner=self.teacher_profile,
            classroom=self.classroom,
            title='Lịch sử chia nhóm cũ',
            total_students=6,
            groups_data=[
                {'name': 'Tổ A', 'members': [{'profile_id': self.students[0][1].id}, {'profile_id': stu6_p.id}]},
                {'name': 'Tổ B', 'members': [{'profile_id': self.students[1][1].id}, {'profile_id': self.students[2][1].id}]},
            ],
        )
        imp = import_groups_from_session(self.item_asg, sess, absent_profile_ids=[stu6_p.id])
        self.assertTrue(imp['ok'])
        self.assertEqual(imp['skipped_absent'], 1)
        self.assertFalse(CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=stu6_p).exists())

        # 5. Import from Classroom ClassGroup containing stu6 -> still skips absent!
        cg = ClassGroup.objects.create(classroom=self.classroom, name='Tổ 1 Cố định')
        cg.members.add(self.students[0][1], stu6_p)
        imp_cg = import_groups_from_class_groups(self.item_asg, absent_profile_ids=[stu6_p.id])
        self.assertTrue(imp_cg['ok'])
        self.assertEqual(imp_cg['skipped_absent'], 1)
        self.assertFalse(CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=stu6_p).exists())

        # 6. Late arrival: teacher moves stu6 into group -> automatically clears absent flag
        first_grp = self.item_asg.task_groups.first()
        move_student_to_item_group(self.item_asg, stu6_p, first_grp)
        self.assertTrue(CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=stu6_p, group=first_grp).exists())
        self.item_asg.refresh_from_db()
        self.assertNotIn(stu6_p.id, get_effective_absent_ids(self.item_asg))

    def test_group_setup_ui_and_config_panel_rbac(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.students[0][0])

        # Student forbidden from group setup
        self.assertEqual(c_stu.get(reverse('lms:item_group_setup', args=[self.item_asg.id])).status_code, 403)

        # Slide-over config panel includes group task controls & setup link
        r_cfg = c_gv.get(reverse('lms:item_config_panel', args=[self.item_asg.id]))
        self.assertEqual(r_cfg.status_code, 200)
        cfg_html = r_cfg.content.decode('utf-8')
        self.assertIn('Chế độ Làm bài theo nhóm', cfg_html)
        self.assertIn(reverse('lms:item_group_setup', args=[self.item_asg.id]), cfg_html)

        # Teacher runs auto-split via POST excluding stu6
        r_post = c_gv.post(reverse('lms:item_group_setup', args=[self.item_asg.id]), {
            'action': 'auto_split',
            'split_mode': 'by_group_count',
            'split_value': '2',
            'group_prefix': 'Nhóm',
            'absent_profile_ids': [str(self.students[5][1].id)],
            'save_history': '1',
        }, follow=True)
        self.assertEqual(r_post.status_code, 200)
        self.assertEqual(self.item_asg.task_groups.count(), 2)
        self.assertFalse(
            CourseItemGroupMember.objects.filter(course_item=self.item_asg, profile=self.students[5][1]).exists()
        )

    def test_representative_submit_leader_policy_audit_gate_and_team_anti_idor(self):
        g1, g2 = self._make_two_groups_excluding_6()
        # Switch to leader_only policy
        self.item_asg.config['group_submit_policy'] = 'leader_only'
        self.item_asg.save(update_fields=['config'])

        u1, p1 = self.students[0]  # Nhóm 1 leader
        u2, p2 = self.students[1]  # Nhóm 1 member
        u3, p3 = self.students[2]  # Nhóm 1 member
        u4, p4 = self.students[3]  # Nhóm 2 leader
        u6, p6 = self.students[5]  # Absent student

        c1 = Client()
        c1.force_login(u1)
        c2 = Client()
        c2.force_login(u2)
        c4 = Client()
        c4.force_login(u4)
        c6 = Client()
        c6.force_login(u6)
        c_out = Client()
        c_out.force_login(self.outsider)
        c_gv = Client()
        c_gv.force_login(self.teacher)

        # Non-leader (u2) blocked under leader_only
        c2.post(reverse('lms:assignment_submit', args=[self.item_asg.id]), {'text_answer': 'Non-leader try'})
        self.assertEqual(Attempt.objects.filter(course_item=self.item_asg).count(), 0)

        # Absent student (u6) blocked
        c6.post(reverse('lms:assignment_submit', args=[self.item_asg.id]), {'text_answer': 'Absent student try'})
        self.assertEqual(Attempt.objects.filter(course_item=self.item_asg).count(), 0)

        # Leader (u1) submits WITH attachment + member participation check-in
        att_file = SimpleUploadedFile('baocao_nhom1.txt', b'Noi dung bao cao Nhom 1', content_type='text/plain')
        r_sub = c1.post(reverse('lms:assignment_submit', args=[self.item_asg.id]), {
            'text_answer': 'Báo cáo nhóm 1 hoàn chỉnh',
            'attachment': att_file,
            'grp_checkin_submitted': '1',
            f'grp_checkin_present_{p1.id}': '1',
            f'grp_checkin_note_{p1.id}': 'Viết báo cáo',
            f'grp_checkin_present_{p2.id}': '1',
            f'grp_checkin_note_{p2.id}': 'Làm slide',
            # p3 intentionally unchecked to test check-in capture
            f'grp_checkin_note_{p3.id}': 'Không liên lạc được',
        }, follow=True)
        self.assertEqual(r_sub.status_code, 200)

        att = Attempt.objects.filter(course_item=self.item_asg, task_group=g1).first()
        self.assertIsNotNone(att)
        self.assertEqual(att.profile_id, p1.id)
        checkin = att.answers.get('group_checkin') or []
        self.assertEqual(len(checkin), 3)
        ck_p3 = next(c for c in checkin if c['profile_id'] == p3.id)
        self.assertFalse(ck_p3['reported_present'])

        # MANDATORY AUDIT GATE: Before teacher approves, NO numeric GradeEntry is granted to any teammate!
        for _u, prof in (self.students[0], self.students[1], self.students[2]):
            ge = GradeEntry.objects.filter(course_item=self.item_asg, profile=prof).first()
            if ge:
                self.assertIsNone(ge.raw_score)
                self.assertTrue((ge.detail or {}).get('pending_group_audit'))

        # TEAM READ ACCESS + ANTI-IDOR:
        # Teammate u2 CAN view Nhóm 1's submission & download attachment
        self.assertEqual(c2.get(reverse('lms:attempt_review', args=[att.id])).status_code, 200)
        self.assertEqual(c2.get(reverse('lms:secure_assignment_file', args=[att.id])).status_code, 200)
        # Teammate u2 sees Nhóm 1 banner & submission link on player page
        r_play_u2 = c2.get(reverse('lms:course_item_play', args=[self.item_asg.id]))
        self.assertEqual(r_play_u2.status_code, 200)
        self.assertIn('Nhóm 1', r_play_u2.content.decode('utf-8'))
        self.assertIn(reverse('lms:attempt_review', args=[att.id]), r_play_u2.content.decode('utf-8'))

        # Student from Nhóm 2 (u4) & outsider MUST get 403 Forbidden (Anti-IDOR)
        self.assertEqual(c4.get(reverse('lms:attempt_review', args=[att.id])).status_code, 403)
        self.assertEqual(c4.get(reverse('lms:secure_assignment_file', args=[att.id])).status_code, 403)
        self.assertEqual(c_out.get(reverse('lms:attempt_review', args=[att.id])).status_code, 403)

        # Direct assignment_grade MUST NOT bypass audit gate for group attempts
        c_gv.post(reverse('lms:assignment_grade', args=[att.id]), {'score': '10', 'feedback': 'Bypass'})
        att.refresh_from_db()
        self.assertIsNone(att.score)
        self.assertFalse((att.result_detail or {}).get('group_approved'))

        # Teacher opens Split-Screen Grading -> sees Per-Member Audit Table & check-in warning for p3
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        split_html = r_split.content.decode('utf-8')
        self.assertIn('Bảng hậu kiểm từng thành viên Nhóm 1', split_html)
        self.assertIn('KHÔNG tham gia', split_html)

        # Teacher performs Post-Submission Audit:
        # Group score = 9.00; p1=present 100% (9.00), p2=partial 50% (4.50), p3=absent & excused (Miễn)
        r_approve = c_gv.post(reverse('lms:item_group_approve_grades', args=[att.id]), {
            'group_score': '9.00',
            'group_feedback': 'Bài nhóm trình bày tốt!',
            f'mem_part_{p1.id}': 'present',
            f'mem_pct_{p1.id}': '100',
            f'mem_note_{p1.id}': 'Trưởng nhóm xuất sắc',
            f'mem_part_{p2.id}': 'partial',
            f'mem_pct_{p2.id}': '50',
            f'mem_note_{p2.id}': 'Làm một phần slide',
            f'mem_part_{p3.id}': 'absent',
            f'mem_pct_{p3.id}': '0',
            f'mem_excuse_{p3.id}': '1',
            f'mem_note_{p3.id}': 'Có phép nghỉ ốm',
        }, follow=True)
        self.assertEqual(r_approve.status_code, 200)

        ge1 = GradeEntry.objects.get(course_item=self.item_asg, profile=p1)
        ge2 = GradeEntry.objects.get(course_item=self.item_asg, profile=p2)
        ge3 = GradeEntry.objects.get(course_item=self.item_asg, profile=p3)
        self.assertEqual(ge1.final_score, Decimal('9.00'))
        self.assertEqual(ge2.final_score, Decimal('4.50'))
        self.assertTrue(ge3.is_excused)
        self.assertIsNone(ge3.final_score)
        self.assertEqual((ge1.detail or {}).get('group_name'), 'Nhóm 1')
        self.assertEqual((ge2.detail or {}).get('contribution_pct'), 50)

        # Gradebook shows [Nhóm 1] badge cleanly
        r_gb = c_gv.get(reverse('lms:classroom_gradebook', args=[self.classroom.code]))
        self.assertEqual(r_gb.status_code, 200)
        gb_html = r_gb.content.decode('utf-8')
        self.assertIn('Nhóm 1', gb_html)
        self.assertIn('9.00', gb_html)
        self.assertIn('4.50', gb_html)

        # Re-approval with individual override is idempotent (no duplicate GradeEntry)
        ok, _msg = approve_group_attempt_grades(
            att,
            group_score=Decimal('8.00'),
            member_decisions={
                p1.id: {'participation_status': 'present', 'contribution_pct': 100},
                p2.id: {'participation_status': 'present', 'individual_score': Decimal('7.25')},
                p3.id: {'participation_status': 'absent', 'excuse_if_absent': False},
            },
            acting_user=self.teacher,
        )
        self.assertTrue(ok)
        self.assertEqual(GradeEntry.objects.filter(course_item=self.item_asg, profile=p2).count(), 1)
        self.assertEqual(GradeEntry.objects.get(course_item=self.item_asg, profile=p2).final_score, Decimal('7.25'))
        self.assertEqual(GradeEntry.objects.get(course_item=self.item_asg, profile=p3).final_score, Decimal('0.00'))
        self.assertFalse(GradeEntry.objects.get(course_item=self.item_asg, profile=p3).is_excused)

        # Membership change after approval sets warning flag
        move_student_to_item_group(self.item_asg, p3, g2)
        g1.refresh_from_db()
        self.assertTrue(g1.membership_changed_after_approval)

    def test_peer_review_never_assigns_teammates_to_own_group_submission(self):
        g1, g2 = self._make_two_groups_excluding_6()
        now = timezone.now()
        att1 = Attempt.objects.create(
            course_item=self.item_asg, profile=self.students[0][1], task_group=g1,
            attempt_number=1, status='submitted', started_at=now, submitted_at=now,
            max_score=Decimal('10.00'), answers={'text_answer': 'Nhom 1 work'},
        )
        att2 = Attempt.objects.create(
            course_item=self.item_asg, profile=self.students[3][1], task_group=g2,
            attempt_number=1, status='submitted', started_at=now, submitted_at=now,
            max_score=Decimal('10.00'), answers={'text_answer': 'Nhom 2 work'},
        )
        rub = Rubric.objects.create(title='Rubric Nhóm', owner=self.teacher_profile)
        RubricCriterion.objects.create(rubric=rub, title='Nội dung', max_points=Decimal('10.00'), order=1)
        PeerReviewConfig.objects.create(course_item=self.item_asg, rubric=rub, is_enabled=True, reviews_per_student=1)

        assign_peer_reviews(self.item_asg)
        g1_pids = {self.students[0][1].id, self.students[1][1].id, self.students[2][1].id}
        g2_pids = {self.students[3][1].id, self.students[4][1].id}
        for pa in PeerReviewAssignment.objects.filter(course_item=self.item_asg):
            if pa.submission_attempt_id == att1.id:
                self.assertNotIn(pa.reviewer_id, g1_pids, 'Teammate in Nhóm 1 MUST NEVER review Nhóm 1 submission!')
            if pa.submission_attempt_id == att2.id:
                self.assertNotIn(pa.reviewer_id, g2_pids, 'Teammate in Nhóm 2 MUST NEVER review Nhóm 2 submission!')

    def test_code_exercise_and_html_ai_group_audit_gate_and_isolation(self):
        # 1. Code Exercise group submission
        res_ce = Resource.objects.create(
            title='Lập trình Nhóm Python',
            owner=self.teacher_profile,
            handler_code='code_exercise',
            subject=self.subject,
            config={'programming_language': 'python', 'lock_language': True},
        )
        ver_ce = res_ce.create_new_version(
            payload={'programming_language': 'python', 'prompt_body': 'Viết hàm tính tổng.', 'samples': []},
            created_by=self.teacher_profile,
        )
        item_ce = CourseItem.objects.create(
            module=self.module, resource=res_ce, pinned_version=ver_ce,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )
        g_ce = CourseItemGroup.objects.create(course_item=item_ce, name='Nhóm Code A', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=g_ce, course_item=item_ce, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=g_ce, course_item=item_ce, profile=self.students[1][1], role='member')

        c1 = Client()
        c1.force_login(self.students[0][0])
        c2 = Client()
        c2.force_login(self.students[1][0])

        c1.post(reverse('lms:code_exercise_submit', args=[item_ce.id]), {
            'source': 'print(sum(map(int, input().split())))',
            'code_language': 'python',
            'grp_checkin_submitted': '1',
            f'grp_checkin_present_{self.students[0][1].id}': '1',
            f'grp_checkin_present_{self.students[1][1].id}': '1',
        })
        att_ce = Attempt.objects.filter(course_item=item_ce, task_group=g_ce).first()
        self.assertIsNotNone(att_ce)
        # Teammate u2 can review group's code
        self.assertEqual(c2.get(reverse('lms:attempt_review', args=[att_ce.id])).status_code, 200)
        # No numeric grade until teacher approves
        ge_u2 = GradeEntry.objects.filter(course_item=item_ce, profile=self.students[1][1]).first()
        self.assertIsNone(ge_u2)

        # 2. HTML AI group attempt: even though auto-scored via postMessage, GradeEntry MUST wait for teacher audit!
        res_html = Resource.objects.create(
            title='Trò chơi tương tác Nhóm',
            owner=self.teacher_profile,
            handler_code='html_ai',
            subject=self.subject,
            config={'default_max_score': 10},
        )
        ver_html = res_html.create_new_version(payload={'entry_file': 'index.html'}, created_by=self.teacher_profile)
        item_html = CourseItem.objects.create(
            module=self.module, resource=res_html, pinned_version=ver_html,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )
        g_html = CourseItemGroup.objects.create(course_item=item_html, name='Nhóm AI 1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=g_html, course_item=item_html, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=g_html, course_item=item_html, profile=self.students[1][1], role='member')

        att_h, err = get_or_create_attempt(item_html, self.students[0][1])
        self.assertIsNone(err)
        self.assertEqual(att_h.task_group_id, g_html.id)

        ok, _msg = submit_attempt_score(att_h, raw_score=9, raw_max_score=10, answers={'q1': 'A'})
        self.assertTrue(ok)
        # Submitter's GradeEntry MUST stay pending_group_audit (raw_score=None), and teammate has NO GradeEntry yet!
        ge_h1 = GradeEntry.objects.get(course_item=item_html, profile=self.students[0][1])
        self.assertIsNone(ge_h1.raw_score)
        self.assertTrue((ge_h1.detail or {}).get('pending_group_audit'))
        self.assertFalse(GradeEntry.objects.filter(course_item=item_html, profile=self.students[1][1]).exists())

        # After teacher approves 100% -> BOTH teammates get 9.00!
        ok_app, _ = approve_group_attempt_grades(att_h, group_score=Decimal('9.00'), acting_user=self.teacher)
        self.assertTrue(ok_app)
        self.assertEqual(GradeEntry.objects.get(course_item=item_html, profile=self.students[0][1]).final_score, Decimal('9.00'))
        self.assertEqual(GradeEntry.objects.get(course_item=item_html, profile=self.students[1][1]).final_score, Decimal('9.00'))

        # Per-item isolation check: re-splitting item_ce does NOT touch item_html's groups or grades!
        auto_split_item_groups(item_ce, mode='by_group_count', value=3, acting_user=self.teacher, save_history=False)
        self.assertEqual(item_html.task_groups.count(), 1)
        self.assertEqual(GradeEntry.objects.get(course_item=item_html, profile=self.students[1][1]).final_score, Decimal('9.00'))

    def test_web_project_teammate_shared_assets_and_anti_idor(self):
        res_wp = Resource.objects.create(
            title='Dự án Web Nhóm',
            owner=self.teacher_profile,
            handler_code='web_project',
            subject=self.subject,
            config={'allow_student_assets': True},
        )
        ver_wp = res_wp.create_new_version(payload={'prompt_body': 'Thiết kế web giới thiệu lớp'}, created_by=self.teacher_profile)
        item_wp = CourseItem.objects.create(
            module=self.module, resource=res_wp, pinned_version=ver_wp,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )
        g1 = CourseItemGroup.objects.create(course_item=item_wp, name='Nhóm Web 1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=g1, course_item=item_wp, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=g1, course_item=item_wp, profile=self.students[1][1], role='member')

        g2 = CourseItemGroup.objects.create(course_item=item_wp, name='Nhóm Web 2', leader=self.students[3][1], order=2)
        CourseItemGroupMember.objects.create(group=g2, course_item=item_wp, profile=self.students[3][1], role='leader')

        from lms.views.web_project import _can_access_web_asset
        asset = WebProjectAsset.objects.create(
            scope='student_upload',
            asset_kind='image',
            resource=res_wp,
            course_item=item_wp,
            owner=self.students[0][1],
            logical_name='banner.png',
            original_filename='banner.png',
            file_path='web_projects/fake/banner.png',
            mime_type='image/png',
            size_bytes=128,
        )
        self.assertTrue(_can_access_web_asset(self.students[1][0], asset))   # Teammate in Nhóm Web 1 -> ALLOWED
        self.assertFalse(_can_access_web_asset(self.students[3][0], asset))  # Student in Nhóm Web 2 -> BLOCKED
        self.assertFalse(_can_access_web_asset(self.outsider, asset))        # Outsider -> BLOCKED

        # Submit web project as teammate 2 (any_member)
        c2 = Client()
        c2.force_login(self.students[1][0])
        r_wp = c2.post(reverse('lms:web_project_submit', args=[item_wp.id]), {
            'web_project_json': json.dumps({'index.html': '<h1>Nhom Web 1</h1>', 'style.css': 'h1{color:blue;}'}),
            'student_note': 'Sản phẩm nhóm Web 1',
            'grp_checkin_submitted': '1',
            f'grp_checkin_present_{self.students[0][1].id}': '1',
            f'grp_checkin_present_{self.students[1][1].id}': '1',
        }, follow=True)
        self.assertEqual(r_wp.status_code, 200)
        att_wp = Attempt.objects.filter(course_item=item_wp, task_group=g1).first()
        self.assertIsNotNone(att_wp)
        # Leader u1 can immediately view group web submission; u4 (Nhóm Web 2) gets 403
        c1 = Client()
        c1.force_login(self.students[0][0])
        c4 = Client()
        c4.force_login(self.students[3][0])
        self.assertEqual(c1.get(reverse('lms:attempt_review', args=[att_wp.id])).status_code, 200)
        self.assertEqual(c4.get(reverse('lms:attempt_review', args=[att_wp.id])).status_code, 403)

    def test_teacher_management_view_collapses_preview_and_uses_compact_icon_buttons(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)

        # HTML AI teacher view: preview iframe is collapsed & lazy-loaded inside details.lms-staff-preview-fold
        res_html = Resource.objects.create(
            title='SQL Interactive', owner=self.teacher_profile, handler_code='html_ai', subject=self.subject,
        )
        ver_html = res_html.create_new_version(payload={'entry_file': 'index.html'}, created_by=self.teacher_profile)
        item_html = CourseItem.objects.create(module=self.module, resource=res_html, pinned_version=ver_html)
        Attempt.objects.create(
            course_item=item_html, profile=self.students[0][1], attempt_number=1,
            status='locked', cheat_flag=True, max_score=Decimal('10.00'),
        )
        r_html = c_gv.get(reverse('lms:course_item_play', args=[item_html.id]))
        self.assertEqual(r_html.status_code, 200)
        body = r_html.content.decode('utf-8')
        self.assertIn('<details class="lms-staff-preview-fold lms-hide-in-fs" id="lms-staff-html-preview">', body)
        self.assertIn('data-lazy-src="', body)
        self.assertIn('lms-btn-icon', body)
        self.assertIn('lms-action-row', body)

        # Assignment teacher view: prompt is collapsed inside details.lms-staff-preview-fold
        r_asg = c_gv.get(reverse('lms:course_item_play', args=[self.item_asg.id]))
        self.assertEqual(r_asg.status_code, 200)
        self.assertIn('<details class="lms-staff-preview-fold">', r_asg.content.decode('utf-8'))

    def test_html_ai_teacher_split_review_per_item_regrade_and_group_attach(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.students[0][0])

        res_html = Resource.objects.create(
            title='SQL Thực hành', owner=self.teacher_profile, handler_code='html_ai', subject=self.subject,
        )
        ver_html = res_html.create_new_version(payload={'entry_file': 'index.html'}, created_by=self.teacher_profile)
        item_html = CourseItem.objects.create(
            module=self.module, resource=res_html, pinned_version=ver_html,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )
        g1 = CourseItemGroup.objects.create(course_item=item_html, name='Nhóm SQL 1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=g1, course_item=item_html, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=g1, course_item=item_html, profile=self.students[1][1], role='member')

        # Historical unlinked attempt with per-item breakdown (auto-scored 5.00 / 10.00)
        att = Attempt.objects.create(
            course_item=item_html,
            profile=self.students[0][1],
            attempt_number=1,
            status='graded',
            score=Decimal('5.00'),
            max_score=Decimal('10.00'),
            answers={'q1': 'A', 'q2': 'SELECT * FROM hocsinh'},
            result_detail={
                'summary': 'Đúng 1/2 mục',
                'correct_count': 1,
                'wrong_count': 1,
                'total_questions': 2,
                'accuracy_pct': 50,
                'items': [
                    {'id': 'q1', 'label': 'Câu 1', 'student_answer': 'A', 'correct_answer': 'A', 'is_correct': True, 'score': 5, 'max_score': 5},
                    {'id': 'q2', 'label': 'Câu 2 (SQL)', 'student_answer': 'SELECT * FROM hocsinh', 'correct_answer': 'SELECT * FROM HOCSINH;', 'is_correct': False, 'score': 0, 'max_score': 5},
                ],
            },
        )

        # Student forbidden from split regrade screen
        split_url = reverse('lms:assignment_grade_split', args=[att.id])
        self.assertEqual(c_stu.get(split_url).status_code, 403)

        # Teacher view of html_ai has direct link to split regrade screen
        r_play = c_gv.get(reverse('lms:course_item_play', args=[item_html.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertIn(split_url, r_play.content.decode('utf-8'))

        # Teacher opens split regrade -> sees per-item SQL answers, filter buttons, and 1-click attach-to-group
        r_split = c_gv.get(split_url)
        self.assertEqual(r_split.status_code, 200)
        s_html = r_split.content.decode('utf-8')
        self.assertIn('Câu 2 (SQL)', s_html)
        self.assertIn('SELECT * FROM hocsinh', s_html)
        self.assertIn('Nhóm SQL 1', s_html)

        # Teacher regrades Question 2 (0 -> 4.0) -> total becomes 9.00, preserves original_auto_score=5.00 & syncs GradeEntry!
        r_regrade = c_gv.post(split_url, {
            'score': '9.00',
            'feedback': 'Câu 2 SQL thiếu dấu chấm phẩy nhưng logic đúng, cộng 4đ.',
            'items_scores_json': json.dumps({'0': 5, '1': 4}),
        }, follow=True)
        self.assertEqual(r_regrade.status_code, 200)
        att.refresh_from_db()
        self.assertEqual(att.score, Decimal('9.00'))
        self.assertEqual(att.result_detail.get('original_auto_score'), '5.00')
        self.assertTrue(att.result_detail['items'][1]['teacher_adjusted'])
        self.assertEqual(att.result_detail['items'][1]['score'], 4.0)
        self.assertEqual(len(att.result_detail.get('regrade_history') or []), 1)
        self.assertEqual(GradeEntry.objects.get(course_item=item_html, profile=self.students[0][1]).final_score, Decimal('9.00'))

        # 1-click attach historical submission to Nhóm SQL 1 -> unlocks Post-Submission Audit for teammates!
        r_attach = c_gv.post(split_url, {'action': 'attach_to_group', 'task_group_id': str(g1.id)}, follow=True)
        self.assertEqual(r_attach.status_code, 200)
        att.refresh_from_db()
        self.assertEqual(att.task_group_id, g1.id)
        self.assertIn('Bảng hậu kiểm từng thành viên Nhóm SQL 1', r_attach.content.decode('utf-8'))

    def test_quiz_group_task_audit_gate_teammate_review_and_per_question_regrade(self):
        from lms.models import Question, Quiz, QuizQuestion, QuizSubmission

        q1 = Question.objects.create(
            owner=self.teacher_profile, subject=self.subject, question_type='mcq',
            stem='Kết quả 2 + 2?',
            payload={'choices': [{'key': 'A', 'text': '3'}, {'key': 'B', 'text': '4'}], 'correct': 'B'},
        )
        q2 = Question.objects.create(
            owner=self.teacher_profile, subject=self.subject, question_type='short_answer',
            stem='Thủ đô Việt Nam?',
            payload={'accepted_answers': ['Hà Nội']},
        )
        q3 = Question.objects.create(
            owner=self.teacher_profile, subject=self.subject, question_type='essay',
            stem='Nêu vai trò của CSDL.',
            payload={'model_answer': 'Lưu trữ và truy xuất dữ liệu nhất quán.'},
        )
        quiz = Quiz.objects.create(
            title='Đề Kiểm tra Nhóm CT 2018', owner=self.teacher_profile, subject=self.subject,
            shuffle_questions=False,
        )
        QuizQuestion.objects.create(quiz=quiz, question=q1, order=1, points=Decimal('3.00'))
        QuizQuestion.objects.create(quiz=quiz, question=q2, order=2, points=Decimal('3.00'))
        QuizQuestion.objects.create(quiz=quiz, question=q3, order=3, points=Decimal('4.00'))

        res_q = Resource.objects.create(
            title=quiz.title, owner=self.teacher_profile, handler_code='quiz', subject=self.subject,
            config={'quiz_id': quiz.id, 'time_limit_minutes': 30, 'max_attempts': 1},
        )
        ver_q = res_q.create_new_version(payload={'quiz_id': quiz.id}, created_by=self.teacher_profile)
        item_q = CourseItem.objects.create(
            module=self.module, resource=res_q, pinned_version=ver_q,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'leader_only'},
        )
        g1 = CourseItemGroup.objects.create(course_item=item_q, name='Nhóm Q1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=g1, course_item=item_q, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=g1, course_item=item_q, profile=self.students[1][1], role='member')
        g2 = CourseItemGroup.objects.create(course_item=item_q, name='Nhóm Q2', leader=self.students[3][1], order=2)
        CourseItemGroupMember.objects.create(group=g2, course_item=item_q, profile=self.students[3][1], role='leader')

        c1, c2, c4, c_gv = Client(), Client(), Client(), Client()
        c1.force_login(self.students[0][0])
        c2.force_login(self.students[1][0])
        c4.force_login(self.students[3][0])
        c_gv.force_login(self.teacher)

        # Non-leader (stu2) blocked from starting quiz under leader_only
        c2.get(reverse('lms:course_item_play', args=[item_q.id]) + '?start=1')
        self.assertEqual(Attempt.objects.filter(course_item=item_q).count(), 0)

        # Leader (stu1) starts & submits quiz with member check-in
        c1.get(reverse('lms:course_item_play', args=[item_q.id]) + '?start=1')
        att = Attempt.objects.filter(course_item=item_q, task_group=g1).first()
        self.assertIsNotNone(att)
        c1.post(reverse('lms:quiz_submit', args=[att.id]), {
            f'q_{q1.id}': 'B',
            f'q_{q2.id}': 'Ha Noi',
            f'q_{q3.id}': 'Giúp lưu trữ an toàn.',
            'grp_checkin_submitted': '1',
            f'grp_checkin_present_{self.students[0][1].id}': '1',
            f'grp_checkin_present_{self.students[1][1].id}': '1',
        }, follow=True)

        # Mandatory Audit Gate: NO numeric GradeEntry for stu1 or stu2 before teacher approves!
        ge1_pre = GradeEntry.objects.filter(course_item=item_q, profile=self.students[0][1]).first()
        if ge1_pre:
            self.assertIsNone(ge1_pre.raw_score)
        self.assertFalse(GradeEntry.objects.filter(course_item=item_q, profile=self.students[1][1]).exists())

        # Teammate stu2 CAN view attempt_review; Nhóm Q2 (stu4) gets 403
        self.assertEqual(c2.get(reverse('lms:attempt_review', args=[att.id])).status_code, 200)
        self.assertEqual(c4.get(reverse('lms:attempt_review', args=[att.id])).status_code, 403)

        # Teacher opens 2-pane split review -> sees all 3 quiz questions + Group Audit table
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        html = r_split.content.decode('utf-8')
        self.assertIn('Nêu vai trò của CSDL.', html)
        self.assertIn('Bảng hậu kiểm từng thành viên Nhóm Q1', html)

        # Teacher grades q2 (3.0) + essay q3 (3.5) via items_scores_json and approves Nhóm Q1 (stu1=100%, stu2=80%)
        r_app = c_gv.post(reverse('lms:item_group_approve_grades', args=[att.id]), {
            'group_score': '9.50',
            'group_feedback': 'Nhóm làm bài rất tốt!',
            'items_scores_json': json.dumps({'0': 3, '1': 3, '2': 3.5}),
            f'mem_part_{self.students[0][1].id}': 'present',
            f'mem_pct_{self.students[0][1].id}': '100',
            f'mem_part_{self.students[1][1].id}': 'partial',
            f'mem_pct_{self.students[1][1].id}': '80',
        }, follow=True)
        self.assertEqual(r_app.status_code, 200)

        qsub = QuizSubmission.objects.get(attempt=att)
        self.assertFalse(qsub.needs_manual_grading)
        self.assertEqual(qsub.total_score, Decimal('9.50'))
        self.assertEqual(GradeEntry.objects.get(course_item=item_q, profile=self.students[0][1]).final_score, Decimal('9.50'))
        self.assertEqual(GradeEntry.objects.get(course_item=item_q, profile=self.students[1][1]).final_score, Decimal('7.60'))

    def test_english_listening_and_speaking_group_tasks_and_2pane_regrade(self):
        # --- 1. English Listening ---
        parts = [{
            'id': 'part1',
            'title': 'Part 1: Daily Routine',
            'transcript': 'Tom wakes up at seven every morning.',
            'max_plays': 2,
            'questions': [
                {'id': 'lq1', 'number': 1, 'type': 'mcq', 'prompt': 'What time does Tom wake up?', 'points': 5,
                 'choices': [{'key': 'A', 'text': '6:00'}, {'key': 'B', 'text': '7:00'}], 'answer': 'B'},
                {'id': 'lq2', 'number': 2, 'type': 'fill', 'prompt': 'Tom wakes up every _______.', 'points': 5,
                 'accepted_answers': ['morning']},
            ],
        }]
        res_lst = Resource.objects.create(
            title='Bài Nghe Nhóm Unit 1', owner=self.teacher_profile, handler_code='english_listening', subject=self.subject,
        )
        ver_lst = res_lst.create_new_version(payload={'parts': parts}, created_by=self.teacher_profile)
        item_lst = CourseItem.objects.create(
            module=self.module, resource=res_lst, pinned_version=ver_lst,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'any_member'},
        )
        gl1 = CourseItemGroup.objects.create(course_item=item_lst, name='Nhóm Nghe 1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=gl1, course_item=item_lst, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=gl1, course_item=item_lst, profile=self.students[1][1], role='member')

        c1, c2, c4, c_gv = Client(), Client(), Client(), Client()
        c1.force_login(self.students[0][0])
        c2.force_login(self.students[1][0])
        c4.force_login(self.students[3][0])
        c_gv.force_login(self.teacher)

        r_st = c1.post(reverse('lms:api_listening_start', args=[item_lst.id]))
        self.assertEqual(r_st.status_code, 200)
        att_id = r_st.json()['attempt_id']
        r_sb = c1.post(
            reverse('lms:api_listening_submit', args=[att_id]),
            data=json.dumps({'responses': {'lq1': 'B', 'lq2': 'mornings'}}),
            content_type='application/json',
        )
        self.assertEqual(r_sb.status_code, 200)
        att_l = Attempt.objects.get(pk=att_id)
        self.assertEqual(att_l.task_group_id, gl1.id)
        # Audit Gate holds GradeEntry before teacher approval
        self.assertFalse(GradeEntry.objects.filter(course_item=item_lst, profile=self.students[1][1]).exists())
        # Teammate c2 can review; unassigned c4 gets 403
        self.assertEqual(c2.get(reverse('lms:attempt_review', args=[att_l.id])).status_code, 200)
        self.assertEqual(c4.get(reverse('lms:attempt_review', args=[att_l.id])).status_code, 403)

        # Teacher opens split review -> sees transcript + per-question table -> regrades lq2 (0 -> 4) & approves 100%
        r_lsplit = c_gv.get(reverse('lms:assignment_grade_split', args=[att_l.id]))
        self.assertEqual(r_lsplit.status_code, 200)
        self.assertIn('Tom wakes up at seven', r_lsplit.content.decode('utf-8'))
        c_gv.post(reverse('lms:item_group_approve_grades', args=[att_l.id]), {
            'group_score': '9.00',
            'quick_approve_all': '1',
            'items_scores_json': json.dumps({'0': 5, '1': 4}),
        }, follow=True)
        self.assertEqual(GradeEntry.objects.get(course_item=item_lst, profile=self.students[0][1]).final_score, Decimal('9.00'))
        self.assertEqual(GradeEntry.objects.get(course_item=item_lst, profile=self.students[1][1]).final_score, Decimal('9.00'))

        # --- 2. English Speaking (leader_only + external audio upload + teammate access + audit) ---
        res_spk = Resource.objects.create(
            title='Thuyết trình Nói Nhóm', owner=self.teacher_profile, handler_code='english_speaking', subject=self.subject,
            config={'speaking_mode': 'external_upload'},
        )
        ver_spk = res_spk.create_new_version(
            payload={'prompts': [{'id': 'p1', 'code': 'DE01', 'title': 'Green School', 'body': 'Talk about green school.'}]},
            created_by=self.teacher_profile,
        )
        item_spk = CourseItem.objects.create(
            module=self.module, resource=res_spk, pinned_version=ver_spk,
            max_score=Decimal('10.00'),
            config={'is_group_task': True, 'group_submit_policy': 'leader_only', 'speaking_mode': 'external_upload'},
        )
        gs1 = CourseItemGroup.objects.create(course_item=item_spk, name='Nhóm Nói 1', leader=self.students[0][1], order=1)
        CourseItemGroupMember.objects.create(group=gs1, course_item=item_spk, profile=self.students[0][1], role='leader')
        CourseItemGroupMember.objects.create(group=gs1, course_item=item_spk, profile=self.students[1][1], role='member')

        audio_up = SimpleUploadedFile('team_talk.mp3', b'ID3' + b'\x00' * 256, content_type='audio/mpeg')
        # Non-leader c2 blocked
        c2.post(reverse('lms:api_speaking_external_submit', args=[item_spk.id]), {'audio_file': audio_up, 'prompt_code': 'DE01'})
        self.assertEqual(Attempt.objects.filter(course_item=item_spk).count(), 0)

        # Leader c1 submits external audio + outline
        audio_up2 = SimpleUploadedFile('team_talk.mp3', b'ID3' + b'\x00' * 256, content_type='audio/mpeg')
        c1.post(reverse('lms:api_speaking_external_submit', args=[item_spk.id]), {
            'audio_file': audio_up2,
            'prompt_code': 'DE01',
            'outline_text': '1. Intro\n2. Solutions',
            'grp_checkin_submitted': '1',
            f'grp_checkin_present_{self.students[0][1].id}': '1',
            f'grp_checkin_present_{self.students[1][1].id}': '1',
        }, follow=True)
        att_s = Attempt.objects.filter(course_item=item_spk, task_group=gs1).first()
        self.assertIsNotNone(att_s)
        # Teammate c2 can access speaking audio & review; unassigned c4 gets 403
        self.assertEqual(c2.get(reverse('lms:attempt_review', args=[att_s.id])).status_code, 200)
        self.assertEqual(c2.get(reverse('lms:secure_speaking_audio', args=[att_s.id])).status_code, 200)
        self.assertEqual(c4.get(reverse('lms:secure_speaking_audio', args=[att_s.id])).status_code, 403)
        # Teacher audits & approves 100% -> both teammates receive 8.50
        c_gv.post(reverse('lms:item_group_approve_grades', args=[att_s.id]), {
            'group_score': '8.50',
            'quick_approve_all': '1',
        }, follow=True)
        self.assertEqual(GradeEntry.objects.get(course_item=item_spk, profile=self.students[0][1]).final_score, Decimal('8.50'))
        self.assertEqual(GradeEntry.objects.get(course_item=item_spk, profile=self.students[1][1]).final_score, Decimal('8.50'))



