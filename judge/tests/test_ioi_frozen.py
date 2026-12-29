from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from judge.contest_format import IOIContestFormat, LegacyIOIContestFormat
from judge.models import ContestSubmission, Language, Submission, SubmissionTestCase
from judge.models.tests.util import create_contest, create_contest_participation, create_contest_problem


class IOIFrozenTestMixin:
    fixtures = ['language_all.json']

    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.before_freeze = now - timedelta(hours=2)
        cls.after_freeze = now - timedelta(minutes=10)
        contest = create_contest(
            key='frozen', format_name=cls.format_name, frozen_last_minutes=60,
            start_time=now - timedelta(hours=4), end_time=now + timedelta(minutes=30),
        )
        cls.problem = create_contest_problem(contest=contest, problem='frozen', points=100)
        cls.participation = create_contest_participation(contest=contest, user='contestant')

    def submit(self, batches, date, result='PAC'):
        submission = Submission.objects.create(
            user=self.participation.user, problem=self.problem.problem, language=Language.get_python3(),
            contest_object=self.participation.contest, status='CE' if result == 'CE' else 'D', result=result,
        )
        Submission.objects.filter(id=submission.id).update(date=date)
        SubmissionTestCase.objects.bulk_create(
            SubmissionTestCase(submission=submission, case=batch, batch=batch, status='AC', points=points,
                               total=points)
            for batch, points in enumerate(batches, 1)
        )
        ContestSubmission.objects.create(
            submission=submission, problem=self.problem, participation=self.participation, points=sum(batches),
        )
        return submission

    def recompute(self):
        self.participation.recompute_results()
        return self.participation.format_data[str(self.problem.id)]

    def api_entry(self, entry, frozen):
        return self.participation.contest.format.get_format_data_for_api(entry, self.problem.points, frozen)

    def test_post_freeze_improvement_is_hidden(self):
        self.submit([30, 0], self.before_freeze)
        self.submit([30, 70], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 100)
        self.assertEqual(self.participation.frozen_score, 30)
        self.assertEqual(self.api_entry(entry, frozen=False), {'points': 100, 'time': entry['time']})
        self.assertEqual(self.api_entry(entry, frozen=True),
                         {'points': 30, 'time': entry['frozen_time'], 'pending': 1})

    def test_only_post_freeze_submissions(self):
        self.submit([30, 0], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 30)
        self.assertEqual(self.participation.frozen_score, 0)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 0, 'time': 0, 'pending': 1})

    def test_full_score_before_freeze_is_not_pending(self):
        self.submit([30, 70], self.before_freeze)
        self.submit([0, 0], self.after_freeze, result='WA')
        entry = self.recompute()

        self.assertEqual(self.participation.frozen_score, 100)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 100, 'time': entry['frozen_time']})

    def test_compile_error_is_not_pending(self):
        self.submit([30, 0], self.before_freeze)
        self.submit([], self.after_freeze, result='CE')
        entry = self.recompute()

        self.assertEqual(entry['pending'], 0)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 30, 'time': entry['frozen_time']})

    def test_rejudging_post_freeze_submission_is_hidden(self):
        self.submit([30, 0], self.before_freeze)
        submission = self.submit([30, 70], self.after_freeze)
        Submission.objects.filter(id=submission.id).update(status='QU', result=None)
        entry = self.recompute()

        self.assertEqual(self.participation.frozen_score, 30)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 30, 'time': entry['frozen_time']})

    def test_contest_without_freeze(self):
        self.participation.contest.frozen_last_minutes = 0
        self.submit([30, 0], self.before_freeze)
        self.submit([30, 70], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 100)
        self.assertEqual(set(entry), {'points', 'time'})


class LegacyIOIFrozenTestCase(IOIFrozenTestMixin, TestCase):
    format_name = 'ioi'

    def test_frozen_tiebreaker(self):
        self.submit([30, 0], self.before_freeze)
        self.submit([30, 70], self.after_freeze)
        contest = self.participation.contest
        LegacyIOIContestFormat(contest, {'last_score_altering': True}).update_participation(self.participation)

        self.assertEqual(self.participation.tiebreaker, (self.after_freeze - contest.start_time).total_seconds())
        self.assertEqual(self.participation.frozen_tiebreaker,
                         (self.before_freeze - contest.start_time).total_seconds())


class IOIFrozenTestCase(IOIFrozenTestMixin, TestCase):
    format_name = 'ioi16'

    def test_post_freeze_subtask_is_hidden(self):
        self.submit([30, 0], self.before_freeze)
        self.submit([0, 70], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 100)
        self.assertEqual(self.participation.frozen_score, 30)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 30, 'time': 0, 'pending': 1})

    def test_post_freeze_subtask_improvement_is_hidden(self):
        self.submit([10, 0], self.before_freeze)
        self.submit([30, 0], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 30)
        self.assertEqual(self.participation.frozen_score, 10)
        self.assertEqual(self.api_entry(entry, frozen=True), {'points': 10, 'time': 0, 'pending': 1})

    def test_test_data_total_differs_from_contest_points(self):
        self.submit([100, 0], self.before_freeze)
        self.submit([0, 100], self.after_freeze)
        entry = self.recompute()

        self.assertEqual(self.participation.score, 200)
        self.assertEqual(self.participation.frozen_score, 100)
        self.assertEqual(self.api_entry(entry, frozen=True)['points'], 100)

    def test_frozen_cumtime(self):
        self.submit([30, 0], self.before_freeze)
        self.submit([30, 70], self.after_freeze)
        contest = self.participation.contest
        IOIContestFormat(contest, {'cumtime': True}).update_participation(self.participation)

        self.assertEqual(self.participation.cumtime, (self.after_freeze - contest.start_time).total_seconds())
        self.assertEqual(self.participation.frozen_cumtime,
                         (self.before_freeze - contest.start_time).total_seconds())
