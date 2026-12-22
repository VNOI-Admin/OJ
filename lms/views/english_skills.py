"""APIs & secure audio streaming for English Speaking and Multi-Part Listening resources."""

from decimal import Decimal
import json
import os
import random

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from lms.models import Attempt, CourseItem, Resource
from lms.permissions import (
    can_edit_resource,
    check_course_item_entry,
    get_profile,
    is_class_staff,
    visible_resources_queryset,
)
from lms.services.english_skills import (
    grade_listening_submission,
    sanitize_listening_parts_for_student,
    stream_private_audio_response,
)
from lms.services.grading import effective_item_config, sync_attempts_to_grade_entry
from lms.services.storage import (
    AUDIO_ALLOWED_EXTS,
    MAX_AUDIO_UPLOAD_BYTES,
    safe_resolve_private_path,
    save_uploaded_private_file,
)
from lms.services.submission_preview import can_view_attempt_submission


# ==============================================================================
# 1. ENGLISH SPEAKING APIs (Server-locked Topic Draw, Audio Upload, Submit & Anti-Download Stream)
# ==============================================================================

@login_required
@require_POST
@transaction.atomic
def api_speaking_draw(request, item_id):
    """Draw a speaking prompt card and lock it server-side onto an in-progress Attempt (prevents F5 re-draw)."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        return JsonResponse({'ok': False, 'error': reason}, status=403)
    if course_item.resource.handler_code != 'english_speaking':
        return JsonResponse({'ok': False, 'error': 'Học liệu này không phải bài thi Nói.'}, status=400)

    profile = get_profile(request.user)
    version = course_item.effective_version
    prompts = ((version.payload or {}).get('prompts') or []) if version else []
    if not prompts:
        return JsonResponse({'ok': False, 'error': 'Bài thi Nói chưa có phiếu đề nào.'}, status=400)

    cfg = effective_item_config(course_item)
    max_attempts = int(cfg.get('max_attempts') or 0)

    # Reuse existing in_progress attempt so reloading page NEVER grants a different topic card!
    att = (
        Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
        .order_by('-id')
        .first()
    )
    if att is None:
        done_cnt = Attempt.objects.filter(course_item=course_item, profile=profile).exclude(status='in_progress').count()
        if max_attempts > 0 and done_cnt >= max_attempts:
            return JsonResponse({'ok': False, 'error': f'Bạn đã hết số lượt làm bài ({max_attempts} lượt).'}, status=400)

        draw_mode = cfg.get('draw_mode', 'random')
        chosen = prompts[0] if (draw_mode == 'fixed' or len(prompts) == 1) else random.choice(prompts)
        now = timezone.now()
        att = Attempt.objects.create(
            course_item=course_item,
            profile=profile,
            resource_version=version,
            attempt_number=done_cnt + 1,
            status='in_progress',
            started_at=now,
            max_score=course_item.max_score,
            attempt_snapshot={
                'drawn_prompt': chosen,
                'drawn_at': now.isoformat(),
                'prep_seconds': int(cfg.get('prep_seconds', 60)),
                'speak_seconds': int(cfg.get('speak_seconds', 120)),
                'warn_seconds': int(cfg.get('warn_seconds', 15)),
            },
            answers={},
        )

    snap = att.attempt_snapshot or {}
    ans = att.answers or {}
    return JsonResponse({
        'ok': True,
        'attempt_id': att.id,
        'drawn_prompt': snap.get('drawn_prompt'),
        'prep_seconds': int(snap.get('prep_seconds', cfg.get('prep_seconds', 60))),
        'speak_seconds': int(snap.get('speak_seconds', cfg.get('speak_seconds', 120))),
        'warn_seconds': int(snap.get('warn_seconds', cfg.get('warn_seconds', 15))),
        'outline_text': ans.get('outline_text', ''),
        'has_audio': bool(ans.get('audio_path')),
        'audio_url': reverse('lms:secure_speaking_audio', args=[att.id]) if ans.get('audio_path') else '',
    })


@login_required
@require_POST
def api_speaking_upload(request, attempt_id):
    """Upload student's recorded audio blob to private storage for playback & submission."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile'),
        pk=attempt_id,
    )
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền tải ghi âm cho lượt làm bài này.'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Bài thi này đã được nộp hoặc đã khóa.'}, status=400)

    audio_file = request.FILES.get('audio')
    if not audio_file:
        return JsonResponse({'ok': False, 'error': 'Không nhận được tệp ghi âm.'}, status=400)
    if getattr(audio_file, 'size', 0) < 64:
        return JsonResponse({'ok': False, 'error': 'Bản ghi âm bị rỗng (0 byte). Vui lòng kiểm tra lại Micro và thử lại.'}, status=400)

    raw_ctype = (getattr(audio_file, 'content_type', '') or '').lower().split(';', 1)[0].strip()
    # Ensure safe extension matching MIME (browsers sometimes send blob without extension)
    if not os.path.splitext(audio_file.name or '')[1]:
        if 'mp4' in raw_ctype or 'm4a' in raw_ctype or 'aac' in raw_ctype:
            audio_file.name = f'speaking_{attempt.id}.m4a'
        elif 'ogg' in raw_ctype:
            audio_file.name = f'speaking_{attempt.id}.ogg'
        elif 'wav' in raw_ctype:
            audio_file.name = f'speaking_{attempt.id}.wav'
        elif 'mpeg' in raw_ctype or 'mp3' in raw_ctype:
            audio_file.name = f'speaking_{attempt.id}.mp3'
        else:
            audio_file.name = f'speaking_{attempt.id}.webm'

    ext_final = os.path.splitext(audio_file.name)[1].lower()
    mime_by_ext = {
        '.webm': 'audio/webm',
        '.m4a': 'audio/mp4',
        '.mp4': 'audio/mp4',
        '.ogg': 'audio/ogg',
        '.wav': 'audio/wav',
        '.mp3': 'audio/mpeg',
        '.aac': 'audio/aac',
    }
    clean_mime = mime_by_ext.get(ext_final) or (raw_ctype if raw_ctype.startswith('audio/') else 'audio/webm')

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking', f'item_{attempt.course_item_id}', f'u_{profile.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': '; '.join(exc.messages)}, status=400)

    try:
        duration_sec = max(0, int(round(float(request.POST.get('duration_sec') or 0))))
    except (TypeError, ValueError):
        duration_sec = 0

    outline_text = (request.POST.get('outline_text') or '').strip()[:8000]
    ans = dict(attempt.answers or {})
    ans.update({
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': clean_mime,
        'duration_sec': duration_sec,
        'file_size_bytes': int(getattr(audio_file, 'size', 0) or 0),
        'outline_text': outline_text,
        'audio_dsp': {
            'gain': request.POST.get('dsp_gain') or '1.5',
            'noise_filter': request.POST.get('dsp_noise_filter') != '0',
        },
    })
    attempt.answers = ans
    attempt.save(update_fields=['answers', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'attempt_id': attempt.id,
        'duration_sec': duration_sec,
        'audio_url': reverse('lms:secure_speaking_audio', args=[attempt.id]),
    })


@login_required
@require_POST
def api_speaking_submit(request, attempt_id):
    """Finalize speaking test submission and push it to GradeEntry & Teacher Grading Queue."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile'),
        pk=attempt_id,
    )
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền nộp lượt thi này.'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': True, 'already_submitted': True, 'attempt_id': attempt.id})
    if not (attempt.answers or {}).get('audio_path'):
        return JsonResponse({'ok': False, 'error': 'Chưa có bản ghi âm nào được lưu trên máy chủ.'}, status=400)

    now = timezone.now()
    # Allow final outline update if posted on submit as well
    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
            if 'outline_text' in body:
                ans = dict(attempt.answers or {})
                ans['outline_text'] = str(body.get('outline_text') or '').strip()[:8000]
                attempt.answers = ans
        except Exception:
            pass
    elif 'outline_text' in request.POST:
        ans = dict(attempt.answers or {})
        ans['outline_text'] = (request.POST.get('outline_text') or '').strip()[:8000]
        attempt.answers = ans

    attempt.status = 'submitted'
    attempt.submitted_at = now
    attempt.is_late = bool(attempt.course_item.due_at and now > attempt.course_item.due_at)
    attempt.save(update_fields=['answers', 'status', 'submitted_at', 'is_late', 'updated_at'])
    sync_attempts_to_grade_entry(attempt.course_item, profile)

    return JsonResponse({
        'ok': True,
        'attempt_id': attempt.id,
        'message': 'Đã nộp bài thi Nói thành công! Giáo viên sẽ nghe và chấm điểm cho bạn.',
    })


@login_required
@require_GET
def secure_speaking_audio(request, attempt_id):
    """Stream student's Speaking audio recording inline (strictly anti-download headers & RBAC)."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'profile'),
        pk=attempt_id,
    )
    allowed, _role = can_view_attempt_submission(request.user, attempt)
    if not allowed:
        raise PermissionDenied('Bạn không có quyền nghe bản ghi âm này.')

    rel_path = ((attempt.answers or {}).get('audio_path') or '').strip()
    if not rel_path:
        raise Http404('Chưa có tệp ghi âm.')
    try:
        abs_path = safe_resolve_private_path(rel_path)
    except ValidationError:
        raise Http404('Đường dẫn tệp không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp ghi âm.')

    return stream_private_audio_response(
        request,
        abs_path,
        mime_override=(attempt.answers or {}).get('audio_mime') or '',
    )


# ==============================================================================
# 2. ENGLISH MULTI-PART LISTENING APIs (Start, Play-Limit Enforcement, Submit & Audio Stream)
# ==============================================================================

@login_required
@require_POST
@transaction.atomic
def api_listening_start(request, item_id):
    """Create or resume an in-progress Listening Attempt with snapshot (answers strictly hidden)."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        return JsonResponse({'ok': False, 'error': reason}, status=403)
    if course_item.resource.handler_code != 'english_listening':
        return JsonResponse({'ok': False, 'error': 'Học liệu này không phải bài thi Nghe.'}, status=400)

    profile = get_profile(request.user)
    version = course_item.effective_version
    parts = ((version.payload or {}).get('parts') or []) if version else []
    if not parts:
        return JsonResponse({'ok': False, 'error': 'Đề nghe chưa có Part nào.'}, status=400)

    cfg = effective_item_config(course_item)
    max_attempts = int(cfg.get('max_attempts') or 0)

    att = (
        Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
        .order_by('-id')
        .first()
    )
    if att is None:
        done_cnt = Attempt.objects.filter(course_item=course_item, profile=profile).exclude(status='in_progress').count()
        if max_attempts > 0 and done_cnt >= max_attempts:
            return JsonResponse({'ok': False, 'error': f'Bạn đã hết số lượt làm bài ({max_attempts} lượt).'}, status=400)
        now = timezone.now()
        att = Attempt.objects.create(
            course_item=course_item,
            profile=profile,
            resource_version=version,
            attempt_number=done_cnt + 1,
            status='in_progress',
            started_at=now,
            max_score=course_item.max_score,
            attempt_snapshot={'parts': parts},
            answers={'play_counts': {}, 'responses': {}},
        )

    snap_parts = (att.attempt_snapshot or {}).get('parts') or parts
    safe_parts = sanitize_listening_parts_for_student(
        snap_parts,
        audio_url_builder=lambda pid: reverse('lms:secure_listening_audio', args=[course_item.id, pid]),
    )
    return JsonResponse({
        'ok': True,
        'attempt_id': att.id,
        'parts': safe_parts,
        'play_counts': (att.answers or {}).get('play_counts', {}),
        'responses': (att.answers or {}).get('responses', {}),
    })


@login_required
@require_POST
def api_listening_play_tick(request, attempt_id):
    """Server-side authoritative enforcement of `max_plays` per Listening Part."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'profile'),
        pk=attempt_id,
    )
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền.'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Bài làm đã kết thúc.'}, status=400)

    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        body = {}
    part_id = str(body.get('part_id') or '').strip()
    parts = (attempt.attempt_snapshot or {}).get('parts') or []
    part = next((p for p in parts if p.get('id') == part_id), None)
    if not part:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy Part.'}, status=404)

    max_plays = int(part.get('max_plays') or 0)
    ans = dict(attempt.answers or {})
    counts = dict(ans.get('play_counts') or {})
    used = int(counts.get(part_id) or 0)

    if max_plays > 0 and used >= max_plays:
        return JsonResponse({
            'ok': False,
            'allowed': False,
            'used': used,
            'max_plays': max_plays,
            'remaining': 0,
            'error': f'Bạn đã nghe hết {max_plays}/{max_plays} lượt cho phép của {part["title"]}.',
        }, status=400)

    used += 1
    counts[part_id] = used
    ans['play_counts'] = counts
    attempt.answers = ans
    attempt.save(update_fields=['answers', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'allowed': True,
        'used': used,
        'max_plays': max_plays,
        'remaining': max(0, max_plays - used) if max_plays > 0 else -1,
    })


@login_required
@require_POST
def api_listening_submit(request, attempt_id):
    """Auto-grade Listening responses, sync GradeEntry, and return breakdown (+ transcript if enabled)."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile'),
        pk=attempt_id,
    )
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền nộp bài này.'}, status=403)

    cfg = effective_item_config(attempt.course_item)
    parts = (attempt.attempt_snapshot or {}).get('parts') or []

    if attempt.status == 'in_progress':
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            body = {}
        responses = body.get('responses') if isinstance(body.get('responses'), dict) else {}
        graded = grade_listening_submission(parts, responses, target_max_score=attempt.course_item.max_score)

        now = timezone.now()
        ans = dict(attempt.answers or {})
        ans['responses'] = responses
        attempt.answers = ans
        attempt.score = graded['score']
        attempt.max_score = graded['max_score']
        attempt.status = 'graded'
        attempt.submitted_at = now
        attempt.is_late = bool(attempt.course_item.due_at and now > attempt.course_item.due_at)
        attempt.result_detail = {
            'total_questions': graded['total_questions'],
            'correct_count': graded['correct_count'],
            'accuracy_pct': graded['accuracy_pct'],
            'items': graded['items'],
        }
        attempt.save()
        sync_attempts_to_grade_entry(attempt.course_item, profile)

    detail = attempt.result_detail or {}
    show_answers = bool(cfg.get('show_answers_after', True))
    show_transcript = bool(cfg.get('show_transcript_after', True))

    return JsonResponse({
        'ok': True,
        'attempt_id': attempt.id,
        'score': str(attempt.score),
        'max_score': str(attempt.max_score),
        'total_questions': detail.get('total_questions', 0),
        'correct_count': detail.get('correct_count', 0),
        'accuracy_pct': detail.get('accuracy_pct', 0),
        'items': detail.get('items', []) if show_answers else [],
        'transcripts': (
            [{'part_id': p['id'], 'title': p['title'], 'transcript': p.get('transcript', '')} for p in parts if p.get('transcript')]
            if show_transcript else []
        ),
    })


def _serve_part_audio(request, parts, part_id):
    part = next((p for p in (parts or []) if p.get('id') == part_id), None)
    if not part or not part.get('audio_path'):
        raise Http404('Part này chưa có tệp âm thanh.')
    try:
        abs_path = safe_resolve_private_path(part['audio_path'])
    except ValidationError:
        raise Http404('Đường dẫn tệp không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Không tìm thấy tệp âm thanh trên đĩa.')
    return stream_private_audio_response(request, abs_path)


@login_required
@require_GET
def secure_listening_audio(request, item_id, part_id):
    """Stream Listening Part audio track inline after strict CourseItem RBAC check."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)
    version = course_item.effective_version
    parts = ((version.payload or {}).get('parts') or []) if version else []
    return _serve_part_audio(request, parts, part_id)


@login_required
@require_GET
def preview_listening_audio(request, resource_id, part_id):
    """Teacher-only Student Preview audio stream for Listening resources in Library."""
    resource = get_object_or_404(visible_resources_queryset(request.user), pk=resource_id)
    if not (can_edit_resource(request.user, resource) or request.user.is_superuser):
        # Allow any teacher who has read visibility to the library resource
        from lms.permissions import is_lms_teacher
        if not is_lms_teacher(request.user):
            raise PermissionDenied('Chỉ giáo viên mới được nghe thử trong chế độ xem trước.')
    version = resource.current_version
    parts = ((version.payload or {}).get('parts') or []) if version else []
    return _serve_part_audio(request, parts, part_id)
