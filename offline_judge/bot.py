from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction

OFFLINE_BOT_USERNAME = 'offline_judge_bot'
OFFLINE_BOT_PROFILE_ID_CACHE_KEY = 'offline_judge:bot_profile_id'
OFFLINE_BOT_CACHE_TIMEOUT = 3600


def can_manage_offline_judge(user):
    """Return True if user is authenticated and allowed to access offline_judge."""
    if not user or not user.is_authenticated:
        return False
    return bool(
        user.is_superuser
        or user.is_staff
        or user.has_perm('offline_judge.manage_exam')
        or user.has_perm('offline_judge.build_exam_package')
    )


def can_build_exam_package(user):
    """Return True if user can author exam papers and export encrypted test/solution packages."""
    if not user or not user.is_authenticated:
        return False
    return bool(
        user.is_superuser
        or user.is_staff
        or user.has_perm('offline_judge.build_exam_package')
        or user.has_perm('offline_judge.manage_exam')
    )


def get_offline_bot_profile():
    """Return (creating if needed) the dedicated unlisted Profile used for offline submissions."""
    from judge.models import Profile

    User = get_user_model()
    with transaction.atomic():
        user, created = User.objects.get_or_create(
            username=OFFLINE_BOT_USERNAME,
            defaults={
                'is_active': False,
                'is_staff': False,
                'is_superuser': False,
                'first_name': 'Offline',
                'last_name': 'Judge Bot',
            },
        )
        if created:
            user.set_unusable_password()
            user.save(update_fields=['password'])

        profile, p_created = Profile.objects.get_or_create(
            user=user,
            defaults={
                'is_unlisted': True,
                'username_display_override': 'Offline Judge',
            },
        )
        if not p_created and not profile.is_unlisted:
            profile.is_unlisted = True
            profile.save(update_fields=['is_unlisted'])

    cache.set(OFFLINE_BOT_PROFILE_ID_CACHE_KEY, profile.id, OFFLINE_BOT_CACHE_TIMEOUT)
    return profile


def get_offline_bot_profile_id():
    """Fast cached lookup of the offline bot Profile ID, or None if not created yet."""
    profile_id = cache.get(OFFLINE_BOT_PROFILE_ID_CACHE_KEY)
    if profile_id is not None:
        return profile_id or None

    from judge.models import Profile

    profile_id = (
        Profile.objects.filter(user__username=OFFLINE_BOT_USERNAME)
        .values_list('id', flat=True)
        .first()
    )
    # Cache 0 as sentinel when bot doesn't exist yet so we don't hit DB on every public request
    cache.set(OFFLINE_BOT_PROFILE_ID_CACHE_KEY, profile_id or 0, OFFLINE_BOT_CACHE_TIMEOUT)
    return profile_id


def is_offline_submission(submission):
    """Check whether a judge.Submission belongs to the offline judge system."""
    bot_id = get_offline_bot_profile_id()
    if bot_id is not None and submission.user_id == bot_id:
        return True
    return False


def exclude_offline_submissions(queryset):
    """Exclude submissions belonging to the offline judge bot from public querysets."""
    bot_id = get_offline_bot_profile_id()
    if bot_id is not None:
        return queryset.exclude(user_id=bot_id)
    return queryset

