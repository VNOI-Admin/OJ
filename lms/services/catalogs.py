"""Smart catalog management: School/Department vs Personal teacher isolation with automatic deduplication."""

import re

from django.db.models import Q
from django.utils.text import slugify

from lms.models import ResourceTag, Topic
from lms.permissions import (
    can_manage_official_catalog,
    get_profile,
    get_user_department_ids,
    visible_topics_queryset,
)


def normalize_label(text):
    return re.sub(r'\s+', ' ', (text or '').strip()).casefold()


def grouped_topics_for_user(user, subject=None):
    """Return {'official': [...], 'personal': [...]} for clean <optgroup> dropdowns."""
    qs = visible_topics_queryset(user, subject=subject).order_by('subject__order', 'grade_level', 'order', 'name')
    official = []
    personal = []
    for t in qs:
        if t.scope == 'personal':
            personal.append(t)
        else:
            official.append(t)
    return {'official': official, 'personal': personal}


def find_or_create_topic_smart(
    user,
    *,
    subject,
    name,
    grade_level=0,
    parent=None,
    code='',
    requested_scope='personal',
    department=None,
    description='',
    order=0,
):
    """Create a Topic while preventing duplicates against existing School/Department official topics.

    Returns:
        dict: {'topic': Topic, 'created': bool, 'reused_official': bool, 'message': str}
    """
    clean_name = re.sub(r'\s+', ' ', (name or '').strip())
    norm_target = normalize_label(clean_name)
    profile = get_profile(user)
    dept_ids = get_user_department_ids(user)
    grade_val = int(grade_level or 0)

    # 1. Check Official (School-wide or User's Departments) first to prevent redundant teacher entries
    official_q = Q(scope='official', department__isnull=True)
    if dept_ids:
        official_q |= Q(scope='official', department_id__in=dept_ids)
    official_candidates = Topic.objects.filter(
        official_q,
        subject=subject,
        grade_level__in=({grade_val, 0} if grade_val else {0}),
    ).select_related('department')

    for cand in official_candidates:
        if normalize_label(cand.name) == norm_target:
            return {
                'topic': cand,
                'created': False,
                'reused_official': True,
                'message': (
                    f'Chủ đề "{cand.name}" đã tồn tại trong danh mục {cand.scope_badge} — '
                    'hệ thống đã tự chọn mục chuẩn để tránh trùng lặp.'
                ),
            }

    # 2. Check teacher's own existing personal topics
    if profile:
        personal_candidates = Topic.objects.filter(
            scope='personal', owner=profile, subject=subject, grade_level=grade_val,
        )
        for cand in personal_candidates:
            if normalize_label(cand.name) == norm_target:
                return {
                    'topic': cand,
                    'created': False,
                    'reused_official': False,
                    'message': f'Chủ đề cá nhân "{cand.name}" đã có sẵn — đã tự động chọn.',
                }

    # 3. Determine effective scope (only Admin / Department Head can create official topics)
    if requested_scope == 'official' and can_manage_official_catalog(user):
        eff_scope = 'official'
        eff_owner = None
        eff_dept = department
    else:
        eff_scope = 'personal'
        eff_owner = profile
        eff_dept = None

    # 4. Prevent IntegrityError on unique_together (subject, code):
    #    - If same (subject, code, grade_level) already exists in matching scope -> reuse/update cleanly.
    #    - If same (subject, code) exists for a DIFFERENT grade_level or owner (e.g. Grade 10 'A.1' vs Grade 11 'A.1')
    #      -> disambiguate code automatically (e.g. 'K11_A.1' or 'A.1_2') instead of crashing!
    clean_code = (code or '').strip().upper()[:60]
    if clean_code:
        clash = Topic.objects.filter(subject=subject, code__iexact=clean_code).first()
        if clash:
            same_grade = (clash.grade_level == grade_val)
            same_official = (clash.scope == 'official' and (eff_scope == 'official' or not clash.department_id or clash.department_id in dept_ids))
            same_personal = (clash.scope == 'personal' and profile and clash.owner_id == profile.id)
            if same_grade and (same_official or same_personal):
                return {
                    'topic': clash,
                    'created': False,
                    'reused_official': (clash.scope == 'official' and eff_scope != 'official'),
                    'message': f'Chủ đề mã "{clash.code}" ({clash.name}) đã tồn tại — hệ thống đã đối chiếu để cập nhật/tái sử dụng.',
                }
            # Different grade or different owner -> auto-disambiguate code cleanly
            prefix = f'K{grade_val}_' if grade_val else (f'U{profile.id}_' if (eff_scope == 'personal' and profile) else '')
            base_cand = f'{prefix}{clean_code}'[:54] if prefix else clean_code[:54]
            cand_code = base_cand
            suffix = 2
            while Topic.objects.filter(subject=subject, code__iexact=cand_code).exists():
                cand_code = f'{base_cand[:50]}_{suffix}'
                suffix += 1
            clean_code = cand_code

    topic = Topic.objects.create(
        subject=subject,
        parent=parent,
        code=clean_code,
        name=clean_name,
        grade_level=grade_val,
        scope=eff_scope,
        department=eff_dept,
        owner=eff_owner,
        order=int(order or 0),
        description=(description or '').strip(),
    )
    return {
        'topic': topic,
        'created': True,
        'reused_official': False,
        'message': f'Đã thêm chủ đề "{topic.name}" ({topic.scope_badge}).',
    }


def find_or_create_tag_smart(user, *, name, category='general', requested_official=False):
    """Create or reuse a ResourceTag case-insensitively / by slug to avoid duplicates."""
    clean_name = re.sub(r'\s+', ' ', (name or '').strip())[:64]
    slug = slugify(clean_name)[:75] or 'tag'
    existing = ResourceTag.objects.filter(Q(name__iexact=clean_name) | Q(slug=slug)).first()
    if existing:
        msg = (
            f'Thẻ "#{existing.name}" đã có trong danh mục chuẩn — đã tự chọn.'
            if existing.is_official
            else f'Thẻ "#{existing.name}" đã tồn tại — đã tự chọn.'
        )
        return {'tag': existing, 'created': False, 'reused_official': existing.is_official, 'message': msg}

    is_off = bool(requested_official and can_manage_official_catalog(user))
    tag = ResourceTag.objects.create(
        name=clean_name,
        slug=slug,
        category=category if category in ('grade', 'topic', 'level', 'general') else 'general',
        is_official=is_off,
    )
    return {'tag': tag, 'created': True, 'reused_official': False, 'message': f'Đã tạo thẻ "#{tag.name}".'}
