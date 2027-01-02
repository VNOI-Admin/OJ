from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0026_csroom_realtime_enforce'),
    ]

    operations = [
        migrations.AlterField(
            model_name='labsession',
            name='isolation_mode',
            field=models.CharField(
                choices=[
                    ('none', 'Không cô lập mạng (Thực hành bình thường)'),
                    ('open_monitored', 'Thi mở: Cho phép Internet & AI (Chỉ giám sát & ghi nhận toàn bộ thao tác)'),
                    ('allow_ai_block_lan', 'Thi mở có kiểm soát: Cho phép Internet & AI — Cấm Chat/MXH & trao đổi LAN'),
                    ('block_ai_lan', 'Chặn AI, Mạng xã hội & Trao đổi LAN (Vẫn mở web tài liệu khác)'),
                    ('strict_csoj_only', 'Cô lập tuyệt đối (Chỉ CSOJ + Máy GV — Chặn 100% AI, Internet & LAN)'),
                ],
                default='none',
                max_length=24,
                verbose_name='Mức cô lập mạng phòng máy',
            ),
        ),
    ]
