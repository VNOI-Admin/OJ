from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class OfficialContestConfigApp(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'official_contest'
    verbose_name = _('Kỳ thi chính thức')
