"""Shared pagination utility preserving active filter query parameters across LMS list views."""

from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator

DEFAULT_ALLOWED_PER_PAGE = (10, 20, 50, 100)


def paginate_queryset(
    request,
    queryset_or_list,
    *,
    default_per_page=20,
    page_param='page',
    per_page_param='per_page',
    allowed_per_page=DEFAULT_ALLOWED_PER_PAGE,
):
    """Paginate any QuerySet or sequence and return a rich dict usable directly by `partials/pagination.html`."""
    raw_pp = (request.GET.get(per_page_param) or '').strip()
    try:
        per_page = int(raw_pp)
        if per_page not in allowed_per_page:
            per_page = default_per_page
    except (TypeError, ValueError):
        per_page = default_per_page

    paginator = Paginator(queryset_or_list, per_page)
    raw_page = request.GET.get(page_param, 1)
    try:
        page_obj = paginator.page(raw_page)
    except PageNotAnInteger:
        page_obj = paginator.page(1)
    except EmptyPage:
        page_obj = paginator.page(paginator.num_pages)

    # Build base query string preserving all current filters EXCEPT `page_param`
    qd = request.GET.copy()
    qd.pop(page_param, None)
    base_qs = qd.urlencode()

    # Build query string without page or per_page (for per_page selector)
    qd_no_pp = qd.copy()
    qd_no_pp.pop(per_page_param, None)
    base_qs_no_pp = qd_no_pp.urlencode()

    # Compute compact elided page range
    try:
        page_range = list(paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1))
    except Exception:
        page_range = list(paginator.page_range)

    return {
        'page_obj': page_obj,
        'paginator': paginator,
        'items': list(page_obj.object_list),
        'total_count': paginator.count,
        'per_page': per_page,
        'allowed_per_page': list(allowed_per_page),
        'page_param': page_param,
        'per_page_param': per_page_param,
        'base_qs': base_qs,
        'base_qs_no_pp': base_qs_no_pp,
        'page_range': page_range,
        'start_index': page_obj.start_index() if paginator.count else 0,
        'end_index': page_obj.end_index() if paginator.count else 0,
    }
