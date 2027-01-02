import json
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View

from judge.models import Contest, ContestParticipation
from official_contest.forms import OfficialContestConfigForm
from official_contest.models import (
    OfficialContestAuditLog,
    OfficialContestConfig,
    OfficialContestParticipant,
    generate_random_slug,
)
from official_contest.permissions import (
    OfficialContestAccessMixin,
    can_manage_all_official_contests,
    can_manage_specific_official_contest,
)
from official_contest.services.accounts import (
    AccountGenerationError,
    build_credentials_excel,
    generate_account_import_template_excel,
    generate_accounts_by_count,
    generate_accounts_from_excel,
    toggle_generated_accounts_lock,
)
from official_contest.services.scoreboard import (
    build_live_scoreboard_data,
    export_official_contest_excel,
    export_official_contest_sources_zip,
)
from official_contest.services.security import (
    delete_django_session,
    get_client_ip,
    invalidate_official_contest_caches,
    log_audit_event,
    sync_contest_participants,
)


def _get_managed_config_or_403(request, contest_key: str) -> OfficialContestConfig:
    config = get_object_or_404(
        OfficialContestConfig.objects.select_related('contest', 'created_by'),
        contest__key=contest_key,
    )
    if not can_manage_specific_official_contest(request.user, config.contest):
        raise PermissionDenied('Bạn không có quyền quản trị kỳ thi chính thức này.')
    return config


class OfficialContestListView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/list.html'

    def get(self, request):
        now = timezone.now()
        online_cutoff = now - timedelta(minutes=2)
        qs = (
            OfficialContestConfig.objects.select_related('contest', 'created_by')
            .annotate(
                participant_count=Count('participants', distinct=True),
                online_count=Count('participants', filter=Q(participants__last_seen_at__gte=online_cutoff), distinct=True),
                warning_total=Count(
                    'audit_logs',
                    filter=Q(audit_logs__severity__in=(OfficialContestAuditLog.SEV_WARNING, OfficialContestAuditLog.SEV_CRITICAL)),
                    distinct=True,
                ),
            )
            .order_by('-contest__start_time', '-id')
        )
        if not can_manage_all_official_contests(request.user):
            qs = qs.filter(Q(contest__authors=request.profile) | Q(contest__curators=request.profile)).distinct()

        q = (request.GET.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(contest__name__icontains=q) | Q(contest__key__icontains=q) | Q(public_ranking_slug__icontains=q))

        items = []
        for cfg in qs:
            items.append({
                'config': cfg,
                'phase': cfg.get_exam_phase(now),
            })

        return render(
            request,
            self.template_name,
            {
                'title': _('Kỳ thi chính thức'),
                'content_title': _('Quản lý Kỳ thi chính thức'),
                'tab': 'list',
                'items': items,
                'search_q': q,
            },
        )


class OfficialContestCreateView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/config_form.html'

    def get(self, request):
        initial = {}
        preselect_key = (request.GET.get('contest') or '').strip()
        if preselect_key:
            c = Contest.objects.filter(key=preselect_key, official_config__isnull=True).first()
            if c and can_manage_specific_official_contest(request.user, c):
                initial['contest'] = c.pk
                initial['public_ranking_slug'] = c.key
        form = OfficialContestConfigForm(user=request.user, is_edit=False, initial=initial)
        return render(
            request,
            self.template_name,
            {
                'title': _('Tạo Kỳ thi chính thức'),
                'content_title': _('Thiết lập Kỳ thi chính thức mới'),
                'tab': 'create',
                'is_edit': False,
                'config': None,
                'form': form,
                'random_slug': generate_random_slug(10),
            },
        )

    def post(self, request):
        form = OfficialContestConfigForm(request.POST, user=request.user, is_edit=False)
        if form.is_valid():
            contest = form.cleaned_data['contest']
            if not can_manage_specific_official_contest(request.user, contest):
                raise PermissionDenied('Bạn không có quyền chỉnh sửa kỳ thi này.')
            cfg = form.save(commit=False)
            cfg.created_by = request.user
            cfg.save()
            # Apply helpful defaults on Contest for official exam hygiene
            contest_updates = []
            if not contest.disallow_virtual:
                contest.disallow_virtual = True
                contest_updates.append('disallow_virtual')
            if not contest.push_announcements:
                contest.push_announcements = True
                contest_updates.append('push_announcements')
            if contest_updates:
                contest.save(update_fields=contest_updates)

            sync_contest_participants(cfg)
            invalidate_official_contest_caches()
            messages.success(request, _('Đã kích hoạt chế độ Kỳ thi chính thức cho "%(name)s".') % {'name': contest.name})
            return redirect('official_contest:proctor', contest_key=contest.key)

        return render(
            request,
            self.template_name,
            {
                'title': _('Tạo Kỳ thi chính thức'),
                'content_title': _('Thiết lập Kỳ thi chính thức mới'),
                'tab': 'create',
                'is_edit': False,
                'config': None,
                'form': form,
                'random_slug': generate_random_slug(10),
            },
        )


class OfficialContestEditView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/config_form.html'

    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        form = OfficialContestConfigForm(instance=config, user=request.user, is_edit=True)
        return render(
            request,
            self.template_name,
            {
                'title': _('Cấu hình bảo mật: %(name)s') % {'name': config.contest.name},
                'content_title': config.contest.name,
                'tab': 'config',
                'is_edit': True,
                'config': config,
                'form': form,
                'random_slug': generate_random_slug(10),
            },
        )

    def post(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        form = OfficialContestConfigForm(request.POST, instance=config, user=request.user, is_edit=True)
        if form.is_valid():
            form.save()
            invalidate_official_contest_caches()
            messages.success(request, _('Đã lưu cấu hình bảo mật & link bảng điểm cho "%(name)s".') % {'name': config.contest.name})
            return redirect('official_contest:config', contest_key=config.contest.key)

        return render(
            request,
            self.template_name,
            {
                'title': _('Cấu hình bảo mật: %(name)s') % {'name': config.contest.name},
                'content_title': config.contest.name,
                'tab': 'config',
                'is_edit': True,
                'config': config,
                'form': form,
                'random_slug': generate_random_slug(10),
            },
        )


class OfficialContestToggleRankingView(OfficialContestAccessMixin, View):
    def post(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        if not config.public_ranking_slug:
            config.public_ranking_slug = config.contest.key
        config.is_ranking_published = not config.is_ranking_published
        config.save(update_fields=['is_ranking_published', 'public_ranking_slug', 'updated_at'])
        invalidate_official_contest_caches()
        if config.is_ranking_published:
            messages.success(
                request,
                _('Đã BẬT công khai bảng điểm tại %(url)s') % {'url': config.get_public_ranking_url()},
            )
        else:
            messages.info(request, _('Đã ẨN đường link bảng điểm công khai.'))
        next_url = request.POST.get('next') or reverse('official_contest:proctor', args=[config.contest.key])
        return redirect(next_url)


class OfficialContestDeleteConfigView(OfficialContestAccessMixin, View):
    def post(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        name = config.contest.name
        config.delete()
        invalidate_official_contest_caches()
        messages.success(
            request,
            _('Đã gỡ cấu hình Kỳ thi chính thức khỏi "%(name)s" (kỳ thi Contest gốc trên CSOJ vẫn được giữ nguyên).') % {'name': name},
        )
        return redirect('official_contest:list')


class ProctorDashboardView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/proctor.html'

    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        sync_contest_participants(config)
        contest = config.contest
        now = timezone.now()

        participants = list(
            OfficialContestParticipant.objects.filter(config=config)
            .select_related('profile__user')
            .order_by('student_code', 'profile__user__username')
        )
        part_map = {
            cp.user_id: cp
            for cp in ContestParticipation.objects.filter(contest=contest, virtual=ContestParticipation.LIVE)
        }

        search_q = (request.GET.get('q') or '').strip().lower()
        status_filter = (request.GET.get('pstatus') or '').strip()

        rows = []
        stats = {'total': 0, 'online': 0, 'not_entered': 0, 'warnings': 0, 'suspended_dq': 0}

        for op in participants:
            cp = part_map.get(op.profile_id)
            is_dq = bool(cp and cp.is_disqualified)
            is_online = op.is_online
            stats['total'] += 1
            if is_online:
                stats['online'] += 1
            if op.last_seen_at is None:
                stats['not_entered'] += 1
            if op.warning_count > 0:
                stats['warnings'] += 1
            if op.is_suspended or is_dq:
                stats['suspended_dq'] += 1

            if search_q:
                hay = f'{op.student_code} {op.profile.username} {op.full_name} {op.class_school} {op.bound_ip or ""} {op.last_ip or ""}'.lower()
                if search_q not in hay:
                    continue
            if status_filter == 'online' and not is_online:
                continue
            elif status_filter == 'offline' and is_online:
                continue
            elif status_filter == 'warn' and op.warning_count == 0:
                continue
            elif status_filter == 'dq' and not (op.is_suspended or is_dq):
                continue

            rows.append({
                'op': op,
                'cp': cp,
                'is_online': is_online,
                'is_dq': is_dq,
                'score': round(cp.score, 3) if (cp and not is_dq) else None,
            })

        # Audit logs with optional filter
        log_qs = (
            OfficialContestAuditLog.objects.filter(config=config)
            .select_related('profile__user', 'actor')
            .order_by('-created_at', '-id')
        )
        sev_filter = (request.GET.get('severity') or '').strip()
        if sev_filter in dict(OfficialContestAuditLog.SEVERITY_CHOICES):
            log_qs = log_qs.filter(severity=sev_filter)
        evt_filter = (request.GET.get('event_type') or '').strip()
        if evt_filter in dict(OfficialContestAuditLog.EVENT_CHOICES):
            log_qs = log_qs.filter(event_type=evt_filter)

        log_paginator = Paginator(log_qs, 30)
        log_page = log_paginator.get_page(request.GET.get('log_page') or 1)

        return render(
            request,
            self.template_name,
            {
                'title': _('Giám thị: %(name)s') % {'name': contest.name},
                'content_title': contest.name,
                'tab': 'proctor',
                'config': config,
                'contest': contest,
                'phase': config.get_exam_phase(now),
                'stats': stats,
                'rows': rows,
                'search_q': (request.GET.get('q') or '').strip(),
                'status_filter': status_filter,
                'logs': log_page.object_list,
                'log_page': log_page,
                'sev_filter': sev_filter,
                'evt_filter': evt_filter,
                'severity_choices': OfficialContestAuditLog.SEVERITY_CHOICES,
                'event_choices': OfficialContestAuditLog.EVENT_CHOICES,
            },
        )


class ProctorDashboardAjaxView(OfficialContestAccessMixin, View):
    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        now = timezone.now()
        participants = list(
            OfficialContestParticipant.objects.filter(config=config)
            .select_related('profile__user')
        )
        part_map = {
            cp.user_id: cp
            for cp in ContestParticipation.objects.filter(contest=config.contest, virtual=ContestParticipation.LIVE)
        }

        stats = {'total': len(participants), 'online': 0, 'not_entered': 0, 'warnings': 0, 'suspended_dq': 0}
        p_rows = []
        for op in participants:
            cp = part_map.get(op.profile_id)
            is_dq = bool(cp and cp.is_disqualified)
            is_online = op.is_online
            if is_online:
                stats['online'] += 1
            if op.last_seen_at is None:
                stats['not_entered'] += 1
            if op.warning_count > 0:
                stats['warnings'] += 1
            if op.is_suspended or is_dq:
                stats['suspended_dq'] += 1

            p_rows.append({
                'id': op.pk,
                'is_online': is_online,
                'last_seen': timezone.localtime(op.last_seen_at).strftime('%H:%M:%S') if op.last_seen_at else '—',
                'bound_ip': op.bound_ip or '—',
                'last_ip': op.last_ip or '—',
                'extra_minutes': op.extra_minutes,
                'warning_count': op.warning_count,
                'is_suspended': op.is_suspended,
                'is_dq': is_dq,
                'ip_unlock_once': op.ip_unlock_once,
                'score': round(cp.score, 3) if (cp and not is_dq) else None,
            })

        recent_logs = [
            {
                'time': timezone.localtime(lg.created_at).strftime('%H:%M:%S'),
                'severity': lg.severity,
                'username': lg.profile.username if lg.profile_id else '—',
                'event': lg.get_event_type_display(),
                'ip': lg.ip_address or '—',
                'detail': lg.detail,
            }
            for lg in OfficialContestAuditLog.objects.filter(config=config)
            .select_related('profile__user')
            .order_by('-created_at')[:15]
        ]

        return JsonResponse({
            'ok': True,
            'phase': config.get_exam_phase(now),
            'stats': stats,
            'participants': p_rows,
            'recent_logs': recent_logs,
        })


class ProctorActionView(OfficialContestAccessMixin, View):
    def post(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        participant_id = (request.POST.get('participant_id') or '').strip()
        action = (request.POST.get('action') or '').strip()

        if not participant_id.isdigit():
            messages.error(request, _('Thí sinh không hợp lệ.'))
            return redirect('official_contest:proctor', contest_key=contest_key)

        op = get_object_or_404(
            OfficialContestParticipant.objects.select_related('profile__user'),
            pk=int(participant_id),
            config=config,
        )
        contest = config.contest
        profile = op.profile
        actor_ip = get_client_ip(request)

        if action == 'force_logout':
            delete_django_session(op.active_session_key)
            op.active_session_key = ''
            op.save(update_fields=['active_session_key', 'updated_at'])
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_FORCE_LOGOUT,
                severity=OfficialContestAuditLog.SEV_INFO,
                profile=profile,
                ip_address=actor_ip,
                detail=f'Giám thị {request.user.username} đá phiên đăng nhập hiện tại của thí sinh.',
                actor=request.user,
            )
            messages.success(request, _('Đã đá phiên đăng nhập của %(u)s.') % {'u': profile.username})

        elif action == 'unlock_ip':
            delete_django_session(op.active_session_key)
            op.active_session_key = ''
            op.bound_ip = None
            op.ip_unlock_once = True
            op.save(update_fields=['active_session_key', 'bound_ip', 'ip_unlock_once', 'updated_at'])
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_PROCTOR_ACTION,
                severity=OfficialContestAuditLog.SEV_INFO,
                profile=profile,
                ip_address=actor_ip,
                detail=f'Giám thị {request.user.username} mở khóa cho phép đổi máy/IP 1 lần.',
                actor=request.user,
            )
            messages.success(request, _('Đã mở khóa đổi máy/IP cho %(u)s.') % {'u': profile.username})

        elif action == 'extra_time':
            raw_min = (request.POST.get('extra_minutes') or '0').strip()
            add_delta = (request.POST.get('add_minutes') or '').strip()
            try:
                if add_delta:
                    new_extra = max(0, min(600, op.extra_minutes + int(add_delta)))
                else:
                    new_extra = max(0, min(600, int(raw_min)))
            except ValueError:
                messages.error(request, _('Số phút bù giờ không hợp lệ.'))
                return redirect('official_contest:proctor', contest_key=contest_key)

            old_extra = op.extra_minutes
            op.extra_minutes = new_extra
            op.save(update_fields=['extra_minutes', 'updated_at'])
            invalidate_official_contest_caches(contest_id=contest.id, profile_id=profile.id)
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_EXTRA_TIME,
                severity=OfficialContestAuditLog.SEV_INFO,
                profile=profile,
                ip_address=actor_ip,
                detail=f'Giám thị {request.user.username} điều chỉnh thời gian bù: {old_extra} → {new_extra} phút.',
                actor=request.user,
            )
            messages.success(
                request,
                _('Đã cập nhật thời gian bù cho %(u)s thành +%(m)d phút.') % {'u': profile.username, 'm': new_extra},
            )

        elif action in ('suspend', 'unsuspend'):
            op.is_suspended = (action == 'suspend')
            op.save(update_fields=['is_suspended', 'updated_at'])
            if op.is_suspended:
                delete_django_session(op.active_session_key)
                op.active_session_key = ''
                op.save(update_fields=['active_session_key'])
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_DISQUALIFY,
                severity=OfficialContestAuditLog.SEV_CRITICAL if op.is_suspended else OfficialContestAuditLog.SEV_INFO,
                profile=profile,
                ip_address=actor_ip,
                detail=f'Giám thị {request.user.username} {"tạm đình chỉ" if op.is_suspended else "gỡ tạm đình chỉ"} thí sinh.',
                actor=request.user,
            )
            messages.success(
                request,
                _('Đã %(act)s thí sinh %(u)s.')
                % {'act': 'tạm đình chỉ' if op.is_suspended else 'gỡ tạm đình chỉ', 'u': profile.username},
            )

        elif action in ('disqualify', 'reinstate'):
            dq = (action == 'disqualify')
            cp, _created = ContestParticipation.objects.get_or_create(
                contest=contest,
                user=profile,
                virtual=ContestParticipation.LIVE,
                defaults={'real_start': contest.start_time},
            )
            cp.set_disqualified(dq)
            if dq:
                delete_django_session(op.active_session_key)
                op.active_session_key = ''
                op.save(update_fields=['active_session_key', 'updated_at'])
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_DISQUALIFY,
                severity=OfficialContestAuditLog.SEV_CRITICAL if dq else OfficialContestAuditLog.SEV_INFO,
                profile=profile,
                ip_address=actor_ip,
                detail=f'Giám thị {request.user.username} {"loại (Disqualify)" if dq else "khôi phục"} kết quả thí sinh.',
                actor=request.user,
            )
            messages.success(
                request,
                _('Đã %(act)s thí sinh %(u)s.')
                % {'act': 'loại (Disqualify)' if dq else 'khôi phục', 'u': profile.username},
            )
        else:
            messages.error(request, _('Thao tác giám thị không hợp lệ.'))

        return redirect('official_contest:proctor', contest_key=contest_key)


class BulkAccountManageView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/accounts.html'

    def _session_key(self, config_pk):
        return f'official_contest_last_creds_{config_pk}'

    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        sync_contest_participants(config)
        generated_participants = list(
            OfficialContestParticipant.objects.filter(config=config, is_generated_account=True)
            .select_related('profile__user')
            .order_by('student_code', 'profile__user__username')
        )
        last_creds = request.session.get(self._session_key(config.pk)) or []
        return render(
            request,
            self.template_name,
            {
                'title': _('Tài khoản dự thi: %(name)s') % {'name': config.contest.name},
                'content_title': config.contest.name,
                'tab': 'accounts',
                'config': config,
                'generated_participants': generated_participants,
                'last_creds': last_creds,
                'active_gen_count': sum(1 for gp in generated_participants if gp.profile.user.is_active),
            },
        )

    def post(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        mode = (request.POST.get('mode') or '').strip()

        if mode == 'quick':
            prefix = (request.POST.get('prefix') or config.contest.key[:10]).strip()
            try:
                count = int(request.POST.get('count') or 0)
                start_num = int(request.POST.get('start_number') or 1)
            except ValueError:
                messages.error(request, _('Số lượng hoặc số bắt đầu không hợp lệ.'))
                return redirect('official_contest:accounts', contest_key=contest_key)
            class_school = (request.POST.get('class_school') or '').strip()
            try:
                rows = generate_accounts_by_count(config, prefix=prefix, count=count, start_number=start_num, class_school=class_school)
            except AccountGenerationError as exc:
                messages.error(request, str(exc))
            else:
                request.session[self._session_key(config.pk)] = rows
                messages.success(
                    request,
                    _('Đã tạo thành công %(n)d tài khoản dự thi và tự động thêm vào kỳ thi. Hãy tải ngay file Excel phiếu tài khoản bên dưới!') % {'n': len(rows)},
                )

        elif mode == 'excel':
            xl = request.FILES.get('excel_file')
            prefix = (request.POST.get('prefix') or config.contest.key[:10]).strip()
            if not xl:
                messages.error(request, _('Vui lòng chọn file Excel (.xlsx) danh sách thí sinh.'))
            else:
                try:
                    rows = generate_accounts_from_excel(config, xl, prefix=prefix)
                except AccountGenerationError as exc:
                    messages.error(request, str(exc))
                else:
                    request.session[self._session_key(config.pk)] = rows
                    messages.success(
                        request,
                        _('Đã tạo %(n)d tài khoản từ file Excel và tự động thêm vào danh sách thí sinh!') % {'n': len(rows)},
                    )

        elif mode in ('lock_generated', 'unlock_generated'):
            lock = (mode == 'lock_generated')
            cnt = toggle_generated_accounts_lock(config, lock=lock)
            messages.success(
                request,
                _('Đã %(act)s %(n)d tài khoản sinh tự động.') % {'act': 'khóa đăng nhập' if lock else 'mở khóa', 'n': cnt},
            )
        else:
            messages.error(request, _('Yêu cầu không hợp lệ.'))

        return redirect('official_contest:accounts', contest_key=contest_key)


class DownloadAccountTemplateView(OfficialContestAccessMixin, View):
    def get(self, request, contest_key):
        _get_managed_config_or_403(request, contest_key)
        content = generate_account_import_template_excel()
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="Mau_TaiKhoan_{contest_key}.xlsx"'
        return resp


class DownloadGeneratedCredentialsView(OfficialContestAccessMixin, View):
    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        rows = request.session.get(f'official_contest_last_creds_{config.pk}')
        if not rows:
            messages.warning(request, _('Không có danh sách mật khẩu mới tạo trong phiên hiện tại (mật khẩu chỉ hiển thị ngay sau khi tạo để bảo mật).'))
            return redirect('official_contest:accounts', contest_key=contest_key)
        content = build_credentials_excel(config, rows)
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="Phieu_TaiKhoan_{contest_key}.xlsx"'
        return resp


class PostExamExportView(OfficialContestAccessMixin, View):
    template_name = 'official_contest/export.html'

    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        summary = build_live_scoreboard_data(config, bypass_freeze=True)
        warning_count = OfficialContestAuditLog.objects.filter(
            config=config,
            severity__in=(OfficialContestAuditLog.SEV_WARNING, OfficialContestAuditLog.SEV_CRITICAL),
        ).count()
        return render(
            request,
            self.template_name,
            {
                'title': _('Xuất biên bản & Lưu trữ: %(name)s') % {'name': config.contest.name},
                'content_title': config.contest.name,
                'tab': 'export',
                'config': config,
                'summary': summary,
                'warning_count': warning_count,
            },
        )


class ExportOfficialExcelView(OfficialContestAccessMixin, View):
    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        content = export_official_contest_excel(config)
        date_str = timezone.localtime(timezone.now()).strftime('%Y%m%d')
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = f'attachment; filename="BienBan_{config.contest.key}_{date_str}.xlsx"'
        return resp


class ExportOfficialSourcesZipView(OfficialContestAccessMixin, View):
    def get(self, request, contest_key):
        config = _get_managed_config_or_403(request, contest_key)
        content = export_official_contest_sources_zip(config)
        date_str = timezone.localtime(timezone.now()).strftime('%Y%m%d')
        resp = HttpResponse(content, content_type='application/zip')
        resp['Content-Disposition'] = f'attachment; filename="BaiLam_{config.contest.key}_{date_str}.zip"'
        return resp


class SoftTelemetryAjaxView(View):
    """Receive lightweight browser anti-cheat alerts (tab switch / long paste) during an official exam."""

    def post(self, request):
        if not request.user.is_authenticated or not getattr(request, 'profile', None):
            return JsonResponse({'ok': False}, status=403)

        from official_contest.services.security import find_active_official_exam_for_profile

        config, _part = find_active_official_exam_for_profile(request.profile)
        if not config or not config.enable_soft_telemetry:
            return JsonResponse({'ok': True, 'ignored': True})

        try:
            payload = json.loads(request.body.decode('utf-8'))
        except Exception:
            return JsonResponse({'ok': False}, status=400)

        ev = (payload.get('event') or '').strip().upper()
        detail = (payload.get('detail') or '')[:300]
        path = (payload.get('path') or request.META.get('HTTP_REFERER') or '')[:512]
        client_ip = get_client_ip(request)

        if ev == 'TAB_SWITCH':
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_TAB_SWITCH,
                severity=OfficialContestAuditLog.SEV_WARNING,
                profile=request.profile,
                ip_address=client_ip,
                path=path,
                detail=detail or 'Thí sinh rời khỏi tab / mất focus cửa sổ làm bài.',
                increment_warning=True,
                throttle_key=f'oc_tab:{config.pk}:{request.profile.pk}',
                throttle_seconds=15,
            )
        elif ev == 'LONG_PASTE':
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_LONG_PASTE,
                severity=OfficialContestAuditLog.SEV_WARNING,
                profile=request.profile,
                ip_address=client_ip,
                path=path,
                detail=detail or 'Phát hiện dán đoạn mã nguồn dài.',
                increment_warning=True,
                throttle_key=f'oc_paste:{config.pk}:{request.profile.pk}',
                throttle_seconds=15,
            )

        return JsonResponse({'ok': True})


class PublicLiveRankingView(View):
    """Redesigned full-width public live scoreboard at /live/<slug>/ (no login required when published)."""

    template_name = 'official_contest/live_ranking.html'

    def _get_config_or_404(self, request, slug):
        config = get_object_or_404(
            OfficialContestConfig.objects.select_related('contest'),
            public_ranking_slug=slug,
        )
        is_preview = False
        if not config.is_ranking_published:
            if request.user.is_authenticated and can_manage_specific_official_contest(request.user, config.contest):
                is_preview = True
            else:
                raise Http404('Bảng xếp hạng hiện chưa được công khai.')
        return config, is_preview

    def get(self, request, slug):
        config, is_preview = self._get_config_or_404(request, slug)
        data = build_live_scoreboard_data(config, bypass_freeze=False)
        return render(
            request,
            self.template_name,
            {
                'title': data['title'],
                'config': config,
                'contest': config.contest,
                'is_preview': is_preview,
                'initial_data': data,
                'initial_data_json': json.dumps(data, ensure_ascii=False),
                'data_url': reverse('official_contest_live:live_ranking_data', args=[slug]),
            },
        )


class PublicLiveRankingAjaxView(PublicLiveRankingView):
    def get(self, request, slug):
        config, _is_preview = self._get_config_or_404(request, slug)
        data = build_live_scoreboard_data(config, bypass_freeze=False)
        return JsonResponse(data)
