import json

import yaml
from django.core.files.base import ContentFile
from django.utils.translation import gettext as _

from judge.utils.problem_data_storage import ProblemDataStorage, StorageManager, split_path_first

__all__ = ['ProblemDataStorage', 'StorageManager']


DEFAULT_CPP_CHECKER_LANG = 'CPP20'


def get_cpp_checker_languages():
    from judge.models import Language

    return list(Language.objects.filter(common_name='C++', is_disabled=False, key__regex=r'^CPP[0-9]+$')
                .order_by('key').values_list('key', flat=True))


class ProblemDataError(Exception):
    def __init__(self, message):
        super(ProblemDataError, self).__init__(message)
        self.message = message


def get_problem_testcases_data(problem):
    """ Read test data of a problem and store
    result in a dictionary.

    If an error occurs, this method will return an empty dict.
    """
    from judge.models import problem_data_storage

    return problem_data_storage.get_problem_metadata(problem)['testcases']


class ProblemDataCompiler(object):
    def __init__(self, problem, data, cases, files):
        self.problem = problem
        self.data = data
        self.cases = cases
        self.files = files

        self.generator = data.generator

    def make_init(self):
        # The judge server has an ability to find the testcase
        # even if we don't specify it.
        # That is a good behavior, however, the zip file
        # could contain a very large number of testcases
        # and that is not what we want. So in case of user
        # did not specify testcases, we will not create the init
        if self.cases.count() == 0:
            return {}

        cases = []
        batch = None
        batch_count = 0

        def end_batch():
            if not batch['batched']:
                raise ProblemDataError(_('Empty batches not allowed.'))
            cases.append(batch)

        def make_checker(case):
            if (case.checker == 'bridged'):
                custom_checker_path = split_path_first(case.custom_checker.name)
                if len(custom_checker_path) != 2:
                    raise ProblemDataError(_('How did you corrupt the custom checker path?'))
                try:
                    checker_ext = custom_checker_path[1].split('.')[-1]
                except Exception as e:
                    raise ProblemDataError(e)

                if checker_ext not in ['cpp', 'pas', 'java']:
                    raise ProblemDataError(_('Only C++, Pascal, or Java checkers are supported.'))
                if not case.checker_args:
                    raise ProblemDataError(_('How did you corrupt the checker arguments?'))

            if case.checker_args:
                return {
                    'name': case.checker,
                    'args': json.loads(case.checker_args),
                }
            return case.checker

        def get_file_name_and_ext(file):
            file_path = split_path_first(file)
            if len(file_path) != 2:
                raise ProblemDataError(_('How did you corrupt the custom grader path?'))
            try:
                file_ext = file_path[1].split('.')[-1]
            except Exception as e:
                raise ProblemDataError(e)
            return file_path[1], file_ext

        def make_grader(init, case):
            if case.grader == 'output_only':
                init['output_only'] = True
                return

            grader_args = {}
            if case.grader_args:
                grader_args = json.loads(case.grader_args)

            if case.grader == 'standard':
                if grader_args.get('io_method') == 'file':
                    if grader_args.get('io_input_file', '') == '' or grader_args.get('io_output_file', '') == '':
                        raise ProblemDataError(_('You must specify both input and output files.'))

                    if not isinstance(grader_args['io_input_file'], str) or \
                            not isinstance(grader_args['io_output_file'], str):
                        raise ProblemDataError(_('Input/Output file must be a string.'))

                    init['file_io'] = {}
                    init['file_io']['input'] = grader_args['io_input_file']
                    init['file_io']['output'] = grader_args['io_output_file']

                return

            if case.grader == 'interactive':
                file_name, file_ext = get_file_name_and_ext(case.custom_grader.name)
                if file_ext != 'cpp':
                    raise ProblemDataError(_('Only accept `.cpp` interactor'))

                init['interactive'] = {
                    'files': file_name,
                    'type': 'testlib',  # Assume that we only use testlib interactor
                    'lang': grader_args.get('lang', DEFAULT_CPP_CHECKER_LANG),
                }
                return

            if case.grader == 'signature':
                file_name, file_ext = get_file_name_and_ext(case.custom_grader.name)
                if file_ext != 'cpp':
                    raise ProblemDataError(_('Only accept `.cpp` entry'))
                header_name, file_ext = get_file_name_and_ext(case.custom_header.name)
                if file_ext != 'h':
                    raise ProblemDataError(_('Only accept `.h` header'))
                init['signature_grader'] = {
                    'entry': file_name,
                    'header': header_name,
                }
                # Most of the time, we don't want user to write their own main function
                # However, some problem require user to write the main function themself
                # *cough* *cough* olympic super cup 2020 MXOR *cough* *cough*
                # Check: https://github.com/DMOJ/judge-server/issues/730
                if grader_args.get('allow_main', False):
                    init['signature_grader']['allow_main'] = True
                return

        total_points = 0
        for i, case in enumerate(self.cases, 1):
            if case.type == 'C':
                data = {}
                if batch:
                    case.points = None
                    case.is_pretest = batch['is_pretest']
                else:
                    if case.points is None:
                        raise ProblemDataError(_('Points must be defined for non-batch case #%d.') % i)
                    data['is_pretest'] = case.is_pretest

                if not self.generator:
                    if case.input_file not in self.files:
                        raise ProblemDataError(_('Input file for case %(case)d does not exist: %(file)s') %
                                               ({'case': i, 'file': case.input_file}))
                    if case.output_file not in self.files:
                        raise ProblemDataError(_('Output file for case %(case)d does not exist: %(file)s') %
                                               ({'case': i, 'file': case.output_file}))

                if case.input_file:
                    data['in'] = case.input_file
                if case.output_file:
                    data['out'] = case.output_file
                if case.points is not None:
                    data['points'] = case.points
                    total_points += case.points
                if case.generator_args:
                    data['generator_args'] = case.generator_args.splitlines()
                if case.output_limit is not None:
                    data['output_limit_length'] = case.output_limit
                if case.output_prefix is not None:
                    data['output_prefix_length'] = case.output_prefix
                if case.checker:
                    data['checker'] = make_checker(case)
                else:
                    case.checker_args = ''
                case.save(update_fields=('checker_args', 'is_pretest'))
                (batch['batched'] if batch else cases).append(data)
            elif case.type == 'S':
                batch_count += 1
                if batch:
                    end_batch()
                if case.points is None:
                    raise ProblemDataError(_('Batch start case #%d requires points.') % i)
                dependencies = []
                if case.batch_dependencies.strip():
                    try:
                        dependencies = list(map(int, case.batch_dependencies.split(',')))
                    except ValueError:
                        raise ProblemDataError(
                            _('Dependencies must be a comma-separated list of integers for batch start case #%d.') % i,
                        )
                    for batch_number in dependencies:
                        if batch_number >= batch_count:
                            raise ProblemDataError(
                                _('Dependencies must depend on previous batches for batch start case #%d.') % i,
                            )
                        elif batch_number < 1:
                            raise ProblemDataError(_('Dependencies must be positive for batch start case #%d.') % i)
                total_points += case.points
                batch = {
                    'points': case.points,
                    'batched': [],
                    'is_pretest': case.is_pretest,
                    'dependencies': dependencies,
                }
                if case.generator_args:
                    batch['generator_args'] = case.generator_args.splitlines()
                if case.output_limit is not None:
                    batch['output_limit_length'] = case.output_limit
                if case.output_prefix is not None:
                    batch['output_prefix_length'] = case.output_prefix
                if case.checker:
                    batch['checker'] = make_checker(case)
                else:
                    case.checker_args = ''
                case.input_file = ''
                case.output_file = ''
                case.save(update_fields=('checker_args', 'input_file', 'output_file'))
            elif case.type == 'E':
                if not batch:
                    raise ProblemDataError(_('Attempt to end batch outside of one in case #%d.') % i)
                case.is_pretest = batch['is_pretest']
                case.input_file = ''
                case.output_file = ''
                case.generator_args = ''
                case.checker = ''
                case.checker_args = ''
                case.save()
                end_batch()
                batch = None
        if total_points <= 0:
            raise ProblemDataError(_('Total points must be greater than 0.'))
        if batch:
            end_batch()

        # The judge numbers pretest batches differently when validating and when grading,
        # so dependencies can only be resolved correctly when there are no pretest batches.
        batches = [case for case in cases if 'batched' in case]
        if any(batch['dependencies'] for batch in batches) and any(batch['is_pretest'] for batch in batches):
            raise ProblemDataError(_('Batch dependencies are not supported for problems with pretest batches.'))
        for batch in batches:
            if not batch['dependencies']:
                del batch['dependencies']

        init = {}

        if self.data.zipfile:
            zippath = split_path_first(self.data.zipfile.name)
            if len(zippath) != 2:
                raise ProblemDataError(_('How did you corrupt the zip path?'))
            init['archive'] = zippath[1]

        if self.generator:
            generator_path = split_path_first(self.generator.name)
            if len(generator_path) != 2:
                raise ProblemDataError(_('How did you corrupt the generator path?'))
            init['generator'] = generator_path[1]

        pretest_test_cases = []
        test_cases = []
        hints = []

        for case in cases:
            if case['is_pretest']:
                pretest_test_cases.append(case)
            else:
                test_cases.append(case)

            del case['is_pretest']

        if pretest_test_cases:
            init['pretest_test_cases'] = pretest_test_cases
        if test_cases:
            init['test_cases'] = test_cases
        if self.data.output_limit is not None:
            init['output_limit_length'] = self.data.output_limit
        if self.data.output_prefix is not None:
            init['output_prefix_length'] = self.data.output_prefix
        if self.data.unicode:
            hints.append('unicode')
        if self.data.nobigmath:
            hints.append('nobigmath')
        if self.data.checker:
            init['checker'] = make_checker(self.data)
        else:
            self.data.checker_args = ''
        if self.data.grader:
            make_grader(init, self.data)

        if hints:
            init['hints'] = hints

        return init

    def compile(self):
        from judge.models import problem_data_storage

        problem_data_storage.invalidate_problem_metadata(self.problem)

        yml_file = '%s/init.yml' % self.problem.code
        try:
            init = self.make_init()
            if init:
                init = yaml.safe_dump(init)
        except ProblemDataError as e:
            self.data.feedback = e.message
            self.data.save()
            problem_data_storage.delete(yml_file)
        else:
            self.data.feedback = ''
            self.data.save()
            if init:
                problem_data_storage.save(yml_file, ContentFile(init))
            else:
                # Don't write empty init.yml since we should be looking in manually managed
                # judge-server#670 will not update cache on empty init.yml,
                # but will do so if there is no init.yml, so we delete the init.yml
                problem_data_storage.delete(yml_file)

    @classmethod
    def generate(cls, *args, **kwargs):
        self = cls(*args, **kwargs)
        self.compile()
