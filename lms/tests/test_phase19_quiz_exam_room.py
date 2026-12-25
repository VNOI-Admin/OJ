"""Phase 19 Tests: CT 2018 Quiz Fixed A/B/C/D Shuffling, Regrade Remapping,
2-Column Exam Room (Classroom + Open QR), Student Review & Teacher 2-Pane Review."""

import json
import re
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Module,
    OpenAccessShare,
    Question,
    Quiz,
    QuizQuestion,
    Resource,
    Subject,
    Topic,
)
from lms.resources.registry import get_handler
from lms.services.scoring import (
    build_quiz_attempt_snapshot,
    grade_quiz_attempt,
    regrade_course_item_quiz,
    sanitize_snapshot_for_client,
)


class QuizExamRoomAndShufflingTest(TestCase):
    def setUp(self):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        self.teacher = User.objects.create_user(
            'gv_q19', 'gv19@test.local', 'pass1234', first_name='Cô', last_name='Lan'
        )
        self.teacher.user_permissions.add(perm)
        self.stu = User.objects.create_user(
            'hs_q19', 'hs19@test.local', 'pass1234', first_name='Nguyễn', last_name='Minh Anh'
        )
        self.prof_gv = Profile.objects.create(user=self.teacher)
        self.prof_stu = Profile.objects.create(user=self.stu)

        self.subj = Subject.objects.create(code='TIN19', name='Tin học 11')
        self.topic = Topic.objects.create(
            subject=self.subj, code='TIN11_SECRET', name='Chủ đề Bí Mật Ẩn Với HS', grade_level=11
        )
        self.course = Course.objects.create(
            title='Khóa Tin 11', owner=self.prof_gv, subject=self.subj, grade_level=11
        )
        self.cls = Classroom.objects.create(
            name='11A1_TEST', course=self.course, created_by=self.prof_gv
        )
        ClassEnrollment.objects.create(
            classroom=self.cls, profile=self.prof_gv, role='teacher', status='active'
        )
        ClassEnrollment.objects.create(
            classroom=self.cls, profile=self.prof_stu, role='student', status='active'
        )
        self.mod = Module.objects.create(course=self.course, title='Kiểm tra giữa kì', order=1)

        # Standalone MCQ
        self.q_mcq = Question.objects.create(
            owner=self.prof_gv,
            subject=self.subj,
            topic=self.topic,
            question_type='mcq',
            cognitive_level='VD',
            stem='Thủ đô của Việt Nam là thành phố nào?',
            explanation='Hà Nội là thủ đô của nước CHXHCN Việt Nam.',
            payload={
                'choices': [
                    {'key': 'A', 'text': 'Đà Nẵng'},
                    {'key': 'B', 'text': 'Hà Nội'},
                    {'key': 'C', 'text': 'Huế'},
                    {'key': 'D', 'text': 'Cần Thơ'},
                ],
                'correct': 'B',
            },
        )
        # Standalone True/False (4 statements)
        self.q_tf = Question.objects.create(
            owner=self.prof_gv,
            subject=self.subj,
            topic=self.topic,
            question_type='true_false',
            cognitive_level='TH',
            stem='Xét các phát biểu về hệ nhị phân:',
            explanation='Hệ nhị phân dùng cơ số 2.',
            payload={
                'statements': [
                    {'key': 'a', 'text': '1 Byte gồm 8 bit', 'is_true': True},
                    {'key': 'b', 'text': '1010 trong hệ 2 bằng 12 hệ 10', 'is_true': False},
                    {'key': 'c', 'text': 'Hệ nhị phân chỉ có 2 chữ số 0 và 1', 'is_true': True},
                    {'key': 'd', 'text': '1 KB bằng 100 bit', 'is_true': False},
                ],
            },
        )
        # Composite Cluster with MCQ sub-question (shuffle_sub_choices=True)
        self.q_cluster = Question.objects.create(
            owner=self.prof_gv,
            subject=self.subj,
            topic=self.topic,
            question_type='cluster',
            cognitive_level='NB',
            stem='Đoạn dữ liệu chung về SQL.',
            payload={
                'passage_title': 'Dữ liệu SQL',
                'shuffle_sub_questions': False,
                'shuffle_sub_choices': True,
                'sub_questions': [
                    {
                        'id': 'sq1',
                        'question_type': 'mcq',
                        'stem': 'Lệnh nào tạo bảng mới?',
                        'points': '2.00',
                        'choices': [
                            {'key': 'A', 'text': 'SELECT'},
                            {'key': 'B', 'text': 'UPDATE'},
                            {'key': 'C', 'text': 'CREATE TABLE'},
                            {'key': 'D', 'text': 'DELETE'},
                        ],
                        'correct': 'C',
                        'explanation': 'CREATE TABLE dùng để tạo bảng.',
                    },
                ],
            },
        )

        self.quiz = Quiz.objects.create(
            title='Đề kiểm tra CT 2018 chuẩn',
            owner=self.prof_gv,
            subject=self.subj,
            shuffle_questions=False,
            shuffle_choices=True,
            tf_scoring_mode='progressive',
            review_policy='after_submit',
        )
        QuizQuestion.objects.create(quiz=self.quiz, question=self.q_mcq, order=1, points=Decimal('4.00'))
        QuizQuestion.objects.create(quiz=self.quiz, question=self.q_tf, order=2, points=Decimal('4.00'))
        QuizQuestion.objects.create(quiz=self.quiz, question=self.q_cluster, order=3, points=Decimal('2.00'))

        self.res = Resource.objects.create(
            title='Bài kiểm tra 2018', owner=self.prof_gv, subject=self.subj, handler_code='quiz'
        )
        get_handler('quiz').on_save(self.res, {'quiz': self.quiz}, user=self.teacher)
        self.ci = CourseItem.objects.create(
            module=self.mod,
            resource=self.res,
            pinned_version=self.res.current_version,
            max_score=Decimal('10.00'),
            config={'time_limit_minutes': 30, 'scores_published': True},
        )

    def test_mcq_choice_shuffling_fixes_abcd_labels_and_remaps_regrade(self):
        """Shuffling MCQ choices MUST keep display labels strictly A, B, C, D and remap correct key + regrade."""
        seen_correct_letters = set()
        seen_sub_correct_letters = set()

        for _ in range(25):
            snap = build_quiz_attempt_snapshot(self.quiz)
            q_mcq_s = snap['questions'][0]
            # 1. Display keys MUST ALWAYS be strictly A, B, C, D in order
            self.assertEqual([c['key'] for c in q_mcq_s['choices']], ['A', 'B', 'C', 'D'])
            # 2. The choice at snap['correct'] MUST literally be 'Hà Nội' (orig_key='B')
            chosen_correct_choice = next(c for c in q_mcq_s['choices'] if c['key'] == q_mcq_s['correct'])
            self.assertEqual(chosen_correct_choice['text'], 'Hà Nội')
            self.assertEqual(chosen_correct_choice['orig_key'], 'B')
            seen_correct_letters.add(q_mcq_s['correct'])

            # 3. Same invariant for composite MCQ sub-questions
            q_cl_s = snap['questions'][2]
            sq1 = q_cl_s['sub_questions'][0]
            self.assertEqual([c['key'] for c in sq1['choices']], ['A', 'B', 'C', 'D'])
            sub_cor = next(c for c in sq1['choices'] if c['key'] == sq1['correct'])
            self.assertEqual(sub_cor['text'], 'CREATE TABLE')
            self.assertEqual(sub_cor['orig_key'], 'C')
            seen_sub_correct_letters.add(sq1['correct'])

            # 4. Sanitized client snapshot MUST NOT leak correct, orig_key, cognitive_level, or topic_name
            client_snap = sanitize_snapshot_for_client(snap)
            raw_json = json.dumps(client_snap, ensure_ascii=False)
            self.assertNotIn('orig_key', raw_json)
            self.assertNotIn('"correct"', raw_json)
            self.assertNotIn('Chủ đề Bí Mật', raw_json)
            self.assertNotIn('cognitive_level', raw_json)

        self.assertGreater(len(seen_correct_letters), 1, 'MCQ choices should actually shuffle across attempts')
        self.assertGreater(len(seen_sub_correct_letters), 1, 'Cluster MCQ sub-choices should actually shuffle')

        # 5. Grade attempt with the mapped display letter -> 100% score; then update live key & regrade!
        snap = build_quiz_attempt_snapshot(self.quiz)
        mcq_s = snap['questions'][0]
        cl_sq1 = snap['questions'][2]['sub_questions'][0]
        att = Attempt.objects.create(
            course_item=self.ci,
            profile=self.prof_stu,
            attempt_number=1,
            status='submitted',
            submitted_at=timezone.now(),
            max_score=Decimal('10.00'),
            attempt_snapshot=snap,
            answers={
                str(self.q_mcq.id): mcq_s['correct'],  # 'Hà Nội'
                str(self.q_tf.id): {'a': True, 'b': False, 'c': True, 'd': False},
                str(self.q_cluster.id): {'sq1': cl_sq1['correct']},  # 'CREATE TABLE'
            },
        )
        grade_quiz_attempt(att, att.answers)
        att.refresh_from_db()
        self.assertEqual(att.score, Decimal('10.00'))

        # Teacher changes live MCQ answer key from 'B' (Hà Nội) to 'C' (Huế) and runs regrade
        hue_display_key = next(c['key'] for c in mcq_s['choices'] if c['text'] == 'Huế')
        self.q_mcq.payload['correct'] = 'C'
        self.q_mcq.save(update_fields=['payload'])

        regraded_n = regrade_course_item_quiz(self.ci)
        self.assertEqual(regraded_n, 1)
        att.refresh_from_db()
        # Snapshot's correct letter must now point to Huế's display key, NOT raw 'C'!
        self.assertEqual(att.attempt_snapshot['questions'][0]['correct'], hue_display_key)
        # Student picked Hà Nội -> MCQ now 0/4, TF 4/4, Cluster 2/2 -> total 6.00
        self.assertEqual(att.score, Decimal('6.00'))

    def test_student_exam_room_ui_hides_metadata_and_shows_sidebar_navigator_and_review(self):
        """Classroom Quiz active room & post-submit review + Teacher 2-pane review."""
        c_stu = Client()
        c_stu.force_login(self.stu)
        play_url = reverse('lms:course_item_play', args=[self.ci.id])

        r_start = c_stu.get(play_url + '?start=1')
        self.assertEqual(r_start.status_code, 200)
        html = r_start.content.decode('utf-8')

        # 2-column Exam Room essentials present
        self.assertIn('id="lms-quiz-exam-room"', html)
        self.assertIn('id="lms-quiz-sidebar"', html)
        self.assertIn('id="lms-quiz-sidebar-clock"', html)
        self.assertIn('id="lms-qnav-grid"', html)
        self.assertIn('id="lms-quiz-submit-modal"', html)
        self.assertIn('Minh Anh', html)
        self.assertIn('11A1_TEST', html)

        # Must NOT leak topic_name or cognitive_level on student exam cards!
        self.assertNotIn('Chủ đề Bí Mật Ẩn Với HS', html)

        # Verify A. B. C. D. appear strictly in order inside the first MCQ group
        att = Attempt.objects.get(course_item=self.ci, profile=self.prof_stu)
        mcq_keys_rendered = re.findall(
            r'<span class="lms-quiz-choice-key">([A-D])\.</span>',
            html,
        )
        self.assertGreaterEqual(len(mcq_keys_rendered), 8)  # 4 for standalone MCQ + 4 for cluster MCQ
        self.assertEqual(mcq_keys_rendered[:4], ['A', 'B', 'C', 'D'])
        self.assertEqual(mcq_keys_rendered[4:8], ['A', 'B', 'C', 'D'])

        # Submit with intentional wrong MCQ choice to test Student Review + Teacher 2-pane Review
        mcq_s = att.attempt_snapshot['questions'][0]
        wrong_key = next(c['key'] for c in mcq_s['choices'] if c['key'] != mcq_s['correct'])
        cl_sq1 = att.attempt_snapshot['questions'][2]['sub_questions'][0]
        r_sub = c_stu.post(
            reverse('lms:quiz_submit', args=[att.id]),
            {
                f'q_{self.q_mcq.id}': wrong_key,
                f'q_{self.q_tf.id}_a': 'true',
                f'q_{self.q_tf.id}_b': 'false',
                f'q_{self.q_tf.id}_c': 'true',
                f'q_{self.q_tf.id}_d': 'false',
                f'q_{self.q_cluster.id}_sub_sq1': cl_sq1['correct'],
            },
            follow=True,
        )
        self.assertEqual(r_sub.status_code, 200)
        rev_html = r_sub.content.decode('utf-8')
        # Student Review shows 2-column review room, all 4 MCQ options, correct/wrong badges, and TF table
        self.assertIn('id="lms-quiz-review-room"', rev_html)
        self.assertIn('is-rev-correct', rev_html)
        self.assertIn('is-rev-wrong', rev_html)
        self.assertIn('Hà Nội', rev_html)
        self.assertIn('Đà Nẵng', rev_html)
        self.assertIn('1 Byte gồm 8 bit', rev_html)
        self.assertIn('Hà Nội là thủ đô của nước CHXHCN Việt Nam.', rev_html)

        # When teacher locks scores_published=False, student review MUST hide answers & score!
        self.ci.config['scores_published'] = False
        self.ci.save(update_fields=['config'])
        r_locked = c_stu.get(play_url + f'?review={att.id}')
        self.assertEqual(r_locked.status_code, 200)
        locked_html = r_locked.content.decode('utf-8')
        self.assertNotIn('id="lms-quiz-review-room"', locked_html)
        self.assertNotIn('Hà Nội là thủ đô của nước CHXHCN Việt Nam.', locked_html)

        # Teacher 2-pane review renders full 4 MCQ choices + full 4 True/False statements!
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        split_html = r_split.content.decode('utf-8')
        self.assertIn('Hà Nội', split_html)
        self.assertIn('Đà Nẵng', split_html)
        self.assertIn('(HS chọn)', split_html)
        self.assertIn('1 Byte gồm 8 bit', split_html)

    def test_open_qr_quiz_uses_shared_exam_room_and_fixed_abcd(self):
        """Open QR Quiz player also uses the shared 2-column exam room & fixed A.B.C.D. without metadata leaks."""
        share = OpenAccessShare.objects.create(
            owner=self.prof_gv,
            resource=self.res,
            title='Đề QR 2018',
            max_score=Decimal('10.00'),
            time_limit_minutes=20,
            is_active=True,
        )
        c = Client()
        r_ci = c.post(
            reverse('lms:open_share_checkin', args=[share.access_code]),
            {'full_name': 'Trần Gia Bảo', 'class_name': '11A2', 'student_code': 'HS009'},
            follow=True,
        )
        self.assertEqual(r_ci.status_code, 200)
        html = r_ci.content.decode('utf-8')
        self.assertIn('id="lms-quiz-exam-room"', html)
        self.assertIn('id="lms-quiz-sidebar"', html)
        self.assertIn('id="lms-quiz-sidebar-clock"', html)
        self.assertIn('Trần Gia Bảo', html)
        self.assertNotIn('Chủ đề Bí Mật Ẩn Với HS', html)
        keys = re.findall(r'<span class="lms-quiz-choice-key">([A-D])\.</span>', html)
        self.assertEqual(keys[:4], ['A', 'B', 'C', 'D'])
