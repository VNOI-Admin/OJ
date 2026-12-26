# Generated manually for direct AI exam import with optional Question Bank promotion

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0017_open_share_allow_download'),
    ]

    operations = [
        migrations.AddField(
            model_name='question',
            name='in_question_bank',
            field=models.BooleanField(
                db_index=True,
                default=True,
                verbose_name='Lưu trong Ngân hàng câu hỏi',
            ),
        ),
    ]
