# Generated for Phase 22: CSOJ LMS Offline Lab Sessions integrated with CSRoom

from decimal import Decimal
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0001_initial'),
        ('lms', '0018_question_in_question_bank'),
    ]

    operations = [
        migrations.CreateModel(
            name='LabSession',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=255, verbose_name='Tên buổi thực hành')),
                ('room_name', models.CharField(db_index=True, default='LAB-01', max_length=64, verbose_name='Phòng máy')),
                ('session_date', models.DateField(db_index=True, default=django.utils.timezone.localdate, verbose_name='Ngày thực hành')),
                ('status', models.CharField(choices=[('draft', 'Chuẩn bị'), ('active', 'Đang diễn ra'), ('closed', 'Đã kết thúc')], db_index=True, default='active', max_length=16)),
                ('allowed_apps', models.JSONField(blank=True, default=list, verbose_name='Ứng dụng cho phép')),
                ('flagged_apps', models.JSONField(blank=True, default=list, verbose_name='Ứng dụng cảnh báo')),
                ('notes', models.TextField(blank=True, verbose_name='Ghi chú buổi học')),
                ('started_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('closed_at', models.DateTimeField(blank=True, null=True)),
                ('last_synced_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('assigned_items', models.ManyToManyField(blank=True, related_name='lab_sessions', to='lms.courseitem', verbose_name='Bài học / Bài tập / Học liệu gán kèm')),
                ('classroom', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lab_sessions', to='lms.classroom', verbose_name='Lớp học')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lms_created_lab_sessions', to='judge.profile')),
                ('grouping_session', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lab_sessions', to='lms.groupingsession', verbose_name='Phiên chia nhóm áp dụng')),
                ('module', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lab_sessions', to='lms.module', verbose_name='Chương / Chủ đề')),
                ('primary_grade_item', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='primary_lab_sessions', to='lms.courseitem', verbose_name='Bài tập LMS áp dụng cộng/trừ điểm thực hành')),
            ],
            options={
                'verbose_name': 'Buổi thực hành phòng máy (CSRoom)',
                'verbose_name_plural': 'Buổi thực hành phòng máy (CSRoom)',
                'ordering': ['-session_date', '-created_at', '-id'],
            },
        ),
        migrations.CreateModel(
            name='LabStudentRecord',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group_name', models.CharField(blank=True, db_index=True, max_length=128, verbose_name='Nhóm thực hành')),
                ('machine_id', models.CharField(blank=True, max_length=64)),
                ('machine_name', models.CharField(blank=True, max_length=128, verbose_name='Tên máy')),
                ('lan_ip', models.CharField(blank=True, max_length=64, verbose_name='IP phòng máy')),
                ('os_name', models.CharField(blank=True, max_length=128)),
                ('attendance_status', models.CharField(choices=[('present', 'Có mặt'), ('late', 'Đi muộn'), ('absent', 'Vắng mặt'), ('excused', 'Có phép')], db_index=True, default='absent', max_length=16)),
                ('first_login_at', models.DateTimeField(blank=True, null=True)),
                ('last_seen_at', models.DateTimeField(blank=True, null=True)),
                ('explicit_logout_at', models.DateTimeField(blank=True, null=True)),
                ('active_seconds', models.PositiveIntegerField(default=0)),
                ('idle_seconds', models.PositiveIntegerField(default=0)),
                ('app_usage_summary', models.JSONField(blank=True, default=dict)),
                ('activity_timeline', models.JSONField(blank=True, default=list)),
                ('flagged_events_count', models.PositiveIntegerField(default=0)),
                ('sync_seq', models.PositiveIntegerField(default=0)),
                ('last_synced_at', models.DateTimeField(blank=True, null=True)),
                ('score_adjustment', models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=6, verbose_name='Cộng/Trừ điểm thực hành')),
                ('practice_score', models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True, verbose_name='Điểm thực hành riêng')),
                ('teacher_comment', models.CharField(blank=True, max_length=500, verbose_name='Nhận xét của giáo viên')),
                ('applied_at', models.DateTimeField(blank=True, null=True)),
                ('evaluated_at', models.DateTimeField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('applied_to_item', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='lms.courseitem')),
                ('evaluated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='judge.profile')),
                ('lab_session', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='student_records', to='lms.labsession')),
                ('profile', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lms_lab_records', to='judge.profile')),
                ('synced_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='judge.profile')),
            ],
            options={
                'verbose_name': 'Bản ghi thực hành học sinh',
                'verbose_name_plural': 'Bản ghi thực hành học sinh',
                'ordering': ['group_name', 'profile__user__last_name', 'profile__user__first_name', 'profile__user__username'],
                'unique_together': {('lab_session', 'profile')},
            },
        ),
        migrations.AddIndex(
            model_name='labsession',
            index=models.Index(fields=['classroom', 'status'], name='lms_labsess_classro_6e1194_idx'),
        ),
        migrations.AddIndex(
            model_name='labsession',
            index=models.Index(fields=['classroom', '-session_date'], name='lms_labsess_classro_fcf75a_idx'),
        ),
        migrations.AddIndex(
            model_name='labstudentrecord',
            index=models.Index(fields=['lab_session', 'attendance_status'], name='lms_labstud_lab_ses_36d2cd_idx'),
        ),
        migrations.AddIndex(
            model_name='labstudentrecord',
            index=models.Index(fields=['lab_session', 'group_name'], name='lms_labstud_lab_ses_51ef2b_idx'),
        ),
    ]
