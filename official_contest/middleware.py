import re
from datetime import timedelta

from django.contrib import auth, messages
from django.core.cache import cache
from django.http import HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from judge.models import ContestParticipation, Submission
from official_contest.models import OfficialContestAuditLog, OfficialContestConfig, OfficialContestParticipant
from official_contest.services.security import (
    delete_django_session,
    find_active_official_exam_for_profile,
    get_client_ip,
    is_ip_in_allowed_cidrs,
    log_audit_event,
    verify_seb_request,
)

# Always-allowed technical/auth paths even during lockdown
ALWAYS_ALLOWED_PREFIXES = (
    '/static/',
    '/media/',
    '/accounts/logout',
    '/set-theme/',
    '/i18n/',
    '/official-contest/telemetry/',
    '/widgets/language_template',
    '/widgets/preview/',
    '/channels/',
)

SUBMISSION_PATH_RE = re.compile(r'^/(?:submission|src)/(\d+)(?:/(?:raw|download|abort))?/?$')
PROBLEM_PATH_RE = re.compile(r'^/problem/([a-z0-9_]+)(/.*)?$')
CONTEST_PATH_RE = re.compile(r'^/contest/([a-z0-9_]+)(/.*)?$')

DISALLOWED_CONTEST_SUBPATHS = (
    '/leave',
    '/edit',
    '/delete',
    '/clone',
    '/moss',
    '/announce',
    '/data/',
    '/make_problems_public',
    '/replay/',
)

DISALLOWED_PROBLEM_SUBPATHS = (
    '/editorial',
    '/comments',
    '/submissions',
    '/rank',
    '/edit',
    '/delete',
    '/clone',
    '/test_data',
    '/data/',
    '/download/',
    '/manage/',
    '/update-polygon',
)


class OfficialExamLockdownMiddleware:
    """
    Enforces Official Contest security policies ONLY for contestants of an active
    OfficialContestConfig during its exam window (including pre-exam lock & individual extra_minutes).
    Zero impact on staff, contest editors, or non-participating CSOJ users.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.official_exam_config = None
        request.official_exam_participant = None
        request.official_telemetry_enabled = False

        if not request.user.is_authenticated:
            return self.get_response(request)

        path = request.path or '/'

        # Skip static, media, logout, live scoreboard, and admin/staff accounts
        if path.startswith(ALWAYS_ALLOWED_PREFIXES) or path.startswith('/live/'):
            return self.get_response(request)
        if request.user.is_superuser or request.user.is_staff:
            return self.get_response(request)

        profile = getattr(request, 'profile', None)
        if profile is None:
            return self.get_response(request)

        # Auto-lock expired generated exam accounts if configured
        locked_resp = self._check_expired_generated_account(request, profile)
        if locked_resp is not None:
            return locked_resp

        config, participant = find_active_official_exam_for_profile(profile)
        if config is None:
            return self.get_response(request)

        request.official_exam_config = config
        request.official_exam_participant = participant
        request.official_telemetry_enabled = bool(config.enable_soft_telemetry)

        client_ip = get_client_ip(request)
        contest = config.contest
        now = timezone.now()

        # 1. Check suspended or disqualified
        live_part = ContestParticipation.objects.filter(
            contest=contest,
            user=profile,
            virtual=ContestParticipation.LIVE,
        ).first()
        if participant.is_suspended or (live_part and live_part.is_disqualified):
            return self._render_blocked(
                request,
                config,
                title='Tài khoản đã bị tạm đình chỉ / loại khỏi kỳ thi',
                message='Giám thị đã tạm đình chỉ hoặc loại tài khoản của bạn khỏi kỳ thi chính thức này. Vui lòng liên hệ hội đồng thi.',
            )

        # 2. Safe Exam Browser (SEB) enforcement
        if config.require_seb and not verify_seb_request(request, config):
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_SEB_DENIED,
                severity=OfficialContestAuditLog.SEV_CRITICAL,
                profile=profile,
                ip_address=client_ip,
                path=path,
                detail=f'User-Agent: {(request.META.get("HTTP_USER_AGENT") or "")[:180]}',
                increment_warning=True,
                throttle_key=f'oc_seb:{config.pk}:{profile.pk}',
                throttle_seconds=30,
            )
            return self._render_blocked(
                request,
                config,
                title='Yêu cầu trình duyệt Safe Exam Browser (SEB)',
                message='Kỳ thi chính thức này bắt buộc truy cập bằng trình duyệt Safe Exam Browser (SEB) với đúng tệp cấu hình của hội đồng thi.',
            )

        # 3. IP Whitelist (CIDR) enforcement
        if config.allowed_ip_cidrs and not is_ip_in_allowed_cidrs(client_ip, config.allowed_ip_cidrs):
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_IP_WHITELIST,
                severity=OfficialContestAuditLog.SEV_CRITICAL,
                profile=profile,
                ip_address=client_ip,
                path=path,
                detail=f'IP {client_ip or "unknown"} không nằm trong dải IP phòng thi cho phép.',
                increment_warning=True,
                throttle_key=f'oc_ipwl:{config.pk}:{profile.pk}:{client_ip}',
                throttle_seconds=30,
            )
            return self._render_blocked(
                request,
                config,
                title='Địa chỉ IP không thuộc phạm vi phòng thi',
                message=f'Địa chỉ IP hiện tại của bạn ({client_ip or "không xác định"}) không nằm trong dải IP phòng máy được phép tham gia kỳ thi này.',
            )

        # 4. Single Active Session enforcement
        if not request.session.session_key:
            request.session.save()
        current_session_key = request.session.session_key or ''

        unlock_consumed = False
        if config.single_session_mode != OfficialContestConfig.SESSION_OFF and current_session_key:
            if not participant.active_session_key or participant.ip_unlock_once:
                participant.active_session_key = current_session_key
                if participant.ip_unlock_once:
                    unlock_consumed = True
                participant.save(update_fields=['active_session_key', 'updated_at'])
            elif participant.active_session_key != current_session_key:
                if config.single_session_mode == OfficialContestConfig.SESSION_KICK_OLD:
                    old_key = participant.active_session_key
                    delete_django_session(old_key)
                    participant.active_session_key = current_session_key
                    participant.save(update_fields=['active_session_key', 'updated_at'])
                    log_audit_event(
                        config=config,
                        event_type=OfficialContestAuditLog.EVT_SESSION_CONFLICT,
                        severity=OfficialContestAuditLog.SEV_WARNING,
                        profile=profile,
                        ip_address=client_ip,
                        path=path,
                        detail='Phát hiện đăng nhập từ phiên/máy mới; đã tự động đăng xuất phiên cũ.',
                        increment_warning=True,
                    )
                elif config.single_session_mode == OfficialContestConfig.SESSION_BLOCK_NEW:
                    log_audit_event(
                        config=config,
                        event_type=OfficialContestAuditLog.EVT_SESSION_CONFLICT,
                        severity=OfficialContestAuditLog.SEV_CRITICAL,
                        profile=profile,
                        ip_address=client_ip,
                        path=path,
                        detail='Chặn đăng nhập phiên thứ 2 khi phiên cũ đang hoạt động.',
                        increment_warning=True,
                    )
                    auth.logout(request)
                    return self._render_blocked(
                        request,
                        config,
                        title='Tài khoản đang được sử dụng trên máy khác',
                        message='Kỳ thi chỉ cho phép 1 phiên đăng nhập duy nhất. Nếu máy cũ gặp sự cố, vui lòng báo giám thị bấm "Mở khóa đổi máy" cho bạn.',
                    )

        # 5. IP Binding enforcement
        if config.ip_binding_mode != OfficialContestConfig.IP_OFF and client_ip:
            if not participant.bound_ip or participant.ip_unlock_once or unlock_consumed:
                participant.bound_ip = client_ip
                participant.ip_unlock_once = False
                participant.save(update_fields=['bound_ip', 'ip_unlock_once', 'updated_at'])
            elif participant.bound_ip != client_ip:
                if config.ip_binding_mode == OfficialContestConfig.IP_BLOCK:
                    log_audit_event(
                        config=config,
                        event_type=OfficialContestAuditLog.EVT_IP_MISMATCH,
                        severity=OfficialContestAuditLog.SEV_CRITICAL,
                        profile=profile,
                        ip_address=client_ip,
                        path=path,
                        detail=f'Chặn truy cập do đổi IP từ {participant.bound_ip} sang {client_ip}.',
                        increment_warning=True,
                        throttle_key=f'oc_ipblk:{config.pk}:{profile.pk}:{client_ip}',
                        throttle_seconds=30,
                    )
                    return self._render_blocked(
                        request,
                        config,
                        title='Phát hiện thay đổi địa chỉ IP giữa giờ thi',
                        message=f'Tài khoản của bạn đã gắn với IP {participant.bound_ip}, nhưng yêu cầu hiện tại đến từ IP {client_ip}. Vui lòng báo giám thị bấm "Mở khóa đổi máy/IP" nếu bạn vừa đổi máy.',
                    )
                elif config.ip_binding_mode == OfficialContestConfig.IP_WARN:
                    log_audit_event(
                        config=config,
                        event_type=OfficialContestAuditLog.EVT_IP_MISMATCH,
                        severity=OfficialContestAuditLog.SEV_WARNING,
                        profile=profile,
                        ip_address=client_ip,
                        path=path,
                        detail=f'Cảnh báo đổi IP từ {participant.bound_ip} sang {client_ip}.',
                        increment_warning=True,
                        throttle_key=f'oc_ipwarn:{config.pk}:{profile.pk}:{client_ip}',
                        throttle_seconds=60,
                    )
        elif unlock_consumed and participant.ip_unlock_once:
            participant.ip_unlock_once = False
            participant.save(update_fields=['ip_unlock_once', 'updated_at'])

        # 6. Throttled heartbeat update (every 30s)
        hb_key = f'oc_hb:{config.pk}:{profile.pk}'
        if cache.add(hb_key, 1, 30):
            first_enter = participant.last_seen_at is None
            participant.last_seen_at = now
            if client_ip:
                participant.last_ip = client_ip
            participant.last_user_agent = (request.META.get('HTTP_USER_AGENT') or '')[:255]
            participant.save(update_fields=['last_seen_at', 'last_ip', 'last_user_agent', 'updated_at'])
            if first_enter:
                log_audit_event(
                    config=config,
                    event_type=OfficialContestAuditLog.EVT_LOGIN_ENTER,
                    severity=OfficialContestAuditLog.SEV_INFO,
                    profile=profile,
                    ip_address=client_ip,
                    path=path,
                    detail='Thí sinh bắt đầu vào khu vực kỳ thi chính thức.',
                )

        # 7. Auto-join live contest once start_time has begun
        if config.auto_join_contest and now >= contest.start_time and now <= participant.effective_end_time:
            if not (request.in_contest and request.participation and request.participation.contest_id == contest.id):
                if live_part is None:
                    live_part, created = ContestParticipation.objects.get_or_create(
                        contest=contest,
                        user=profile,
                        virtual=ContestParticipation.LIVE,
                        defaults={'real_start': now},
                    )
                    if created:
                        contest.update_user_count()
                if not live_part.is_disqualified and profile.current_contest_id != live_part.id:
                    profile.current_contest = live_part
                    profile.save(update_fields=['current_contest'])
                request.participation = live_part
                request.in_contest = True

        # 8. Apply per-request VNOJ official_contest_mode restrictions (no profile edit, no blog, no abort, no leave org)
        if config.disable_abort_and_profile_edit:
            request.official_contest_mode = True

        # 9. Pre-exam lock waiting room (when before start_time and inside lock_before_minutes)
        if config.enforce_lockdown and now < contest.start_time:
            # Allow contest main page (which shows countdown) and logout
            contest_url = reverse('contest_view', args=[contest.key])
            if path.rstrip('/') != contest_url.rstrip('/'):
                if request.method == 'GET' and not self._is_ajax_or_api(request):
                    return HttpResponseRedirect(contest_url)
                return HttpResponseForbidden('Kỳ thi chính thức chưa bắt đầu — chế độ khóa trước giờ thi đang bật.')

        # 10. Strict URL Lockdown Whitelist
        if config.enforce_lockdown and not self._is_path_allowed(request, path, config, profile):
            log_audit_event(
                config=config,
                event_type=OfficialContestAuditLog.EVT_BLOCKED_URL,
                severity=OfficialContestAuditLog.SEV_WARNING,
                profile=profile,
                ip_address=client_ip,
                path=path,
                detail=f'Chặn truy cập đường dẫn ngoài phạm vi kỳ thi ({request.method} {path}).',
                increment_warning=True,
                throttle_key=f'oc_blk:{config.pk}:{profile.pk}:{path[:80]}',
                throttle_seconds=20,
            )
            if self._is_ajax_or_api(request) or request.method != 'GET':
                return HttpResponseForbidden('Chức năng này bị khóa trong thời gian thi chính thức.')
            messages.warning(
                request,
                f'Chế độ Kỳ thi chính thức đang bật ({contest.name}): bạn không thể truy cập "{path}" trong thời gian thi.',
            )
            return HttpResponseRedirect(reverse('contest_view', args=[contest.key]))

        return self.get_response(request)

    def _is_ajax_or_api(self, request) -> bool:
        path = request.path or ''
        return (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or path.startswith('/api/')
            or path.startswith('/o/')
            or path.startswith('/widgets/')
        )

    def _check_expired_generated_account(self, request, profile):
        """If this user is a generated exam account and all its exams ended with auto_lock, lock it."""
        cache_key = f'oc_genchk:{profile.pk}'
        if cache.get(cache_key) == 'ok':
            return None

        gen_parts = list(
            OfficialContestParticipant.objects.filter(
                profile=profile,
                is_generated_account=True,
                config__auto_lock_generated_accounts=True,
            ).select_related('config', 'config__contest')
        )
        if not gen_parts:
            cache.set(cache_key, 'ok', 120)
            return None

        now = timezone.now()
        # Keep active if ANY generated exam is still upcoming or running (including extra time)
        still_valid = any(now <= (gp.effective_end_time + timedelta(minutes=1)) for gp in gen_parts)
        if still_valid:
            cache.set(cache_key, 'ok', 60)
            return None

        # All generated exams have ended -> lock user and log out
        user = request.user
        user.is_active = False
        user.save(update_fields=['is_active'])
        auth.logout(request)
        return self._render_blocked(
            request,
            gen_parts[0].config,
            title='Tài khoản dự thi đã hết hạn',
            message='Kỳ thi chính thức đã kết thúc nên tài khoản dự thi tạm thời này đã tự động bị khóa.',
        )

    def _is_path_allowed(self, request, path: str, config: OfficialContestConfig, profile) -> bool:
        contest = config.contest

        # 1. Contest routes for THIS contest only (excluding /leave, /edit, /clone, /moss, ...)
        m_contest = CONTEST_PATH_RE.match(path)
        if m_contest:
            key, subpath = m_contest.group(1), (m_contest.group(2) or '')
            if key != contest.key:
                return False
            for forbidden in DISALLOWED_CONTEST_SUBPATHS:
                if subpath.startswith(forbidden):
                    return False
            # Block viewing other contestants' submissions if show_submission_list is False (CSOJ also checks)
            return True

        # 2. Problem routes ONLY for problems belonging to THIS contest
        m_prob = PROBLEM_PATH_RE.match(path)
        if m_prob:
            code, subpath = m_prob.group(1), (m_prob.group(2) or '')
            allowed_codes_key = f'oc_pcodes:{contest.id}'
            allowed_codes = cache.get(allowed_codes_key)
            if allowed_codes is None:
                allowed_codes = set(contest.problems.values_list('code', flat=True))
                cache.set(allowed_codes_key, allowed_codes, 30)
            if code not in allowed_codes:
                return False
            for forbidden in DISALLOWED_PROBLEM_SUBPATHS:
                if subpath.startswith(forbidden):
                    return False
            # Guard /resubmit/<id> so student can't load old pre-contest submission code!
            m_resub = re.match(r'^/resubmit/(\d+)/?$', subpath)
            if m_resub:
                sub_id = int(m_resub.group(1))
                return Submission.objects.filter(
                    pk=sub_id, user_id=profile.id, contest_object_id=contest.id
                ).exists()
            return True

        # 3. Submission & Source routes ONLY for OWN submissions in THIS contest
        m_sub = SUBMISSION_PATH_RE.match(path)
        if m_sub:
            sub_id = int(m_sub.group(1))
            if path.endswith('/abort') and config.disable_abort_and_profile_edit:
                return False
            return Submission.objects.filter(
                pk=sub_id,
                user_id=profile.id,
                contest_object_id=contest.id,
            ).exists()

        # 4. Internal testcase live polling widget ONLY for OWN contest submission
        if path.startswith('/widgets/submission_testcases'):
            sid = request.GET.get('id', '')
            if sid.isdigit():
                return Submission.objects.filter(
                    pk=int(sid),
                    user_id=profile.id,
                    contest_object_id=contest.id,
                ).exists()
            return False

        # 5. Clarification / Ticket routes (if contest uses clarifications)
        if path.startswith('/tickets/') or path.startswith('/ticket/'):
            return bool(contest.use_clarifications)

        # 6. Notifications AJAX (for contest push announcements)
        if path.startswith('/notifications/'):
            return True

        return False

    def _render_blocked(self, request, config: OfficialContestConfig, title: str, message: str):
        if self._is_ajax_or_api(request):
            return HttpResponseForbidden(message)
        return render(
            request,
            'official_contest/locked.html',
            {
                'title': title,
                'content_title': title,
                'lock_message': message,
                'config': config,
                'contest': config.contest,
            },
            status=403,
        )
