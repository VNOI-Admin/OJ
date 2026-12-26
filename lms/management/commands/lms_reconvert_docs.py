"""Management command to reconvert failed/pending DOCX/PPTX ResourceVersions to PDF via LibreOffice."""

from django.core.management.base import BaseCommand

from lms.models import ResourceVersion
from lms.tasks import convert_office_version_sync


class Command(BaseCommand):
    help = 'Reconvert failed or pending DOCX/PPTX doc_pdf ResourceVersions into PDF using LibreOffice.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--all',
            action='store_true',
            help='Also reconvert already-ready non-PDF Office versions.',
        )

    def handle(self, *args, **options):
        qs = ResourceVersion.objects.filter(resource__handler_code='doc_pdf').select_related('resource')
        versions = list(qs.order_by('id'))

        total = 0
        ok_cnt = 0
        fail_cnt = 0
        for ver in versions:
            if not ver.file_path or ver.file_path.lower().endswith('.pdf'):
                continue
            is_pptx = ver.file_path.lower().endswith(('.pptx', '.ppt', '.odp'))
            missing_svg = is_pptx and not (ver.payload or {}).get('svg_path')
            if not options['all'] and ver.conversion_status == 'ready' and not missing_svg:
                continue
            total += 1
            res = convert_office_version_sync(ver.id)
            if res.get('ok'):
                ok_cnt += 1
                svg_note = ' + Interactive SVG' if res.get('svg_path') else ''
                self.stdout.write(
                    self.style.SUCCESS(
                        f'  [OK] v{ver.version_number} #{ver.id} ({ver.original_filename}) -> {res["page_count"]} trang/slide{svg_note}'
                    )
                )
            else:
                fail_cnt += 1
                self.stdout.write(
                    self.style.ERROR(
                        f'  [FAIL] v{ver.version_number} #{ver.id} ({ver.original_filename}): {res.get("error")}'
                    )
                )

        self.stdout.write(f'Hoàn tất: {ok_cnt}/{total} thành công, {fail_cnt} lỗi.')
