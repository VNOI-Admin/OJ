"""Explicit i18n message registrations for DB-stored labels rendered via gettext in CSOJ/LMS.

This module is never executed at runtime for side effects; it ensures `pybabel extract`
retains dynamic database strings (such as NavigationBar labels created by `lms_setup`
or default IdeRunnerSetting messages) in `lms/locale/<lang>/LC_MESSAGES/django.po`
without marking them obsolete.
"""

from django.utils.translation import gettext_noop as _

# CSOJ top NavigationBar entry created by `manage.py lms_setup`
_('Khóa học')

# Default IdeRunnerSetting disabled messages (stored in DB, translated dynamically when unmodified)
_('Chức năng Chạy thử (F9) đang tạm khóa.')
_('Chức năng Chạy thử (F9) đang tạm khóa. Bạn vẫn có thể soạn code và bấm Nộp bài trực tiếp.')

# Dashboard greetings (computed in lms/views/dashboard.py and translated in dashboard.html)
_('Chào buổi sáng')
_('Chào buổi chiều')
_('Chào buổi tối')

# Resource handler labels (12 built-in LMS resource types)
_('Bài tập nộp tệp / Dự án')
_('Bài tập Lập trình nhanh (LMS IDE)')
_('Tài liệu PDF / Word / PPTX')
_('Nhúng liên kết ngoài (Zero-Code)')
_('Bài thi / Luyện Nghe nhiều Part (Tiếng Anh)')
_('Bài thi / Luyện Nói (Tiếng Anh)')
_('Học liệu tương tác HTML+JS (AI)')
_('Bài giảng / Demo tương tác (HTML AI & Markdown)')
_('Đề kiểm tra / Trắc nghiệm (CT 2018)')
_('Kỳ thi CSOJ (Contest)')
_('Bài tập lập trình CSOJ (Problem)')
_('Bài tập Thiết kế Web (HTML/CSS/JS)')

# Model choice display labels (translated at template render time with zero DB migrations)
# ClassEnrollment.ROLE_CHOICES
_('Giáo viên')
_('Trợ giảng')
_('Học sinh')

# Attempt.STATUS_CHOICES & OpenSubmission.STATUS_CHOICES
_('Đang làm bài')
_('Đã nộp')
_('Đã nộp (chờ chấm)')
_('Đã chấm điểm')
_('Hết giờ')
_('Bị khóa (vi phạm)')

# JudgeAlias.CONTEST_SCORING_CHOICES
_('IOI (Tổng điểm cao nhất từng bài)')
_('ICPC (Số bài AC + phạt thời gian)')

# Quiz.TF_SCORING_CHOICES
_('Lũy tiến CT 2018 (1 ý=10%, 2 ý=25%, 3 ý=50%, 4 ý=100%)')
_('Chấm đều (mỗi ý đúng 25%)')
_('Tùy chỉnh theo số ý đúng (1, 2, 3, 4 ý)')
_('Điểm riêng từng ý a, b, c, d (theo câu / ma trận)')
