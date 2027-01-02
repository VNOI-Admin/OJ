import ipaddress

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from judge.models import Contest
from official_contest.models import OfficialContestConfig
from official_contest.permissions import can_manage_all_official_contests


class OfficialContestConfigForm(forms.ModelForm):
    class Meta:
        model = OfficialContestConfig
        fields = [
            'contest',
            'is_active',
            'enforce_lockdown',
            'auto_join_contest',
            'lock_before_minutes',
            'disable_abort_and_profile_edit',
            'single_session_mode',
            'ip_binding_mode',
            'allowed_ip_cidrs',
            'enable_soft_telemetry',
            'paste_threshold_chars',
            'require_seb',
            'seb_browser_exam_key',
            'auto_lock_generated_accounts',
            'is_ranking_published',
            'public_ranking_slug',
            'public_ranking_title',
            'public_ranking_subtitle',
            'show_real_name_public',
            'show_organization_public',
            'respect_freeze_public',
            'public_refresh_seconds',
        ]
        widgets = {
            'allowed_ip_cidrs': forms.Textarea(
                attrs={'rows': 3, 'style': 'width: 100%;', 'placeholder': '192.168.1.0/24\n10.0.0.15'}
            ),
            'seb_browser_exam_key': forms.TextInput(attrs={'style': 'width: 100%;', 'placeholder': 'Khóa hex 64 ký tự (tùy chọn)'}),
            'public_ranking_slug': forms.TextInput(attrs={'style': 'width: 260px;', 'placeholder': 'VD: hsg-tinh-2026'}),
            'public_ranking_title': forms.TextInput(attrs={'style': 'width: 100%;', 'placeholder': 'Để trống để dùng tên kỳ thi'}),
            'public_ranking_subtitle': forms.TextInput(attrs={'style': 'width: 100%;', 'placeholder': 'VD: Sở GD&ĐT - Kỳ thi HSG Tin học 2026'}),
            'lock_before_minutes': forms.NumberInput(attrs={'min': 0, 'max': 180, 'style': 'width: 90px;'}),
            'paste_threshold_chars': forms.NumberInput(attrs={'min': 20, 'max': 50000, 'style': 'width: 100px;'}),
            'public_refresh_seconds': forms.NumberInput(attrs={'min': 3, 'max': 300, 'style': 'width: 90px;'}),
        }

    def __init__(self, *args, user=None, is_edit=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_edit = is_edit
        if is_edit:
            self.fields.pop('contest', None)
        else:
            qs = Contest.objects.filter(official_config__isnull=True).order_by('-start_time', '-id')
            if user and not can_manage_all_official_contests(user):
                qs = qs.filter(authors=user.profile) | qs.filter(curators=user.profile)
                qs = qs.distinct().order_by('-start_time', '-id')
            self.fields['contest'].queryset = qs
            self.fields['contest'].label_from_instance = lambda c: f'[{c.key}] {c.name}'

    def clean_allowed_ip_cidrs(self):
        raw = (self.cleaned_data.get('allowed_ip_cidrs') or '').strip()
        if not raw:
            return ''
        valid_lines = []
        for idx, line in enumerate(raw.splitlines(), start=1):
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            try:
                ipaddress.ip_network(s, strict=False)
            except ValueError:
                raise ValidationError(
                    _('Dòng %(line)d: "%(val)s" không phải địa chỉ IP hoặc CIDR hợp lệ.') % {'line': idx, 'val': s}
                )
            valid_lines.append(s)
        return '\n'.join(valid_lines)

    def clean_public_ranking_slug(self):
        val = (self.cleaned_data.get('public_ranking_slug') or '').strip()
        return val or None

    def clean(self):
        cleaned = super().clean()
        is_pub = cleaned.get('is_ranking_published')
        slug = cleaned.get('public_ranking_slug')
        if is_pub and not slug:
            contest = self.instance.contest if self.is_edit else cleaned.get('contest')
            if contest:
                cleaned['public_ranking_slug'] = contest.key
            else:
                self.add_error('public_ranking_slug', _('Vui lòng nhập đường dẫn Ranking khi bật chế độ công khai.'))
        return cleaned
