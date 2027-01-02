from functools import wraps

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied


def can_manage_official_contests(user):
    """
    Global gate to access /official-contest/ management panel:
    ONLY superusers or users/groups explicitly granted `official_contest.manage_official_contest`.
    """
    if not user or not user.is_authenticated:
        return False
    return bool(user.is_superuser or user.has_perm('official_contest.manage_official_contest'))


def can_manage_all_official_contests(user):
    """Return True if user can view/manage Official Contests belonging to other authors."""
    if not can_manage_official_contests(user):
        return False
    return bool(user.is_superuser or user.has_perm('judge.edit_all_contest'))


def can_manage_specific_official_contest(user, contest):
    """
    Object-level permission for a specific OfficialContestConfig & its Proctor Dashboard:
      - Must pass global gate (`can_manage_official_contests`).
      - Superuser (or user with `judge.edit_all_contest`) can manage any Official Contest.
      - Other authorized teachers (including `is_staff` without `edit_all_contest`) can ONLY
        manage Official Contests where they are listed in `contest.authors` or `contest.curators`.
    """
    if not can_manage_official_contests(user):
        return False
    if can_manage_all_official_contests(user):
        return True
    profile = getattr(user, 'profile', None)
    if profile is not None and profile.id in contest.editor_ids:
        return True
    return False


class OfficialContestAccessMixin(LoginRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_manage_official_contests(request.user):
            raise PermissionDenied('Bạn không có quyền truy cập phân hệ Kỳ thi chính thức.')
        return super().dispatch(request, *args, **kwargs)


def official_contest_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not can_manage_official_contests(request.user):
            raise PermissionDenied('Bạn không có quyền truy cập phân hệ Kỳ thi chính thức.')
        return view_func(request, *args, **kwargs)

    return _wrapped
