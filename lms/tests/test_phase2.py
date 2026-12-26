"""Phase 2 unit tests: HTML AI sandbox & zip-slip, postMessage server validation, AntiCheat, Reading Heartbeat, Embed, Assignment, Shortcodes."""

from datetime import timedelta
from decimal import Decimal
import io
import json
import shutil
from unittest.mock import patch
import zipfile

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Problem, ProblemGroup, Profile
from lms.models import (
    AntiCheatLog,
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    GradeEntry,
    Module,
    ReadingLog,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.shortcodes import render_lms_shortcodes
from lms.services.storage import get_private_storage_root, save_html_ai_upload
from lms.tasks import convert_office_version_sync


def _make_zip_bytes(entries, symlink_names=None):
    buf = io.BytesIO()
    symlink_names = set(symlink_names or [])
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name)
            if name in symlink_names:
                info.external_attr = (0o120777 << 16)
            zf.writestr(info, content)
    return buf.getvalue()


class LmsPhase2TestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.subject = Subject.objects.create(code='TIN2', name='Tin học 2')
        perm = Permission.objects.get(content_type__app_label='lms', codename='create_course')

        cls.teacher_user = User.objects.create_user('gv_p2', 'gvp2@csoj.test', 'pass12345')
        cls.teacher_user.user_permissions.add(perm)
        cls.teacher_profile = Profile.objects.create(user=cls.teacher_user)

        cls.student_user = User.objects.create_user('hs_p2', 'hsp2@csoj.test', 'pass12345')
        cls.student_profile = Profile.objects.create(user=cls.student_user)

        cls.outsider_user = User.objects.create_user('hs_out', 'out@csoj.test', 'pass12345')
        cls.outsider_profile = Profile.objects.create(user=cls.outsider_user)

        cls.course = Course.objects.create(title='Khóa P2', owner=cls.teacher_profile, subject=cls.subject, grade_level=10)
        cls.classroom = Classroom.objects.create(name='10A-P2', course=cls.course, created_by=cls.teacher_profile)
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.teacher_profile, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=cls.classroom, profile=cls.student_profile, role='student', status='active')
        cls.module = Module.objects.create(course=cls.course, title='Chương 1')

        cls.pg, _ = ProblemGroup.objects.get_or_create(name='Uncategorized', defaults={'full_name': 'Uncategorized'})
        cls.pub_problem = Problem.objects.create(
            code='P2_PUB', name='Public Problem', group=cls.pg, points=10, is_public=True,
            time_limit=1.0, memory_limit=65536,
        )
        cls.priv_problem = Problem.objects.create(
            code='P2_PRIV', name='Secret Problem', group=cls.pg, points=10, is_public=False,
            time_limit=1.0, memory_limit=65536,
        )

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(get_private_storage_root(), ignore_errors=True)

    def test_all_phase2_handlers_registered_with_capabilities(self):
        for code in ('vnoj_contest', 'vnoj_problem', 'html_ai', 'doc_pdf', 'embed_url', 'assignment'):
            self.assertIsNotNone(get_handler(code), f'Missing handler {code}')
        self.assertTrue(get_handler('html_ai').supports_anti_cheat)
        self.assertTrue(get_handler('html_ai').supports_timer)
        self.assertTrue(get_handler('doc_pdf').supports_reading_track)
        self.assertTrue(get_handler('assignment').supports_rubric)

    def test_zip_slip_disallowed_ext_and_symlink_blocked(self):
        # 1. Path traversal zip-slip
        evil_zip = SimpleUploadedFile('evil.zip', _make_zip_bytes({'../../evil.html': b'<h1>x</h1>'}))
        with self.assertRaises(ValidationError):
            save_html_ai_upload(evil_zip, 999)

        # 2. Absolute path
        abs_zip = SimpleUploadedFile('abs.zip', _make_zip_bytes({'/etc/passwd.html': b'x'}))
        with self.assertRaises(ValidationError):
            save_html_ai_upload(abs_zip, 999)

        # 3. Disallowed extension (.php)
        php_zip = SimpleUploadedFile('php.zip', _make_zip_bytes({'index.html': b'ok', 'shell.php': b'<?php ?>'}))
        with self.assertRaises(ValidationError):
            save_html_ai_upload(php_zip, 999)

        # 4. Symlink
        sym_zip = SimpleUploadedFile('sym.zip', _make_zip_bytes({'index.html': b'/etc/passwd'}, symlink_names={'index.html'}))
        with self.assertRaises(ValidationError):
            save_html_ai_upload(sym_zip, 999)

    def test_html_ai_manifest_sandbox_headers_and_postmessage_validation(self):
        zip_data = _make_zip_bytes({
            'index.html': b'<html><body><h1>AI Quiz</h1><script src="app.js"></script></body></html>',
            'app.js': b'console.log("ok");',
            'manifest.json': json.dumps({
                'title': 'Mô phỏng Sắp xếp nổi bọt',
                'max_score': 10,
                'suggested_minutes': 15,
                'grade': 10,
                'tags': ['Sorting', 'CT2018'],
            }).encode('utf-8'),
        })
        res = Resource.objects.create(title='Untitled', owner=self.teacher_profile, handler_code='html_ai')
        handler = get_handler('html_ai')
        version = handler.on_save(
            res,
            {'package_file': SimpleUploadedFile('bubble.zip', zip_data)},
            user=self.teacher_user,
        )
        res.refresh_from_db()
        self.assertEqual(res.title, 'Mô phỏng Sắp xếp nổi bọt')
        self.assertEqual(res.grade_level, 10)
        self.assertEqual(version.payload['entry_file'], 'index.html')
        self.assertTrue(res.tags.filter(name='Sorting').exists())

        item = CourseItem.objects.create(
            module=self.module, resource=res, max_score=Decimal('10.00'),
            config={'time_limit_minutes': 10, 'max_tab_switches': 2},
        )

        # Student opens player -> creates attempt & renders iframe
        s_client = Client()
        s_client.force_login(self.student_user)
        resp_play = s_client.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(resp_play.status_code, 200)
        self.assertContains(resp_play, 'sandbox="allow-scripts allow-forms"')

        # Secure HTML asset view checks CSP sandbox + CORS + IDOR
        asset_url = reverse('lms:secure_html_ai_asset', args=[item.id, 'index.html'])
        resp_asset = s_client.get(asset_url)
        self.assertEqual(resp_asset.status_code, 200)
        self.assertIn('sandbox allow-scripts allow-forms', resp_asset['Content-Security-Policy'])
        self.assertEqual(resp_asset['Access-Control-Allow-Origin'], '*')

        out_client = Client()
        out_client.force_login(self.outsider_user)
        self.assertEqual(out_client.get(asset_url).status_code, 403)

        # postMessage Submit API validation
        attempt = Attempt.objects.get(course_item=item, profile=self.student_profile)
        submit_url = reverse('lms:api_attempt_submit', args=[attempt.id])

        # Wrong token -> 403
        r_bad_tok = s_client.post(
            submit_url,
            data=json.dumps({'attemptToken': 'wrong', 'score': 8, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_bad_tok.status_code, 403)

        # Score out of bounds -> 400
        r_overflow = s_client.post(
            submit_url,
            data=json.dumps({'attemptToken': attempt.attempt_token, 'score': 15, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_overflow.status_code, 400)

        # Valid score (simulate normal 30s elapsed so not flagged suspicious)
        Attempt.objects.filter(pk=attempt.pk).update(started_at=timezone.now() - timedelta(seconds=30))
        r_ok = s_client.post(
            submit_url,
            data=json.dumps({'attemptToken': attempt.attempt_token, 'score': 8.5, 'maxScore': 10, 'answers': {'q1': 'A'}}),
            content_type='application/json',
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.json()['ok'])
        grade = GradeEntry.objects.get(course_item=item, profile=self.student_profile)
        self.assertEqual(grade.final_score, Decimal('8.50'))

        # Duplicate submit blocked -> 400
        r_dup = s_client.post(
            submit_url,
            data=json.dumps({'attemptToken': attempt.attempt_token, 'score': 10, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_dup.status_code, 400)

    def test_server_clock_expiry_and_anticheat_auto_lock(self):
        res = Resource.objects.create(title='HTML Exam', owner=self.teacher_profile, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res,
            {'package_file': SimpleUploadedFile('exam.html', b'<html><body>Exam</body></html>')},
            user=self.teacher_user,
        )
        item = CourseItem.objects.create(
            module=self.module, resource=res,
            config={'time_limit_minutes': 5, 'max_tab_switches': 2},
        )
        s_client = Client()
        s_client.force_login(self.student_user)

        # Test server-side expiration blocks late submit
        att1 = Attempt.objects.create(
            course_item=item,
            profile=self.student_profile,
            resource_version=res.current_version,
            attempt_number=1,
            started_at=timezone.now() - timedelta(minutes=10),
            expires_at=timezone.now() - timedelta(minutes=5),
        )
        r_exp = s_client.post(
            reverse('lms:api_attempt_submit', args=[att1.id]),
            data=json.dumps({'attemptToken': att1.attempt_token, 'score': 9, 'maxScore': 10}),
            content_type='application/json',
        )
        self.assertEqual(r_exp.status_code, 400)
        att1.refresh_from_db()
        self.assertEqual(att1.status, 'expired')

        # Test anti-cheat auto-lock after 2 tab switches
        att2 = Attempt.objects.create(
            course_item=item,
            profile=self.student_profile,
            resource_version=res.current_version,
            attempt_number=2,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        ac_url = reverse('lms:api_anti_cheat')
        r1 = s_client.post(
            ac_url,
            data=json.dumps({'course_item_id': item.id, 'attempt_id': att2.id, 'event_type': 'tab_switch'}),
            content_type='application/json',
        )
        self.assertFalse(r1.json()['locked'])
        r2 = s_client.post(
            ac_url,
            data=json.dumps({'course_item_id': item.id, 'attempt_id': att2.id, 'event_type': 'window_blur'}),
            content_type='application/json',
        )
        self.assertTrue(r2.json()['locked'])
        att2.refresh_from_db()
        self.assertEqual(att2.status, 'locked')
        self.assertTrue(att2.cheat_flag)
        self.assertTrue(AntiCheatLog.objects.filter(attempt=att2, event_type='auto_locked').exists())

    def test_doc_pdf_upload_reading_heartbeat_and_missing_libreoffice_fallback(self):
        fake_pdf = b'%PDF-1.4\n1 0 obj<< /Type /Page >>endobj\n2 0 obj<< /Type /Page >>endobj\n%%EOF'
        res = Resource.objects.create(title='Giáo trình Python', owner=self.teacher_profile, handler_code='doc_pdf')
        version = get_handler('doc_pdf').on_save(
            res,
            {'document_file': SimpleUploadedFile('py.pdf', fake_pdf), 'min_reading_minutes': 0, 'min_pages_pct': 50},
            user=self.teacher_user,
        )
        self.assertEqual(version.conversion_status, 'ready')
        self.assertEqual(version.page_count, 2)

        item = CourseItem.objects.create(
            module=self.module, resource=res, max_score=Decimal('10.00'),
            config={'min_reading_minutes': 0, 'min_pages_pct': 50},
        )
        s_client = Client()
        s_client.force_login(self.student_user)
        self.assertEqual(s_client.get(reverse('lms:course_item_play', args=[item.id])).status_code, 200)
        self.assertEqual(s_client.get(reverse('lms:secure_doc_pdf_file', args=[item.id, 'pdf'])).status_code, 200)

        ping_url = reverse('lms:api_reading_ping')
        # Ping 1 -> page 1 of 2 (50% visited, meets 50% threshold)
        r1 = s_client.post(
            ping_url,
            data=json.dumps({'course_item_id': item.id, 'current_page': 1, 'total_pages': 2}),
            content_type='application/json',
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()['delta_added'], 15)
        self.assertEqual(r1.json()['completion_pct'], '50.00')

        # Immediate spam ping (< 8s) -> throttled
        r_spam = s_client.post(
            ping_url,
            data=json.dumps({'course_item_id': item.id, 'current_page': 2, 'total_pages': 2}),
            content_type='application/json',
        )
        self.assertTrue(r_spam.json()['throttled'])
        self.assertEqual(r_spam.json()['delta_added'], 0)

        # Backdate last_ping_at by 120s -> delta clamped to MAX 35s
        log = ReadingLog.objects.get(course_item=item, profile=self.student_profile)
        ReadingLog.objects.filter(pk=log.pk).update(last_ping_at=timezone.now() - timedelta(seconds=120))
        r2 = s_client.post(
            ping_url,
            data=json.dumps({'course_item_id': item.id, 'current_page': 2, 'total_pages': 2}),
            content_type='application/json',
        )
        self.assertEqual(r2.json()['delta_added'], 35)
        self.assertEqual(r2.json()['completion_pct'], '100.00')

        grade = GradeEntry.objects.get(course_item=item, profile=self.student_profile)
        self.assertEqual(grade.final_score, Decimal('10.00'))

        # Test graceful failure when LibreOffice is missing
        with patch('lms.tasks.shutil.which', return_value=None):
            res_conv = convert_office_version_sync(version.id)
            self.assertFalse(res_conv['ok'])
            version.refresh_from_db()
            self.assertEqual(version.conversion_status, 'failed')
            self.assertIn('LibreOffice', version.conversion_error)

    def test_pptx_fallback_slide_viewer_when_impress_missing(self):
        """When LibreOffice Impress is not installed, .pptx renders an interactive Slide Viewer
        (title, bullets, tables, embedded images) in both Student Preview and Classroom Player."""
        import zipfile
        buf = io.BytesIO()
        slide1_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:cSld><p:spTree>'
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
            '<p:txBody><a:p><a:r><a:t>Bài 19: Cấu trúc rẽ nhánh IF</a:t></a:r></a:p></p:txBody></p:sp>'
            '<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>'
            '<p:txBody><a:p><a:r><a:t>Câu lệnh if-else trong Python</a:t></a:r></a:p></p:txBody></p:sp>'
            '<p:graphicFrame><a:graphic><a:graphicData><a:tbl>'
            '<a:tr><a:tc><a:txBody><a:p><a:r><a:t>Biểu thức</a:t></a:r></a:p></a:txBody></a:tc>'
            '<a:tc><a:txBody><a:p><a:r><a:t>Kết quả</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
            '<a:tr><a:tc><a:txBody><a:p><a:r><a:t>5 &gt; 3</a:t></a:r></a:p></a:txBody></a:tc>'
            '<a:tc><a:txBody><a:p><a:r><a:t>True</a:t></a:r></a:p></a:txBody></a:tc></a:tr>'
            '</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
            '<p:pic><p:blipFill><a:blip r:embed="rId1"/></p:blipFill></p:pic>'
            '</p:spTree></p:cSld></p:sld>'
        )
        rels_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="../media/img1.png"/>'
            '</Relationships>'
        )
        tiny_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 24
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('ppt/slides/slide1.xml', slide1_xml)
            zf.writestr('ppt/slides/_rels/slide1.xml.rels', rels_xml)
            zf.writestr('ppt/media/img1.png', tiny_png)
        buf.seek(0)

        res = Resource.objects.create(title='Cấu trúc rẽ nhánh IF', owner=self.teacher_profile, handler_code='doc_pdf')
        with patch('lms.resources.handlers.doc_pdf.enqueue_office_conversion') as _m:
            ver = get_handler('doc_pdf').on_save(
                res,
                {'document_file': SimpleUploadedFile('b19_if.pptx', buf.getvalue()), 'min_reading_minutes': 2, 'min_pages_pct': 80},
                user=self.teacher_user,
            )
        ver.conversion_status = 'failed'
        ver.conversion_error = 'Missing libreoffice-impress-nogui'
        ver.save(update_fields=['conversion_status', 'conversion_error'])

        # 1. Teacher Preview renders interactive slide viewer cleanly (HTTP 200)
        t_client = Client()
        t_client.force_login(self.teacher_user)
        r_prev = t_client.get(reverse('lms:preview_resource', args=[res.id]))
        self.assertEqual(r_prev.status_code, 200)
        self.assertContains(r_prev, 'Bài 19: Cấu trúc rẽ nhánh IF')
        self.assertContains(r_prev, 'Câu lệnh if-else trong Python')
        self.assertContains(r_prev, 'Biểu thức')
        self.assertContains(r_prev, 'data:image/png;base64,')

        # 2. Student Classroom Player renders slides cleanly & tracks reading heartbeat
        item = CourseItem.objects.create(module=self.module, resource=res, pinned_version=ver, max_score=Decimal('10.00'))
        s_client = Client()
        s_client.force_login(self.student_user)
        r_play = s_client.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'lms-pptx-slide-card')
        self.assertContains(r_play, 'enableReadingHeartbeat: true')

    def test_doc_pdf_interactive_svg_and_download_policy_enforcement(self):
        """PPTX Interactive SVG player renders sandboxed SVG slideshow with postMessage bridge,
        and allow_download / per-Classroom / per-QR block policy enforces HTTP 403 on original download."""
        import os
        from lms.models import OpenAccessShare
        from lms.resources.handlers.doc_pdf import is_doc_download_allowed
        from lms.services.storage import safe_resolve_private_path
        from lms.tasks import count_svg_slides, inject_svg_lms_bridge

        fake_pdf = b'%PDF-1.4\n1 0 obj<< /Type /Page >>endobj\n%%EOF'
        res = Resource.objects.create(title='Slide Bảo Mật', owner=self.teacher_profile, handler_code='doc_pdf')
        ver = get_handler('doc_pdf').on_save(
            res,
            {
                'document_file': SimpleUploadedFile('lesson.pdf', fake_pdf),
                'min_reading_minutes': 2,
                'min_pages_pct': 80,
                'allow_download': False,
            },
            user=self.teacher_user,
        )
        # Simulate Interactive SVG slideshow exported alongside the presentation
        svg_rel = os.path.join(os.path.dirname(ver.file_path), 'lesson.svg')
        svg_abs = safe_resolve_private_path(svg_rel)
        with open(svg_abs, 'w', encoding='utf-8') as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" ooo:number-of-slides="5"><g class="Slide"></g></svg>')
        self.assertTrue(inject_svg_lms_bridge(svg_abs))
        self.assertEqual(count_svg_slides(svg_abs), 5)
        with open(svg_abs, 'r', encoding='utf-8') as f:
            self.assertIn('CSOJ_LMS_SVG_BRIDGE_V1', f.read())

        ver.payload = {**dict(ver.payload or {}), 'svg_path': svg_rel, 'svg_slide_count': 5}
        ver.page_count = 5
        ver.conversion_status = 'ready'
        ver.save(update_fields=['payload', 'page_count', 'conversion_status'])

        item = CourseItem.objects.create(module=self.module, resource=res, pinned_version=ver, max_score=Decimal('10.00'))

        # 1. Student inherits allow_download=False -> player hides download link, shows SVG slideshow, /original/ returns 403!
        self.assertFalse(is_doc_download_allowed(course_item=item, is_staff=False))
        self.assertTrue(is_doc_download_allowed(course_item=item, is_staff=True))

        s_client = Client()
        s_client.force_login(self.student_user)
        r_play = s_client.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'id="lms-svg-iframe"')
        self.assertContains(r_play, 'Chỉ xem trực tuyến (Không cho tải)')
        self.assertNotContains(r_play, 'Tải tệp gốc')

        r_svg = s_client.get(reverse('lms:secure_doc_pdf_file', args=[item.id, 'svg']))
        self.assertEqual(r_svg.status_code, 200)
        self.assertIn('image/svg+xml', r_svg['Content-Type'])
        self.assertEqual(r_svg['Content-Security-Policy'], 'sandbox allow-scripts;')

        r_orig_blocked = s_client.get(reverse('lms:secure_doc_pdf_file', args=[item.id, 'original']))
        self.assertEqual(r_orig_blocked.status_code, 403)

        # 2. Teacher can ALWAYS download original even when blocked for students
        t_client = Client()
        t_client.force_login(self.teacher_user)
        self.assertEqual(t_client.get(reverse('lms:secure_doc_pdf_file', args=[item.id, 'original'])).status_code, 200)

        # 3. Classroom override allow_download_policy='allow' lets students in THIS class download without changing root Resource
        item.config = {**dict(item.config or {}), 'allow_download_policy': 'allow'}
        item.save(update_fields=['config'])
        self.assertEqual(s_client.get(reverse('lms:secure_doc_pdf_file', args=[item.id, 'original'])).status_code, 200)

        # 4. Open QR share inherits Resource block (or explicit block) -> 403 on /original/, 200 on /svg/
        share = OpenAccessShare.objects.create(
            title='QR Slide Blocked', owner=self.teacher_profile, resource=res, pinned_version=ver,
            allow_download_policy='block', is_active=True,
        )
        c_guest = Client()
        r_ci = c_guest.post(reverse('lms:open_share_checkin', args=[share.access_code]), {'full_name': 'HS Khách', 'class_name': '10A1'})
        self.assertEqual(r_ci.status_code, 302)
        r_qplay = c_guest.get(r_ci['Location'])
        self.assertEqual(r_qplay.status_code, 200)
        self.assertContains(r_qplay, 'id="open-svg-iframe"')
        self.assertContains(r_qplay, 'Chỉ xem trực tuyến (Không cho tải)')
        self.assertEqual(c_guest.get(reverse('lms:open_doc_pdf_file', args=[share.access_code, 'svg'])).status_code, 200)
        self.assertEqual(c_guest.get(reverse('lms:open_doc_pdf_file', args=[share.access_code, 'original'])).status_code, 403)

    def test_embed_url_normalization_and_youtube_iframe_attributes(self):
        """Share URLs (YouTube youtu.be/watch/shorts/live/playlist, Google Drive/Slides/Docs,
        Vimeo, Canva) auto-normalize to embed URLs and render with YouTube-compatible referrerpolicy."""
        from lms.resources.handlers.embed_url import normalize_embed_url

        # 1. Exact YouTube share link with playlist (Resource #17 regression)
        self.assertEqual(
            normalize_embed_url('https://youtu.be/tQPBNt5zdeg?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM'),
            'https://www.youtube.com/embed/tQPBNt5zdeg?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM&rel=0',
        )
        # 2. YouTube watch?v= with timestamp t=1m30s
        self.assertEqual(
            normalize_embed_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1m30s'),
            'https://www.youtube.com/embed/dQw4w9WgXcQ?start=90&rel=0',
        )
        # 3. YouTube shorts, live, playlist, and already-embedded URL
        self.assertEqual(
            normalize_embed_url('https://www.youtube.com/shorts/tQPBNt5zdeg'),
            'https://www.youtube.com/embed/tQPBNt5zdeg?rel=0',
        )
        self.assertEqual(
            normalize_embed_url('https://youtube.com/live/tQPBNt5zdeg'),
            'https://www.youtube.com/embed/tQPBNt5zdeg?rel=0',
        )
        self.assertEqual(
            normalize_embed_url('https://www.youtube.com/playlist?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM'),
            'https://www.youtube.com/embed/videoseries?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM&rel=0',
        )
        # 4. Google Drive, Slides, Docs, Vimeo, Canva, GeoGebra passthrough
        self.assertEqual(
            normalize_embed_url('https://drive.google.com/file/d/1AbCdEfGhIjK/view?usp=sharing'),
            'https://drive.google.com/file/d/1AbCdEfGhIjK/preview',
        )
        self.assertEqual(
            normalize_embed_url('https://docs.google.com/presentation/d/1XyZ123/edit#slide=id.p'),
            'https://docs.google.com/presentation/d/1XyZ123/embed',
        )
        self.assertEqual(
            normalize_embed_url('https://docs.google.com/document/d/1DocAbc/edit'),
            'https://docs.google.com/document/d/1DocAbc/preview',
        )
        self.assertEqual(
            normalize_embed_url('https://vimeo.com/123456789'),
            'https://player.vimeo.com/video/123456789',
        )
        self.assertEqual(
            normalize_embed_url('https://www.canva.com/design/DAF12345/abcd/edit'),
            'https://www.canva.com/design/DAF12345/abcd/view?embed',
        )
        self.assertEqual(
            normalize_embed_url('https://www.geogebra.org/classic'),
            'https://www.geogebra.org/classic',
        )

        # 5. Integration: already-saved youtu.be Resource renders normalized embed src + strict-origin-when-cross-origin
        raw_yt = 'https://youtu.be/tQPBNt5zdeg?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM'
        res_yt = Resource.objects.create(title='Video cấu trúc điều khiển', owner=self.teacher_profile, handler_code='embed_url')
        get_handler('embed_url').on_save(
            res_yt, {'embed_url': raw_yt, 'allow_self_complete': True}, user=self.teacher_user,
        )
        item_yt = CourseItem.objects.create(module=self.module, resource=res_yt, max_score=Decimal('10.00'))

        # Student Classroom Player
        s_client = Client()
        s_client.force_login(self.student_user)
        resp_play = s_client.get(reverse('lms:course_item_play', args=[item_yt.id]))
        self.assertEqual(resp_play.status_code, 200)
        self.assertContains(
            resp_play,
            'src="https://www.youtube.com/embed/tQPBNt5zdeg?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM&amp;rel=0"',
        )
        self.assertContains(resp_play, 'referrerpolicy="strict-origin-when-cross-origin"')
        self.assertContains(resp_play, 'allow-presentation')
        self.assertContains(resp_play, f'href="{raw_yt}"')

        # Teacher Student Preview
        t_client = Client()
        t_client.force_login(self.teacher_user)
        resp_prev = t_client.get(reverse('lms:preview_resource', args=[res_yt.id]))
        self.assertEqual(resp_prev.status_code, 200)
        self.assertContains(
            resp_prev,
            'https://www.youtube.com/embed/tQPBNt5zdeg?list=PLCc5QEnKOqRgthSlB0mAOvb9ylHnL4IXM&amp;rel=0',
        )

    def test_embed_url_security_and_assignment_workflow(self):
        # Embed URL rejects javascript: scheme
        embed_form_cls = get_handler('embed_url').get_form_class()
        bad_form = embed_form_cls({'embed_url': 'javascript:alert(1)'})
        self.assertFalse(bad_form.is_valid())

        # Valid embed URL + self-complete
        res_emb = Resource.objects.create(title='GeoGebra', owner=self.teacher_profile, handler_code='embed_url')
        get_handler('embed_url').on_save(
            res_emb, {'embed_url': 'https://www.geogebra.org/classic', 'allow_self_complete': True}, user=self.teacher_user,
        )
        item_emb = CourseItem.objects.create(module=self.module, resource=res_emb, max_score=Decimal('10.00'))
        s_client = Client()
        s_client.force_login(self.student_user)
        self.assertEqual(s_client.get(reverse('lms:course_item_play', args=[item_emb.id])).status_code, 200)
        s_client.post(reverse('lms:api_embed_self_complete', args=[item_emb.id]))
        self.assertEqual(
            GradeEntry.objects.get(course_item=item_emb, profile=self.student_profile).final_score,
            Decimal('10.00'),
        )

        # Assignment submit + teacher grade + file download RBAC
        res_asg = Resource.objects.create(title='Dự án cuối kỳ', owner=self.teacher_profile, handler_code='assignment')
        get_handler('assignment').on_save(res_asg, {'prompt_body': 'Nộp file mã nguồn'}, user=self.teacher_user)
        item_asg = CourseItem.objects.create(module=self.module, resource=res_asg, max_score=Decimal('10.00'))

        s_client.post(
            reverse('lms:assignment_submit', args=[item_asg.id]),
            {
                'text_answer': 'print("Hello CSOJ")',
                'link_url': 'https://github.com/example/repo',
                'attachment': SimpleUploadedFile('solution.py', b'print(42)'),
            },
        )
        att = Attempt.objects.get(course_item=item_asg, profile=self.student_profile)
        file_url = reverse('lms:secure_assignment_file', args=[att.id])
        self.assertEqual(s_client.get(file_url).status_code, 200)

        # Outsider cannot download student's attachment
        out_client = Client()
        out_client.force_login(self.outsider_user)
        self.assertEqual(out_client.get(file_url).status_code, 403)

        # Teacher grades assignment -> GradeEntry updated
        t_client = Client()
        t_client.force_login(self.teacher_user)
        self.assertEqual(t_client.get(file_url).status_code, 200)
        t_client.post(reverse('lms:assignment_grade', args=[att.id]), {'score': '9.25', 'feedback': 'Rất tốt!'})
        self.assertEqual(
            GradeEntry.objects.get(course_item=item_asg, profile=self.student_profile).final_score,
            Decimal('9.25'),
        )

    def test_shortcode_parser_xss_and_permission_isolation(self):
        priv_res = Resource.objects.create(
            title='Tài liệu mật GV', owner=self.teacher_profile, handler_code='embed_url', share_scope='private',
        )
        raw = f'Xem [[problem:{self.pub_problem.code}]] và [[problem:{self.priv_problem.code}]] và [[res:{priv_res.id}]] <script>alert(1)</script>'

        # Student sees public problem card, does NOT see private problem / private resource, and script is stripped
        out_student = str(render_lms_shortcodes(raw, self.student_user, classroom=self.classroom))
        self.assertIn('P2_PUB', out_student)
        self.assertNotIn('P2_PRIV', out_student)
        self.assertNotIn('Tài liệu mật GV', out_student)
        self.assertNotIn('<script>', out_student)

        # Teacher sees private resource card
        out_teacher = str(render_lms_shortcodes(raw, self.teacher_user, classroom=self.classroom))
        self.assertIn('Tài liệu mật GV', out_teacher)

    def test_html_ai_fullscreen_lockdown_anti_inspect_injection_and_rich_telemetry(self):
        html = b'<!doctype html><html><head><title>Sim</title></head><body><h1>Bai tap</h1></body></html>'
        res = Resource.objects.create(title='HTML Fullscreen Lockdown', owner=self.teacher_profile, handler_code='html_ai')
        get_handler('html_ai').on_save(
            res,
            {
                'package_file': SimpleUploadedFile('index.html', html, content_type='text/html'),
                'require_fullscreen': True,
                'lockdown_anti_inspect': True,
                'max_tab_switches': 2,
                'suggested_minutes': 20,
            },
            user=self.teacher_user,
        )
        item = CourseItem.objects.create(
            module=self.module, resource=res, pinned_version=res.current_version, max_score=Decimal('10.00'),
        )

        # Student player renders deferred data-src + Fullscreen Gate & Exit Warning overlays
        s_client = Client()
        s_client.force_login(self.student_user)
        r_play = s_client.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_play.status_code, 200)
        self.assertContains(r_play, 'lms-fs-gate-overlay')
        self.assertContains(r_play, 'lms-fs-warning-overlay')
        self.assertContains(r_play, 'data-src=')
        self.assertContains(r_play, 'lockdownAntiInspect: true')

        # Served HTML for student includes injected anti-inspect guard & no-store Cache-Control
        asset_url = reverse('lms:secure_html_ai_asset', args=[item.id, 'index.html'])
        r_asset = s_client.get(asset_url)
        self.assertEqual(r_asset.status_code, 200)
        self.assertIn('no-store', r_asset['Cache-Control'])
        self.assertIn(b'CSOJ_LMS_VIOLATION', r_asset.content)
        self.assertIn(b'contextmenu', r_asset.content)

        # Submit rich telemetry payload (items, hints_used, time_spent_sec)
        att = Attempt.objects.get(course_item=item, profile=self.student_profile)
        Attempt.objects.filter(pk=att.pk).update(started_at=timezone.now() - timedelta(seconds=60))
        r_sub = s_client.post(
            reverse('lms:api_attempt_submit', args=[att.id]),
            data=json.dumps({
                'attemptToken': att.attempt_token,
                'score': 8,
                'maxScore': 10,
                'answers': {'q1': 'A', 'q2': 'B'},
                'detail': {
                    'summary': 'Đúng 4/5 câu',
                    'hints_used': 1,
                    'items': [
                        {'id': 'q1', 'label': 'Câu 1', 'student_answer': 'A', 'correct_answer': 'A', 'is_correct': True, 'score': 2, 'max_score': 2},
                        {'id': 'q2', 'label': 'Câu 2', 'student_answer': 'B', 'correct_answer': 'C', 'is_correct': False, 'score': 0, 'max_score': 2},
                    ],
                },
            }),
            content_type='application/json',
        )
        self.assertEqual(r_sub.status_code, 200)
        att.refresh_from_db()
        self.assertEqual(att.result_detail['correct_count'], 1)
        self.assertEqual(att.result_detail['total_questions'], 2)
        self.assertEqual(att.result_detail['accuracy_pct'], 50.0)
        self.assertEqual(att.result_detail['hints_used'], 1)

        # Teacher views rich analytics table & AI Prompt box on library_create
        t_client = Client()
        t_client.force_login(self.teacher_user)
        r_tplay = t_client.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_tplay.status_code, 200)
        self.assertContains(r_tplay, 'Đúng 4/5 câu')
        self.assertContains(r_tplay, 'Câu 1')
        r_form = t_client.get(reverse('lms:library_create_handler', args=['html_ai']))
        self.assertEqual(r_form.status_code, 200)
        self.assertContains(r_form, 'Sao chép Prompt cho AI')

    def test_zip_image_extraction_html_css_js_link_rewriting_and_form_order(self):
        """ZIP images are saved on server with 128-bit capability URLs, rewritten in HTML/CSS/JS, and form is coarse-to-fine."""
        buf = io.BytesIO()
        html_src = (
            '<!doctype html><html><head>'
            '<link rel="stylesheet" href="styles/main.css">'
            '<style>.hero{background:url("./images/bg.jpg");}</style>'
            '</head><body>'
            '<img src="images/diagram.png" alt="d">'
            '<img src="https://example.com/keep-external.png">'
            '<script>const ICON = "images/icon.svg";</script>'
            '</body></html>'
        )
        css_src = '.box { background-image: url("../images/diagram.png"); }'
        png_bytes = b'\x89PNG\r\n\x1a\nFAKEPNGDATA'
        jpg_bytes = b'\xff\xd8\xffFAKEJPGDATA'
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>'

        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('index.html', html_src)
            zf.writestr('styles/main.css', css_src)
            zf.writestr('images/diagram.png', png_bytes)
            zf.writestr('images/bg.jpg', jpg_bytes)
            zf.writestr('images/icon.svg', svg_bytes)

        res = Resource.objects.create(title='ZIP có ảnh', owner=self.teacher_profile, handler_code='html_ai')
        ver = get_handler('html_ai').on_save(
            res,
            {'package_file': SimpleUploadedFile('lesson_with_imgs.zip', buf.getvalue(), content_type='application/zip')},
            user=self.teacher_user,
        )
        imgs = ver.payload.get('images') or []
        self.assertEqual(len(imgs), 3)
        url_map = {img['filename']: img['url'] for img in imgs}
        self.assertIn('diagram.png', url_map)
        self.assertIn('bg.jpg', url_map)
        self.assertIn('icon.svg', url_map)

        # Verify rewritten HTML & CSS on disk contain new server URLs & preserve external URLs
        from lms.services.storage import safe_resolve_private_path
        with open(safe_resolve_private_path(f'{ver.file_path}/index.html'), 'r', encoding='utf-8') as f:
            rewritten_html = f.read()
        self.assertIn(url_map['diagram.png'], rewritten_html)
        self.assertIn(url_map['bg.jpg'], rewritten_html)
        self.assertIn(url_map['icon.svg'], rewritten_html)
        self.assertIn('https://example.com/keep-external.png', rewritten_html)

        with open(safe_resolve_private_path(f'{ver.file_path}/styles/main.css'), 'r', encoding='utf-8') as f:
            rewritten_css = f.read()
        self.assertIn(url_map['diagram.png'], rewritten_css)

        # Verify image endpoint serves real bytes (works even without cookie for sandboxed opaque-origin iframe) & neutralizes SVG
        anon_client = Client()
        r_png = anon_client.get(url_map['diagram.png'])
        self.assertEqual(r_png.status_code, 200)
        self.assertEqual(b''.join(r_png.streaming_content), png_bytes)
        self.assertIn('sandbox;', r_png['Content-Security-Policy'])

        # Wrong token returns 404
        bad_url = reverse('lms:secure_html_ai_media', args=[res.id, '0' * 32, 'diagram.png'])
        self.assertEqual(anon_client.get(bad_url).status_code, 404)

        # Verify coarse-to-fine form ordering & PC+Mobile prompt text on /lms/library/create/html_ai/
        t_client = Client()
        t_client.force_login(self.teacher_user)
        r_form = t_client.get(reverse('lms:library_create_handler', args=['html_ai']))
        self.assertEqual(r_form.status_code, 200)
        body = r_form.content.decode('utf-8')
        pos_step1 = body.find('Bước 1:')
        pos_step2 = body.find('Bước 2:')
        pos_step3 = body.find('Bước 3:')
        pos_step4 = body.find('Bước 4:')
        self.assertTrue(0 < pos_step1 < pos_step2 < pos_step3 < pos_step4)
        self.assertIn('PC + Điện thoại', body)
        self.assertIn('44×44px', body)
        self.assertIn('Pointer Events', body)

    def test_zip_deep_security_bomb_magic_bytes_svg_xss_and_student_malware_blocked(self):
        """Blocks zip bombs, fake/polyglot PNG/EXE, encrypted/deep zips, sanitizes SVG XSS, and inspects student zips."""
        from lms.services.storage import (
            ASSIGNMENT_ALLOWED_EXTS,
            MAX_ASSIGNMENT_UPLOAD_BYTES,
            safe_resolve_private_path,
            save_html_ai_upload,
            save_uploaded_private_file,
        )

        # 1. Fake PNG containing HTML/JS or Windows PE executable -> REJECTED
        for bad_bytes, fname in [
            (b'<html><script>alert(1)</script></html>', 'fake.png'),
            (b'MZ\x90\x00FAKE_WINDOWS_EXE', 'evil.jpg'),
            (b'\x7fELF\x02\x01\x01FAKE_LINUX_BIN', 'bin.gif'),
            (b'<?php system($_GET["c"]); ?>', 'shell.txt'),
        ]:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr('index.html', '<html><body>hi</body></html>')
                zf.writestr(fname, bad_bytes)
            with self.assertRaises(ValidationError):
                save_html_ai_upload(SimpleUploadedFile('bad_magic.zip', buf.getvalue()), resource_id=901)

        # 2. Malicious SVG XSS -> automatically sanitized (script, foreignObject, onload, javascript: stripped!)
        buf_svg = io.BytesIO()
        evil_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
            '<script>fetch("https://evil.test")</script>'
            '<foreignObject><body>XSS</body></foreignObject>'
            '<a href="javascript:alert(2)"><circle r="10"/></a>'
            '</svg>'
        )
        with zipfile.ZipFile(buf_svg, 'w') as zf:
            zf.writestr('index.html', '<html><body><img src="pic.svg"></body></html>')
            zf.writestr('pic.svg', evil_svg)
        saved_svg = save_html_ai_upload(SimpleUploadedFile('svg_xss.zip', buf_svg.getvalue()), resource_id=902)
        img_info = saved_svg['images'][0]
        with open(safe_resolve_private_path(img_info['rel_path']), 'r', encoding='utf-8') as f:
            clean_svg = f.read()
        self.assertNotIn('<script', clean_svg.lower())
        self.assertNotIn('foreignobject', clean_svg.lower())
        self.assertNotIn('onload=', clean_svg.lower())
        self.assertNotIn('javascript:', clean_svg.lower())
        self.assertIn('<circle', clean_svg)

        # 3. High-compression-ratio Zip Bomb (6 MB zeros compressed to ~6 KB -> >100x ratio) -> REJECTED
        buf_bomb = io.BytesIO()
        with zipfile.ZipFile(buf_bomb, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('index.html', '<html></html>')
            zf.writestr('bomb.txt', b'0' * (6 * 1024 * 1024))
        with self.assertRaises(ValidationError):
            save_html_ai_upload(SimpleUploadedFile('bomb.zip', buf_bomb.getvalue()), resource_id=903)

        # 4. Deep nesting (> 8 folder levels) -> REJECTED
        buf_deep = io.BytesIO()
        with zipfile.ZipFile(buf_deep, 'w') as zf:
            zf.writestr('a/b/c/d/e/f/g/h/i/index.html', '<html></html>')
        with self.assertRaises(ValidationError):
            save_html_ai_upload(SimpleUploadedFile('deep.zip', buf_deep.getvalue()), resource_id=904)

        # 5. Student assignment .zip containing .exe, nested .zip, zip-slip, or MZ binary disguised as .txt -> REJECTED
        for member_name, member_bytes in [
            ('virus.exe', b'MZ\x90\x00'),
            ('nested.zip', b'PK\x03\x04'),
            ('../escape.txt', b'hack'),
            ('fake_code.txt', b'MZ\x90\x00hidden_pe'),
        ]:
            buf_stu = io.BytesIO()
            with zipfile.ZipFile(buf_stu, 'w') as zf:
                zf.writestr(member_name, member_bytes)
            with self.assertRaises(ValidationError):
                save_uploaded_private_file(
                    SimpleUploadedFile('hw.zip', buf_stu.getvalue()),
                    subdir='assignments/test_sec',
                    allowed_exts=ASSIGNMENT_ALLOWED_EXTS,
                    max_bytes=MAX_ASSIGNMENT_UPLOAD_BYTES,
                )

        # Clean student .zip with Python source -> ACCEPTED
        buf_ok = io.BytesIO()
        with zipfile.ZipFile(buf_ok, 'w') as zf:
            zf.writestr('src/main.py', b'print("Hello LMS")')
        rel_ok, _ = save_uploaded_private_file(
            SimpleUploadedFile('clean_hw.zip', buf_ok.getvalue()),
            subdir='assignments/test_sec',
            allowed_exts=ASSIGNMENT_ALLOWED_EXTS,
            max_bytes=MAX_ASSIGNMENT_UPLOAD_BYTES,
        )
        self.assertTrue(rel_ok.endswith('clean_hw.zip'))
