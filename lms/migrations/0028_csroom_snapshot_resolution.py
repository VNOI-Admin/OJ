from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0027_csroom_exam_isolation_levels'),
    ]

    operations = [
        migrations.AddField(
            model_name='labsession',
            name='snapshot_max_width',
            field=models.PositiveSmallIntegerField(default=1280, verbose_name='Độ phân giải ảnh bằng chứng (px)'),
        ),
    ]
