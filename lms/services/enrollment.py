"""Classroom enrollment flows: join code, bulk username import, and 1-click Organization sync."""

import re

from django.db import transaction

from judge.models import Profile
from lms.models import ClassEnrollment, Classroom


def join_classroom_by_code(profile, raw_code):
    """Enroll a student profile into a Classroom using its join_code."""
    code = (raw_code or '').strip().upper()
    if not code:
        return None, 'Vui lòng nhập mã tham gia lớp.'
    classroom = Classroom.objects.filter(join_code__iexact=code, is_archived=False).first()
    if not classroom:
        return None, 'Mã tham gia lớp không tồn tại hoặc lớp đã lưu trữ.'
    if not classroom.join_code_enabled:
        return None, 'Lớp học này hiện đã tắt tính năng tham gia bằng mã.'

    existing = ClassEnrollment.objects.filter(classroom=classroom, profile=profile).first()
    if existing:
        if existing.status == 'active':
            return classroom, 'Bạn đã là thành viên của lớp học này.'
        if existing.status == 'pending':
            return classroom, 'Yêu cầu tham gia lớp của bạn đang chờ giáo viên duyệt.'
        if existing.status == 'removed':
            return None, 'Tài khoản của bạn đã bị xóa khỏi lớp học này. Vui lòng liên hệ giáo viên để được thêm lại.'
        existing.status = 'pending' if classroom.require_join_approval else 'active'
        existing.save(update_fields=['status'])
        msg = 'Đã gửi lại yêu cầu chờ duyệt.' if existing.status == 'pending' else 'Đã tham gia lại lớp học.'
        return classroom, msg

    status = 'pending' if classroom.require_join_approval else 'active'
    ClassEnrollment.objects.create(
        classroom=classroom,
        profile=profile,
        role='student',
        status=status,
    )
    msg = (
        'Đã gửi yêu cầu tham gia lớp — vui lòng chờ giáo viên duyệt.'
        if status == 'pending'
        else f'Tham gia thành công lớp {classroom.name}!'
    )
    return classroom, msg


@transaction.atomic
def sync_students_from_organization(classroom, organization=None):
    """Sync non-admin members of a judge.Organization into Classroom as active students."""
    org = organization or classroom.organization
    if not org:
        return {'added': 0, 'skipped': 0}

    admin_ids = set(org.admins.values_list('id', flat=True))
    members = Profile.objects.filter(organizations=org).exclude(id__in=admin_ids)

    added = 0
    skipped = 0
    for prof in members:
        obj, created = ClassEnrollment.objects.get_or_create(
            classroom=classroom,
            profile=prof,
            defaults={'role': 'student', 'status': 'active'},
        )
        if created:
            added += 1
        elif obj.status != 'active':
            obj.status = 'active'
            obj.save(update_fields=['status'])
            added += 1
        else:
            skipped += 1
    return {'added': added, 'skipped': skipped}


@transaction.atomic
def bulk_enroll_usernames(classroom, raw_text, role='student'):
    """Enroll multiple users by newline/comma/semicolon-separated usernames or emails."""
    tokens = [t.strip() for t in re.split(r'[\s,;]+', raw_text or '') if t.strip()]
    added = 0
    updated = 0
    not_found = []

    for token in tokens:
        profile = (
            Profile.objects.select_related('user').filter(user__username__iexact=token).first()
            or Profile.objects.select_related('user').filter(user__email__iexact=token).first()
        )
        if not profile:
            not_found.append(token)
            continue
        obj, created = ClassEnrollment.objects.get_or_create(
            classroom=classroom,
            profile=profile,
            defaults={'role': role, 'status': 'active'},
        )
        if created:
            added += 1
        else:
            changed = False
            if obj.status != 'active':
                obj.status = 'active'
                changed = True
            if role in ('teacher', 'ta') and obj.role == 'student':
                obj.role = role
                changed = True
            if changed:
                obj.save(update_fields=['status', 'role'])
                updated += 1

    return {'added': added, 'updated': updated, 'not_found': not_found}
