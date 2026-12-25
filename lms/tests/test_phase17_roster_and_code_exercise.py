"""Phase 17 Tests: Classroom Roster Serial Numbers (STT) & Lightweight LMS Coding Exercise (`code_exercise`).

Covers:
  - Serial numbers (STT: 1, 2, 3...) in Classroom Roster member table
  - Plugin registration & builder UI for `code_exercise`
  - Teacher selects programming language (Python, C++, Pascal, etc.), optional language lock, 1-2+ sample test cases, starter code
  - Student Monaco IDE automatically boots in the teacher-chosen language with sample test cases loaded
  - Submitting code stores directly into LMS Attempt & GradeEntry (ZERO judge.Submission created on CSOJ server!)
  - Split-screen code review (`assignment_grade_split`), attempt preview (`mode='code'`), quick grading & strict RBAC
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from judge.models import Profile, Submission
from lms.models import (
    Attempt,
    ClassEnrollment,
    Classroom,
    Course,
    CourseItem,
    GradeEntry,
    Module,
    Resource,
    Subject,
)
from lms.resources.registry import get_handler
from lms.services.submission_preview import inspect_attempt_preview


class LmsRosterSttAndCodeExerciseTestCase(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user('gv_ce', 'gvce@csoj.test', 'pass1234', is_staff=True)
        self.teacher_profile = Profile.objects.create(user=self.teacher)
        self.stu1 = User.objects.create_user('hs_ce1', 'hsce1@csoj.test', 'pass1234', first_name='An', last_name='Nguyễn')
        self.stu1_profile = Profile.objects.create(user=self.stu1)
        self.stu2 = User.objects.create_user('hs_ce2', 'hsce2@csoj.test', 'pass1234', first_name='Bình', last_name='Trần')
        self.stu2_profile = Profile.objects.create(user=self.stu2)
        self.outsider = User.objects.create_user('hs_ce_out', 'out@csoj.test', 'pass1234')
        self.outsider_profile = Profile.objects.create(user=self.outsider)

        self.subject = Subject.objects.create(code='TIN17', name='Tin học 10')
        self.course = Course.objects.create(title='Lập trình Python 10', owner=self.teacher_profile, subject=self.subject)
        self.classroom = Classroom.objects.create(
            code='PY10A',
            name='Lớp 10A - Python',
            course=self.course,
            created_by=self.teacher_profile,
        )
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.teacher_profile, role='teacher', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.stu1_profile, role='student', status='active')
        ClassEnrollment.objects.create(classroom=self.classroom, profile=self.stu2_profile, role='student', status='active')
        self.module = Module.objects.create(course=self.course, title='Bài thực hành 1', order=1)

    def test_classroom_roster_displays_serial_numbers_column(self):
        c_gv = Client()
        c_gv.force_login(self.teacher)
        r = c_gv.get(reverse('lms:classroom_roster', args=[self.classroom.code]))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode('utf-8')
        self.assertIn('>STT</th>', html)
        # 3 enrolled members -> rows numbered 1, 2, 3
        self.assertIn('>1</td>', html)
        self.assertIn('>2</td>', html)
        self.assertIn('>3</td>', html)

    def test_code_exercise_full_lifecycle_language_lock_samples_submit_no_csoj_judge_and_split_review(self):
        handler = get_handler('code_exercise')
        self.assertIsNotNone(handler)

        c_gv = Client()
        c_gv.force_login(self.teacher)
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)
        c_stu2 = Client()
        c_stu2.force_login(self.stu2)
        c_out = Client()
        c_out.force_login(self.outsider)

        # 1. Create code_exercise via Library Create view (Python 3 locked + 2 sample tests + math prompt)
        r_form = c_gv.get(reverse('lms:library_create_handler', args=['code_exercise']))
        self.assertEqual(r_form.status_code, 200)
        self.assertIn('Ngôn ngữ lập trình', r_form.content.decode('utf-8'))

        r_create = c_gv.post(reverse('lms:library_create_handler', args=['code_exercise']), {
            'title': 'Tính tổng hai số nguyên',
            'subject': str(self.subject.id),
            'grade_level': '10',
            'share_scope': 'private',
            'description': 'Thực hành nhập xuất cơ bản Python',
            'programming_language': 'python',
            'lock_language': 'on',
            'prompt_body': 'Nhập hai số nguyên $a, b$ với ~|a|, |b| \\le 10^9~. In ra $a + b$.',
            'io_mode': 'stdio',
            'sample1_input': '3 5',
            'sample1_output': '8',
            'sample2_input': '10 -4',
            'sample2_output': '6',
            'starter_code': '',
            'allow_try_run': 'on',
            'suggested_minutes': '15',
            'max_attempts': '1',
        }, follow=True)
        self.assertEqual(r_create.status_code, 200)

        res = Resource.objects.filter(handler_code='code_exercise', owner=self.teacher_profile).first()
        self.assertIsNotNone(res)
        ver = res.current_version
        self.assertEqual(ver.payload['programming_language'], 'python')
        self.assertEqual(len(ver.payload['samples']), 2)
        self.assertEqual(ver.payload['samples'][0]['input'], '3 5')
        self.assertEqual(ver.payload['samples'][1]['expected'], '6')

        item = CourseItem.objects.create(
            module=self.module,
            resource=res,
            pinned_version=ver,
            order=1,
            max_score=Decimal('10.00'),
        )

        # 2. Student opens exercise -> Monaco IDE auto-boots in Python, locked, with both sample tests & LaTeX prompt
        r_play = c_stu1.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_play.status_code, 200)
        html_play = r_play.content.decode('utf-8')
        self.assertIn('data-monaco-lang="python"', html_play)
        self.assertIn('data-default-lang="python"', html_play)
        self.assertIn('data-monaco-filename="solution.py"', html_play)
        self.assertIn('Sample 1', html_play)
        self.assertIn('Sample 2', html_play)
        self.assertIn('3 5', html_play)
        self.assertIn('10 -4', html_play)
        self.assertNotIn('id="ce-lang-select"', html_play)  # language locked!
        self.assertNotIn('data-monaco-starter="1"', html_play)  # no auto starter injection when blank!
        self.assertIn('lms-math-inline', html_play)

        # 3. Student submits code directly to LMS (even if tampering code_language='cpp', lock enforces 'python')
        sub_count_before = Submission.objects.count()
        r_sub = c_stu1.post(reverse('lms:code_exercise_submit', args=[item.id]), {
            'source': 'a, b = map(int, input().split())\nprint(a + b)\n',
            'code_language': 'cpp',
            'student_note': 'Em đã chạy thử đúng cả 2 test mẫu ạ',
        })
        self.assertEqual(r_sub.status_code, 302)

        # ZERO CSOJ judge Submissions created!
        self.assertEqual(Submission.objects.count(), sub_count_before)

        att = Attempt.objects.filter(course_item=item, profile=self.stu1_profile, status='submitted').first()
        self.assertIsNotNone(att)
        self.assertEqual(att.answers['code_language'], 'python')
        self.assertEqual(att.answers['code_ext'], 'py')
        self.assertIn('print(a + b)', att.answers['text_answer'])
        self.assertEqual(att.answers['line_count'], 2)

        # Max attempts = 1 blocks second submission
        r_sub2 = c_stu1.post(reverse('lms:code_exercise_submit', args=[item.id]), {
            'source': 'print(0)\n',
        })
        self.assertEqual(r_sub2.status_code, 302)
        self.assertEqual(Attempt.objects.filter(course_item=item, profile=self.stu1_profile).count(), 1)

        # 4. Split-screen review engine automatically detects code_language -> syntax highlighted code mode!
        prev = inspect_attempt_preview(att)
        self.assertEqual(prev['mode'], 'code')
        self.assertEqual(prev['code_files'][0]['lang'], 'python')
        self.assertEqual(prev['code_files'][0]['path'], 'solution.py')

        r_split = c_gv.get(reverse('lms:assignment_grade_split', args=[att.id]))
        self.assertEqual(r_split.status_code, 200)
        self.assertIn('print(a + b)', r_split.content.decode('utf-8'))

        # Teacher grades submission -> synced to GradeEntry
        r_grade = c_gv.post(reverse('lms:assignment_grade', args=[att.id]), {
            'score': '9.50',
            'feedback': 'Code sạch, đúng 2 test mẫu!',
        })
        self.assertEqual(r_grade.status_code, 302)
        ge = GradeEntry.objects.filter(course_item=item, profile=self.stu1_profile).first()
        self.assertIsNotNone(ge)
        self.assertEqual(ge.normalized_score, Decimal('9.50'))

        # Teacher view on exercise shows serial number STT + student submission + live time bar
        r_tplay = c_gv.get(reverse('lms:course_item_play', args=[item.id]))
        self.assertEqual(r_tplay.status_code, 200)
        t_html = r_tplay.content.decode('utf-8')
        self.assertIn('>STT</th>', t_html)
        self.assertIn('Xem &amp; Chấm 2 khung', t_html)

        # 5. RBAC checks: outsider cannot submit; student 2 cannot view student 1's code
        self.assertEqual(c_out.post(reverse('lms:code_exercise_submit', args=[item.id]), {'source': 'print(1)'}).status_code, 403)
        self.assertEqual(c_stu2.get(reverse('lms:attempt_review', args=[att.id])).status_code, 403)

    def test_code_exercise_unlocked_cpp_and_non_runnable_pascal_modes(self):
        handler = get_handler('code_exercise')
        c_stu1 = Client()
        c_stu1.force_login(self.stu1)

        # Unlocked C++ with starter code
        res_cpp = Resource.objects.create(title='C++ Mở', owner=self.teacher_profile, subject=self.subject, handler_code='code_exercise')
        handler.on_save(res_cpp, {
            'programming_language': 'cpp',
            'lock_language': False,
            'prompt_body': 'Viết chương trình C++ in ra Hello',
            'io_mode': 'stdio',
            'sample1_input': '',
            'sample1_output': 'Hello',
            'starter_code': '#include <iostream>\nint main() { return 0; }\n',
            'allow_try_run': True,
        }, user=self.teacher)
        ci_cpp = CourseItem.objects.create(module=self.module, resource=res_cpp, pinned_version=res_cpp.current_version, order=2)
        r_cpp = c_stu1.get(reverse('lms:course_item_play', args=[ci_cpp.id]))
        self.assertEqual(r_cpp.status_code, 200)
        html_cpp = r_cpp.content.decode('utf-8')
        self.assertIn('data-monaco-lang="cpp"', html_cpp)
        self.assertIn('id="ce-lang-select"', html_cpp)
        self.assertIn('#include &lt;iostream&gt;', html_cpp)
        self.assertIn('lms-ide-dock', html_cpp)

        # Pascal (non-runnable in sandbox -> hides try-run dock, still opens Monaco in Pascal & accepts LMS submission!)
        res_pas = Resource.objects.create(title='Pascal Cơ bản', owner=self.teacher_profile, subject=self.subject, handler_code='code_exercise')
        handler.on_save(res_pas, {
            'programming_language': 'pascal',
            'lock_language': True,
            'prompt_body': 'Viết chương trình Pascal tính chu vi hình chữ nhật.',
            'io_mode': 'stdio',
            'allow_try_run': True,
        }, user=self.teacher)
        ci_pas = CourseItem.objects.create(module=self.module, resource=res_pas, pinned_version=res_pas.current_version, order=3)
        r_pas = c_stu1.get(reverse('lms:course_item_play', args=[ci_pas.id]))
        self.assertEqual(r_pas.status_code, 200)
        html_pas = r_pas.content.decode('utf-8')
        self.assertIn('data-monaco-lang="pascal"', html_pas)
        self.assertIn('data-monaco-filename="solution.pas"', html_pas)
        self.assertNotIn('class="lms-ide-dock"', html_pas)

        r_pas_sub = c_stu1.post(reverse('lms:code_exercise_submit', args=[ci_pas.id]), {
            'source': 'program ChuVi;\nbegin\n  writeln(10);\nend.\n',
        })
        self.assertEqual(r_pas_sub.status_code, 302)
        att_pas = Attempt.objects.filter(course_item=ci_pas, profile=self.stu1_profile).first()
        self.assertIsNotNone(att_pas)
        self.assertEqual(att_pas.answers['code_language'], 'pascal')
        self.assertEqual(att_pas.answers['code_ext'], 'pas')
