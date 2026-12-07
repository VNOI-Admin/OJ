from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0247_profile_group'),
    ]

    operations = [
        migrations.AddField(
            model_name='contestproblem',
            name='hide_time_limit',
            field=models.BooleanField(default=False, help_text='Whether to hide the time limit of this problem in the contest.', verbose_name='hide time limit'),
        ),
        migrations.AddField(
            model_name='contestproblem',
            name='hide_memory_limit',
            field=models.BooleanField(default=False, help_text='Whether to hide the memory limit of this problem in the contest.', verbose_name='hide memory limit'),
        ),
    ]
