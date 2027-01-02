from django.urls import path

from offline_judge import views, views_grading, views_moss, views_paper, views_report, views_upload

app_name = 'offline_judge'

urlpatterns = [
    path('', views.ExamListView.as_view(), name='exam_list'),
    path('create/', views.ExamCreateView.as_view(), name='exam_create'),
    path('ajax/problems/', views.ProblemSearchSelect2View.as_view(), name='problem_search'),
    path('<int:pk>/', views.ExamDetailView.as_view(), name='exam_detail'),
    path('<int:pk>/edit/', views.ExamEditView.as_view(), name='exam_edit'),
    path('<int:pk>/delete/', views.ExamDeleteView.as_view(), name='exam_delete'),
    path('<int:pk>/status/', views.ExamToggleStatusView.as_view(), name='exam_toggle_status'),
    path('<int:pk>/reorder-problems/', views.ExamReorderProblemsAjaxView.as_view(), name='exam_reorder_problems'),
    # Feature 2: Upload ZIP, Review, Inline Remap, Batch Remap, Preview, Delete
    path('<int:pk>/upload/', views_upload.ExamUploadReviewView.as_view(), name='exam_upload_review'),
    path('<int:pk>/batch-remap/', views_upload.ExamBatchRemapView.as_view(), name='exam_batch_remap'),
    path('<int:pk>/rematch/', views_upload.ExamRematchView.as_view(), name='exam_rematch'),
    path('<int:pk>/submissions/delete/', views_upload.SubmissionDeleteView.as_view(), name='submission_delete'),
    path(
        '<int:pk>/submissions/<int:sub_pk>/remap/',
        views_upload.SubmissionInlineRemapView.as_view(),
        name='submission_inline_remap',
    ),
    path(
        '<int:pk>/submissions/<int:sub_pk>/select-primary/',
        views_upload.SubmissionSelectPrimaryView.as_view(),
        name='submission_select_primary',
    ),
    path(
        '<int:pk>/submissions/<int:sub_pk>/preview/',
        views_upload.SubmissionSourcePreviewView.as_view(),
        name='submission_source_preview',
    ),
    # Feature 3: Grading, Realtime Progress Polling, Rejudge, Recalculate, History
    path('<int:pk>/grading/', views_grading.ExamGradingDashboardView.as_view(), name='exam_grading'),
    path('<int:pk>/grading/progress/', views_grading.ExamGradingProgressAjaxView.as_view(), name='exam_grading_progress'),
    path('<int:pk>/grading/judge-all/', views_grading.ExamJudgeAllView.as_view(), name='exam_judge_all'),
    path('<int:pk>/grading/recover-queued/', views_grading.ExamRecoverQueuedView.as_view(), name='exam_recover_queued'),
    path('<int:pk>/grading/rejudge-problem/', views_grading.ExamRejudgeProblemView.as_view(), name='exam_rejudge_problem'),
    path('<int:pk>/grading/recalculate/', views_grading.ExamRecalculateScoresView.as_view(), name='exam_recalculate'),
    path(
        '<int:pk>/grading/submissions/<int:sub_pk>/rejudge/',
        views_grading.SubmissionRejudgeSingleView.as_view(),
        name='submission_rejudge_single',
    ),
    path(
        '<int:pk>/grading/submissions/<int:sub_pk>/abort/',
        views_grading.SubmissionAbortView.as_view(),
        name='submission_abort',
    ),
    path('<int:pk>/history/', views_grading.ExamHistoryView.as_view(), name='exam_history'),
    # Feature 4: Ranking Matrix, Per-Problem Stats, Excel Student Matching, Excel Export, Temp Cleanup
    path('<int:pk>/ranking/', views_report.ExamRankingStatsView.as_view(), name='exam_ranking'),
    path('<int:pk>/ranking/import-students/', views_report.ExamImportStudentsView.as_view(), name='exam_import_students'),
    path(
        '<int:pk>/ranking/student-template/',
        views_report.ExamStudentTemplateDownloadView.as_view(),
        name='exam_student_template',
    ),
    path('<int:pk>/ranking/export-excel/', views_report.ExamExportExcelView.as_view(), name='exam_export_excel'),
    path('<int:pk>/cleanup-temp/', views_report.ExamCleanupTempView.as_view(), name='exam_cleanup_temp'),
    # Feature 5: Exam Paper Authoring (VOI Word/PDF) & Encrypted Test/AC Package Builder
    path('<int:pk>/paper/', views_paper.ExamPaperBuilderView.as_view(), name='exam_paper'),
    path('<int:pk>/paper/apply-defaults/', views_paper.ExamPaperApplyDefaultsView.as_view(), name='exam_paper_apply_defaults'),
    path('<int:pk>/paper/build/', views_paper.ExamPaperBuildTriggerView.as_view(), name='exam_paper_build'),
    path('<int:pk>/paper/progress/', views_paper.ExamPaperBuildProgressAjaxView.as_view(), name='exam_paper_progress'),
    path(
        '<int:pk>/paper/download/<str:artifact>/',
        views_paper.ExamPaperDownloadView.as_view(),
        name='exam_paper_download',
    ),
    path('<int:pk>/paper/hide-problems/', views_paper.ExamHideProblemsView.as_view(), name='exam_paper_hide_problems'),
    path('<int:pk>/paper/purge/', views_paper.ExamPurgePackageView.as_view(), name='exam_paper_purge'),
    path(
        '<int:pk>/paper/ac-preview/<int:sub_id>/',
        views_paper.ExamAcSourcePreviewView.as_view(),
        name='exam_paper_ac_preview',
    ),
    # Feature 6: MOSS Plagiarism Detection for Offline Grading
    path('<int:pk>/moss/', views_moss.ExamMossView.as_view(), name='exam_moss'),
    path('<int:pk>/moss/run/', views_moss.ExamMossRunView.as_view(), name='exam_moss_run'),
    path('<int:pk>/moss/progress/', views_moss.ExamMossProgressAjaxView.as_view(), name='exam_moss_progress'),
    path('<int:pk>/moss/delete/', views_moss.ExamMossDeleteView.as_view(), name='exam_moss_delete'),
]
