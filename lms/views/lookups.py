"""Reusable JSON Lookup APIs powering searchable selects & cascading dropdowns across LMS."""

import unicodedata

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from judge.models import Contest, Problem, Profile
from lms.models import Classroom, Quiz, Subject
from lms.permissions import (
    is_class_staff,
    is_lms_teacher,
    visible_questions_queryset,
    visible_topics_queryset,
)


def _fold_vi(text):
    """Strip Vietnamese diacritics and normalize đ/Đ for accent-insensitive search."""
    if not text:
        return ''
    s = str(text).replace('đ', 'd').replace('Đ', 'D')
    nfd = unicodedata.normalize('NFD', s)
    return ''.join(ch for ch in nfd if unicodedata.category(ch) != 'Mn').lower().strip()


@login_required
@require_GET
def lookup_topics(request):
    """Search/cascade Topics grouped into Official School/Dept & Personal Teacher catalogs."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    q_raw = (request.GET.get('q') or '').strip()
    q_fold = _fold_vi(q_raw)
    subject_id = (request.GET.get('subject') or request.GET.get('subject_id') or '').strip()
    grade_raw = (request.GET.get('grade_level') or request.GET.get('grade') or '').strip()

    qs = visible_topics_queryset(request.user).order_by('subject__order', 'grade_level', 'order', 'name')
    if subject_id.isdigit():
        qs = qs.filter(subject_id=int(subject_id))
    if grade_raw.isdigit() and int(grade_raw) > 0:
        qs = qs.filter(Q(grade_level=int(grade_raw)) | Q(grade_level=0))

    official_opts = []
    personal_opts = []
    for t in qs[:200]:
        label = str(t)
        if q_fold and q_fold not in _fold_vi(f'{t.code} {label}'):
            continue
        opt = {'id': str(t.id), 'text': label, 'code': t.code}
        if t.scope == 'personal':
            personal_opts.append(opt)
        else:
            official_opts.append(opt)

    groups = []
    if official_opts:
        groups.append({'label': 'Chuẩn Trường / Tổ chuyên môn', 'options': official_opts[:60]})
    if personal_opts:
        groups.append({'label': 'Chủ đề cá nhân của tôi', 'options': personal_opts[:60]})
    return JsonResponse({'ok': True, 'groups': groups})


@login_required
@require_GET
def lookup_problems(request):
    """Remote searchable lookup for judge.Problem (code + name) authorized for teacher."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    from lms.services.judge_alias import filter_linkable_problems_queryset

    q = (request.GET.get('q') or '').strip()
    qs = filter_linkable_problems_queryset(request.user)
    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
    options = [
        {
            'id': p.code,
            'text': f'{p.code} — {p.name} ({p.points}đ)' + (' [Ẩn — dùng qua LMS Alias]' if not p.is_public else ''),
        }
        for p in qs.order_by('-id')[:40]
    ]
    return JsonResponse({'ok': True, 'options': options})


@login_required
@require_GET
def lookup_contests(request):
    """Remote searchable lookup for judge.Contest (key + name) authorized for teacher."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    from lms.services.judge_alias import filter_linkable_contests_queryset

    q = (request.GET.get('q') or '').strip()
    qs = filter_linkable_contests_queryset(request.user)
    if q:
        qs = qs.filter(Q(key__icontains=q) | Q(name__icontains=q))
    options = [
        {
            'id': c.key,
            'text': f'{c.key} — {c.name}' + (' [Private — dùng qua LMS Alias]' if c.is_private else ''),
        }
        for c in qs.order_by('-start_time')[:40]
    ]
    return JsonResponse({'ok': True, 'options': options})


@login_required
@require_GET
def lookup_users(request):
    """Remote searchable lookup for judge.Profile (username, full name, email)."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    q = (request.GET.get('q') or '').strip()
    classroom_code = (request.GET.get('classroom_code') or '').strip()
    role_filter = (request.GET.get('role') or '').strip().lower()
    qs = Profile.objects.select_related('user').all()
    if classroom_code:
        cls = Classroom.objects.filter(code=classroom_code).first()
        if not cls or not is_class_staff(request.user, cls):
            return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)
        qs = qs.filter(lms_enrollments__classroom=cls, lms_enrollments__role='student', lms_enrollments__status='active')
    if q:
        qs = qs.filter(
            Q(user__username__icontains=q)
            | Q(user__first_name__icontains=q)
            | Q(user__last_name__icontains=q)
            | Q(user__email__icontains=q)
        )
    options = []
    scan_limit = 200 if role_filter == 'teacher' else 40
    for p in qs.order_by('user__username')[:scan_limit]:
        if role_filter == 'teacher' and not is_lms_teacher(p.user):
            continue
        full = p.user.get_full_name()
        label = f'{p.user.username} — {full}' if full else p.user.username
        options.append({'id': p.user.username, 'profile_id': str(p.id), 'text': label})
        if len(options) >= 40:
            break
    return JsonResponse({'ok': True, 'options': options})


@login_required
@require_GET
def lookup_questions(request):
    """Live searchable question list for Quiz Builder manual picking."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    q_raw = (request.GET.get('q') or '').strip()
    q_fold = _fold_vi(q_raw)
    exclude_quiz_id = (request.GET.get('exclude_quiz_id') or '').strip()
    topic_id = (request.GET.get('topic_id') or '').strip()
    level = (request.GET.get('level') or '').strip()
    qtype = (request.GET.get('type') or '').strip()

    qs = visible_questions_queryset(request.user).filter(is_archived=False).select_related('topic')
    if exclude_quiz_id.isdigit():
        qz = Quiz.objects.filter(pk=int(exclude_quiz_id)).first()
        if qz:
            qs = qs.exclude(id__in=qz.quiz_questions.values_list('question_id', flat=True))
    if topic_id.isdigit():
        qs = qs.filter(topic_id=int(topic_id))
    if level:
        qs = qs.filter(cognitive_level=level)
    if qtype:
        qs = qs.filter(question_type=qtype)

    results = []
    for item in qs.order_by('-id')[:120]:
        if q_fold and q_fold not in _fold_vi(f'{item.stem} {item.topic.name if item.topic else ""}'):
            continue
        results.append({
            'id': item.id,
            'type': item.question_type,
            'level': item.cognitive_level,
            'points': str(item.default_points),
            'topic': item.topic.name if item.topic else '',
            'stem': item.stem[:130],
        })
        if len(results) >= 40:
            break
    return JsonResponse({'ok': True, 'questions': results})
