from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0028_csroom_snapshot_resolution'),
    ]

    operations = [
        migrations.AddField(
            model_name='labexamviolation',
            name='review_status',
            field=models.CharField(
                choices=[
                    ('pending', 'Chờ duyệt'),
                    ('confirmed', 'Vi phạm đúng'),
                    ('dismissed', 'Báo sai / Bỏ qua'),
                ],
                db_index=True,
                default='pending',
                max_length=16,
                verbose_name='Trạng thái duyệt vi phạm',
            ),
        ),
    ]
