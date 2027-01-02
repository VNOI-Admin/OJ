import json
import time

from django.conf import settings
from django.core.cache import cache

DEFAULT_TTL = 3600


def _get_redis_client():
    broker_url = getattr(settings, 'CELERY_BROKER_URL', '') or ''
    if not broker_url.startswith(('redis://', 'rediss://', 'unix://')):
        return None
    try:
        import redis

        return redis.Redis.from_url(
            broker_url,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
            decode_responses=True,
        )
    except Exception:
        return None


def set_shared_progress(key: str, percent: int, stage: str, status: str = 'RUNNING', message: str = '', ttl: int = DEFAULT_TTL):
    """
    Store live task progress in Redis (shared across uWSGI and Celery worker processes),
    with automatic fallback to Django cache if Redis is unavailable.
    """
    payload = {
        'percent': max(0, min(100, int(percent))),
        'stage': stage or '',
        'status': status or 'RUNNING',
        'message': message or '',
        'ts': int(time.time()),
    }
    client = _get_redis_client()
    if client is not None:
        try:
            client.setex(key, int(ttl), json.dumps(payload, ensure_ascii=False))
            return payload
        except Exception:
            pass
    cache.set(key, payload, ttl)
    return payload


def get_shared_progress(key: str):
    """Read live task progress from Redis (shared across uWSGI & Celery), fallback to Django cache."""
    client = _get_redis_client()
    if client is not None:
        try:
            raw = client.get(key)
            if raw:
                return json.loads(raw)
        except Exception:
            pass
    return cache.get(key)


def delete_shared_progress(key: str):
    client = _get_redis_client()
    if client is not None:
        try:
            client.delete(key)
        except Exception:
            pass
    cache.delete(key)
