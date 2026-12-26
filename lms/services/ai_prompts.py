"""Central AI Prompt Template registry, safe {{var}} renderer, seeding & Super Admin reset service."""

import re

from django.db import OperationalError, ProgrammingError

_PLACEHOLDER_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')

DEFAULT_HTML_AI_TEMPLATE = """Hãy tạo cho tôi một bài tập / mô phỏng tương tác hoàn chỉnh bằng HTML + CSS + JavaScript thuần (KHÔNG dùng CDN bên ngoài, chạy offline tốt trên mạng LAN) theo đúng thông số sau:
- Môn học: {{subject}}
- Đối tượng: {{grade}}
{{topic_line}}
- Tên bài học: {{title}}
{{desc_line}}
- Thang điểm tối đa: {{max_score}} điểm
- Thời gian dự kiến: {{duration_text}}
{{extra_note_line}}

=== 1. ĐÓNG GÓI & HÌNH ẢNH ===
- Xuất ra 1 tệp `index.html` hoàn chỉnh (hoặc gói `.zip` chứa `index.html` và thư mục `images/` nếu có ảnh rời).
- Nếu có ảnh minh họa cục bộ, dùng đường dẫn tương đối như `images/hinh1.png` (khi nén `.zip` tải lên CSOJ LMS, hệ thống sẽ tự động lưu ảnh lên server và tự chèn lại đường dẫn mới vào HTML/CSS/JS).
- Nhúng metadata trong thẻ <head>:
  <script type="application/json" id="csoj-manifest">
  {{manifest_json}}
  </script>

=== 2. GIAO DIỆN LINH HOẠT: VỪA LÀM TỐT TRÊN MÁY TÍNH (PC) VÀ ĐIỆN THOẠI (MOBILE) ===
- Bắt buộc khai báo `<meta name="viewport" content="width=device-width, initial-scale=1.0">` và `box-sizing: border-box;`.
- Trên Máy tính (PC / Laptop{{fullscreen_note}}): bố cục rộng thoáng (2 cột nếu phù hợp), tận dụng tốt không gian ngang, hỗ trợ cả chuột và bàn phím.
- Trên Điện thoại & Máy tính bảng (màn hình 360px–768px, xoay dọc và ngang): tự động chuyển sang bố cục 1 cột linh hoạt, TUYỆT ĐỐI KHÔNG cuộn ngang (`overflow-x: hidden`), chữ dễ đọc (tối thiểu 15px–16px), các nút bấm/ô chọn có vùng chạm tối thiểu `44×44px` với khoảng cách thoáng để bấm chính xác bằng ngón tay.
- Nếu có thao tác kéo-thả (drag & drop): phải hỗ trợ cảm ứng trên điện thoại (dùng Pointer Events hoặc cung cấp thêm chế độ Chạm để chọn → Chạm để đặt thay thế kéo-thả).

=== 3. CÔNG THỨC TOÁN / LATEX (OFFLINE LAN — KHÔNG DÙNG CDN NGOÀI) ===
- Nếu bài học có công thức Toán / Lý / Hóa / Tin học, viết bằng **LaTeX chuẩn AMS**: inline `$...$` (hoặc `\\(...\\)`), block `$$...$$` (hoặc `\\[...\\]`), môi trường `\\begin{cases}...\\end{cases}`, `\\begin{pmatrix}...\\end{pmatrix}`.
- Với ký hiệu tiền tệ, viết `\\$100` hoặc `100 USD` (tránh để hai dấu `$` tiền tệ trên cùng dòng).
- **TUYỆT ĐỐI KHÔNG** nhúng `<script>` / `<link>` CDN bên ngoài (như `cdn.jsdelivr.net`, `unpkg.com`, `cdnjs` cho MathJax/KaTeX) vì CSP sandbox chặn toàn bộ domain ngoài và trường học có thể chạy mạng LAN offline. Máy chủ CSOJ LMS sẽ **tự động nạp MathJax 3 cục bộ** khi phát hiện công thức trong tệp HTML.
- Mỗi khi JavaScript cập nhật DOM động (chuyển câu hỏi, hiện gợi ý, hiển thị lời giải trong `CSOJ_LMS_REVIEW`), hãy gọi an toàn để dựng lại công thức tức thì:
  `if (window.MathJax && window.MathJax.typesetPromise) { window.MathJax.typesetPromise([containerEl]).catch(function () {}); }`
- KHÔNG dùng các macro LaTeX bị chặn bảo mật (`\\def`, `\\newcommand`, `\\href{javascript:...}`, `\\style`, `\\cssId`, `\\input`, `\\write18`, `\\require`).

=== 4. SANDBOX, ĐỒNG HỒ LMS DUY NHẤT & BẢO MẬT ĐÁP ÁN ===
- KHÔNG dùng `localStorage`, `sessionStorage`, `window.alert()`, `window.confirm()`, `window.prompt()` (vì chạy trong iframe sandbox cô lập). Hiển thị mọi thông báo trực tiếp trên giao diện.
- **TUYỆT ĐỐI KHÔNG TẠO ĐỒNG HỒ ĐẾM NGƯỢC TRONG HTML (BẮT BUỘC)**:
  + **KHÔNG** vẽ, **KHÔNG** hiển thị bất kỳ đồng hồ đếm ngược, thanh thời gian, hay nhãn kiểu `00:00 / 45:00` nào bên trong giao diện HTML/CSS/JS.
  + **KHÔNG** dùng `setInterval` / `setTimeout` để đếm ngược thời gian làm bài hoặc tự khóa/tự nộp bài theo đồng hồ nội bộ (vì sẽ bị lệch khi giáo viên đổi giờ theo lớp/QR hoặc bấm cộng thêm `+5/+10 phút` trực tiếp giữa giờ).
  + Hệ thống CSOJ LMS đã hiển thị **DUY NHẤT 1 đồng hồ đếm ngược chuẩn giờ máy chủ** cố định ở thanh tiêu đề phía trên (`serverControlledTimer = true`). Khi đồng hồ LMS về `00:00`, hệ thống sẽ tự gửi lệnh `CSOJ_LMS_FORCE_SUBMIT` xuống iframe để thu bài.
- Dùng `attemptToken` nhận được từ `CSOJ_LMS_INIT` làm seed sinh số ngẫu nhiên / xáo trộn thứ tự câu hỏi để mỗi học sinh có bộ dữ liệu riêng.
{{security_rule}}

=== 5. GIAO THỨC LẤY ĐIỂM, TỰ NỘP KHI HẾT GIỜ & XEM LẠI ĐÁP ÁN VỀ CSOJ LMS (BẮT BUỘC) ===
Lắng nghe các sự kiện từ LMS Shell (KHÔNG tự vẽ đồng hồ riêng; chỉ lắng nghe lệnh thu bài khi hết giờ):
window.addEventListener("message", function (e) {
  var d = e.data || {};
  if (d.type === "CSOJ_LMS_INIT") {
    // Lưu d.attemptToken làm seed, khôi phục d.savedState nếu có (serverControlledTimer = true; KHÔNG tạo đồng hồ đếm ngược riêng trong HTML)
  }
  if (d.type === "CSOJ_LMS_TIME_UPDATE") {
    // Tùy chọn: ghi nhận sự kiện khi giáo viên gia hạn thời gian (KHÔNG reset bài làm, KHÔNG tự tạo đồng hồ riêng vì thanh tiêu đề LMS đã hiển thị)
  }
  if (d.type === "CSOJ_LMS_FORCE_SUBMIT") {
    // Hết giờ theo đồng hồ máy chủ LMS -> lập tức chấm điểm toàn bộ câu học sinh đã làm và gửi CSOJ_LMS_SUBMIT với auto_submitted: true (không hỏi xác nhận)
  }
  if (d.type === "CSOJ_LMS_SUBMIT_ACK" && d.ok) {
    // Khóa nút nộp bài và hiển thị "Đã lưu điểm thành công vào Sổ điểm LMS"
  }
  if (d.type === "CSOJ_LMS_REVIEW") {
    // Chế độ XEM LẠI BÀI LÀM (chỉ đọc): khóa toàn bộ ô nhập/nút nộp, khôi phục lại đáp án học sinh đã chọn từ d.answers,
    // đánh dấu xanh/đỏ câu đúng/sai, hiển thị đáp án đúng + lời giải chi tiết ngay trên giao diện và tổng điểm d.score / d.maxScore
  }
});

Khi học sinh bấm "Nộp bài" (hoặc nhận `CSOJ_LMS_FORCE_SUBMIT`), gửi đầy đủ dữ liệu chi tiết:
window.parent.postMessage({
  type: "CSOJ_LMS_SUBMIT",
  score: earnedScore,          // số thực trong [0, {{max_score}}]
  maxScore: {{max_score}},
  answers: userAnswersMap,     // câu trả lời của học sinh theo từng câu/bước
  detail: {
    summary: "Đúng X/Y câu",
    total_questions: Y,
    correct_count: X,
    wrong_count: Y - X,
    accuracy_pct: Math.round((X / Y) * 100),
    hints_used: hintsCount,
    time_spent_sec: elapsedSeconds,
    auto_submitted: false,
    items: [
      { id: "q1", label: "Câu 1", student_answer: "...", correct_answer: "...", is_correct: true, score: 1, max_score: 1, time_sec: 12 }
    ]
  }
}, "*");"""

_QBANK_COMMON_RULES = """NGỮ CẢNH MÔN HỌC:
- Môn học: {{subject_label}}
- Khối lớp: {{grade_label}}
- Các dạng câu hỏi được phép: {{allowed_types}}
- Danh sách mã chủ đề (topic_code) hợp lệ trong hệ thống (ưu tiên gắn đúng mã):
{{topic_lines}}
{{extra_instructions_line}}

QUY TẮC ĐỊNH DẠNG BẮT BUỘC (TƯƠNG THÍCH MARKDOWN + LATEX / VNOJ & XUẤT WORD OMML / PDF CỦA CSOJ LMS):
1. CHỈ trả về DUY NHẤT một khối JSON hợp lệ (UTF-8), bọc trong ```json ... ``` và KHÔNG thêm lời giải thích ngoài JSON.
2. Định dạng văn bản bằng **Markdown chuẩn** trong các trường nội dung (`stem`, `choices[*].text`, `statements[*].text`, `model_answer`, `grading_guide`, `explanation`):
   - Dùng `**in đậm**`, `*in nghiêng*`, `~~gạch ngang~~`, danh sách `- ` / `1. `, bảng Markdown (`| Cột 1 | Cột 2 |`), trích dẫn `> `, mã nội dòng `` `code` `` và khối mã nguồn có tô màu cú pháp (```` ```python\\n...\\n``` ```` — luôn dùng `\\n` trong chuỗi JSON).
   - Công thức Toán/Lý/Hóa/Tin dùng **LaTeX chuẩn AMS** để hiển thị đẹp trên web (MathJax 3 cục bộ) và xuất nguyên vẹn sang **Word Equation (OMML) & PDF**:
     + Công thức nội dòng: `$...$` (nếu đề gốc kiểu VNOJ dùng `~x^2~`, hãy chuẩn hóa sang `$x^2$` để đồng nhất mọi nền tảng).
     + Công thức khối / nhiều dòng: `$$...$$`, hỗ trợ `\\begin{cases}...\\end{cases}`, `\\begin{align*}...\\end{align*}`, `\\begin{pmatrix}...\\end{pmatrix}`.
     + Luôn escape dấu gạch chéo ngược trong chuỗi JSON: `\\frac` viết thành `"\\\\frac"`, dấu xuống dòng `\\\\` trong ma trận/hệ phương trình viết thành `"\\\\\\\\"` (ví dụ: `"$$\\\\begin{cases} x + y = 3 \\\\\\\\ x - y = 1 \\\\end{cases}$$"`).
     + Ký hiệu tiền tệ viết `\\$100` (trong JSON là `"\\\\$100"`) hoặc ghi rõ `100 USD` để không bị nhận nhầm thành công thức toán.
     + Chỉ dùng lệnh AMS-LaTeX tiêu chuẩn (`\\frac`, `\\sqrt`, `\\sum`, `\\int`, `\\le`, `\\ge`, `\\ne`, `\\in`, `\\mathbb{R}`...); **KHÔNG** dùng macro bị chặn bảo mật (`\\def`, `\\newcommand`, `\\href{javascript:...}`, `\\style`, `\\cssId`, `\\input`, `\\write18`, `\\require`).
   - **KHÔNG** dùng thẻ HTML thô (`<br>`, `<div>`, `<span>`, `<b>`, `<i>`, `<sup>`, `<sub>`, `<script>`...) — thay `x<sup>2</sup>` bằng `$x^2$`, `x<sub>1</sub>` bằng `$x_1$`, xuống dòng bằng `\\n\\n`.
   - **KHÔNG** lặp lại tiền tố `"A. "`, `"B. "` trong `choices[*].text` hoặc `"a) "` trong `statements[*].text` (hệ thống tự hiển thị nhãn và render Markdown inline).
   - Riêng `accepted_answers` (dạng trả lời ngắn) giữ chuỗi thuần ngắn gọn, **KHÔNG** bọc Markdown hay LaTeX và **KHÔNG** bắt đầu bằng dấu `=` thừa (vd dùng `"5"` thay vì `"=5"`) để máy chấm & xuất Excel/CSV chính xác, an toàn.
3. Mức độ nhận thức `cognitive_level` CHỈ nhận một trong 3 giá trị: `"NB"` (Nhận biết), `"TH"` (Thông hiểu), `"VD"` (Vận dụng).
4. Cấu trúc từng dạng câu hỏi (`question_type`):
   - `"mcq"` (Dạng 1 - 4 lựa chọn): `choices` gồm đúng 4 phần tử key `"A"`, `"B"`, `"C"`, `"D"`; `correct` là 1 chữ cái `"A"|"B"|"C"|"D"`.
   - `"true_false"` (Dạng 2 - Đúng/Sai 4 ý): `statements` gồm đúng 4 phần tử key `"a"`, `"b"`, `"c"`, `"d"`, mỗi phần tử có `"text"` và `"is_true"` (`true`/`false` dạng boolean).
   - `"short_answer"` (Dạng 3 - Trả lời ngắn): `accepted_answers` là mảng chuỗi các đáp án chấp nhận (vd `["12.5", "12,5"]`), tùy chọn `numeric_tolerance` (số, vd `0.01` hoặc `null`).
   - `"essay"` (Tự luận): `model_answer` (đáp án mẫu hỗ trợ Markdown/LaTeX), `grading_guide` (hướng dẫn chấm), `allow_attachment` (`true`/`false`).
   - `"reading_passage"` (Dạng 5 — Đọc hiểu Tiếng Anh: 1 bài đọc + loạt câu hỏi con) và `"cluster"` (Dạng 6 — Câu hỏi chùm: 1 dữ kiện chung + nhiều câu hỏi con):
     + `stem`: chứa toàn bộ **bài đọc hiểu** hoặc **dữ kiện/ngữ liệu chung** (hỗ trợ đầy đủ Markdown, bảng, mã nguồn, LaTeX; với bài đọc điền từ có thể đánh số chỗ trống `**(1)**`, `**(2)**`...).
     + `passage_title`: tiêu đề ngắn của bài đọc / ngữ liệu (tùy chọn).
     + `shuffle_sub_questions`: `false` (MẶC ĐỊNH — **duy trì đúng trật tự câu hỏi con**, bắt buộc với bài điền từ theo thứ tự `(1), (2)...`) hoặc `true` (cho phép hoán đổi thứ tự câu hỏi con).
     + `shuffle_sub_choices`: `true`/`false` (cho phép trộn 4 phương án A–D trong từng câu con dạng `mcq`, mặc định `true`).
     + `sub_questions`: mảng các câu hỏi con (mỗi phần tử có `id` như `"sq1"`, `"question_type"` là `"mcq"|"true_false"|"short_answer"|"essay"`, `stem`, `points`, cấu trúc đáp án tương ứng như trên và `explanation`).

MẪU SCHEMA JSON BẮT BUỘC (`{{schema_version}}`):
```json
{
  "schema_version": "{{schema_version}}",
  "questions": [
    {
      "question_type": "mcq",
      "cognitive_level": "NB",
      "topic_code": "{{sample_topic_code}}",
      "points": 0.25,
      "stem": "Kết quả của biểu thức `7 // 2` trong **Python** là bao nhiêu?",
      "choices": [
        {"key": "A", "text": "`3`"},
        {"key": "B", "text": "`3.5`"},
        {"key": "C", "text": "`4`"},
        {"key": "D", "text": "`1`"}
      ],
      "correct": "A",
      "explanation": "Phép toán `//` là **chia lấy phần nguyên**, nên `7 // 2 = 3`.",
      "tags": ["Python", "CT2018"]
    },
    {
      "question_type": "true_false",
      "cognitive_level": "TH",
      "topic_code": "{{sample_topic_code}}",
      "points": 1.0,
      "stem": "Cho đoạn chương trình Python sau:\\n\\n```python\\ns = 0\\nfor i in range(1, n + 1):\\n    if i % 2 == 0:\\n        s += i\\n```\\n\\nXét tính **đúng/sai** của các phát biểu sau:",
      "statements": [
        {"key": "a", "text": "Vòng lặp `for i in range(1, n + 1)` duyệt đủ các số từ $1$ đến $n$.", "is_true": true},
        {"key": "b", "text": "Điều kiện kiểm tra số chẵn là `i % 2 == 1`.", "is_true": false},
        {"key": "c", "text": "Với $n = 6$, kết quả `s` bằng **$12$**.", "is_true": true},
        {"key": "d", "text": "Độ phức tạp thời gian của thuật toán là $O(n^2)$.", "is_true": false}
      ],
      "explanation": "- Các số chẵn từ $1$ đến $6$ là $2, 4, 6$ (tổng $12$).\\n- Vòng lặp duyệt tuyến tính nên độ phức tạp là $O(n)$.",
      "tags": ["Vòng lặp"]
    },
    {
      "question_type": "short_answer",
      "cognitive_level": "VD",
      "topic_code": "{{sample_topic_code}}",
      "points": 0.5,
      "stem": "Giá trị thập phân của số nhị phân $10110_2$ là bao nhiêu?",
      "accepted_answers": ["22"],
      "numeric_tolerance": null,
      "explanation": "$$1 \\\\cdot 2^4 + 0 \\\\cdot 2^3 + 1 \\\\cdot 2^2 + 1 \\\\cdot 2^1 + 0 \\\\cdot 2^0 = 16 + 4 + 2 = 22$$",
      "tags": ["Hệ nhị phân"]
    },
    {
      "question_type": "reading_passage",
      "cognitive_level": "TH",
      "topic_code": "{{sample_topic_code}}",
      "points": 0.5,
      "passage_title": "Read the following passage and answer the questions",
      "shuffle_sub_questions": false,
      "shuffle_sub_choices": true,
      "stem": "**Solar energy** is one of the cleanest renewable energy sources on Earth. Every hour, the sun delivers more energy than humanity consumes in a whole year.",
      "sub_questions": [
        {
          "id": "sq1",
          "question_type": "mcq",
          "points": 0.25,
          "stem": "What is the main topic of the passage?",
          "choices": [
            {"key": "A", "text": "Fossil fuels"},
            {"key": "B", "text": "Solar energy"},
            {"key": "C", "text": "Nuclear plants"},
            {"key": "D", "text": "Wind turbines"}
          ],
          "correct": "B",
          "explanation": "Câu mở đầu khẳng định chủ đề là **Solar energy**."
        },
        {
          "id": "sq2",
          "question_type": "short_answer",
          "points": 0.25,
          "stem": "Fill in one word: Solar energy is a clean _______ energy source.",
          "accepted_answers": ["renewable"],
          "explanation": "Đoạn văn nêu rõ *cleanest renewable energy sources*."
        }
      ],
      "tags": ["Reading", "English"]
    },
    {
      "question_type": "essay",
      "cognitive_level": "VD",
      "topic_code": "{{sample_topic_code}}",
      "points": 2.0,
      "stem": "Viết hàm kiểm tra **số nguyên tố** trong Python và phân tích độ phức tạp.",
      "model_answer": "Duyệt ước từ $2$ đến $\\\\lfloor\\\\sqrt{n}\\\\rfloor$:\\n\\n```python\\ndef is_prime(n):\\n    if n < 2: return False\\n    for i in range(2, int(n**0.5) + 1):\\n        if n % i == 0: return False\\n    return True\\n```",
      "grading_guide": "- Cài đặt đúng thuật toán: **1.5đ**\\n- Phân tích đúng độ phức tạp $O(\\\\sqrt{n})$: **0.5đ**",
      "allow_attachment": true,
      "tags": ["Số nguyên tố"]
    }
  ]
}
```"""

DEFAULT_QBANK_CONVERT_TEMPLATE = (
    "Bạn là chuyên gia biên soạn đề thi chuẩn Chương trình GDPT 2018 và kỹ sư dữ liệu JSON cho hệ thống CSOJ LMS.\n\n"
    "NHIỆM VỤ: Hãy BÓC TÁCH VÀ SỐ HÓA toàn bộ câu hỏi từ tài liệu / đề thi / ảnh chụp tôi gửi kèm "
    "thành dữ liệu JSON có cấu trúc chuẩn xác (giữ nguyên nội dung, công thức toán học và mã nguồn).\n\n"
    + _QBANK_COMMON_RULES
)

DEFAULT_QBANK_GENERATE_TEMPLATE = (
    "Bạn là chuyên gia biên soạn đề thi chuẩn Chương trình GDPT 2018 và kỹ sư dữ liệu JSON cho hệ thống CSOJ LMS.\n\n"
    "NHIỆM VỤ: Hãy SOẠN MỚI bộ câu hỏi kiểm tra chuẩn Chương trình GDPT 2018 (Việt Nam) "
    "đúng theo ma trận dưới đây:\n{{matrix_lines}}\n\n"
    + _QBANK_COMMON_RULES
)

DEFAULT_QUIZ_DIRECT_FROM_FILE_TEMPLATE = (
    "Bạn là chuyên gia số hóa đề thi chuẩn Chương trình GDPT 2018 và kỹ sư dữ liệu JSON cho hệ thống CSOJ LMS.\n\n"
    "NHIỆM VỤ: Tôi sẽ đính kèm một **Tệp Word (.docx), tệp PDF, hoặc Ảnh chụp đề thi** ngay sau prompt này.\n"
    "Hãy đọc kỹ toàn bộ đề thi đính kèm (OCR chính xác cả chữ, bảng biểu, đoạn mã nguồn và công thức Toán/Lý/Hóa/Tin) "
    "và chuyển đổi thành **1 đề kiểm tra hoàn chỉnh** theo đúng định dạng JSON `csoj_exam_v1` dưới đây để nhập thẳng vào hệ thống mà không cần qua ma trận:\n\n"
    "HƯỚNG DẪN ĐẶC BIỆT KHI ĐỌC FILE WORD / PDF / ẢNH CHỤP:\n"
    "- Giữ **đúng thứ tự câu hỏi** như đề gốc (từ Phần I, Phần II, Phần III, Tự luận, Bài đọc hiểu, Câu hỏi chùm...).\n"
    "- Tự trích xuất tiêu đề đề (`quiz_title`), mô tả ngắn (`description`), thời lượng làm bài (`duration_minutes`, số nguyên phút nếu đề có ghi).\n"
    "- Tự tính `points` hợp lý cho từng câu dựa vào hướng dẫn trong đề gốc (mặc định chuẩn CT 2018: Dạng 1 `0.25`, Dạng 2 `1.0`, Dạng 3 `0.5`, Tự luận theo thang điểm đề).\n"
    "- Nếu đề gốc **có bảng đáp án / gạch chân / tô đậm đáp án đúng**: lấy chính xác tuyệt đối theo đề gốc.\n"
    "- Nếu đề gốc **CHƯA có đáp án**: hãy tự giải chính xác để điền `correct` / `is_true` / `accepted_answers` / `model_answer` và ghi rõ trong `explanation` (bắt đầu bằng `[AI gợi ý đáp án] ...`) để giáo viên kiểm tra nhanh trước khi lưu.\n"
    "- Nếu câu hỏi trong ảnh/PDF/Word có **hình vẽ, đồ thị, sơ đồ** không chuyển sang text/bảng Markdown được: chèn ghi chú rõ `*(Xem hình minh họa trong đề gốc — mô tả ngắn gọn hình)*` ở cuối `stem` để giáo viên dễ tải ảnh bổ sung.\n"
    "- KHÔNG bỏ sót câu nào, KHÔNG tự ý đổi số liệu đề gốc, KHÔNG ghép nhiều câu riêng lẻ thành 1 câu (trừ dạng Bài đọc hiểu `reading_passage` hoặc Câu hỏi chùm `cluster` dùng chung 1 ngữ liệu).\n\n"
    "CẤU TRÚC KHỐI JSON ĐẦU RA (`csoj_exam_v1` — thêm thông tin đề ở ngoài mảng `questions`):\n"
    "```json\n"
    "{\n"
    "  \"schema_version\": \"csoj_exam_v1\",\n"
    "  \"quiz_title\": \"{{default_quiz_title}}\",\n"
    "  \"description\": \"Mô tả ngắn gọn nội dung đề kiểm tra (nếu có)\",\n"
    "  \"duration_minutes\": 45,\n"
    "  \"tf_scoring_mode\": \"{{default_tf_mode}}\",\n"
    "  \"questions\": [ ... danh sách đầy đủ các câu hỏi theo cấu trúc chuẩn bên dưới ... ]\n"
    "}\n"
    "```\n\n"
    + _QBANK_COMMON_RULES
)

DEFAULT_DATA_EXCHANGE_MASTER_TEMPLATE = """Bạn là chuyên gia dữ liệu giáo dục cho hệ thống CSOJ LMS (Chương trình GDPT 2018).
Hãy tạo chính xác {{count}} bản ghi cho danh mục: "{{spec_label}}".
{{user_note_line}}
{{extra_context_line}}
{{hint_line}}

QUY ĐỊNH ĐỊNH DẠNG ĐẦU RA (BẮT BUỘC — CHUẨN MARKDOWN + LATEX & AN TOÀN DỮ LIỆU CSOJ LMS):
1. Chỉ trả về DUY NHẤT một mảng JSON hợp lệ (UTF-8), KHÔNG giải thích thêm bên ngoài khối JSON.
2. Các trường văn bản mô tả / nội dung (`description`, `stem`, `explanation`, `model_answer`, `grading_guide`, `prompt_body`...) hỗ trợ **Markdown chuẩn** (`**đậm**`, `*nghiêng*`, `~~gạch ngang~~`, danh sách `- `, bảng `|...|`, `` `code` ``, khối mã ```` ```lang ````) và **LaTeX chuẩn AMS** (`$...$`, `$$...$$`, escape `\\\\` trong JSON; chuẩn hóa VNOJ `~...~` sang `$...$`; thoát tiền tệ `\\\\$100`).
3. **KHÔNG** dùng thẻ HTML thô (`<br>`, `<b>`, `<sup>`, `<sub>`, `<script>`) và **KHÔNG** dùng macro LaTeX bị chặn bảo mật (`\\def`, `\\newcommand`, `\\input`, `\\write18`, `\\href{javascript:...}`).
4. Riêng các trường mã/đáp án ngắn (`code`, `slug`, `accepted_answers`, `correct`) giữ văn bản thuần không bọc Markdown/LaTeX và không mở đầu bằng dấu `=`/`@` thừa.
5. Mỗi phần tử trong mảng phải tuân thủ đúng các trường sau:
{{schema_lines}}

VÍ DỤ CẤU TRÚC JSON CHUẨN:
```json
{{example_json}}
```"""


DEFAULT_ENGLISH_SPEAKING_PROMPTS_TEMPLATE = """Bạn là giáo viên Tiếng Anh giàu kinh nghiệm biên soạn đề thi Nói (Speaking) theo Chương trình GDPT 2018 & khung năng lực ngoại ngữ 6 bậc (A2–B2 / IELTS Speaking).
Hãy soạn bộ {{count}} phiếu bốc thăm đề thi Nói Tiếng Anh cho:
- Khối / Trình độ: {{grade}}
- Chủ đề / Tên bài: {{title}}
{{desc_line}}
- Thời gian chuẩn bị: {{prep_seconds}} giây | Thời gian nói: {{speak_seconds}} giây
{{extra_note_line}}

QUY ĐỊNH ĐỊNH DẠNG ĐẦU RA (BẮT BUỘC — TƯƠNG THÍCH MARKDOWN CỦA CSOJ LMS):
1. CHỈ trả về DUY NHẤT một khối JSON hợp lệ (UTF-8) bọc trong ```json ... ```, KHÔNG viết thêm lời giải thích bên ngoài.
2. Mỗi phiếu đề gồm:
   - `code`: mã đề ngắn gọn viết hoa (VD `"DE01"`, `"DE02"`).
   - `title`: tên chủ đề ngắn gọn (văn bản thuần, không bọc Markdown).
   - `body`: yêu cầu chính bằng Tiếng Anh rõ ràng, tự nhiên — **hỗ trợ Markdown chuẩn** (`**in đậm**` yêu cầu trọng tâm, `*in nghiêng*`, `~~gạch ngang~~`, trích dẫn tình huống `> ...`, phân đoạn bằng `\\n\\n`; nếu đề có số tiền hãy viết `15 dollars` hoặc `\\\\$15` để tránh xung đột ký hiệu công thức; **KHÔNG** dùng thẻ HTML thô như `<br>`, `<b>`, `<u>`).
   - `cue_points`: mảng 3–5 gợi ý ý tưởng ngắn gọn (hỗ trợ Markdown inline như `**...**`, `*...*`; KHÔNG thêm dấu `- ` ở đầu vì hệ thống tự tạo gạch đầu dòng).
   - `sample_vocab`: (tùy chọn) mảng 4–6 từ vựng/cụm từ gợi ý dạng văn bản thuần.

MẪU JSON CHUẨN:
```json
{
  "prompts": [
    {
      "code": "DE01",
      "title": "Topic 1: Protecting the Environment",
      "body": "Talk about an **environmental problem** in your hometown and suggest **practical ways** students can help solve it.\\n\\n> *You have 1 minute to prepare your outline and 2 minutes to speak.*",
      "cue_points": [
        "**What** the environmental problem is",
        "**What causes** this problem",
        "How it affects *local people*",
        "What students and schools can do to improve the situation"
      ],
      "sample_vocab": ["plastic waste", "raise awareness", "eco-friendly", "take action"]
    }
  ]
}
```"""

DEFAULT_ENGLISH_LISTENING_JSON_TEMPLATE = """Bạn là chuyên gia biên soạn đề thi Nghe hiểu Tiếng Anh (Listening) chuẩn Chương trình GDPT 2018 & chuẩn Cambridge/IELTS.
Hãy chuyển đổi kịch bản bài nghe (Transcript) hoặc tạo mới đề thi Nghe Tiếng Anh nhiều Part theo thông số sau:
- Khối / Trình độ: {{grade}}
- Tên đề nghe: {{title}}
{{desc_line}}
- Số Part mong muốn: {{part_count}} Part | Tổng điểm dự kiến: {{max_score}} điểm
{{extra_note_line}}

QUY ĐỊNH ĐỊNH DẠNG BẮT BUỘC (`csoj_listening_v1` — TƯƠNG THÍCH MARKDOWN CỦA CSOJ LMS):
1. CHỈ trả về DUY NHẤT một khối JSON hợp lệ (UTF-8) bọc trong ```json ... ```, KHÔNG thêm lời bình ngoài JSON.
2. Hỗ trợ **Markdown chuẩn** trong các trường hiển thị cho học sinh (`instructions`, `prompt`, `choices[*].text`, `transcript`, `explanation`):
   - `instructions`: có thể chứa hướng dẫn hoặc đoạn đọc hiểu ngắn với `**in đậm**`, `*in nghiêng*`, `~~gạch ngang~~`, danh sách `- `, bảng Markdown (`| ... |`); nếu có số tiền hãy viết `15 dollars` hoặc `\\\\$15` (tránh hai dấu `$` tiền tệ trên cùng dòng); **KHÔNG** dùng thẻ HTML thô (`<br>`, `<b>`, `<u>`).
   - `prompt`: có thể nhấn mạnh từ khóa bằng `**...**`, `*...*`; dùng `___` cho chỗ trống ở dạng điền từ.
   - `choices[*].text`: hỗ trợ Markdown inline, **KHÔNG** lặp lại tiền tố `"A. "`, `"B. "` ở đầu.
   - `transcript`: nên định dạng rõ tên người nói bằng `**Speaker A:** ...` và xuống dòng `\\n\\n` giữa các lượt thoại để học sinh dễ đối chiếu sau khi nộp bài.
   - Riêng `accepted_answers` và `answer` giữ văn bản thuần ngắn gọn, **KHÔNG** bọc Markdown để máy chấm tự động so khớp chính xác.
3. Hỗ trợ 5 dạng câu hỏi (`type`) trong mỗi Part:
   - `"mcq"`: Trắc nghiệm 3–4 phương án (`choices`: `[{"key":"A","text":"..."}, ...]`, `answer`: `"A"`).
   - `"tf"`: Đúng/Sai (`answer`: `"True"` hoặc `"False"`).
   - `"tfng"`: True / False / Not Given (`answer`: `"True"`, `"False"`, hoặc `"Not Given"`).
   - `"fill_blank"`: Nghe điền từ/số (dùng `___` trong `prompt`, `accepted_answers`: mảng các đáp án chấp nhận, VD `["15", "fifteen"]`).
   - `"short_answer"`: Trả lời ngắn (`accepted_answers`: mảng đáp án chấp nhận).
4. Mỗi Part gồm `title`, `instructions`, `max_plays` (số lượt nghe, VD `2`), `transcript` (lời thoại đầy đủ) và danh sách `questions`.

MẪU SCHEMA JSON CHUẨN (`csoj_listening_v1`):
```json
{
  "schema_version": "csoj_listening_v1",
  "parts": [
    {
      "title": "Part 1: Short Conversations",
      "instructions": "Listen to the recording **twice** and choose the correct answer **A, B, C, or D**.",
      "max_plays": 2,
      "allow_seek": false,
      "transcript": "**Speaker A:** Excuse me, what time does the school library close today?\\n\\n**Speaker B:** Normally at 5:30 PM, but today it closes at **4:45 PM** for maintenance.",
      "questions": [
        {
          "type": "mcq",
          "prompt": "What time does the school library close **today**?",
          "choices": [
            {"key": "A", "text": "4:15 PM"},
            {"key": "B", "text": "4:45 PM"},
            {"key": "C", "text": "5:15 PM"},
            {"key": "D", "text": "5:30 PM"}
          ],
          "answer": "B",
          "points": 1.0,
          "explanation": "> Speaker B says: *\"today it closes at **4:45 PM** for maintenance.\"* "
        }
      ]
    },
    {
      "title": "Part 2: Gap Filling",
      "instructions": "Listen and write **NO MORE THAN TWO WORDS AND/OR A NUMBER** for each blank.",
      "max_plays": 2,
      "allow_seek": false,
      "transcript": "**Announcer:** Welcome to **Green Club**! Meetings take place every **Friday** in Room 204. The membership fee is **15 dollars** per term.",
      "questions": [
        {
          "type": "fill_blank",
          "prompt": "Green Club meetings are held every ___ in Room 204.",
          "accepted_answers": ["Friday"],
          "points": 1.0,
          "explanation": "The speaker mentions *\"every **Friday**\"*."
        },
        {
          "type": "fill_blank",
          "prompt": "The membership fee is ___ dollars per term.",
          "accepted_answers": ["15", "fifteen"],
          "points": 1.0,
          "explanation": "Both `15` and `fifteen` are accepted."
        }
      ]
    }
  ]
}
```"""


DEFAULT_WEB_PROJECT_CREATE_TEMPLATE = """Bạn là giáo viên Tin học giàu kinh nghiệm giảng dạy thiết kế Web (HTML5, CSS3, JavaScript) theo Chương trình GDPT 2018.
Hãy giúp tôi biên soạn trọn bộ yêu cầu cho **Dự án / Bài tập Thiết kế Web**:
- Môn học: {{subject}}
- Đối tượng: {{grade}}
- Tên dự án: {{title}}
{{desc_line}}
- Phạm vi kỹ thuật: {{tech_scope}}
- Tài nguyên đa phương tiện: {{media_note}}
{{extra_note_line}}

HÃY TRẢ VỀ NỘI DUNG CHUẨN MARKDOWN (để tôi dán thẳng vào khung Yêu cầu đề bài trên CSOJ LMS — mọi ví dụ thẻ HTML phải đặt bên trong mã nội dòng `` `<header>` `` hoặc khối mã ```` ```html ... ``` ````, **KHÔNG** viết thẻ HTML thô ngoài khối mã; nếu có công thức kích thước/tính toán dùng LaTeX `$...$`) GỒM ĐỦ 4 PHẦN:
1. **Bối cảnh & Mục tiêu dự án**: Mô tả ngắn gọn tình huống thực tế và yêu cầu sản phẩm cần đạt.
2. **Yêu cầu chi tiết về cấu trúc HTML & giao diện CSS**:
   - Liệt kê rõ từng khu vực giao diện (Header, Navigation, Nội dung chính, Footer, Form / Thẻ bài viết...) và kỹ thuật CSS bắt buộc (Flexbox/Grid, bảng màu, font chữ, hiệu ứng `:hover`, Responsive).
   - Nêu rõ cách nhúng ảnh/âm thanh bằng đường dẫn tương đối (`shared/...` cho tài nguyên giáo viên cấp, `uploads/...` cho ảnh/âm thanh học sinh tự tải lên).
3. **Gợi ý tiêu chí chấm điểm (Rubric 4 mức — thang 10 điểm)**: Trình bày dạng bảng Markdown gồm 4–5 tiêu chí (Cấu trúc HTML ngữ nghĩa, Trình bày CSS & Thẩm mỹ, Sử dụng tài nguyên ảnh/âm thanh, Sáng tạo & Responsive) với 4 mức Xuất sắc (100%) / Khá (75%) / Đạt (50%) / Chưa đạt (25%).
4. **Danh sách gợi ý ảnh mẫu & tài nguyên cần chuẩn bị**: Liệt kê tên tệp nên đặt (VD `shared/banner.jpg`, `shared/nhac_nen.mp3`) để giáo viên upload sẵn."""


DEFAULT_INTERACTIVE_LESSON_CREATE_TEMPLATE = """Bạn là chuyên gia sư phạm và thiết kế học liệu số tương tác cho hệ thống CSOJ LMS (Chương trình GDPT 2018).
Hãy tạo cho tôi một **Học liệu Bài giảng / Demo tương tác (chỉ phục vụ giảng dạy & học tập, KHÔNG chấm điểm)** theo thông số:
- Môn học: {{subject}}
- Đối tượng: {{grade}}
- Tên bài giảng / Demo: {{title}}
{{desc_line}}
- Hình thức đầu ra yêu cầu: {{output_style}}
{{extra_note_line}}

QUY TẮC BẮT BUỘC:
1. Nếu đầu ra là **Slide bài giảng / Demo thuật toán HTML+CSS+JS**:
   - Xuất ra DUY NHẤT 1 tệp `index.html` hoàn chỉnh chạy độc lập 100% offline trên mạng LAN (**KHÔNG** dùng CDN ngoài kể cả MathJax/KaTeX CDN, **KHÔNG** dùng `localStorage`/`alert`/`confirm`).
   - Nếu bài giảng có công thức Toán / Tin học (độ phức tạp `$O(N \\log N)$`, công thức `$$...$$`), cứ viết bằng LaTeX chuẩn (`$...$`, `$$...$$`, tiền tệ dùng `\\$100`); máy chủ CSOJ LMS sẽ **tự động nạp MathJax 3 cục bộ** (chạy offline). Khi JS chuyển slide/bước mô phỏng làm đổi DOM, gọi an toàn: `if (window.MathJax && window.MathJax.typesetPromise) { window.MathJax.typesetPromise([slideEl]).catch(function(){}); }`.
   - Giao diện hiện đại, chữ rõ ràng khi trình chiếu máy chiếu (PC) và cuộn/chạm tốt trên điện thoại (Mobile Responsive, không tràn ngang).
   - KHÔNG cần chấm điểm hay gửi `CSOJ_LMS_SUBMIT`; mỗi khi học sinh chuyển slide hoặc nhấn bước mô phỏng, gửi nhẹ `window.parent.postMessage({ type: "CSOJ_LESSON_PING" }, "*");` để LMS ghi nhận học sinh đang chủ động tương tác học bài.
2. Nếu đầu ra là **Bài giảng văn bản Markdown**:
   - Dùng Markdown chuẩn (`##`, `###`, `**đậm**`, `*nghiêng*`, `~~gạch ngang~~`, danh sách, bảng so sánh `| ... |`, trích dẫn `> `), khối mã nguồn (```` ```python ... ``` ````), công thức LaTeX chuẩn AMS (`$...$`, `$$...$$`, `\\begin{cases}...\\end{cases}`, thoát tiền tệ `\\$100`); **KHÔNG** dùng thẻ HTML thô (`<br>`, `<b>`, `<sup>`, `<sub>`) và **KHÔNG** dùng macro LaTeX bị chặn bảo mật (`\\def`, `\\newcommand`, `\\input`, `\\write18`, `\\href{javascript:...}`)."""


CORE_SYSTEM_PROMPTS = [
    {
        'code': 'html_ai_resource',
        'title': 'Prompt tạo Học liệu tương tác HTML+JS (AI)',
        'category': 'html_ai',
        'description': (
            'Hiển thị ở Bước 3 khi giáo viên tạo mới Học liệu tương tác HTML+JS (Kho học liệu & Course Builder). '
            'Tự động đồng bộ realtime với môn học, khối, chủ đề, điểm tối đa và thời gian làm bài.'
        ),
        'template_body': DEFAULT_HTML_AI_TEMPLATE,
        'variables_help': [
            {'key': 'subject', 'desc': 'Tên môn học được chọn ở Bước 1'},
            {'key': 'grade', 'desc': 'Khối lớp (VD: Khối 10 / Mọi khối)'},
            {'key': 'topic_line', 'desc': 'Dòng "- Chủ đề kiến thức: ..." (tự ẩn nếu trống)'},
            {'key': 'title', 'desc': 'Tên bài học tương tác'},
            {'key': 'desc_line', 'desc': 'Dòng "- Mô tả / Yêu cầu nội dung: ..." (tự ẩn nếu trống)'},
            {'key': 'max_score', 'desc': 'Thang điểm tối đa (VD: 10)'},
            {'key': 'duration_text', 'desc': 'Thời gian dự kiến (VD: 15 phút hoặc Không giới hạn)'},
            {'key': 'extra_note_line', 'desc': 'Dòng yêu cầu bổ sung GV gõ vào khung Prompt'},
            {'key': 'manifest_json', 'desc': 'Khối JSON csoj-manifest tự sinh'},
            {'key': 'fullscreen_note', 'desc': 'Ghi chú toàn màn hình 100vh nếu GV bật bắt buộc Fullscreen'},
            {'key': 'security_rule', 'desc': 'Quy định bảo mật đáp án (băm hash / ẩn đáp án trước khi nộp)'},
        ],
        'sample_context': {
            'subject': 'Tin học (TIN)',
            'grade': 'Khối 10',
            'topic_line': '- Chủ đề kiến thức: Hệ nhị phân',
            'title': 'Thực hành đổi số nhị phân tương tác',
            'desc_line': '- Mô tả / Yêu cầu nội dung: Cho phép kéo thả bit 0/1 và tính giá trị thập phân',
            'max_score': '10',
            'duration_text': '15 phút',
            'extra_note_line': '- Yêu cầu bổ sung: 5 thử thách tăng dần',
            'manifest_json': '{"title":"Thực hành đổi số nhị phân","max_score":10,"suggested_minutes":15,"grade":10,"tags":["CT2018"]}',
            'fullscreen_note': ' & chế độ Toàn màn hình 100vh',
            'security_rule': '- KHÔNG ghi đáp án dạng chuỗi rõ dễ đọc trong JS; chấm điểm động và ẩn đáp án trước khi nộp.',
        },
    },
    {
        'code': 'qbank_convert_json',
        'title': 'Prompt Số hóa đề có sẵn → Ngân hàng câu hỏi (CT 2018)',
        'category': 'question_bank',
        'description': (
            'Sử dụng trong chức năng "Nhập câu hỏi thông minh bằng Prompt AI → JSON" ở chế độ 1 '
            '(Số hóa đề từ file Word/PDF/Ảnh sang JSON chuẩn csoj_qbank_v1).'
        ),
        'template_body': DEFAULT_QBANK_CONVERT_TEMPLATE,
        'variables_help': [
            {'key': 'subject_label', 'desc': 'Tên & mã môn học (VD: Tin học (TIN))'},
            {'key': 'grade_label', 'desc': 'Khối lớp (VD: Khối 10)'},
            {'key': 'allowed_types', 'desc': 'Các dạng câu hỏi được phép (mcq, true_false, short_answer, essay)'},
            {'key': 'topic_lines', 'desc': 'Danh sách mã & tên chủ đề đang có trong CSDL'},
            {'key': 'extra_instructions_line', 'desc': 'Ghi chú bổ sung của giáo viên'},
            {'key': 'schema_version', 'desc': 'Phiên bản schema (csoj_qbank_v1)'},
            {'key': 'sample_topic_code', 'desc': 'Mã chủ đề ví dụ đầu tiên trong JSON mẫu'},
        ],
        'sample_context': {
            'subject_label': 'Tin học (TIN)',
            'grade_label': 'Khối 10',
            'allowed_types': 'mcq, true_false, short_answer, essay',
            'topic_lines': '  - "A1": Biểu diễn dữ liệu\n  - "F1": Lập trình Python cơ bản',
            'extra_instructions_line': '- Ghi chú bổ sung của giáo viên: Giữ nguyên các đoạn code Python',
            'schema_version': 'csoj_qbank_v1',
            'sample_topic_code': 'A1',
        },
    },
    {
        'code': 'qbank_generate_matrix',
        'title': 'Prompt Soạn câu hỏi mới theo Ma trận → Ngân hàng câu hỏi',
        'category': 'question_bank',
        'description': (
            'Sử dụng trong chức năng "Nhập câu hỏi thông minh bằng Prompt AI → JSON" ở chế độ 2 '
            '(Nhờ AI soạn câu hỏi mới theo ma trận Chủ đề × Mức độ NB/TH/VD × Dạng câu hỏi).'
        ),
        'template_body': DEFAULT_QBANK_GENERATE_TEMPLATE,
        'variables_help': [
            {'key': 'matrix_lines', 'desc': 'Các dòng ma trận câu hỏi giáo viên đã chọn'},
            {'key': 'subject_label', 'desc': 'Tên & mã môn học'},
            {'key': 'grade_label', 'desc': 'Khối lớp'},
            {'key': 'allowed_types', 'desc': 'Các dạng câu hỏi được phép'},
            {'key': 'topic_lines', 'desc': 'Danh sách mã chủ đề hợp lệ'},
            {'key': 'extra_instructions_line', 'desc': 'Ghi chú bổ sung của giáo viên'},
            {'key': 'schema_version', 'desc': 'Phiên bản schema (csoj_qbank_v1)'},
            {'key': 'sample_topic_code', 'desc': 'Mã chủ đề ví dụ trong JSON mẫu'},
        ],
        'sample_context': {
            'matrix_lines': '  - Chủ đề: A1 | Mức độ: NB | Dạng: mcq | Số câu: 4 | Điểm/câu: 0.5\n  - Chủ đề: F1 | Mức độ: TH | Dạng: true_false | Số câu: 2 | Điểm/câu: 1.0',
            'subject_label': 'Tin học (TIN)',
            'grade_label': 'Khối 10',
            'allowed_types': 'mcq, true_false, short_answer, essay',
            'topic_lines': '  - "A1": Biểu diễn dữ liệu\n  - "F1": Lập trình Python cơ bản',
            'extra_instructions_line': '',
            'schema_version': 'csoj_qbank_v1',
            'sample_topic_code': 'A1',
        },
    },
    {
        'code': 'quiz_direct_from_file',
        'title': 'Prompt tạo Đề kiểm tra trực tiếp từ File Word / PDF / Ảnh (Không qua Ma trận)',
        'category': 'question_bank',
        'description': (
            'Hiển thị ở chức năng Tạo đề trực tiếp bằng Prompt AI. Giáo viên sao chép Prompt này kèm File Word/PDF/Ảnh đề thi '
            'đưa lên ChatGPT / Gemini / Claude để chuyển thành JSON nạp thẳng thành Đề kiểm tra (có tùy chọn đẩy câu hỏi vào Ngân hàng ngay hoặc sau).'
        ),
        'template_body': DEFAULT_QUIZ_DIRECT_FROM_FILE_TEMPLATE,
        'variables_help': [
            {'key': 'default_quiz_title', 'desc': 'Tên đề kiểm tra gợi ý (nếu giáo viên đã nhập sẵn)'},
            {'key': 'default_tf_mode', 'desc': 'Chế độ chấm Dạng 2 Đúng/Sai mặc định (progressive/equal/custom_count/per_statement)'},
            {'key': 'subject_label', 'desc': 'Tên & mã môn học'},
            {'key': 'grade_label', 'desc': 'Khối lớp'},
            {'key': 'allowed_types', 'desc': 'Các dạng câu hỏi được phép'},
            {'key': 'topic_lines', 'desc': 'Danh sách mã chủ đề hợp lệ trong DB'},
            {'key': 'extra_instructions_line', 'desc': 'Ghi chú bổ sung của giáo viên'},
            {'key': 'schema_version', 'desc': 'Phiên bản schema JSON'},
            {'key': 'sample_topic_code', 'desc': 'Mã chủ đề ví dụ trong JSON mẫu'},
        ],
        'sample_context': {
            'default_quiz_title': 'Đề kiểm tra giữa kì 1 Tin học 10',
            'default_tf_mode': 'progressive',
            'subject_label': 'Tin học (TIN)',
            'grade_label': 'Khối 10',
            'allowed_types': 'mcq, true_false, short_answer, essay, reading_passage, cluster',
            'topic_lines': '  - "A1": Biểu diễn dữ liệu\n  - "F1": Lập trình Python cơ bản',
            'extra_instructions_line': '',
            'schema_version': 'csoj_exam_v1',
            'sample_topic_code': 'A1',
        },
    },
    {
        'code': 'data_exchange_master',
        'title': 'Khuôn mẫu Prompt tổng quát — Nhập dữ liệu chung (Data Exchange)',
        'category': 'data_exchange',
        'description': (
            'Khuôn mẫu khung chung để sinh Prompt AI cho tất cả các mục Nhập dữ liệu trong Trung tâm Nhập / Xuất '
            '(Môn học, Tổ chuyên môn, Chủ đề, Thẻ, Rubric, Câu hỏi, Học liệu, Đề kiểm tra...).'
        ),
        'template_body': DEFAULT_DATA_EXCHANGE_MASTER_TEMPLATE,
        'variables_help': [
            {'key': 'spec_label', 'desc': 'Tên danh mục đang nhập (VD: Danh mục Rubric)'},
            {'key': 'count', 'desc': 'Số bản ghi cần AI tạo'},
            {'key': 'user_note_line', 'desc': 'Dòng yêu cầu nội dung cụ thể của giáo viên'},
            {'key': 'extra_context_line', 'desc': 'Ngữ cảnh mã/tên hiện có trên hệ thống'},
            {'key': 'hint_line', 'desc': 'Lưu ý nghiệp vụ riêng của từng danh mục (tự lấy từ prompt gợi ý)'},
            {'key': 'schema_lines', 'desc': 'Danh sách các trường JSON và kiểu dữ liệu bắt buộc'},
            {'key': 'example_json', 'desc': 'Mảng JSON ví dụ chuẩn cho danh mục'},
        ],
        'sample_context': {
            'spec_label': 'Danh mục Chủ đề (Topic CT 2018)',
            'count': '5',
            'user_note_line': 'Yêu cầu nội dung cụ thể: Các chủ đề Tin học 10 học kì 1',
            'extra_context_line': 'Ngữ cảnh hiện có trên hệ thống: Môn TIN',
            'hint_line': 'Lưu ý nghiệp vụ: subject_code phải khớp mã môn có sẵn (VD: TIN, TOAN).',
            'schema_lines': '  - "subject_code" (str, BẮT BUỘC): Mã môn học\n  - "code" (str, BẮT BUỘC): Mã chủ đề\n  - "name" (str, BẮT BUỘC): Tên chủ đề',
            'example_json': '[{"subject_code": "TIN", "code": "A", "name": "Máy tính và xã hội tri thức"}]',
        },
    },
    {
        'code': 'english_speaking_prompts',
        'title': 'Prompt tạo Bộ phiếu bốc thăm Bài Nói Tiếng Anh (Speaking)',
        'category': 'custom',
        'description': (
            'Hiển thị khi giáo viên tạo học liệu Bài thi / Luyện Nói Tiếng Anh. '
            'Giúp AI tạo nhanh bộ nhiều phiếu bốc thăm kèm cue points và từ vựng gợi ý.'
        ),
        'template_body': DEFAULT_ENGLISH_SPEAKING_PROMPTS_TEMPLATE,
        'variables_help': [
            {'key': 'count', 'desc': 'Số phiếu bốc thăm cần tạo (VD: 6)'},
            {'key': 'grade', 'desc': 'Khối lớp / Trình độ'},
            {'key': 'title', 'desc': 'Tên bài thi Nói'},
            {'key': 'desc_line', 'desc': 'Mô tả yêu cầu sư phạm'},
            {'key': 'prep_seconds', 'desc': 'Thời gian chuẩn bị (giây)'},
            {'key': 'speak_seconds', 'desc': 'Thời gian ghi âm nói (giây)'},
            {'key': 'extra_note_line', 'desc': 'Yêu cầu bổ sung của giáo viên'},
        ],
        'sample_context': {
            'count': '6',
            'grade': 'Khối 11',
            'title': 'Unit 3: Cities of the Future — Speaking Test',
            'desc_line': '- Yêu cầu: Đề nói theo nhóm chủ đề đô thị thông minh và môi trường',
            'prep_seconds': '60',
            'speak_seconds': '120',
            'extra_note_line': '',
        },
    },
    {
        'code': 'english_listening_json',
        'title': 'Prompt tạo Đề Nghe hiểu Tiếng Anh nhiều Part (csoj_listening_v1)',
        'category': 'question_bank',
        'description': (
            'Hiển thị khi giáo viên tạo học liệu Bài Nghe Tiếng Anh nhiều Part. '
            'Hỗ trợ chuyển transcript thành JSON nhiều Part (MCQ, True/False, TFNG, Điền từ, Trả lời ngắn) để nhập 1 chạm.'
        ),
        'template_body': DEFAULT_ENGLISH_LISTENING_JSON_TEMPLATE,
        'variables_help': [
            {'key': 'grade', 'desc': 'Khối lớp / Trình độ'},
            {'key': 'title', 'desc': 'Tên đề Nghe'},
            {'key': 'desc_line', 'desc': 'Mô tả chủ đề / bộ sách'},
            {'key': 'part_count', 'desc': 'Số lượng Part trong đề nghe'},
            {'key': 'max_score', 'desc': 'Tổng điểm đề nghe'},
            {'key': 'extra_note_line', 'desc': 'Transcript hoặc yêu cầu bổ sung của GV'},
        ],
        'sample_context': {
            'grade': 'Khối 12',
            'title': 'Midterm Listening Test — Grade 12',
            'desc_line': '- Yêu cầu: 2 Part gồm 5 câu MCQ và 5 câu điền khuyết',
            'part_count': '2',
            'max_score': '10',
            'extra_note_line': '',
        },
    },
    {
        'code': 'web_project_create',
        'title': 'Prompt tạo Đề bài Dự án Thiết kế Web HTML/CSS & Rubric',
        'category': 'html_ai',
        'description': (
            'Hiển thị khi giáo viên tạo/sửa học liệu Bài tập Thiết kế Web (HTML/CSS/JS). '
            'Giúp AI soạn yêu cầu đề bài Markdown, hướng dẫn chèn ảnh/âm thanh và bảng Rubric chấm điểm.'
        ),
        'template_body': DEFAULT_WEB_PROJECT_CREATE_TEMPLATE,
        'variables_help': [
            {'key': 'subject', 'desc': 'Môn học'},
            {'key': 'grade', 'desc': 'Khối lớp'},
            {'key': 'title', 'desc': 'Tên dự án Web'},
            {'key': 'desc_line', 'desc': 'Mô tả thêm'},
            {'key': 'tech_scope', 'desc': 'Phạm vi HTML/CSS/JS'},
            {'key': 'media_note', 'desc': 'Hỗ trợ ảnh / âm thanh'},
            {'key': 'extra_note_line', 'desc': 'Yêu cầu bổ sung của GV'},
        ],
        'sample_context': {
            'subject': 'Tin học',
            'grade': 'Khối 12',
            'title': 'Thiết kế trang giới thiệu Câu lạc bộ Tin học',
            'desc_line': '',
            'tech_scope': 'HTML5 + CSS ngoài (style.css)',
            'media_note': 'Có hỗ trợ chèn ảnh (shared/... hoặc uploads/...) và âm thanh (<audio>)',
            'extra_note_line': '',
        },
    },
    {
        'code': 'interactive_lesson_create',
        'title': 'Prompt tạo Slide bài giảng / Demo thuật toán HTML AI & Markdown',
        'category': 'html_ai',
        'description': (
            'Hiển thị khi giáo viên tạo/sửa học liệu Bài giảng / Demo tương tác (chuyên cần, không chấm điểm). '
            'Hỗ trợ 3 kiểu: Demo thuật toán HTML+JS, Slide bài giảng HTML+JS và Bài giảng Markdown + LaTeX.'
        ),
        'template_body': DEFAULT_INTERACTIVE_LESSON_CREATE_TEMPLATE,
        'variables_help': [
            {'key': 'subject', 'desc': 'Môn học'},
            {'key': 'grade', 'desc': 'Khối lớp'},
            {'key': 'title', 'desc': 'Tên bài giảng / Demo'},
            {'key': 'desc_line', 'desc': 'Mô tả nội dung'},
            {'key': 'output_style', 'desc': 'Kiểu đầu ra (Demo thuật toán / Slide / Markdown)'},
            {'key': 'extra_note_line', 'desc': 'Yêu cầu bổ sung của GV'},
        ],
        'sample_context': {
            'subject': 'Tin học',
            'grade': 'Khối 11',
            'title': 'Minh họa thuật toán Sắp xếp nhanh (QuickSort)',
            'desc_line': '',
            'output_style': 'Demo mô phỏng thuật toán bằng 1 tệp HTML + CSS + JS thuần',
            'extra_note_line': '',
        },
    },
]


def _get_all_default_prompt_defs():
    """Return core system prompts + per-spec Data Exchange business hint prompts."""
    defs = list(CORE_SYSTEM_PROMPTS)
    try:
        from lms.services.data_exchange import list_exchange_specs
        for spec in list_exchange_specs():
            if not getattr(spec, 'supports_import', False):
                continue
            hint = (getattr(spec, 'ai_prompt_hint', '') or '').strip()
            defs.append({
                'code': f'data_exchange_hint_{spec.slug}',
                'title': f'Gợi ý nghiệp vụ AI — {spec.label}',
                'category': 'data_exchange',
                'description': (
                    f'Đoạn lưu ý nghiệp vụ riêng được tự động ghép vào {{hint_line}} khi sinh Prompt AI '
                    f'cho danh mục "{spec.label}" (slug: {spec.slug}).'
                ),
                'template_body': hint,
                'variables_help': [],
                'sample_context': {},
            })
    except Exception:
        pass
    return defs


def get_default_prompt_def(code):
    """Look up the canonical code-level default definition for a system prompt code."""
    for d in _get_all_default_prompt_defs():
        if d['code'] == code:
            return d
    return None


def ensure_default_ai_prompts(*, sync_unmodified=True):
    """Idempotently seed all system AI prompts into DB and upgrade untouched system defaults safely.

    If a system prompt has NEVER been customized by a Super Admin (`updated_by_id is None`),
    `sync_unmodified=True` upgrades its body to the latest canonical Markdown/LaTeX standard automatically
    while strictly preserving any prompt customized by an administrator.
    """
    from lms.models import AiPromptTemplate

    created = 0
    for d in _get_all_default_prompt_defs():
        obj, was_created = AiPromptTemplate.objects.get_or_create(
            code=d['code'],
            defaults={
                'title': d['title'],
                'category': d['category'],
                'description': d['description'],
                'template_body': d['template_body'],
                'variables_help': d.get('variables_help') or [],
                'is_active': True,
                'is_system': True,
                'version': 1,
            },
        )
        if was_created:
            created += 1
        elif (
            sync_unmodified
            and obj.is_system
            and obj.updated_by_id is None
            and (obj.template_body or '').strip() != (d['template_body'] or '').strip()
        ):
            obj.title = d['title']
            obj.description = d['description']
            obj.template_body = d['template_body']
            obj.variables_help = d.get('variables_help') or []
            obj.version = (obj.version or 1) + 1
            obj.save(update_fields=['title', 'description', 'template_body', 'variables_help', 'version', 'updated_at'])
    return created


def substitute_prompt_vars(template_text, context=None):
    """Safely replace `{{key}}` placeholders without touching JSON `{...}` braces."""
    ctx = context or {}

    def _repl(match):
        key = match.group(1)
        if key in ctx:
            val = ctx[key]
            return '' if val is None else str(val)
        return match.group(0)

    rendered = _PLACEHOLDER_RE.sub(_repl, str(template_text or ''))
    # Collapse 3+ consecutive newlines caused by empty optional lines
    rendered = re.sub(r'\n{3,}', '\n\n', rendered)
    return rendered.strip()


def get_prompt_template_body(code, *, fallback=None):
    """Fetch active customized prompt template from DB, safely falling back to code default."""
    default_def = get_default_prompt_def(code)
    default_body = fallback if fallback is not None else (default_def['template_body'] if default_def else '')
    try:
        from lms.models import AiPromptTemplate
        obj = AiPromptTemplate.objects.filter(code=code).only('template_body', 'is_active').first()
        if obj is not None:
            if obj.is_active:
                return obj.template_body
            return default_body
    except (OperationalError, ProgrammingError, Exception):
        return default_body
    return default_body


def render_ai_prompt(code, context=None, *, fallback=None):
    """Resolve template by `code` (DB override if active, else code default) and substitute `{{vars}}`."""
    tpl = get_prompt_template_body(code, fallback=fallback)
    return substitute_prompt_vars(tpl, context or {})


def reset_prompt_to_default(prompt_obj, *, updated_by=None):
    """Restore a system AiPromptTemplate back to its canonical code default."""
    d = get_default_prompt_def(prompt_obj.code)
    if not d:
        return False
    prompt_obj.title = d['title']
    prompt_obj.category = d['category']
    prompt_obj.description = d['description']
    prompt_obj.template_body = d['template_body']
    prompt_obj.variables_help = d.get('variables_help') or []
    prompt_obj.is_active = True
    prompt_obj.version = (prompt_obj.version or 1) + 1
    if updated_by is not None:
        prompt_obj.updated_by = updated_by
    prompt_obj.save()
    return True


def is_prompt_customized(prompt_obj):
    """Return True if a system prompt's body differs from its code default."""
    d = get_default_prompt_def(prompt_obj.code)
    if not d:
        return True
    return (prompt_obj.template_body or '').strip() != (d['template_body'] or '').strip()


def build_prompt_preview(prompt_obj):
    """Render a realistic preview string for Super Admin editor using sample context."""
    d = get_default_prompt_def(prompt_obj.code)
    sample_ctx = dict(d.get('sample_context') or {}) if d else {}
    for v in (prompt_obj.variables_help or []):
        if isinstance(v, dict) and v.get('key') and v['key'] not in sample_ctx:
            sample_ctx[v['key']] = f'<{v["key"]}>'
    return substitute_prompt_vars(prompt_obj.template_body, sample_ctx)
