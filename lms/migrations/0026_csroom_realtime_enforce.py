from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0025_ai_gateway_task_prompts'),
    ]

    operations = [
        migrations.AddField(
            model_name='labsession',
            name='enforce_app_blocking',
            field=models.BooleanField(default=True, verbose_name='Cấm cứng & tự đóng ứng dụng/tab vi phạm'),
        ),
        migrations.AddField(
            model_name='labsession',
            name='sync_interval_sec',
            field=models.PositiveSmallIntegerField(default=10, verbose_name='Chu kỳ đồng bộ tự động lên LMS (giây)'),
        ),
        migrations.AlterField(
            model_name='labsession',
            name='monitor_interval_sec',
            field=models.PositiveSmallIntegerField(default=3, verbose_name='Chu kỳ giám sát máy HS (giây)'),
        ),
    ]
