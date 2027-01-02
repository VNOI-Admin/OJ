from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from offline_judge.models import (
    OfflineExam,
    OfflineExamMossResult,
    OfflineExamPackageLog,
    OfflineExamPaper,
    OfflineExamPaperDefaults,
    OfflineExamProblem,
    OfflineJudgeHistory,
    OfflineStudent,
    OfflineSubmission,
)


class OfflineExamProblemInline(admin.TabularInline):
    model = OfflineExamProblem
    extra = 0
    raw_id_fields = ('problem',)
    fields = ('order', 'problem', 'custom_code', 'max_points', 'input_file', 'output_file')
    ordering = ('order', 'id')


@admin.register(OfflineExam)
class OfflineExamAdmin(admin.ModelAdmin):
    list_display = ('name', 'exam_date', 'status', 'restrict_to_council', 'auto_strip_freopen', 'created_by', 'created_at')
    list_filter = ('status', 'exam_date', 'restrict_to_council', 'auto_strip_freopen')
    search_fields = ('name', 'description')
    filter_horizontal = ('allowed_languages', 'selected_judges', 'collaborators')
    readonly_fields = ('created_at', 'updated_at')
    inlines = (OfflineExamProblemInline,)
    date_hierarchy = 'exam_date'

    def save_model(self, request, obj, form, change):
        if not obj.pk and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(OfflineExamProblem)
class OfflineExamProblemAdmin(admin.ModelAdmin):
    list_display = ('exam', 'order', 'problem', 'custom_code', 'max_points', 'input_file', 'output_file')
    list_filter = ('exam',)
    search_fields = ('exam__name', 'problem__code', 'problem__name', 'custom_code')
    raw_id_fields = ('problem',)
    ordering = ('exam', 'order', 'id')


@admin.register(OfflineStudent)
class OfflineStudentAdmin(admin.ModelAdmin):
    list_display = ('exam', 'folder_name', 'student_code', 'exam_code', 'full_name', 'class_school')
    list_filter = ('exam',)
    search_fields = ('folder_name', 'student_code', 'exam_code', 'full_name', 'class_school')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(OfflineSubmission)
class OfflineSubmissionAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'exam',
        'student',
        'exam_problem',
        'original_filename',
        'language',
        'match_status',
        'is_active',
        'score',
        'dmoj_submission',
        'updated_at',
    )
    list_filter = ('exam', 'match_status', 'is_active', 'language')
    search_fields = (
        'original_filename',
        'student__folder_name',
        'student__student_code',
        'student__exam_code',
        'student__full_name',
        'exam_problem__custom_code',
        'exam_problem__problem__code',
    )
    raw_id_fields = ('student', 'exam_problem', 'dmoj_submission')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(OfflineJudgeHistory)
class OfflineJudgeHistoryAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'offline_submission',
        'action',
        'status_result',
        'old_score',
        'new_score',
        'dmoj_submission',
        'triggered_by',
        'created_at',
    )
    list_filter = ('action', 'status_result', 'offline_submission__exam')
    search_fields = (
        'offline_submission__student__folder_name',
        'offline_submission__original_filename',
        'note',
    )
    raw_id_fields = ('offline_submission', 'dmoj_submission', 'triggered_by')
    readonly_fields = ('created_at',)


@admin.register(OfflineExamPaperDefaults)
class OfflineExamPaperDefaultsAdmin(admin.ModelAdmin):
    readonly_fields = ('updated_at',)
    fieldsets = (
        (_('Đầu mục đề thi chuẩn VOI'), {
            'fields': (
                'governing_org',
                'subordinate_org',
                'exam_title',
                'exam_subtitle',
                'subject_name',
                'duration_text',
                'exam_date_label',
            ),
        }),
        (_('Ghi chú & Watermark'), {
            'fields': (
                'general_notes',
                'footer_notes',
                'pdf_watermark_text',
            ),
        }),
        (_('Tùy chọn đóng gói mặc định'), {
            'fields': (
                'include_editorial',
                'include_reference_code',
                'sync_code_freopen',
                'include_testcases',
                'test_folder_prefix',
                'test_index_digits',
                'updated_at',
            ),
        }),
    )

    def has_add_permission(self, request):
        return not OfflineExamPaperDefaults.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = OfflineExamPaperDefaults.get_solo()
        return redirect(reverse('admin:offline_judge_offlineexampaperdefaults_change', args=[obj.pk]))


@admin.register(OfflineExamPaper)
class OfflineExamPaperAdmin(admin.ModelAdmin):
    list_display = (
        'exam',
        'governing_org',
        'subject_name',
        'last_build_status',
        'last_full_zip_encrypted',
        'last_build_at',
        'last_build_by',
    )
    list_filter = ('last_build_status', 'last_full_zip_encrypted', 'include_editorial', 'include_testcases')
    search_fields = ('exam__name', 'exam_title', 'governing_org', 'subordinate_org')
    readonly_fields = (
        'last_build_status',
        'last_build_task_id',
        'last_build_message',
        'last_build_at',
        'last_build_by',
        'last_full_zip_name',
        'last_full_zip_size',
        'last_full_zip_encrypted',
        'last_paper_zip_name',
        'last_paper_zip_size',
        'last_docx_name',
        'last_pdf_name',
        'last_pdf_engine',
        'updated_at',
    )


@admin.register(OfflineExamPackageLog)
class OfflineExamPackageLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'exam', 'action', 'actor', 'ip_address', 'detail')
    list_filter = ('action', 'exam')
    search_fields = ('exam__name', 'actor__username', 'ip_address', 'detail')
    readonly_fields = ('exam', 'action', 'actor', 'ip_address', 'detail', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(OfflineExamMossResult)
class OfflineExamMossResultAdmin(admin.ModelAdmin):
    list_display = ('exam', 'exam_problem', 'language_group', 'submission_count', 'url', 'triggered_by', 'created_at')
    list_filter = ('exam', 'language_group')
    search_fields = ('exam__name', 'exam_problem__custom_code', 'exam_problem__problem__code', 'url')
    readonly_fields = ('created_at',)
