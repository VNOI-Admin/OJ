from django import forms

from judge.models import Organization
from lms.forms.widgets import (
    LmsGroupedTopicChoiceField,
    LmsMarkdownWidget,
    LmsSearchableSelect,
    LmsSearchableSelectMultiple,
)
from lms.models import (
    GRADE_LEVEL_CHOICES,
    SHARE_SCOPE_CHOICES,
    ClassAnnouncement,
    Classroom,
    Course,
    CourseItem,
    Department,
    Module,
    Resource,
    ResourceTag,
    Subject,
    Topic,
)


class ClassroomCreateForm(forms.Form):
    name = forms.CharField(max_length=255, label='Tên lớp học')
    description = forms.CharField(widget=LmsMarkdownWidget(compact=True, rows=3), required=False, label='Mô tả')
    subject = forms.ModelChoiceField(
        queryset=Subject.objects.filter(is_active=True),
        required=False,
        label='Môn học',
        widget=LmsSearchableSelect(placeholder='-- Chọn hoặc tìm môn học... --'),
    )
    grade_level = forms.ChoiceField(choices=GRADE_LEVEL_CHOICES, initial=0, label='Khối lớp')
    academic_year = forms.CharField(max_length=20, required=False, initial='2026-2027', label='Năm học')
    semester = forms.ChoiceField(choices=Classroom.SEMESTER_CHOICES, required=False, label='Học kỳ')
    department = forms.ModelChoiceField(
        queryset=Department.objects.filter(is_active=True),
        required=False,
        label='Tổ chuyên môn',
        widget=LmsSearchableSelect(placeholder='-- Chọn hoặc tìm tổ chuyên môn... --'),
    )
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        label='Tổ chức CSOJ liên kết (tùy chọn)',
        widget=LmsSearchableSelect(placeholder='-- Chọn hoặc tìm Tổ chức CSOJ... --'),
    )
    blueprint = forms.ModelChoiceField(
        queryset=Course.objects.none(),
        required=False,
        label='Áp dụng từ Khóa học mẫu (Blueprint)',
        help_text='Sao chép cấu trúc chương/bài học và giữ con trỏ về học liệu gốc.',
        widget=LmsSearchableSelect(placeholder='-- Chọn hoặc tìm khóa học mẫu... --'),
    )
    require_join_approval = forms.BooleanField(
        required=False,
        initial=False,
        label='Yêu cầu giáo viên duyệt khi học sinh nhập mã lớp',
    )

    def __init__(self, *args, blueprints_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if blueprints_qs is not None:
            self.fields['blueprint'].queryset = blueprints_qs


class CourseBlueprintForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ['title', 'description', 'subject', 'grade_level', 'share_scope', 'shared_departments']
        widgets = {
            'description': LmsMarkdownWidget(compact=True, rows=3),
            'subject': LmsSearchableSelect(placeholder='-- Chọn hoặc tìm môn học... --'),
            'shared_departments': LmsSearchableSelectMultiple(placeholder='Chọn các tổ chuyên môn được chia sẻ...'),
        }


class ModuleForm(forms.ModelForm):
    class Meta:
        model = Module
        fields = ['title', 'description', 'is_visible']
        widgets = {
            'description': LmsMarkdownWidget(compact=True, rows=2),
        }


class ResourceMetaForm(forms.ModelForm):
    topic = LmsGroupedTopicChoiceField(queryset=Topic.objects.all(), required=False, label='Chủ đề')
    tags_text = forms.CharField(
        required=False,
        label='Thẻ (phân cách bằng dấu phẩy)',
        help_text='Ví dụ: CT2018, Python, HSG',
    )

    class Meta:
        model = Resource
        fields = [
            'title',
            'description',
            'subject',
            'topic',
            'grade_level',
            'share_scope',
            'shared_departments',
            'organization',
        ]
        widgets = {
            'description': LmsMarkdownWidget(compact=True, rows=3),
            'subject': LmsSearchableSelect(placeholder='-- Chọn hoặc tìm môn học... --'),
            'shared_departments': LmsSearchableSelectMultiple(placeholder='Chọn tổ chuyên môn được chia sẻ...'),
            'organization': LmsSearchableSelect(placeholder='-- Chọn trường áp dụng... --'),
        }

    def __init__(self, *args, topics_qs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if topics_qs is not None:
            self.fields['topic'].queryset = topics_qs
        if self.instance and self.instance.pk:
            self.fields['tags_text'].initial = ', '.join(self.instance.tags.values_list('name', flat=True))


class CourseItemConfigForm(forms.ModelForm):
    """Dynamic slide-over config form reading handler capability flags."""

    # Capability-driven config fields stored inside CourseItem.config JSON
    time_limit_minutes = forms.IntegerField(
        min_value=0,
        required=False,
        label='Giới hạn phút (để trống = kế thừa Học liệu gốc; > 0 = ghi đè riêng lớp này)',
    )
    time_limit_unlimited = forms.BooleanField(
        required=False,
        label='Không giới hạn thời gian cho lớp này (ghi đè Học liệu gốc)',
    )
    max_attempts = forms.IntegerField(min_value=0, required=False, label='Số lần làm tối đa (0 = không giới hạn)')
    require_fullscreen = forms.BooleanField(required=False, label='Bắt buộc toàn màn hình (Fullscreen — thoát sẽ cảnh báo & chặn màn hình)')
    max_tab_switches = forms.IntegerField(min_value=0, required=False, label='Số lần vi phạm (chuyển tab / thoát fullscreen) tối đa trước khi tự khóa (0 = chỉ ghi log)')
    lockdown_anti_inspect = forms.BooleanField(required=False, label='Chống xem mã nguồn (chặn chuột phải, F12, Ctrl+U, Ctrl+C/S/P)')
    auto_submit_on_timeout = forms.BooleanField(required=False, label='Tự động thu bài khi đồng hồ máy chủ về 00:00')
    min_reading_minutes = forms.IntegerField(min_value=0, required=False, label='Thời gian đọc tối thiểu (phút)')
    min_pages_pct = forms.IntegerField(min_value=0, max_value=100, required=False, label='Tỷ lệ % trang cần đọc tối thiểu')
    allow_download_policy = forms.ChoiceField(
        required=False,
        choices=[
            ('', 'Kế thừa từ Học liệu gốc'),
            ('allow', 'Cho phép học sinh tải tệp gốc về máy'),
            ('block', 'Chặn học sinh tải tệp gốc (chỉ xem trực tuyến)'),
        ],
        label='Quyền tải tệp gốc (PDF / Word / PPTX) riêng lớp này',
    )
    submission_window_mode = forms.ChoiceField(
        required=False,
        choices=[
            ('any_time', 'Mọi bài nộp (kể cả AC trước)'),
            ('before_due', 'Chỉ trước hạn nộp'),
            ('within_window', 'Chỉ trong khung mở - đóng'),
        ],
        label='Khung thời gian tính bài nộp VNOJ',
    )
    allow_virtual = forms.BooleanField(required=False, label='Chấp nhận thi ảo (Virtual Contest)')
    scores_published = forms.BooleanField(required=False, initial=True, label='Công bố điểm bài này cho học sinh trong lớp')
    review_policy = forms.ChoiceField(
        required=False,
        choices=[
            ('', 'Kế thừa mặc định từ Đề gốc'),
            ('never', '🔒 Khóa điểm & đáp án (Chờ giáo viên công bố)'),
            ('score_only', '🔢 Chỉ công bố điểm (Ẩn đáp án chi tiết)'),
            ('after_due', '⏰ Công bố điểm ngay, mở đáp án sau hạn nộp (due_at)'),
            ('after_submit', '✅ Công bố cả điểm & đáp án chi tiết'),
        ],
        label='Công bố điểm & đáp án (riêng lớp này)',
    )
    quiz_page_size = forms.ChoiceField(
        required=False,
        choices=[
            ('', 'Kế thừa phân trang từ Đề gốc'),
            ('0', 'Hiển thị tất cả câu trên 1 trang'),
            ('1', 'Từng câu một (1 câu / trang)'),
            ('5', '5 câu / trang'),
            ('10', '10 câu / trang'),
            ('15', '15 câu / trang'),
            ('20', '20 câu / trang'),
        ],
        label='Phân trang hiển thị đề online (ghi đè riêng lớp này)',
    )
    is_group_task = forms.BooleanField(required=False, initial=False, label='Làm bài theo nhóm (1 đại diện nộp — GV hậu kiểm mới gán điểm)')
    group_submit_policy = forms.ChoiceField(
        required=False,
        choices=[
            ('any_member', 'Bất kỳ thành viên nào trong nhóm đều được nộp'),
            ('leader_only', 'Chỉ Nhóm trưởng được đại diện nộp'),
        ],
        initial='any_member',
        label='Quyền đại diện nộp bài của nhóm',
    )
    group_allow_solo_fallback = forms.BooleanField(required=False, initial=False, label='Cho phép HS chưa xếp nhóm làm cá nhân')
    review_after_submit = forms.ChoiceField(
        required=False,
        choices=[
            ('hide_strict', 'Đóng giao diện HTML ngay sau khi nộp (Bảo mật thi nghiêm ngặt)'),
            ('show_summary', 'Đóng HTML, hiện bảng chi tiết đáp án đã chọn & đúng/sai'),
            ('keep_html_review', 'Giữ giao diện HTML sau khi nộp để hiển thị đáp án đã chọn & lời giải'),
        ],
        label='Chế độ xem lại bài làm HTML AI sau khi nộp',
    )

    class Meta:
        model = CourseItem
        fields = [
            'title_override',
            'instructions',
            'target_scope',
            'target_groups',
            'open_at',
            'due_at',
            'max_score',
            'weight',
            'grade_category',
            'scoring_mode',
            'is_visible',
        ]
        widgets = {
            'instructions': LmsMarkdownWidget(compact=True, rows=4, placeholder='Nhập hướng dẫn làm bài (hỗ trợ Markdown, LaTeX, [[res:ID]])...'),
            'open_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'due_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'target_groups': LmsSearchableSelectMultiple(placeholder='Chọn nhóm học sinh nhận bài...'),
        }

    def __init__(self, *args, classroom=None, **kwargs):
        super().__init__(*args, **kwargs)
        from lms.templatetags.lms_tags import format_vn_datetime
        if self.instance and self.instance.pk:
            if self.instance.open_at:
                self.initial['open_at'] = format_vn_datetime(self.instance.open_at, '%Y-%m-%dT%H:%M')
            if self.instance.due_at:
                self.initial['due_at'] = format_vn_datetime(self.instance.due_at, '%Y-%m-%dT%H:%M')
        if classroom:
            self.fields['target_groups'].queryset = classroom.groups.all()
        else:
            self.fields['target_groups'].queryset = self.fields['target_groups'].queryset.none()

        cfg = dict((self.instance.resource.config or {}) if self.instance and self.instance.pk else {})
        if self.instance and self.instance.pk:
            cfg.update(self.instance.config or {})
        item_cfg = (self.instance.config or {}) if (self.instance and self.instance.pk) else {}
        self.fields['time_limit_unlimited'].initial = bool(item_cfg.get('time_limit_unlimited', False))
        if item_cfg.get('time_limit_unlimited'):
            self.fields['time_limit_minutes'].initial = 0
        elif 'time_limit_minutes' in item_cfg and int(item_cfg.get('time_limit_minutes') or 0) > 0:
            self.fields['time_limit_minutes'].initial = int(item_cfg['time_limit_minutes'])
        else:
            self.fields['time_limit_minutes'].initial = cfg.get('time_limit_minutes') or cfg.get('suggested_minutes') or 0
        self.fields['max_attempts'].initial = cfg.get('max_attempts', 0)
        self.fields['require_fullscreen'].initial = cfg.get('require_fullscreen', False)
        self.fields['max_tab_switches'].initial = cfg.get('max_tab_switches', 0)
        self.fields['lockdown_anti_inspect'].initial = cfg.get('lockdown_anti_inspect', True)
        self.fields['auto_submit_on_timeout'].initial = cfg.get('auto_submit_on_timeout', True)
        self.fields['min_reading_minutes'].initial = cfg.get('min_reading_minutes', 0)
        self.fields['min_pages_pct'].initial = cfg.get('min_pages_pct', 80)
        if self.instance and self.instance.pk and self.instance.resource.handler_code == 'doc_pdf':
            self.fields['allow_download_policy'].initial = (item_cfg.get('allow_download_policy') or '').strip()
            res_dl = bool((self.instance.resource.config or {}).get('allow_download', True))
            self.fields['allow_download_policy'].choices = [
                ('', f'Kế thừa từ Học liệu gốc ({"Đang cho phép tải" if res_dl else "Đang chặn tải"})'),
                ('allow', 'Cho phép học sinh tải tệp gốc về máy'),
                ('block', 'Chặn học sinh tải tệp gốc (chỉ xem trực tuyến)'),
            ]
        self.fields['submission_window_mode'].initial = cfg.get('submission_window_mode', 'any_time')
        self.fields['allow_virtual'].initial = cfg.get('allow_virtual', False)
        self.fields['scores_published'].initial = bool(item_cfg.get('scores_published', True)) if (self.instance and self.instance.pk) else True
        if self.instance and self.instance.pk and self.instance.resource.handler_code == 'quiz':
            if not item_cfg.get('scores_published', True):
                self.fields['review_policy'].initial = 'never'
            else:
                self.fields['review_policy'].initial = (item_cfg.get('review_policy') or '').strip()
            raw_ps = item_cfg.get('quiz_page_size')
            self.fields['quiz_page_size'].initial = '' if raw_ps in (None, '') else str(raw_ps)
            linked_quiz = self.instance.get_linked_quiz()
            if linked_quiz:
                self.fields['review_policy'].choices = [
                    ('', f'Kế thừa từ Đề gốc ({linked_quiz.get_review_policy_display()})'),
                    ('never', '🔒 Khóa điểm & đáp án (Chờ giáo viên công bố)'),
                    ('score_only', '🔢 Chỉ công bố điểm (Ẩn đáp án chi tiết)'),
                    ('after_due', '⏰ Công bố điểm ngay, mở đáp án sau hạn nộp (due_at)'),
                    ('after_submit', '✅ Công bố cả điểm & đáp án chi tiết'),
                ]
        self.fields['is_group_task'].initial = bool((self.instance.config or {}).get('is_group_task', False)) if (self.instance and self.instance.pk) else False
        self.fields['group_submit_policy'].initial = (self.instance.config or {}).get('group_submit_policy', 'any_member') if (self.instance and self.instance.pk) else 'any_member'
        self.fields['group_allow_solo_fallback'].initial = bool((self.instance.config or {}).get('group_allow_solo_fallback', False)) if (self.instance and self.instance.pk) else False
        self.fields['review_after_submit'].initial = cfg.get('review_after_submit', 'hide_strict')

    def _clean_vn_datetime_field(self, field_name):
        """Parse HTML datetime-local strictly as Asia/Ho_Chi_Minh (+07:00), immune to profile TZ drift."""
        from datetime import datetime as _dt
        from django.utils import timezone as _tz
        from lms.templatetags.lms_tags import VN_TZ

        raw = (self.data.get(self.add_prefix(field_name)) or '').strip() if self.is_bound else ''
        if raw:
            for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S'):
                try:
                    return _tz.make_aware(_dt.strptime(raw, fmt), VN_TZ)
                except ValueError:
                    continue
        return self.cleaned_data.get(field_name)

    def clean_open_at(self):
        return self._clean_vn_datetime_field('open_at')

    def clean_due_at(self):
        return self._clean_vn_datetime_field('due_at')

    def save(self, commit=True):
        obj = super().save(commit=False)
        cfg = dict(obj.config or {})
        handler = obj.resource.get_handler()
        if handler and handler.supports_timer:
            if self.cleaned_data.get('time_limit_unlimited'):
                cfg['time_limit_unlimited'] = True
                cfg['time_limit_minutes'] = 0
            else:
                cfg['time_limit_unlimited'] = False
                raw_mins = self.cleaned_data.get('time_limit_minutes')
                cfg['time_limit_minutes'] = int(raw_mins) if (raw_mins is not None and int(raw_mins) > 0) else 0
        if handler and (handler.supports_attempts or handler.supports_timer):
            cfg['max_attempts'] = self.cleaned_data.get('max_attempts') or 0
        if handler and handler.supports_anti_cheat:
            cfg['require_fullscreen'] = bool(self.cleaned_data.get('require_fullscreen'))
            cfg['max_tab_switches'] = self.cleaned_data.get('max_tab_switches') or 0
            cfg['lockdown_anti_inspect'] = bool(self.cleaned_data.get('lockdown_anti_inspect'))
            cfg['auto_submit_on_timeout'] = bool(self.cleaned_data.get('auto_submit_on_timeout'))
        if handler and handler.supports_reading_track:
            cfg['min_reading_minutes'] = self.cleaned_data.get('min_reading_minutes') or 0
            cfg['min_pages_pct'] = self.cleaned_data.get('min_pages_pct') or 0
        if obj.resource.handler_code == 'doc_pdf':
            dlp = (self.cleaned_data.get('allow_download_policy') or '').strip()
            if dlp in ('allow', 'block'):
                cfg['allow_download_policy'] = dlp
            else:
                cfg.pop('allow_download_policy', None)
        if obj.resource.handler_code == 'vnoj_problem':
            cfg['submission_window_mode'] = self.cleaned_data.get('submission_window_mode') or 'any_time'
        if obj.resource.handler_code == 'vnoj_contest':
            cfg['allow_virtual'] = bool(self.cleaned_data.get('allow_virtual'))
        if obj.resource.handler_code == 'html_ai':
            cfg['review_after_submit'] = self.cleaned_data.get('review_after_submit') or 'hide_strict'
        if obj.resource.handler_code == 'quiz':
            rp = (self.cleaned_data.get('review_policy') or '').strip()
            if rp == '':
                cfg.pop('review_policy', None)
                cfg['scores_published'] = True
            elif rp == 'never':
                cfg['review_policy'] = 'never'
                cfg['scores_published'] = False
            elif rp in ('score_only', 'after_due', 'after_submit'):
                cfg['review_policy'] = rp
                cfg['scores_published'] = True
            qps = (self.cleaned_data.get('quiz_page_size') or '').strip()
            if qps == '':
                cfg.pop('quiz_page_size', None)
            elif qps.isdigit():
                cfg['quiz_page_size'] = int(qps)
        else:
            cfg['scores_published'] = bool(self.cleaned_data.get('scores_published', True))
        cfg['is_group_task'] = bool(self.cleaned_data.get('is_group_task', False))
        cfg['group_submit_policy'] = self.cleaned_data.get('group_submit_policy') or 'any_member'
        cfg['group_allow_solo_fallback'] = bool(self.cleaned_data.get('group_allow_solo_fallback', False))
        obj.config = cfg
        if commit:
            obj.save()
            self.save_m2m()
        return obj


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = ClassAnnouncement
        fields = ['title', 'content', 'is_pinned']
        widgets = {
            'content': LmsMarkdownWidget(rows=4, placeholder='Nhập nội dung thông báo lớp học (hỗ trợ Markdown & LaTeX)...'),
        }


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ['name', 'organization', 'subjects', 'description', 'is_active']
        widgets = {
            'description': forms.Textarea(attrs={'rows': 2}),
            'organization': LmsSearchableSelect(placeholder='-- Chọn trường / Tổ chức CSOJ... --'),
            'subjects': LmsSearchableSelectMultiple(placeholder='Chọn các môn phụ trách...'),
        }


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ['code', 'name', 'icon', 'color', 'order', 'description', 'is_active']
        widgets = {
            'description': LmsMarkdownWidget(compact=True, rows=2),
        }


class TopicForm(forms.ModelForm):
    class Meta:
        model = Topic
        fields = ['subject', 'parent', 'grade_level', 'scope', 'department', 'code', 'name', 'order', 'description']
        widgets = {
            'description': forms.Textarea(attrs={'rows': 2}),
            'subject': LmsSearchableSelect(placeholder='-- Chọn môn học... --'),
            'parent': LmsSearchableSelect(placeholder='-- Không có chủ đề cha --'),
            'department': LmsSearchableSelect(placeholder='-- Chọn tổ chuyên môn (nếu thuộc tổ) --'),
        }


class ResourceTagForm(forms.ModelForm):
    class Meta:
        model = ResourceTag
        fields = ['name', 'category', 'is_official']


class ClassroomEditForm(forms.ModelForm):
    subject = forms.ModelChoiceField(
        queryset=Subject.objects.filter(is_active=True),
        required=False,
        label='Môn học',
        widget=LmsSearchableSelect(placeholder='-- Chọn môn học... --'),
    )
    grade_level = forms.ChoiceField(choices=GRADE_LEVEL_CHOICES, label='Khối lớp')

    class Meta:
        model = Classroom
        fields = [
            'name',
            'description',
            'academic_year',
            'semester',
            'department',
            'organization',
            'join_code_enabled',
            'require_join_approval',
        ]
        widgets = {
            'description': LmsMarkdownWidget(compact=True, rows=3),
            'department': LmsSearchableSelect(placeholder='-- Chọn tổ chuyên môn... --'),
            'organization': LmsSearchableSelect(placeholder='-- Chọn tổ chức CSOJ... --'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.course_id:
            self.fields['subject'].initial = self.instance.course.subject_id
            self.fields['grade_level'].initial = self.instance.course.grade_level
