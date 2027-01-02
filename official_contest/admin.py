from django.contrib import admin

from official_contest.models import (
    OfficialContestAuditLog,
    OfficialContestConfig,
    OfficialContestParticipant,
)


@admin.register(OfficialContestConfig)
class OfficialContestConfigAdmin(admin.ModelAdmin):
    list_display = (
        'contest',
        'is_active',
        'enforce_lockdown',
        'single_session_mode',
        'ip_binding_mode',
        'require_seb',
        'is_ranking_published',
        'public_ranking_slug',
        'updated_at',
    )
    list_filter = (
        'is_active',
        'enforce_lockdown',
        'single_session_mode',
        'ip_binding_mode',
        'require_seb',
        'is_ranking_published',
    )
    search_fields = ('contest__key', 'contest__name', 'public_ranking_slug', 'public_ranking_title')
    raw_id_fields = ('contest', 'created_by')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(OfficialContestParticipant)
class OfficialContestParticipantAdmin(admin.ModelAdmin):
    list_display = (
        'config',
        'profile',
        'student_code',
        'full_name',
        'class_school',
        'bound_ip',
        'last_ip',
        'extra_minutes',
        'warning_count',
        'is_suspended',
        'last_seen_at',
    )
    list_filter = ('config', 'is_generated_account', 'is_suspended')
    search_fields = ('student_code', 'full_name', 'class_school', 'profile__user__username', 'bound_ip', 'last_ip')
    raw_id_fields = ('config', 'profile')


@admin.register(OfficialContestAuditLog)
class OfficialContestAuditLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'config', 'profile', 'severity', 'event_type', 'ip_address', 'path', 'actor')
    list_filter = ('config', 'severity', 'event_type')
    search_fields = ('profile__user__username', 'ip_address', 'path', 'detail')
    raw_id_fields = ('config', 'profile', 'actor')
    readonly_fields = ('created_at',)
