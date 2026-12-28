"""APIs & secure audio streaming for English Speaking and Multi-Part Listening resources."""

from decimal import Decimal
import json
import os
import random

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from lms.models import Attempt, CourseItem, PeerReviewConfig, Resource, Rubric, RubricCriterion
from lms.permissions import (
    apply_no_store_headers,
    can_access_course_item,
    can_edit_resource,
    check_course_item_entry,
    get_profile,
    is_class_staff,
    is_lms_teacher,
    visible_resources_queryset,
)
from lms.resources.handlers.english_speaking import resolve_speaking_mode, visible_rubrics_for_user
from lms.services.english_skills import (
    enrich_speaking_prompt_html,
    grade_listening_submission,
    sanitize_listening_parts_for_student,
    sign_listening_lease,
    stream_private_audio_response,
    verify_listening_lease,
)
from lms.services.markdown_render import render_lms_markdown
from lms.services.rubric_matrix import build_default_levels_for_criterion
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
    from lms.services.group_tasks import check_student_can_submit_group_task
    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        return JsonResponse({'ok': False, 'error': grp_block}, status=403)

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
        if task_grp:
            done_cnt = Attempt.objects.filter(course_item=course_item, task_group=task_grp).exclude(status='in_progress').count()
        else:
            done_cnt = Attempt.objects.filter(course_item=course_item, profile=profile).exclude(status='in_progress').count()
        if max_attempts > 0 and done_cnt >= max_attempts:
            return JsonResponse({'ok': False, 'error': f'Đã hết số lượt làm bài ({max_attempts} lượt).'}, status=400)

        speaking_mode = resolve_speaking_mode(cfg)
        selected_code = ''
        if request.content_type and 'application/json' in request.content_type:
            try:
                body = json.loads(request.body.decode('utf-8') or '{}')
                selected_code = str(body.get('code') or body.get('prompt_id') or '').strip()
            except Exception:
                selected_code = ''
        else:
            selected_code = str(request.POST.get('code') or request.POST.get('prompt_id') or '').strip()

        chosen = None
        if speaking_mode == 'choose_code':
            if not selected_code:
                return JsonResponse({'ok': False, 'error': 'Vui lòng chọn 1 Mã đề trước khi xác nhận.'}, status=400)
            for idx, p in enumerate(prompts, start=1):
                pcode = (p.get('code') or f'DE{idx:02d}').upper()
                pid = str(p.get('id') or f'p{idx}')
                if selected_code.upper() == pcode or selected_code == pid:
                    chosen = dict(p)
                    chosen.setdefault('code', pcode)
                    break
            if chosen is None:
                return JsonResponse({'ok': False, 'error': f'Không tìm thấy mã đề "{selected_code}".'}, status=404)
        elif speaking_mode == 'fixed' or len(prompts) == 1:
            chosen = dict(prompts[0])
            chosen.setdefault('code', chosen.get('code') or 'DE01')
        else:
            chosen_idx = random.randrange(len(prompts))
            chosen = dict(prompts[chosen_idx])
            chosen.setdefault('code', chosen.get('code') or f'DE{chosen_idx + 1:02d}')

        now = timezone.now()
        att = Attempt.objects.create(
            course_item=course_item,
            profile=profile,
            task_group=task_grp,
            resource_version=version,
            attempt_number=done_cnt + 1,
            status='in_progress',
            started_at=now,
            max_score=course_item.max_score,
            attempt_snapshot={
                'drawn_prompt': chosen,
                'drawn_at': now.isoformat(),
                'speaking_mode': speaking_mode,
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
        'drawn_prompt': enrich_speaking_prompt_html(snap.get('drawn_prompt')),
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

    if attempt.task_group_id:
        done_msg = f'Đã nộp bài thi Nói đại diện cho {attempt.task_group.name}! Giáo viên sẽ nghe, hậu kiểm & gán điểm cho nhóm.'
    else:
        done_msg = 'Đã nộp bài thi Nói thành công! Giáo viên sẽ nghe và chấm điểm cho bạn.'
    return JsonResponse({
        'ok': True,
        'attempt_id': attempt.id,
        'message': done_msg,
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


@login_required
@require_POST
@transaction.atomic
def api_speaking_external_submit(request, item_id):
    """Submit an externally recorded audio file directly (for `external_upload` speaking mode)."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)
    if course_item.resource.handler_code != 'english_speaking':
        raise PermissionDenied('Học liệu này không phải bài thi Nói.')

    cfg = effective_item_config(course_item)
    if resolve_speaking_mode(cfg) != 'external_upload':
        messages.error(request, 'Bài thi Nói này yêu cầu ghi âm trực tiếp trên hệ thống.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    profile = get_profile(request.user)
    from lms.services.group_tasks import check_student_can_submit_group_task, parse_member_checkin_from_post
    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        messages.error(request, grp_block)
        return redirect('lms:course_item_play', item_id=course_item.id)

    max_attempts = int(cfg.get('max_attempts') or 0)
    if task_grp:
        done_cnt = Attempt.objects.filter(course_item=course_item, task_group=task_grp).exclude(status='in_progress').count()
    else:
        done_cnt = Attempt.objects.filter(course_item=course_item, profile=profile).exclude(status='in_progress').count()
    if max_attempts > 0 and done_cnt >= max_attempts:
        messages.error(request, f'Đã hết số lượt nộp bài ({max_attempts} lượt).')
        return redirect('lms:course_item_play', item_id=course_item.id)

    audio_file = request.FILES.get('audio_file')
    if not audio_file or getattr(audio_file, 'size', 0) < 64:
        messages.error(request, 'Vui lòng chọn tệp ghi âm hợp lệ (.mp3, .m4a, .wav, .ogg, .webm).')
        return redirect('lms:course_item_play', item_id=course_item.id)

    try:
        rel_path, orig_name = save_uploaded_private_file(
            audio_file,
            subdir=os.path.join('speaking', f'item_{course_item.id}', f'u_{profile.id}'),
            allowed_exts=AUDIO_ALLOWED_EXTS,
            max_bytes=MAX_AUDIO_UPLOAD_BYTES,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('lms:course_item_play', item_id=course_item.id)

    version = course_item.effective_version
    prompts = ((version.payload or {}).get('prompts') or []) if version else []
    sel_code = (request.POST.get('prompt_code') or '').strip().upper()
    chosen = prompts[0] if prompts else {'code': 'DE01', 'title': course_item.display_title, 'body': ''}
    for idx, p in enumerate(prompts, start=1):
        pcode = (p.get('code') or f'DE{idx:02d}').upper()
        if sel_code and (sel_code == pcode or sel_code == str(p.get('id') or '').upper()):
            chosen = dict(p)
            chosen.setdefault('code', pcode)
            break

    ext = os.path.splitext(orig_name)[1].lower()
    mime_by_ext = {'.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.webm': 'audio/webm', '.aac': 'audio/aac'}
    outline_text = (request.POST.get('outline_text') or '').strip()[:8000]
    now = timezone.now()

    ans_payload = {
        'audio_path': rel_path,
        'original_filename': orig_name,
        'audio_mime': mime_by_ext.get(ext, 'audio/mpeg'),
        'duration_sec': 0,
        'outline_text': outline_text,
        'upload_source': 'external_file',
    }
    if task_grp:
        ans_payload['group_checkin'] = parse_member_checkin_from_post(request.POST, task_grp)

    Attempt.objects.create(
        course_item=course_item,
        profile=profile,
        task_group=task_grp,
        resource_version=version,
        attempt_number=done_cnt + 1,
        status='submitted',
        started_at=now,
        submitted_at=now,
        max_score=course_item.max_score,
        is_late=bool(course_item.due_at and now > course_item.due_at),
        attempt_snapshot={
            'drawn_prompt': chosen,
            'speaking_mode': 'external_upload',
        },
        answers=ans_payload,
    )
    sync_attempts_to_grade_entry(course_item, profile)
    if task_grp:
        messages.success(request, f'Đã nộp tệp ghi âm "{orig_name}" đại diện cho {task_grp.name}! Đang chờ giáo viên hậu kiểm & duyệt điểm nhóm.')
    else:
        messages.success(request, f'Đã nộp tệp ghi âm "{orig_name}" thành công! Giáo viên sẽ nghe và chấm điểm cho bạn.')
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
@require_POST
def api_speaking_quick_rubric(request):
    """One-click create a standard 4x4 CT 2018 / CEFR English Speaking 2D Rubric for teachers."""
    if not is_lms_teacher(request.user):
        return JsonResponse({'ok': False, 'error': 'Chỉ giáo viên mới được tạo Rubric.'}, status=403)
    profile = get_profile(request.user)
    title = 'Rubric Chấm Nói Tiếng Anh (CT 2018 — 4 tiêu chí)'
    existing = Rubric.objects.filter(owner=profile, title=title).first()
    if existing:
        return JsonResponse({'ok': True, 'id': existing.id, 'title': existing.title, 'created': False})

    rubric = Rubric.objects.create(
        title=title,
        description='Ma trận 2 chiều chuẩn chấm Speaking Tiếng Anh (4 tiêu chí × 4 mức quy đổi điểm, tổng 10 điểm).',
        owner=profile,
        share_scope='department',
    )
    specs = [
        ('Pronunciation & Intonation (Phát âm & Ngữ điệu)', Decimal('2.50'), [
            ('L4', 'Xuất sắc', 100, 'Phát âm chuẩn xác, rõ âm cuối, trọng âm và ngữ điệu tự nhiên dễ nghe.'),
            ('L3', 'Khá', 75, 'Phát âm khá rõ, còn vài lỗi nhẹ ở từ khó nhưng không ảnh hưởng hiểu nghĩa.'),
            ('L2', 'Đạt', 50, 'Còn mắc nhiều lỗi phát âm âm cuối/trọng âm, người nghe đôi lúc phải đoán.'),
            ('L1', 'Chưa đạt', 25, 'Phát âm sai nhiều, rất khó hiểu nội dung trình bày.'),
        ]),
        ('Fluency & Coherence (Độ lưu loát & Mạch lạc)', Decimal('2.50'), [
            ('L4', 'Xuất sắc', 100, 'Nói trôi chảy, liên kết ý mượt mà bằng từ nối, trình bày đủ ý theo dàn ý.'),
            ('L3', 'Khá', 75, 'Nói tương đối lưu loát, có ngập ngừng nhẹ khi tìm ý nhưng vẫn mạch lạc.'),
            ('L2', 'Đạt', 50, 'Ngập ngừng nhiều, lặp từ, liên kết giữa các ý còn rời rạc.'),
            ('L1', 'Chưa đạt', 25, 'Ngắt quãng liên tục, không triển khai được câu hoàn chỉnh.'),
        ]),
        ('Vocabulary & Expression (Từ vựng & Diễn đạt)', Decimal('2.50'), [
            ('L4', 'Xuất sắc', 100, 'Từ vựng phong phú, đúng chủ đề, dùng tốt cụm từ/collocations tự nhiên.'),
            ('L3', 'Khá', 75, 'Đủ từ vựng diễn đạt rõ ý chủ đề, đôi chỗ diễn đạt còn đơn giản.'),
            ('L2', 'Đạt', 50, 'Từ vựng cơ bản, lặp từ nhiều, còn dùng sai ngữ cảnh một số từ.'),
            ('L1', 'Chưa đạt', 25, 'Vốn từ quá hạn chế, không đủ từ để trả lời yêu cầu đề.'),
        ]),
        ('Grammar & Task Fulfillment (Ngữ pháp & Hoàn thành yêu cầu)', Decimal('2.50'), [
            ('L4', 'Xuất sắc', 100, 'Sử dụng đa dạng cấu trúc câu, chính xác ngữ pháp, trả lời trọn vẹn mọi ý đề.'),
            ('L3', 'Khá', 75, 'Cấu trúc câu tương đối đúng, còn ít lỗi thì/mạo từ, hoàn thành các ý chính.'),
            ('L2', 'Đạt', 50, 'Chủ yếu dùng câu đơn, còn nhiều lỗi ngữ pháp cơ bản, thiếu một số ý đề.'),
            ('L1', 'Chưa đạt', 25, 'Sai ngữ pháp nghiêm trọng, lạc đề hoặc không hoàn thành yêu cầu.'),
        ]),
    ]
    for order, (ctitle, mp, lv_defs) in enumerate(specs):
        lvs = [
            {
                'key': k,
                'label': lbl,
                'pct': pct,
                'points': str((mp * Decimal(pct) / Decimal('100')).quantize(Decimal('0.01'))),
                'desc': desc,
            }
            for k, lbl, pct, desc in lv_defs
        ]
        RubricCriterion.objects.create(
            rubric=rubric,
            title=ctitle,
            description=lv_defs[0][3],
            max_points=mp,
            levels=lvs,
            order=order,
        )
    return JsonResponse({'ok': True, 'id': rubric.id, 'title': rubric.title, 'created': True})


@login_required
@require_POST
def speaking_set_item_rubric(request, item_id):
    """Attach or switch a Speaking Rubric directly on a CourseItem without leaving the Speaking page."""
    from lms.resources.handlers.english_speaking import resolve_speaking_rubric
    from lms.services.rubric_integrity import (
        get_course_item_rubric_impact,
        is_rubric_reset_double_confirmed,
        reset_course_items_for_rubric_change,
    )

    course_item = get_object_or_404(CourseItem.objects.select_related('module__course__classroom', 'resource'), pk=item_id)
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên lớp mới được gắn Rubric chấm điểm.')
    rubric_id = (request.POST.get('rubric_id') or '').strip()
    cfg, _ = PeerReviewConfig.objects.get_or_create(course_item=course_item)
    old_effective = resolve_speaking_rubric(course_item=course_item, resource=course_item.resource)
    old_rid = old_effective.id if old_effective else None

    chosen = None
    if rubric_id and rubric_id.isdigit():
        chosen = visible_rubrics_for_user(request.user).filter(pk=int(rubric_id)).first()
        if not chosen:
            raise PermissionDenied('Bạn không có quyền dùng Rubric này.')
    new_rid = chosen.id if chosen else None

    impact = get_course_item_rubric_impact(course_item)
    rubric_changed = (new_rid != old_rid)
    if rubric_changed and impact['has_graded_data']:
        if not is_rubric_reset_double_confirmed(request):
            messages.error(
                request,
                f'Bài thi Nói này đã có {impact["total_affected_attempts"]} bài đã chấm / đã chấm AI. '
                'Vui lòng đọc cảnh báo và hoàn tất đầy đủ 2 bước xác nhận trước khi đổi Rubric.',
            )
            return redirect('lms:course_item_play', item_id=course_item.id)

    cfg.rubric = chosen
    cfg.save(update_fields=['rubric'])

    if rubric_changed and impact['has_graded_data']:
        res_stat = reset_course_items_for_rubric_change(
            [course_item],
            actor_user=request.user,
            reason=f'Đổi Rubric bài thi Nói sang "{chosen.title if chosen else "Không Rubric"}"',
        )
        messages.warning(
            request,
            f'Đã đổi Rubric sang "{chosen.title if chosen else "Không Rubric"}" và reset '
            f'{res_stat["reset_attempts"]} bài làm ({res_stat["reset_ai"]} kết quả AI nhận dạng lần 1, '
            f'{res_stat["reset_grades"]} mục Sổ điểm). Vui lòng chạy lại nhận dạng AI lần 1 và chấm mới.',
        )
    elif chosen:
        messages.success(request, f'Đã gắn Rubric "{chosen.title}" để chấm bài Nói (hiển thị ngay trong Chấm 2 khung).')
    else:
        messages.info(request, 'Đã gỡ Rubric riêng khỏi bài Nói này.')
    return redirect('lms:course_item_play', item_id=course_item.id)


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
    from lms.services.group_tasks import check_student_can_submit_group_task
    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        return JsonResponse({'ok': False, 'error': grp_block}, status=403)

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
        if task_grp:
            done_cnt = Attempt.objects.filter(course_item=course_item, task_group=task_grp).exclude(status='in_progress').count()
        else:
            done_cnt = Attempt.objects.filter(course_item=course_item, profile=profile).exclude(status='in_progress').count()
        if max_attempts > 0 and done_cnt >= max_attempts:
            return JsonResponse({'ok': False, 'error': f'Đã hết số lượt làm bài ({max_attempts} lượt).'}, status=400)
        now = timezone.now()
        att = Attempt.objects.create(
            course_item=course_item,
            profile=profile,
            task_group=task_grp,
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
@transaction.atomic
def api_listening_play_tick(request, attempt_id):
    """Server-side authoritative enforcement of `max_plays` per Listening Part with signed playback lease."""
    try:
        attempt = (
            Attempt.objects.select_for_update()
            .select_related('course_item__module__course__classroom', 'profile')
            .get(pk=attempt_id)
        )
    except Attempt.DoesNotExist:
        raise Http404('Phiên làm bài không tồn tại.')
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền.'}, status=403)
    if not can_access_course_item(request.user, attempt.course_item):
        return JsonResponse({'ok': False, 'error': 'Bạn không còn quyền truy cập bài nghe này.'}, status=403)
    if attempt.status != 'in_progress':
        return JsonResponse({'ok': False, 'error': 'Bài làm đã kết thúc hoặc bị khóa.'}, status=400)
    if attempt.is_expired_server_side(grace_seconds=5):
        return JsonResponse({'ok': False, 'error': 'Đã hết giờ làm bài nghe.'}, status=400)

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

    lease = sign_listening_lease(scope='attempt', record_id=attempt.id, part_id=part_id, play_no=used)
    audio_url = f"{reverse('lms:secure_listening_audio', args=[attempt.course_item_id, part_id])}?lease={lease}"
    return JsonResponse({
        'ok': True,
        'allowed': True,
        'used': used,
        'max_plays': max_plays,
        'remaining': max(0, max_plays - used) if max_plays > 0 else -1,
        'lease': lease,
        'audio_url': audio_url,
    })


@login_required
@require_POST
@transaction.atomic
def api_listening_submit(request, attempt_id):
    """Auto-grade Listening responses, sync GradeEntry, and return breakdown (+ transcript if enabled)."""
    try:
        attempt = (
            Attempt.objects.select_for_update()
            .select_related('course_item__module__course__classroom', 'course_item__resource', 'profile')
            .get(pk=attempt_id)
        )
    except Attempt.DoesNotExist:
        raise Http404('Phiên làm bài không tồn tại.')
    profile = get_profile(request.user)
    if not profile or attempt.profile_id != profile.id:
        return JsonResponse({'ok': False, 'error': 'Không có quyền nộp bài này.'}, status=403)
    if not can_access_course_item(request.user, attempt.course_item):
        return JsonResponse({'ok': False, 'error': 'Bạn không còn quyền truy cập bài nghe này.'}, status=403)
    if attempt.status == 'locked':
        return JsonResponse({'ok': False, 'error': 'Bài làm đã bị khóa do vi phạm quy chế.'}, status=403)

    cfg = effective_item_config(attempt.course_item)
    parts = (attempt.attempt_snapshot or {}).get('parts') or []

    if attempt.status == 'in_progress':
        try:
            body = json.loads(request.body.decode('utf-8') or '{}')
        except Exception:
            body = {}
        req_tok = str(body.get('attemptToken') or body.get('attempt_token') or '').strip()
        if req_tok and req_tok != attempt.attempt_token:
            return JsonResponse({'ok': False, 'error': 'Mã phiên làm bài không hợp lệ.'}, status=403)

        is_expired = attempt.is_expired_server_side(grace_seconds=20)
        if is_expired:
            responses = (attempt.answers or {}).get('responses') or {}
            if not isinstance(responses, dict):
                responses = {}
        else:
            responses = body.get('responses') if isinstance(body.get('responses'), dict) else {}
        graded = grade_listening_submission(parts, responses, target_max_score=attempt.course_item.max_score)

        now = timezone.now()
        ans = dict(attempt.answers or {})
        ans['responses'] = responses
        attempt.answers = ans
        attempt.score = graded['score']
        attempt.max_score = graded['max_score']
        attempt.status = 'expired' if is_expired else 'graded'
        attempt.submitted_at = attempt.expires_at if (is_expired and attempt.expires_at) else now
        attempt.is_late = bool(attempt.course_item.due_at and now > attempt.course_item.due_at)
        attempt.result_detail = {
            'total_questions': graded['total_questions'],
            'correct_count': graded['correct_count'],
            'accuracy_pct': graded['accuracy_pct'],
            'items': graded['items'],
            'auto_expired': is_expired,
        }
        attempt.save()
        sync_attempts_to_grade_entry(attempt.course_item, profile)

    detail = attempt.result_detail or {}
    published = attempt.course_item.scores_published
    if not published:
        return JsonResponse({
            'ok': True,
            'scores_published': False,
            'attempt_id': attempt.id,
            'score': None,
            'max_score': str(attempt.max_score),
            'total_questions': detail.get('total_questions', 0),
            'correct_count': None,
            'accuracy_pct': None,
            'items': [],
            'transcripts': [],
            'message': 'Đã nộp bài nghe thành công! Điểm và đáp án sẽ hiển thị khi giáo viên công bố.',
        })

    show_answers = bool(cfg.get('show_answers_after', True))
    show_transcript = bool(cfg.get('show_transcript_after', True))

    return JsonResponse({
        'ok': True,
        'scores_published': True,
        'attempt_id': attempt.id,
        'score': str(attempt.score),
        'max_score': str(attempt.max_score),
        'total_questions': detail.get('total_questions', 0),
        'correct_count': detail.get('correct_count', 0),
        'accuracy_pct': detail.get('accuracy_pct', 0),
        'items': detail.get('items', []) if show_answers else [],
        'transcripts': (
            [
                {
                    'part_id': p['id'],
                    'title': p['title'],
                    'transcript': p.get('transcript', ''),
                    'transcript_html': str(render_lms_markdown(p.get('transcript', ''), inline=False)),
                }
                for p in parts if p.get('transcript')
            ]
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
    """Stream Listening Part audio track inline after strict CourseItem RBAC & active-attempt check."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource', 'pinned_version'),
        pk=item_id,
    )
    allowed, reason, is_staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)
    if not is_staff:
        profile = get_profile(request.user)
        active_att = (
            Attempt.objects.filter(course_item=course_item, profile=profile, status='in_progress')
            .order_by('-id')
            .first()
            if profile else None
        )
        if not active_att or active_att.is_expired_server_side(grace_seconds=5):
            raise PermissionDenied('Phiên làm bài Nghe đã kết thúc hoặc chưa bắt đầu — không thể phát tệp âm thanh đề thi.')
    version = course_item.effective_version
    parts = ((version.payload or {}).get('parts') or []) if version else []
    if not is_staff:
        part_obj = next((p for p in parts if p.get('id') == part_id), None)
        if not part_obj:
            raise Http404('Không tìm thấy Part.')
        if int(part_obj.get('max_plays') or 0) > 0:
            lease = (request.GET.get('lease') or '').strip()
            if not verify_listening_lease(lease, scope='attempt', record_id=active_att.id, part_id=part_id):
                raise PermissionDenied('Phiên phát âm thanh không hợp lệ hoặc đã hết lượt nghe cho phép.')
    return apply_no_store_headers(_serve_part_audio(request, parts, part_id))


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


def _serialize_rubric_for_ai(rubric_matrix):
    """Convert build_rubric_matrix() output into compact JSON-safe criteria list for Gemini Rubric suggestions."""
    if not rubric_matrix or not rubric_matrix.get('rows'):
        return []
    out = []
    for row in rubric_matrix['rows']:
        c = row['criterion']
        out.append({
            'criterion_id': c.id,
            'title': c.title,
            'max_points': str(c.max_points),
            'levels': [
                {
                    'key': lv.get('key', ''),
                    'label': lv.get('label', ''),
                    'pct': lv.get('pct', 0),
                    'points': str(lv.get('points', '0')),
                    'desc': lv.get('desc', ''),
                }
                for lv in (row.get('levels') or [])
            ],
        })
    return out


@login_required
@require_POST
def api_speaking_attempt_ai_evaluate(request, attempt_id):
    """AI Speaking Examiner endpoint for Classroom Speaking Attempts with Rubric suggestions.

    Strict Audio Single-Recognition Policy:
      - Run #1: Transcribes the student's audio file ONCE via the teacher's authorized Gemini API key,
        performs lexical/sentence-structure/grammar analysis + Rubric level suggestions with evidence,
        and persists the structured JSON on `attempt.result_detail['ai_speaking_eval']`.
      - Subsequent calls without `re_evaluate=True`: returns the cached evaluation (0 API calls).
      - Run #2+ (`re_evaluate=True` with teacher's `extra_prompt`): REUSES the saved transcript from Run #1
        (never re-recognizes the audio file!) and re-evaluates/re-scores according to the teacher's prompt.
    """
    from lms.permissions import is_lms_admin
    from lms.resources.handlers.english_speaking import resolve_speaking_rubric
    from lms.services.ai_gateway import ai_evaluate_speaking
    from lms.services.rubric_matrix import build_rubric_matrix

    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'profile__user'),
        pk=attempt_id,
    )
    course_item = attempt.course_item
    classroom = course_item.classroom
    if not ((classroom and is_class_staff(request.user, classroom)) or is_lms_admin(request.user)):
        return JsonResponse({'ok': False, 'error_code': 'FORBIDDEN', 'error_message': 'Chỉ giáo viên chấm bài mới được dùng AI trợ chấm.'}, status=403)

    if course_item.resource.handler_code != 'english_speaking':
        return JsonResponse({'ok': False, 'error_code': 'INVALID_RESOURCE', 'error_message': 'Học liệu này không phải bài thi Nói Tiếng Anh.'}, status=400)

    answers = attempt.answers or {}
    audio_rel = (answers.get('audio_path') or '').strip()
    if not audio_rel:
        return JsonResponse({'ok': False, 'error_code': 'NO_AUDIO', 'error_message': 'Bài làm này chưa có tệp âm thanh.'}, status=400)

    if request.content_type and 'application/json' in request.content_type:
        try:
            data_in = json.loads(request.body.decode('utf-8') or '{}')
            if not isinstance(data_in, dict):
                data_in = {}
        except Exception:
            data_in = {}
    else:
        data_in = request.POST
    re_evaluate = str(data_in.get('re_evaluate') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    extra_prompt = str(data_in.get('extra_prompt') or '').strip()[:2000]

    detail = dict(attempt.result_detail or {})
    existing = detail.get('ai_speaking_eval')
    has_valid_existing = (
        isinstance(existing, dict)
        and existing.get('audio_path') == audio_rel
        and isinstance(existing.get('data'), dict)
        and bool((existing['data'].get('transcript') or '').strip())
    )

    # Rule 1: Return cached evaluation immediately if audio was already recognized and teacher didn't ask to re-evaluate
    if has_valid_existing and not re_evaluate:
        return JsonResponse({'ok': True, 'cached': True, 're_evaluated': False, 'eval': existing})

    # Rule 2: Re-evaluation requires an explicit supplementary prompt from the teacher
    if has_valid_existing and re_evaluate and not extra_prompt:
        return JsonResponse(
            {
                'ok': False,
                'error_code': 'EXTRA_PROMPT_REQUIRED',
                'error_message': 'Tệp âm thanh này đã được nhận dạng 1 lần. Vui lòng nhập yêu cầu bổ sung vào ô Prompt để gửi chấm lại.',
            },
            status=400,
        )

    # Build topic context & exact Rubric matrix
    snap = attempt.attempt_snapshot or {}
    dp = snap.get('drawn_prompt') or {}
    topic_parts = []
    if dp.get('title'):
        topic_parts.append(f"Chủ đề: {dp['title']}")
    if dp.get('body'):
        topic_parts.append(str(dp['body']))
    if dp.get('cue_points'):
        topic_parts.append('Gợi ý: ' + '; '.join(str(c) for c in dp['cue_points']))
    if answers.get('outline_text'):
        topic_parts.append(f"Dàn ý học sinh viết: {answers['outline_text']}")
    topic_prompt = '\n'.join(topic_parts).strip()

    attached_rubric = resolve_speaking_rubric(course_item=course_item, resource=course_item.resource)
    rubric_matrix = build_rubric_matrix(attached_rubric) if attached_rubric else None
    rubric_criteria = _serialize_rubric_for_ai(rubric_matrix)

    grade_lv = getattr(course_item.resource, 'grade_level', 0) or 0
    target_level = f'Khối {grade_lv} (CT GDPT 2018)' if grade_lv else 'THPT (A2–B2)'

    if has_valid_existing and re_evaluate:
        # Strict single-recognition: reuse saved transcript (NEVER send audio again!)
        saved_transcript = str(existing['data'].get('transcript') or '').strip()
        resp = ai_evaluate_speaking(
            transcript=saved_transcript,
            topic_prompt=topic_prompt,
            target_level=target_level,
            rubric_criteria=rubric_criteria,
            extra_prompt=extra_prompt,
            user=request.user,
            source_ref=f'speaking_attempt:{attempt.id}:reeval',
        )
    else:
        try:
            abs_audio = safe_resolve_private_path(audio_rel)
        except ValidationError:
            return JsonResponse({'ok': False, 'error_code': 'INVALID_PATH', 'error_message': 'Đường dẫn tệp âm thanh không hợp lệ.'}, status=400)
        if not os.path.isfile(abs_audio):
            return JsonResponse({'ok': False, 'error_code': 'FILE_MISSING', 'error_message': 'Tệp âm thanh không còn tồn tại trên đĩa.'}, status=404)

        resp = ai_evaluate_speaking(
            file_path=abs_audio,
            mime_type=(answers.get('audio_mime') or '').strip(),
            filename=os.path.basename(abs_audio),
            topic_prompt=topic_prompt,
            target_level=target_level,
            rubric_criteria=rubric_criteria,
            extra_prompt=extra_prompt,
            user=request.user,
            source_ref=f'speaking_attempt:{attempt.id}',
        )

    if not resp.ok:
        status_code = 429 if resp.error_code in ('RATE_LIMITED', 'DAILY_QUOTA_EXCEEDED') else 400
        return JsonResponse(resp.to_public_dict(), status=status_code)

    eval_data = dict(resp.data or {})
    if has_valid_existing and re_evaluate and not (eval_data.get('transcript') or '').strip():
        eval_data['transcript'] = existing['data'].get('transcript', '')

    prev_history = list(existing.get('re_eval_history') or []) if has_valid_existing else []
    if has_valid_existing and re_evaluate:
        prev_history.append({
            'run_number': int(existing.get('run_count') or 1),
            'at': existing.get('evaluated_at', ''),
            'by': existing.get('evaluated_by', ''),
            'model': existing.get('model', ''),
            'extra_prompt': existing.get('extra_prompt', ''),
            'suggested_score_10': (existing.get('data') or {}).get('suggested_score_10'),
        })

    new_eval = {
        'audio_path': audio_rel,
        'audio_transcribed': True,
        'run_count': (int(existing.get('run_count') or 1) + 1) if (has_valid_existing and re_evaluate) else 1,
        'evaluated_at': timezone.localtime(timezone.now()).strftime('%d/%m/%Y %H:%M:%S'),
        'evaluated_by': request.user.username,
        'model': resp.model,
        'request_id': resp.request_id,
        'latency_ms': resp.latency_ms,
        'extra_prompt': extra_prompt,
        'rubric_id': attached_rubric.id if attached_rubric else None,
        'data': eval_data,
        're_eval_history': prev_history[-10:],
    }

    detail['ai_speaking_eval'] = new_eval
    attempt.result_detail = detail
    attempt.save(update_fields=['result_detail', 'updated_at'])

    return JsonResponse({
        'ok': True,
        'cached': False,
        're_evaluated': bool(has_valid_existing and re_evaluate),
        'eval': new_eval,
    })
