"""Django signals syncing judge.Submission and judge.ContestParticipation into LMS GradeEntry.

All handlers wrap execution in safe exception logging so LMS never disrupts core VNOJ judging.
"""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

from judge.models import ContestParticipation, Submission

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Submission, dispatch_uid='lms_sync_submission_grade')
def handle_submission_saved(sender, instance, **kwargs):
    if instance.status != 'D':
        return
    try:
        from lms.models import AliasSubmission
        alias_sub = (
            AliasSubmission.objects.filter(submission_id=instance.id)
            .select_related(
                'alias__course_item__module__course__classroom',
                'alias__problem',
                'alias__contest',
                'attempt',
                'profile',
            )
            .first()
        )
        if alias_sub is not None:
            from lms.services.judge_alias import sync_alias_submission_grade
            sync_alias_submission_grade(alias_sub)
            return
        from lms.services.sync_vnoj import sync_submission_to_lms
        sync_submission_to_lms(instance)
    except Exception:
        logger.exception('LMS failed to sync Submission #%s', getattr(instance, 'pk', None))


@receiver(post_save, sender=ContestParticipation, dispatch_uid='lms_sync_contest_participation')
def handle_participation_saved(sender, instance, **kwargs):
    if instance.virtual < 0:
        return
    try:
        from lms.services.sync_vnoj import sync_participation_to_lms
        sync_participation_to_lms(instance)
    except Exception:
        logger.exception('LMS failed to sync ContestParticipation #%s', getattr(instance, 'pk', None))
