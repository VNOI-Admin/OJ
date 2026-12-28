"""Encrypted local secret storage for the Google AI Studio (Gemini) API key.

Security guarantees:
  1. Key is encrypted at rest using Fernet (AES-128-CBC + HMAC-SHA256) derived from Django SECRET_KEY.
  2. Stored strictly outside MEDIA_ROOT under `LMS_PRIVATE_STORAGE_ROOT/secrets/gemini_api_key.enc` with `0o600` perms.
  3. Never returned in full to templates, logs, or API responses — only `mask_api_key()` (`AIza••••1234`).
  4. Fallback order: encrypted local secret file -> `settings.LMS_GEMINI_API_KEY` -> `os.environ['GEMINI_API_KEY']`.
"""

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

from lms.services.storage import get_private_storage_root


_SECRET_REL_DIR = 'secrets'
_KEY_FILENAME = 'gemini_api_key.enc'
_DERIVE_SALT = b'csoj-lms-gemini-ai-gateway-v1'


def _build_fernet():
    secret = str(getattr(settings, 'SECRET_KEY', '') or 'csoj-lms-fallback-secret').encode('utf-8')
    digest = hashlib.sha256(_DERIVE_SALT + b':' + secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _key_file_path():
    root = get_private_storage_root()
    sec_dir = os.path.join(root, _SECRET_REL_DIR)
    os.makedirs(sec_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(sec_dir, 0o700)
    except OSError:
        pass
    return os.path.join(sec_dir, _KEY_FILENAME)


def mask_api_key(raw_key):
    """Return a non-sensitive masked display string (e.g. 'AIza••••••••9x2Q')."""
    k = (raw_key or '').strip()
    if not k:
        return ''
    if len(k) <= 8:
        return '•' * len(k)
    return f'{k[:4]}{"•" * min(12, len(k) - 8)}{k[-4:]}'


def set_gemini_api_key(raw_key):
    """Encrypt and atomically persist the Google AI Studio API key on local disk (0o600)."""
    cleaned = (raw_key or '').strip()
    if not cleaned:
        raise ValueError('API Key không được để trống.')
    if len(cleaned) < 16 or any(ch.isspace() for ch in cleaned):
        raise ValueError('Định dạng API Key không hợp lệ (không chứa khoảng trắng, tối thiểu 16 ký tự).')

    token = _build_fernet().encrypt(cleaned.encode('utf-8'))
    path = _key_file_path()
    tmp_path = f'{path}.tmp.{os.getpid()}'
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(token)
        os.replace(tmp_path, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return mask_api_key(cleaned)


def delete_gemini_api_key():
    """Remove the locally stored encrypted API key file if present."""
    path = _key_file_path()
    if os.path.isfile(path):
        os.remove(path)
        return True
    return False


def _read_encrypted_file_key():
    path = _key_file_path()
    if not os.path.isfile(path):
        return ''
    try:
        with open(path, 'rb') as fh:
            token = fh.read().strip()
        if not token:
            return ''
        return _build_fernet().decrypt(token).decode('utf-8').strip()
    except (OSError, InvalidToken, ValueError):
        return ''


def get_gemini_api_key():
    """Resolve active Google AI Studio API key (local encrypted file > Django setting > env var)."""
    file_key = _read_encrypted_file_key()
    if file_key:
        return file_key
    setting_key = str(getattr(settings, 'LMS_GEMINI_API_KEY', '') or '').strip()
    if setting_key:
        return setting_key
    env_key = str(os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY') or '').strip()
    return env_key


def get_api_key_status():
    """Safe status summary for Admin UI (NEVER exposes raw API key)."""
    file_key = _read_encrypted_file_key()
    if file_key:
        return {
            'configured': True,
            'source': 'encrypted_file',
            'source_label': 'Tệp mã hóa bí mật trên máy (Fernet 0600)',
            'masked_key': mask_api_key(file_key),
            'has_local_file': True,
        }
    setting_key = str(getattr(settings, 'LMS_GEMINI_API_KEY', '') or '').strip()
    if setting_key:
        return {
            'configured': True,
            'source': 'django_settings',
            'source_label': 'Cấu hình dmoj/local_settings.py (LMS_GEMINI_API_KEY)',
            'masked_key': mask_api_key(setting_key),
            'has_local_file': False,
        }
    env_key = str(os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_API_KEY') or '').strip()
    if env_key:
        return {
            'configured': True,
            'source': 'environment',
            'source_label': 'Biến môi trường hệ thống (GEMINI_API_KEY)',
            'masked_key': mask_api_key(env_key),
            'has_local_file': False,
        }
    return {
        'configured': False,
        'source': 'none',
        'source_label': 'Chưa cấu hình khóa API',
        'masked_key': '',
        'has_local_file': False,
    }
