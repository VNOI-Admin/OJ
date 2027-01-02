# Nhật ký & Tài liệu Chuyển đổi Song ngữ (VI / EN) — CSOJ LMS

> **Cập nhật lần cuối:** 2027-01-01  
> **Trạng thái hiện tại:** Đã hoàn tất **Giai đoạn 1** & **Giai đoạn 2** (38/121 template đã song ngữ hóa; 1.193 chuỗi `django.po` + 36 chuỗi `djangojs.po` đã dịch & biên dịch; 16/16 test i18n PASS; 0 hồi quy).  
> **Bước tiếp theo khi làm lại:** Giai đoạn 3 (83 template còn lại + JS phụ trợ + thông báo trong `lms/views/` & `lms/forms/`).

---

## 1. Chiến lược & Kiến trúc (Phương án 1 — An toàn tuyệt đối)

- **Giữ nguyên `msgid` tiếng Việt gốc** trong code/template, chỉ dịch sang tiếng Anh tại `lms/locale/en/LC_MESSAGES/{django,djangojs}.po`.
- Thư mục `lms/locale/vi/LC_MESSAGES/{django,djangojs}.po` giữ `msgstr ""` (chưa dịch) để chế độ tiếng Việt fallback trực tiếp về `msgid` tiếng Việt gốc → **0% rủi ro thay đổi giao diện tiếng Việt hiện hữu** và **không bao giờ đè lên bản dịch lõi của CSOJ trong `OJ/locale/vi/`**.
- `dmoj/local_settings.py` bổ sung `lms/locale` vào `LOCALE_PATHS`, giúp Django, `django-jinja`, và `django-statici18n` tự động nạp cả từ điển CSOJ core và CSOJ LMS.
- Bộ công cụ trích xuất & biên dịch riêng cho LMS:
  - `lms/babel.cfg` — trích xuất Python + Jinja2 HTML (`silent = false` để phát hiện lỗi cú pháp template ngay lập tức).
  - `lms/babel_js.cfg` — trích xuất JavaScript (`djangojs`).
  - `lms/babel_jinja_ext.py` — extension `DjangoJinjaCompatExtension` hỗ trợ `{% csrf_token %}` khi chạy `/usr/bin/pybabel`.
  - `lms/i18n_extra.py` — đăng ký `gettext_noop` cho các nhãn động lưu DB/choices (tránh phát sinh migration DB).
  - `lms/scripts/lms_i18n.sh` — script chuẩn hỗ trợ `extract` / `check` / `compile` / `all`.

---

## 2. Nguyên tắc An toàn BẮT BUỘC (Safety Guardrails)

Mọi thay đổi trong các giai đoạn tiếp theo **PHẢI** tuân thủ tuyệt đối:

1. **Zero-Touch CSOJ Core:** Không sửa `judge/`, `dmoj/settings.py`, `dmoj/urls.py`, `templates/base.html`, `OJ/locale/`.
2. **Không ảnh hưởng AI Prompts:** Không chỉnh sửa `lms/services/ai_prompts.py`, `lms/models/prompts.py`, các template prompt `lms_html_ai_prompt_template*`, `csoj_exam_v1`, `csoj_ai_v1`, hay nội dung prompt lưu trong DB. Với trang quản lý prompt (`lms/prompts/*.html`), chỉ dịch nhãn nút/tiêu đề giao diện, giữ nguyên 100% nội dung prompt mẫu.
3. **Không làm vỡ `html_ai` & cấu trúc JSON tiếng Việt:**
   - Giữ nguyên 100% các mã sự kiện `postMessage`: `CSOJ_LMS_INIT`, `CSOJ_LMS_TIME_UPDATE`, `CSOJ_LMS_SUBMIT`, `CSOJ_LMS_FORCE_SUBMIT`, `CSOJ_LMS_PROGRESS`, `CSOJ_LMS_SAVE_STATE`, `CSOJ_LMS_SUBMIT_ACK`, `CSOJ_LMS_REVIEW`, `CSOJ_LMS_VIOLATION`, `LMS_SVG_CMD`, `LMS_SVG_STATE`.
   - Giữ nguyên `csoj-manifest`, cấu trúc JSON lưu DB (ví dụ `detail.summary: 'Hết giờ làm bài — hệ thống tự động thu bài'`, `reportCheat` log), khóa `localStorage`/`sessionStorage`, và contract API CSRoom.
4. **0 Migration DB mới:** Không sửa `choices` / `verbose_name` trên model nếu gây migration; thay vào đó dịch lúc hiển thị bằng `|lms_t` và đăng ký chuỗi gốc vào `lms/i18n_extra.py`.

---

## 3. Quy chuẩn Kỹ thuật & Lỗi cần tránh (Gotchas đã rút kinh nghiệm)

- **Jinja2 `newstyle_gettext=True` và dấu `%`:**
  - Trong CSOJ (`django-jinja`), mỗi lệnh `{{ _('...') }}` luôn chạy phép toán `%` của Python ngay cả khi không truyền tham số.
  - Mọi dấu `%` nghĩa đen trong `_('...')` (như `100%`) **bắt buộc viết là `%%`** (`_('Đủ 100%%')` → `msgstr "100%% done"`).
  - Trong `<script>`, không dùng `%s` làm placeholder thay thế phía JS bên trong `_('...')`; hãy dùng token an toàn như `__N__`, `__KB__`, `__SEC__`, `__VIS__`, `__TOTAL__` rồi `.replace('__N__', ...)`.
  - Khi dịch biến động từ DB/model choices có thể chứa `%` (ví dụ `quiz.get_tf_scoring_mode_display()`), **dùng filter `|lms_t`** (đã tạo sẵn trong `lms/templatetags/lms_tags.py`) thay vì `{{ _(var) }}`.
- **An toàn HTML & JS với `safe_translations`:**
  - `judge.utils.safe_translations` tự động HTML-escape mọi chuỗi trả về từ `_()`. Khi cần nhúng thẻ HTML, dùng `bold(...)` hoặc `safe(...)` truyền qua tham số (ví dụ `{{ _('Bấm %(btn)s để tiếp tục', btn=bold(_('Xác nhận'))) }}`).
  - Khi đưa chuỗi dịch vào `<script>`, dùng filter `|htmltojs` (đã tự bọc dấu nháy đơn `'...'`, KHÔNG thêm dấu nháy bên ngoài): `var msg = {{ _('Đã lưu')|htmltojs }};`.
  - Với hộp thoại xác nhận trên form HTML, dùng:
    `data-confirm="{{ _('Xóa mục này?') }}" onsubmit="return confirm(this.getAttribute('data-confirm'));"` để tránh xung đột dấu nháy đơn/kép trong bản dịch tiếng Anh.
- **JavaScript thuần (`.js` tĩnh):**
  - Ở đầu IIFE của mỗi tệp JS, khai báo shim an toàn:
    `var gettext = (typeof window.gettext === 'function') ? window.gettext : function (s) { return s; };`
  - Sau khi sửa JS: chạy `./lms/scripts/lms_i18n.sh extract`, dịch `en/LC_MESSAGES/djangojs.po`, chạy `./lms/scripts/lms_i18n.sh compile` (tự gọi `manage.py compilejsi18n`), rồi chạy `manage.py collectstatic --noinput` và bump query `?v=...` ở template nhúng script.

---

## 4. Lịch sử Các Giai đoạn Đã Hoàn thành

### Giai đoạn 1 — Nền tảng i18n, CSOJ Core Overrides & Màn hình chiếu (Hoàn tất 2027-01-01)
- Cấu hình `LOCALE_PATHS` trong `dmoj/local_settings.py`.
- Khởi tạo hạ tầng: `lms/babel.cfg`, `lms/babel_js.cfg`, `lms/babel_jinja_ext.py`, `lms/i18n_extra.py`, `lms/scripts/lms_i18n.sh`, `lms/locale/{en,vi}/LC_MESSAGES/{django,djangojs}.{po,mo}`.
- Song ngữ hóa các phần giao thoa CSOJ Core & màn hình chiếu độc lập (6 tệp):
  - `lms_templates/problem/submit-form.html`
  - `lms_templates/problem/submit-js.html`
  - `lms_templates/lms/partials/monaco_ide_runner.html`
  - `lms/models/ide.py` (dịch động thông báo khóa Chạy thử F9, 0 migration)
  - `lms_templates/lms/classroom_qr_projector.html`
  - `lms_templates/lms/teaching/poll_projector.html` & `lms_templates/lms/teaching/partials/poll_results.html`
  - `lms_templates/lms/open_access/projector.html` & `lms_templates/lms/open_access/partials/live_stats.html`
- Đăng ký `NavigationBar`: `"Khóa học"` → `"Courses"`.
- **Kiểm thử:** `lms/tests/test_phase26_i18n_foundation.py` (**6/6 PASS**).

### Giai đoạn 2 — Toàn bộ Giao diện Người dùng cuối LMS (Hoàn tất 2027-01-01)
Đã song ngữ hóa **32 tệp** (tổng cộng 38/121 template đã có i18n):
- **Layout, Menu, Breadcrumbs & Partials (7 tệp):**
  - `lms_templates/lms/base_lms.html` (bump `lms_nav.js?v=20270101a`)
  - `lms/static/lms/js/lms_nav.js`
  - `lms/templatetags/lms_tags.py` (breadcrumbs + filter `lms_t`)
  - `lms_templates/lms/partials/preview_banner.html`
  - `lms_templates/lms/partials/pagination.html`
  - `lms_templates/lms/partials/live_time_control_bar.html`
  - `lms_templates/lms/partials/join_code_reveal.html`
- **Dashboard & Lớp học (5 tệp):**
  - `lms_templates/lms/dashboard.html`
  - `lms_templates/lms/classroom_list.html`
  - `lms_templates/lms/classroom_detail.html`
  - `lms_templates/lms/classroom_create.html`
  - `lms_templates/lms/classroom_roster.html`
- **Học liệu mở / QR luồng học sinh (4 tệp):**
  - `lms_templates/lms/open_access/code_portal.html`
  - `lms_templates/lms/open_access/checkin.html`
  - `lms_templates/lms/open_access/play.html` (bump `lms_shell.js?v=20270101a`)
  - `lms_templates/lms/open_access/receipt.html`
- **Player Shell, Phòng thi & 12 Student Players (16 tệp):**
  - `lms_templates/lms/players/base_shell.html` (bump `lms_shell.js?v=20270101a`)
  - `lms/static/lms/js/lms_shell.js`
  - `lms_templates/lms/players/attempt_review.html`
  - `lms_templates/lms/partials/quiz_exam_room.html`
  - `lms_templates/lms/players/vnoj_problem.html`
  - `lms_templates/lms/players/vnoj_contest.html`
  - `lms_templates/lms/players/embed_url.html`
  - `lms_templates/lms/players/interactive_lesson.html`
  - `lms_templates/lms/players/html_ai.html`
  - `lms_templates/lms/players/doc_pdf.html`
  - `lms_templates/lms/players/quiz.html`
  - `lms_templates/lms/players/assignment.html`
  - `lms_templates/lms/players/web_project.html`
  - `lms_templates/lms/players/code_exercise.html`
  - `lms_templates/lms/players/english_listening.html`
  - `lms_templates/lms/players/english_speaking.html`
- **Từ điển đã biên dịch:**
  - `lms/locale/en/LC_MESSAGES/django.po`: **1.193** chuỗi EN (20 chuỗi tiếng Anh gốc của CSOJ giữ nguyên fallback).
  - `lms/locale/en/LC_MESSAGES/djangojs.po`: **36** chuỗi EN đã biên dịch vào `/var/tmp/static/jsi18n/en/djangojs.js`.
  - `lms/i18n_extra.py`: đã đăng ký lời chào Dashboard, tên 12 Resource Handlers, `ClassEnrollment.ROLE_CHOICES`, `Attempt.STATUS_CHOICES`, `OpenSubmission.STATUS_CHOICES`, `JudgeAlias.CONTEST_SCORING_CHOICES`, `Quiz.TF_SCORING_CHOICES`.
- **Kiểm thử:**
  - `lms/tests/test_phase26_i18n_foundation.py` + `lms/tests/test_phase27_i18n_phase2.py`: **16/16 PASS**.
  - Kiểm tra tự động `%`-safety trên toàn bộ HTML `msgid`/`msgstr`: **0 lỗi**.
  - `node --check` cho `lms_nav.js` & `lms_shell.js`: **OK**.
  - Toàn bộ bộ test LMS (`manage.py test lms --settings=lms.tests.settings_test`): **183/185 PASS** (2 lỗi có sẵn từ trước ngoài phạm vi i18n: `'Sửa lớp'` trong `classroom_list.html` và raw `.strftime()` trong `lms_templates/lms/labs/*.html`).

---

## 5. Lộ trình Còn lại cho Giai đoạn 3 & 4 (83 template + JS + Views/Forms)

### Giai đoạn 3A — Các trang Học sinh còn sót (Ưu tiên cao nhất — ~14 tệp)
- Partials gắn trực tiếp trong các player của học sinh:
  - `lms/partials/group_task_student_banner.html`
  - `lms/partials/group_task_checkin_fields.html`
  - `lms/partials/quiz_student_review.html`
  - `lms/partials/submission_review_pane.html`
  - `lms/partials/alias_code_editor.html`, `lms/partials/alias_submissions_table.html`
  - `lms/partials/monaco_editor.html`, `lms/partials/monaco_web_studio.html`
- Trang độc lập học sinh có thể mở:
  - `lms/alias/contest_problem.html`, `lms/alias/scoreboard.html`, `lms/alias/submission_detail.html`
  - `lms/teaching/poll_vote.html`
  - `lms/web_project/showcase.html`
  - `lms/peer_review/evaluate.html`, `lms/peer_review/inbox.html`
  - `lms/labs/student_lab_history.html`
  - `lms/ide/playground.html`, `lms/ide/web_studio.html`

### Giai đoạn 3B — Không gian Soạn bài, Ngân hàng câu hỏi & Chấm điểm của Giáo viên (~39 tệp)
- Soạn khóa học & Kho học liệu:
  - `lms/course_builder.html`, `lms/blueprint_list.html`, `lms/blueprint_form.html`
  - `lms/library_list.html`, `lms/library_detail.html`, `lms/library_form.html`, `lms/library_choose_handler.html`
  - `lms/partials/item_config_panel.html`, `lms/partials/alias_config_drawer.html`
  - `lms/partials/picker_create_form.html`, `lms/partials/picker_csoj_results.html`, `lms/partials/picker_library_results.html`
  - `lms/partials/code_exercise_builder.html`, `lms/partials/english_listening_builder.html`, `lms/partials/english_speaking_builder.html`, `lms/partials/interactive_lesson_builder.html`, `lms/partials/web_project_builder.html`, `lms/partials/html_ai_prompt_box.html` *(lưu ý: chỉ dịch nhãn nút/UI, KHÔNG đụng prompt AI)*
  - `lms/web_project/asset_manager.html`
- Đề kiểm tra CT 2018 & Ngân hàng câu hỏi:
  - `lms/quiz/question_bank.html`, `lms/quiz/question_form.html`, `lms/quiz/quiz_list.html`, `lms/quiz/quiz_builder.html`, `lms/quiz/manual_grade.html`
  - `lms/quiz/file_import.html`, `lms/quiz/ai_import.html`, `lms/quiz/ai_direct_import.html`
  - `lms/partials/quiz_settings_form.html`
- Sổ điểm, Đánh giá, Rubric & Chấm chéo:
  - `lms/gradebook.html`, `lms/players/assignment_grade_split.html`, `lms/group_tasks/setup.html`
  - `lms/peer_review/manage.html`, `lms/peer_review/rubric_list.html`, `lms/peer_review/rubric_detail.html`, `lms/partials/rubric_danger_modal.html`
  - `lms/assessment/hub.html`, `lms/assessment/grading_queue.html`, `lms/assessment/item_analysis.html`, `lms/assessment/matrix_list.html`, `lms/assessment/matrix_detail.html`, `lms/assessment/paper_export.html`, `lms/assessment/peer_rubric_hub.html`, `lms/assessment/feedback_bank.html`
  - `lms/partials/speaking_ai_examiner_panel.html`

### Giai đoạn 3C — Phòng máy (Labs), Dạy học trực tiếp & Quản trị (~24 tệp)
- Phòng máy & CSRoom:
  - `lms/labs/lab_exam_global_hub.html`, `lms/labs/lab_exam_hub.html`, `lms/labs/lab_history.html`, `lms/labs/lab_session_dashboard.html`, `lms/labs/lab_session_detail.html`, `lms/labs/lab_session_list.html`
- Dạy học trực tiếp & Học liệu mở (quản trị):
  - `lms/teaching/live_board.html`, `lms/teaching/group_splitter.html`, `lms/teaching/partials/group_splitter_widget.html`
  - `lms/open_access/manage_dashboard.html`, `lms/open_access/share_detail.html`
- Quản trị hệ thống, Danh mục, Nhập/Xuất, AI Gateway & Prompts:
  - `lms/organization_hub.html`, `lms/catalog_edit.html`
  - `lms/data_exchange/hub.html`, `lms/data_exchange/import.html`, `lms/partials/exchange_toolbar.html`
  - `lms/ide/settings.html`, `lms/ai_gateway/settings.html`
  - `lms/prompts/list.html`, `lms/prompts/edit.html` *(chỉ dịch nhãn giao diện, không dịch nội dung prompt)*
- *(Không cần dịch: `lms/partials/mathjax_load.html` — chỉ nạp script MathJax).*

### Giai đoạn 4 — JavaScript phụ trợ & Chuỗi Python (Views / Forms / Flash Messages)
- **Tệp JS tĩnh còn lại trong `lms/static/lms/js/`:**
  - `lms_pdf_deck.js`, `lms_deck_hud.js`, `lms_audio_recorder.js`, `lms_dashboard_charts.js`, `lms_markdown.js`, `lms_monaco.js`, `lms_quick_add.js`, `lms_select.js`, `lms_split_bar.js`
- **Python backend:**
  - Tiêu đề trang (`'title': _('...')`) và `messages.success/error/warning` trong `lms/views/*.py` (giữ nguyên các lỗi/key JSON API nếu frontend hoặc test đang khớp chuỗi cố định).
  - Nhãn trường form (`label`, `help_text`, `placeholder`) trong `lms/forms/*.py` và `lms/resources/handlers/*.py`.

---

## 6. Runbook — Quy trình Chuẩn khi Tiếp tục Triển khai

```bash
cd /home/diepbinh/OJ

# 1. Trích xuất toàn bộ chuỗi mới (đồng thời kiểm tra cú pháp 121 template Jinja2)
./lms/scripts/lms_i18n.sh extract

# 2. Dịch các chuỗi mới trong:
#    - lms/locale/en/LC_MESSAGES/django.po
#    - lms/locale/en/LC_MESSAGES/djangojs.po
#    (KHÔNG dịch vào lms/locale/vi/LC_MESSAGES/*)

# 3. Kiểm tra msgfmt, biên dịch .mo và compilejsi18n
./lms/scripts/lms_i18n.sh compile

# 4. Nếu có sửa tệp JS trong lms/static/lms/js/:
node --check lms/static/lms/js/lms_nav.js lms/static/lms/js/lms_shell.js
/home/diepbinh/vnojsite/bin/python manage.py collectstatic --noinput

# 5. Chạy test kiểm tra hồi quy & song ngữ
/home/diepbinh/vnojsite/bin/python manage.py check
/home/diepbinh/vnojsite/bin/python manage.py test lms.tests.test_phase26_i18n_foundation lms.tests.test_phase27_i18n_phase2 --settings=lms.tests.settings_test
/home/diepbinh/vnojsite/bin/python manage.py test lms --settings=lms.tests.settings_test

# 6. Áp dụng lên Production (reload mềm uWSGI, không downtime)
sudo kill -HUP $(cat /home/diepbinh/OJ/run/dmoj-site.pid)
```
