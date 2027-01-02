# CSOJ LMS — Hệ thống Quản lý Học tập, Khảo thí CT 2018 & Phòng máy Tích hợp CSRoom (Zero-Touch Core)

**CSOJ LMS** là ứng dụng Django độc lập (`lms`) mở rộng hệ thống chấm bài trực tuyến **CSOJ** (nền tảng `VNOI-Admin/OJ` — [https://csoj.edu.vn](https://csoj.edu.vn)) thành một nền tảng **Quản lý Học tập (LMS) + Khảo thí chuẩn Chương trình GDPT 2018 + Tổ chức Thực hành & Coi thi Phòng máy tích hợp CSRoom V1.0**, được xây dựng nghiêm ngặt theo nguyên tắc **Zero-Touch Core**:

- **Không sửa bất kỳ tệp lõi nào của VNOI/DMOJ** (`judge/`, `dmoj/settings.py`, `dmoj/urls.py`, `templates/base.html`, `official_contest/`).
- **Kiến trúc Kho học liệu 2 tầng:** Học liệu gốc (`Resource` / `ResourceVersion` bất biến có lịch sử phiên bản & khôi phục) tách biệt hoàn toàn với Ngữ cảnh giao bài (`CourseItem` khoá/đồng bộ phiên bản, kèm phân phối `OpenAccessShare` qua mã QR/Link mở).
- **12 Plugin Học liệu mở rộng động (`BaseResourceHandler` với `@register_handler`)** phủ đủ các môn học và hình thức dạy học hiện đại.
- **Tích hợp hai chiều với CSRoom V1.0:** Quản lý buổi thực hành phòng máy, tổ chức kỳ kiểm tra cô lập 4 mức, giám sát trực tiếp trên Live Dashboard, thu thập & duyệt ảnh bằng chứng vi phạm HD (phân quyền xoá chặt cho Super Admin), xuất Biên bản coi thi Word (`.docx`) và lưu Sổ nhật ký phòng máy (`LabMachineLoginLog`).
- **Tổ chức chuẩn trường học Việt Nam:** Phân quyền RBAC nhiều tầng (Nhóm **`Giáo viên LMS`** độc lập với **`Giáo viên CSOJ`**, Tổ chuyên môn `Department`, Môn học `Subject`, Cây chủ đề `Topic` nhiều cấp theo khối lớp), hỗ trợ Giao diện Sáng/Tối và **Markdown + LaTeX (AMS / chuẩn VNOI)** xuyên suốt web, Word OMML & PDF.

---

## 1. Kiến trúc Tổng thể & Danh mục Phân hệ

### 1.1. Dashboard, Tổ chức Trường học & Lớp học
- **Dashboard tổng quan (`/lms/`):** Biểu đồ tiến độ học tập, số liệu lớp học, bài nộp, tình trạng kiểm tra đánh giá và lối tắt theo vai trò (Giáo viên / Học sinh).
- **Tổ chức trường học:**
  - `Department` (Tổ chuyên môn) và thành viên giáo viên;
  - `Subject` (Môn học) & `Topic` (Cây chủ đề đa cấp cha–con theo khối lớp);
  - `Classroom` (Lớp học) có danh sách thành viên đánh số thứ tự, mã tham gia lớp mặc định ẩn, ghi danh hàng loạt hoặc tự nhập mã;
  - `CourseTemplate` (Khóa học mẫu) nhân bản nhanh sang nhiều lớp;
  - `CourseBuilder` kéo–thả (`Sortable.js`), điều kiện tiên quyết (`Prerequisites`), khoá/mở học liệu, và tạo mã **QR trình chiếu trực tiếp** cho từng bài học/bài tập.

### 1.2. Kho học liệu gốc (`Resource` / `ResourceVersion`) — 12 Plugin Học liệu
Hỗ trợ tìm kiếm, lọc theo Loại/Môn/Khối/Chủ đề, **5 chế độ hiển thị** (*Phân trang*, *Xem toàn bộ*, *Nhóm theo Loại*, *Nhóm theo Môn/Khối*, *Nhóm theo Chủ đề*), thống kê tham chiếu ngược, **Xem như Học sinh (`Preview`)** không ghi dữ liệu thật, và **Quản lý phiên bản** (lịch sử, so sánh, khôi phục).

| Mã Handler | Nhóm | Tên hiển thị | Tính năng chính |
| :--- | :--- | :--- | :--- |
| `vnoj_problem` | `oj` | Bài tập lập trình CSOJ (Problem) | Liên kết bài tập CSOJ qua **LMS Alias** độc lập; nộp bài & đồng bộ điểm ngay trong LMS mà không sửa bài gốc. |
| `vnoj_contest` | `oj` | Kỳ thi CSOJ (Contest) | Liên kết Contest CSOJ qua LMS Alias; lịch thi, đồng hồ & bảng xếp hạng riêng theo lớp. |
| `quiz` | `assessment` | Đề kiểm tra / Trắc nghiệm (CT 2018) | Phòng thi Online + Trộn đề giấy Word/PDF + Đồng bộ 1-1 mã đề + Phân tích khảo thí CTT. |
| `html_ai` | `interactive` | Học liệu tương tác HTML+JS (AI) | Chạy trong `iframe` sandbox cô lập (`postMessage`), tự đồng bộ điểm, giữ giao diện kèm đáp án sau khi nộp. |
| `interactive_lesson` | `interactive` | Bài giảng / Demo tương tác (HTML AI & Markdown) | Slide bài giảng HTML+JS hoặc bài học Markdown+LaTeX; theo dõi chuyên cần (đã học & thời gian), không chấm điểm. |
| `doc_pdf` | `document` | Tài liệu PDF / Word / PPTX | Chuyển đổi LibreOffice headless (DOCX→PDF, PPTX→**Interactive SVG** giữ hiệu ứng + PDF dự phòng); trình chiếu Cinema thống nhất, tuỳ chọn chặn tải về & đo tiến độ đọc (`ReadingLog`). |
| `embed_url` | `general` | Nhúng liên kết ngoài (Zero-Code) | Nhúng an toàn GeoGebra, Desmos, Canva, H5P, Wordwall, YouTube, Google Form… |
| `assignment` | `assessment` | Bài tập nộp tệp / Dự án | Giao bài tự do/dự án (tệp, Markdown hoặc link), chấm tay hoặc chấm Rubric & Đánh giá chéo. |
| `web_project` | `assessment` | Bài tập Thiết kế Web (HTML/CSS/JS) | Monaco Editor chia đôi (HTML + CSS + Live Preview Fullscreen), ảnh mẫu, Rubric, kho tài nguyên riêng biệt chống truy cập chéo, trưng bày lớp & chấm chéo. |
| `code_exercise` | `assessment` | Bài tập Lập trình nhanh (LMS IDE) | Đề gọn, chọn sẵn ngôn ngữ (Python, C++, Java, JS…), test mẫu, chạy thử trên sandbox LMS IDE độc lập. |
| `english_speaking` | `assessment` | Bài thi / Luyện Nói (Tiếng Anh) | 4 chế độ (Bốc thăm / Chọn mã đề / Ghi âm trực tiếp Gain & Khử nhiễu / Nộp file ghi âm ngoài) + Chấm Rubric & AI. |
| `english_listening` | `assessment` | Bài thi / Luyện Nghe nhiều Part (Tiếng Anh) | Nhiều tệp âm thanh (MP3/WAV/M4A), khoá số lượt nghe bằng **Signed Playback Lease Token**, nhập câu hỏi qua AI & chấm tự động. |

### 1.3. Hệ thống Kiểm tra & Đánh giá chuẩn Chương trình GDPT 2018
- **Ngân hàng câu hỏi 6 dạng:** Trắc nghiệm 4 lựa chọn (`mcq`), Đúng/Sai 4 ý (`true_false` — 4 thang điểm gồm chuẩn BGD 2025 `0.1/0.25/0.5/1.0`), Trả lời ngắn (`short_answer`), Tự luận (`essay`), Đọc hiểu Tiếng Anh (`reading_comprehension`), và Câu hỏi chùm (`question_cluster`).
- **Tạo đề đa phương thức:** Nhập hàng loạt Excel/Word/JSON AI; Ma trận đề CT 2018 (`ExamMatrix`); **Tạo đề trực tiếp từ Word/PDF/Ảnh bằng AI (`/lms/quizzes/ai-direct/`)** theo lược đồ `csoj_exam_v1` (chọn đưa vào ngân hàng hoặc giữ riêng cho đề).
- **Phòng thi Online & Mã đề đồng bộ 1-1:** 4 chế độ hiển thị đề, đồng hồ chuẩn giờ máy chủ (`Asia/Ho_Chi_Minh`), dirty-check autosave, 3 chế độ mã đề (ngẫu nhiên riêng / bộ mã đề cố định / đồng bộ 1-1 với đợt trộn đề giấy `PaperExamBatch`).
- **Xuất đề giấy Word OMML / PDF & Phân tích khảo thí (CTT):** Tính Độ khó ($P$), Độ phân biệt ($D$), Hệ số tương quan câu–tổng ($r$), Cronbach's $\alpha$, phổ điểm Thông tư 22 (gộp chung Offline Excel + Online/QR) và xuất báo cáo chuẩn Word (`.docx`).

### 1.4. Phân hệ Thực hành & Kiểm tra Phòng máy Tích hợp CSRoom V1.0 (`/lms/labs/...`)
Đây là cầu nối trực tiếp giữa web **CSOJ LMS** và ứng dụng phòng máy **CSRoom Master / Student**:

- **3 trang quản lý đồng bộ giao diện (4 thẻ mức kiểm soát chuẩn CSRoom):**
  1. **Buổi thực hành của lớp** (`/lms/classes/<code>/labs/`): Tạo buổi thực hành gán nhiều học liệu/bài tập, cấu hình thời lượng, độ phân giải ảnh vi phạm (`800/1280/1600/1920px`), 4 mức kiểm soát CSRoom, và nút xoá buổi có xác nhận CSRF.
  2. **Kiểm tra Phòng máy của lớp** (`/lms/classes/<code>/labs/exams/`): Tổ chức thi Trắc nghiệm, HTML/AI và Lập trình CSOJ theo lớp.
  3. **Trung tâm Tổ chức Kiểm tra Toàn hệ thống** (`/lms/labs/exams/`): Tạo nhanh ca thi cho bất kỳ lớp nào giáo viên phụ trách, lọc đa tiêu chí, xuất Biên bản Word (`.docx`) và xoá ca thi.
- **4 mức kiểm soát đồng bộ 2 chiều với CSRoom Master:**
  - `open_monitored` — **🟢 Mức 1 · Mở · Chỉ giám sát**
  - `allow_ai_block_lan` — **🔵 Mức 2 · Mở AI · Chặn Chat & LAN**
  - `block_ai_lan` — **🟠 Mức 3 · Chặn AI, MXH & LAN**
  - `strict_csoj_only` — **🔴 Mức 4 · Cô lập tuyệt đối**
- **Dashboard Giám sát Live (`/lms/classes/<code>/labs/<id>/dashboard/`):**
  - Tự động làm mới `10s`/`30s`, chế độ Toàn màn hình, đồng hồ đếm ngược + nút gia hạn `+5p`/`+10p`, tiến độ nộp bài theo từng học liệu, lưới thẻ & bảng học sinh.
  - **Quản lý Minh chứng Vi phạm HD:**
    - Lưu ảnh chụp màn hình HD (`<= 460 KB` base64) do máy học sinh chụp **ngay trước khi đóng tab/app vi phạm**, hỗ trợ phóng to toàn màn hình (`1060px`).
    - **Lọc riêng theo từng thí sinh:** Bấm vào tên thí sinh trên thanh lọc hoặc nút **`⚠ X vi phạm`** trên từng thẻ/dòng thí sinh (hoặc trong cửa sổ *Chi tiết / Chấm*) để xem đúng các vi phạm của thí sinh đó.
    - **Duyệt Đúng / Sai & Phân quyền An toàn:** Giáo viên tick từng mục hoặc chọn hàng loạt để đánh dấu **`✓ Vi phạm đúng`** / **`✕ Báo sai`** (các mục *Báo sai* tự động loại khỏi Biên bản Word `.docx` và không tính vào vi phạm hiệu lực). Nút **`🗑 Xoá`** / **`🗑 Xoá đã chọn`** chỉ hiển thị và chỉ được phép thực thi bởi tài khoản **Super Admin** (`is_superuser`, chặn `HTTP 403` ở backend đối với tài khoản khác).
- **Đánh giá hàng loạt / theo nhóm & Sổ Nhật ký Phòng máy:**
  - Chấm điểm thực hành cộng/trừ (`+/-`) đồng bộ thẳng vào **Sổ điểm (`GradeEntry`)**, hỗ trợ chấm theo nhóm (`GroupingSession`) và xuất Excel an toàn.
  - **Sổ Nhật ký Đăng nhập Phòng máy (`/lms/labs/history/`, `/lms/labs/my-history/`):** Theo dõi lịch sử đăng nhập/đăng xuất của học sinh theo máy trạm, phòng máy, lớp học và xuất báo cáo Excel.

### 1.5. Các Phân hệ Hỗ trợ Giảng dạy & AI
- **Học liệu mở & QR (`/lms/open/<slug>/`):** Phát nhanh bài học/đề kiểm tra qua QR với 4 mức công bố điểm/đáp án và đồng bộ thời gian trực tiếp (`time_control`).
- **Chia nhóm, Rubric & Chấm chéo ẩn danh:** Chia nhóm tự động, nộp bài theo nhóm đồng bộ điểm, chấm chéo theo Rubric kèm thống kê độ lệch.
- **Sổ điểm (`Gradebook`) & Nhập/Xuất dữ liệu:** Tổng hợp điểm, xuất Excel chống Formula Injection, sao lưu/khôi phục JSON/Excel.
- **Quản lý Prompt AI (`/lms/ai-prompts/`):** 9 bộ Prompt chuẩn tích hợp sẵn, cho phép tùy chỉnh và khôi phục mặc định.
- **Google AI Studio Gateway (`/lms/ai-gateway/`, giao thức `csoj_ai_v1`):** Kết nối Gemini API (`google-genai`) với cơ chế **cách ly API Key theo từng tài khoản** (`UserAiApiKey`, mã hoá Fernet, mặc định `private`), ghi vết `AiRequestLog`, làm mới danh sách Model trực tiếp và 4 tác vụ nền (`ocr_image`, `transcribe_audio`, `evaluate_speaking`, `text_to_speech`).

---

## 2. Kiến trúc Bảo mật & Chống Gian lận

Được kiểm chứng bởi 26 bộ kiểm thử (bao gồm `test_phase7_security.py`, `test_phase21_security_hardening.py`, `test_phase22_csroom_lab_sessions.py`):

1. **Cô lập tệp riêng tư ngoài `MEDIA_ROOT`:** Toàn bộ tệp HTML AI, tài liệu PDF/PPTX, bài nộp và ghi âm lưu tại `LMS_PRIVATE_STORAGE_ROOT`, phân phối qua `/lms/secure/...` sau khi kiểm tra RBAC; HTML AI luôn gắn `Content-Security-Policy: sandbox allow-scripts allow-forms;`.
2. **Chống gian lận điểm phía Client:** Chỉ `html_ai` được gửi điểm qua API `submit_attempt` (kèm kiểm tra khớp tổng điểm thành phần); toàn bộ loại chấm server-side bị từ chối ghi đè từ client.
3. **Bảo mật bài thi Nghe & Phiên làm bài:** Kiểm soát lượt phát âm thanh bằng **Signed Playback Lease Token**; xác thực `attempt_token`; khóa Race Condition bằng `select_for_update()`; gắn `Cache-Control: no-store` chặn nút Back trình duyệt sau khi nộp bài.
4. **Bảo mật API CSRoom (`/lms/api/csroom/...`):** Xác thực giáo viên bằng header `X-CSRoom-Token` ký số, kiểm tra `is_class_staff` trên từng lớp học (chống IDOR), chống dữ liệu cũ (`sync_seq`), làm sạch URL/tiêu đề cửa sổ và giới hạn quyền xoá minh chứng vi phạm chỉ dành cho `is_superuser`.
5. **Chống Open Redirect, Excel Formula Injection & Cô lập LMS IDE:** Kiểm tra tham số `next` (`_safe_lms_next`), khử tiền tố công thức `=`, `+`, `-`, `@` khi xuất Excel, và chạy thử code trong Celery worker có giới hạn thời gian & thư mục tạm cô lập.

---

## 3. Cấu trúc Mã nguồn Thực tế

```text
OJ/
├── csoj_urls.py                     # Root URLConf mở rộng từ dmoj.urls (Zero-Touch Core)
├── lms/
│   ├── models/                      # 13 nhóm model (library, course, quiz, assessment, open_access,
│   │                                # organization, teaching, ide, prompts, alias, web_project,
│   │                                # ai_gateway, lab_session)
│   ├── resources/
│   │   ├── base.py & registry.py    # BaseResourceHandler, @register_handler, autodiscover
│   │   └── handlers/                # 12 plugin học liệu
│   ├── services/                    # 32 module nghiệp vụ (scoring, paper_exam, exam_psychometrics,
│   │                                # lab_sessions, ai_gateway/, ai_prompts, anti_cheat, time_control,
│   │                                # group_tasks, peer_review, code_runner, math_export, storage, ...)
│   ├── views/                       # 27 module view (lab_sessions, quiz, open_access, classroom,
│   │                                # assessment_hub, ai_gateway, library, english_skills, ...)
│   ├── management/commands/         # lms_setup, lms_reconvert_docs, lms_loadtest, ...
│   ├── migrations/                  # 29 migrations (0001_initial .. 0029_csroom_violation_review_status)
│   ├── static/lms/                  # CSS/JS (Light/Dark, Cinema PDF/PPTX, Exam Room) & vendor cục bộ
│   ├── tasks.py                     # Celery: convert_office_to_pdf, run_ide_code, finalize_expired_quiz_attempts
│   ├── tests/                       # 26 bộ kiểm thử tự động (SQLite in-memory an toàn)
│   └── urls.py                      # Toàn bộ định tuyến /lms/ và /lms/api/csroom/
└── lms_templates/lms/               # 118 template (gồm lms/labs/, lms/players/, lms/quiz/, ...)
```

---

## 4. Cài đặt, Triển khai & Vận hành Production

### 4.1. Cấu hình `dmoj/local_settings.py`
Nối vào cuối tệp `dmoj/local_settings.py` (không sửa `dmoj/settings.py`):

```python
# === CSOJ LMS (Zero-Touch Core Integration) ===
if 'lms' not in INSTALLED_APPS:
    INSTALLED_APPS = tuple(INSTALLED_APPS) + ('lms',)

ROOT_URLCONF = 'csoj_urls'
TIME_ZONE = 'Asia/Ho_Chi_Minh'

_LMS_TEMPLATE_DIR = os.path.join(BASE_DIR, 'lms_templates')
for _tpl in TEMPLATES:
    if _LMS_TEMPLATE_DIR not in _tpl['DIRS']:
        _tpl['DIRS'] = [_LMS_TEMPLATE_DIR] + list(_tpl['DIRS'])

# Thư mục lưu học liệu riêng tư BẮT BUỘC nằm ngoài MEDIA_ROOT
LMS_PRIVATE_STORAGE_ROOT = os.path.join(os.path.dirname(MEDIA_ROOT), 'lms_private')
LMS_TEACHER_DISPLAY_RANKS = ('teacher', 'staff', 'admin')

# Tối ưu hiệu năng Production
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
if 'default' in DATABASES:
    DATABASES['default']['CONN_MAX_AGE'] = 60
LMS_USE_X_ACCEL_REDIRECT = False      # Bật True sau khi khai báo location /_lms_internal/ trong Nginx
LMS_X_ACCEL_PREFIX = '/_lms_internal'
LMS_CELERY_DEDICATED_QUEUES = False   # Bật True khi tách worker -Q celery,lms_fast và -Q lms_heavy
```

### 4.2. Cài đặt Phụ thuộc, Migrate & Reload Dịch vụ
```bash
# 1. Cài đặt phụ thuộc Python & hệ thống
pip install openpyxl python-docx bleach lxml markdown pygments google-genai cryptography
sudo apt-get update && sudo apt-get install -y libreoffice-writer libreoffice-impress poppler-utils

# 2. Sao lưu CSDL trước khi migrate
mysqldump -u <db_user> -p --single-transaction <db_name> > ~/csoj_backup_$(date +%Y%m%d_%H%M%S).sql

# 3. Kiểm tra, migrate & khởi tạo danh mục mặc định
cd /home/diepbinh/OJ
/home/diepbinh/vnojsite/bin/python manage.py check
/home/diepbinh/vnojsite/bin/python manage.py migrate lms
/home/diepbinh/vnojsite/bin/python manage.py lms_setup --teacher-group "Giáo viên LMS"
/home/diepbinh/vnojsite/bin/python manage.py collectstatic --noinput

# 4. Reload uWSGI không gián đoạn dịch vụ (graceful reload)
sudo kill -HUP $(cat /home/diepbinh/OJ/run/dmoj-site.pid)
```

### 4.3. Kiểm thử Tự động & Kiểm thử Chịu tải
```bash
# Chạy toàn bộ 26 bộ kiểm thử trên SQLite in-memory (an toàn 100% với DB thật)
/home/diepbinh/vnojsite/bin/python manage.py test lms --settings=lms.tests.settings_test -v 2

# Kiểm thử chịu tải thực tế (tự tạo & dọn sạch dữ liệu ảo)
/home/diepbinh/vnojsite/bin/python manage.py lms_loadtest \
  --base-url https://csoj.edu.vn --scenario classroom_quiz --users 100 --concurrency 40 --burst-submit
```

---

## 5. Đặc tả Giao thức `postMessage` cho Học liệu HTML+JS (`html_ai`)

Mọi học liệu `html_ai` chạy cô lập trong `<iframe sandbox="allow-scripts allow-forms">` (opaque origin `null`):

1. **LMS Shell → Iframe (khởi tạo):** `{ "type": "CSOJ_LMS_INIT", "attemptToken": "<token>", "maxScore": 10, "savedState": null }`
2. **Iframe → LMS Shell (nộp bài):** `{ "type": "CSOJ_LMS_SUBMIT", "score": 8.5, "maxScore": 10, "answers": {...}, "detail": { "summary": "...", "items": [...] } }`
3. **LMS Shell → Iframe (hết giờ thu bài):** `{ "type": "CSOJ_LMS_FORCE_SUBMIT", "reason": "timeout" }`
4. **Iframe → LMS Shell (lưu tiến độ/nháp):** `{ "type": "CSOJ_LMS_PROGRESS", "progressPct": 60 }` và `{ "type": "CSOJ_LMS_SAVE_STATE", "state": {...} }`
5. **LMS Shell → Iframe (xác nhận lưu):** `{ "type": "CSOJ_LMS_SUBMIT_ACK", "ok": true, "result": { "score": "8.50", "max_score": "10.00" } }`
6. **Metadata tự động (`csoj-manifest`):** đặt `<script type="application/json" id="csoj-manifest">` trong `<head>` của `.html` hoặc `manifest.json` trong `.zip`.

---

## 6. Mở rộng thêm `BaseResourceHandler` mới (4 bước)

1. Tạo module mới trong `lms/resources/handlers/` (ví dụ `video_lesson.py`).
2. Kế thừa `BaseResourceHandler` và gắn decorator `@register_handler`.
3. Tạo template player tại `lms_templates/lms/players/<code_name>.html` kế thừa `{% extends "lms/players/base_shell.html" %}`.
4. Reload `uwsgi`: `lms/apps.py` tự gọi `autodiscover_handlers()` để kích hoạt ngay trên Kho học liệu, Course Builder và Học liệu mở QR.

---

## 7. Tác giả, Đóng góp & Liên hệ

- **Tác giả chính:** **Diệp Phước Bình** — ThS. Hệ thống Thông tin, Giáo viên Trường THPT Chuyên Nguyễn Thị Minh Khai, Cần Thơ
- **Điện thoại:** `0909334849` · **Email:** `diepphuocbinh@gmail.com`
- **Hệ thống trực tuyến:** [https://csoj.edu.vn](https://csoj.edu.vn)
- **Công cụ hỗ trợ lập trình:** Google Antigravity
- **Ủng hộ duy trì phát triển (Donate):** Vietcombank — **`9909334849`**
