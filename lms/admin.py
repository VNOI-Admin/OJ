from django.contrib import admin

from lms.models import (
    AiPromptTemplate,
    AliasSubmission,
    AntiCheatLog,
    Attempt,
    ClassAnnouncement,
    ClassEnrollment,
    ClassGroup,
    Classroom,
    ClassroomParticipationLog,
    Course,
    CourseItem,
    Department,
    DepartmentMembership,
    EssayAttachment,
    ExamMatrixTemplate,
    FeedbackCommentTemplate,
    GradeEntry,
    JudgeAlias,
    Module,
    OpenAccessShare,
    OpenSubmission,
    PeerReviewAssignment,
    PeerReviewConfig,
    PeerReviewScore,
    Prerequisite,
    PrerequisiteOverride,
    Question,
    QuickPoll,
    QuickPollVote,
    Quiz,
    QuizQuestion,
    QuizSubmission,
    ReadingLog,
    Resource,
    ResourceTag,
    ResourceVersion,
    Rubric,
    RubricCriterion,
    Subject,
    Topic,
)


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('code', 'name')


@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'subject', 'grade_level', 'scope', 'department', 'owner', 'parent', 'order')
    list_filter = ('scope', 'subject', 'grade_level', 'department')
    search_fields = ('code', 'name')
    raw_id_fields = ('owner', 'parent')


class DepartmentMembershipInline(admin.TabularInline):
    model = DepartmentMembership
    extra = 1
    raw_id_fields = ('profile',)


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'organization', 'is_active')
    list_filter = ('is_active', 'organization')
    search_fields = ('name', 'slug')
    filter_horizontal = ('subjects',)
    inlines = [DepartmentMembershipInline]


@admin.register(ResourceTag)
class ResourceTagAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'category', 'is_official')
    list_filter = ('is_official', 'category')
    search_fields = ('name',)


class ResourceVersionInline(admin.TabularInline):
    model = ResourceVersion
    extra = 0
    readonly_fields = ('version_number', 'created_at', 'conversion_status')


@admin.register(Resource)
class ResourceAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'handler_code', 'owner', 'subject', 'grade_level', 'share_scope', 'is_archived')
    list_filter = ('handler_code', 'share_scope', 'is_archived', 'subject', 'grade_level')
    search_fields = ('title', 'description')
    raw_id_fields = ('owner', 'current_version', 'forked_from', 'organization')
    filter_horizontal = ('shared_departments', 'tags')
    inlines = [ResourceVersionInline]


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'owner', 'subject', 'grade_level', 'is_blueprint', 'share_scope', 'is_archived')
    list_filter = ('is_blueprint', 'is_archived', 'subject', 'grade_level')
    search_fields = ('title', 'slug')
    raw_id_fields = ('owner', 'source_blueprint')


class ClassEnrollmentInline(admin.TabularInline):
    model = ClassEnrollment
    extra = 0
    raw_id_fields = ('profile',)


@admin.register(Classroom)
class ClassroomAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'academic_year', 'semester', 'department', 'organization', 'join_code', 'is_archived')
    list_filter = ('is_archived', 'academic_year', 'department', 'organization')
    search_fields = ('name', 'code', 'join_code')
    raw_id_fields = ('course', 'created_by', 'organization')
    inlines = [ClassEnrollmentInline]


@admin.register(ClassGroup)
class ClassGroupAdmin(admin.ModelAdmin):
    list_display = ('name', 'classroom', 'created_at')
    list_filter = ('classroom',)
    raw_id_fields = ('classroom', 'members')


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ('title', 'course', 'order', 'is_visible')
    list_filter = ('is_visible',)
    raw_id_fields = ('course',)


@admin.register(CourseItem)
class CourseItemAdmin(admin.ModelAdmin):
    list_display = ('id', 'display_title', 'module', 'resource', 'target_scope', 'due_at', 'max_score', 'weight', 'is_visible')
    list_filter = ('is_visible', 'grade_category', 'scoring_mode', 'target_scope')
    raw_id_fields = ('module', 'resource', 'pinned_version')


@admin.register(Prerequisite)
class PrerequisiteAdmin(admin.ModelAdmin):
    list_display = ('course_item', 'required_item', 'rule_type', 'threshold')
    raw_id_fields = ('course_item', 'required_item')


@admin.register(PrerequisiteOverride)
class PrerequisiteOverrideAdmin(admin.ModelAdmin):
    list_display = ('course_item', 'profile', 'unlocked_by', 'created_at')
    raw_id_fields = ('course_item', 'profile', 'unlocked_by')


@admin.register(ClassAnnouncement)
class ClassAnnouncementAdmin(admin.ModelAdmin):
    list_display = ('title', 'classroom', 'author', 'is_pinned', 'created_at')
    list_filter = ('is_pinned', 'classroom')
    raw_id_fields = ('classroom', 'author')


@admin.register(Attempt)
class AttemptAdmin(admin.ModelAdmin):
    list_display = ('id', 'course_item', 'profile', 'attempt_number', 'status', 'score', 'max_score', 'cheat_flag', 'started_at')
    list_filter = ('status', 'cheat_flag', 'is_late')
    raw_id_fields = ('course_item', 'profile', 'resource_version')


@admin.register(AntiCheatLog)
class AntiCheatLogAdmin(admin.ModelAdmin):
    list_display = ('profile', 'course_item', 'event_type', 'created_at')
    list_filter = ('event_type',)
    raw_id_fields = ('attempt', 'profile', 'course_item')


@admin.register(ReadingLog)
class ReadingLogAdmin(admin.ModelAdmin):
    list_display = ('profile', 'course_item', 'active_seconds', 'max_page_reached', 'total_pages', 'completion_pct')
    raw_id_fields = ('course_item', 'profile', 'resource_version')


@admin.register(GradeEntry)
class GradeEntryAdmin(admin.ModelAdmin):
    list_display = ('classroom', 'course_item', 'profile', 'source_type', 'normalized_score', 'override_score', 'final_score', 'status', 'is_excused')
    list_filter = ('status', 'source_type', 'is_excused', 'classroom')
    raw_id_fields = ('classroom', 'course_item', 'profile')


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ('id', 'question_type', 'cognitive_level', 'subject', 'grade_level', 'topic', 'owner', 'share_scope', 'is_archived')
    list_filter = ('question_type', 'cognitive_level', 'subject', 'grade_level', 'share_scope', 'is_archived')
    search_fields = ('stem',)
    raw_id_fields = ('owner', 'topic')


class QuizQuestionInline(admin.TabularInline):
    model = QuizQuestion
    extra = 0
    raw_id_fields = ('question',)


@admin.register(Quiz)
class QuizAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'owner', 'subject', 'grade_level', 'tf_scoring_mode', 'review_policy')
    list_filter = ('tf_scoring_mode', 'review_policy', 'subject', 'grade_level')
    search_fields = ('title',)
    raw_id_fields = ('owner',)
    inlines = [QuizQuestionInline]


@admin.register(QuizSubmission)
class QuizSubmissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'quiz', 'attempt', 'auto_score', 'manual_score', 'total_score', 'max_score', 'needs_manual_grading')
    list_filter = ('needs_manual_grading',)
    raw_id_fields = ('attempt', 'quiz', 'graded_by')


@admin.register(EssayAttachment)
class EssayAttachmentAdmin(admin.ModelAdmin):
    list_display = ('id', 'quiz_submission', 'question_id_snapshot', 'original_filename', 'uploaded_at')
    raw_id_fields = ('quiz_submission',)


class RubricCriterionInline(admin.TabularInline):
    model = RubricCriterion
    extra = 1


@admin.register(Rubric)
class RubricAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'owner', 'subject', 'share_scope')
    search_fields = ('title',)
    raw_id_fields = ('owner',)
    inlines = [RubricCriterionInline]


@admin.register(PeerReviewConfig)
class PeerReviewConfigAdmin(admin.ModelAdmin):
    list_display = ('course_item', 'rubric', 'is_enabled', 'reviews_per_student', 'peer_weight_pct', 'teacher_weight_pct', 'is_assigned')
    raw_id_fields = ('course_item', 'rubric')


@admin.register(PeerReviewAssignment)
class PeerReviewAssignmentAdmin(admin.ModelAdmin):
    list_display = ('id', 'course_item', 'reviewer', 'anonymous_label', 'status', 'total_score', 'max_score')
    list_filter = ('status',)
    raw_id_fields = ('course_item', 'submission_attempt', 'reviewer')


@admin.register(PeerReviewScore)
class PeerReviewScoreAdmin(admin.ModelAdmin):
    list_display = ('assignment', 'criterion', 'score')
    raw_id_fields = ('assignment', 'criterion')


@admin.register(JudgeAlias)
class JudgeAliasAdmin(admin.ModelAdmin):
    list_display = ('alias_slug', 'target_type', 'course_item', 'problem', 'contest', 'is_active', 'allow_direct_submit', 'show_testcase_details')
    list_filter = ('target_type', 'is_active', 'allow_direct_submit', 'contest_scoring_mode')
    search_fields = ('alias_slug', 'problem__code', 'contest__key')
    raw_id_fields = ('course_item', 'problem', 'contest', 'created_by')


@admin.register(AliasSubmission)
class AliasSubmissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'alias', 'profile', 'problem', 'submission', 'is_late', 'submitted_at')
    list_filter = ('is_late',)
    raw_id_fields = ('alias', 'attempt', 'profile', 'problem', 'submission')


@admin.register(OpenAccessShare)
class OpenAccessShareAdmin(admin.ModelAdmin):
    list_display = ('access_code', 'display_title', 'owner', 'is_active', 'require_login', 'open_at', 'close_at')
    list_filter = ('is_active', 'require_login', 'require_fullscreen')
    search_fields = ('access_code', 'title', 'resource__title', 'quiz__title', 'owner__user__username')
    raw_id_fields = ('resource', 'quiz', 'pinned_version', 'owner')


@admin.register(OpenSubmission)
class OpenSubmissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'share', 'full_name', 'class_name', 'cohort_label', 'status', 'score', 'max_score', 'violation_count', 'submitted_at')
    list_filter = ('status', 'device_type', 'cheat_flag', 'needs_manual_grading')
    search_fields = ('full_name', 'class_name', 'student_code', 'school_name', 'share__access_code')
    raw_id_fields = ('share', 'resource_version', 'profile')


@admin.register(ExamMatrixTemplate)
class ExamMatrixTemplateAdmin(admin.ModelAdmin):
    list_display = ('title', 'subject', 'grade_level', 'duration_minutes', 'owner', 'updated_at')
    list_filter = ('subject', 'grade_level', 'share_scope')
    raw_id_fields = ('owner', 'subject')


@admin.register(FeedbackCommentTemplate)
class FeedbackCommentTemplateAdmin(admin.ModelAdmin):
    list_display = ('category', 'is_official', 'text', 'owner')
    list_filter = ('category', 'is_official')
    raw_id_fields = ('owner',)


@admin.register(ClassroomParticipationLog)
class ClassroomParticipationLogAdmin(admin.ModelAdmin):
    list_display = ('classroom', 'profile', 'record_type', 'points', 'session_date', 'created_at')
    list_filter = ('record_type', 'session_date', 'classroom')
    raw_id_fields = ('classroom', 'profile', 'recorded_by')


@admin.register(QuickPoll)
class QuickPollAdmin(admin.ModelAdmin):
    list_display = ('code', 'question_text', 'poll_type', 'classroom', 'is_active', 'created_at')
    list_filter = ('poll_type', 'is_active')
    raw_id_fields = ('classroom', 'owner')


@admin.register(QuickPollVote)
class QuickPollVoteAdmin(admin.ModelAdmin):
    list_display = ('poll', 'voter_name', 'selected_key', 'text_response', 'created_at')
    raw_id_fields = ('poll', 'profile')


@admin.register(AiPromptTemplate)
class AiPromptTemplateAdmin(admin.ModelAdmin):
    list_display = ('code', 'title', 'category', 'is_active', 'is_system', 'version', 'updated_by', 'updated_at')
    list_filter = ('category', 'is_active', 'is_system')
    search_fields = ('code', 'title', 'description', 'template_body')
    readonly_fields = ('version', 'created_at', 'updated_at')
    raw_id_fields = ('updated_by',)

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request):
        return bool(request.user and request.user.is_superuser)

    def has_change_permission(self, request, obj=None):
        return bool(request.user and request.user.is_superuser)

    def has_delete_permission(self, request, obj=None):
        if not (request.user and request.user.is_superuser):
            return False
        if obj and obj.is_system:
            return False
        return True


from lms.models.ide import IdeRunnerSetting as _IdeRunnerSetting


@admin.register(_IdeRunnerSetting)
class IdeRunnerSettingAdmin(admin.ModelAdmin):
    list_display = (
        'enabled', 'disable_in_contest', 'execution_mode',
        'max_concurrent', 'cpp_opt_level', 'max_time_limit_sec', 'rate_limit_per_min', 'updated_at',
    )

    def has_add_permission(self, request):
        return not _IdeRunnerSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
