from django.urls import path

from lms.views import alias, api, classroom, course_builder, dashboard, data_exchange, gradebook, library, lookups, open_access, organization, peer_review, player, preview, quiz

app_name = 'lms'

urlpatterns = [
    path('', dashboard.dashboard_view, name='dashboard'),

    # Classrooms & Enrollment
    path('classes/', classroom.classroom_list, name='classroom_list'),
    path('classes/create/', classroom.classroom_create, name='classroom_create'),
    path('classes/join/', classroom.classroom_join, name='classroom_join'),
    path('classes/<slug:code>/', classroom.classroom_detail, name='classroom_detail'),
    path('classes/<slug:code>/edit/', classroom.classroom_edit, name='classroom_edit'),
    path('classes/<slug:code>/archive/', classroom.classroom_archive_toggle, name='classroom_archive'),
    path('classes/<slug:code>/roster/', classroom.classroom_roster, name='classroom_roster'),
    path('classes/<slug:code>/announcements/create/', classroom.announcement_create, name='announcement_create'),
    path('classes/<slug:code>/apply-blueprint/', classroom.apply_blueprint_view, name='apply_blueprint'),

    # Master Course Blueprints
    path('blueprints/', classroom.blueprint_list, name='blueprint_list'),
    path('blueprints/create/', classroom.blueprint_create, name='blueprint_create'),
    path('blueprints/<int:course_id>/edit/', classroom.blueprint_edit, name='blueprint_edit'),
    path('blueprints/<int:course_id>/archive/', classroom.blueprint_archive_toggle, name='blueprint_archive'),

    # 3-zone Course Builder (HTMX + SortableJS)
    path('builder/<int:course_id>/', course_builder.course_builder, name='course_builder'),
    path('builder/<int:course_id>/modules/create/', course_builder.module_create, name='module_create'),
    path('builder/modules/<int:module_id>/edit/', course_builder.module_edit, name='module_edit'),
    path('builder/modules/<int:module_id>/delete/', course_builder.module_delete, name='module_delete'),
    path('builder/<int:course_id>/reorder/', course_builder.reorder_structure, name='reorder_structure'),
    path('builder/<int:course_id>/picker/library/', course_builder.picker_library_search, name='picker_library_search'),
    path('builder/<int:course_id>/picker/create/<str:handler_code>/', course_builder.picker_create_form, name='picker_create_form'),
    path('builder/<int:course_id>/picker/csoj/', course_builder.picker_csoj_search, name='picker_csoj_search'),
    path('builder/<int:course_id>/items/add-library/', course_builder.item_add_from_library, name='item_add_from_library'),
    path('builder/<int:course_id>/items/create/<str:handler_code>/', course_builder.item_create_new, name='item_create_new'),
    path('builder/<int:course_id>/items/link-csoj/', course_builder.item_link_csoj, name='item_link_csoj'),
    path('builder/items/<int:item_id>/config/', course_builder.item_config_panel, name='item_config_panel'),
    path('builder/items/<int:item_id>/toggle/', course_builder.item_toggle_visibility, name='item_toggle_visibility'),
    path('builder/items/<int:item_id>/upgrade-version/', course_builder.item_upgrade_version, name='item_upgrade_version'),
    path('builder/items/<int:item_id>/resync-vnoj/', course_builder.item_resync_vnoj, name='item_resync_vnoj'),
    path('builder/items/<int:item_id>/delete/', course_builder.item_delete, name='item_delete'),
    path('builder/prerequisites/<int:prereq_id>/delete/', course_builder.item_delete_prerequisite, name='item_delete_prerequisite'),

    # Resource Library
    path('library/', library.library_list, name='library_list'),
    path('library/create/', library.library_create, name='library_create'),
    path('library/create/<str:handler_code>/', library.library_create, name='library_create_handler'),
    path('library/<int:resource_id>/', library.library_detail, name='library_detail'),
    path('library/<int:resource_id>/edit/', library.library_edit, name='library_edit'),
    path('library/<int:resource_id>/fork/', library.library_fork, name='library_fork'),
    path('library/<int:resource_id>/archive/', library.library_archive, name='library_archive'),
    path('library/<int:resource_id>/delete/', library.library_delete, name='library_delete'),

    # Player & Unified Student Preview
    path('play/<int:item_id>/', player.course_item_play, name='course_item_play'),
    path('preview/item/<int:item_id>/', preview.preview_course_item, name='preview_course_item'),
    path('preview/resource/<int:resource_id>/', preview.preview_resource, name='preview_resource'),
    path('preview/resource/<int:resource_id>/html/<path:asset_path>', preview.preview_resource_html_asset, name='preview_resource_html_asset'),
    path('preview/resource/<int:resource_id>/doc/<str:kind>/', preview.preview_resource_doc_file, name='preview_resource_doc_file'),
    path('preview/quiz/<int:quiz_id>/', preview.preview_quiz, name='preview_quiz'),
    path('preview/csoj/<str:kind>/<str:code>/', preview.preview_csoj_target, name='preview_csoj_target'),

    # LMS Judge Alias (independent Problem/Contest access & direct submit without touching CSOJ core)
    path('a/<slug:alias_slug>/', alias.alias_entry, name='alias_entry'),
    path('a/<slug:alias_slug>/start/', alias.alias_contest_start, name='alias_contest_start'),
    path('a/<slug:alias_slug>/finish/', alias.alias_contest_finish, name='alias_contest_finish'),
    path('a/<slug:alias_slug>/submit/', alias.alias_submit, name='alias_submit'),
    path('a/<slug:alias_slug>/p/<str:problem_code>/', alias.alias_contest_problem, name='alias_contest_problem'),
    path('a/<slug:alias_slug>/p/<str:problem_code>/submit/', alias.alias_submit, name='alias_contest_problem_submit'),
    path('a/<slug:alias_slug>/submissions/partial/', alias.alias_submissions_partial, name='alias_submissions_partial'),
    path('a/<slug:alias_slug>/submission/<int:sub_id>/', alias.alias_submission_detail, name='alias_submission_detail'),
    path('a/<slug:alias_slug>/scoreboard/', alias.alias_scoreboard, name='alias_scoreboard'),
    path('a/<slug:alias_slug>/config/', alias.alias_config_update, name='alias_config_update'),

    # Phase 2 APIs & Secure Asset Serving
    path('api/attempt/<int:attempt_id>/submit/', api.api_attempt_submit, name='api_attempt_submit'),
    path('api/attempt/<int:attempt_id>/progress/', api.api_attempt_progress, name='api_attempt_progress'),
    path('api/anti-cheat/', api.api_anti_cheat, name='api_anti_cheat'),
    path('api/reading-ping/', api.api_reading_ping, name='api_reading_ping'),
    path('api/embed/<int:item_id>/complete/', api.api_embed_self_complete, name='api_embed_self_complete'),
    path('assignment/<int:item_id>/submit/', api.assignment_submit_view, name='assignment_submit'),
    path('assignment/attempt/<int:attempt_id>/grade/', api.assignment_grade_view, name='assignment_grade'),
    path('doc/<int:item_id>/retry-convert/', api.doc_retry_convert, name='doc_retry_convert'),
    path('secure/html/<int:item_id>/<path:asset_path>', api.secure_html_ai_asset, name='secure_html_ai_asset'),
    path('media/html-ai/<int:resource_id>/<str:token>/<str:filename>', api.secure_html_ai_media, name='secure_html_ai_media'),
    path('secure/doc/<int:item_id>/<str:kind>/', api.secure_doc_pdf_file, name='secure_doc_pdf_file'),
    path('secure/assignment/<int:attempt_id>/file/', api.secure_assignment_file, name='secure_assignment_file'),

    # Organization & Catalog Hub (Departments, Subjects, Official/Personal Topics, Tags)
    path('org-hub/', organization.organization_hub, name='organization_hub'),
    path('org-hub/departments/create/', organization.department_create, name='department_create'),
    path('org-hub/departments/<int:dept_id>/edit/', organization.department_edit, name='department_edit'),
    path('org-hub/departments/<int:dept_id>/add-member/', organization.department_add_member, name='department_add_member'),
    path('org-hub/departments/members/<int:membership_id>/remove/', organization.department_remove_member, name='department_remove_member'),
    path('org-hub/subjects/create/', organization.subject_create, name='subject_create'),
    path('org-hub/subjects/<int:subject_id>/edit/', organization.subject_edit, name='subject_edit'),
    path('org-hub/topics/create/', organization.topic_create, name='topic_create'),
    path('org-hub/topics/<int:topic_id>/edit/', organization.topic_edit, name='topic_edit'),
    path('org-hub/topics/<int:topic_id>/delete/', organization.topic_delete, name='topic_delete'),
    path('org-hub/topics/<int:topic_id>/promote/', organization.topic_promote, name='topic_promote'),
    path('org-hub/tags/create/', organization.tag_create, name='tag_create'),
    path('org-hub/tags/<int:tag_id>/edit/', organization.tag_edit, name='tag_edit'),
    path('org-hub/tags/<int:tag_id>/delete/', organization.tag_delete, name='tag_delete'),

    # Inline Quick-Add & Reusable Searchable Lookup APIs (no page reload)
    path('api/quick-add/topic/', organization.api_quick_add_topic, name='api_quick_add_topic'),
    path('api/quick-add/tag/', organization.api_quick_add_tag, name='api_quick_add_tag'),
    path('api/quick-add/rubric/', organization.api_quick_add_rubric, name='api_quick_add_rubric'),
    path('api/lookup/topics/', lookups.lookup_topics, name='lookup_topics'),
    path('api/lookup/problems/', lookups.lookup_problems, name='lookup_problems'),
    path('api/lookup/contests/', lookups.lookup_contests, name='lookup_contests'),
    path('api/lookup/users/', lookups.lookup_users, name='lookup_users'),
    path('api/lookup/questions/', lookups.lookup_questions, name='lookup_questions'),

    # Phase 3: Question Bank, AI Prompt->JSON Import, File Import & Quiz
    path('questions/', quiz.question_bank_list, name='question_bank_list'),
    path('questions/create/', quiz.question_create_or_edit, name='question_create'),
    path('questions/<int:question_id>/edit/', quiz.question_create_or_edit, name='question_edit'),
    path('questions/<int:question_id>/archive/', quiz.question_archive_toggle, name='question_archive'),
    path('questions/ai-import/', quiz.question_ai_import, name='question_ai_import'),
    path('questions/file-import/', quiz.question_file_import, name='question_file_import'),
    path('questions/excel-template/', quiz.download_excel_template, name='download_excel_template'),
    path('quizzes/', quiz.quiz_list, name='quiz_list'),
    path('quizzes/create/', quiz.quiz_create, name='quiz_create'),
    path('quizzes/<int:quiz_id>/delete/', quiz.quiz_delete, name='quiz_delete'),
    path('quizzes/<int:quiz_id>/builder/', quiz.quiz_builder, name='quiz_builder'),
    path('api/quiz/<int:attempt_id>/autosave/', quiz.api_quiz_autosave, name='api_quiz_autosave'),
    path('quiz/<int:attempt_id>/submit/', quiz.quiz_submit_view, name='quiz_submit'),
    path('quiz/item/<int:item_id>/grade/', quiz.quiz_manual_grade, name='quiz_manual_grade'),
    path('secure/quiz/attachment/<int:attachment_id>/', quiz.secure_essay_attachment, name='secure_essay_attachment'),

    # Open Access Learning (QR / Link / Code — Guest & Student entry + Teacher Projector & Gradebook)
    path('go/', open_access.open_code_portal, name='open_code_portal'),
    path('open/<str:code>/', open_access.open_share_checkin, name='open_share_checkin'),
    path('open/<str:code>/play/', open_access.open_share_play, name='open_share_play'),
    path('open/<str:code>/receipt/<int:sub_id>/', open_access.open_share_receipt, name='open_share_receipt'),
    path('open/<str:code>/html/<path:asset_path>', open_access.open_html_ai_asset, name='open_html_ai_asset'),
    path('open/<str:code>/doc/<str:kind>/', open_access.open_doc_pdf_file, name='open_doc_pdf_file'),
    path('open/<str:code>/api/submit/', open_access.open_api_submit, name='open_api_submit'),
    path('open/<str:code>/api/progress/', open_access.open_api_progress, name='open_api_progress'),
    path('open/<str:code>/api/anti-cheat/', open_access.open_api_anti_cheat, name='open_api_anti_cheat'),
    path('open/<str:code>/api/expire/', open_access.open_api_expire, name='open_api_expire'),
    path('open/<str:code>/api/reading-ping/', open_access.open_api_reading_ping, name='open_api_reading_ping'),

    path('open-manage/', open_access.open_manage_dashboard, name='open_manage_dashboard'),
    path('open-manage/export.xlsx', open_access.open_share_export_xlsx, name='open_manage_export_xlsx'),
    path('open-manage/quick-create/', open_access.open_share_quick_create, name='open_share_quick_create'),
    path('open-manage/<int:share_id>/', open_access.open_share_detail, name='open_share_detail'),
    path('open-manage/<int:share_id>/projector/', open_access.open_share_projector, name='open_share_projector'),
    path('open-manage/<int:share_id>/live-stats/', open_access.open_share_live_stats_partial, name='open_share_live_stats'),
    path('open-manage/<int:share_id>/qr.png', open_access.open_share_qr_png, name='open_share_qr_png'),
    path('open-manage/<int:share_id>/toggle/', open_access.open_share_toggle, name='open_share_toggle'),
    path('open-manage/<int:share_id>/regen-code/', open_access.open_share_regen_code, name='open_share_regen_code'),
    path('open-manage/<int:share_id>/sync-policy/', open_access.open_share_sync_source_policy, name='open_share_sync_source_policy'),
    path('open-manage/<int:share_id>/export.xlsx', open_access.open_share_export_xlsx, name='open_share_export_xlsx'),
    path('open-manage/<int:share_id>/grade/<int:sub_id>/', open_access.open_submission_manual_grade, name='open_submission_manual_grade'),
    path('open-manage/<int:share_id>/unlock/<int:sub_id>/', open_access.open_submission_unlock, name='open_submission_unlock'),
    path('open-manage/<int:share_id>/delete-sub/<int:sub_id>/', open_access.open_submission_delete, name='open_submission_delete'),

    # Phase 4: Rubric, Anonymous Peer Review & Unified Gradebook
    path('rubrics/', peer_review.rubric_list, name='rubric_list'),
    path('rubrics/create/', peer_review.rubric_create, name='rubric_create'),
    path('rubrics/<int:rubric_id>/', peer_review.rubric_detail, name='rubric_detail'),
    path('peer-review/item/<int:item_id>/manage/', peer_review.peer_review_manage, name='peer_review_manage'),
    path('peer-review/inbox/', peer_review.peer_review_inbox, name='peer_review_inbox'),
    path('peer-review/evaluate/<int:assignment_id>/', peer_review.peer_review_evaluate, name='peer_review_evaluate'),
    path('classes/<slug:code>/gradebook/', gradebook.classroom_gradebook, name='classroom_gradebook'),
    path('classes/<slug:code>/gradebook/override/', gradebook.gradebook_override, name='gradebook_override'),
    path('classes/<slug:code>/gradebook/export.xlsx', gradebook.gradebook_export_xlsx, name='gradebook_export_xlsx'),
    path('classes/<slug:code>/gradebook/export.<str:fmt>', gradebook.gradebook_export_format, name='gradebook_export_format'),

    # Unified Reusable Data Exchange (Excel / JSON / AI Prompt Import + Excel / CSV / PDF Export)
    path('data/', data_exchange.data_exchange_hub, name='data_exchange_hub'),
    path('data/<slug:slug>/import/', data_exchange.data_exchange_import, name='data_exchange_import'),
    path('data/<slug:slug>/template/<str:fmt>/', data_exchange.data_exchange_template, name='data_exchange_template'),
    path('data/<slug:slug>/export/<str:fmt>/', data_exchange.data_exchange_export, name='data_exchange_export'),
]
