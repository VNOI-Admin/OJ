"""Idempotent setup command for CSOJ LMS (NavigationBar link, default Subjects, teacher group perms)."""

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

from judge.models import NavigationBar
from lms.models import Subject


DEFAULT_SUBJECTS = [
    ('TIN', 'Tin học', 'fa-laptop', '#2563eb', 1),
    ('CP', 'Lập trình thi đấu', 'fa-code', '#059669', 2),
    ('TOAN', 'Toán học', 'fa-calculator', '#7c3aed', 3),
    ('LY', 'Vật lý', 'fa-bolt', '#d97706', 4),
    ('HOA', 'Hóa học', 'fa-flask', '#dc2626', 5),
    ('ANH', 'Tiếng Anh', 'fa-language', '#0891b2', 6),
]


LMS_TEACHER_GROUP_NAME = 'Giáo viên LMS'
LMS_TEACHER_PERM_CODENAMES = ('create_course', 'manage_library')


def ensure_lms_teacher_group(group_name=LMS_TEACHER_GROUP_NAME):
    """Idempotently create/sync the dedicated 'Giáo viên LMS' auth.Group with exact LMS teacher permissions only."""
    perms = list(
        Permission.objects.filter(
            content_type__app_label='lms',
            codename__in=LMS_TEACHER_PERM_CODENAMES,
        )
    )
    group, created = Group.objects.get_or_create(name=group_name)
    if perms:
        group.permissions.set(perms)
    return group, created, perms


class Command(BaseCommand):
    help = 'Initialize CSOJ LMS navigation entry, default subjects, and teacher group permissions.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--teacher-group',
            default='Giáo viên NTMK',
            help='Existing auth.Group name to also grant LMS teacher permissions (default: "Giáo viên NTMK").',
        )
        parser.add_argument(
            '--lms-teacher-group',
            default=LMS_TEACHER_GROUP_NAME,
            help=f'Dedicated LMS-only teacher auth.Group name to create/sync (default: "{LMS_TEACHER_GROUP_NAME}").',
        )
        parser.add_argument(
            '--skip-navbar',
            action='store_true',
            help='Do not create/update the NavigationBar entry.',
        )

    def handle(self, *args, **options):
        # 1. Default subjects
        created_subjects = 0
        for code, name, icon, color, order in DEFAULT_SUBJECTS:
            _, created = Subject.objects.get_or_create(
                code=code,
                defaults={'name': name, 'icon': icon, 'color': color, 'order': order},
            )
            if created:
                created_subjects += 1
        self.stdout.write(self.style.SUCCESS(f'Subjects ready ({created_subjects} newly created).'))

        # 2. NavigationBar link (zero-touch base.html)
        if not options['skip_navbar']:
            nav, created = NavigationBar.objects.get_or_create(
                key='lms',
                defaults={
                    'label': 'Khóa học',
                    'path': '/lms/',
                    'regex': '^/lms/',
                    'order': 2,
                },
            )
            status = 'created' if created else 'already exists'
            self.stdout.write(self.style.SUCCESS(f'NavigationBar "lms" ({nav.path}) {status}.'))

        # 3. Create/sync dedicated "Giáo viên LMS" group (LMS-only teacher perms, zero CSOJ core admin perms)
        lms_group_name = (options.get('lms_teacher_group') or '').strip()
        if lms_group_name:
            lms_group, created, perms = ensure_lms_teacher_group(lms_group_name)
            st = 'created' if created else 'synced'
            self.stdout.write(
                self.style.SUCCESS(
                    f'Group "{lms_group.name}" {st} with {len(perms)} LMS teacher permissions '
                    f'({", ".join(p.codename for p in perms)}).'
                )
            )
        else:
            perms = list(
                Permission.objects.filter(
                    content_type__app_label='lms',
                    codename__in=LMS_TEACHER_PERM_CODENAMES,
                )
            )

        # 4. Also grant LMS permissions to existing CSOJ teacher group if present
        group_name = options['teacher_group']
        if group_name and group_name != lms_group_name:
            group = Group.objects.filter(name=group_name).first()
            if group and perms:
                group.permissions.add(*perms)
                self.stdout.write(
                    self.style.SUCCESS(f'Granted {len(perms)} LMS permissions to group "{group_name}".')
                )
            elif not group:
                self.stdout.write(self.style.WARNING(f'Group "{group_name}" not found; skipped permission grant.'))
