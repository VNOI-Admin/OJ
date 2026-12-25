"""Phase 11 tests: Unified Assessment Center (Queue, Item Analysis, Paper Word/PDF, Matrix, TT22) & Live Classroom Teaching."""

from decimal import Decimal
import io
import json

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase
from django.urls import reverse
from docx import Document
import openpyxl

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    Course,
    CourseItem,
    ExamMatrixTemplate,
    FeedbackCommentTemplate,
    GradeEntry,
    Module,
    OpenAccessShare,
    OpenSubmission,
    PeerReviewAssignment,
    PeerReviewConfig,
    Question,
    QuickPoll,
    QuickPollVote,
    Quiz,
    QuizQuestion,
    Resource,
    Rubric,
    RubricCriterion,
    Subject,
    Topic,
)
from lms.resources.registry import get_handler
from lms.services.open_access import grade_open_quiz_submission
from lms.services.scoring import build_quiz_attempt_snapshot


class LmsAssessmentAndLiveTeachingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        cls.teacher = User.objects.create_user('at_gv', 'atgv@csoj.test', 'pass12345')
        cls.teacher.user_permissions.add(perm)
        cls.prof_gv = Profile.objects.create(user=cls.teacher)

        cls.stu1 = User.objects.create_user('at_hs1', 'aths1@csoj.test', 'pass12345', first_name='Trần', last_name='An')
        cls.prof_s1 = Profile.objects.create(user=cls.stu1)

        cls.stu2 = User.objects.create_user('at_hs2', 'aths2@csoj.test', 'pass12345', first_name='Lê', last_name='Bình')
        cls.prof_s2 = Profile.objects.create(user=cls.stu2)

        cls.subj = Subject.objects.create(code='AT_TIN', name='Tin học ĐG')
        cls.topic = Topic.objects.create(subject=cls.subj, grade_level=10, code='A', name='Hệ nhị phân', scope='official')

        cls.course = Course.objects.create(title='Lớp Live 10A', owner=cls.prof_gv, subject=cls.subj, grade_level=10)
        cls.classroom = Classroom.objects.create(name='Lớp Live 10A', course=cls.course, created_by=cls.prof_gv, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_s1, role='student', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_s2, role='student', status='active')
        cls.mod = Module.objects.create(course=cls.course, title='Chương 1')

        # Assignment resource with 1 submitted attempt waiting in Grading Queue
        cls.res_assign = Resource.objects.create(title='Dự án Web cá nhân', owner=cls.prof_gv, subject=cls.subj, handler_code='assignment')
        get_handler('assignment').on_save(cls.res_assign, {'prompt_body': 'Nộp link web', 'allow_text_answer': True}, user=cls.teacher)
        cls.ci_assign = CourseItem.objects.create(module=cls.mod, resource=cls.res_assign, pinned_version=cls.res_assign.current_version)
        Attempt.objects.create(
            course_item=cls.ci_assign, profile=cls.prof_s1, status='submitted',
            max_score=Decimal('10.00'), answers={'text_answer': 'Bài làm dự án web'},
        )

        # Questions & Quiz for Paper Exam + Item Analysis + Matrix generation
        cls.q1 = Question.objects.create(
            owner=cls.prof_gv, subject=cls.subj, topic=cls.topic, grade_level=10,
            question_type='mcq', cognitive_level='NB', stem='1 Byte bằng bao nhiêu bit?',
            payload={'choices': [{'key': 'A', 'text': '4'}, {'key': 'B', 'text': '8'}, {'key': 'C', 'text': '16'}, {'key': 'D', 'text': '32'}], 'correct': 'B'},
        )
        cls.q2 = Question.objects.create(
            owner=cls.prof_gv, subject=cls.subj, topic=cls.topic, grade_level=10,
            question_type='true_false', cognitive_level='TH', stem='Xét mệnh đề hệ nhị phân:',
            payload={'statements': [
                {'key': 'a', 'text': 'Dùng 0 và 1', 'is_true': True},
                {'key': 'b', 'text': 'Dùng chữ số 2', 'is_true': False},
                {'key': 'c', 'text': '101_2 = 5', 'is_true': True},
                {'key': 'd', 'text': '111_2 = 8', 'is_true': False},
            ]},
        )
        cls.q3 = Question.objects.create(
            owner=cls.prof_gv, subject=cls.subj, topic=cls.topic, grade_level=10,
            question_type='short_answer', cognitive_level='VD', stem='Đổi 1010_2 sang thập phân:',
            payload={'accepted_answers': ['10']},
        )
        cls.q4 = Question.objects.create(
            owner=cls.prof_gv, subject=cls.subj, topic=cls.topic, grade_level=10,
            question_type='essay', cognitive_level='VDC', stem='Trình bày ứng dụng hệ nhị phân.',
            payload={'model_answer': 'Biểu diễn trạng thái bật tắt mạch điện tử.'},
        )
        cls.quiz = Quiz.objects.create(title='Kiểm tra Giữa kỳ Tin 10', owner=cls.prof_gv, subject=cls.subj, grade_level=10)
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q1, order=0, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q2, order=1, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q3, order=2, points=Decimal('2.50'))
        QuizQuestion.objects.create(quiz=cls.quiz, question=cls.q4, order=3, points=Decimal('2.50'))

    # ------------------------------------------------------------------
    # 1. Strict RBAC (Student blocked from all Teacher Assessment & Live Teaching tools)
    # ------------------------------------------------------------------
    def test_student_blocked_from_assessment_and_live_teaching_tools(self):
        c_stu = Client()
        c_stu.force_login(self.stu1)
        for url in (
            reverse('lms:assessment_hub'),
            reverse('lms:grading_queue'),
            reverse('lms:item_analysis'),
            reverse('lms:peer_rubric_hub'),
            reverse('lms:quiz_paper_export', args=[self.quiz.id]),
            reverse('lms:matrix_list_create'),
            reverse('lms:feedback_bank'),
            reverse('lms:live_teach_board', args=[self.classroom.code]),
            reverse('lms:live_export_participation', args=[self.classroom.code, 'pdf']),
        ):
            self.assertEqual(c_stu.get(url).status_code, 403, f'Student leaked into {url}')

        self.assertEqual(
            c_stu.post(reverse('lms:live_record_participation', args=[self.classroom.code]), {'profile_id': self.prof_s1.id}).status_code,
            403,
        )
        self.assertEqual(
            c_stu.post(reverse('lms:quick_poll_create'), {'question_text': 'Hack'}).status_code,
            403,
        )

    # ------------------------------------------------------------------
    # 2. Phase 1: Hub, Grading Queue, Item Analysis & Multi-Code Paper Exam (DOCX/PDF)
    # ------------------------------------------------------------------
    def test_assessment_hub_queue_analytics_and_paper_exam_export(self):
        # Create an OpenSubmission for the Quiz with 1 wrong answer + essay waiting for manual grading
        share = OpenAccessShare.objects.create(quiz=self.quiz, owner=self.prof_gv)
        osub = OpenSubmission.objects.create(
            share=share, full_name='Khách Thi Thử', class_name='10A1',
            attempt_snapshot=build_quiz_attempt_snapshot(self.quiz),
        )
        grade_open_quiz_submission(osub, {
            str(self.q1.id): 'A',  # wrong!
            str(self.q2.id): {'a': True, 'b': False, 'c': True, 'd': False},
            str(self.q3.id): '10',
            str(self.q4.id): 'Bài tự luận của khách',
        })

        c = Client()
        c.force_login(self.teacher)

        # Hub & Peer/Rubric Hub render 200
        self.assertEqual(c.get(reverse('lms:assessment_hub')).status_code, 200)
        self.assertEqual(c.get(reverse('lms:peer_rubric_hub')).status_code, 200)

        # Grading Queue aggregates BOTH classroom Assignment AND OpenSubmission essay!
        r_q = c.get(reverse('lms:grading_queue'))
        self.assertEqual(r_q.status_code, 200)
        self.assertContains(r_q, 'Dự án Web cá nhân')
        self.assertContains(r_q, 'Khách Thi Thử')

        # Item Analysis shows missed question q1 & exports valid Excel and PDF
        r_ana = c.get(reverse('lms:item_analysis'), {'quiz_id': self.quiz.id})
        self.assertEqual(r_ana.status_code, 200)
        self.assertContains(r_ana, '1 Byte bằng bao nhiêu bit?')

        r_ana_xls = c.get(reverse('lms:item_analysis'), {'quiz_id': self.quiz.id, 'export': 'xlsx'})
        self.assertEqual(r_ana_xls.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r_ana_xls.content))
        self.assertGreaterEqual(wb.active.max_row, 5)

        r_ana_pdf = c.get(reverse('lms:item_analysis'), {'quiz_id': self.quiz.id, 'export': 'pdf'})
        self.assertEqual(r_ana_pdf.status_code, 200)
        self.assertTrue(r_ana_pdf.content.startswith(b'%PDF-'))

        # Paper Exam Generator: 4 shuffled codes (101..104) -> valid Word (.docx) & PDF with Answer Key
        pe_url = reverse('lms:quiz_paper_export', args=[self.quiz.id])
        self.assertEqual(c.get(pe_url).status_code, 200)

        r_docx = c.post(pe_url, {
            'school_name': 'THPT Chuyên NTMK',
            'exam_title': 'Kiểm tra Giữa kỳ Tin 10',
            'num_variants': '4',
            'start_code': '101',
            'duration_minutes': '45',
            'shuffle_questions': '1',
            'shuffle_choices': '1',
            'format': 'docx',
        })
        self.assertEqual(r_docx.status_code, 200)
        doc = Document(io.BytesIO(r_docx.content))
        full_text = '\n'.join(p.text for p in doc.paragraphs)
        for tbl in doc.tables:
            for row in tbl.rows:
                full_text += '\n' + ' '.join(cell.text for cell in row.cells)
        self.assertIn('MÃ ĐỀ: 101', full_text)
        self.assertIn('MÃ ĐỀ: 104', full_text)
        self.assertIn('BẢNG ĐÁP ÁN TỔNG HỢP', full_text)

        r_pdf = c.post(pe_url, {
            'num_variants': '2', 'start_code': '201', 'duration_minutes': '45', 'format': 'pdf',
        })
        self.assertEqual(r_pdf.status_code, 200)
        self.assertTrue(r_pdf.content.startswith(b'%PDF-'))

    # ------------------------------------------------------------------
    # 3. Phase 2: Reusable Matrix Template, TT 22 Feedback & Live Teaching Toolkit
    # ------------------------------------------------------------------
    def test_matrix_template_tt22_feedback_live_teaching_and_quick_poll(self):
        c = Client()
        c.force_login(self.teacher)

        # Create Matrix Template -> add spec row -> export Excel/PDF -> generate Quiz
        r_mc = c.post(reverse('lms:matrix_list_create'), {
            'title': 'Ma trận Tin 10 HK1',
            'subject': self.subj.id,
            'grade_level': '10',
            'duration_minutes': '45',
        })
        self.assertEqual(r_mc.status_code, 302)
        matrix = ExamMatrixTemplate.objects.get(title='Ma trận Tin 10 HK1')

        c.post(reverse('lms:matrix_detail', args=[matrix.id]), {
            'action': 'add_row',
            'topic_id': self.topic.id,
            'question_type': 'mcq',
            'cognitive_level': 'NB',
            'count': '1',
            'points': '1.00',
        })
        matrix.refresh_from_db()
        self.assertEqual(matrix.total_questions, 1)

        self.assertEqual(c.get(reverse('lms:matrix_export', args=[matrix.id, 'xlsx'])).status_code, 200)
        r_mpdf = c.get(reverse('lms:matrix_export', args=[matrix.id, 'pdf']))
        self.assertEqual(r_mpdf.status_code, 200)
        self.assertTrue(r_mpdf.content.startswith(b'%PDF-'))

        r_gen = c.post(reverse('lms:matrix_generate_quiz', args=[matrix.id]), {'quiz_title': 'Đề sinh từ Ma trận HK1'})
        self.assertEqual(r_gen.status_code, 302)
        gen_qz = Quiz.objects.get(title='Đề sinh từ Ma trận HK1')
        self.assertEqual(gen_qz.quiz_questions.count(), 1)

        # TT 22 Feedback Bank auto-seeds defaults & allows custom entry
        r_fb = c.get(reverse('lms:feedback_bank'))
        self.assertEqual(r_fb.status_code, 200)
        self.assertGreaterEqual(FeedbackCommentTemplate.objects.filter(is_official=True).count(), 8)
        c.post(reverse('lms:feedback_bank'), {'action': 'create', 'category': 'excellent', 'text': 'Code Python rất sạch sẽ!'})
        self.assertTrue(FeedbackCommentTemplate.objects.filter(text='Code Python rất sạch sẽ!').exists())

        # Live Classroom Teaching Board: record +1 bonus & oral score via AJAX, save random groups, export TX
        self.assertEqual(c.get(reverse('lms:live_teach_board', args=[self.classroom.code])).status_code, 200)
        rec_url = reverse('lms:live_record_participation', args=[self.classroom.code])
        r_b = c.post(rec_url, data=json.dumps({
            'profile_id': self.prof_s1.id, 'record_type': 'bonus', 'points': 1, 'note': 'Phát biểu hay',
        }), content_type='application/json')
        self.assertEqual(r_b.status_code, 200)
        self.assertTrue(r_b.json()['ok'])

        c.post(rec_url, data=json.dumps({
            'profile_id': self.prof_s1.id, 'record_type': 'oral', 'points': 9, 'note': 'Trả bài tốt',
        }), content_type='application/json')
        self.assertEqual(ClassroomParticipationLog.objects.filter(classroom=self.classroom, profile=self.prof_s1).count(), 2)

        # Gradebook displays bonus/oral + TT22 suggestion
        r_gb = c.get(reverse('lms:classroom_gradebook', args=[self.classroom.code]))
        self.assertEqual(r_gb.status_code, 200)
        self.assertContains(r_gb, 'Miệng: 9.00')
        self.assertContains(r_gb, 'Chép nhận xét')

        # Save random groups into ClassGroup
        r_sg = c.post(
            reverse('lms:live_save_random_groups', args=[self.classroom.code]),
            data=json.dumps({'groups': [{'name': 'Nhóm Live 1', 'member_ids': [self.prof_s1.id, self.prof_s2.id]}]}),
            content_type='application/json',
        )
        self.assertEqual(r_sg.status_code, 200)
        self.assertTrue(ClassGroup.objects.filter(classroom=self.classroom, name='Nhóm Live 1').exists())

        # Export participation XLSX / CSV / PDF
        for fmt in ('xlsx', 'csv', 'pdf'):
            self.assertEqual(c.get(reverse('lms:live_export_participation', args=[self.classroom.code, fmt])).status_code, 200)

        # Live Quick Poll / Exit Ticket: create -> appears in student's classroom_detail -> projector + vote!
        r_pc = c.post(reverse('lms:quick_poll_create'), {
            'classroom_code': self.classroom.code,
            'poll_type': 'understanding',
            'question_text': 'Các em đã hiểu cách đổi số nhị phân chưa?',
            'allow_anonymous': '1',
        })
        self.assertEqual(r_pc.status_code, 302)
        poll = QuickPoll.objects.get(classroom=self.classroom)

        # Projector & HTMX live results render cleanly
        r_proj = c.get(reverse('lms:quick_poll_projector', args=[poll.id]))
        self.assertEqual(r_proj.status_code, 200)
        self.assertContains(r_proj, '<svg')
        self.assertEqual(c.get(reverse('lms:quick_poll_live_results', args=[poll.id])).status_code, 200)

        # Student sees live poll banner inside classroom_detail and votes once (updating cleanly on re-vote)
        c_stu = Client()
        c_stu.force_login(self.stu1)
        r_cd = c_stu.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertContains(r_cd, 'Các em đã hiểu cách đổi số nhị phân chưa?')

        vote_url = reverse('lms:quick_poll_vote', args=[poll.code])
        c_stu.post(vote_url, {'selected_key': 'A'})
        c_stu.post(vote_url, {'selected_key': 'B'})  # updates own vote, no duplicate!
        self.assertEqual(QuickPollVote.objects.filter(poll=poll).count(), 1)
        self.assertEqual(QuickPollVote.objects.get(poll=poll).selected_key, 'B')

        # Anonymous guest also votes via QR
        guest = Client()
        guest.post(vote_url, {'selected_key': 'A', 'voter_name': 'Khách'})
        self.assertEqual(QuickPollVote.objects.filter(poll=poll).count(), 2)

    # ------------------------------------------------------------------
    # 4. 2D Rubric Matrix: Level-to-Score Conversion, Presets, Peer Review & Assignment Preview
    # ------------------------------------------------------------------
    def test_rubric_2d_matrix_conversion_peer_review_and_student_preview(self):
        from lms.services.peer_review import assign_peer_reviews
        from lms.services.rubric_matrix import build_rubric_matrix

        c_gv = Client()
        c_gv.force_login(self.teacher)

        # Create Rubric & add 2 criteria via 2D matrix form
        rubric = Rubric.objects.create(title='Rubric Sản phẩm Web 2D', owner=self.prof_gv, subject=self.subj)
        detail_url = reverse('lms:rubric_detail', args=[rubric.id])

        # Add criterion 1 (max 4.00) with custom level descriptions, auto-computed points (100/75/50/25%)
        r_add1 = c_gv.post(detail_url, {
            'action': 'add_criterion',
            'title': 'Tính đúng đắn',
            'max_points': '4.00',
            'lv_desc_L4': 'Không lỗi nào',
            'lv_desc_L3': 'Còn 1 lỗi nhỏ',
            'lv_desc_L2': 'Chạy được cơ bản',
            'lv_desc_L1': 'Không chạy được',
        })
        self.assertEqual(r_add1.status_code, 302)
        c1 = RubricCriterion.objects.get(rubric=rubric, title='Tính đúng đắn')
        self.assertEqual(len(c1.levels), 4)
        self.assertEqual(c1.levels[0]['points'], '4.00')
        self.assertEqual(c1.levels[1]['points'], '3.00')  # 75% of 4.00
        self.assertEqual(c1.levels[2]['points'], '2.00')  # 50% of 4.00
        self.assertEqual(c1.levels[3]['points'], '1.00')  # 25% of 4.00

        # Add criterion 2 (max 6.00)
        c_gv.post(detail_url, {
            'action': 'add_criterion',
            'title': 'Giao diện & Sáng tạo',
            'max_points': '6.00',
            'lv_desc_L4': 'Đẹp, chuẩn responsive',
            'lv_desc_L3': 'Khá gọn gàng',
            'lv_desc_L2': 'Đủ dùng',
            'lv_desc_L1': 'Vỡ bố cục',
        })
        c2 = RubricCriterion.objects.get(rubric=rubric, title='Giao diện & Sáng tạo')
        self.assertEqual(c2.levels[1]['points'], '4.50')  # 75% of 6.00

        # Edit column headers & % conversion uniformly -> recalculates all criteria points!
        r_hdr = c_gv.post(detail_url, {
            'action': 'edit_level_headers',
            'col_label_L4': 'Tốt nhất', 'col_pct_L4': '100',
            'col_label_L3': 'Khá tốt', 'col_pct_L3': '80',
            'col_label_L2': 'Trung bình', 'col_pct_L2': '50',
            'col_label_L1': 'Cần cố gắng', 'col_pct_L1': '20',
        })
        self.assertEqual(r_hdr.status_code, 302)
        c1.refresh_from_db()
        c2.refresh_from_db()
        self.assertEqual(c1.levels[1]['label'], 'Khá tốt')
        self.assertEqual(c1.levels[1]['points'], '3.20')  # 80% of 4.00
        self.assertEqual(c2.levels[1]['points'], '4.80')  # 80% of 6.00

        # Apply 3-level preset (100 / 60 / 20%) then back to 4-level preset (100 / 75 / 50 / 25%)
        c_gv.post(detail_url, {'action': 'apply_preset', 'preset_key': '3_levels'})
        m3 = build_rubric_matrix(rubric)
        self.assertEqual(len(m3['columns']), 3)
        self.assertEqual(m3['rows'][0]['levels'][1]['points'], '2.40')  # 60% of 4.00

        c_gv.post(detail_url, {'action': 'apply_preset', 'preset_key': '4_levels'})
        r_det = c_gv.get(detail_url)
        self.assertEqual(r_det.status_code, 200)
        self.assertContains(r_det, 'Tính đúng đắn')
        self.assertContains(r_det, '4.50đ')

        # Attach rubric to assignment + add 2nd student's attempt so peer review can assign both
        Attempt.objects.create(
            course_item=self.ci_assign, profile=self.prof_s2, status='submitted',
            max_score=Decimal('10.00'), answers={'text_answer': 'Bài của HS2'},
        )
        PeerReviewConfig.objects.update_or_create(
            course_item=self.ci_assign,
            defaults={'is_enabled': True, 'rubric': rubric, 'reviews_per_student': 1, 'anonymous': True},
        )

        # Student sees 2D Rubric Matrix directly inside assignment player BEFORE submitting!
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)
        r_play = c_stu1.get(reverse('lms:course_item_play', args=[self.ci_assign.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'Bảng tiêu chí chấm điểm (Rubric): Rubric Sản phẩm Web 2D')
        self.assertContains(r_play, '4.50đ')

        # Run anonymous peer review assignment
        assign_peer_reviews(self.ci_assign)
        asg_by_s2 = PeerReviewAssignment.objects.get(course_item=self.ci_assign, reviewer=self.prof_s2)

        # Student 2 evaluates Student 1 using 2D Matrix level keys (tampering numeric crit_score must be IGNORED by server!)
        c_stu2 = Client()
        c_stu2.force_login(self.stu2)
        eval_url = reverse('lms:peer_review_evaluate', args=[asg_by_s2.id])
        self.assertEqual(c_stu2.get(eval_url).status_code, 200)

        r_eval = c_stu2.post(eval_url, {
            f'crit_level_{c1.id}': 'L3',     # 75% of 4.00 = 3.00 (authoritative!)
            f'crit_score_{c1.id}': '99.00',  # tampered numeric score -> must be ignored!
            f'crit_comment_{c1.id}': 'Thuật toán chạy tốt',
            f'crit_level_{c2.id}': 'L4',     # 100% of 6.00 = 6.00 (authoritative!)
            f'crit_score_{c2.id}': '0.00',   # tampered numeric score -> must be ignored!
            f'crit_comment_{c2.id}': 'Giao diện rất đẹp',
            'overall_comment': 'Bài làm tốt, trình bày rõ ràng.',
        })
        self.assertEqual(r_eval.status_code, 302)
        asg_by_s2.refresh_from_db()
        self.assertEqual(asg_by_s2.status, 'completed')
        self.assertEqual(asg_by_s2.total_score, Decimal('9.00'))  # 3.00 + 6.00

        # GradeEntry updated cleanly for stu1
        ge = GradeEntry.objects.get(course_item=self.ci_assign, profile=self.prof_s1)
        self.assertEqual(ge.normalized_score, Decimal('9.00'))
        self.assertEqual((ge.detail or {}).get('peer_avg_score'), '9.00')

        # Student 1 sees anonymous peer feedback inside assignment player WITHOUT exposing stu2 username!
        r_play_after = c_stu1.get(reverse('lms:course_item_play', args=[self.ci_assign.id]))
        self.assertContains(r_play_after, 'Phản hồi Đánh giá chéo bạn nhận được')
        self.assertContains(r_play_after, 'Bài làm tốt, trình bày rõ ràng.')
        self.assertNotContains(r_play_after, 'at_hs2')

        # Teacher sees 1-click "Chấm Rubric" button on assignment page
        r_teach_play = c_gv.get(reverse('lms:course_item_play', args=[self.ci_assign.id]))
        self.assertEqual(r_teach_play.status_code, 200)
        self.assertContains(r_teach_play, 'Chấm Rubric')

    def test_full_site_edit_flows_and_rbac(self):
        """Verify complete edit flows & RBAC for Quiz metadata/points, ExamMatrix meta/rows,
        TT22 Feedback templates, ClassAnnouncements, ClassGroups, and list-page quick edit buttons."""
        from lms.models import ClassAnnouncement, QuizQuestion

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.stu1)

        # 1. Quiz list shows "Sửa cấu hình" (?edit=<id>) loading inline right-pane form + saves in-place!
        r_ql = c_gv.get(reverse('lms:quiz_list'))
        self.assertEqual(r_ql.status_code, 200)
        self.assertContains(r_ql, f'?edit={self.quiz.id}')

        r_ql_edit = c_gv.get(f"{reverse('lms:quiz_list')}?edit={self.quiz.id}")
        self.assertEqual(r_ql_edit.status_code, 200)
        self.assertContains(r_ql_edit, 'Sửa cấu hình đề kiểm tra')
        self.assertContains(r_ql_edit, self.quiz.title)

        r_ql_save = c_gv.post(reverse('lms:quiz_list'), {
            'action': 'update_settings',
            'quiz_id': str(self.quiz.id),
            'title': 'Đề CT 2018 Sửa Tại Chỗ',
            'description': 'Sửa trực tiếp trên nhánh phải',
            'subject': str(self.subj.id),
            'grade_level': '11',
            'tf_scoring_mode': 'progressive',
            'review_policy': 'after_submit',
            'shuffle_questions': 'on',
            'shuffle_choices': 'on',
        })
        self.assertEqual(r_ql_save.status_code, 302)
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.title, 'Đề CT 2018 Sửa Tại Chỗ')
        self.assertEqual(self.quiz.grade_level, 11)

        # Quiz Builder layout: left column has Bốc ngẫu nhiên BEFORE right column Các câu hỏi trong đề
        r_qb_html = c_gv.get(reverse('lms:quiz_builder', args=[self.quiz.id])).content.decode('utf-8')
        self.assertLess(r_qb_html.index('Bốc ngẫu nhiên theo Ma trận CT 2018'), r_qb_html.index('Các câu hỏi trong đề'))

        r_qs = c_gv.post(reverse('lms:quiz_builder', args=[self.quiz.id]), {
            'action': 'update_settings',
            'title': 'Đề CT 2018 Đã Đổi Tên',
            'description': 'Hướng dẫn mới sau chỉnh sửa',
            'subject': str(self.subj.id),
            'grade_level': '12',
            'tf_scoring_mode': 'equal',
            'review_policy': 'after_due',
            'shuffle_questions': 'on',
            'shuffle_choices': 'on',
        })
        self.assertEqual(r_qs.status_code, 302)
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.title, 'Đề CT 2018 Đã Đổi Tên')
        self.assertEqual(self.quiz.description, 'Hướng dẫn mới sau chỉnh sửa')
        self.assertEqual(self.quiz.grade_level, 12)
        self.assertEqual(self.quiz.tf_scoring_mode, 'equal')

        qq_first = QuizQuestion.objects.filter(quiz=self.quiz).first()
        r_qpts = c_gv.post(reverse('lms:quiz_builder', args=[self.quiz.id]), {
            'action': 'update_question_points',
            'qq_id': str(qq_first.id),
            'points': '0.50',
        })
        self.assertEqual(r_qpts.status_code, 302)
        qq_first.refresh_from_db()
        self.assertEqual(qq_first.points, Decimal('0.50'))

        # 2. ExamMatrixTemplate: edit_meta + edit_row
        mat = ExamMatrixTemplate.objects.create(
            title='Ma trận ban đầu',
            owner=self.prof_gv,
            subject=self.subj,
            grade_level=10,
            duration_minutes=45,
            rows=[{'topic_id': None, 'topic_label': 'Tất cả chủ đề', 'question_type': 'mcq', 'cognitive_level': 'NB', 'count': 4, 'points': '0.25'}],
        )
        r_mm = c_gv.post(reverse('lms:matrix_detail', args=[mat.id]), {
            'action': 'edit_meta',
            'title': 'Ma trận HK2 (đã sửa)',
            'description': 'Mô tả mới',
            'subject': str(self.subj.id),
            'grade_level': '11',
            'duration_minutes': '60',
            'share_scope': 'public_teachers',
        })
        self.assertEqual(r_mm.status_code, 302)
        mat.refresh_from_db()
        self.assertEqual(mat.title, 'Ma trận HK2 (đã sửa)')
        self.assertEqual(mat.grade_level, 11)
        self.assertEqual(mat.duration_minutes, 60)

        r_mr = c_gv.post(reverse('lms:matrix_detail', args=[mat.id]), {
            'action': 'edit_row',
            'row_idx': '0',
            'topic_id': '',
            'question_type': 'mcq',
            'cognitive_level': 'TH',
            'count': '12',
            'points': '0.50',
        })
        self.assertEqual(r_mr.status_code, 302)
        mat.refresh_from_db()
        self.assertEqual(mat.rows[0]['count'], 12)
        self.assertEqual(mat.rows[0]['points'], '0.50')
        self.assertEqual(mat.rows[0]['cognitive_level'], 'TH')

        # 3. TT 22 Feedback Comment Template: edit own OK, edit official blocked for non-admin
        fb_own = FeedbackCommentTemplate.objects.create(owner=self.prof_gv, category='good', text='Nhận xét cũ', is_official=False)
        fb_off = FeedbackCommentTemplate.objects.create(owner=None, category='good', text='Nhận xét chuẩn', is_official=True)
        r_fbe = c_gv.post(reverse('lms:feedback_bank'), {
            'action': 'edit',
            'template_id': str(fb_own.id),
            'category': 'excellent',
            'text': 'Nhận xét đã cập nhật!',
        })
        self.assertEqual(r_fbe.status_code, 302)
        fb_own.refresh_from_db()
        self.assertEqual(fb_own.text, 'Nhận xét đã cập nhật!')
        self.assertEqual(fb_own.category, 'excellent')
        r_fbo = c_gv.post(reverse('lms:feedback_bank'), {
            'action': 'edit',
            'template_id': str(fb_off.id),
            'category': 'weak',
            'text': 'Hacked official',
        })
        self.assertEqual(r_fbo.status_code, 403)

        # 4. ClassAnnouncement: edit & delete + student blocked (403)
        ann = ClassAnnouncement.objects.create(classroom=self.classroom, author=self.prof_gv, title='TB cũ', content='Nội dung cũ')
        self.assertEqual(
            c_stu.post(reverse('lms:announcement_edit', args=[self.classroom.code, ann.id]), {'title': 'X', 'content': 'Y'}).status_code,
            403,
        )
        r_ae = c_gv.post(reverse('lms:announcement_edit', args=[self.classroom.code, ann.id]), {
            'title': 'TB mới',
            'content': 'Nội dung đã cập nhật',
            'is_pinned': '1',
        })
        self.assertEqual(r_ae.status_code, 302)
        ann.refresh_from_db()
        self.assertEqual(ann.title, 'TB mới')
        self.assertTrue(ann.is_pinned)
        r_ad = c_gv.post(reverse('lms:announcement_delete', args=[self.classroom.code, ann.id]))
        self.assertEqual(r_ad.status_code, 302)
        self.assertFalse(ClassAnnouncement.objects.filter(pk=ann.id).exists())

        # 5. ClassGroup: edit_group & delete_group
        grp = ClassGroup.objects.create(classroom=self.classroom, name='Nhóm Cũ')
        grp.members.set([self.prof_s1])
        r_ge = c_gv.post(reverse('lms:classroom_roster', args=[self.classroom.code]), {
            'action': 'edit_group',
            'group_id': str(grp.id),
            'group_name': 'Nhóm Mới',
            'member_ids': [str(self.prof_s1.id), str(self.prof_s2.id)],
        })
        self.assertEqual(r_ge.status_code, 302)
        grp.refresh_from_db()
        self.assertEqual(grp.name, 'Nhóm Mới')
        self.assertEqual(grp.members.count(), 2)
        r_gd = c_gv.post(reverse('lms:classroom_roster', args=[self.classroom.code]), {
            'action': 'delete_group',
            'group_id': str(grp.id),
        })
        self.assertEqual(r_gd.status_code, 302)
        self.assertFalse(ClassGroup.objects.filter(pk=grp.id).exists())

        # 6. Quick edit buttons present on Library, Classrooms, Classroom Detail, Matrices
        self.assertContains(c_gv.get(reverse('lms:library_list')), '/edit/')
        self.assertContains(c_gv.get(reverse('lms:classroom_list')), 'Sửa lớp')
        self.assertContains(c_gv.get(reverse('lms:classroom_detail', args=[self.classroom.code])), '?edit_item=')
        self.assertContains(c_gv.get(reverse('lms:matrix_list_create')), '#matrix-edit-meta')

