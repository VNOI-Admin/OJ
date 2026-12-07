import csv
import fnmatch
import json
import os
import re
import tempfile
import zipfile

from celery import shared_task
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.utils.translation import gettext as _

from judge.models import Comment, Problem, Submission
from judge.utils.celery import Progress
from judge.utils.raw_sql import use_straight_join
from judge.utils.unicode import utf8bytes
from judge.utils.users import add_user, build_account_email, check_account_rows, fetch_org_logo_mapping, \
    generate_password, get_badge, get_org, validate_user_rows

__all__ = ('prepare_user_data', 'bulk_create_users', 'bulk_reset_passwords', 'send_account_emails')
rewildcard = re.compile(r'\*+')


def apply_submission_filter(queryset, options):
    if not options['submission_download']:
        return []

    use_straight_join(queryset)

    if options['submission_results']:
        queryset = queryset.filter(result__in=options['submission_results'])

    # Compress wildcards to avoid exponential complexity on certain glob patterns before Python 3.9.
    # For details, see <https://bugs.python.org/issue40480>.
    problem_glob = rewildcard.sub('*', options['submission_problem_glob'])
    if problem_glob != '*':
        queryset = queryset.filter(
            problem__in=Problem.objects.filter(code__regex=fnmatch.translate(problem_glob)),
        )

    return list(queryset)


def apply_comment_filter(queryset, options):
    if not options['comment_download']:
        return []
    return list(queryset)


@shared_task(bind=True)
def prepare_user_data(self, profile_id, options):
    options = json.loads(options)
    with Progress(self, 2, stage=_('Applying filters')) as p:
        # Force an update so that we get a progress bar.
        p.done = 0
        submissions = apply_submission_filter(
            Submission.objects.select_related('problem', 'language', 'source').filter(user_id=profile_id),
            options,
        )
        p.did(1)
        comments = apply_comment_filter(Comment.objects.filter(author_id=profile_id), options)
        p.did(1)

    with zipfile.ZipFile(os.path.join(settings.DMOJ_USER_DATA_CACHE, '%s.zip' % profile_id), mode='w') as data_file:
        submission_count = len(submissions)
        if submission_count:
            submission_info = {}
            with Progress(self, submission_count, stage=_('Preparing your submission data')) as p:
                prepared = 0
                interval = max(submission_count // 10, 1)
                for submission in submissions:
                    submission_info[submission.id] = {
                        'problem': submission.problem.code,
                        'date': submission.date.isoformat(),
                        'time': submission.time,
                        'memory': submission.memory,
                        'language': submission.language.key,
                        'status': submission.status,
                        'result': submission.result,
                        'case_points': submission.case_points,
                        'case_total': submission.case_total,
                    }
                    with data_file.open(
                        'submissions/%s.%s' % (submission.id, submission.language.extension),
                        'w',
                    ) as f:
                        f.write(utf8bytes(submission.source.source))

                    prepared += 1
                    if prepared % interval == 0:
                        p.done = prepared

                with data_file.open('submissions/info.json', 'w') as f:
                    f.write(utf8bytes(json.dumps(submission_info, sort_keys=True, indent=4)))

        comment_count = len(comments)
        if comment_count:
            comment_info = {}
            with Progress(self, comment_count, stage=_('Preparing your comment data')) as p:
                prepared = 0
                interval = max(comment_count // 10, 1)
                for comment in comments:
                    related_object = {
                        'b': 'blog post',
                        'c': 'contest',
                        'p': 'problem',
                        's': 'problem editorial',
                    }
                    comment_info[comment.id] = {
                        'date': comment.time.isoformat(),
                        'related_object': related_object[comment.page[0]],
                        'page': comment.page[2:],
                        'score': comment.score,
                    }
                    with data_file.open('comments/%s.txt' % comment.id, 'w') as f:
                        f.write(utf8bytes(comment.body))

                    prepared += 1
                    if prepared % interval == 0:
                        p.done = prepared

                with data_file.open('comments/info.json', 'w') as f:
                    f.write(utf8bytes(json.dumps(comment_info, sort_keys=True, indent=4)))

    return submission_count + comment_count


@shared_task(bind=True)
def bulk_create_users(self, rows, admin_user_id):
    """Create users in bulk from a list of row dicts (keyed by field name).

    Reuses the shared helpers from judge.management.commands.batchadduser so the UI and the
    CLI command share one implementation.
    """
    with Progress(self, 1, stage=_('Validating user data')) as p:
        error = validate_user_rows(rows)
        p.did(1)

    if error:
        cache.set(f'bulk_user_errors_{self.request.id}', [error], 3600)  # 1 hour
        raise Exception(_('Validation errors found'))

    has_orgs = any(str(row.get('organization', '')).strip() for row in rows)
    logo_mapping = fetch_org_logo_mapping() if has_orgs else {}

    created_users = []
    with Progress(self, len(rows), stage=_('Creating user accounts')) as p:
        for row in rows:
            username = str(row.get('username', '')).strip()
            fullname = str(row.get('fullname', '')).strip()
            org_name = str(row.get('organization', '')).strip()
            internal_id = str(row.get('internal_id', '')).strip()
            username_display = str(row.get('username_display', '')).strip()
            email = str(row.get('email', '')).strip() or None
            group = str(row.get('group', '')).strip() or None
            country = str(row.get('country', '')).strip() or None
            password = generate_password()

            profile = add_user(
                username, fullname, password,
                username_display=username_display or None,
                org=get_org(org_name, logo=logo_mapping.get(org_name)) if org_name else None,
                internal_id=internal_id or None,
                email=email,
                group=group,
                badge=get_badge(country) if country else None,
            )
            created_users.append({'username': username, 'fullname': fullname, 'password': password,
                                  'api_token': profile.generate_api_token(), 'email': email or '',
                                  **{str(name): str(value) for name, value in row.get('extra', [])}})
            p.did(1)

    # Write CSV output.
    output_path = os.path.join(
        settings.DMOJ_USER_DATA_CACHE or tempfile.gettempdir(),
        f'bulk_users_{self.request.id}.csv',
    )
    with open(output_path, 'w', newline='') as fout:
        # Base columns first, then any extra columns kept from the sheet, in order.
        fieldnames = list(dict.fromkeys(key for user in created_users for key in user))
        if not any(user['email'] for user in created_users):
            fieldnames.remove('email')
        writer = csv.DictWriter(fout, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(created_users)

    return {
        'success': True,
        'created_count': len(created_users),
        'output_file': output_path,
    }


@shared_task(bind=True)
def bulk_reset_passwords(self, rows, username_col, password_col):
    """Give every user in rows (sheet dicts) a new password; write the sheet back with the new passwords."""
    users = {user.username: user for user in User.objects.filter(username__in=[row[username_col] for row in rows])}
    with Progress(self, len(rows), stage=_('Resetting passwords')) as p:
        for row in rows:
            row[password_col] = generate_password()
            users[row[username_col]].set_password(row[password_col])
            p.did(1)
    User.objects.bulk_update(users.values(), ['password'])

    # Same file the bulk create result page reads, so that page serves the download.
    output_path = os.path.join(
        settings.DMOJ_USER_DATA_CACHE or tempfile.gettempdir(),
        f'bulk_users_{self.request.id}.csv',
    )
    with open(output_path, 'w', newline='') as fout:
        writer = csv.DictWriter(fout, fieldnames=list(dict.fromkeys(key for row in rows for key in row)))
        writer.writeheader()
        writer.writerows(rows)
    return {'reset_count': len(rows)}


@shared_task(bind=True)
def send_account_emails(self, rows, subject, is_practice):
    """Email each row's username/password to its user. Failed sends are reported, not retried."""
    profiles, errors = check_account_rows(rows)
    if errors:
        raise Exception('; '.join(f'{username}: {error}' if username else error for username, error in errors))

    domain = Site.objects.first().domain
    failed = []
    with Progress(self, len(rows), stage=_('Sending emails')) as p:
        for row in rows:
            try:
                build_account_email(row, profiles[row['username']], subject, is_practice, domain).send()
            except Exception as e:
                failed.append(f"{row['username']}: {e}")
            p.did(1)
    return {'sent': len(rows) - len(failed), 'failed': failed}
