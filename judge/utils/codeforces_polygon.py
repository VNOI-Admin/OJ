import json
import math
import os
import tempfile
import zipfile
from typing import BinaryIO, List, Union

from django.conf import settings
from django.core.files import File
from django.db import transaction
from lxml import etree as ET

from judge.models import Language, Problem, ProblemData, ProblemGroup, ProblemTestCase, ProblemType, Profile
from judge.utils.problem_data import ProblemDataCompiler

__all__ = ['ImportPolygonError', 'PolygonImporter']


class ImportPolygonError(Exception):
    pass


class PolygonImporter:
    def __init__(
            self,
            package: Union[str, BinaryIO],
            code: str,
            authors: List[Profile] = None,
            curators: List[Profile] = None,
            do_update: bool = False,
            interactive: bool = True,
            config=None,
    ):
        if not interactive and config is None:
            raise ImportPolygonError('config must be provided if interactive is False')
        self.interactive = interactive
        self.config = config

        # Let's validate the problem code right now.
        # We don't want to have done everything and still fail
        # because of invalid problem code.
        Problem._meta.get_field('code').run_validators(code)
        if Problem.objects.filter(code=code).exists():
            if not do_update:
                raise ImportPolygonError(f'problem with code {code} already exists')
        elif do_update:
            raise ImportPolygonError(f'problem with code {code} not found')

        self.package = zipfile.ZipFile(package, 'r')
        if 'problem.xml' not in self.package.namelist():
            raise ImportPolygonError('problem.xml not found')

        self.root = ET.fromstring(self.package.read('problem.xml'))

        # A dictionary to hold all problem information.
        self.meta = {}
        self.meta['code'] = code
        self.meta['authors'] = authors or []
        self.meta['curators'] = curators or []

        self.validate()

    def validate(self):
        testset = self.root.find('.//testset[@name="tests"]')
        if testset is None:
            raise ImportPolygonError('testset tests not found')

        if len(testset.find('tests').getchildren()) == 0:
            raise ImportPolygonError('no testcases found')

        input_path_pattern = testset.find('input-path-pattern').text
        input_path = input_path_pattern % 1
        if input_path not in self.package.namelist():
            raise ImportPolygonError('not full package')

    def run(self):
        try:
            self.meta['tmp_dir'] = tempfile.TemporaryDirectory()
            self.parse_assets()
            self.parse_tests()
            # Statements, tutorial and solutions are intentionally not imported, only tests.
            self.parse_name()
            self.update_or_create_problem()
        finally:
            self.meta['tmp_dir'].cleanup()

    def log(self, *args, **kwargs):
        if self.interactive:
            print(*args, **kwargs)

    def parse_assets(self):
        # Parse interactor
        interactor = self.root.find('.//interactor')
        if interactor is None:
            self.log('Use standard grader.')
            self.meta['grader'] = 'standard'
        else:
            self.log('Found interactor. Use interactive grader.')
            self.meta['grader'] = 'interactive'
            self.meta['custom_grader'] = os.path.join(self.meta['tmp_dir'].name, 'interactor.cpp')

            source = interactor.find('source')
            if source is None:
                raise ImportPolygonError('interactor source not found. how possible?')

            path = source.get('path')
            if not path.lower().endswith('.cpp'):
                raise ImportPolygonError('interactor must use C++')

            with open(self.meta['custom_grader'], 'wb') as f:
                f.write(self.package.read(path))

            self.log('NOTE: checker is ignored when using interactive grader.')
            self.log('If you use custom checker, please merge it with the interactor.')
            self.meta['checker'] = 'standard'
            return

        # Parse checker
        checker = self.root.find('.//checker')
        if checker is None:
            raise ImportPolygonError('checker not found')

        if checker.get('type') != 'testlib':
            raise ImportPolygonError('not a testlib checker. how possible?')

        checker_name = checker.get('name')
        if checker_name is None:
            self.meta['checker'] = 'bridged'
        else:
            if checker_name in ['std::hcmp.cpp', 'std::ncmp.cpp', 'std::wcmp.cpp']:
                self.meta['checker'] = 'standard'
                self.log('Use standard checker.')
            elif checker_name in ['std::rcmp4.cpp', 'std::rcmp6.cpp', 'std::rcmp9.cpp']:
                self.meta['checker'] = 'floats'
                self.meta['checker_args'] = {'precision': int(checker_name[9])}
                self.log(f'Use floats checker with precision {self.meta["checker_args"]["precision"]}.')
            elif checker_name == 'std::fcmp.cpp':
                self.meta['checker'] = 'identical'
                self.log('Use identical checker.')
            elif checker_name == 'std::lcmp.cpp':
                self.meta['checker'] = 'linecount'
                self.log('Use linecount checker.')
            else:
                self.meta['checker'] = 'bridged'

        if self.meta['checker'] == 'bridged':
            self.log('Use custom checker.')

            source = checker.find('source')
            if source is None:
                raise ImportPolygonError('checker source not found. how possible?')

            # TODO: support more checkers?
            path = source.get('path')
            if not path.lower().endswith('.cpp'):
                raise ImportPolygonError('checker must use C++')

            self.meta['checker_args'] = {
                'files': 'checker.cpp',
                'lang': 'CPP20',
                'type': 'testlib',
            }

            judging = self.root.find('.//judging')
            if judging is not None and judging.get('treat-points-from-checker-as-percent', '') == 'true':
                self.meta['checker_args']['treat_checker_points_as_percentage'] = True

            self.meta['custom_checker'] = os.path.join(self.meta['tmp_dir'].name, 'checker.cpp')
            with open(self.meta['custom_checker'], 'wb') as f:
                f.write(self.package.read(path))

    def parse_tests(self):
        testset = self.root.find('.//testset[@name="tests"]')
        if testset is None:
            raise ImportPolygonError('testset tests not found')

        if len(testset.find('tests').getchildren()) == 0:
            raise ImportPolygonError('no testcases found')

        # Polygon specifies the time limit in ms and memory limit in bytes,
        # while DMOJ uses seconds and kilobytes.
        self.meta['time_limit'] = float(testset.find('time-limit').text) / 1000
        self.meta['memory_limit'] = int(testset.find('memory-limit').text) // 1024

        if hasattr(settings, 'DMOJ_PROBLEM_MIN_MEMORY_LIMIT'):
            self.meta['memory_limit'] = max(self.meta['memory_limit'], settings.DMOJ_PROBLEM_MIN_MEMORY_LIMIT)
        if hasattr(settings, 'DMOJ_PROBLEM_MAX_MEMORY_LIMIT'):
            self.meta['memory_limit'] = min(self.meta['memory_limit'], settings.DMOJ_PROBLEM_MAX_MEMORY_LIMIT)

        self.log(f'Time limit: {self.meta["time_limit"]}s')
        self.log(f'Memory limit: {self.meta["memory_limit"] // 1024}MB')

        self.meta['cases_data'] = []
        self.meta['batches'] = {}
        self.meta['normal_cases'] = []
        self.meta['zipfile'] = os.path.join(self.meta['tmp_dir'].name, 'tests.zip')

        # Tests can be aggregated into batches (called groups in Polygon).
        # Each batch can have one of two point policies:
        #    - complete-group: contestant gets points only if all tests in the batch are solved.
        #    - each-test: contestant gets points for each test solved
        # Our judge only supports complete-group batches.
        # For each-test batches, their tests are added as normal tests.
        # Each batch can also have a list of dependencies, which are other batches
        # that must be fully solved before the batch is run.
        # Dependencies are mapped to the `dependencies` field of batches in init.yml.
        # If a dependency is not imported as a batch (each-test or ignored zero-point batches),
        # its tests are added to the dependent batch instead.
        # Our judge does cache result for each test, so the same test will not be run twice.
        # In addition, we only support dependencies for complete-group batches.
        # (Technically, we could support dependencies for each-test batch by splitting it
        # into multiple complete-group batches, but that's too complicated)

        groups = testset.find('groups')
        if groups is not None:
            for group in groups.getchildren():
                name = group.get('name')
                points = float(group.get('points', 0))
                points_policy = group.get('points-policy')
                dependencies = group.find('dependencies')
                if dependencies is None:
                    dependencies = []
                else:
                    dependencies = [d.get('group') for d in dependencies.getchildren()]

                assert points_policy in ['complete-group', 'each-test']
                if points_policy == 'each-test' and len(dependencies) > 0:
                    raise ImportPolygonError(
                        'dependencies are only supported for batches with complete-group point policy',
                    )

                self.meta['batches'][name] = {
                    'name': name,
                    'points': points,
                    'points_policy': points_policy,
                    'dependencies': dependencies,
                    'cases': [],
                }

        with zipfile.ZipFile(self.meta['zipfile'], 'w') as tests_zip:
            input_path_pattern = testset.find('input-path-pattern').text
            answer_path_pattern = testset.find('answer-path-pattern').text
            for i, test in enumerate(testset.find('tests').getchildren()):
                points = float(test.get('points', 0))
                input_path = input_path_pattern % (i + 1)
                answer_path = answer_path_pattern % (i + 1)
                input_file = f'{(i + 1):02d}.inp'
                output_file = f'{(i + 1):02d}.out'

                tests_zip.writestr(input_file, self.package.read(input_path))
                tests_zip.writestr(output_file, self.package.read(answer_path))

                self.meta['cases_data'].append({
                    'index': i,
                    'input_file': input_file,
                    'output_file': output_file,
                    'points': points,
                })

                group = test.get('group', '')
                if group in self.meta['batches']:
                    self.meta['batches'][group]['cases'].append(i)
                else:
                    self.meta['normal_cases'].append(i)

        # Keep all groups around to resolve dependencies on groups that are not imported as batches
        original_batches = self.meta['batches']

        for batch in original_batches.values():
            if batch['points_policy'] == 'each-test':
                self.meta['normal_cases'] += batch['cases']

        self.meta['batches'] = {
            name: batch for name, batch in original_batches.items() if batch['points_policy'] == 'complete-group'
        }

        # Normalize points if necessary
        # Polygon allows fractional points, but DMOJ does not
        all_points = [batch['points'] for batch in self.meta['batches'].values()] + \
                     [self.meta['cases_data'][i]['points'] for i in self.meta['normal_cases']]
        if any(not p.is_integer() for p in all_points):
            self.log('Found fractional points. Normalize to integers.')
            all_points = [int(p * 1000) for p in all_points]
            gcd = math.gcd(*all_points)
            for batch in self.meta['batches'].values():
                batch['points'] = int(batch['points'] * 1000) // gcd
            for i in self.meta['normal_cases']:
                case_data = self.meta['cases_data'][i]
                case_data['points'] = int(case_data['points'] * 1000) // gcd

        total_points = (sum(b['points'] for b in self.meta['batches'].values()) +
                        sum(self.meta['cases_data'][i]['points'] for i in self.meta['normal_cases']))
        if total_points == 0:
            self.log('Total points is zero. Set partial to False.')
            self.meta['partial'] = False
        else:
            self.log('Total points is non-zero. Set partial to True.')
            self.meta['partial'] = True

        if self.meta['partial']:
            # Ignore zero-point batches
            zero_point_batches = [name for name, batch in self.meta['batches'].items() if batch['points'] == 0]
            if len(zero_point_batches) > 0:
                if self.interactive:
                    self.log('Found zero-point batches:', ', '.join(zero_point_batches))
                    self.log('Would you like to ignore them (y/n)? ', end='', flush=True)
                    ignore_zero_point_batches = input().lower() in ['y', 'yes']
                else:
                    ignore_zero_point_batches = self.config.get('ignore_zero_point_batches', False)

                if ignore_zero_point_batches:
                    self.meta['batches'] = {
                        name: batch for name, batch in self.meta['batches'].items() if batch['points'] > 0
                    }
                    self.log(f'Ignored {len(zero_point_batches)} zero-point batches.')

            # Ignore zero-point cases
            zero_point_cases_count = len([
                idx for idx in self.meta['normal_cases'] if self.meta['cases_data'][idx]['points'] == 0
            ])
            if zero_point_cases_count > 0:
                if self.interactive:
                    self.log(f'Found {zero_point_cases_count} zero-point tests.')
                    self.log('Would you like to ignore them (y/n)? ', end='', flush=True)
                    ignore_zero_point_cases = input().lower() in ['y', 'yes']
                else:
                    ignore_zero_point_cases = self.config.get('ignore_zero_point_cases', False)

                if ignore_zero_point_cases:
                    self.meta['normal_cases'] = [
                        idx for idx in self.meta['normal_cases'] if self.meta['cases_data'][idx]['points'] > 0
                    ]
                    self.log(f'Ignored {zero_point_cases_count} zero-point tests.')

        # Dependencies on non-imported groups (each-test groups or ignored zero-point batches) are
        # replaced by their tests.
        for batch in self.meta['batches'].values():
            dependencies = set()
            for dependency in batch['dependencies']:
                if dependency in self.meta['batches']:
                    dependencies.add(dependency)
                else:
                    # A dependency on a non-imported group is replaced by its tests.
                    batch['cases'] = list(set(batch['cases']) | set(original_batches[dependency]['cases']))
            batch['dependencies'] = dependencies

        # The judge requires batches to depend only on earlier batches, so sort batches topologically,
        # keeping the original order whenever possible.
        sorted_batches = {}
        while len(sorted_batches) < len(self.meta['batches']):
            name, batch = next(
                (name, batch) for name, batch in self.meta['batches'].items()
                if name not in sorted_batches and batch['dependencies'].issubset(sorted_batches)
            )
            sorted_batches[name] = batch
        self.meta['batches'] = sorted_batches

        # Sort tests by index
        self.meta['normal_cases'].sort()
        for batch in self.meta['batches'].values():
            batch['cases'].sort()

        self.log(f'Parsed {len(self.meta["batches"])} batches and {len(self.meta["normal_cases"])} normal tests!')

        self.meta['grader_args'] = {}
        judging = self.root.find('.//judging')
        if judging is not None:
            io_input_file = judging.get('input-file', '')
            io_output_file = judging.get('output-file', '')

            if io_input_file != '' and io_output_file != '':
                self.log('Use File IO.')
                self.log('Input file:', io_input_file)
                self.log('Output file:', io_output_file)
                self.meta['grader_args']['io_method'] = 'file'
                self.meta['grader_args']['io_input_file'] = io_input_file
                self.meta['grader_args']['io_output_file'] = io_output_file

    def parse_name(self):
        names = self.root.findall('.//names/name')
        name = next((n for n in names if n.get('language') == 'english'), names[0] if names else None)
        self.meta['name'] = name.get('value') if name is not None else self.meta['code']

    @transaction.atomic
    def update_or_create_problem(self):
        self.log('Creating/Updating problem in database.')
        problem, _ = Problem.objects.get_or_create(code=self.meta['code'], defaults={
            'name': self.meta['name'],
            'description': '',
            'group': ProblemGroup.objects.order_by('id').first(),  # Uncategorized
            'points': 0.01,
            'time_limit': self.meta['time_limit'],
            'memory_limit': self.meta['memory_limit'],
            'partial': self.meta['partial'],
        })
        problem.time_limit = self.meta['time_limit']
        problem.memory_limit = self.meta['memory_limit']
        problem.partial = self.meta['partial']
        problem.save()
        problem.allowed_languages.set(Language.objects.filter(include_in_problem=True))
        problem.authors.set(self.meta['authors'])
        problem.curators.set(self.meta['curators'])
        problem.types.set([ProblemType.objects.order_by('id').first()])  # Uncategorized
        problem.save()

        with open(self.meta['zipfile'], 'rb') as f:
            problem_data, _ = ProblemData.objects.update_or_create(problem=problem, defaults={
                'problem': problem,
                'zipfile': File(f),
                'grader': self.meta['grader'],
                'checker': self.meta['checker'],
                'grader_args': json.dumps(self.meta['grader_args']),
            })
            problem_data.save()

        if self.meta['checker'] == 'bridged':
            with open(self.meta['custom_checker'], 'rb') as f:
                problem_data.custom_checker = File(f)
                problem_data.save()

        if 'checker_args' in self.meta:
            problem_data.checker_args = json.dumps(self.meta['checker_args'])
            problem_data.save()

        if 'custom_grader' in self.meta:
            with open(self.meta['custom_grader'], 'rb') as f:
                problem_data.custom_grader = File(f)
                problem_data.save()

        ProblemTestCase.objects.filter(dataset=problem).delete()

        order = 0
        last_case = None

        batch_numbers = {name: i + 1 for i, name in enumerate(self.meta['batches'])}
        for batch in self.meta['batches'].values():
            order += 1
            start_batch = ProblemTestCase(
                dataset=problem,
                order=order,
                type='S',
                points=batch['points'],
                is_pretest=False,
                batch_dependencies=','.join(
                    str(number) for number in sorted(batch_numbers[name] for name in batch['dependencies'])
                ),
            )
            start_batch.save()
            last_case = start_batch

            for case_index in batch['cases']:
                order += 1
                case_data = self.meta['cases_data'][case_index]
                case = ProblemTestCase(
                    dataset=problem,
                    order=order,
                    type='C',
                    input_file=case_data['input_file'],
                    output_file=case_data['output_file'],
                    is_pretest=False,
                )
                case.save()

            order += 1
            end_batch = ProblemTestCase(dataset=problem, order=order, type='E', is_pretest=False)
            end_batch.save()

        for case_index in self.meta['normal_cases']:
            order += 1
            case_data = self.meta['cases_data'][case_index]
            last_case = case = ProblemTestCase(
                dataset=problem,
                order=order,
                type='C',
                input_file=case_data['input_file'],
                output_file=case_data['output_file'],
                points=case_data['points'],
                is_pretest=False,
            )
            case.save()

        if not self.meta['partial'] and last_case is not None:
            last_case.points = 1
            last_case.save()

        self.log('Generating init.yml')
        ProblemDataCompiler.generate(
            problem=problem,
            data=problem_data,
            cases=problem.cases.order_by('order'),
            files=zipfile.ZipFile(self.meta['zipfile']).namelist(),
        )
        assert problem_data.feedback == '', problem_data.feedback
