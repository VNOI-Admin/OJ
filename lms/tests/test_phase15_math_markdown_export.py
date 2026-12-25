"""Phase 15 Comprehensive Tests: Multi-Syntax LaTeX + Markdown Rendering, Security Hardening,
Cross-Platform Word (OMML) / PDF / Excel / CSV Export & Import, and LMS Viewer Consistency.
"""

from decimal import Decimal
import io
import time
import zipfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
import openpyxl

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
    QuizSubmission,
    Resource,
    Rubric,
    RubricCriterion,
    Subject,
)
from lms.services.ai_question_import import parse_docx_questions
from lms.services.data_exchange.exporters import (
    export_tabular_csv,
    export_tabular_pdf,
    export_tabular_xlsx,
)
from lms.services.markdown_render import (
    extract_math_segments,
    render_lms_markdown,
    render_lms_markdown_excerpt,
    sanitize_latex_expr,
    truncate_markdown_preserving_math,
)
from lms.services.math_export import (
    _extract_docx_omml_fallback,
    inject_html_ai_local_mathjax,
    is_libreoffice_available,
    is_pandoc_available,
    latex_expr_to_unicode,
    latex_to_readable_unicode,
    markdown_to_reportlab_markup,
    normalize_math_for_pandoc,
    pandoc_markdown_to_docx_bytes,
    sanitize_spreadsheet_cell,
)
from lms.services.paper_exam import (
    export_paper_exam_docx,
    export_paper_exam_pdf,
    generate_shuffled_exam_variants,
)


class LmsMathMarkdownExportTestCase(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user('gv_math', 'gvm@csoj.test', 'pass1234', is_staff=True)
        self.teacher_profile = Profile.objects.create(user=self.teacher)
        self.student = User.objects.create_user('hs_math', 'hsm@csoj.test', 'pass1234')
        self.student_profile = Profile.objects.create(user=self.student)

        self.subject = Subject.objects.create(code='TOAN15', name='Toán học')
        self.course = Course.objects.create(
            title='Toán 12 Ôn thi',
            owner=self.teacher_profile,
            subject=self.subject,
        )
        self.classroom = Classroom.objects.create(
            code='TOAN12A',
            name='Lớp 12A Toán',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.teacher_profile, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.student_profile, role='student', status='active')
        self.module = Module.objects.create(course=self.course, title='Chương 1: Hàm số & Tích phân', order=1)

    # =========================================================================
    # 1. ALL 6 MATH SYNTAXES + DELIMITER EDGE CASES
    # =========================================================================

    def test_all_six_math_syntaxes_render_and_preserve_underscores_and_backslashes(self):
        raw = (
            '1) Inline dollar: $x_1 + x_2 = -\\frac{b}{a}$ và $a < b$.\n\n'
            '2) Display double dollar:\n$$\\int_0^1 \\frac{x^2}{x+1}\\,dx$$\n\n'
            '3) MathJax paren: \\(O(N \\log N)\\) và bracket:\n\\[\\sum_{i=1}^n a_i\\]\n\n'
            '4) VNOJ standard tilde: Cho ~1 \\le N \\le 10^5~ và dãy ~a_1, a_2, \\dots, a_N~.\n\n'
            '5) Standalone LaTeX environment:\n'
            '\\begin{cases}\nx_1 + y_1 = 3 \\\\\n2x_1 - y_1 = 0\n\\end{cases}\n'
        )
        out = str(render_lms_markdown(raw))

        # 1. Dollar inline preserved & escaped `<`
        self.assertIn('<span class="lms-math lms-math-inline">$x_1 + x_2 = -\\frac{b}{a}$</span>', out)
        self.assertIn('<span class="lms-math lms-math-inline">$a &lt; b$</span>', out)
        # 2. Double dollar display wrapped in responsive scroll div
        self.assertIn('<div class="lms-math lms-math-display">$$\\int_0^1 \\frac{x^2}{x+1}\\,dx$$</div>', out)
        # 3. MathJax \(...\) & \[...\]
        self.assertIn('<span class="lms-math lms-math-inline">\\(O(N \\log N)\\)</span>', out)
        self.assertIn('<div class="lms-math lms-math-display">\\[\\sum_{i=1}^n a_i\\]</div>', out)
        # 4. VNOJ ~...~ converted to universal \(...\) and underscores NOT mangled into <em>
        self.assertIn('<span class="lms-math lms-math-inline">\\(1 \\le N \\le 10^5\\)</span>', out)
        self.assertIn('<span class="lms-math lms-math-inline">\\(a_1, a_2, \\dots, a_N\\)</span>', out)
        self.assertNotIn('<em>', out)
        # 5. Standalone \begin{cases}...\end{cases} protected as display math
        self.assertIn('<div class="lms-math lms-math-display">\\[\\begin{cases}', out)
        self.assertIn('\\end{cases}\\]</div>', out)

    def test_edge_cases_strikethrough_currency_vietnamese_tilde_and_code_blocks(self):
        raw = (
            'Gạch ngang ~~phương án sai~~ nhưng công thức ~x_i > 0~ vẫn chạy.\n\n'
            'Giá vé là $5 và $10, hoặc giảm còn \\$100 và \\~50 người.\n\n'
            'Khoảng ~10 phút, ~20 học sinh tham dự.\n\n'
            'Inline code `$HOME + $USER` và `~root/file` không bị đụng.\n\n'
            '```python\n'
            'cost = "$100 + $200"\n'
            'tilde = "~x_1 + x_2~"\n'
            '```\n'
        )
        out = str(render_lms_markdown(raw))

        # GFM strikethrough wins over VNOJ tilde (`markdown2` renders `<s>...</s>`)
        self.assertTrue('<s>phương án sai</s>' in out or '<del>phương án sai</del>' in out)
        # VNOJ math works alongside strikethrough
        self.assertIn('<span class="lms-math lms-math-inline">\\(x_i &gt; 0\\)</span>', out)
        # Currency `$5 và $10` MUST NOT become math (closing $ followed by digit `1`!)
        self.assertNotIn('lms-math-inline">$5', out)
        # Escaped `\$` and `\~` wrapped in `.no-mathjax`
        self.assertIn('<span class="no-mathjax">$</span>100', out)
        self.assertIn('<span class="no-mathjax">~</span>50', out)
        # Vietnamese prose `~10 phút, ~20 học sinh` (space before closing ~) MUST NOT become math
        self.assertNotIn('\\(10 phút', out)
        # Code spans & code blocks untouched
        self.assertIn('<code>$HOME + $USER</code>', out)
        self.assertIn('<code>~root/file</code>', out)
        self.assertNotIn('lms-math-inline">$100', out)
        self.assertNotIn('\\(x_1 + x_2\\)', out)

    def test_excerpt_truncation_never_slices_mid_formula(self):
        text = 'Tìm tất cả giá trị thực của tham số m để phương trình $\\frac{x^2 + 2mx + 1}{x - 1} = 0$ có hai nghiệm phân biệt.'
        # Cut length lands squarely in the middle of the LaTeX formula
        snip = truncate_markdown_preserving_math(text, max_chars=70)
        # Must NOT contain an unclosed single `$`
        self.assertEqual(snip.count('$') % 2, 0)
        rendered = str(render_lms_markdown_excerpt(text, max_chars=70))
        self.assertNotIn('$\\frac{x^2', rendered)

        # Short text where formula fits completely -> keeps formula intact
        snip_full = truncate_markdown_preserving_math(text, max_chars=120)
        self.assertIn('$\\frac{x^2 + 2mx + 1}{x - 1} = 0$', snip_full)

    # =========================================================================
    # 2. SECURITY HARDENING (XSS, LATEX MACRO BOMB, FILE READ, ReDoS, CSV INJ)
    # =========================================================================

    def test_security_blocks_html_xss_latex_javascript_href_macro_bomb_and_file_read(self):
        malicious = (
            '<script>alert(1)</script>\n\n'
            '<img src="x" onerror="alert(2)">\n\n'
            'Link xấu: $\\href{javascript:alert(1)}{Bấm đi}$ '
            'Data URL: $\\url{data:text/html,<script>alert(3)</script>}$ '
            'Link sạch: $\\href{https://csoj.edu.vn}{CSOJ}$ '
            'Macro bomb: $\\def\\a{\\a\\a}\\newcommand{\\b}{\\b\\b}\\a$ '
            'File read: $$\\input{/etc/passwd} \\write18{id} \\includegraphics{/etc/hosts}$$ '
            'CSS/DOM abuse: $\\style{color:red}{x} \\cssId{pwn}{y} \\require{evil}$'
        )
        out = str(render_lms_markdown(malicious))

        self.assertNotIn('<script>', out)
        self.assertNotIn('onerror=', out)
        self.assertNotIn('javascript:', out.lower())
        self.assertNotIn('data:text/html', out.lower())
        self.assertNotIn('\\def', out)
        self.assertNotIn('\\newcommand', out)
        self.assertNotIn('\\input', out)
        self.assertNotIn('\\write18', out)
        self.assertNotIn('\\includegraphics', out)
        self.assertNotIn('\\style', out)
        self.assertNotIn('\\cssId', out)
        self.assertNotIn('\\require', out)
        # Safe https href is preserved
        self.assertIn('\\href{https://csoj.edu.vn}{CSOJ}', out)

        # Direct sanitize_latex_expr cap check
        huge = 'x+' * 5000
        self.assertLessEqual(len(sanitize_latex_expr(huge)), 4000)

    def test_linear_parser_immune_to_redos_on_pathological_input(self):
        # 30,000 unclosed `$` and `~` characters — backtracking regexes stall here
        pathological = ('$a ' * 5000) + ('~b ' * 5000)
        t0 = time.monotonic()
        segs = extract_math_segments(pathological)
        elapsed = time.monotonic() - t0
        self.assertTrue(segs)
        self.assertLess(elapsed, 0.5, f'Parser took too long ({elapsed:.3f}s) — possible ReDoS')

    def test_spreadsheet_formula_injection_protection_preserves_real_numbers(self):
        self.assertEqual(sanitize_spreadsheet_cell('=CMD|\' /C calc\'!A0'), "'=CMD|' /C calc'!A0")
        self.assertEqual(sanitize_spreadsheet_cell('+1+1'), "'+1+1")
        self.assertEqual(sanitize_spreadsheet_cell('-2+3'), "'-2+3")
        self.assertEqual(sanitize_spreadsheet_cell('@SUM(A1:A5)'), "'@SUM(A1:A5)")
        self.assertEqual(sanitize_spreadsheet_cell('\t=1+1'), "'\t=1+1")
        # Valid numbers stay intact!
        self.assertEqual(sanitize_spreadsheet_cell('-5'), '-5')
        self.assertEqual(sanitize_spreadsheet_cell('-3.14'), '-3.14')
        self.assertEqual(sanitize_spreadsheet_cell(42), 42)
        self.assertEqual(sanitize_spreadsheet_cell(-7.5), -7.5)

        # Verify actual Excel & CSV exporters sanitize cells
        csv_bytes = export_tabular_csv(['Câu', 'Nội dung'], [['1', '=HYPERLINK("http://evil","x")'], ['2', '-5']])
        csv_text = csv_bytes.decode('utf-8-sig')
        self.assertIn("'=HYPERLINK", csv_text)
        self.assertIn(',-5', csv_text)

        xlsx_bytes = export_tabular_xlsx('Test', ['Câu', 'Nội dung'], [['1', '=1+1'], ['2', '-3.5']])
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb.active
        self.assertEqual(ws['B5'].value, "'=1+1")
        self.assertEqual(ws['B6'].value, '-3.5')

    # =========================================================================
    # 3. CROSS-PLATFORM MATH CONVERSION (PANDOC, UNICODE, REPORTLAB, HTML AI)
    # =========================================================================

    def test_normalize_math_for_pandoc_and_unicode_and_reportlab_converters(self):
        mixed = (
            '**Tính** ~1 \\le n \\le 10^5~ và $\\frac{x^2 + 1}{\\sqrt{x}}$ '
            'cùng \\(\\alpha + \\beta \\neq \\pi\\) và \\[\\sum_{i=1}^n i\\]'
        )
        p_md = normalize_math_for_pandoc(mixed)
        self.assertIn('$1 \\le n \\le 10^5$', p_md)
        self.assertIn('$\\frac{x^2 + 1}{\\sqrt{x}}$', p_md)
        self.assertIn('$\\alpha + \\beta \\neq \\pi$', p_md)
        self.assertIn('$$\n\\sum_{i=1}^n i\n$$', p_md)

        uni = latex_to_readable_unicode(mixed)
        self.assertIn('1 ≤ n ≤ 10⁵', uni)
        self.assertIn('α + β ≠ π', uni)
        self.assertIn('√x', uni)
        self.assertIn('∑', uni)
        self.assertNotIn('\\le', uni)
        self.assertNotIn('\\frac', uni)

        # Direct latex_expr_to_unicode edge cases (including \int vs \in prefix safety!)
        self.assertEqual(latex_expr_to_unicode(r'x_1^2 + x_2^2 \ge 0'), 'x₁² + x₂² ≥ 0')
        self.assertIn('∫', latex_expr_to_unicode(r'\int_0^1 x^2 \, dx'))
        self.assertNotIn('∈t', latex_expr_to_unicode(r'\int_0^1 x^2 \, dx'))
        self.assertIn('³√(x+1)', latex_expr_to_unicode(r'\sqrt[3]{x+1}'))

        # ReportLab XML markup safely escapes `<`, `>`, `&` while keeping bold/italic/unicode math
        rl_xml = markdown_to_reportlab_markup('**Định lý:** Nếu $x < 5$ & ~y \\ge 2~ thì `x + y`.')
        self.assertIn('<b>Định lý:</b>', rl_xml)
        self.assertIn('<i>x &lt; 5</i>', rl_xml)
        self.assertIn('&amp;', rl_xml)
        self.assertIn('<i>y ≥ 2</i>', rl_xml)
        self.assertIn('<font name="Courier">x + y</font>', rl_xml)

    def test_html_ai_local_mathjax_rewrites_external_cdn_and_avoids_js_false_positives(self):
        # Case A: External MathJax CDN (blocked by CSP / LAN offline) -> replaced with CSOJ local MathJax
        cdn_html = (
            '<!DOCTYPE html><html><head>'
            '<script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-chtml.js"></script>'
            '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16/dist/katex.min.css">'
            '</head><body><p>Tính $x^2 + 1$</p></body></html>'
        )
        out_a = inject_html_ai_local_mathjax(cdn_html, origin='https://csoj.edu.vn')
        self.assertNotIn('cdn.jsdelivr.net', out_a)
        self.assertIn('https://csoj.edu.vn/static/lms/js/lms_mathjax_config.js', out_a)
        self.assertIn('https://csoj.edu.vn/static/vnoj/mathjax/3.2.0/es5/tex-chtml.min.js', out_a)

        # Case B: Plain HTML AI with VNOJ/LaTeX math and no script -> auto-injects local MathJax
        plain_math = '<html><head><title>Quiz</title></head><body><div>Giải ~x^2 - 4 = 0~</div></body></html>'
        out_b = inject_html_ai_local_mathjax(plain_math, origin='https://csoj.edu.vn')
        self.assertIn('/static/lms/js/lms_mathjax_config.js', out_b)
        self.assertIn('/static/vnoj/mathjax/3.2.0/es5/tex-chtml.min.js', out_b)

        # Case C: HTML without math (only JS template string `${x}`) -> untouched!
        js_only = '<html><head></head><body><div id="app">Xin chào</div><script>const s = `${a} + ${b}`;</script></body></html>'
        out_c = inject_html_ai_local_mathjax(js_only, origin='https://csoj.edu.vn')
        self.assertNotIn('mathjax', out_c.lower())

    # =========================================================================
    # 4. PAPER EXAM EXPORT (WORD OMML + FALLBACK, VECTOR PDF + REPORTLAB) & DOCX OMML IMPORT
    # =========================================================================

    def _create_math_quiz(self):
        quiz = Quiz.objects.create(
            title='Đề kiểm tra Toán & Tin CT 2018',
            owner=self.teacher_profile,
            subject=self.subject,
            grade_level=12,
        )
        q1 = Question.objects.create(
            owner=self.teacher_profile,
            subject=self.subject,
            question_type='mcq',
            cognitive_level='TH',
            stem='**Tìm** giá trị của tích phân $$\\int_0^1 x^2\\,dx$$ với điều kiện ~1 \\le N \\le 10^5~.',
            payload={
                'choices': [
                    {'key': 'A', 'text': '$\\frac{1}{3}$'},
                    {'key': 'B', 'text': '~\\frac{1}{2}~'},
                    {'key': 'C', 'text': '\\(1\\)'},
                    {'key': 'D', 'text': '$2$'},
                ],
                'correct': 'A',
            },
            default_points=Decimal('0.25'),
        )
        q2 = Question.objects.create(
            owner=self.teacher_profile,
            subject=self.subject,
            question_type='true_false',
            cognitive_level='VD',
            stem='Xét hệ phương trình:\n\\begin{cases} x + y = 3 \\\\ x - y = 1 \\end{cases}\nvà payload độc $\\input{/etc/passwd}$:',
            payload={
                'statements': [
                    {'key': 'a', 'text': 'Nghiệm là $x = 2, y = 1$', 'is_true': True},
                    {'key': 'b', 'text': '~x^2 + y^2 = 5~', 'is_true': True},
                    {'key': 'c', 'text': '$x < y$', 'is_true': False},
                    {'key': 'd', 'text': '~~Sai~~ $x + 2y = 10$', 'is_true': False},
                ],
            },
            default_points=Decimal('1.00'),
        )
        q3 = Question.objects.create(
            owner=self.teacher_profile,
            subject=self.subject,
            question_type='essay',
            cognitive_level='VD',
            stem='Chứng minh bất đẳng thức $a^2 + b^2 \\ge 2ab$ với mọi $a, b \\in \\mathbb{R}$.',
            payload={'grading_guide': 'Biến đổi tương đương $(a - b)^2 \\ge 0$.'},
            default_points=Decimal('2.00'),
        )
        QuizQuestion.objects.create(quiz=quiz, question=q1, order=1, points=Decimal('0.25'))
        QuizQuestion.objects.create(quiz=quiz, question=q2, order=2, points=Decimal('1.00'))
        QuizQuestion.objects.create(quiz=quiz, question=q3, order=3, points=Decimal('2.00'))
        return quiz, q1, q2, q3

    def test_paper_exam_word_omml_and_fallback_and_pdf_pipelines(self):
        quiz, _q1, _q2, _q3 = self._create_math_quiz()
        variants = generate_shuffled_exam_variants(quiz, num_variants=2, start_code=101)
        self.assertEqual(len(variants), 2)

        # 1. Primary Word (.docx) with Pandoc OMML native equations
        docx_bytes = export_paper_exam_docx(quiz, variants, use_pandoc=True)
        self.assertTrue(docx_bytes.startswith(b'PK'))
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            doc_xml = zf.read('word/document.xml').decode('utf-8')
        if is_pandoc_available():
            self.assertIn('m:oMath', doc_xml, 'Word export must produce native ISO OMML equations!')
            self.assertIn('m:oMathPara', doc_xml, 'Display math must produce OMML paragraph equations!')
        # Security: \input{/etc/passwd} must NEVER leak /etc/passwd contents!
        self.assertNotIn('root:x:0:0', doc_xml)
        self.assertNotIn('\\input', doc_xml)
        self.assertIn('101', doc_xml)
        self.assertIn('102', doc_xml)

        # 2. Fallback Word (.docx) without Pandoc (Unicode math + formatted runs)
        docx_fb = export_paper_exam_docx(quiz, variants, use_pandoc=False)
        self.assertTrue(docx_fb.startswith(b'PK'))
        with zipfile.ZipFile(io.BytesIO(docx_fb)) as zf:
            fb_xml = zf.read('word/document.xml').decode('utf-8')
        self.assertIn('≤', fb_xml)
        self.assertIn('≥', fb_xml)
        self.assertIn('ℝ', fb_xml)
        self.assertNotIn('~1 \\le N', fb_xml)

        # 3. Primary Publication PDF (OMML DOCX -> LibreOffice headless)
        if is_pandoc_available() and is_libreoffice_available():
            pdf_lo = export_paper_exam_pdf(quiz, variants, use_office_pipeline=True)
            self.assertTrue(pdf_lo.startswith(b'%PDF-'))
            self.assertGreater(len(pdf_lo), 8000)

        # 4. Fallback ReportLab PDF (Unicode math + safe XML markup)
        pdf_rl = export_paper_exam_pdf(quiz, variants, use_office_pipeline=False)
        self.assertTrue(pdf_rl.startswith(b'%PDF-'))
        self.assertGreater(len(pdf_rl), 2000)

        # 5. Tabular PDF export with mixed math + `<>&` characters does not crash
        tab_pdf = export_tabular_pdf(
            'Ngân hàng câu hỏi Toán',
            ['ID', 'Nội dung'],
            [['1', 'Tìm $x < 5$ với ~n \\le 10^5~ và **điều kiện** $a^2 + b^2$']],
        )
        self.assertTrue(tab_pdf.startswith(b'%PDF-'))

    def test_docx_import_preserves_native_word_omml_equations_roundtrip(self):
        if not is_pandoc_available():
            self.skipTest('Pandoc not installed')

        # Build a realistic Word .docx containing native <m:oMath> equations (fraction, superscript, sqrt)
        src_md = (
            'Câu 1: Tính giá trị của $\\frac{x^2 + 1}{2}$ khi $x = \\sqrt{3}$.\n\n'
            'A. $2$\n\n'
            'B. $3$\n\n'
            'C. $4$\n\n'
            'D. $5$\n\n'
            'Đáp án: A\n\n'
            'Lời giải: Thay $x^2 = 3$ ta được $\\frac{3+1}{2} = 2$.\n'
        )
        docx_bytes = pandoc_markdown_to_docx_bytes(src_md)
        self.assertIsNotNone(docx_bytes)
        with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
            self.assertIn('m:oMath', zf.read('word/document.xml').decode('utf-8'))

        # 1. Primary Pandoc-based importer recovers LaTeX formulas cleanly
        res = parse_docx_questions(SimpleUploadedFile('de_toan.docx', docx_bytes))
        self.assertEqual(res['errors'], [])
        self.assertEqual(len(res['valid']), 1)
        q_item = res['valid'][0]
        self.assertIn('\\frac', q_item['stem'])
        self.assertIn('\\sqrt', q_item['stem'])
        self.assertEqual(q_item['payload']['correct'], 'A')
        self.assertIn('\\frac', q_item['explanation'])

        # 2. Lxml OMML fallback extractor also recovers <m:oMath> instead of losing equations!
        fb_lines = _extract_docx_omml_fallback(docx_bytes)
        joined = '\n'.join(fb_lines)
        self.assertIn('\\frac', joined)
        self.assertIn('\\sqrt', joined)

    # =========================================================================
    # 5. END-TO-END LMS VIEWERS & TEMPLATES (QUIZ, BANK, MANUAL GRADE, OPEN QR, RUBRIC)
    # =========================================================================

    def test_all_lms_viewers_load_unified_mathjax_and_render_mixed_vnoj_and_dollar_math(self):
        quiz, _q1, _q2, q3 = self._create_math_quiz()

        res_quiz = Resource.objects.create(
            title='Đề Toán 12 hỗn hợp LaTeX & VNOJ',
            owner=self.teacher_profile,
            subject=self.subject,
            handler_code='quiz',
            config={'quiz_id': quiz.id},
        )
        res_quiz.create_new_version(payload={'quiz_id': quiz.id}, created_by=self.teacher_profile)
        item = CourseItem.objects.create(
            module=self.module,
            resource=res_quiz,
            pinned_version=res_quiz.current_version,
            title_override='Bài kiểm tra Toán 12',
            order=1,
            max_score=Decimal('10.00'),
        )

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu = Client()
        c_stu.force_login(self.student)

        # A. Student taking Quiz sees unified lms_mathjax_config.js + rendered .lms-math for BOTH $ and VNOJ ~
        r_play = c_stu.get(reverse('lms:course_item_play', args=[item.id]) + '?start=1')
        self.assertEqual(r_play.status_code, 200)
        html_play = r_play.content.decode('utf-8')
        self.assertIn('lms_mathjax_config.js', html_play)
        self.assertIn('lms-math-inline', html_play)
        self.assertIn('lms-math-display', html_play)
        self.assertIn('\\(1 \\le N \\le 10^5\\)', html_play)
        self.assertIn('\\begin{cases}', html_play)

        # B. Question Bank & Quiz Builder render formulas safely via lms_md_excerpt
        r_qb = c_gv.get(reverse('lms:question_bank_list'))
        self.assertEqual(r_qb.status_code, 200)
        self.assertIn('lms-math', r_qb.content.decode('utf-8'))

        r_bld = c_gv.get(reverse('lms:quiz_builder', args=[quiz.id]))
        self.assertEqual(r_bld.status_code, 200)
        self.assertIn('lms-math', r_bld.content.decode('utf-8'))

        # C. Manual Grading view renders essay stem, grading guide & student LaTeX answer via lms_md
        att = Attempt.objects.filter(course_item=item, profile=self.student_profile).first()
        self.assertIsNotNone(att)
        att.answers = {str(q3.id): 'Ta có $(a - b)^2 \\ge 0 \\Leftrightarrow a^2 + b^2 \\ge 2ab$.'}
        att.status = 'submitted'
        att.save()
        QuizSubmission.objects.create(
            attempt=att,
            quiz=quiz,
            max_score=Decimal('3.25'),
            needs_manual_grading=True,
        )
        r_mg = c_gv.get(reverse('lms:quiz_manual_grade', args=[item.id]))
        self.assertEqual(r_mg.status_code, 200)
        html_mg = r_mg.content.decode('utf-8')
        self.assertIn('lms_mathjax_config.js', html_mg)
        self.assertIn('lms-math-inline', html_mg)
        self.assertIn('(a - b)^2 \\ge 0', html_mg)

        # D. Rubric Detail renders Markdown + LaTeX descriptions
        rubric = Rubric.objects.create(
            title='Rubric Toán học',
            description='Chấm theo công thức $S = \\sum w_i c_i$',
            owner=self.teacher_profile,
            subject=self.subject,
        )
        RubricCriterion.objects.create(
            rubric=rubric,
            title='Biến đổi đại số',
            description='Đúng điều kiện ~x \\ge 0~',
            max_points=Decimal('5.00'),
        )
        r_rub = c_gv.get(reverse('lms:rubric_detail', args=[rubric.id]))
        self.assertEqual(r_rub.status_code, 200)
        html_rub = r_rub.content.decode('utf-8')
        self.assertIn('lms-math-inline', html_rub)
        self.assertIn('\\(x \\ge 0\\)', html_rub)

        # E. Open Access QR Quiz play page loads lms_mathjax_config.js & renders VNOJ/LaTeX math
        share = OpenAccessShare.objects.create(
            title='Đề Mở QR Toán',
            quiz=quiz,
            owner=self.teacher_profile,
            is_active=True,
        )
        c_guest = Client()
        r_ci = c_guest.post(
            reverse('lms:open_share_checkin', args=[share.access_code]),
            {'full_name': 'Nguyễn Văn Toán', 'class_name': '12A1'},
            follow=True,
        )
        self.assertEqual(r_ci.status_code, 200)
        html_open = r_ci.content.decode('utf-8')
        self.assertIn('lms_mathjax_config.js', html_open)
        self.assertIn('lms-math-inline', html_open)
        self.assertIn('\\(1 \\le N \\le 10^5\\)', html_open)

    # =========================================================================
    # 6. AI PROMPT COMPLIANCE WITH SITE MARKDOWN + LATEX + OFFLINE MATHJAX + SAFE DB SYNC
    # =========================================================================

    def test_all_ai_prompts_enforce_markdown_latex_security_and_safe_sync(self):
        from lms.models import AiPromptTemplate
        from lms.services.ai_prompts import (
            ensure_default_ai_prompts,
            get_prompt_template_body,
        )

        ensure_default_ai_prompts()

        # 1. HTML AI prompt enforces offline local MathJax (no external CDN), typesetPromise & blocked macros
        html_p = get_prompt_template_body('html_ai_resource')
        self.assertIn('MathJax.typesetPromise', html_p)
        self.assertIn('cdn.jsdelivr.net', html_p)
        self.assertIn('\\write18', html_p)
        self.assertIn('CSOJ_LMS_REVIEW', html_p)

        # 2. Interactive Lesson prompt enforces both offline HTML MathJax and Markdown/LaTeX rules
        il_p = get_prompt_template_body('interactive_lesson_create')
        self.assertIn('MathJax.typesetPromise', il_p)
        self.assertIn('~~gạch ngang~~', il_p)
        self.assertIn('\\write18', il_p)

        # 3. Question Bank JSON prompts enforce AMS LaTeX, VNOJ ~...~ -> $...$, JSON backslash escaping, Word OMML & no raw HTML
        for code in ('qbank_convert_json', 'qbank_generate_matrix'):
            qb_p = get_prompt_template_body(code)
            self.assertIn('Word Equation (OMML)', qb_p)
            self.assertIn('~x^2~', qb_p)
            self.assertIn('\\\\begin{cases}', qb_p)
            self.assertIn('KHÔNG', qb_p)
            self.assertIn('\\write18', qb_p)

        # 4. Data Exchange Master + English Speaking/Listening + Web Project enforce Markdown + currency escape + no raw HTML
        de_p = get_prompt_template_body('data_exchange_master')
        self.assertIn('LaTeX chuẩn AMS', de_p)
        self.assertIn('\\write18', de_p)

        spk_p = get_prompt_template_body('english_speaking_prompts')
        self.assertIn('Markdown chuẩn', spk_p)
        self.assertIn('15 dollars', spk_p)

        lst_p = get_prompt_template_body('english_listening_json')
        self.assertIn('15 dollars', lst_p)
        self.assertIn('~~gạch ngang~~', lst_p)

        wp_p = get_prompt_template_body('web_project_create')
        self.assertIn('```html', wp_p)
        self.assertIn('$...$', wp_p)

        # 5. Safe DB sync: upgrades untouched system prompts (updated_by=None) while NEVER overwriting admin customizations!
        p_untouched = AiPromptTemplate.objects.get(code='html_ai_resource')
        p_untouched.template_body = 'OLD_STALE_DEFAULT'
        p_untouched.updated_by = None
        p_untouched.save(update_fields=['template_body', 'updated_by'])

        p_custom = AiPromptTemplate.objects.get(code='web_project_create')
        p_custom.template_body = 'CUSTOM_ADMIN_PROMPT_KEEP_ME'
        p_custom.updated_by = self.teacher_profile
        p_custom.save(update_fields=['template_body', 'updated_by'])

        ensure_default_ai_prompts(sync_unmodified=True)
        p_untouched.refresh_from_db()
        p_custom.refresh_from_db()
        self.assertIn('MathJax.typesetPromise', p_untouched.template_body)
        self.assertEqual(p_custom.template_body, 'CUSTOM_ADMIN_PROMPT_KEEP_ME')

