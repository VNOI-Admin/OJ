# CSOJ LMS — Hệ thống Quản lý Học tập & Khảo thí Tích hợp VNOI/DMOJ (Zero-Touch Core)

Ứng dụng Django độc lập `lms` nâng cấp CSOJ (chạy trên nền `VNOI-Admin/OJ`) thành một hệ thống **LMS + Khảo thí chuẩn Chương trình GDPT 2018 + Dạy học trực tiếp tại lớp**, được thiết kế theo nguyên tắc **Zero-Touch Core**:

- **Không sửa bất kỳ tệp lõi nào của VNOI/DMOJ** (`judge/`, `dmoj/settings.py`, `dmoj/urls.py`, `templates/base.html`, `official_contest/`).
- **Kiến trúc Kho học liệu 2 tầng**: Học liệu gốc (`Resource` / `ResourceVersion` bất biến có lịch sử phiên bản & khôi phục) tách biệt hoàn toàn với Ngữ cảnh giao bài (`CourseItem` khóa phiên bản hoặc đồng bộ phiên bản mới, kèm chế độ phân phối `OpenAccessShare` qua mã QR/Link mở).
- **12 Plugin Học liệu mở rộng động** (`BaseResourceHandler` với `@register_handler`), hỗ trợ từ bài tập chấm tự động CSOJ, Đề kiểm tra CT 2018, Trình chiếu PPTX SVG tương tác & PDF rạp chiếu, HTML+JS AI, Dự án thiết kế Web Monaco, Lập trình nhanh LMS IDE, đến Thi Nói/Nghe Tiếng Anh.
- **Tổ chức chuẩn trường học Việt Nam**: Phân quyền RBAC nhiều tầng (Nhóm **`Giáo viên LMS`** độc lập với **`Giáo viên CSOJ`**, Tổ chuyên môn `Department` cô lập khỏi học sinh, Môn học `Subject` + Cây chủ đề `Topic` nhiều cấp theo khối lớp).
- **Hỗ trợ đồng bộ Giao diện Sáng / Tối** (Light/Dark theme), **Markdown + LaTeX (AMS / chuẩn VNOI `$...$`, `$$...$$`, `~...~`)** đồng nhất từ khung soạn thảo, giao diện hiển thị web đến xuất Word OMML & PDF.

---

## 1. Kiến trúc tổng thể & Danh mục chức năng

### 1.1. Tổng quan Dashboard & Tổ chức học tập
- **Dashboard thống kê trực quan (`/lms/`)**: Tổng hợp biểu đồ tiến độ học tập, số liệu lớp học, bài nộp, tình trạng kiểm tra đánh giá và truy cập nhanh theo vai trò (Giáo viên / Học sinh).
- **Tổ chức trường học**:
  - `Department` (Tổ chuyên môn) và thành viên giáo viên;
  - `Subject` (Môn học) & `Topic` (Cây chủ đề đa cấp cha–con theo khối lớp);
  - `Classroom` (Lớp học) có danh sách thành viên đánh số thứ tự, mã tham gia lớp mặc định **ẩn** (chỉ giáo viên bấm hiện khi cần), ghi danh hàng loạt hoặc tự nhập mã;
  - `CourseTemplate` (Khóa học mẫu) nhân bản nhanh sang nhiều lớp;
  - `CourseBuilder` kéo–thả (`Sortable.js`), cấu hình điều kiện tiên quyết (`Prerequisites`), khóa/mở học liệu, và nút **tạo mã QR trình chiếu trực tiếp** cho từng bài học/bài tập trong lớp.

### 1.2. Kho học liệu gốc (`Resource` / `ResourceVersion`) — 12 loại học liệu
Kho học liệu hỗ trợ tìm kiếm, lọc theo Loại/Môn/Khối/Chủ đề, **4 chế độ hiển thị** (*Phân trang*, *Xem toàn bộ*, *Nhóm theo Loại*, *Nhóm theo Môn/Khối*, *Nhóm theo Chủ đề*) với bảng căn cột tự động đồng đều, thống kê tham chiếu ngược (đang dùng ở bao nhiêu lớp/khóa), **Xem như Học sinh** (`Preview`) không ghi dữ liệu thật, và **Quản lý phiên bản** (xem lịch sử, so sánh, khôi phục phiên bản cũ).

| Mã Handler | Nhóm | Tên hiển thị | Tính năng chính |
| :--- | :--- | :--- | :--- |
| `vnoj_problem` | `oj` | Bài tập lập trình CSOJ (Problem) | Liên kết bài tập CSOJ qua **LMS Alias** độc lập; nộp bài & đồng bộ điểm ngay trong LMS mà không sửa bài gốc. |
| `vnoj_contest` | `oj` | Kỳ thi CSOJ (Contest) | Liên kết Contest CSOJ qua LMS Alias; lịch thi, đồng hồ & bảng xếp hạng riêng theo lớp. |
| `quiz` | `assessment` | Đề kiểm tra / Trắc nghiệm (CT 2018) | Phòng thi Online + Trộn đề giấy Word/PDF + Đồng bộ 1-1 mã đề + Phân tích khảo thí CTT. |
| `html_ai` | `interactive` | Học liệu tương tác HTML+JS (AI) | Chạy trong `iframe` sandbox cô lập (`postMessage`), tự đồng bộ điểm, hỗ trợ chế độ giữ nguyên giao diện kèm đáp án sau khi nộp bài. |
| `interactive_lesson` | `interactive` | Bài giảng / Demo tương tác (HTML AI & Markdown) | Slide bài giảng HTML+JS hoặc bài học Markdown+LaTeX; chỉ theo dõi **chuyên cần** (đã học & số phút online), không chấm điểm. |
| `doc_pdf` | `document` | Tài liệu PDF / Word / PPTX | Chuyển đổi LibreOffice headless (DOCX→PDF, PPTX→**Interactive SVG** giữ hiệu ứng/đa lớp + PDF dự phòng); trình chiếu Cinema thống nhất (cuộn liên tục / từng trang, zoom, sáng/tối, Fullscreen tự ẩn HUD), tùy chọn **cho phép/chặn tải về** & đo thời gian đọc. |
| `embed_url` | `general` | Nhúng liên kết ngoài (Zero-Code) | Nhúng an toàn GeoGebra, Desmos, Canva, H5P, Wordwall, YouTube, Google Form… |
| `assignment` | `assessment` | Bài tập nộp tệp / Dự án | Giao bài tự do/dự án (nộp tệp, văn bản Markdown hoặc liên kết), chấm tay hoặc chấm theo Rubric & Đánh giá chéo. |
| `web_project` | `assessment` | Bài tập Thiết kế Web (HTML/CSS/JS) | Giao diện Monaco Editor chia đôi (HTML + CSS + Live Preview Fullscreen), ảnh mẫu, Rubric, kho tài nguyên ảnh/âm thanh riêng biệt chống truy cập chéo, tùy chọn code mẫu (mặc định trống cho HS tự gõ), chia sẻ trưng bày lớp & chấm chéo. |
| `code_exercise` | `assessment` | Bài tập Lập trình nhanh (LMS IDE) | Đề bài ngắn gọn, chọn sẵn ngôn ngữ lập trình (Python, C++, Java, JS…), nạp test mẫu, chạy thử trên sandbox LMS IDE độc lập không cần đẩy lên judge CSOJ. |
| `english_speaking` | `assessment` | Bài thi / Luyện Nói (Tiếng Anh) | 4 chế độ (Bốc thăm / Chọn mã đề / Ghi âm trực tiếp có Gain & Khử nhiễu, Fullscreen, Dàn ý / Nộp file ghi âm ngoài) + Chấm Rubric. |
| `english_listening` | `assessment` | Bài thi / Luyện Nghe nhiều Part (Tiếng Anh) | Tải lên nhiều tệp nghe (MP3/WAV/M4A), kiểm soát chặt số lượt nghe bằng **Signed Playback Lease Token**, nhập nhanh câu hỏi qua Prompt AI & chấm tự động. |

### 1.3. Hệ thống Kiểm tra & Đánh giá chuẩn Chương trình GDPT 2018
- **Ngân hàng câu hỏi 6 dạng**:
  1. Trắc nghiệm nhiều lựa chọn (`mcq` — cố định nhãn `A. B. C. D.` khi trộn phương án);
  2. Trắc nghiệm Đúng/Sai 4 ý (`true_false` — hỗ trợ 4 thang điểm: BGD 2025 `0.1/0.25/0.5/1.0`, chia đều `25%`, tùy chỉnh 4 mức, hoặc cấu hình điểm riêng từng ý theo ma trận);
  3. Trả lời ngắn (`short_answer`);
  4. Tự luận (`essay` — hỗ trợ đính kèm tệp và chấm tay theo hướng dẫn chấm);
  5. Bài đọc hiểu Tiếng Anh (`reading_comprehension` — 1 đoạn văn kèm chuỗi câu hỏi con, cấu hình giữ nguyên trật tự hoặc hoán đổi);
  6. Câu hỏi chùm (`question_cluster` — 1 ngữ cảnh/dữ kiện chung cho nhiều câu hỏi).
- **Nhập câu hỏi & Tạo đề đa phương thức**:
  - Nhập hàng loạt từ **Excel / Word / JSON AI**;
  - **Ma trận đề CT 2018** (`ExamMatrix`): bốc câu hỏi tự động theo Chủ đề × Mức độ nhận thức (NB/TH/VD/VDC);
  - **Tạo đề trực tiếp từ Word / PDF / Ảnh bằng Prompt AI (`/lms/quizzes/ai-direct/`)**: sử dụng lược đồ `csoj_exam_v1`, hỗ trợ chọn từng câu để đưa ngay vào Ngân hàng câu hỏi hoặc giữ riêng cho đề đó (`Question.in_question_bank=False`) rồi đẩy vào ngân hàng sau mà không làm rác ngân hàng chung.
- **Phòng thi Online & Chế độ mã đề linh hoạt**:
  - Cấu hình hiển thị: *Tất cả trên 1 trang*, *Phân trang ($N$ câu/trang)*, *Từng câu*, *Theo nhóm/phần*;
  - Thanh điều hướng câu hỏi nhanh, đồng hồ cố định chuẩn giờ máy chủ (`Asia/Ho_Chi_Minh`), gắn cờ xem lại, tự động lưu bài (`autosave`), ẩn lịch sử các lần làm trước khi làm lại lần 2;
  - **3 chế độ Mã đề**:
    1. *Trộn ngẫu nhiên riêng* cho từng lượt làm bài;
    2. *Phát hành bộ Mã đề cố định* (tự sinh mã 3/4/5 ký tự);
    3. *Đồng bộ 1-1 theo Đợt trộn đề giấy đã lưu (`PaperExamBatch`)* — thí sinh thi Online/QR bốc ngẫu nhiên đúng trong tập mã đề giấy để gộp điểm và phân tích chung với bài thi giấy.
- **Xuất đề giấy Word (`.docx`) / PDF & Phân tích khảo thí (CTT)**:
  - Xuất đề thi giấy chuẩn thể thức Việt Nam (công thức Toán dạng **OMML native** trên Word, nhóm dòng trả lời ngắn, tiêu đề phần ghi tổng điểm, chân trang `Trang X/Y - Mã đề ZZZZ`, kết thúc `—————— HẾT ——————` canh giữa & 2 dòng ghi chú canh trái);
  - Xuất **Excel đáp án ánh xạ về đề gốc** và nạp lại bảng chấm trắc nghiệm Offline;
  - **Phân tích khảo thí lý thuyết cổ điển (CTT)**: tính Độ khó ($P$), Độ phân biệt ($D$), Hệ số tương quan câu–tổng ($r$), Độ tin cậy Cronbach's $\alpha$, phổ điểm theo Thông tư 22 — hỗ trợ **gộp chung dữ liệu Offline Excel + Online/QR**, và xuất **Báo cáo phân tích chuẩn Word (`.docx`)**.

### 1.4. Điều khiển thời gian trực tiếp, Chống gian lận & Chấm điểm
- **Thứ tự ưu tiên thời gian & Đồng bộ trực tiếp (`time_control`)**: Thống nhất quy tắc ưu tiên giữa Khóa học / Học liệu mở QR / Đề gốc; khi giáo viên gia hạn thời gian hoặc khóa bài, hệ thống tự động đồng bộ xuống đồng hồ học sinh mà không cần tải lại trang.
- **Quản lý bài làm & Rà soát/Chấm lại**: Giao diện quản lý bài nộp gọn gàng (ẩn phần xem trước đề khi chấm), cho phép **rà soát & chấm lại điểm**, **xóa bài làm** để học sinh làm lại, và **xóa cảnh báo vi phạm** khi xác nhận lỗi kỹ thuật.
- **Học liệu mở & QR (`OpenAccessShare`)**: Chia sẻ nhanh mọi học liệu/đề kiểm tra qua mã QR hoặc đường dẫn ngắn (`/lms/open/<slug>/`), tự động kiểm soát chính sách công bố điểm/đáp án (4 mức: *Ẩn hoàn toàn*, *Chỉ hiện điểm*, *Hiện điểm + bài đã làm*, *Hiện đầy đủ đáp án & lời giải*) và quyền tải tệp.
- **Chia nhóm & Bài tập nhóm**: Chia nhóm tự động tại lớp (dán danh sách hoặc lấy từ lớp học, loại trừ học sinh vắng, lưu lịch sử), gắn kết trực tiếp với bài tập nhóm — 1 thành viên đại diện nộp bài, giáo viên hậu kiểm & chấm điểm nhóm rồi đồng bộ điểm và quyền xem bài cho toàn bộ thành viên.
- **Rubric & Chấm chéo ẩn danh**: Bộ tiêu chí Rubric tái sử dụng, phân công chấm chéo ẩn danh giữa học sinh với thống kê độ lệch điểm.
- **Sổ điểm (`Gradebook`) & Trung tâm Nhập/Xuất dữ liệu**: Tổng hợp điểm theo lớp, xuất Excel an toàn (chống Excel Formula Injection), sao lưu/khôi phục danh mục & học liệu qua JSON/Excel.
- **Quản lý Prompt AI (`/lms/ai-prompts/`)**: 9 bộ Prompt chuẩn tích hợp sẵn (`html_ai_resource`, `qbank_convert_json`, `qbank_generate_matrix`, `quiz_direct_from_file`, `data_exchange_master`, `english_speaking_prompts`, `english_listening_json`, `web_project_create`, `interactive_lesson_create`) cùng gợi ý theo từng bảng dữ liệu, cho phép giáo viên chỉnh sửa và khôi phục mặc định.
- **Google AI Studio Gateway (`/lms/ai-gateway/`, giao thức `csoj_ai_v1`)**: Nền tảng kết nối trực tiếp Gemini API (`google-genai >= 3.8.0`) với **cơ chế cách ly API Key nghiêm ngặt theo từng tài khoản** (`UserAiApiKey`, mã hóa Fernet riêng biệt, mặc định `private` — chỉ chia sẻ khi chủ khóa cho phép rõ ràng theo Người / Nhóm / Lớp học, ghi vết `key_owner` trên `AiRequestLog`), hỗ trợ **Model-Force theo từng chức năng** kèm nút **Làm mới danh sách Model trực tiếp từ Google AI Studio** (`client.models.list()`), và thư viện giao thức mở rộng động (`@register_ai_task`, `dispatch_ai_request(AIRequest(...))`) tích hợp sẵn 4 tác vụ nền: **OCR Hình ảnh** (`ocr_image`), **Chuyển âm thanh thành văn bản** (`transcribe_audio`), **Đánh giá bài Nói** (`evaluate_speaking`), và **Gemini TTS** (`text_to_speech`).

---

## 2. Kiến trúc Bảo mật & Chống gian lận

Hệ thống đã được kiểm toán và gia cố toàn diện (được bảo vệ bởi bộ kiểm thử `test_phase7_security.py` và `test_phase21_security_hardening.py`):

1. **Cô lập tệp riêng tư ngoài `MEDIA_ROOT`**: Toàn bộ tệp HTML AI, tài liệu PDF/PPTX, tệp nộp bài và bài ghi âm lưu tại `LMS_PRIVATE_STORAGE_ROOT`, chỉ phân phối qua `/lms/secure/...` sau khi kiểm tra RBAC; tệp HTML AI luôn gắn `Content-Security-Policy: sandbox allow-scripts allow-forms;`.
2. **Khóa chấm điểm phía Client (`CRITICAL-01`)**: Chỉ loại `html_ai` mới được phép gửi điểm qua API `submit_attempt`; các loại chấm server-side (`quiz`, `english_listening`, `assignment`, `web_project`, `code_exercise`…) bị từ chối ghi đè điểm từ client. Đồng thời tự động gắn cờ nghi vấn (`item_score_mismatch`) nếu tổng điểm từng câu của `html_ai` không khớp tổng điểm gửi lên.
3. **Bảo mật bài thi Nghe & Giới hạn lượt nghe (`HIGH-01`, `HIGH-02`)**: Máy chủ khóa quyền truy cập âm thanh khi phiên thi đã nộp/hết giờ/bị khóa; mỗi lượt phát hợp lệ bắt buộc có **Signed Playback Lease Token** cấp bởi server để chống tải trực tiếp hoặc vượt quá `max_plays`.
4. **Chống Race Condition & Double Submit (`MEDIUM-01`)**: Các thao tác nộp bài và chấm điểm sử dụng giao dịch nguyên tử với `select_for_update()`.
5. **Chống gian lận phiên thi & Back-button (`anti_cheat`)**:
   - Xác thực `attempt_token` gắn chặt từng phiên làm bài cho cả báo cáo vi phạm và nộp bài;
   - Gắn header `Cache-Control: no-store, no-cache, must-revalidate` để học sinh bấm nút **Back** trên trình duyệt sau khi nộp bài không bao giờ thấy lại đề thi;
   - Đồng bộ hành vi Fullscreen ổn định trên cả máy tính và điện thoại (Classroom & QR), tự thoát Fullscreen khi nộp bài xong.
6. **Chống lỗi Open Redirect & Excel Formula Injection (`MEDIUM-03`, `LOW-02`)**: Kiểm tra an toàn tham số `next` (`_safe_lms_next`) và tự động vô hiệu hóa các ký tự đầu công thức (`=`, `+`, `-`, `@`) khi xuất sổ điểm Excel.
7. **Cô lập Sandbox LMS IDE (`code_runner`)**: Trình biên soạn Monaco chỉ chạy trên trình duyệt; tác vụ chạy thử code của `code_exercise` thực thi trong Celery worker có giới hạn thời gian (`soft_time_limit=22s`), thư mục tạm cô lập và kiểm soát tài nguyên.

---

## 3. Cấu trúc thư mục

```text
OJ/
├── csoj_urls.py                    # Root URLConf mở rộng từ dmoj.urls (Zero-Touch Core)
├── lms/
│   ├── models/                     # 11 nhóm model (library, course, quiz, assessment, open_access,
│   │                               # organization, teaching, ide, prompts, alias, web_project)
│   ├── resources/
│   │   ├── base.py                 # BaseResourceHandler
│   │   ├── registry.py             # @register_handler & autodiscover_handlers()
│   │   └── handlers/               # 12 plugin học liệu
│   ├── services/                   # 30+ service (scoring, paper_exam, exam_psychometrics,
│   │                               # ai_prompts, ai_question_import, anti_cheat, time_control,
│   │                               # group_tasks, peer_review, rubric_matrix, code_runner,
│   │                               # markdown_render, math_export, open_access, judge_alias,
│   │                               # data_exchange/, storage, submission_preview, ...)
│   ├── views/                      # 25 module view theo miền nghiệp vụ
│   ├── management/commands/
│   │   ├── lms_setup.py            # Khởi tạo NavigationBar, Môn học, Nhóm Giáo viên LMS
│   │   └── lms_reconvert_docs.py   # Chuyển đổi lại DOCX/PPTX sang PDF & Interactive SVG
│   ├── migrations/                 # 0001_initial .. 0018_question_in_question_bank
│   ├── static/lms/
│   │   ├── css/ & js/              # Giao diện Sáng/Tối, Cinema PDF/PPTX, Exam Room, Monaco
│   │   └── vendor/                 # Cục bộ không cần CDN: htmx, Sortable, pdfjs, monaco
│   ├── tasks.py                    # Celery tasks: convert_office_to_pdf, run_ide_code,
│   │                               # finalize_expired_quiz_attempts
│   ├── tests/                      # 21 bộ kiểm thử (test_phase1 .. test_phase21_security_hardening)
│   └── urls.py                     # Định tuyến toàn bộ /lms/
└── lms_templates/lms/              # 111 template kế thừa giao diện CSOJ
```

---

## 4. Cài đặt & Triển khai Production

### 4.1. Cấu hình `dmoj/local_settings.py`
Nối đoạn cấu hình sau vào **cuối tệp** `dmoj/local_settings.py`:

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

# QUAN TRỌNG: Thư mục lưu học liệu riêng tư PHẢI nằm ngoài MEDIA_ROOT
# để Nginx không bao giờ phục vụ trực tiếp tệp .html/.pdf chưa qua kiểm tra RBAC.
LMS_PRIVATE_STORAGE_ROOT = os.path.join(os.path.dirname(MEDIA_ROOT), 'lms_private')
LMS_TEACHER_DISPLAY_RANKS = ('teacher', 'staff', 'admin')

# === Tối ưu hiệu năng & Chịu tải cao (Zero-Touch Core) ===
# 1. Session đọc nhanh qua Redis, lưu bền vững xuống MariaDB
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
# 2. Tái sử dụng kết nối MariaDB 60 giây (đảm bảo max_connections >= 150)
if 'default' in DATABASES:
    DATABASES['default']['CONN_MAX_AGE'] = 60
# 3. Đẩy việc truyền tệp riêng tư (PDF/PPTX/MP3/ZIP) sang Nginx X-Accel-Redirect
#    (chỉ bật True sau khi đã thêm block `location /_lms_internal/` vào Nginx)
LMS_USE_X_ACCEL_REDIRECT = False
LMS_X_ACCEL_PREFIX = '/_lms_internal'
# 4. Tách hàng đợi Celery nặng/nhẹ (chỉ bật True khi đã chạy worker với `-Q celery,lms_fast,lms_heavy`)
LMS_CELERY_DEDICATED_QUEUES = False
if LMS_CELERY_DEDICATED_QUEUES:
    CELERY_TASK_ROUTES = {
        **globals().get('CELERY_TASK_ROUTES', {}),
        'lms.convert_office_to_pdf': {'queue': 'lms_heavy'},
        'lms.run_ide_code': {'queue': 'lms_fast'},
        'lms.finalize_expired_quiz_attempts': {'queue': 'lms_fast'},
    }
```

> **Lưu ý Nginx (`X-Accel-Redirect`)**: Đảm bảo Nginx phục vụ `MEDIA_ROOT` cho ảnh tải lên nhưng **tuyệt đối không** alias trực tiếp `LMS_PRIVATE_STORAGE_ROOT` ra public URL. Để bật chế độ tăng tốc truyền tệp (`LMS_USE_X_ACCEL_REDIRECT = True`), thêm block `internal;` sau vào `server { ... }` của Nginx rồi chạy `sudo nginx -t && sudo systemctl reload nginx`:
> ```nginx
> location /_lms_internal/ {
>     internal;
>     alias /path/to/lms_private/;   # Phải khớp chính xác LMS_PRIVATE_STORAGE_ROOT (có dấu / cuối)
> }
> ```
> Toàn bộ kiểm tra RBAC, Signed Playback Lease Token (bài Nghe), `Content-Security-Policy: sandbox` và `Cache-Control: no-store` vẫn do Django thực thi trước khi trả header `X-Accel-Redirect`; Nginx chỉ đảm nhiệm truyền byte/HTTP Range ở tầng C để giải phóng worker Python.

### 4.2. Cơ chế giảm tải tích hợp sẵn trong mã nguồn LMS
- **Dirty-Check Autosave**: Phòng thi Classroom và Open QR chỉ gửi `POST autosave` khi đáp án thực sự thay đổi (debounce 1.5s) hoặc tự thử lại sau lỗi mạng; chu kỳ dự phòng giãn lên 45–50s có độ trễ ngẫu nhiên.
- **Adaptive Jittered Polling & Timeout Submit Jitter**: Đồng hồ đồng bộ máy chủ tự điều chỉnh chu kỳ (30–35s bình thường, 10–13s trong 90 giây cuối) kèm jitter chống sóng xung kích (thundering herd); khi hết giờ `00:00`, lệnh tự nộp bài được rải ngẫu nhiên trong 0–2.5s (nằm trong grace window server) để tránh nghẽn khóa DB.
- **LRU Cache cho Markdown + LaTeX (`render_lms_markdown`)**: Bộ đệm nội dung theo chuỗi đầu vào (`maxsize=2048`) giảm ~99% CPU biên dịch Markdown/Pygments/Bleach khi hàng trăm học sinh mở cùng một đề thi.
- **Tách hàng đợi Celery khuyến nghị (trên máy 8 GB RAM)**:
  ```bash
  # Worker nhanh cho CSOJ gốc + chạy thử LMS IDE + khóa đề hết giờ
  celery -A dmoj_celery worker -Q celery,lms_fast -c 4 -n fast@%h
  # Worker nặng riêng cho LibreOffice chuyển đổi PPTX/DOCX (giới hạn RAM)
  celery -A dmoj_celery worker -Q lms_heavy -c 2 --max-tasks-per-child=20 -n heavy@%h
  ```

### 4.3. Phụ thuộc hệ thống & Python
```bash
# Trong virtualenv CSOJ (ví dụ: /home/diepbinh/vnojsite)
pip install openpyxl python-docx bleach lxml markdown pygments

# LibreOffice Headless & Poppler (chuyển DOCX->PDF, PPTX->Interactive SVG/PDF)
sudo apt-get update
sudo apt-get install -y libreoffice-writer libreoffice-impress poppler-utils
```

### 4.4. Migrate, Khởi tạo & Đồng bộ Static
> Luôn sao lưu cơ sở dữ liệu trước khi migrate trên production:
> ```bash
> mysqldump -u <db_user> -p --single-transaction <db_name> > ~/csoj_pre_lms_$(date +%Y%m%d_%H%M%S).sql
> ```

```bash
python manage.py check
python manage.py migrate lms
python manage.py lms_setup --teacher-group "Giáo viên LMS"
python manage.py collectstatic --noinput

# Tùy chọn: chuyển đổi lại toàn bộ file PPTX/DOCX cũ sang Interactive SVG / PDF
python manage.py lms_reconvert_docs
```

Lệnh `lms_setup` (idempotent) tự động:
1. Khởi tạo danh mục Môn học mặc định (`TIN`, `CP`, `TOAN`, `LY`, `HOA`, `ANH`);
2. Thêm mục **"Khóa học"** (`/lms/`) vào `judge.NavigationBar` mà không sửa `base.html`;
3. Tạo/đồng bộ nhóm quyền **`Giáo viên LMS`** với đúng 2 quyền `lms.create_course`, `lms.manage_library` (tách biệt với quyền quản trị bài tập của `Giáo viên CSOJ`).

### 4.5. Chạy bộ kiểm thử tự động & Kiểm thử chịu tải (Load Test)
Tất cả 21 pha kiểm thử chạy trên SQLite in-memory, an toàn tuyệt đối với CSDL thật:

```bash
python manage.py test lms --settings=lms.tests.settings_test -v 2
```

Để đánh giá khả năng chịu tải thực tế khi nhiều học sinh mở đề, autosave, đồng bộ giờ và **nộp bài đồng loạt (`--burst-submit`)** (tự động tạo dữ liệu ảo và **tự xóa sạch** sau khi đo xong):

```bash
# Kiểm thử thực tế xuyên qua Nginx + uWSGI + MariaDB + Redis (100 học sinh, 40 luồng đồng thời)
python manage.py lms_loadtest --base-url https://csoj.edu.vn --scenario classroom_quiz --users 100 --concurrency 40 --burst-submit

# Kiểm thử kịch bản QR Mở (150 học sinh, 50 luồng đồng thời)
python manage.py lms_loadtest --base-url https://csoj.edu.vn --scenario open_quiz --users 150 --concurrency 50 --burst-submit
```

---

## 5. Đặc tả giao thức `postMessage` cho Học liệu HTML+JS (`html_ai`)

Mọi học liệu `html_ai` chạy cô lập trong `<iframe sandbox="allow-scripts allow-forms">` (opaque origin `null`).

1. **LMS Shell → Iframe (khởi tạo sau `iframe.onload`)**:
   ```json
   {
     "type": "CSOJ_LMS_INIT",
     "attemptToken": "<token_phien_server>",
     "maxScore": 10,
     "savedState": null
   }
   ```
2. **Iframe → LMS Shell (nộp kết quả — không tự tạo đồng hồ đếm ngược riêng, dùng đồng hồ chung của LMS)**:
   ```json
   {
     "type": "CSOJ_LMS_SUBMIT",
     "score": 8.5,
     "maxScore": 10,
     "answers": { "q1": "A" },
     "detail": {
       "summary": "Đúng 17/20 câu",
       "items": [
         { "id": "q1", "label": "Câu 1", "student_answer": "A", "correct_answer": "A", "is_correct": true, "score": 0.5, "max_score": 0.5 }
       ]
     }
   }
   ```
3. **LMS Shell → Iframe (hết giờ máy chủ tự thu bài)**:
   ```json
   { "type": "CSOJ_LMS_FORCE_SUBMIT", "reason": "timeout" }
   ```
4. **Iframe → LMS Shell (lưu tiến độ / lưu nháp thay cho `localStorage`)**:
   ```json
   { "type": "CSOJ_LMS_PROGRESS", "progressPct": 60 }
   { "type": "CSOJ_LMS_SAVE_STATE", "state": { "currentStep": 3 } }
   ```
5. **LMS Shell → Iframe (xác nhận đã lưu thành công)**:
   ```json
   { "type": "CSOJ_LMS_SUBMIT_ACK", "ok": true, "result": { "score": "8.50", "max_score": "10.00" } }
   ```
6. **Metadata tự động (`csoj-manifest`)** đặt trong `<head>` của file `.html` hoặc file `manifest.json` trong gói `.zip`:
   ```html
   <script type="application/json" id="csoj-manifest">
   {
     "title": "Mô phỏng Thuật toán Sắp xếp nổi bọt",
     "max_score": 10,
     "suggested_minutes": 15,
     "grade": 10,
     "tags": ["Tin học 10", "Sắp xếp", "CT2018"]
   }
   </script>
   ```
   > Prompt chuẩn mới nhất cho `html_ai` (và 8 loại AI workflow khác) luôn được quản lý và sao chép trực tiếp tại giao diện **`/lms/ai-prompts/`**.

---

## 6. Mở rộng thêm `BaseResourceHandler` mới (4 bước)

1. Tạo file mới trong `lms/resources/handlers/` (ví dụ `video_lesson.py`).
2. Kế thừa `BaseResourceHandler` và gắn decorator `@register_handler` (khai báo `code`, `label`, `category`, `icon`, `color`, `get_form_class()`, `on_save()`, `render_player()`).
3. Tạo template player tại `lms_templates/lms/players/<code_name>.html` kế thừa `{% extends "lms/players/base_shell.html" %}`.
4. Khởi động lại Django: `lms/apps.py` tự động gọi `autodiscover_handlers()`, loại học liệu mới sẽ xuất hiện ngay trong Kho học liệu, Course Builder và Học liệu mở QR.

---

## 7. Quy trình cập nhật từ upstream `VNOI-Admin/OJ`

```bash
git fetch upstream
git checkout master && git merge --ff-only upstream/master
git checkout csoj && git merge master
git checkout feature/csoj-lms && git merge csoj

python manage.py check
python manage.py migrate
python manage.py test lms --settings=lms.tests.settings_test
```
