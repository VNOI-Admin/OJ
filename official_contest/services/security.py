import hashlib
import ipaddress
from datetime import timedelta

from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db.models import F
from django.utils import timezone

from official_contest.models import (
    OfficialContestAuditLog,
    OfficialContestConfig,
    OfficialContestParticipant,
)

ACTIVE_CONFIGS_CACHE_KEY = 'official_contest:active_config_ids'
EXTRA_MINUTES_CACHE_PREFIX = 'official_contest:extra_min:'


def invalidate_official_contest_caches(contest_id=None, profile_id=None):
    cache.delete(ACTIVE_CONFIGS_CACHE_KEY)
    if contest_id and profile_id:
        cache.delete(f'{EXTRA_MINUTES_CACHE_PREFIX}{contest_id}:{profile_id}')


def get_participant_extra_minutes(contest_id: int, profile_id: int) -> int:
    """Fast cached lookup of extra_minutes for a ContestParticipation."""
    key = f'{EXTRA_MINUTES_CACHE_PREFIX}{contest_id}:{profile_id}'
    val = cache.get(key)
    if val is not None:
        return val
    extra = (
        OfficialContestParticipant.objects.filter(
            config__contest_id=contest_id,
            config__is_active=True,
            profile_id=profile_id,
        )
        .values_list('extra_minutes', flat=True)
        .first()
    )
    extra = int(extra or 0)
    cache.set(key, extra, 30)
    return extra


def get_client_ip(request) -> str:
    """Extract true client IP behind Cloudflare / Nginx proxy."""
    for header in ('HTTP_CF_CONNECTING_IP', 'HTTP_X_REAL_IP', 'HTTP_X_FORWARDED_FOR', 'REMOTE_ADDR'):
        raw = (request.META.get(header) or '').strip()
        if not raw:
            continue
        candidate = raw.split(',')[0].strip()
        try:
            ipaddress.ip_address(candidate)
            return candidate
        except ValueError:
            continue
    return ''


def is_ip_in_allowed_cidrs(ip_str: str, allowed_cidrs_text: str) -> bool:
    """Check if `ip_str` belongs to any IP/CIDR line in `allowed_cidrs_text`."""
    lines = [line.strip() for line in (allowed_cidrs_text or '').splitlines() if line.strip() and not line.strip().startswith('#')]
    if not lines:
        return True
    if not ip_str:
        return False
    try:
        client_ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    for line in lines:
        try:
            net = ipaddress.ip_network(line, strict=False)
            if client_ip in net:
                return True
        except ValueError:
            continue
    return False


def verify_seb_request(request, config: OfficialContestConfig) -> bool:
    """
    Verify Safe Exam Browser (SEB) request.
    - Checks SEB User-Agent marker.
    - If `seb_browser_exam_key` is configured, verifies `X-SafeExamBrowser-RequestHash`
      or `X-SafeExamBrowser-ConfigKeyHash` against sha256(url + key).
    """
    ua = (request.META.get('HTTP_USER_AGENT') or '')
    key = (config.seb_browser_exam_key or '').strip()

    req_hash = (request.META.get('HTTP_X_SAFEEXAMBROWSER_REQUESTHASH') or '').strip().lower()
    cfg_hash = (request.META.get('HTTP_X_SAFEEXAMBROWSER_CONFIGKEYHASH') or '').strip().lower()

    if not key:
        return ('seb' in ua.lower()) or bool(req_hash) or bool(cfg_hash)

    # Check exact header match (some simple setups pass key directly) or standard SEB SHA-256(url + key)
    if req_hash == key.lower() or cfg_hash == key.lower():
        return True

    full_url = request.build_absolute_uri()
    candidate_urls = {full_url}
    if full_url.startswith('http://'):
        candidate_urls.add('https://' + full_url[len('http://'):])
    elif full_url.startswith('https://'):
        candidate_urls.add('http://' + full_url[len('https://'):])

    for url_str in candidate_urls:
        expected = hashlib.sha256((url_str + key).encode('utf-8')).hexdigest().lower()
        if req_hash == expected or cfg_hash == expected:
            return True
    return False


def log_audit_event(
    config: OfficialContestConfig,
    event_type: str,
    severity: str = OfficialContestAuditLog.SEV_INFO,
    profile=None,
    ip_address: str = '',
    path: str = '',
    detail: str = '',
    actor=None,
    increment_warning: bool = False,
    throttle_key: str = '',
    throttle_seconds: int = 0,
):
    """Create an OfficialContestAuditLog record with optional rate-limiting."""
    if throttle_key and throttle_seconds > 0:
        if not cache.add(throttle_key, 1, throttle_seconds):
            return None

    log_obj = OfficialContestAuditLog.objects.create(
        config=config,
        profile=profile,
        event_type=event_type,
        severity=severity,
        ip_address=ip_address or None,
        path=(path or '')[:512],
        detail=(detail or '')[:1000],
        actor=actor,
    )
    if increment_warning and profile is not None:
        OfficialContestParticipant.objects.filter(config=config, profile=profile).update(
            warning_count=F('warning_count') + 1,
            updated_at=timezone.now(),
        )
    return log_obj


def delete_django_session(session_key: str):
    """Force-terminate a specific Django session key."""
    if not session_key:
        return
    Session.objects.filter(session_key=session_key).delete()


def get_active_official_config_ids():
    """Return cached list of active OfficialContestConfig IDs currently in/near exam window."""
    ids = cache.get(ACTIVE_CONFIGS_CACHE_KEY)
    if ids is not None:
        return ids

    now = timezone.now()
    # Generous window: starts within next 4 hours and ended less than 12 hours ago (covers extra_minutes)
    ids = list(
        OfficialContestConfig.objects.filter(
            is_active=True,
            contest__start_time__lte=now + timedelta(hours=4),
            contest__end_time__gte=now - timedelta(hours=12),
        ).values_list('id', flat=True)
    )
    cache.set(ACTIVE_CONFIGS_CACHE_KEY, ids, 15)
    return ids


def find_active_official_exam_for_profile(profile):
    """
    Find the active OfficialContestConfig (and its OfficialContestParticipant) currently
    locking `profile`, or (None, None).
    """
    config_ids = get_active_official_config_ids()
    if not config_ids:
        return None, None

    now = timezone.now()
    configs = (
        OfficialContestConfig.objects.filter(id__in=config_ids, is_active=True)
        .select_related('contest', 'contest__organization')
        .prefetch_related('contest__authors', 'contest__curators', 'contest__testers')
    )

    for cfg in configs:
        contest = cfg.contest
        # Never lock authors, curators, or testers of this contest
        if profile.id in contest.editor_ids or profile.id in contest.tester_ids:
            continue

        # Check membership in this official exam
        participant = OfficialContestParticipant.objects.filter(config=cfg, profile=profile).first()
        is_member = participant is not None
        if not is_member:
            if contest.is_private:
                is_member = contest.private_contestants.filter(id=profile.id).exists()
            elif contest.is_organization_private and contest.organization_id:
                is_member = profile.organizations.filter(id=contest.organization_id).exists()
            else:
                is_member = contest.users.filter(user=profile, virtual=0).exists()

        if not is_member:
            continue

        extra_min = participant.extra_minutes if participant else 0
        lock_start = cfg.lock_start_time
        effective_end = contest.end_time + timedelta(minutes=extra_min)

        if lock_start <= now <= effective_end:
            if participant is None:
                participant, _created = OfficialContestParticipant.objects.get_or_create(
                    config=cfg,
                    profile=profile,
                    defaults={
                        'full_name': profile.user.get_full_name() or profile.username_display_override or '',
                    },
                )
            return cfg, participant

    return None, None


def sync_contest_participants(config: OfficialContestConfig):
    """
    Ensure every Profile in `contest.private_contestants` or live `ContestParticipation`
    has a corresponding `OfficialContestParticipant` record for proctor monitoring.
    """
    contest = config.contest
    existing_ids = set(
        OfficialContestParticipant.objects.filter(config=config).values_list('profile_id', flat=True)
    )
    candidate_profiles = {}
    for p in contest.private_contestants.select_related('user').all():
        candidate_profiles[p.id] = p
    for part in contest.users.filter(virtual=0).select_related('user__user'):
        candidate_profiles[part.user_id] = part.user

    to_create = []
    for pid, prof in candidate_profiles.items():
        if pid in existing_ids:
            continue
        to_create.append(
            OfficialContestParticipant(
                config=config,
                profile=prof,
                full_name=(prof.user.get_full_name() or prof.username_display_override or '')[:255],
            )
        )
    if to_create:
        OfficialContestParticipant.objects.bulk_create(to_create, ignore_conflicts=True)
    return len(to_create)
