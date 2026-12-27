"""Isolated in-memory SQLite test settings for running `lms` unit tests without touching production DB.

Uses Django's standard MIGRATION_MODULES bypass for SQLite because legacy `judge` migrations
contain MySQL-specific RunSQL (e.g. judge.0089). Actual `lms` migrations are verified separately
with `manage.py makemigrations lms --check --dry-run` and `manage.py sqlmigrate lms 0001`.
"""

import os

_ORIG_FILE = __file__
_SETTINGS_DIR = os.path.abspath(os.path.join(os.path.dirname(_ORIG_FILE), '..', '..', 'dmoj'))
_SETTINGS_FILE = os.path.join(_SETTINGS_DIR, 'settings.py')

__file__ = _SETTINGS_FILE
with open(_SETTINGS_FILE) as _f:
    exec(_f.read(), globals())
__file__ = _ORIG_FILE

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}


MIGRATION_MODULES = {
    'judge': None,
    'lms': None,
    'official_contest': None,
    'offline_judge': None,
}

PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.MD5PasswordHasher',
]

COMPRESS_ENABLED = False
CELERY_TASK_ALWAYS_EAGER = True
LMS_USE_X_ACCEL_REDIRECT = False
LMS_PRIVATE_STORAGE_ROOT = os.path.join(BASE_DIR, 'tmp', 'lms_test_private')
