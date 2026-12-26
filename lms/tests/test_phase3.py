"""Phase 3 unit tests: CT 2018 4-format scoring, anti-leakage, snapshot/regrade, autosave/orphan, matrix, AI Prompt->JSON, Excel & Word import."""

from datetime import timedelta
from decimal import Decimal
import io
import json
import shutil

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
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
    EssayAttachment,
    GradeEntry,
    Module,
    Question,
    Quiz,
    QuizQuestion,
    QuizSubmission,
    Resource,
    Subject,
    Topic,
)
from lms.resources.registry import get_handler
from lms.services.ai_question_import import (
    SCHEMA_VERSION,
    build_ai_question_prompt,
    commit_imported_questions,
    generate_excel_template_bytes,
    parse_and_validate_ai_json,
    parse_docx_questions,
    parse_excel_questions,
)
from lms.services.scoring import (
    evaluate_review_visibility,
    finalize_expired_quiz_attempts,
    generate_quiz_from_matrix,
    grade_essay_in_submission,
    grade_quiz_attempt,
    grade_short_answer_question,
    grade_true_false_question,
    regrade_course_item_quiz,
)
from lms.services.storage import get_private_storage_root


class LmsPhase3TestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='TIN3', name='Tin học CT 2018')
        cls.topic_algo = Topic.objects.create(subject=cls.subject, code='TIN10_ALGO', name='Thuật toán', grade_level=10)
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.teacher_user = User.objects.create_user('gv_p3', 'gvp3@csoj.test', 'pass12345')
        cls.teacher_user.user_permissions.add(perm)
        cls.teacher_profile = Profile.objects.create(user=cls.teacher_user)

        cls.student_user = User.objects.create_user('hs_p3', 'hsp3@csoj.test', 'pass12345')
        cls.student_profile = Profile.objects.create(user=cls.student_user)

        cls.course = Course.objects.create(title='Khóa P3', owner=cls.teacher_profile, subject=cls.subject, grade_level=10)
        cls.classroom = Classroom.objects.create(name='10A-P3', course=cls.course, created_by=cls.teacher_profile)
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.teacher_profile, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.student_profile, role='student', status='active')
        cls.module = Module.objects.create(course=cls.course, title='Kiểm tra')

        cls.q_mcq = Question.objects.create(
            owner=cls.teacher_profile,
            subject=cls.subject,
            topic=cls.topic_algo,
            grade_level=10,
            cognitive_level='NB',
            question_type='mcq',
            stem='Kết quả 7 // 2 trong Python là?',
            payload={
                'choices': [
                    {'key': 'A', 'text': '3'},
                    {'key': 'B', 'text': '3.5'},
                    {'key': 'C', 'text': '4'},
                    {'key': 'D', 'text': '1'},
                ],
                'correct': 'A',
            },
            explanation='SECRET_EXPLANATION_NEVER_LEAK',
            default_points=Decimal('2.00'),
        )
        cls.q_tf = Question.objects.create(
            owner=cls.teacher_profile,
            subject=cls.subject,
            topic=cls.topic_algo,
            grade_level=10,
            cognitive_level='TH',
            question_type='true_false',
            stem='Xét 4 mệnh đề về Python:',
            payload={
                'statements': [
                    {'key': 'a', 'text': 'Ý a', 'is_true': True},
                    {'key': 'b', 'text': 'Ý b', 'is_true': False},
                    {'key': 'c', 'text': 'Ý c', 'is_true': True},
                    {'key': 'd', 'text': 'Ý d', 'is_true': False},
                ],
            },
            default_points=Decimal('4.00'),
        )
        cls.q_sa = Question.objects.create(
            owner=cls.teacher_profile,
            subject=cls.subject,
            topic=cls.topic_algo,
            grade_level=10,
            cognitive_level='VD',
            question_type='short_answer',
            stem='Giá trị gần đúng của pi (2 chữ số thập phân)?',
            payload={
                'accepted_answers': ['3.14', 'pi_val'],
                'numeric_tolerance': 0.01,
                'case_sensitive': False,
            },
            default_points=Decimal('2.00'),
        )
        cls.q_essay = Question.objects.create(
            owner=cls.teacher_profile,
            subject=cls.subject,
            topic=cls.topic_algo,
            grade_level=10,
            cognitive_level='VD',
            question_type='essay',
            stem='Trình bày thuật toán tìm kiếm nhị phân.',
            payload={'model_answer': 'Chia đôi mảng đã sắp xếp', 'grading_guide': 'Đúng 2đ', 'allow_attachment': True},
            default_points=Decimal('2.00'),
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(get_private_storage_root(), ignore_errors=True)

    def test_ct2018_true_false_progressive_and_equal_plus_short_answer_normalization(self):
        q_tf_snap = {
            'points': '1.00',
            'statements': self.q_tf.payload['statements'],
        }
        # Progressive CT 2018: 0->0.00, 1->0.10, 2->0.25, 3->0.50, 4->1.00
        cases = [
            ({'a': False, 'b': True, 'c': False, 'd': True}, '0.00', '0.00'),
            ({'a': True, 'b': True, 'c': False, 'd': True}, '0.10', '0.25'),
            ({'a': True, 'b': False, 'c': False, 'd': True}, '0.25', '0.50'),
            ({'a': True, 'b': False, 'c': True, 'd': True}, '0.50', '0.75'),
            ({'a': True, 'b': False, 'c': True, 'd': False}, '1.00', '1.00'),
        ]
        for ans, exp_prog, exp_eq in cases:
            r_prog = grade_true_false_question(q_tf_snap, ans, tf_scoring_mode='progressive')
            r_eq = grade_true_false_question(q_tf_snap, ans, tf_scoring_mode='equal')
            self.assertEqual(r_prog['earned'], exp_prog)
            self.assertEqual(r_eq['earned'], exp_eq)

        # Short Answer normalization: comma decimal, whitespace, tolerance, case-insensitive
        q_sa_snap = {'points': '2.00', **self.q_sa.payload}
        self.assertEqual(grade_short_answer_question(q_sa_snap, '  3,14  ')['earned'], '2.00')
        self.assertEqual(grade_short_answer_question(q_sa_snap, '3.15')['earned'], '2.00')  # within 0.01
        self.assertEqual(grade_short_answer_question(q_sa_snap, '3.20')['earned'], '0.00')  # outside tolerance
        self.assertEqual(grade_short_answer_question(q_sa_snap, '  PI_VAL ')['earned'], '2.00')

    def test_quiz_full_lifecycle_anti_leakage_autosave_essay_snapshot_and_regrade(self):
        quiz = Quiz.objects.create(
            title='Đề kiểm tra 15p',
            owner=self.teacher_profile,
            subject=self.subject,
            grade_level=10,
            tf_scoring_mode='progressive',
            review_policy='after_submit',
        )
        for idx, q in enumerate([self.q_mcq, self.q_tf, self.q_sa, self.q_essay]):
            QuizQuestion.objects.create(quiz=quiz, question=q, order=idx, points=q.default_points)

        res = Resource.objects.create(title=quiz.title, owner=self.teacher_profile, handler_code='quiz')
        get_handler('quiz').on_save(res, {'quiz': quiz, 'time_limit_minutes': 30}, user=self.teacher_user)
        item = CourseItem.objects.create(module=self.module, resource=res, max_score=Decimal('10.00'))

        # Student starts quiz
        s_client = Client()
        s_client.force_login(self.student_user)
        resp_start = s_client.get(reverse('lms:course_item_play', args=[item.id]) + '?start=1')
        self.assertEqual(resp_start.status_code, 200)
        # Critical security check: explanation/answer key MUST NOT appear in student HTML while in_progress
        self.assertNotContains(resp_start, 'SECRET_EXPLANATION_NEVER_LEAK')
        self.assertNotContains(resp_start, 'pi_val')

        attempt = Attempt.objects.get(course_item=item, profile=self.student_profile)
        self.assertEqual(attempt.status, 'in_progress')

        # Autosave API saves draft answers
        r_save = s_client.post(
            reverse('lms:api_quiz_autosave', args=[attempt.id]),
            data=json.dumps({
                'attemptToken': attempt.attempt_token,
                'answers': {str(self.q_mcq.id): 'A'},
            }),
            content_type='application/json',
        )
        self.assertEqual(r_save.status_code, 200)
        attempt.refresh_from_db()
        self.assertEqual(attempt.answers.get(str(self.q_mcq.id)), 'A')

        # Submit all 4 questions + essay file attachment
        # MCQ: pick the display letter mapped to the correct choice in this shuffled snapshot (2.00/2.00)
        # TF: 3/4 correct -> 50% of 4.00 = 2.00
        # Short answer: '3,14' -> 2.00/2.00
        # Essay: needs manual grading (0 until graded)
        mcq_snap_q = next(q for q in attempt.attempt_snapshot['questions'] if q['question_id'] == self.q_mcq.id)
        mcq_correct_display_key = mcq_snap_q['correct']
        post_data = {
            f'q_{self.q_mcq.id}': mcq_correct_display_key,
            f'q_{self.q_tf.id}_a': 'true',
            f'q_{self.q_tf.id}_b': 'false',
            f'q_{self.q_tf.id}_c': 'true',
            f'q_{self.q_tf.id}_d': 'true',  # wrong (expected false) -> 3/4 = 50%
            f'q_{self.q_sa.id}': ' 3,14 ',
            f'q_{self.q_essay.id}': 'Dùng hai con trỏ l, r và mid = (l+r)//2.',
            f'essay_file_{self.q_essay.id}': SimpleUploadedFile('bai_lam.txt', b'binary search notes'),
        }
        r_sub = s_client.post(reverse('lms:quiz_submit', args=[attempt.id]), post_data)
        self.assertEqual(r_sub.status_code, 302)

        qsub = QuizSubmission.objects.get(attempt=attempt)
        self.assertEqual(qsub.auto_score, Decimal('6.00'))
        self.assertTrue(qsub.needs_manual_grading)
        self.assertEqual(EssayAttachment.objects.filter(quiz_submission=qsub).count(), 1)

        # Snapshot immutability: editing original Question's correct answer to 'B' does NOT alter historical attempt
        self.q_mcq.payload = {**self.q_mcq.payload, 'correct': 'B'}
        self.q_mcq.save()
        qsub.refresh_from_db()
        self.assertEqual(qsub.auto_score, Decimal('6.00'))

        # Teacher grades Essay (1.50/2.00) -> total becomes 7.50/10.00 and synced to GradeEntry
        grade_essay_in_submission(qsub, {str(self.q_essay.id): {'score': '1.50', 'comment': 'Khá tốt'}}, self.teacher_profile)
        qsub.refresh_from_db()
        self.assertFalse(qsub.needs_manual_grading)
        self.assertEqual(qsub.total_score, Decimal('7.50'))
        self.assertEqual(
            GradeEntry.objects.get(course_item=item, profile=self.student_profile).final_score,
            Decimal('7.50'),
        )

        # Explicit teacher Regrade picks up updated MCQ answer ('B') -> MCQ drops from 2.00 to 0.00, essay manual 1.50 preserved -> 5.50
        cnt = regrade_course_item_quiz(item)
        self.assertEqual(cnt, 1)
        qsub.refresh_from_db()
        self.assertEqual(qsub.auto_score, Decimal('4.00'))
        self.assertEqual(qsub.manual_score, Decimal('1.50'))
        self.assertEqual(qsub.total_score, Decimal('5.50'))

        # Restore q_mcq original answer for other tests
        self.q_mcq.payload = {**self.q_mcq.payload, 'correct': 'A'}
        self.q_mcq.save()

    def test_orphan_expired_attempt_auto_finalized_and_review_policies(self):
        quiz = Quiz.objects.create(title='Đề hẹn giờ', owner=self.teacher_profile, review_policy='after_due')
        QuizQuestion.objects.create(quiz=quiz, question=self.q_mcq, order=0, points=Decimal('10.00'))
        res = Resource.objects.create(title=quiz.title, owner=self.teacher_profile, handler_code='quiz')
        get_handler('quiz').on_save(res, {'quiz': quiz, 'time_limit_minutes': 10}, user=self.teacher_user)

        future_due = timezone.now() + timedelta(hours=2)
        item = CourseItem.objects.create(module=self.module, resource=res, due_at=future_due, max_score=Decimal('10.00'))

        # Review policy after_due: before due -> answers hidden; after due -> answers shown
        vis_before = evaluate_review_visibility(item, quiz, is_staff=False)
        self.assertTrue(vis_before['show_score'])
        self.assertFalse(vis_before['show_answers'])
        item.due_at = timezone.now() - timedelta(minutes=1)
        item.save(update_fields=['due_at'])
        self.assertTrue(evaluate_review_visibility(item, quiz, is_staff=False)['show_answers'])

        # Create orphaned expired attempt with autosaved correct answer
        from lms.services.scoring import build_quiz_attempt_snapshot
        snap_exp = build_quiz_attempt_snapshot(quiz)
        att = Attempt.objects.create(
            course_item=item,
            profile=self.student_profile,
            resource_version=res.current_version,
            status='in_progress',
            started_at=timezone.now() - timedelta(minutes=20),
            expires_at=timezone.now() - timedelta(minutes=5),
            attempt_snapshot=snap_exp,
            answers={str(self.q_mcq.id): snap_exp['questions'][0]['correct']},
        )
        finalized = finalize_expired_quiz_attempts(course_item=item)
        self.assertEqual(finalized, 1)
        att.refresh_from_db()
        self.assertEqual(att.status, 'expired')
        self.assertEqual(att.score, Decimal('10.00'))

    def test_matrix_generator_ai_prompt_json_import_and_excel_docx_import(self):
        # 1. Matrix generator
        quiz_m = Quiz.objects.create(title='Đề ma trận', owner=self.teacher_profile, subject=self.subject)
        res_m = generate_quiz_from_matrix(
            quiz_m,
            [
                {'topic_id': self.topic_algo.id, 'cognitive_level': 'NB', 'question_type': 'mcq', 'count': 1, 'points': '1.00'},
                {'topic_id': self.topic_algo.id, 'cognitive_level': 'TH', 'question_type': 'true_false', 'count': 1, 'points': '2.00'},
            ],
            Question.objects.all(),
        )
        self.assertEqual(res_m['added'], 2)
        self.assertEqual(quiz_m.quiz_questions.count(), 2)

        # 2. AI Prompt Generator includes schema version & real DB topic_code
        prompt = build_ai_question_prompt(
            mode='convert',
            subject=self.subject,
            grade_level=10,
            topics=[self.topic_algo],
        )
        self.assertIn(SCHEMA_VERSION, prompt)
        self.assertIn('TIN10_ALGO', prompt)

        # 3. AI JSON Parser handles fenced JSON, all 4 CT 2018 types, invalid rows, and duplicates
        ai_raw = """Đây là kết quả JSON của bạn:
```json
{
  "schema_version": "csoj_qbank_v1",
  "questions": [
    {
      "question_type": "mcq",
      "cognitive_level": "NB",
      "topic_code": "TIN10_ALGO",
      "points": 0.25,
      "stem": "Độ phức tạp của tìm kiếm nhị phân là $O(\\\\log n)$?",
      "choices": [
        {"key": "A", "text": "$O(1)$"},
        {"key": "B", "text": "$O(\\\\log n)$"},
        {"key": "C", "text": "$O(n)$"},
        {"key": "D", "text": "$O(n^2)$"}
      ],
      "correct": "B",
      "tags": ["BinarySearch"]
    },
    {
      "question_type": "true_false",
      "cognitive_level": "TH",
      "topic_code": "TIN10_ALGO",
      "points": 1.0,
      "stem": "Đánh giá thuật toán sắp xếp nhanh:",
      "statements": [
        {"key": "a", "text": "Trung bình $O(n\\\\log n)$", "is_true": true},
        {"key": "b", "text": "Xấu nhất $O(n)$", "is_true": false},
        {"key": "c", "text": "Dùng chia để trị", "is_true": true},
        {"key": "d", "text": "Luôn ổn định", "is_true": false}
      ]
    },
    {
      "question_type": "mcq",
      "stem": "Câu lỗi thiếu đáp án đúng",
      "choices": [{"key": "A", "text": "1"}, {"key": "B", "text": "2"}],
      "correct": "Z"
    }
  ]
}
```"""
        parsed = parse_and_validate_ai_json(ai_raw, default_subject=self.subject, default_grade=10)
        self.assertEqual(parsed['total_parsed'], 3)
        self.assertEqual(len(parsed['valid']), 2)
        self.assertEqual(len(parsed['errors']), 1)
        self.assertEqual(parsed['valid'][0]['topic_id'], self.topic_algo.id)

        # Commit imported questions + auto-create Quiz & Library Resource
        committed = commit_imported_questions(
            parsed['valid'],
            owner=self.teacher_profile,
            subject=self.subject,
            default_grade=10,
            create_quiz_title='Đề nhập từ AI',
        )
        self.assertEqual(len(committed['questions']), 2)
        self.assertIsNotNone(committed['quiz'])
        self.assertIsNotNone(committed['resource'])

        # Re-parsing same AI JSON flags both items as duplicates
        parsed_again = parse_and_validate_ai_json(ai_raw, default_subject=self.subject, default_grade=10)
        self.assertTrue(all(v['is_duplicate'] for v in parsed_again['valid']))

        # 4. Excel template round-trip import
        xlsx_bytes = generate_excel_template_bytes()
        xlsx_parsed = parse_excel_questions(io.BytesIO(xlsx_bytes), default_subject=self.subject, default_grade=10)
        self.assertEqual(len(xlsx_parsed['valid']), 3)
        self.assertEqual(len(xlsx_parsed['errors']), 0)

        # 5. Word (.docx) import
        import docx
        doc = docx.Document()
        doc.add_paragraph('Câu 1: Ngôn ngữ nào dùng thụt lề để phân khối?')
        doc.add_paragraph('A. C++')
        doc.add_paragraph('B. Python')
        doc.add_paragraph('C. Java')
        doc.add_paragraph('D. Pascal')
        doc.add_paragraph('Đáp án: B')
        doc_buf = io.BytesIO()
        doc.save(doc_buf)
        doc_buf.seek(0)
        docx_parsed = parse_docx_questions(doc_buf, default_subject=self.subject, default_grade=10)
        self.assertEqual(len(docx_parsed['valid']), 1)
        self.assertEqual(docx_parsed['valid'][0]['payload']['correct'], 'B')

    def test_phase3_views_render_and_rbac(self):
        t_client = Client()
        t_client.force_login(self.teacher_user)
        for url in [
            reverse('lms:question_bank_list'),
            reverse('lms:question_create'),
            reverse('lms:question_ai_import'),
            reverse('lms:question_file_import'),
            reverse('lms:download_excel_template'),
            reverse('lms:quiz_list'),
        ]:
            self.assertEqual(t_client.get(url).status_code, 200, f'Failed {url}')

        s_client = Client()
        s_client.force_login(self.student_user)
        self.assertEqual(s_client.get(reverse('lms:question_bank_list')).status_code, 403)
        self.assertEqual(s_client.get(reverse('lms:question_ai_import')).status_code, 403)
        self.assertEqual(s_client.get(reverse('lms:quiz_list')).status_code, 403)
        self.assertEqual(s_client.get(reverse('lms:quiz_ai_direct_import')).status_code, 403)

    def test_direct_ai_quiz_import_bank_isolation_promote_and_cleanup(self):
        from lms.permissions import visible_questions_queryset
        from lms.services.ai_question_import import (
            build_direct_quiz_ai_prompt,
            commit_direct_quiz_from_ai,
            promote_quiz_questions_to_bank,
        )

        # 1. Existing Question Bank item to test duplicate detection & reuse
        existing_q = Question.objects.create(
            owner=self.teacher_profile,
            subject=self.subject,
            topic=self.topic_algo,
            grade_level=10,
            question_type='mcq',
            cognitive_level='NB',
            stem='Câu có sẵn trong Ngân hàng: 1 + 1 bằng mấy?',
            payload={
                'choices': [{'key': 'A', 'text': '1'}, {'key': 'B', 'text': '2'}, {'key': 'C', 'text': '3'}, {'key': 'D', 'text': '4'}],
                'correct': 'B',
            },
            in_question_bank=True,
        )

        # 2. Direct prompt generation includes exam schema & DB topic code
        prompt_text = build_direct_quiz_ai_prompt(
            subject=self.subject,
            grade_level=10,
            topics=[self.topic_algo],
            default_quiz_title='Đề Giữa kì 1',
        )
        self.assertIn('csoj_exam_v1', prompt_text)
        self.assertIn('TIN10_ALGO', prompt_text)

        # 3. Parse csoj_exam_v1 JSON with 3 questions: 1 exam_only, 1 bank, 1 matching existing bank question
        raw_json = """```json
{
  "schema_version": "csoj_exam_v1",
  "quiz_title": "Đề Giữa kì 1 Tin 10 (Trực tiếp AI)",
  "description": "Số hóa từ file PDF đề gốc",
  "duration_minutes": 45,
  "tf_scoring_mode": "progressive",
  "questions": [
    {
      "question_type": "mcq",
      "cognitive_level": "NB",
      "points": 0.25,
      "stem": "Câu chỉ giữ riêng cho đề này: 3 * 4 = ?",
      "choices": [{"key":"A","text":"10"},{"key":"B","text":"12"},{"key":"C","text":"14"},{"key":"D","text":"16"}],
      "correct": "B"
    },
    {
      "question_type": "short_answer",
      "cognitive_level": "VD",
      "topic_code": "TIN10_ALGO",
      "points": 0.5,
      "stem": "Câu đẩy vào Ngân hàng ngay: 2^8 = ?",
      "accepted_answers": ["256"]
    },
    {
      "question_type": "mcq",
      "cognitive_level": "NB",
      "points": 0.25,
      "stem": "Câu có sẵn trong Ngân hàng: 1 + 1 bằng mấy?",
      "choices": [{"key":"A","text":"1"},{"key":"B","text":"2"},{"key":"C","text":"3"},{"key":"D","text":"4"}],
      "correct": "B"
    }
  ]
}
```"""
        parsed = parse_and_validate_ai_json(
            raw_json, default_subject=self.subject, default_grade=10, user=self.teacher_user,
        )
        self.assertEqual(parsed['exam_meta']['quiz_title'], 'Đề Giữa kì 1 Tin 10 (Trực tiếp AI)')
        self.assertEqual(len(parsed['valid']), 3)
        self.assertIsNone(parsed['valid'][0]['existing_bank_id'])
        self.assertEqual(parsed['valid'][2]['existing_bank_id'], existing_q.id)

        # 4. Commit with mixed per-question decisions: #1 exam_only, #2 bank, #3 reuse
        res = commit_direct_quiz_from_ai(
            parsed['valid'],
            owner=self.teacher_profile,
            user=self.teacher_user,
            quiz_title=parsed['exam_meta']['quiz_title'],
            description=parsed['exam_meta']['description'],
            subject=self.subject,
            default_grade=10,
            bank_decisions={
                '1': {'mode': 'exam_only', 'topic_id': ''},
                '2': {'mode': 'bank', 'topic_id': str(self.topic_algo.id)},
                '3': {'mode': 'reuse', 'topic_id': ''},
            },
            publish_to_library=True,
        )
        quiz = res['quiz']
        self.assertEqual(res['stats']['total'], 3)
        self.assertEqual(res['stats']['exam_only'], 1)
        self.assertEqual(res['stats']['in_bank'], 1)
        self.assertEqual(res['stats']['reused'], 1)
        self.assertIsNotNone(res['resource'])

        qqs = list(quiz.quiz_questions.select_related('question').order_by('order'))
        q_exam_only, q_bank, q_reused = qqs[0].question, qqs[1].question, qqs[2].question
        self.assertFalse(q_exam_only.in_question_bank)
        self.assertTrue(q_bank.in_question_bank)
        self.assertEqual(q_reused.id, existing_q.id)

        # 5. Isolation invariant: exam-only question NEVER leaks into visible Question Bank!
        bank_ids = set(visible_questions_queryset(self.teacher_user).values_list('id', flat=True))
        self.assertNotIn(q_exam_only.id, bank_ids)
        self.assertIn(q_bank.id, bank_ids)
        self.assertIn(existing_q.id, bank_ids)

        # 6. UI views render cleanly and show promote-to-bank panel in Quiz Builder
        t_client = Client()
        t_client.force_login(self.teacher_user)
        self.assertEqual(t_client.get(reverse('lms:quiz_ai_direct_import')).status_code, 200)
        b_resp = t_client.get(reverse('lms:quiz_builder', args=[quiz.id]))
        self.assertEqual(b_resp.status_code, 200)
        self.assertIn('Riêng đề này', b_resp.content.decode('utf-8'))

        # 7. Promote exam-only question to Question Bank later in-place (preserves question_id!)
        orig_id = q_exam_only.id
        promo = promote_quiz_questions_to_bank(
            quiz,
            [orig_id],
            owner=self.teacher_profile,
            user=self.teacher_user,
            subject=self.subject,
            topic_id=self.topic_algo.id,
            grade_level=10,
            share_scope='private',
        )
        self.assertEqual(promo['promoted'], 1)
        q_exam_only.refresh_from_db()
        self.assertTrue(q_exam_only.in_question_bank)
        self.assertEqual(q_exam_only.topic_id, self.topic_algo.id)
        self.assertIn(orig_id, set(visible_questions_queryset(self.teacher_user).values_list('id', flat=True)))

        # 8. Orphan cleanup when deleting a draft quiz with exam-only questions (bank questions survive!)
        draft_res = commit_direct_quiz_from_ai(
            [parsed['valid'][0]],
            owner=self.teacher_profile,
            user=self.teacher_user,
            quiz_title='Đề nháp xóa thử',
            subject=self.subject,
            default_grade=10,
            bank_decisions={'1': {'mode': 'exam_only', 'topic_id': ''}},
            publish_to_library=False,
        )
        draft_quiz = draft_res['quiz']
        orphan_qid = draft_quiz.quiz_questions.first().question_id
        self.assertFalse(Question.objects.get(pk=orphan_qid).in_question_bank)
        t_client.post(reverse('lms:quiz_delete', args=[draft_quiz.id]))
        self.assertFalse(Quiz.objects.filter(pk=draft_quiz.id).exists())
        self.assertFalse(Question.objects.filter(pk=orphan_qid).exists())
        self.assertTrue(Question.objects.filter(pk=existing_q.id).exists())

    def test_parse_ai_json_with_embedded_code_fences_and_vietnamese_curly_quotes(self):
        """Regression test: valid JSON with embedded ```python``` blocks and “...” quotes must parse cleanly."""
        raw_payload = json.dumps({
            'schema_version': 'csoj_exam_v1',
            'quiz_title': 'Đề kiểm tra cuối kì I – Tin học 10',
            'duration_minutes': 45,
            'tf_scoring_mode': 'equal',
            'questions': [
                {
                    'question_type': 'mcq',
                    'cognitive_level': 'TH',
                    'points': 0.25,
                    'stem': 'Cho đoạn chương trình Python sau:\n\n```python\ns=0\nfor i in range(1,6):\n    s=s+i\nprint(s)\n```\n\nKết quả in ra là bao nhiêu?',
                    'choices': [
                        {'key': 'A', 'text': '`6`'},
                        {'key': 'B', 'text': '`15`'},
                        {'key': 'C', 'text': '`21`'},
                        {'key': 'D', 'text': '`5`'},
                    ],
                    'correct': 'B',
                },
                {
                    'question_type': 'mcq',
                    'cognitive_level': 'TH',
                    'points': 0.25,
                    'stem': 'Khi quan sát bảng điện tử hiển thị `38.5°C`, “con số `38.5°C`” và “kết luận bạn học sinh này đang bị sốt” tương ứng với khái niệm nào?',
                    'choices': [
                        {'key': 'A', 'text': '“thông tin” và “dữ liệu”'},
                        {'key': 'B', 'text': '“tri thức” và “vật mang tin”'},
                        {'key': 'C', 'text': '“dữ liệu” và “thông tin”'},
                        {'key': 'D', 'text': '“vật mang tin” và “dữ liệu”'},
                    ],
                    'correct': 'C',
                },
                {
                    'question_type': 'essay',
                    'cognitive_level': 'VD',
                    'points': 1.0,
                    'stem': 'Viết chương trình Python tính tổng $S = 1 + 2^2 + \\dots + n^2$.',
                    'model_answer': '```python\nn = int(input())\nprint(sum(i*i for i in range(1, n+1)))\n```',
                    'grading_guide': 'Chấm theo biểu điểm.',
                    'allow_attachment': True,
                },
            ],
        }, ensure_ascii=False, indent=2)

        # 1. Raw JSON (no outer fence)
        res_raw = parse_and_validate_ai_json(raw_payload, default_subject=self.subject, default_grade=10)
        self.assertEqual(res_raw['errors'], [])
        self.assertEqual(len(res_raw['valid']), 3)
        self.assertIn('```python', res_raw['valid'][0]['stem'])
        self.assertIn('“con số `38.5°C`”', res_raw['valid'][1]['stem'])
        self.assertIn('```python', res_raw['valid'][2]['payload']['model_answer'])

        # 2. Wrapped in outer ```json ... ``` fence
        fenced_payload = f'```json\n{raw_payload}\n```'
        res_fenced = parse_and_validate_ai_json(fenced_payload, default_subject=self.subject, default_grade=10)
        self.assertEqual(res_fenced['errors'], [])
        self.assertEqual(len(res_fenced['valid']), 3)
