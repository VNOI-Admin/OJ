from collections import namedtuple

from django.core.exceptions import ValidationError
from django.db.models import Count, Min, OuterRef, Subquery
from django.utils.translation import gettext as _, gettext_lazy, ngettext

from judge.contest_format.default import DefaultContestFormat
from judge.contest_format.registry import register_contest_format

ParticipationInfo = namedtuple('ParticipationInfo', 'cumtime score tiebreaker format_data')


@register_contest_format('ioi')
class LegacyIOIContestFormat(DefaultContestFormat):
    name = gettext_lazy('IOI (pre-2016)')
    supports_frozen = True
    config_defaults = {'cumtime': False, 'last_score_altering': False}
    """
        cumtime: Specify True if time penalties are to be computed. Defaults to False.
        last_score_altering: Specify True if ties are to be broken by the time of the last score altering submission.
        Defaults to False.
    """

    @classmethod
    def validate(cls, config):
        if config is None:
            return

        if not isinstance(config, dict):
            raise ValidationError('IOI-styled contest expects no config or dict as config')

        for key, value in config.items():
            if key not in cls.config_defaults:
                raise ValidationError('unknown config key "%s"' % key)
            if not isinstance(value, type(cls.config_defaults[key])):
                raise ValidationError('invalid type for config key "%s"' % key)

    def __init__(self, contest, config):
        self.config = self.config_defaults.copy()
        self.config.update(config or {})
        self.contest = contest

    def calculate_participation_info(self, participation, frozen=False) -> ParticipationInfo:
        cumtime = 0
        last_submission_time = 0
        score = 0
        format_data = {}

        submissions = participation.submissions.all()
        if frozen:
            submissions = submissions.filter(submission__date__lt=participation.contest.frozen_time)

        queryset = (submissions.values('problem_id')
                               .filter(points=Subquery(
                                   submissions.filter(problem_id=OuterRef('problem_id'))
                                              .order_by('-points').values('points')[:1]))
                               .annotate(time=Min('submission__date'))
                               .values_list('problem_id', 'time', 'points'))

        for problem_id, time, points in queryset:
            if points:
                dt = (time - participation.start).total_seconds()
                if self.config['last_score_altering']:
                    last_submission_time = max(last_submission_time, dt)
                if self.config['cumtime']:
                    cumtime += dt
            else:
                dt = 0

            format_data[str(problem_id)] = {'points': points, 'time': dt}
            score += points

        return ParticipationInfo(
            cumtime=max(cumtime, 0) if self.config['cumtime'] else last_submission_time,
            score=round(score, self.contest.points_precision),
            tiebreaker=last_submission_time,
            format_data=format_data,
        )

    def update_participation(self, participation):
        actual_info = self.calculate_participation_info(participation)

        participation.cumtime = actual_info.cumtime
        participation.score = actual_info.score
        participation.tiebreaker = actual_info.tiebreaker
        format_data = actual_info.format_data

        if participation.contest.frozen_last_minutes != 0:
            frozen_info = self.calculate_participation_info(participation, frozen=True)
            participation.frozen_cumtime = frozen_info.cumtime
            participation.frozen_score = frozen_info.score
            participation.frozen_tiebreaker = frozen_info.tiebreaker

            # An IE can have a submission result of `None`
            pending = dict(participation.submissions.filter(submission__date__gte=participation.contest.frozen_time)
                                                    .exclude(submission__result__isnull=True)
                                                    .exclude(submission__result__in=['IE', 'CE'])
                                                    .values_list('problem_id').annotate(count=Count('id')))

            for prob, data in format_data.items():
                frozen_data = frozen_info.format_data.get(prob, {})
                data['frozen_points'] = frozen_data.get('points', 0)
                data['frozen_time'] = frozen_data.get('time', 0)
                data['pending'] = pending.get(int(prob), 0)

        participation.format_data = format_data
        participation.save()

    def get_format_data_for_api(self, entry, problem_points, frozen=False):
        if not entry:
            return entry
        if not frozen:
            return {'points': entry.get('points', 0), 'time': entry.get('time', 0)}
        data = {'points': entry.get('frozen_points', 0), 'time': entry.get('frozen_time', 0)}
        # A full score before the freeze cannot change, so it gets no pending badge.
        if entry.get('pending') and data['points'] != problem_points:
            data['pending'] = entry['pending']
        return data

    def get_short_form_display(self):
        yield _('The maximum score submission for each problem will be used.')

        if self.config['last_score_altering']:
            if self.config['cumtime']:
                yield _('Ties will be broken by the sum of the last score altering submission time on problems with '
                        'a non-zero score, followed by the time of the last score altering submission.')
            else:
                yield _('Ties will be broken by the time of the last score altering submission.')
        elif self.config['cumtime']:
            yield _('Ties will be broken by the sum of the last score altering submission time on problems with a '
                    'non-zero score.')
        else:
            yield _('Ties by score will **not** be broken.')

        if self.contest.frozen_last_minutes:
            yield ngettext(
                'The scoreboard will be frozen in the **last %d minute**.',
                'The scoreboard will be frozen in the **last %d minutes**.',
                self.contest.frozen_last_minutes,
            ) % self.contest.frozen_last_minutes
