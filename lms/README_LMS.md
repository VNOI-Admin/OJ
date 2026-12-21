# CSOJ LMS — Hệ thống Quản lý Học tập Tích hợp VNOI/DMOJ (Zero-Touch Core)

Ứng dụng Django độc lập `lms` nâng cấp CSOJ (chạy trên mã nguồn `VNOI-Admin/OJ`) thành hệ thống LMS hoàn chỉnh có:
- **Kiến trúc 2 tầng** (Kho học liệu gốc `Resource`/`ResourceVersion` bất biến + Ngữ cảnh giao bài `CourseItem` khóa phiên bản).
- **Plugin Registry mở rộng động** (`BaseResourceHandler`, 7 loại học liệu sẵn có: `vnoj_contest`, `vnoj_problem`, `html_ai`, `doc_pdf`, `quiz`, `embed_url`, `assignment`).
- **Tổ chức chuẩn trường học VN**: Phân quyền Giáo viên 2 tầng, `Department` (Tổ chuyên môn cô lập khỏi học sinh), `Subject` + `Topic` theo khối CT 2018.
- **Zero-Touch Core**: Không chỉnh sửa bất kỳ tệp nào trong `judge/`, `dmoj/settings.py`, `dmoj/urls.py` hay `templates/base.html`.

---

## 1. Cấu hình triển khai trên Production (`dmoj/local_settings.py`)

Nối (append) đoạn cấu hình sau vào **cuối tệp** `dmoj/local_settings.py` (không ghi đè `INSTALLED_APPS` hoặc `TEMPLATES` cũ):

```python
# === CSOJ LMS (Zero-Touch Core Integration) ===
if 'lms' not in INSTALLED_APPS:
    INSTALLED_APPS = tuple(INSTALLED_APPS) + ('lms',)

ROOT_URLCONF = 'csoj_urls'

_LMS_TEMPLATE_DIR = os.path.join(BASE_DIR, 'lms_templates')
for _tpl in TEMPLATES:
    if _LMS_TEMPLATE_DIR not in _tpl['DIRS']:
        _tpl['DIRS'] = [_LMS_TEMPLATE_DIR] + list(_tpl['DIRS'])

# QUAN TRỌNG: Thư mục lưu học liệu HTML AI / tài liệu riêng tư PHẢI nằm ngoài MEDIA_ROOT
# để Nginx không bao giờ phục vụ raw file .html cùng origin với CSOJ.
LMS_PRIVATE_STORAGE_ROOT = os.path.join(os.path.dirname(MEDIA_ROOT), 'lms_private')
LMS_TEACHER_DISPLAY_RANKS = ('teacher', 'staff', 'admin')
```

### Khuyến nghị bảo mật Nginx
Đảm bảo Nginx **không** alias trực tiếp thư mục `LMS_PRIVATE_STORAGE_ROOT` ra public URL; mọi tệp HTML AI, PDF, tệp nộp bài đều đi qua view Django `/lms/secure/...` đã kiểm tra RBAC và gắn header `Content-Security-Policy: sandbox allow-scripts allow-forms;`.

---

## 2. Cài đặt phụ thuộc & Khởi tạo dữ liệu

### 2.1. Gói Python & LibreOffice (cho Celery Worker)
```bash
# Trong virtualenv của CSOJ (ví dụ: /home/diepbinh/vnojsite)
pip install openpyxl python-docx bleach

# Cài LibreOffice Headless trên server chạy Celery worker (chuyển DOCX/PPTX -> PDF)
sudo apt-get update
sudo apt-get install -y libreoffice-writer libreoffice-impress poppler-utils
```

### 2.2. Thư viện Frontend tĩnh (độc lập CDN, chạy ổn định cả mạng LAN)
Đã được đóng gói sẵn trong `lms/static/lms/vendor/`:
- `htmx.min.js`
- `Sortable.min.js`
- `pdfjs/pdf.min.js` & `pdfjs/pdf.worker.min.js`

### 2.3. Chạy Migration, Collectstatic & Khởi tạo LMS
> **Lưu ý**: Luôn sao lưu CSDL trước khi migrate trên production:
> ```bash
> mysqldump -u <db_user> -p --single-transaction <db_name> > ~/csoj_pre_lms_$(date +%Y%m%d_%H%M%S).sql
> ```

```bash
python manage.py check
python manage.py migrate lms
python manage.py lms_setup --teacher-group "Giáo viên NTMK"
python manage.py collectstatic --noinput
```
Lệnh `lms_setup` (idempotent) sẽ:
1. Khởi tạo danh mục Môn học mặc định (`TIN`, `CP`, `TOAN`, `LY`, `HOA`, `ANH`).
2. Thêm mục **"Khóa học"** (`/lms/`) vào `judge.NavigationBar` mà không sửa `base.html`.
3. Cấp quyền `lms.create_course`, `lms.manage_library` cho nhóm giáo viên được chỉ định.

### 2.4. Kiểm thử tự động (chạy trên SQLite in-memory, an toàn tuyệt đối với DB thật)
```bash
python manage.py test lms --settings=lms.tests.settings_test -v 2
```

---

## 3. Đặc tả giao thức `postMessage` cho Học liệu HTML+JS (AI tạo)

Mọi học liệu `html_ai` chạy cô lập trong `<iframe sandbox="allow-scripts allow-forms">` với `Content-Security-Policy: sandbox allow-scripts allow-forms;` (opaque origin `null`, không thể đọc cookie/session CSOJ).

### 3.1. Các sự kiện chuẩn hóa
1. **LMS Shell → Iframe (ngay sau `iframe.onload`)**:
   ```json
   {
     "type": "CSOJ_LMS_INIT",
     "attemptToken": "<token_phien_server>",
     "maxScore": 10,
     "savedState": null
   }
   ```
2. **Iframe → LMS Shell (Nộp điểm cuối cùng — hỗ trợ dữ liệu chi tiết phong phú)**:
   ```json
   {
     "type": "CSOJ_LMS_SUBMIT",
     "score": 8.5,
     "maxScore": 10,
     "answers": { "q1": "A", "step2": 42 },
     "detail": {
       "summary": "Đúng 17/20 câu",
       "total_questions": 20,
       "correct_count": 17,
       "wrong_count": 3,
       "accuracy_pct": 85,
       "hints_used": 1,
       "time_spent_sec": 420,
       "auto_submitted": false,
       "items": [
         { "id": "q1", "label": "Câu 1", "student_answer": "A", "correct_answer": "A", "is_correct": true, "score": 0.5, "max_score": 0.5, "time_sec": 12 }
       ]
     }
   }
   ```
   - LMS Shell kiểm tra `event.source === iframe.contentWindow`, gửi kèm `attemptToken` lên `POST /lms/api/attempt/<id>/submit/`.
   - Server kiểm tra lại: `0 <= score <= maxScore`, phiên chưa bị khóa, chưa hết giờ theo đồng hồ server, tự tính `server_elapsed_seconds` & `violation_count`, và gắn cờ `suspicious_speed` nếu nộp `< 3 giây`.
3. **LMS Shell → Iframe (Hết giờ máy chủ thu bài tự động)**:
   ```json
   { "type": "CSOJ_LMS_FORCE_SUBMIT", "reason": "timeout" }
   ```
4. **Iframe → LMS Shell (Lưu tiến độ / Lưu nháp thay cho `localStorage`)**:
   ```json
   { "type": "CSOJ_LMS_PROGRESS", "progressPct": 60 }
   ```
   ```json
   { "type": "CSOJ_LMS_SAVE_STATE", "state": { "currentStep": 3, "inputs": {} } }
   ```
5. **LMS Shell → Iframe (Xác nhận đã lưu thành công)**:
   ```json
   { "type": "CSOJ_LMS_SUBMIT_ACK", "ok": true, "result": { "score": "8.50", "max_score": "10.00" } }
   ```

### 3.2. Metadata tự động (`csoj-manifest`)
Đặt tệp `manifest.json` trong gói `.zip` **hoặc** nhúng trực tiếp trong `<head>` của file `.html`:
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

### 3.3. Mẫu Prompt chuẩn dán vào AI để tạo học liệu HTML+JS tương thích CSOJ LMS

```text
Hãy tạo cho tôi một bài tập/mô phỏng tương tác hoàn chỉnh bằng HTML + CSS + JavaScript trong DUY NHẤT 1 tệp `index.html` (không dùng thư viện CDN ngoài, tự viết CSS/JS thuần) về chủ đề: [ĐIỀN CHỦ ĐỀ BÀI HỌC TẠI ĐÂY].

YÊU CẦU TƯƠNG THÍCH BẮT BUỘC VỚI CSOJ LMS:
1. Nhúng thẻ metadata trong <head>:
   <script type="application/json" id="csoj-manifest">
   {"title": "[Tên bài]", "max_score": 10, "suggested_minutes": 15, "grade": 10, "tags": ["CT2018"]}
   </script>
2. Không dùng `localStorage`, `sessionStorage`, `window.alert()`, `window.confirm()` (vì chạy trong iframe sandbox). Dùng biến JS nội bộ và hiển thị thông báo trực tiếp trên giao diện.
3. Lắng nghe sự kiện khởi tạo từ LMS:
   window.addEventListener('message', (e) => {
     if (e.data && e.data.type === 'CSOJ_LMS_INIT' && e.data.savedState) {
       // Khôi phục trạng thái nếu có
     }
     if (e.data && e.data.type === 'CSOJ_LMS_SUBMIT_ACK' && e.data.ok) {
       // Hiển thị đã nộp điểm thành công lên giao diện
     }
   });
4. Khi học sinh bấm nút "Nộp kết quả", gửi đúng chuẩn:
   window.parent.postMessage({
     type: 'CSOJ_LMS_SUBMIT',
     score: earnedScore,     // số thực trong [0, maxScore]
     maxScore: 10,
     answers: userAnswersObj,
     detail: { summary: '...' }
   }, '*');
5. Giao diện đẹp, responsive, hỗ trợ tiếng Việt có dấu rõ ràng, có hướng dẫn từng bước và phản hồi trực quan.
```

---

## 4. Hướng dẫn 4 bước tạo một `BaseResourceHandler` mới (mở rộng dạng học liệu)

Không cần sửa lõi VNOI hay lõi LMS — chỉ cần thêm 1 file handler + 1 template player:

1. **Tạo file mới** trong `lms/resources/handlers/` (ví dụ `lms/resources/handlers/video_lesson.py`).
2. **Khai báo Form & kế thừa `BaseResourceHandler`** với decorator `@register_handler`:
   ```python
   from django import forms
   from django.shortcuts import render
   from lms.resources.base import BaseResourceHandler
   from lms.resources.registry import register_handler

   class VideoLessonForm(forms.Form):
       video_url = forms.URLField(label='Đường dẫn Video (MP4/YouTube)')

   @register_handler
   class VideoLessonHandler(BaseResourceHandler):
       code = 'video_lesson'
       label = 'Bài giảng Video'
       description = 'Video bài giảng có theo dõi tiến độ xem.'
       category = 'interactive'
       icon = 'fa-play-circle'
       color = '#e11d48'

       supports_timer = False
       supports_anti_cheat = False
       supports_auto_grade = True
       supports_reading_track = False

       def get_form_class(self):
           return VideoLessonForm

       def on_save(self, resource, cleaned_data, uploaded_files=None, user=None):
           return resource.create_new_version(
               payload={'video_url': cleaned_data['video_url']},
               changelog='Cập nhật video bài giảng',
               created_by=getattr(user, 'profile', None),
           )

       def render_player(self, request, course_item, attempt=None, extra_context=None):
           return render(request, 'lms/players/video_lesson.html', {
               'title': course_item.display_title,
               'course_item': course_item,
               'classroom': course_item.classroom,
               'handler': self,
               'item_config': course_item.config or {},
           })
   ```
3. **Tạo template player** tại `lms_templates/lms/players/video_lesson.html` kế thừa `{% extends "lms/players/base_shell.html" %}`.
4. **Khởi động lại Django**: `lms/apps.py` tự động gọi `autodiscover_handlers()` → loại học liệu mới lập tức xuất hiện trong Kho học liệu, Picker của Course Builder và Slide-over Config Panel!

---

## 5. Quy trình `git pull` cập nhật từ `VNOI-Admin/OJ` (không xung đột)

```bash
# 1. Cập nhật nhánh master sạch từ upstream VNOI-Admin/OJ
git fetch upstream
git checkout master
git merge --ff-only upstream/master

# 2. Cập nhật nhánh csoj (nếu đang dùng csoj làm nền CSOJ)
git checkout csoj
git merge master

# 3. Hợp nhất lên nhánh LMS (chỉ toàn file trong lms/, lms_templates/, csoj_urls.py -> hầu như 0 xung đột)
git checkout feature/csoj-lms
git merge csoj

# 4. Kiểm tra lại sau khi merge
python manage.py check
python manage.py migrate
python manage.py test lms --settings=lms.tests.settings_test
```
