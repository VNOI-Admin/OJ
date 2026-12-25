"""Phase 20 Tests: Saved Paper Exam Batches, Master-Quiz Mapping, OMR Excel Answer Key Template,
Offline Grading Import, Classical Test Theory (CTT) Psychometrics & Official Word Analysis Report (Online + Offline)."""

from decimal import Decimal
import io

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from docx import Document
from openpyxl import Workbook, load_workbook

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Module,
    PaperExamBatch,
    Question,
    Quiz,
    QuizQuestion,
    Resource,
    Subject,
    Topic,
)
from lms.resources.registry import get_handler
from lms.services.exam_psychometrics import compute_ctt_psychometric_report
from lms.services.scoring import build_quiz_attempt_snapshot, grade_quiz_attempt


class PsychometricsOfflineImportAndWordReportTest(TestCase):
    def setUp(self):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        self.teacher = User.objects.create_user(
            'gv_p20', 'gvp20@test.local', 'pass1234', first_name='Nguyễn', last_name='Văn Thầy'
        )
        self.teacher.user_permissions.add(perm)
        self.stu = User.objects.create_user(
            'hs_p20', 'hsp20@test.local', 'pass1234', first_name='Lê', last_name='Học Sinh'
        )
        self.prof_gv = Profile.objects.create(user=self.teacher)
        self.prof_stu = Profile.objects.create(user=self.stu)

        self.subj = Subject.objects.create(code='TIN20', name='Tin học')
        self.topic = Topic.objects.create(subject=self.subj, code='TIN11_NET', name='Mạng máy tính', grade_level=11)
        self.course = Course.objects.create(title='Khóa Tin 11', owner=self.prof_gv, subject=self.subj, grade_level=11)
        self.cls = Classroom.objects.create(name='11A1', course=self.course, created_by=self.prof_gv)
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.cls, profile=self.prof_stu, role='student', status='active')
        self.mod = Module.objects.create(course=self.course, title='Kiểm tra HK2', order=1)

        # Build a 5-question CT 2018 Quiz (3 MCQ + 1 True/False + 1 Short Answer) = 10.00đ
        self.q1 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic, grade_level=11,
            question_type='mcq', cognitive_level='NB', stem='Thiết bị kết nối các mạng khác nhau là gì?',
            payload={
                'choices': [
                    {'key': 'A', 'text': 'Router'},
                    {'key': 'B', 'text': 'Switch'},
                    {'key': 'C', 'text': 'Hub'},
                    {'key': 'D', 'text': 'Repeater'},
                ],
                'correct': 'A',
            },
        )
        self.q2 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic, grade_level=11,
            question_type='mcq', cognitive_level='TH', stem='Giao thức truyền siêu văn bản an toàn là?',
            payload={
                'choices': [
                    {'key': 'A', 'text': 'FTP'},
                    {'key': 'B', 'text': 'HTTPS'},
                    {'key': 'C', 'text': 'SMTP'},
                    {'key': 'D', 'text': 'DNS'},
                ],
                'correct': 'B',
            },
        )
        self.q3 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic, grade_level=11,
            question_type='mcq', cognitive_level='VD', stem='Địa chỉ IPv4 có độ dài bao nhiêu bit?',
            payload={
                'choices': [
                    {'key': 'A', 'text': '16 bit'},
                    {'key': 'B', 'text': '24 bit'},
                    {'key': 'C', 'text': '32 bit'},
                    {'key': 'D', 'text': '128 bit'},
                ],
                'correct': 'C',
            },
        )
        self.q4 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic, grade_level=11,
            question_type='true_false', cognitive_level='TH', stem='Xét các phát biểu về mạng LAN:',
            payload={
                'statements': [
                    {'key': 'a', 'text': 'LAN có phạm vi địa lý nhỏ', 'is_true': True},
                    {'key': 'b', 'text': 'LAN không dùng cáp mạng', 'is_true': False},
                    {'key': 'c', 'text': 'Switch hoạt động trong LAN', 'is_true': True},
                    {'key': 'd', 'text': 'LAN chỉ nối tối đa 2 máy', 'is_true': False},
                ],
            },
        )
        self.q5 = Question.objects.create(
            owner=self.prof_gv, subject=self.subj, topic=self.topic, grade_level=11,
            question_type='short_answer', cognitive_level='VD', stem='1 Byte gồm bao nhiêu bit?',
            payload={'accepted_answers': ['8']},
        )

        self.quiz = Quiz.objects.create(
            title='Kiểm tra giữa kì II Tin 11', owner=self.prof_gv, subject=self.subj, grade_level=11,
            shuffle_questions=True, shuffle_choices=True, tf_scoring_mode='progressive',
        )
        for idx, (q, pts) in enumerate(
            [(self.q1, '2.00'), (self.q2, '2.00'), (self.q3, '2.00'), (self.q4, '2.00'), (self.q5, '2.00')],
            start=1,
        ):
            QuizQuestion.objects.create(quiz=self.quiz, question=q, order=idx, points=Decimal(pts))

    def test_saved_batch_excel_answer_key_offline_import_ctt_and_word_report(self):
        """Full end-to-end: save shuffle batch -> Excel answer key (Sheet1+AnhXaDeGoc) ->
        offline Excel upload across 4 codes -> CTT psychometrics -> official Word (.docx) report."""
        c_gv = Client()
        c_gv.force_login(self.teacher)

        # 1. Create & save a 4-code PaperExamBatch (1101..1104)
        r_save = c_gv.post(
            reverse('lms:quiz_paper_export', args=[self.quiz.id]),
            {
                'department_name': 'SỞ GD&ĐT TP. CẦN THƠ',
                'school_name': 'TRƯỜNG THPT CHUYÊN TEST',
                'exam_title': 'KIỂM TRA GIỮA HỌC KÌ II',
                'duration_minutes': '45',
                'code_length': '4',
                'num_variants': '4',
                'start_code': '1101',
                'format': 'save_only',
                'save_batch': '1',
                'shuffle_questions': '1',
                'shuffle_choices': '1',
            },
        )
        self.assertEqual(r_save.status_code, 302)
        batch = PaperExamBatch.objects.get(quiz=self.quiz)
        self.assertEqual(batch.exam_codes, ['1101', '1102', '1103', '1104'])

        # 2. Download Excel Answer Key and verify EXACT Sheet1 template + Sheet2 AnhXaDeGoc
        r_key = c_gv.get(reverse('lms:paper_batch_download', args=[batch.id, 'answer_key']))
        self.assertEqual(r_key.status_code, 200)
        wb_key = load_workbook(io.BytesIO(r_key.content))
        self.assertIn('Sheet1', wb_key.sheetnames)
        self.assertIn('AnhXaDeGoc', wb_key.sheetnames)
        ws1 = wb_key['Sheet1']
        self.assertEqual(ws1['A1'].value, 'Câu')
        self.assertEqual([ws1.cell(1, c).value for c in range(2, 6)], [1101, 1102, 1103, 1104])
        self.assertEqual([ws1.cell(r, 1).value for r in range(2, 7)], [1, 2, 3, 4, 5])

        # 3. Download Offline Template & build a realistic 8-student Excel across 2 classes & 4 exam codes!
        r_tpl = c_gv.get(reverse('lms:paper_batch_download', args=[batch.id, 'offline_template']))
        self.assertEqual(r_tpl.status_code, 200)
        wb_off = load_workbook(io.BytesIO(r_tpl.content))
        ws_off = wb_off['DuLieuChamOffline']
        self.assertEqual(ws_off['E1'].value, 'Mã đề')

        # Build answers dynamically per student's exam code (4 strong students, 2 medium, 2 weak)
        var_map = {str(v['exam_code']): v for v in batch.variants_snapshot}
        def _student_answers_for_code(code, correct_qids):
            var = var_map[code]
            flat = [q for sec in var['sections'] for q in sec['questions']]
            row_ans = []
            for q in flat:
                qid = q['question_id']
                qt = q['question_type']
                if qt == 'mcq':
                    if qid in correct_qids:
                        row_ans.append(q['correct'])
                    else:
                        wrong = next(ch['key'] for ch in q['choices'] if ch['key'] != q['correct'])
                        row_ans.append(wrong)
                elif qt == 'true_false':
                    row_ans.append('Đ S Đ S' if qid in correct_qids else 'S Đ S Đ')
                elif qt == 'short_answer':
                    row_ans.append('8' if qid in correct_qids else '16')
            return row_ans

        students_spec = [
            ('HS Tốt 1', '11A1', '001', '1101', {self.q1.id, self.q2.id, self.q3.id, self.q4.id, self.q5.id}),  # 10.0
            ('HS Tốt 2', '11A1', '002', '1102', {self.q1.id, self.q2.id, self.q3.id, self.q4.id}),                # 8.0
            ('HS Khá 1', '11A1', '003', '1103', {self.q1.id, self.q2.id, self.q4.id, self.q5.id}),                # 8.0
            ('HS Khá 2', '11A1', '004', '1104', {self.q1.id, self.q2.id, self.q4.id}),                            # 6.0 (Đạt)
            ('HS TB 1', '11A2', '005', '1101', {self.q1.id, self.q2.id, self.q5.id}),                             # 6.0 (Đạt)
            ('HS Yếu 1', '11A2', '006', '1102', {self.q1.id, self.q2.id}),                                        # 4.0 (Chưa đạt)
            ('HS Yếu 2', '11A2', '007', '1103', {self.q1.id}),                                                    # 2.0 (Chưa đạt)
            ('HS Kém 1', '11A2', '008', '1104', set()),                                                           # 0.0 (Chưa đạt)
        ]
        for idx, (nm, cls_n, sbd, code, ok_set) in enumerate(students_spec, start=3):
            vals = [idx - 2, nm, cls_n, sbd, code] + _student_answers_for_code(code, ok_set) + ['']
            for ci, v in enumerate(vals, start=1):
                ws_off.cell(row=idx, column=ci, value=v)

        buf_up = io.BytesIO()
        wb_off.save(buf_up)
        up_file = SimpleUploadedFile('cham_offline.xlsx', buf_up.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

        r_imp = c_gv.post(
            reverse('lms:paper_batch_import_offline', args=[batch.id]),
            {'offline_excel': up_file, 'total_enrolled': '10', 'absent_count': '2'},
        )
        self.assertEqual(r_imp.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.offline_count, 8)

        # 4. Verify CTT Psychometric Report mapped back to Master Quiz
        rep = compute_ctt_psychometric_report(self.teacher, batch_id=batch.id)
        self.assertEqual(rep['submission_count'], 8)
        self.assertEqual(len(rep['class_rows']), 2)
        self.assertEqual(rep['tt22_tiers']['tot']['count'], 3)      # 10, 8, 8
        self.assertEqual(rep['tt22_tiers']['dat']['count'], 2)      # 6, 6
        self.assertEqual(rep['tt22_tiers']['chuadat']['count'], 3)  # 4, 2, 0
        self.assertIsNotNone(rep['cronbach_alpha'])
        self.assertGreater(rep['cronbach_alpha'], 0.5)
        self.assertEqual(len(rep['item_rows']), 5)
        # Every item should have valid P, D, r_pb
        for it in rep['item_rows']:
            self.assertIsNotNone(it['discrimination_d'])
            self.assertIsNotNone(it['point_biserial_r'])

        # 5. Export Official Word (.docx) Analysis Report for Offline Batch
        r_doc = c_gv.post(
            reverse('lms:item_analysis_export_docx'),
            {
                'batch_id': str(batch.id),
                'department_name': 'SỞ GD&ĐT TP. CẦN THƠ',
                'school_name': 'TRƯỜNG THPT CHUYÊN TEST',
                'exam_period': 'KIỂM TRA GIỮA HỌC KÌ II',
                'school_year': '2026 – 2027',
                'teacher_name': 'Nguyễn Văn Thầy',
            },
        )
        self.assertEqual(r_doc.status_code, 200)
        doc = Document(io.BytesIO(r_doc.content))
        full_txt = '\n'.join(p.text for p in doc.paragraphs) + '\n' + '\n'.join(
            c.text for t in doc.tables for r in t.rows for c in r.cells
        )
        self.assertIn('SỞ GD&ĐT TP. CẦN THƠ', full_txt)
        self.assertIn('BÁO CÁO PHÂN TÍCH KẾT QUẢ', full_txt)
        self.assertIn('I. THÔNG TIN CHUNG', full_txt)
        self.assertIn('II. THỐNG KÊ KẾT QUẢ ĐIỂM SỐ', full_txt)
        self.assertIn('0 – dưới 3,5', full_txt)
        self.assertIn('Chưa đạt', full_txt)
        self.assertIn('Cronbach', full_txt)
        self.assertIn('III. PHÂN TÍCH KẾT QUẢ THEO TỪNG CÂU HỎI', full_txt)
        self.assertIn('IV. NGUYÊN NHÂN, BIỆN PHÁP VÀ KẾT LUẬN', full_txt)
        self.assertIn('Tổ trưởng chuyên môn', full_txt)
        self.assertIn('11A1', full_txt)
        self.assertIn('11A2', full_txt)
        self.assertIn('Phân tích kết quả', doc.sections[0].footer.paragraphs[0].text)

        # 6. Online Quiz also exports the exact same Official Word (.docx) Report!
        res_q = Resource.objects.create(title=self.quiz.title, owner=self.prof_gv, subject=self.subj, handler_code='quiz')
        get_handler('quiz').on_save(res_q, {'quiz': self.quiz}, user=self.teacher)
        ci = CourseItem.objects.create(module=self.mod, resource=res_q, pinned_version=res_q.current_version, max_score=Decimal('10.00'))
        snap = build_quiz_attempt_snapshot(self.quiz)
        ans_on = {str(q['question_id']): q.get('correct', '8') for q in snap['questions'] if q['question_type'] in ('mcq', 'short_answer')}
        att = Attempt.objects.create(
            course_item=ci, profile=self.prof_stu, attempt_number=1, status='submitted',
            submitted_at=timezone.now(), max_score=Decimal('10.00'), attempt_snapshot=snap, answers=ans_on,
        )
        grade_quiz_attempt(att, ans_on)

        r_on_doc = c_gv.post(reverse('lms:item_analysis_export_docx'), {'quiz_id': str(self.quiz.id)})
        self.assertEqual(r_on_doc.status_code, 200)
        doc_on = Document(io.BytesIO(r_on_doc.content))
        on_txt = '\n'.join(p.text for p in doc_on.paragraphs) + '\n' + '\n'.join(
            c.text for t in doc_on.tables for r in t.rows for c in r.cells
        )
        self.assertIn('BÁO CÁO PHÂN TÍCH KẾT QUẢ', on_txt)
        self.assertIn('11A1', on_txt)

        # 7. Access control: Student MUST be blocked (403) from all batch/report endpoints
        c_stu = Client()
        c_stu.force_login(self.stu)
        self.assertEqual(c_stu.get(reverse('lms:paper_batch_download', args=[batch.id, 'answer_key'])).status_code, 403)
        self.assertEqual(c_stu.post(reverse('lms:paper_batch_import_offline', args=[batch.id])).status_code, 403)
        self.assertEqual(c_stu.post(reverse('lms:item_analysis_export_docx'), {'quiz_id': str(self.quiz.id)}).status_code, 403)
