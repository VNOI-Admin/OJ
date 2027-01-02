from functools import wraps

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from offline_judge.bot import can_build_exam_package, can_manage_offline_judge


def get_client_ip(request):
    """Extract real client IP, preferring Cloudflare header if present."""
    if request is None:
        return None
    cf_ip = (request.META.get('HTTP_CF_CONNECTING_IP') or '').strip()
    if cf_ip:
        return cf_ip.split(',')[0].strip()
    xff = (request.META.get('HTTP_X_FORWARDED_FOR') or '').strip()
    if xff:
        return xff.split(',')[0].strip()
    return (request.META.get('REMOTE_ADDR') or '').strip() or None


def log_exam_package_event(exam, action, actor=None, request=None, detail=''):
    """Write an immutable security audit entry for exam authoring & package operations."""
    from offline_judge.models import OfflineExamPackageLog

    return OfflineExamPackageLog.objects.create(
        exam=exam,
        action=action,
        actor=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
        ip_address=get_client_ip(request),
        detail=(detail or '')[:2000],
    )


def get_accessible_exam_or_403(request, pk):
    """
    Fetch OfflineExam and enforce object-level council isolation.
    Logs ACCESS_DENIED audit event if an unauthorized staff/user attempts access.
    """
    from offline_judge.models import OfflineExam, OfflineExamPackageLog

    exam = get_object_or_404(OfflineExam, pk=pk)
    if not exam.is_accessible_by(request.user):
        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_ACCESS_DENIED,
            actor=request.user,
            request=request,
            detail=f'Từ chối truy cập kỳ thi cô lập bởi Hội đồng ({request.method} {request.path}).',
        )
        raise PermissionDenied(
            'Kỳ thi này đang được cô lập theo Hội đồng ra đề. Chỉ người tạo, thành viên Hội đồng được gán hoặc Superuser mới được phép truy cập.'
        )
    return exam


class OfflineJudgeAccessMixin(LoginRequiredMixin):
    """Restrict access to staff, superusers, or users with offline_judge.manage_exam."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_manage_offline_judge(request.user):
            raise PermissionDenied('Bạn không có quyền truy cập phân hệ Chấm bài Offline.')
        return super().dispatch(request, *args, **kwargs)


class ExamPackageAccessMixin(OfflineJudgeAccessMixin):
    """Restrict exam paper authoring & encrypted package downloads."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_build_exam_package(request.user):
            raise PermissionDenied('Bạn không có quyền soạn đề và đóng gói bộ đề/test.')
        return super().dispatch(request, *args, **kwargs)


def offline_judge_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not can_manage_offline_judge(request.user):
            raise PermissionDenied('Bạn không có quyền truy cập phân hệ Chấm bài Offline.')
        return view_func(request, *args, **kwargs)

    return _wrapped
