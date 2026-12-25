"""Phase 10 tests: Unified Data Exchange (Excel/JSON/AI Import + Excel/CSV/PDF Export) & Pagination/Filters."""

from decimal import Decimal
import io
import json

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
import openpyxl

from judge.models import Profile
from lms.models import (
    ClassEnrollment,
    Classroom,
    Course,
    OpenAccessShare,
    OpenSubmission,
    Question,
    Quiz,
    Resource,
    ResourceTag,
    Rubric,
    Subject,
    Topic,
)
from lms.services.data_exchange import get_exchange_spec, list_exchange_specs


class LmsDataExchangeAndPaginationTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.admin_user = User.objects.create_superuser('dx_admin', 'dxa@csoj.test', 'pass12345')
        cls.admin_prof = Profile.objects.create(user=cls.admin_user)

        cls.teacher = User.objects.create_user('dx_gv', 'dxgv@csoj.test', 'pass12345')
        cls.teacher.user_permissions.add(perm)
        cls.teacher_prof = Profile.objects.create(user=cls.teacher)

        cls.student = User.objects.create_user('dx_hs', 'dxhs@csoj.test', 'pass12345')
        cls.student_prof = Profile.objects.create(user=cls.student)

        cls.subj_tin = Subject.objects.create(code='DX_TIN', name='Tin học DX', order=1)
        cls.course = Course.objects.create(title='Lớp DX 10A', owner=cls.teacher_prof, subject=cls.subj_tin, grade_level=10)
        cls.classroom = Classroom.objects.create(
            name='Lớp DX 10A', course=cls.course, created_by=cls.teacher_prof, academic_year='2026-2027',
        )
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.teacher_prof, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.student_prof, role='student', status='active')

    # ------------------------------------------------------------------
    # 1. Registry & RBAC
    # ------------------------------------------------------------------
    def test_registry_and_rbac_boundaries(self):
        all_specs = list_exchange_specs()
        slugs = {s.slug for s in all_specs}
        for expected in ('subjects', 'departments', 'topics', 'tags', 'rubrics', 'questions', 'resources', 'quizzes', 'classrooms', 'open_submissions'):
            self.assertIn(expected, slugs)

        # Student is blocked from hub, import, template, and export
        c_stu = Client()
        c_stu.force_login(self.student)
        self.assertEqual(c_stu.get(reverse('lms:data_exchange_hub')).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:data_exchange_import', args=['topics'])).status_code, 403)
        self.assertEqual(c_stu.get(reverse('lms:data_exchange_export', args=['topics', 'pdf'])).status_code, 403)

        # Regular teacher can access hub & export subjects, but CANNOT import admin-only subjects/departments
        c_gv = Client()
        c_gv.force_login(self.teacher)
        self.assertEqual(c_gv.get(reverse('lms:data_exchange_hub')).status_code, 200)
        self.assertEqual(c_gv.get(reverse('lms:data_exchange_export', args=['subjects', 'csv'])).status_code, 200)
        self.assertEqual(c_gv.get(reverse('lms:data_exchange_import', args=['subjects'])).status_code, 403)
        self.assertEqual(c_gv.get(reverse('lms:data_exchange_import', args=['departments'])).status_code, 403)

        # Admin can access subjects import
        c_adm = Client()
        c_adm.force_login(self.admin_user)
        self.assertEqual(c_adm.get(reverse('lms:data_exchange_import', args=['subjects'])).status_code, 200)

    # ------------------------------------------------------------------
    # 2. AI Prompt -> JSON Import (Markdown fence stripped) + Preview & Commit
    # ------------------------------------------------------------------
    def test_ai_prompt_json_import_across_specs(self):
        c_adm = Client()
        c_adm.force_login(self.admin_user)

        # Admin imports Subjects from fenced AI JSON
        ai_subj_json = 'Here is the JSON:\n```json\n[{"code": "DX_TOAN", "name": "Toán học 2018", "order": 2}]\n```'
        imp_url = reverse('lms:data_exchange_import', args=['subjects'])
        r_prev = c_adm.post(imp_url, {'action': 'preview_json', 'active_tab': 'ai', 'raw_json': ai_subj_json})
        self.assertEqual(r_prev.status_code, 200)
        self.assertContains(r_prev, 'Toán học 2018')

        r_com = c_adm.post(imp_url, {'action': 'commit', 'active_tab': 'ai', 'validated_json': ai_subj_json})
        self.assertEqual(r_com.status_code, 200)
        self.assertTrue(Subject.objects.filter(code='DX_TOAN', name='Toán học 2018').exists())

        # Teacher imports Topics (even requesting scope=official gets downgraded to personal!)
        c_gv = Client()
        c_gv.force_login(self.teacher)
        topic_json = json.dumps([
            {'subject_code': 'DX_TIN', 'grade_level': 10, 'code': 'C1', 'name': 'Thuật toán sắp xếp cơ bản', 'scope': 'official'},
        ], ensure_ascii=False)
        r_top = c_gv.post(reverse('lms:data_exchange_import', args=['topics']), {
            'action': 'commit', 'validated_json': topic_json,
        })
        self.assertEqual(r_top.status_code, 200)
        created_topic = Topic.objects.get(name='Thuật toán sắp xếp cơ bản')
        self.assertEqual(created_topic.scope, 'personal')
        self.assertEqual(created_topic.owner_id, self.teacher_prof.id)

        # Teacher imports Rubric with criteria list
        rubric_json = json.dumps([{
            'title': 'Rubric Dự án Web DX',
            'subject_code': 'DX_TIN',
            'share_scope': 'public_teachers',
            'criteria': [
                {'title': 'Chức năng', 'max_points': 5, 'description': 'Đủ tính năng'},
                {'title': 'Giao diện Mobile', 'max_points': 5, 'description': 'Responsive'},
            ],
        }], ensure_ascii=False)
        r_rub = c_gv.post(reverse('lms:data_exchange_import', args=['rubrics']), {
            'action': 'commit', 'validated_json': rubric_json,
        })
        self.assertEqual(r_rub.status_code, 200)
        rb = Rubric.objects.get(title='Rubric Dự án Web DX')
        self.assertEqual(rb.criteria.count(), 2)

        # Teacher imports Question (CT 2018 MCQ) & Embed Resource & Quiz
        q_json = json.dumps([{
            'question_type': 'mcq',
            'cognitive_level': 'TH',
            'subject_code': 'DX_TIN',
            'grade_level': 10,
            'stem': 'Hệ đếm nhị phân dùng những chữ số nào?',
            'payload': {
                'choices': [{'key': 'A', 'text': '0 và 1'}, {'key': 'B', 'text': '0 đến 9'}],
                'correct': 'A',
            },
            'default_points': '0.50',
            'tags': ['CT2018', 'K10'],
        }], ensure_ascii=False)
        c_gv.post(reverse('lms:data_exchange_import', args=['questions']), {'action': 'commit', 'validated_json': q_json})
        self.assertTrue(Question.objects.filter(stem__contains='Hệ đếm nhị phân').exists())

        res_json = json.dumps([{
            'title': 'Desmos Đồ thị DX',
            'handler_code': 'embed_url',
            'subject_code': 'DX_TIN',
            'embed_url': 'https://www.desmos.com/calculator',
        }], ensure_ascii=False)
        c_gv.post(reverse('lms:data_exchange_import', args=['resources']), {'action': 'commit', 'validated_json': res_json})
        self.assertTrue(Resource.objects.filter(title='Desmos Đồ thị DX').exists())

        qz_json = json.dumps([{
            'title': 'Đề 15p DX Nhập nhanh',
            'subject_code': 'DX_TIN',
            'grade_level': 10,
            'tf_scoring_mode': 'progressive',
        }], ensure_ascii=False)
        c_gv.post(reverse('lms:data_exchange_import', args=['quizzes']), {'action': 'commit', 'validated_json': qz_json})
        self.assertTrue(Quiz.objects.filter(title='Đề 15p DX Nhập nhanh').exists())

    # ------------------------------------------------------------------
    # 3. Excel Template Download & Excel Upload Preview + Commit
    # ------------------------------------------------------------------
    def test_excel_template_download_and_upload_import(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)

        # Download template for Tags (.xlsx & .json)
        r_tpl_xlsx = c_gv.get(reverse('lms:data_exchange_template', args=['tags', 'xlsx']))
        self.assertEqual(r_tpl_xlsx.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r_tpl_xlsx.content))
        self.assertIn('DuLieuNhap', wb.sheetnames)
        self.assertIn('HuongDanCot', wb.sheetnames)

        r_tpl_json = c_gv.get(reverse('lms:data_exchange_template', args=['tags', 'json']))
        self.assertEqual(r_tpl_json.status_code, 200)
        self.assertIsInstance(json.loads(r_tpl_json.content.decode('utf-8')), list)

        # Append a new tag row into the downloaded Excel template & upload it!
        ws = wb['DuLieuNhap']
        ws.append(['TagTuExcelTiengViet', 'topic', False])
        buf = io.BytesIO()
        wb.save(buf)
        excel_upload = SimpleUploadedFile(
            'tags_import.xlsx',
            buf.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

        # Preview Excel
        r_prev = c_gv.post(reverse('lms:data_exchange_import', args=['tags']), {
            'action': 'preview_excel',
            'active_tab': 'excel',
            'excel_file': excel_upload,
        })
        self.assertEqual(r_prev.status_code, 200)
        self.assertContains(r_prev, 'TagTuExcelTiengViet')

        # Direct parse & commit check
        spec = get_exchange_spec('tags')
        buf.seek(0)
        valid_rows, errs = spec.parse_excel_file(buf)
        self.assertEqual(errs, [])
        self.assertTrue(any(r['name'] == 'TagTuExcelTiengViet' for r in valid_rows))
        stats = spec.commit_import(valid_rows, self.teacher)
        self.assertGreaterEqual(stats['created'], 1)
        self.assertTrue(ResourceTag.objects.filter(name='TagTuExcelTiengViet').exists())

    # ------------------------------------------------------------------
    # 4. Export Excel (.xlsx), UTF-8 BOM CSV (.csv) & Unicode Vietnamese PDF (.pdf)
    # ------------------------------------------------------------------
    def test_export_xlsx_csv_pdf_for_catalogs_open_scores_and_gradebook(self):
        Topic.objects.create(subject=self.subj_tin, grade_level=10, code='B', name='Mạng máy tính & Internet', scope='official')
        share = OpenAccessShare.objects.create(
            quiz=Quiz.objects.create(title='Quiz Mở PDF', owner=self.teacher_prof, subject=self.subj_tin),
            owner=self.teacher_prof,
        )
        OpenSubmission.objects.create(
            share=share, full_name='Nguyễn Thị Hương', class_name='10A1',
            status='graded', score=Decimal('9.25'), max_score=Decimal('10.00'),
        )

        c_gv = Client()
        c_gv.force_login(self.teacher)

        for slug in ('subjects', 'topics', 'tags', 'classrooms', 'open_submissions'):
            # Excel
            r_xlsx = c_gv.get(reverse('lms:data_exchange_export', args=[slug, 'xlsx']))
            self.assertEqual(r_xlsx.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.content))
            self.assertGreaterEqual(wb.active.max_row, 4)

            # CSV (UTF-8 BOM)
            r_csv = c_gv.get(reverse('lms:data_exchange_export', args=[slug, 'csv']))
            self.assertEqual(r_csv.status_code, 200)
            self.assertTrue(r_csv.content.startswith(b'\xef\xbb\xbf'))

            # PDF (ReportLab Unicode Vietnamese)
            r_pdf = c_gv.get(reverse('lms:data_exchange_export', args=[slug, 'pdf']))
            self.assertEqual(r_pdf.status_code, 200)
            self.assertEqual(r_pdf['Content-Type'], 'application/pdf')
            self.assertTrue(r_pdf.content.startswith(b'%PDF-'))
            self.assertGreater(len(r_pdf.content), 1500)

        # Gradebook CSV & PDF exports
        r_gb_csv = c_gv.get(reverse('lms:gradebook_export_format', args=[self.classroom.code, 'csv']))
        self.assertEqual(r_gb_csv.status_code, 200)
        self.assertTrue(r_gb_csv.content.startswith(b'\xef\xbb\xbf'))
        self.assertIn('dx_hs', r_gb_csv.content.decode('utf-8-sig'))

        r_gb_pdf = c_gv.get(reverse('lms:gradebook_export_format', args=[self.classroom.code, 'pdf']))
        self.assertEqual(r_gb_pdf.status_code, 200)
        self.assertTrue(r_gb_pdf.content.startswith(b'%PDF-'))

    # ------------------------------------------------------------------
    # 5. Pagination & Filters across long lists
    # ------------------------------------------------------------------
    def test_pagination_and_filters_preserve_params(self):
        # Create 15 questions & 15 topics to test pagination with per_page=10
        for i in range(1, 16):
            Question.objects.create(
                owner=self.teacher_prof,
                subject=self.subj_tin,
                grade_level=10,
                question_type='mcq',
                cognitive_level='NB',
                stem=f'Câu hỏi phân trang số {i:02d} của bộ test',
                payload={'choices': [{'key': 'A', 'text': 'Đúng'}], 'correct': 'A'},
            )
            Topic.objects.create(
                subject=self.subj_tin,
                grade_level=10,
                code=f'P{i:02d}',
                name=f'Chủ đề phân trang {i:02d}',
                scope='personal',
                owner=self.teacher_prof,
            )

        c_gv = Client()
        c_gv.force_login(self.teacher)

        # Question Bank page 1 vs page 2 with per_page=10 and query filter
        r_q1 = c_gv.get(reverse('lms:question_bank_list'), {'q': 'phân trang', 'per_page': '10', 'page': '1'})
        self.assertEqual(r_q1.status_code, 200)
        self.assertContains(r_q1, '1–10')
        self.assertContains(r_q1, 'Câu hỏi phân trang số 15')
        self.assertNotContains(r_q1, 'Câu hỏi phân trang số 01')

        r_q2 = c_gv.get(reverse('lms:question_bank_list'), {'q': 'phân trang', 'per_page': '10', 'page': '2'})
        self.assertEqual(r_q2.status_code, 200)
        self.assertContains(r_q2, '11–15')
        self.assertContains(r_q2, 'Câu hỏi phân trang số 01')

        # Organization Hub topic tab + pagination + filter
        r_hub = c_gv.get(reverse('lms:organization_hub'), {'tab': 'topics', 'q': 'Chủ đề phân trang', 'per_page': '10', 'per_page_topic': '2'})
        self.assertEqual(r_hub.status_code, 200)
        self.assertContains(r_hub, 'Chủ đề phân trang')

        # Other paginated list pages render 200 cleanly
        for url_name in ('lms:library_list', 'lms:quiz_list', 'lms:rubric_list', 'lms:classroom_list', 'lms:blueprint_list', 'lms:open_manage_dashboard'):
            resp = c_gv.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f'Failed rendering {url_name}')

    def test_topic_import_duplicate_codes_across_grades_and_row_savepoint_isolation(self):
        """Importing topics with colliding code ('A.1') across grades auto-disambiguates without crashing,
        and a DB IntegrityError or ValueError on 1 row NEVER poisons the transaction for subsequent rows."""
        from django.db import IntegrityError
        from lms.services.data_exchange import get_exchange_spec
        spec = get_exchange_spec('topics')
        raw_rows = [
            {'subject_code': self.subj_tin.code, 'grade_level': 10, 'code': 'A.1', 'name': 'Thông tin và xử lý thông tin', 'scope': 'official', 'order': 1},
            {'subject_code': self.subj_tin.code, 'grade_level': 11, 'code': 'A.1', 'name': 'Hệ điều hành', 'scope': 'official', 'order': 1},
            {'subject_code': 'MON_KHONG_TON_TAI', 'grade_level': 11, 'code': 'X.1', 'name': 'Dòng lỗi cố ý', 'scope': 'official', 'order': 2},
            {'subject_code': self.subj_tin.code, 'grade_level': 12, 'code': 'A.1', 'name': 'Trí tuệ nhân tạo', 'scope': 'official', 'order': 1},
            {'subject_code': self.subj_tin.code, 'grade_level': 10, 'code': 'A.1', 'name': 'Thông tin và xử lý thông tin (cập nhật)', 'scope': 'official', 'order': 1},
        ]
        valid_rows, val_errs = spec.validate_raw_rows(raw_rows)
        self.assertEqual(val_errs, [])
        stats = spec.commit_import(valid_rows, self.admin_user, update_existing=True)

        # Row 1, 2, 4 created (K10 A.1, K11 K11_A.1, K12 K12_A.1), Row 5 updated K10 A.1, ONLY Row 3 errored!
        self.assertEqual(stats['created'], 3)
        self.assertEqual(stats['updated'], 1)
        self.assertEqual(len(stats['errors']), 1)
        self.assertIn('MON_KHONG_TON_TAI', stats['errors'][0])
        self.assertTrue(Topic.objects.filter(subject=self.subj_tin, grade_level=10, code='A.1').exists())
        self.assertTrue(Topic.objects.filter(subject=self.subj_tin, grade_level=11, code='K11_A.1').exists())
        self.assertTrue(Topic.objects.filter(subject=self.subj_tin, grade_level=12, code='K12_A.1').exists())

        # Also verify real DB IntegrityError inside row 1 savepoint does NOT poison row 2
        orig_import_row = spec.import_row

        def flaky_import_row(row, user, context=None, update_existing=True):
            if row['code'] == 'BOOM':
                # Trigger an actual DB unique constraint violation inside the atomic block
                Topic.objects.create(subject=self.subj_tin, grade_level=10, code='A.1', name='Force DB clash')
            return orig_import_row(row, user, context=context, update_existing=update_existing)

        spec.import_row = flaky_import_row
        try:
            iso_rows, _ = spec.validate_raw_rows([
                {'subject_code': self.subj_tin.code, 'grade_level': 10, 'code': 'BOOM', 'name': 'Trigger DB IntegrityError', 'scope': 'official', 'order': 5},
                {'subject_code': self.subj_tin.code, 'grade_level': 10, 'code': 'B.1', 'name': 'Mạng máy tính sau lỗi DB', 'scope': 'official', 'order': 6},
            ])
            iso_stats = spec.commit_import(iso_rows, self.admin_user, update_existing=True)
            self.assertEqual(len(iso_stats['errors']), 1)
            self.assertEqual(iso_stats['created'], 1)
            self.assertTrue(Topic.objects.filter(subject=self.subj_tin, code='B.1').exists())
        finally:
            spec.import_row = orig_import_row

