# Generated manually for clean Zero-Touch Core isolation (lms only)

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0012_grouping_sessions'),
    ]

    operations = [
        migrations.CreateModel(
            name='CourseItemGroup',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=128, verbose_name='Tên nhóm')),
                ('order', models.PositiveIntegerField(db_index=True, default=0)),
                ('note', models.CharField(blank=True, max_length=255)),
                ('membership_changed_after_approval', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('course_item', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='task_groups', to='lms.courseitem')),
                ('leader', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lms_led_task_groups', to='judge.profile', verbose_name='Nhóm trưởng')),
                ('source_session', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='applied_item_groups', to='lms.groupingsession')),
            ],
            options={
                'verbose_name': 'Nhóm làm bài tập',
                'verbose_name_plural': 'Nhóm làm bài tập',
                'ordering': ['order', 'name', 'id'],
                'unique_together': {('course_item', 'name')},
            },
        ),
        migrations.AddField(
            model_name='attempt',
            name='task_group',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='attempts', to='lms.courseitemgroup', verbose_name='Nhóm làm bài (nếu nộp theo nhóm)'),
        ),
        migrations.CreateModel(
            name='CourseItemGroupMember',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(choices=[('leader', 'Nhóm trưởng'), ('member', 'Thành viên')], default='member', max_length=16)),
                ('participation_status', models.CharField(choices=[('present', 'Tham gia đầy đủ'), ('partial', 'Tham gia một phần'), ('absent', 'Vắng / Không tham gia')], default='present', max_length=16)),
                ('contribution_pct', models.PositiveSmallIntegerField(default=100, verbose_name='% đóng góp')),
                ('individual_score', models.DecimalField(blank=True, decimal_places=2, max_digits=7, null=True)),
                ('approval_status', models.CharField(choices=[('pending', 'Chờ GV hậu kiểm'), ('approved', 'Đã duyệt điểm'), ('excluded', 'Không gán điểm / Miễn')], db_index=True, default='pending', max_length=16)),
                ('approved_score', models.DecimalField(blank=True, decimal_places=2, max_digits=7, null=True)),
                ('approved_at', models.DateTimeField(blank=True, null=True)),
                ('member_note', models.CharField(blank=True, max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='judge.profile')),
                ('course_item', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='group_memberships', to='lms.courseitem')),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='memberships', to='lms.courseitemgroup')),
                ('profile', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lms_task_group_memberships', to='judge.profile')),
            ],
            options={
                'verbose_name': 'Thành viên nhóm làm bài',
                'verbose_name_plural': 'Thành viên nhóm làm bài',
                'ordering': ['role', 'profile__user__username'],
                'unique_together': {('course_item', 'profile')},
                'indexes': [
                    models.Index(fields=['group', 'profile'], name='lms_coursei_group_i_6e1bf5_idx'),
                    models.Index(fields=['course_item', 'approval_status'], name='lms_coursei_course__b90df1_idx'),
                ],
            },
        ),
    ]
