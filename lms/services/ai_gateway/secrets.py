"""Per-User Encrypted Secret Vault & Granular Access Resolution for Google AI Studio API Keys.

Strict Security Model:
  1. Every API key is encrypted at rest using Fernet (AES-128-CBC + HMAC-SHA256) derived from Django SECRET_KEY.
  2. Each user (Admin / Teacher) owns their own isolated `UserAiApiKey` record (`share_mode='private'` by default).
  3. Another user (teacher or student) can NEVER use someone else's API key unless the key owner EXPLICITLY sets
     `share_mode='shared'` AND adds that user via `shared_users`, `shared_groups`, or `shared_classrooms`.
  4. Raw API keys are NEVER returned in templates, JSON APIs, or logs — only `mask_api_key()` (`AIza••••ABCD`).
"""

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db.models import Q


_DERIVE_SALT = b'csoj-lms-gemini-ai-gateway-v1'


def _build_fernet():
    secret = str(getattr(settings, 'SECRET_KEY', '') or 'csoj-lms-fallback-secret').encode('utf-8')
    digest = hashlib.sha256(_DERIVE_SALT + b':' + secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def mask_api_key(raw_key):
    """Return a non-sensitive masked display string (e.g. 'AIza••••••••9x2Q')."""
    k = (raw_key or '').strip()
    if not k:
        return ''
    if len(k) <= 8:
        return '•' * len(k)
    return f'{k[:4]}{"•" * min(12, len(k) - 8)}{k[-4:]}'


def validate_raw_api_key(raw_key):
    cleaned = (raw_key or '').strip()
    if not cleaned:
        raise ValueError('API Key không được để trống.')
    if len(cleaned) < 16 or any(ch.isspace() for ch in cleaned):
        raise ValueError('Định dạng API Key không hợp lệ (không chứa khoảng trắng, tối thiểu 16 ký tự).')
    return cleaned


def encrypt_api_key(raw_key):
    cleaned = validate_raw_api_key(raw_key)
    return _build_fernet().encrypt(cleaned.encode('utf-8')).decode('ascii')


def decrypt_api_key(ciphertext):
    token = (ciphertext or '').strip()
    if not token:
        return ''
    try:
        return _build_fernet().decrypt(token.encode('ascii')).decode('utf-8').strip()
    except (InvalidToken, ValueError, TypeError):
        return ''


def set_user_gemini_api_key(user, raw_key):
    """Encrypt and save a user's personal Google AI Studio API Key on their own UserAiApiKey record."""
    from lms.models.ai_gateway import UserAiApiKey

    if not user or not getattr(user, 'is_authenticated', False):
        raise ValueError('Cần đăng nhập để lưu API Key cá nhân.')
    cleaned = validate_raw_api_key(raw_key)
    enc = encrypt_api_key(cleaned)
    masked = mask_api_key(cleaned)
    obj, _ = UserAiApiKey.objects.get_or_create(owner=user)
    obj.encrypted_key = enc
    obj.masked_key = masked
    obj.is_active = True
    obj.save(update_fields=['encrypted_key', 'masked_key', 'is_active', 'updated_at'])
    return obj


def delete_user_gemini_api_key(user):
    """Clear a user's personal encrypted API Key (preserves their model-force preferences)."""
    from lms.models.ai_gateway import UserAiApiKey

    if not user or not getattr(user, 'is_authenticated', False):
        return False
    obj = UserAiApiKey.objects.filter(owner=user).first()
    if not obj or not obj.encrypted_key:
        return False
    obj.encrypted_key = ''
    obj.masked_key = ''
    obj.share_mode = 'private'
    obj.save(update_fields=['encrypted_key', 'masked_key', 'share_mode', 'updated_at'])
    return True


def _find_shared_key_for_user(user):
    """Return the first active `UserAiApiKey` explicitly shared with `user` (via user, group, or classroom)."""
    from lms.models.ai_gateway import UserAiApiKey
    from lms.models.course import ClassEnrollment

    if not user or not getattr(user, 'is_authenticated', False):
        return None

    group_ids = list(user.groups.values_list('id', flat=True))
    classroom_ids = list(
        ClassEnrollment.objects.filter(profile__user=user, status='active').values_list('classroom_id', flat=True)
    )

    q = Q(shared_users=user)
    if group_ids:
        q |= Q(shared_groups__in=group_ids)
    if classroom_ids:
        q |= Q(shared_classrooms__in=classroom_ids)

    candidates = (
        UserAiApiKey.objects.select_related('owner')
        .filter(is_active=True, share_mode='shared')
        .exclude(encrypted_key='')
        .exclude(owner=user)
        .filter(q)
        .distinct()
        .order_by('id')
    )
    for rec in candidates:
        raw = decrypt_api_key(rec.encrypted_key)
        if raw:
            return rec, raw
    return None


def resolve_api_key_for_user(user):
    """Strictly resolve the authorized API key for `user`.

    Resolution order (ZERO cross-leakage between users):
      1. `user`'s own active `UserAiApiKey` (always preferred — never consumes someone else's quota).
      2. Explicit shared `UserAiApiKey` where owner set `share_mode='shared'` and granted `user`
         via `shared_users`, `shared_groups`, or `shared_classrooms`.
      3. Never falls back to another user's private key.

    Returns dict: `{'api_key': str, 'key_owner': User|None, 'key_record': UserAiApiKey|None, 'source': str}`
    """
    from lms.models.ai_gateway import UserAiApiKey

    if not user or not getattr(user, 'is_authenticated', False):
        return {'api_key': '', 'key_owner': None, 'key_record': None, 'source': 'none'}

    own = UserAiApiKey.objects.select_related('owner').filter(owner=user, is_active=True).exclude(encrypted_key='').first()
    if own:
        raw = decrypt_api_key(own.encrypted_key)
        if raw:
            return {
                'api_key': raw,
                'key_owner': user,
                'key_record': own,
                'source': 'own_key',
            }

    shared = _find_shared_key_for_user(user)
    if shared:
        rec, raw = shared
        return {
            'api_key': raw,
            'key_owner': rec.owner,
            'key_record': rec,
            'source': 'shared_key',
        }

    return {'api_key': '', 'key_owner': None, 'key_record': None, 'source': 'none'}


def get_user_api_key_status(user):
    """Safe status summary for UI (NEVER exposes raw API key)."""
    from lms.models.ai_gateway import UserAiApiKey

    if not user or not getattr(user, 'is_authenticated', False):
        return {
            'configured': False,
            'has_own_key': False,
            'source': 'none',
            'source_label': 'Chưa cấu hình API Key',
            'masked_key': '',
            'key_owner_username': '',
        }

    own = UserAiApiKey.objects.filter(owner=user).first()
    if own and own.has_key and own.is_active:
        return {
            'configured': True,
            'has_own_key': True,
            'source': 'own_key',
            'source_label': 'API Key cá nhân (mã hóa Fernet riêng của tài khoản này)',
            'masked_key': own.masked_key,
            'key_owner_username': user.username,
            'share_mode': own.share_mode,
        }

    shared = _find_shared_key_for_user(user)
    if shared:
        rec, _raw = shared
        return {
            'configured': True,
            'has_own_key': bool(own and own.has_key),
            'source': 'shared_key',
            'source_label': f'Đang dùng API Key được chia sẻ bởi "{rec.owner.username}"',
            'masked_key': rec.masked_key,
            'key_owner_username': rec.owner.username,
            'share_mode': 'shared',
        }

    return {
        'configured': False,
        'has_own_key': bool(own and own.has_key),
        'source': 'none',
        'source_label': 'Chưa nạp API Key cá nhân (và chưa được ai chia sẻ)',
        'masked_key': own.masked_key if own else '',
        'key_owner_username': '',
        'share_mode': own.share_mode if own else 'private',
    }


def user_has_any_ai_key_access(user):
    return bool(resolve_api_key_for_user(user)['api_key'])
