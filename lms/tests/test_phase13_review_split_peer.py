"""Phase 13 tests: In-Classroom Peer Review, Multi-Format Submission Review (HTML/ZIP/DOCX/Code/Img) & Split-Screen Grading."""

from decimal import Decimal
import io
import os
import zipfile

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from docx import Document

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    Module,
    PeerReviewAssignment,
    PeerReviewConfig,
    Resource,
    Rubric,
    RubricCriterion,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.peer_review import assign_peer_reviews
from lms.services.submission_preview import inspect_attempt_preview


class LmsSubmissionReviewAndSplitGradingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')
        cls.teacher = User.objects.create_user('rv_gv', 'rvgv@csoj.test', 'pass12345')
        cls.teacher.user_permissions.add(perm)
        cls.prof_gv = Profile.objects.create(user=cls.teacher)

        cls.stu1 = User.objects.create_user('rv_hs1', 'rvhs1@csoj.test', 'pass12345')
        cls.prof_s1 = Profile.objects.create(user=cls.stu1)

        cls.stu2 = User.objects.create_user('rv_hs2', 'rvhs2@csoj.test', 'pass12345')
        cls.prof_s2 = Profile.objects.create(user=cls.stu2)

        cls.outsider = User.objects.create_user('rv_out', 'rvout@csoj.test', 'pass12345')
        cls.prof_out = Profile.objects.create(user=cls.outsider)

        cls.subj = Subject.objects.create(code='RV_TIN', name='Tin học Web')
        cls.course = Course.objects.create(title='Lớp Web 12A', owner=cls.prof_gv, subject=cls.subj, grade_level=12)
        cls.classroom = Classroom.objects.create(name='Lớp Web 12A', course=cls.course, created_by=cls.prof_gv, academic_year='2026-2027')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_gv, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_s1, role='student', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.prof_s2, role='student', status='active')
        cls.mod = Module.objects.create(course=cls.course, title='Dự án HTML')

        cls.res = Resource.objects.create(title='Dự án Website cá nhân', owner=cls.prof_gv, subject=cls.subj, handler_code='assignment')
        get_handler('assignment').on_save(
            cls.res,
            {'prompt_body': 'Nộp trang HTML hoặc gói ZIP web.', 'allow_file_upload': True, 'allow_text_answer': True, 'allow_link_url': True},
            user=cls.teacher,
        )
        cls.ci = CourseItem.objects.create(module=cls.mod, resource=cls.res, pinned_version=cls.res.current_version, max_score=Decimal('10.00'))

        cls.rubric = Rubric.objects.create(title='Rubric Web 12', owner=cls.prof_gv, subject=cls.subj)
        cls.crit1 = RubricCriterion.objects.create(rubric=cls.rubric, title='Bố cục HTML', max_points=Decimal('5.00'), order=0)
        cls.crit2 = RubricCriterion.objects.create(rubric=cls.rubric, title='Thẩm mỹ CSS', max_points=Decimal('5.00'), order=1)
        PeerReviewConfig.objects.create(course_item=cls.ci, is_enabled=True, rubric=cls.rubric, reviews_per_student=1, anonymous=True)

    def _upload_submission(self, user, filename, content_bytes, content_type='application/octet-stream'):
        c = Client()
        c.force_login(user)
        f = SimpleUploadedFile(filename, content_bytes, content_type=content_type)
        r = c.post(reverse('lms:assignment_submit', args=[self.ci.id]), {'attachment': f})
        self.assertEqual(r.status_code, 302)
        return Attempt.objects.filter(course_item=self.ci, profile=user.profile).order_by('-id').first()

    def test_in_classroom_peer_review_and_split_screen_html_zip_docx_review(self):
        # Student 1 submits a single HTML file
        html_bytes = b'<!DOCTYPE html><html><body><h1>Xin chao CSOJ Web</h1><script>console.log(1);</script></body></html>'
        att_html = self._upload_submission(self.stu1, 'trangchu.html', html_bytes, 'text/html')

        # Malicious ZIP (zip-slip / .exe) is strictly rejected at upload time!
        bad_zbuf = io.BytesIO()
        with zipfile.ZipFile(bad_zbuf, 'w') as zf:
            zf.writestr('../escape.txt', 'evil')
            zf.writestr('malware.exe', 'MZ...')
        self.assertIsNone(self._upload_submission(self.stu2, 'evil.zip', bad_zbuf.getvalue(), 'application/zip'))

        # Student 2 submits a clean ZIP web package (index.html + style.css + app.js)
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, 'w') as zf:
            zf.writestr('index.html', '<html><head><link rel="stylesheet" href="style.css"></head><body><h2>ZIP Web Demo</h2></body></html>')
            zf.writestr('style.css', 'body { color: navy; }')
            zf.writestr('app.js', 'console.log("ok");')
        att_zip = self._upload_submission(self.stu2, 'du_an_web.zip', zbuf.getvalue(), 'application/zip')
        self.assertIsNotNone(att_zip)

        # Inspect both previews
        pv_html = inspect_attempt_preview(att_html, anonymous=True)
        self.assertEqual(pv_html['mode'], 'html_single')
        self.assertTrue(pv_html['can_live_web'])
        self.assertEqual(len(pv_html['code_files']), 1)
        self.assertIn('Xin chao CSOJ Web', pv_html['code_files'][0]['content'])
        self.assertNotIn('trangchu.html', pv_html['display_filename'])  # anonymized!

        pv_zip = inspect_attempt_preview(att_zip, anonymous=False)
        self.assertEqual(pv_zip['mode'], 'html_zip')
        self.assertTrue(pv_zip['can_live_web'])
        zip_paths = [cf['path'] for cf in pv_zip['code_files']]
        self.assertIn('index.html', zip_paths)
        self.assertIn('style.css', zip_paths)
        self.assertIn('app.js', zip_paths)

        # Assign peer reviews -> Student 1 sees Peer Review button RIGHT INSIDE classroom_detail & assignment!
        assign_peer_reviews(self.ci)
        pa_s1 = PeerReviewAssignment.objects.get(course_item=self.ci, reviewer=self.prof_s1)

        c_s1 = Client()
        c_s1.force_login(self.stu1)
        r_cls = c_s1.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertEqual(r_cls.status_code, 200)
        self.assertContains(r_cls, 'Chấm chéo:')
        self.assertContains(r_cls, reverse('lms:peer_review_evaluate', args=[pa_s1.id]))

        r_assign = c_s1.get(reverse('lms:course_item_play', args=[self.ci.id]))
        self.assertContains(r_assign, 'Nhiệm vụ Chấm chéo của bạn cho bài tập này')
        self.assertContains(r_assign, reverse('lms:attempt_review', args=[att_html.id]))

        # Student 1 opens Split-Screen Peer Review for Student 2's ZIP project -> sees both Web iframe & Code tabs + 2D Rubric
        r_eval = c_s1.get(reverse('lms:peer_review_evaluate', args=[pa_s1.id]))
        self.assertEqual(r_eval.status_code, 200)
        self.assertContains(r_eval, 'lms-split-workspace')
        self.assertContains(r_eval, 'sandbox="allow-scripts allow-forms"')
        self.assertContains(r_eval, 'Giao diện Web')
        self.assertContains(r_eval, 'Xem Code')
        self.assertContains(r_eval, 'ZIP Web Demo')
        self.assertContains(r_eval, 'body { color: navy; }')

        # Signed ZIP asset URL serves index.html with strict sandbox CSP; tampered token -> 403!
        r_zip_asset = c_s1.get(pv_zip['web_preview_url'])
        self.assertEqual(r_zip_asset.status_code, 200)
        self.assertIn('sandbox allow-scripts allow-forms', r_zip_asset['Content-Security-Policy'])
        bad_zip_url = reverse('lms:attempt_preview_zip_asset', args=[att_zip.id, 'bad-token', 'index.html'])
        self.assertEqual(c_s1.get(bad_zip_url).status_code, 403)

        # Student 1 submits peer review -> redirects back to Classroom with green "Đã chấm" badge!
        r_sub_peer = c_s1.post(reverse('lms:peer_review_evaluate', args=[pa_s1.id]), {
            f'crit_level_{self.crit1.id}': 'L4',  # 5.00
            f'crit_level_{self.crit2.id}': 'L3',  # 3.75
            'overall_comment': 'Web chạy đẹp, CSS rõ ràng!',
        })
        self.assertRedirects(r_sub_peer, reverse('lms:classroom_detail', args=[self.classroom.code]))
        r_cls_after = c_s1.get(reverse('lms:classroom_detail', args=[self.classroom.code]))
        self.assertContains(r_cls_after, 'Đã chấm')
        self.assertContains(r_cls_after, '8.75đ')

        # Strict RBAC: Outsider blocked (403) from all preview & split-grader endpoints!
        c_out = Client()
        c_out.force_login(self.outsider)
        for u in (
            reverse('lms:attempt_review', args=[att_html.id]),
            reverse('lms:attempt_preview_html', args=[att_html.id]),
            reverse('lms:assignment_grade_split', args=[att_html.id]),
        ):
            self.assertEqual(c_out.get(u).status_code, 403, f'Outsider should be blocked on {u}')
        # Student 1 also blocked from teacher split grader!
        self.assertEqual(c_s1.get(reverse('lms:assignment_grade_split', args=[att_html.id])).status_code, 403)

        # Teacher Split-Screen Grader: views HTML live preview + code on left, grades & clicks "Lưu & Chuyển bài kế tiếp"
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att_html.id]))
        self.assertEqual(r_split.status_code, 200)
        self.assertContains(r_split, 'lms-split-workspace')
        self.assertContains(r_split, 'Xin chao CSOJ Web')
        self.assertContains(r_split, 'Bố cục HTML')

        # HTML preview endpoint serves with strict sandbox CSP
        r_html_raw = c_gv.get(reverse('lms:attempt_preview_html', args=[att_html.id]))
        self.assertEqual(r_html_raw.status_code, 200)
        self.assertIn('sandbox allow-scripts allow-forms', r_html_raw['Content-Security-Policy'])

        # Save score + save_and_next=1 -> saves score & jumps straight to next ungraded student (att_zip)!
        r_save = c_gv.post(reverse('lms:assignment_grade_split', args=[att_html.id]), {
            'score': '9.50',
            'feedback': 'Giao diện rõ ràng, code sạch.',
            'save_and_next': '1',
        })
        self.assertRedirects(r_save, reverse('lms:assignment_grade_split', args=[att_zip.id]))
        att_html.refresh_from_db()
        self.assertEqual(att_html.score, Decimal('9.50'))

    def test_docx_submission_review_converts_or_extracts_cleanly(self):
        # Create a real in-memory .docx file and submit
        doc = Document()
        doc.add_paragraph('Báo cáo dự án Tin học 12 — Nhóm 1')
        dbuf = io.BytesIO()
        doc.save(dbuf)

        att_docx = self._upload_submission(
            self.stu1,
            'bao_cao.docx',
            dbuf.getvalue(),
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        )
        pv = inspect_attempt_preview(att_docx, anonymous=False)
        self.assertIn(pv['mode'], ('office_pdf', 'office_docx_text'))

        c_gv = Client()
        c_gv.force_login(self.teacher)
        r_rev = c_gv.get(reverse('lms:attempt_review', args=[att_docx.id]))
        self.assertEqual(r_rev.status_code, 200)
        if pv['mode'] == 'office_pdf':
            r_pdf = c_gv.get(reverse('lms:attempt_preview_pdf', args=[att_docx.id]))
            self.assertEqual(r_pdf.status_code, 200)
            self.assertEqual(r_pdf['Content-Type'], 'application/pdf')
            self.assertTrue(b''.join(r_pdf.streaming_content).startswith(b'%PDF-'))
