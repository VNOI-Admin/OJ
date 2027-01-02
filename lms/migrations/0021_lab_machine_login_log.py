from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ('judge', '0001_initial'),
        ('lms', '0020_csroom_exam_proctoring'),
    ]

    operations = [
        migrations.CreateModel(
            name='LabMachineLoginLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('room_name', models.CharField(db_index=True, default='LAB-01', max_length=64, verbose_name='Phòng máy')),
                ('machine_id', models.CharField(blank=True, db_index=True, max_length=64)),
                ('machine_name', models.CharField(blank=True, db_index=True, max_length=128, verbose_name='Tên máy')),
                ('lan_ip', models.CharField(blank=True, max_length=64, verbose_name='Địa chỉ IP')),
                ('os_name', models.CharField(blank=True, max_length=128, verbose_name='Hệ điều hành')),
                ('auth_source', models.CharField(choices=[('csroom_student', 'App CSRoom Student'), ('csroom_master_sync', 'Đồng bộ CSRoom Master')], default='csroom_student', max_length=24, verbose_name='Nguồn ghi nhận')),
                ('login_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now, verbose_name='Giờ đăng nhập')),
                ('logout_at', models.DateTimeField(blank=True, null=True, verbose_name='Giờ đăng xuất')),
                ('duration_seconds', models.PositiveIntegerField(default=0, verbose_name='Thời lượng (giây)')),
                ('notes', models.CharField(blank=True, max_length=255, verbose_name='Ghi chú')),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('classroom', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lab_login_logs', to='lms.classroom', verbose_name='Lớp học')),
                ('lab_session', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='login_logs', to='lms.labsession', verbose_name='Buổi thực hành / Kiểm tra')),
                ('profile', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='lms_lab_login_logs', to='judge.profile', verbose_name='Học sinh')),
            ],
            options={
                'verbose_name': 'Nhật ký đăng nhập máy phòng máy',
                'verbose_name_plural': 'Nhật ký đăng nhập máy phòng máy',
                'ordering': ['-login_at', '-id'],
            },
        ),
        migrations.AddIndex(
            model_name='labmachineloginlog',
            index=models.Index(fields=['room_name', '-login_at'], name='lms_labmach_room_na_f2e51c_idx'),
        ),
        migrations.AddIndex(
            model_name='labmachineloginlog',
            index=models.Index(fields=['machine_name', '-login_at'], name='lms_labmach_machine_4d3894_idx'),
        ),
        migrations.AddIndex(
            model_name='labmachineloginlog',
            index=models.Index(fields=['profile', '-login_at'], name='lms_labmach_profile_dc431d_idx'),
        ),
        migrations.AddIndex(
            model_name='labmachineloginlog',
            index=models.Index(fields=['classroom', '-login_at'], name='lms_labmach_classro_359fce_idx'),
        ),
    ]
