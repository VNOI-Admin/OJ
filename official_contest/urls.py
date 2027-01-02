from django.urls import path

from official_contest import views

app_name = 'official_contest'

urlpatterns = [
    path('', views.OfficialContestListView.as_view(), name='list'),
    path('create/', views.OfficialContestCreateView.as_view(), name='create'),
    path('telemetry/', views.SoftTelemetryAjaxView.as_view(), name='telemetry'),
    path('<str:contest_key>/config/', views.OfficialContestEditView.as_view(), name='config'),
    path('<str:contest_key>/delete/', views.OfficialContestDeleteConfigView.as_view(), name='delete'),
    path('<str:contest_key>/toggle-ranking/', views.OfficialContestToggleRankingView.as_view(), name='toggle_ranking'),
    path('<str:contest_key>/proctor/', views.ProctorDashboardView.as_view(), name='proctor'),
    path('<str:contest_key>/proctor/data/', views.ProctorDashboardAjaxView.as_view(), name='proctor_data'),
    path('<str:contest_key>/proctor/action/', views.ProctorActionView.as_view(), name='proctor_action'),
    path('<str:contest_key>/accounts/', views.BulkAccountManageView.as_view(), name='accounts'),
    path('<str:contest_key>/accounts/template/', views.DownloadAccountTemplateView.as_view(), name='account_template'),
    path('<str:contest_key>/accounts/download/', views.DownloadGeneratedCredentialsView.as_view(), name='download_credentials'),
    path('<str:contest_key>/export/', views.PostExamExportView.as_view(), name='export'),
    path('<str:contest_key>/export/excel/', views.ExportOfficialExcelView.as_view(), name='export_excel'),
    path('<str:contest_key>/export/sources-zip/', views.ExportOfficialSourcesZipView.as_view(), name='export_sources_zip'),
]
