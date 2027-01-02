from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class OfflineJudgeConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'offline_judge'
    verbose_name = _('Offline Judge')
