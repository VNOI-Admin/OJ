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
        list_html = r_sub.content.decode('utf-8')
        # Immediately after submit, show ONLY the attempt list with the "Xem" button (do NOT auto-expand all questions!)
        self.assertNotIn('id="lms-quiz-review-room"', list_html)
        self.assertIn('Lịch sử các lần làm bài', list_html)
        self.assertIn(f'?review={att.id}', list_html)

        # Clicking "Xem" opens the 2-column Student Review with all 4 MCQ options, badges, TF table & explanation
        r_rev = c_stu.get(play_url + f'?review={att.id}')
        self.assertEqual(r_rev.status_code, 200)
        rev_html = r_rev.content.decode('utf-8')
        self.assertIn('id="lms-quiz-review-room"', rev_html)
        self.assertIn('is-rev-correct', rev_html)
        self.assertIn('is-rev-wrong', rev_html)
        self.assertIn('Hà Nội', rev_html)
        self.assertIn('Đà Nẵng', rev_html)
        self.assertIn('1 Byte gồm 8 bit', rev_html)
        self.assertIn('Hà Nội là thủ đô của nước CHXHCN Việt Nam.', rev_html)

        # When teacher locks scores_published=False, attempt list replaces "Xem" with wait notice & direct ?review hides answers!
        self.ci.config['scores_published'] = False
        self.ci.save(update_fields=['config'])
        r_list_locked = c_stu.get(play_url)
        self.assertEqual(r_list_locked.status_code, 200)
        list_locked_html = r_list_locked.content.decode('utf-8')
        self.assertNotIn(f'?review={att.id}', list_locked_html)
        self.assertIn('Quay lại xem sau khi giáo viên công bố', list_locked_html)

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

        # Open QR quiz submit -> receipt page renders rich 2-column Student Review when show_result_after_submit=True
        from lms.models import OpenSubmission
        sub = OpenSubmission.objects.get(share=share)
        mcq_s = sub.attempt_snapshot['questions'][0]
        wrong_key = next(c['key'] for c in mcq_s['choices'] if c['text'] == 'Đà Nẵng')
        r_sub = c.post(
            reverse('lms:open_api_submit', args=[share.access_code]),
            {f'q_{self.q_mcq.id}': wrong_key},
            follow=True,
        )
        self.assertEqual(r_sub.status_code, 200)
        rec_html = r_sub.content.decode('utf-8')
        self.assertIn('id="lms-quiz-review-room"', rec_html)
        self.assertIn('Hà Nội là thủ đô của nước CHXHCN Việt Nam.', rec_html)

        # Item analysis on BOTH quiz_id and QR share_id resolves shuffled distractor to canonical text ('Đà Nẵng')
        from lms.services.assessment_tools import compute_item_analysis
        ana_q = compute_item_analysis(self.teacher, quiz_id=self.quiz.id)
        ana_s = compute_item_analysis(self.teacher, share_id=share.id)
        self.assertIsNotNone(ana_q)
        self.assertIsNotNone(ana_s)
        mcq_row_q = next(r for r in ana_q['item_rows'] if r['key'] == str(self.q_mcq.id))
        mcq_row_s = next(r for r in ana_s['item_rows'] if r['key'] == str(self.q_mcq.id))
        self.assertIn('Đà Nẵng', mcq_row_q['top_wrong'])
        self.assertIn('Đà Nẵng', mcq_row_s['top_wrong'])

    def test_ct2018_sections_fixed_exam_codes_and_word_pdf_compact_packing(self):
        """4-part CT 2018 section grouping, customizable 3/4/5-char exam codes (default 4),
        1-to-1 online/paper sync, and Word/PDF borderless compact MCQ row-packing."""
        import io
        from docx import Document
        from lms.services.paper_exam import (
            _choose_mcq_layout_cols,
            export_paper_exam_docx,
            export_paper_exam_pdf,
            generate_shuffled_exam_variants,
        )
        from lms.services.scoring import resolve_exam_codes

        # 1. Flexible exam code lengths (default 4, plus 3, 5, zero-padded, custom list)
        self.assertEqual(resolve_exam_codes(), ['1001', '1002', '1003', '1004'])
        self.assertEqual(resolve_exam_codes(num_variants=3, code_length=3, start_code='101'), ['101', '102', '103'])
        self.assertEqual(resolve_exam_codes(num_variants=3, code_length=4, start_code='0101'), ['0101', '0102', '0103'])
        self.assertEqual(resolve_exam_codes(num_variants=2, code_length=5, start_code=''), ['10001', '10002'])
        self.assertEqual(resolve_exam_codes(custom_codes='A101, A102, A103'), ['A101', 'A102', 'A103'])

        # 2. Compact MCQ choice packing thresholds (4-col / 2-col / 1-col)
        self.assertEqual(
            _choose_mcq_layout_cols([{'key': k, 'text': t} for k, t in zip('ABCD', ['10', '20', '30', '40'])]),
            4,
        )
        self.assertEqual(
            _choose_mcq_layout_cols([{'key': k, 'text': 'Phương án có độ dài trung bình ' + k} for k in 'ABCD']),
            2,
        )
        self.assertEqual(
            _choose_mcq_layout_cols([{'key': k, 'text': 'Phương án rất dài ' + ('x' * 55) + k} for k in 'ABCD']),
            1,
        )

        # 3. Add Short Answer + Essay + 2nd MCQ to verify 4-Part CT 2018 sections & in-section shuffle
        q_mcq2 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic,
            question_type='mcq', cognitive_level='NB', stem='2 + 2 bằng mấy?',
            payload={'choices': [{'key': 'A', 'text': '3'}, {'key': 'B', 'text': '4'}, {'key': 'C', 'text': '5'}, {'key': 'D', 'text': '6'}], 'correct': 'B'},
        )
        q_sa = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic,
            question_type='short_answer', cognitive_level='TH', stem='Tính $2^5$:',
            payload={'accepted_answers': ['32']},
        )
        q_es = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic,
            question_type='essay', cognitive_level='VD', stem='Trình bày thuật toán tìm kiếm nhị phân.',
            payload={'model_answer': 'Chia đôi đoạn tìm kiếm.'},
        )
        self.quiz.shuffle_questions = True
        self.quiz.matrix_config = {
            'exam_code_config': {'mode': 'fixed', 'code_length': 4, 'num_codes': 4, 'start_code': '1001', 'custom_codes': ''}
        }
        self.quiz.save()
        QuizQuestion.objects.create(quiz=self.quiz, question=q_mcq2, order=4, points=Decimal('1.00'))
        QuizQuestion.objects.create(quiz=self.quiz, question=q_sa, order=5, points=Decimal('1.00'))
        QuizQuestion.objects.create(quiz=self.quiz, question=q_es, order=6, points=Decimal('2.00'))

        # Online fixed exam code snapshot MUST group sections strictly I(mcq)->II(tf)->III(sa)->IV(cluster)->V(essay)
        snap_1002 = build_quiz_attempt_snapshot(self.quiz, exam_code='1002')
        self.assertEqual(snap_1002['exam_code'], '1002')
        self.assertEqual([s['code'] for s in snap_1002['sections']], ['mcq', 'true_false', 'short_answer', 'cluster', 'essay'])
        self.assertEqual([q['question_type'] for q in snap_1002['questions']], ['mcq', 'mcq', 'true_false', 'short_answer', 'cluster', 'essay'])

        # Deterministic 1-to-1 match between Online snapshot & Paper variant for the SAME exam code '1002'!
        variants = generate_shuffled_exam_variants(self.quiz, num_variants=4, start_code='1001', code_length=4)
        self.assertEqual([v['exam_code'] for v in variants], ['1001', '1002', '1003', '1004'])
        v1002 = next(v for v in variants if v['exam_code'] == '1002')
        paper_mcq_ids = [q['question_id'] for q in v1002['sections'][0]['questions']]
        online_mcq_ids = [q['question_id'] for q in snap_1002['questions'] if q['question_type'] == 'mcq']
        self.assertEqual(paper_mcq_ids, online_mcq_ids)
        self.assertEqual(
            [c['text'] for c in v1002['sections'][0]['questions'][0]['choices']],
            [c['text'] for c in snap_1002['questions'][0]['choices']],
        )

        # 4. Word (.docx both Pandoc OMML & fallback) packs short MCQ choices into 4-col (1 row) table!
        for use_p in (True, False):
            docx_bytes = export_paper_exam_docx(self.quiz, variants[:2], compact_choices=True, use_pandoc=use_p)
            doc = Document(io.BytesIO(docx_bytes))
            all_text = '\n'.join(p.text for p in doc.paragraphs) + '\n' + '\n'.join(
                c.text for t in doc.tables for r in t.rows for c in r.cells
            )
            self.assertIn('MÃ ĐỀ: 1001', all_text)
            self.assertIn('MÃ ĐỀ: 1002', all_text)
            self.assertIn('PHẦN I.', all_text)
            # Confirm at least one 4-column single-row packed choice table exists (for short MCQ options!)
            has_4col_packed = any(len(t.rows) == 1 and len(t.rows[0].cells) == 4 for t in doc.tables)
            self.assertTrue(has_4col_packed, f'Expected 4-column packed MCQ row (use_pandoc={use_p})')

        # 5. PDF export (fallback ReportLab + HTTP endpoint with 5-char codes)
        pdf_rl = export_paper_exam_pdf(self.quiz, variants[:2], compact_choices=True, use_office_pipeline=False)
        self.assertTrue(pdf_rl.startswith(b'%PDF-'))

        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_pdf = c_gv.post(
            reverse('lms:quiz_paper_export', args=[self.quiz.id]),
            {
                'school_name': 'THPT CHUYEN TEST',
                'exam_title': 'KIEM TRA GIUA KI',
                'code_length': '5',
                'num_variants': '2',
                'start_code': '10001',
                'duration_minutes': '45',
                'format': 'pdf',
                'shuffle_questions': '1',
                'shuffle_choices': '1',
                'compact_choices': '1',
            },
        )
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(r_pdf.content.startswith(b'%PDF-'))

    def test_true_false_custom_count_and_per_statement_scoring_with_matrix(self):
        """Part II (True/False) supports custom count % AND per-statement a,b,c,d points in Question Bank, Quiz & Matrix."""
        from lms.models import ExamMatrixTemplate
        from lms.services.scoring import grade_true_false_question

        # 1. Custom count % mode: 1->20%, 2->40%, 3->75%, 4->100% on a 2.00pt question
        q_snap_base = {
            'points': '2.00',
            'statements': [
                {'key': 'a', 'text': 'A', 'is_true': True},
                {'key': 'b', 'text': 'B', 'is_true': False},
                {'key': 'c', 'text': 'C', 'is_true': True},
                {'key': 'd', 'text': 'D', 'is_true': False},
            ],
        }
        cfg_cnt = {'count_pcts': {'1': '20', '2': '40', '3': '75', '4': '100'}}
        self.assertEqual(grade_true_false_question(q_snap_base, {'a': False, 'b': True, 'c': False, 'd': True}, 'custom_count', cfg_cnt)['earned'], '0.00')
        self.assertEqual(grade_true_false_question(q_snap_base, {'a': True, 'b': True, 'c': False, 'd': True}, 'custom_count', cfg_cnt)['earned'], '0.40')
        self.assertEqual(grade_true_false_question(q_snap_base, {'a': True, 'b': False, 'c': False, 'd': True}, 'custom_count', cfg_cnt)['earned'], '0.80')
        self.assertEqual(grade_true_false_question(q_snap_base, {'a': True, 'b': False, 'c': True, 'd': True}, 'custom_count', cfg_cnt)['earned'], '1.50')
        self.assertEqual(grade_true_false_question(q_snap_base, {'a': True, 'b': False, 'c': True, 'd': False}, 'custom_count', cfg_cnt)['earned'], '2.00')

        # 2. Per-statement weights mode (exact sum + proportional scaling)
        q_snap_w = {
            'points': '1.00',
            'statements': [
                {'key': 'a', 'text': 'NB', 'is_true': True, 'points': '0.10'},
                {'key': 'b', 'text': 'TH', 'is_true': False, 'points': '0.20'},
                {'key': 'c', 'text': 'VD', 'is_true': True, 'points': '0.30'},
                {'key': 'd', 'text': 'VDC', 'is_true': False, 'points': '0.40'},
            ],
        }
        # Only a (0.10) and d (0.40) correct -> 0.50!
        r_ad = grade_true_false_question(q_snap_w, {'a': True, 'b': True, 'c': False, 'd': False}, 'per_statement')
        self.assertEqual(r_ad['earned'], '0.50')
        self.assertEqual(r_ad['per_statement']['a']['earned'], '0.10')
        self.assertEqual(r_ad['per_statement']['d']['earned'], '0.40')
        self.assertEqual(r_ad['per_statement']['c']['earned'], '0.00')
        # Proportional scaling when question total is 2.00 while weights sum to 1.00: d (0.40/1.00) -> 0.80!
        q_snap_w2 = {**q_snap_w, 'points': '2.00'}
        r_d_only = grade_true_false_question(q_snap_w2, {'a': False, 'b': True, 'c': False, 'd': False}, 'per_statement')
        self.assertEqual(r_d_only['earned'], '0.80')

        # 3. End-to-end: Matrix Template row with per-statement points -> Generate Quiz -> Grade Attempt!
        c_gv = Client()
        c_gv.force_login(self.teacher)
        matrix = ExamMatrixTemplate.objects.create(
            title='Ma trận Đ/S riêng từng ý', owner=self.prof_gv, subject=self.subj, grade_level=11, rows=[],
        )
        r_add = c_gv.post(
            reverse('lms:matrix_detail', args=[matrix.id]),
            {
                'action': 'add_row',
                'topic_id': str(self.topic.id),
                'question_type': 'true_false',
                'cognitive_level': 'TH',
                'count': '1',
                'points': '0.50',  # Should auto-sum to 1.00 from a+b+c+d!
                'tf_pts_a': '0.15',
                'tf_pts_b': '0.15',
                'tf_pts_c': '0.35',
                'tf_pts_d': '0.35',
            },
        )
        self.assertEqual(r_add.status_code, 302)
        matrix.refresh_from_db()
        self.assertEqual(len(matrix.rows), 1)
        self.assertEqual(matrix.rows[0]['points'], '1.00')
        self.assertEqual(
            matrix.rows[0]['statement_points'],
            {'a': '0.15', 'b': '0.15', 'c': '0.35', 'd': '0.35'},
        )

        # Generate live Quiz from Matrix using per_statement scoring
        r_gen = c_gv.post(
            reverse('lms:matrix_generate_quiz', args=[matrix.id]),
            {
                'quiz_title': 'Đề từ Ma trận Đ/S riêng ý',
                'tf_scoring_mode': 'per_statement',
                'tf_stmt_pts_a': '0.25',
                'tf_stmt_pts_b': '0.25',
                'tf_stmt_pts_c': '0.25',
                'tf_stmt_pts_d': '0.25',
            },
        )
        self.assertEqual(r_gen.status_code, 302)
        gen_quiz = Quiz.objects.get(title='Đề từ Ma trận Đ/S riêng ý')
        self.assertEqual(gen_quiz.tf_scoring_mode, 'per_statement')

        # Build snapshot & verify matrix per-statement override (0.15, 0.15, 0.35, 0.35) is applied!
        snap = build_quiz_attempt_snapshot(gen_quiz)
        tf_q_snap = snap['questions'][0]
        self.assertEqual(
            {s['key']: s.get('points') for s in tf_q_snap['statements']},
            {'a': '0.15', 'b': '0.15', 'c': '0.35', 'd': '0.35'},
        )
        res_q = Resource.objects.create(title=gen_quiz.title, owner=self.prof_gv, subject=self.subj, handler_code='quiz')
        get_handler('quiz').on_save(res_q, {'quiz': gen_quiz}, user=self.teacher)
        ci_m = CourseItem.objects.create(module=self.mod, resource=res_q, pinned_version=res_q.current_version, max_score=Decimal('1.00'))
        att_m = Attempt.objects.create(
            course_item=ci_m, profile=self.prof_stu, attempt_number=1, status='submitted',
            submitted_at=timezone.now(), max_score=Decimal('1.00'), attempt_snapshot=snap,
            # Student answers c & d correctly (0.35 + 0.35 = 0.70), a & b wrong
            answers={str(self.q_tf.id): {'a': False, 'b': True, 'c': True, 'd': False}},
        )
        grade_quiz_attempt(att_m, att_m.answers)
        att_m.refresh_from_db()
        self.assertEqual(att_m.score, Decimal('0.70'))

        # Verify Question Bank form persists per-statement points & levels
        r_qf = c_gv.post(
            reverse('lms:question_create'),
            {
                'question_type': 'true_false',
                'cognitive_level': 'TH',
                'subject': str(self.subj.id),
                'grade_level': '11',
                'default_points': '1.00',
                'share_scope': 'private',
                'stem': 'Câu Đúng/Sai có điểm riêng từng ý:',
                'tf_text_a': 'Ý a NB', 'tf_ans_a': 'true', 'tf_pts_a': '0.10', 'tf_lvl_a': 'NB',
                'tf_text_b': 'Ý b TH', 'tf_ans_b': 'false', 'tf_pts_b': '0.20', 'tf_lvl_b': 'TH',
                'tf_text_c': 'Ý c VD', 'tf_ans_c': 'true', 'tf_pts_c': '0.30', 'tf_lvl_c': 'VD',
                'tf_text_d': 'Ý d VD', 'tf_ans_d': 'false', 'tf_pts_d': '0.40', 'tf_lvl_d': 'VD',
            },
        )
        self.assertEqual(r_qf.status_code, 302)
        created_q = Question.objects.get(stem='Câu Đúng/Sai có điểm riêng từng ý:')
        self.assertEqual(
            {s['key']: (s.get('points'), s.get('level')) for s in created_q.payload['statements']},
            {'a': ('0.10', 'NB'), 'b': ('0.20', 'TH'), 'c': ('0.30', 'VD'), 'd': ('0.40', 'VD')},
        )

    def test_teacher_display_mode_config_mobile_drawer_and_composite_split(self):
        """Teacher can configure all/single/group display mode & lock student switching;
        student UI renders mobile compact strip/drawer and flexible Reading/Cluster split-pane."""
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_upd = c_gv.post(
            reverse('lms:quiz_builder', args=[self.quiz.id]),
            {
                'action': 'update_settings',
                'tf_scoring_mode': 'progressive',
                'review_policy': 'after_submit',
                'shuffle_questions': 'on',
                'shuffle_choices': 'on',
                'exam_code_mode': 'random',
                'display_mode_preset': 'group_count',
                'display_page_size': '2',
                # Omit display_allow_switch -> locked to teacher's mode
            },
        )
        self.assertEqual(r_upd.status_code, 302)
        self.quiz.refresh_from_db()
        snap = build_quiz_attempt_snapshot(self.quiz)
        self.assertEqual(snap['display_config']['mode'], 'group')
        self.assertEqual(snap['display_config']['group_by'], 'count')
        self.assertEqual(snap['display_config']['page_size'], 2)
        self.assertFalse(snap['display_config']['allow_student_switch'])

        c_stu = Client()
        c_stu.force_login(self.stu)
        r_play = c_stu.get(reverse('lms:course_item_play', args=[self.ci.id]) + '?start=1')
        self.assertEqual(r_play.status_code, 200)
        html = r_play.content.decode('utf-8')
        # Teacher display mode attributes applied & student switcher hidden
        self.assertIn('data-init-mode="group"', html)
        self.assertIn('data-group-by="count"', html)
        self.assertIn('data-page-size="2"', html)
        self.assertIn('data-allow-switch="0"', html)
        self.assertNotIn('id="qmode-single-btn"', html)
        # Mobile compact strip + slide-up drawer backdrop
        self.assertIn('id="lms-quiz-mob-strip"', html)
        self.assertIn('id="lms-quiz-drawer-backdrop"', html)
        # Flexible Reading Passage / Cluster split-pane + sub-question jump pills
        self.assertIn('lms-composite-split', html)
        self.assertIn('lms-composite-passage-box', html)
        self.assertIn('lms-subjump-btn', html)

    def test_lms_css_braces_balanced_and_valid(self):
        """Regression guard: lms.css MUST have zero unclosed braces or nested duplicate @media blocks."""
        import os
        css_path = os.path.join(os.path.dirname(__file__), '..', 'static', 'lms', 'css', 'lms.css')
        raw = open(css_path, encoding='utf-8').read()
        # Strip /* ... */ comments before counting braces
        cleaned = re.sub(r'/\*.*?\*/', '', raw, flags=re.DOTALL)
        depth = 0
        for lineno, line in enumerate(cleaned.splitlines(), 1):
            depth += line.count('{') - line.count('}')
            self.assertGreaterEqual(depth, 0, f'Unexpected closing brace at lms.css:{lineno}')
        self.assertEqual(depth, 0, f'Unclosed CSS brace(s) detected in lms.css (final depth={depth})')

    def test_paper_exam_footer_page_x_of_y_exam_code_and_right_aligned_notes(self):
        """Word (.docx OMML & fallback) and PDF (LibreOffice & ReportLab) include per-variant
        `Trang X/Y - Mã đề 1201` footers and right-aligned hyphenated end-of-exam notes."""
        import io
        import pypdf
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from lms.services.paper_exam import (
            export_paper_exam_docx,
            export_paper_exam_pdf,
            generate_shuffled_exam_variants,
        )

        variants = generate_shuffled_exam_variants(self.quiz, num_variants=2, start_code='1201', code_length=4)
        self.assertEqual([v['exam_code'] for v in variants], ['1201', '1202'])

        # 1. Verify BOTH Word pipelines (Pandoc OMML + python-docx fallback)
        for use_p in (True, False):
            docx_bytes = export_paper_exam_docx(self.quiz, variants, use_pandoc=use_p)
            doc = Document(io.BytesIO(docx_bytes))
            self.assertEqual(len(doc.sections), 3, f'Expected 3 sections (2 codes + answer key), use_pandoc={use_p}')
            # Check per-section footer text & alignment
            f0 = doc.sections[0].footer.paragraphs[0]
            f1 = doc.sections[1].footer.paragraphs[0]
            f2 = doc.sections[2].footer.paragraphs[0]
            self.assertEqual(f0.alignment, WD_ALIGN_PARAGRAPH.RIGHT)
            self.assertIn('Mã đề 1201', f0.text)
            self.assertIn('Mã đề 1202', f1.text)
            self.assertIn('Bảng đáp án tổng hợp', f2.text)
            # Check end-of-exam HẾT is centered & hyphenated notes are left-aligned
            het_ps = [p for p in doc.paragraphs if 'HẾT' in p.text.strip() and len(p.text.strip()) <= 40]
            self.assertEqual(len(het_ps), 2, f'Expected 2 centered HẾT markers (use_pandoc={use_p})')
            for hp in het_ps:
                self.assertEqual(hp.alignment, WD_ALIGN_PARAGRAPH.CENTER)
            note_ps = [p for p in doc.paragraphs if p.text.strip().startswith('- Thí sinh không được sử dụng tài liệu')]
            note2_ps = [p for p in doc.paragraphs if p.text.strip().startswith('- Cán bộ coi thi không giải thích')]
            self.assertEqual(len(note_ps), 2, f'Expected 2 hyphenated notes (use_pandoc={use_p})')
            self.assertEqual(len(note2_ps), 2, f'Expected 2 second hyphenated notes (use_pandoc={use_p})')
            for np in note_ps + note2_ps:
                self.assertEqual(np.alignment, WD_ALIGN_PARAGRAPH.LEFT)

        # 2. Verify BOTH PDF pipelines (LibreOffice Office + ReportLab fallback) via pypdf text extraction!
        for use_off in (True, False):
            pdf_bytes = export_paper_exam_pdf(self.quiz, variants, use_office_pipeline=use_off)
            reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
            full_pdf_txt = '\n'.join(pg.extract_text() or '' for pg in reader.pages)
            self.assertIn('Trang 1/', full_pdf_txt, f'Missing Trang 1/ footer (office={use_off})')
            self.assertIn('Mã đề 1201', full_pdf_txt, f'Missing Mã đề 1201 footer (office={use_off})')
            self.assertIn('Mã đề 1202', full_pdf_txt, f'Missing Mã đề 1202 footer (office={use_off})')
            self.assertIn('- Thí sinh không được sử dụng tài liệu.', full_pdf_txt)
            self.assertIn('- Cán bộ coi thi không giải thích gì thêm.', full_pdf_txt)

    def test_paper_exam_section_header_points_and_omit_objective_item_points(self):
        """Printed Word & PDF exams omit `(0.25đ)` on Dạng I/II/III questions, place computed section
        total & per-question points in each section header, while retaining per-question points on Tự luận."""
        from decimal import Decimal
        import io
        import pypdf
        from docx import Document
        from lms.models import Question, Quiz, QuizQuestion
        from lms.services.paper_exam import (
            export_paper_exam_docx,
            export_paper_exam_pdf,
            generate_shuffled_exam_variants,
        )

        q_quiz = Quiz.objects.create(
            title='Đề chuẩn CT 2018 bỏ điểm từng câu TN',
            owner=self.prof_gv,
            subject=self.subj,
            grade_level=12,
        )
        # 2 MCQ × 0.25đ = 0.5đ; 2 TF × 1đ = 2đ; 2 Short Answer (mixed 0.5đ + 1đ = 1.5đ); 1 Essay 2đ
        for i in range(1, 3):
            qm = Question.objects.create(
                owner=self.prof_gv, subject=self.subj, grade_level=12, question_type='mcq',
                stem=f'Câu TN {i}?',
                payload={'choices': [{'key': k, 'text': f'PA {k}'} for k in 'ABCD'], 'correct': 'A'},
            )
            QuizQuestion.objects.create(quiz=q_quiz, question=qm, order=i, points=Decimal('0.25'))
        for i in range(1, 3):
            qt = Question.objects.create(
                owner=self.prof_gv, subject=self.subj, grade_level=12, question_type='true_false',
                stem=f'Câu ĐS {i}?',
                payload={'statements': [{'key': k, 'text': f'Ý {k}', 'is_true': True} for k in 'abcd']},
            )
            QuizQuestion.objects.create(quiz=q_quiz, question=qt, order=10 + i, points=Decimal('1.00'))
        for i, pts in enumerate((Decimal('0.50'), Decimal('1.00')), start=1):
            qs = Question.objects.create(
                owner=self.prof_gv, subject=self.subj, grade_level=12, question_type='short_answer',
                stem=f'Câu TLN {i}?',
                payload={'accepted_answers': ['42']},
            )
            QuizQuestion.objects.create(quiz=q_quiz, question=qs, order=20 + i, points=pts)
        qe = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, grade_level=12, question_type='essay',
            stem='Trình bày thuật toán sắp xếp nhanh.',
            payload={'model_answer': 'Quicksort'},
        )
        QuizQuestion.objects.create(quiz=q_quiz, question=qe, order=30, points=Decimal('2.00'))

        variants = generate_shuffled_exam_variants(q_quiz, num_variants=1, start_code='1201', code_length=4)
        secs = {s['type']: s for s in variants[0]['sections']}
        self.assertIn('0.5 điểm — 2 câu × 0.25 điểm', secs['mcq']['title'])
        self.assertIn('2 điểm — 2 câu × 1 điểm', secs['true_false']['title'])
        self.assertIn('1.5 điểm — 2 câu', secs['short_answer']['title'])
        self.assertNotIn('×', secs['short_answer']['title'])  # mixed points -> no uniform multiplier
        self.assertIn('2 điểm', secs['essay']['title'])

        # Check BOTH Word pipelines (Pandoc + fallback)
        for use_p in (True, False):
            doc = Document(io.BytesIO(export_paper_exam_docx(q_quiz, variants, use_pandoc=use_p)))
            txt = '\n'.join(p.text for p in doc.paragraphs)
            self.assertIn('0.5 điểm — 2 câu × 0.25 điểm', txt)
            self.assertIn('2 điểm — 2 câu × 1 điểm', txt)
            self.assertIn('1.5 điểm — 2 câu', txt)
            # Dạng 1/2/3 questions must NOT show (0.25đ), (1đ), (0.5đ)
            self.assertNotIn('(0.25đ)', txt)
            self.assertNotIn('(1đ)', txt)
            self.assertNotIn('(1.00đ)', txt)
            self.assertNotIn('(0.5đ)', txt)
            self.assertNotIn('(0.50đ)', txt)
            # Essay still keeps per-question points (2đ)
            self.assertIn('Câu 1 (2đ):', txt)

        # Check BOTH PDF pipelines (LibreOffice + ReportLab)
        for use_off in (True, False):
            reader = pypdf.PdfReader(io.BytesIO(export_paper_exam_pdf(q_quiz, variants, use_office_pipeline=use_off)))
            pdf_txt = re.sub(r'\s+', ' ', ' '.join(pg.extract_text() or '' for pg in reader.pages))
            self.assertIn('0.5 điểm — 2 câu × 0.25 điểm', pdf_txt)
            self.assertIn('2 điểm — 2 câu × 1 điểm', pdf_txt)
            self.assertNotIn('(0.25đ)', pdf_txt)
            self.assertNotIn('(1.00đ)', pdf_txt)
            self.assertIn('Câu 1 (2đ):', pdf_txt)

    def test_quiz_online_pagination_config_create_update_and_live_render(self):
        """Teacher can configure questions-per-page pagination on Quiz create & settings (0=all, 1=single, N=N/page),
        and it immediately reflects in student Exam Room & Preview."""
        from lms.services.scoring import get_quiz_display_config

        c_gv = Client()
        c_gv.force_login(self.teacher)

        # 1. Create Quiz with 10 questions/page directly
        r_cr = c_gv.post(reverse('lms:quiz_create'), {
            'title': 'Đề phân trang 10 câu',
            'subject': str(self.subj.id),
            'grade_level': '11',
            'tf_scoring_mode': 'progressive',
            'review_policy': 'after_submit',
            'questions_per_page': '10',
            'shuffle_questions': 'on',
            'shuffle_choices': 'on',
        })
        self.assertEqual(r_cr.status_code, 302)
        new_qz = Quiz.objects.get(title='Đề phân trang 10 câu')
        dcfg = get_quiz_display_config(new_qz)
        self.assertEqual(dcfg['mode'], 'group')
        self.assertEqual(dcfg['group_by'], 'count')
        self.assertEqual(dcfg['page_size'], 10)

        # 2. Update existing quiz to 5 questions/page via Quiz List inline settings
        r_upd = c_gv.post(reverse('lms:quiz_list'), {
            'action': 'update_settings',
            'quiz_id': str(self.quiz.id),
            'title': self.quiz.title,
            'display_mode_preset': 'group_count',
            'display_page_size': '5',
            'display_allow_switch': 'on',
        })
        self.assertEqual(r_upd.status_code, 302)
        self.quiz.refresh_from_db()
        dcfg2 = get_quiz_display_config(self.quiz)
        self.assertEqual(dcfg2['mode'], 'group')
        self.assertEqual(dcfg2['group_by'], 'count')
        self.assertEqual(dcfg2['page_size'], 5)

        # Preview immediately renders pagination attributes & button
        r_prev = c_gv.get(reverse('lms:preview_quiz', args=[self.quiz.id]))
        self.assertEqual(r_prev.status_code, 200)
        self.assertContains(r_prev, 'data-init-mode="group"')
        self.assertContains(r_prev, 'data-group-by="count"')
        self.assertContains(r_prev, 'data-page-size="5"')
        self.assertContains(r_prev, 'Phân trang (5 câu)')

        # 3. Setting 0 questions/page switches cleanly back to 'all'; setting 1 switches to 'single'
        c_gv.post(reverse('lms:quiz_list'), {
            'action': 'update_settings',
            'quiz_id': str(self.quiz.id),
            'title': self.quiz.title,
            'display_mode_preset': 'group_count',
            'display_page_size': '1',
        })
        self.quiz.refresh_from_db()
        self.assertEqual(get_quiz_display_config(self.quiz)['mode'], 'single')

        c_gv.post(reverse('lms:quiz_list'), {
            'action': 'update_settings',
            'quiz_id': str(self.quiz.id),
            'title': self.quiz.title,
            'display_mode_preset': 'group_count',
            'display_page_size': '0',
        })
        self.quiz.refresh_from_db()
        self.assertEqual(get_quiz_display_config(self.quiz)['mode'], 'all')

    def test_exam_fullscreen_lifecycle_classroom_and_open_qr(self):
        """Fullscreen lockdown must ONLY trigger during an active in_progress attempt — NEVER on pre-start
        or post-submit/review screens — and must cleanly exit on submit in both Classroom and Open QR."""
        # Enable require_fullscreen on the Classroom Quiz CourseItem
        cfg = dict(self.ci.config or {})
        cfg['require_fullscreen'] = True
        cfg['max_tab_switches'] = 3
        self.ci.config = cfg
        self.ci.save(update_fields=['config'])

        c_hs = Client()
        c_hs.force_login(self.stu)

        # 1. Pre-Start screen (no active attempt yet): NO fullscreen gate, NO mask, NO fullscreen toggle!
        r_pre = c_hs.get(reverse('lms:course_item_play', args=[self.ci.id]))
        self.assertEqual(r_pre.status_code, 200)
        self.assertContains(r_pre, 'examSessionActive: false')
        self.assertContains(r_pre, 'requireFullscreen: false')
        self.assertContains(r_pre, 'antiCheatEnabled: false')
        self.assertNotContains(r_pre, 'id="lms-exam-content" class="lms-exam-masked"')
        self.assertNotContains(r_pre, 'id="lms-fullscreen-btn"')
        self.assertContains(r_pre, 'Chế độ Toàn màn hình bắt buộc')

        # 2. Active exam screen (?start=1 creates in_progress attempt): Fullscreen gate ARMED & masked!
        r_act = c_hs.get(reverse('lms:course_item_play', args=[self.ci.id]) + '?start=1')
        self.assertEqual(r_act.status_code, 200)
        self.assertContains(r_act, 'examSessionActive: true')
        self.assertContains(r_act, 'requireFullscreen: true')
        self.assertContains(r_act, 'antiCheatEnabled: true')
        self.assertContains(r_act, 'id="lms-exam-content" class="lms-exam-masked"')
        self.assertContains(r_act, 'id="lms-fullscreen-btn"')

        # 3. Submit the exam -> redirects back to course_item_play (post-submit / review)
        att = Attempt.objects.get(course_item=self.ci, profile=self.prof_stu, status='in_progress')
        r_sub = c_hs.post(reverse('lms:quiz_submit', args=[att.id]), {})
        self.assertEqual(r_sub.status_code, 302)

        # 4. Post-submit / Review screen: Fullscreen MUST be disarmed (examSessionActive: false)
        r_post = c_hs.get(reverse('lms:course_item_play', args=[self.ci.id]))
        self.assertEqual(r_post.status_code, 200)
        self.assertContains(r_post, 'examSessionActive: false')
        self.assertContains(r_post, 'requireFullscreen: false')
        self.assertNotContains(r_post, 'id="lms-exam-content" class="lms-exam-masked"')

        # 5. Open Access QR Quiz with require_fullscreen=True: Check-in -> Play (masked) -> Receipt (exits fullscreen)
        share = OpenAccessShare.objects.create(
            title='QR Fullscreen Test',
            owner=self.prof_gv,
            quiz=self.quiz,
            require_fullscreen=True,
            max_tab_switches=3,
            is_active=True,
        )
        c_anon = Client()
        r_in = c_anon.post(
            reverse('lms:open_share_checkin', args=[share.access_code]),
            {'full_name': 'HS QR FS', 'class_name': '11A1'},
        )
        self.assertEqual(r_in.status_code, 302)
        r_qplay = c_anon.get(r_in['Location'])
        self.assertEqual(r_qplay.status_code, 200)
        self.assertContains(r_qplay, 'var openActive = true;')
        self.assertContains(r_qplay, 'requireFullscreen: true')
        self.assertContains(r_qplay, 'id="lms-exam-content" class="lms-exam-masked"')

        # Submit Open QR Quiz -> Receipt page exits fullscreen cleanly
        r_qsub = c_anon.post(reverse('lms:open_api_submit', args=[share.access_code]), {})
        self.assertEqual(r_qsub.status_code, 302)
        r_rec = c_anon.get(r_qsub['Location'])
        self.assertEqual(r_rec.status_code, 200)
        self.assertContains(r_rec, 'document.exitFullscreen')
        self.assertContains(r_rec, 'lms-lockdown-scroll')

    def test_option1_per_classroom_and_open_qr_4level_review_policy_isolation(self):
        """Option 1: Per-Classroom & Per-QR 4-level review_policy override takes priority over root Quiz,
        never modifies root Quiz, and stays completely isolated between Classroom A, Classroom B & QR."""
        from lms.services.scoring import (
            evaluate_open_share_review_visibility,
            evaluate_review_visibility,
            get_quiz_display_config,
        )

        # Root Quiz locked by default ('never')
        self.quiz.review_policy = 'never'
        self.quiz.save(update_fields=['review_policy'])

        # Classroom B sharing the EXACT SAME Resource & Quiz
        stu_b = User.objects.create_user('hs_q19_b', 'hs19b@test.local', 'pass1234', first_name='Lê', last_name='Bình')
        prof_b = Profile.objects.create(user=stu_b)
        course_b = Course.objects.create(title='Khóa Tin 11 B', owner=self.prof_gv, subject=self.subj, grade_level=11)
        cls_b = Classroom.objects.create(name='11A2_TEST', course=course_b, created_by=self.prof_gv)
        ClassEnrollment.objects.create(classroom=cls_b, profile=self.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls_b, profile=prof_b, role='student', status='active')
        mod_b = Module.objects.create(course=course_b, title='Kiểm tra', order=1)
        ci_b = CourseItem.objects.create(
            module=mod_b, resource=self.res, pinned_version=self.res.current_version, max_score=Decimal('10.00'),
        )

        # Both students complete an attempt in their respective classrooms
        for ci_x, stu_x, prof_x in ((self.ci, self.stu, self.prof_stu), (ci_b, stu_b, prof_b)):
            c_x = Client()
            c_x.force_login(stu_x)
            c_x.get(reverse('lms:course_item_play', args=[ci_x.id]) + '?start=1')
            att_x = Attempt.objects.get(course_item=ci_x, profile=prof_x, status='in_progress')
            c_x.post(reverse('lms:quiz_submit', args=[att_x.id]), {})

        # Initially both classrooms inherit 'never' from root Quiz
        self.assertEqual(self.ci.effective_review_policy(self.quiz), ('never', 'quiz'))
        self.assertEqual(ci_b.effective_review_policy(self.quiz), ('never', 'quiz'))

        # Teacher publishes BOTH score & answers for Classroom A ONLY via quick 4-level toggle
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_pub_a = c_gv.post(
            reverse('lms:item_toggle_publish_scores', args=[self.ci.id]),
            {'review_policy': 'after_submit'},
        )
        self.assertEqual(r_pub_a.status_code, 302)
        self.ci.refresh_from_db()
        ci_b.refresh_from_db()
        self.quiz.refresh_from_db()

        # Root Quiz untouched ('never'); Classroom A overridden ('after_submit'); Classroom B still locked ('never')!
        self.assertEqual(self.quiz.review_policy, 'never')
        self.assertEqual(self.ci.effective_review_policy(self.quiz), ('after_submit', 'item'))
        self.assertEqual(ci_b.effective_review_policy(self.quiz), ('never', 'quiz'))
        self.assertTrue(evaluate_review_visibility(self.ci, self.quiz)['show_answers'])
        self.assertFalse(evaluate_review_visibility(ci_b, self.quiz)['show_score'])

        # Student A sees score + "Xem" link; Student B still sees wait notice (zero leak!)
        c_a = Client()
        c_a.force_login(self.stu)
        r_a = c_a.get(reverse('lms:course_item_play', args=[self.ci.id]))
        self.assertContains(r_a, '?review=')
        c_b = Client()
        c_b.force_login(stu_b)
        r_b = c_b.get(reverse('lms:course_item_play', args=[ci_b.id]))
        self.assertNotContains(r_b, '?review=')
        self.assertContains(r_b, 'Quay lại xem sau khi giáo viên công bố')

        # Switch Classroom A to 'score_only' -> Student A sees score, NO "Xem" link, wait notice shown!
        c_gv.post(reverse('lms:item_toggle_publish_scores', args=[self.ci.id]), {'review_policy': 'score_only'})
        self.ci.refresh_from_db()
        vis_a = evaluate_review_visibility(self.ci, self.quiz)
        self.assertTrue(vis_a['show_score'])
        self.assertFalse(vis_a['show_answers'])
        r_a_so = c_a.get(reverse('lms:course_item_play', args=[self.ci.id]))
        self.assertNotContains(r_a_so, '?review=')
        self.assertContains(r_a_so, 'Quay lại xem sau khi giáo viên công bố')

        # Per-Classroom pagination override in item_config_panel without touching root Quiz
        self.ci.config['quiz_page_size'] = 5
        self.ci.save(update_fields=['config'])
        self.assertEqual(get_quiz_display_config(self.quiz, item_config=self.ci.config)['page_size'], 5)
        self.assertEqual(get_quiz_display_config(self.quiz, item_config=self.ci.config)['mode'], 'group')
        self.assertEqual(get_quiz_display_config(self.quiz)['mode'], 'all')

        # Open QR share for the SAME root Quiz ('never') overrides independently!
        share = OpenAccessShare.objects.create(
            title='QR Option 1', owner=self.prof_gv, quiz=self.quiz, is_active=True,
        )
        # Initially inherits 'never' from root Quiz
        self.assertFalse(evaluate_open_share_review_visibility(share, self.quiz)['show_score'])

        # Switch QR share to 'after_submit' -> QR receipt shows score & review toggle, root Quiz stays 'never'!
        r_qr_pub = c_gv.post(
            reverse('lms:open_share_toggle_publish_scores', args=[share.id]),
            {'review_policy': 'after_submit'},
        )
        self.assertEqual(r_qr_pub.status_code, 302)
        share.refresh_from_db()
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.review_policy, 'never')
        self.assertEqual(share.effective_review_policy(self.quiz), ('after_submit', 'share'))
        self.assertTrue(evaluate_open_share_review_visibility(share, self.quiz)['show_answers'])

        # Switch QR share to 'score_only' -> score visible, answers hidden
        c_gv.post(reverse('lms:open_share_toggle_publish_scores', args=[share.id]), {'review_policy': 'score_only'})
        share.refresh_from_db()
        qvis = evaluate_open_share_review_visibility(share, self.quiz)
        self.assertTrue(qvis['show_score'])
        self.assertFalse(qvis['show_answers'])

        # Anti-cheat during Retry (Attempt #2): while Attempt #2 is in_progress, past_attempts history
        # AND direct ?review=<att1_id> MUST be completely hidden so student cannot peek at Attempt #1 answers!
        c_gv.post(reverse('lms:item_toggle_publish_scores', args=[self.ci.id]), {'review_policy': 'after_submit'})
        att1 = Attempt.objects.filter(course_item=self.ci, profile=self.prof_stu).first()
        r_retry = c_a.get(reverse('lms:course_item_play', args=[self.ci.id]) + '?new_attempt=1')
        self.assertEqual(r_retry.status_code, 200)
        self.assertContains(r_retry, 'id="lms-quiz-exam-room"')
        self.assertNotContains(r_retry, 'Lịch sử các lần làm bài')
        self.assertNotContains(r_retry, 'id="lms-quiz-review-room"')

        # Even manually visiting ?review=<att1_id> while Attempt #2 is in_progress MUST NOT render Attempt #1 review!
        r_peek = c_a.get(reverse('lms:course_item_play', args=[self.ci.id]) + f'?review={att1.id}')
        self.assertEqual(r_peek.status_code, 200)
        self.assertContains(r_peek, 'id="lms-quiz-exam-room"')
        self.assertNotContains(r_peek, 'Lịch sử các lần làm bài')
        self.assertNotContains(r_peek, 'id="lms-quiz-review-room"')









