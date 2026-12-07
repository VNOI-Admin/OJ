from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from judge.models import Problem, ProblemData, ProblemGroup, ProblemTestCase


class UnbatchProblemTestCase(TestCase):
    def setUp(self):
        group = ProblemGroup.objects.create(name='g', full_name='G')
        self.problem = Problem.objects.create(code='unb', name='Unb', description='', group=group,
                                              time_limit=1, memory_limit=262144, points=100, partial=False)
        data = ProblemData(problem=self.problem)
        data.generator.name = 'unb/gen.py'  # generator => no zip files needed
        data.save()

        # batch of 3 worth 30, single case worth 5, batch of 4 worth 70
        layout = [('S', 30)] + [('C', None)] * 3 + [('E', None), ('C', 5), ('S', 70)] + [('C', None)] * 4
        for order, (type, points) in enumerate(layout):
            ProblemTestCase.objects.create(dataset=self.problem, order=order, type=type, points=points,
                                           is_pretest=False, generator_args=str(order))

    @mock.patch('judge.models.problem_data_storage')
    def test_unbatch(self, storage):
        call_command('unbatch_problem', 'unb', stdout=mock.MagicMock())

        cases = self.problem.cases.order_by('order')
        self.assertEqual({c.type for c in cases}, {'C'})
        # lcm(3, 4) = 12
        self.assertEqual([c.points for c in cases], [120] * 3 + [60] + [210] * 4)
        self.problem.refresh_from_db()
        self.assertTrue(self.problem.partial)
        storage.save.assert_called_once()

    @mock.patch('judge.models.problem_data_storage')
    def test_dry_run_changes_nothing(self, storage):
        call_command('unbatch_problem', 'unb', '--dry-run', stdout=mock.MagicMock())

        self.assertEqual(self.problem.cases.filter(type='S').count(), 2)
        storage.save.assert_not_called()
