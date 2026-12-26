"""Views & APIs for HTML/CSS/JS Web Projects: isolated media assets (anti-IDOR), ZIP submit, Class Showcase & Asset Manager."""

import json
import mimetypes
import os

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.db.models import Sum
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

_WEB_ASSET_SIGNER = TimestampSigner(salt='lms.web_asset_preview.v1')
_WEB_ASSET_TOKEN_MAX_AGE = 60 * 60 * 4  # 4 hours


def sign_web_asset_token(asset_id, user_id):
    return _WEB_ASSET_SIGNER.sign(f'{int(asset_id)}:{int(user_id)}')


def verify_web_asset_token(asset_id, token):
    """Return user_id if token is valid for `asset_id` and not expired, else None."""
    if not token:
        return None
    try:
        raw = _WEB_ASSET_SIGNER.unsign(token, max_age=_WEB_ASSET_TOKEN_MAX_AGE)
        aid_str, uid_str = raw.split(':', 1)
        if int(aid_str) == int(asset_id):
            return int(uid_str)
    except (BadSignature, SignatureExpired, ValueError):
        return None
    return None

from lms.models import (
    Attempt,
    ClassEnrollment,
    CourseItem,
    PeerReviewAssignment,
    Resource,
    WebProjectAsset,
)
from lms.permissions import (
    can_edit_resource,
    can_view_resource,
    check_course_item_entry,
    get_profile,
    is_class_staff,
)
from lms.services.grading import effective_item_config, sync_attempts_to_grade_entry
from lms.services.storage import (
    safe_resolve_private_path,
    save_web_project_media_asset,
    save_web_project_zip,
)
from lms.services.submission_preview import inspect_attempt_preview


def _can_access_web_asset(user, asset):
    """Strict Anti-IDOR access control for every WebProjectAsset (zero cross-student or cross-classroom leakage)."""
    if not user or not user.is_authenticated or not asset:
        return False
    if user.is_superuser:
        return True
    profile = get_profile(user)

    if asset.scope in ('teacher_reference', 'teacher_shared'):
        # 1. Teacher who can view/edit the Resource
        if can_view_resource(user, asset.resource):
            return True
        # 2. Active member of any Classroom that has a visible CourseItem using this Resource
        if profile:
            enrolled_course_ids = ClassEnrollment.objects.filter(
                profile=profile, status='active',
            ).values_list('classroom__course_id', flat=True)
            if CourseItem.objects.filter(
                resource=asset.resource,
                module__course_id__in=enrolled_course_ids,
                is_visible=True,
            ).exists():
                return True
        return False

    # student_upload -> STRICTLY isolated!
    if asset.scope == 'student_upload':
        if not profile:
            return False
        # 1. Owner student
        if asset.owner_id == profile.id:
            return True
        ci = asset.course_item
        if not ci:
            return False
        classroom = ci.classroom
        # 2. Teacher / TA of this Classroom
        if classroom and is_class_staff(user, classroom):
            return True
        # 3. Teammate in the SAME CourseItemGroup for a Group Task
        from lms.models import CourseItemGroupMember
        owner_group_ids = list(
            CourseItemGroupMember.objects.filter(course_item=ci, profile_id=asset.owner_id).values_list('group_id', flat=True)
        )
        if owner_group_ids and CourseItemGroupMember.objects.filter(
            course_item=ci, group_id__in=owner_group_ids, profile=profile,
        ).exists():
            return True
        # 4. Assigned Peer Reviewer for a submitted attempt by asset.owner on this CourseItem
        if PeerReviewAssignment.objects.filter(
            course_item=ci,
            reviewer=profile,
            submission_attempt__profile_id=asset.owner_id,
        ).exists():
            return True
        # 4. Classroom Showcase enabled AND same active Classroom AND owner has submitted!
        cfg = effective_item_config(ci)
        if cfg.get('enable_class_showcase') and classroom:
            is_same_class = ClassEnrollment.objects.filter(
                classroom=classroom, profile=profile, status='active',
            ).exists()
            if is_same_class and Attempt.objects.filter(
                course_item=ci, profile_id=asset.owner_id, status__in=('submitted', 'graded'),
            ).exists():
                return True
        return False

    return False


@require_GET
def secure_web_project_asset(request, asset_id):
    """Serve a WebProjectAsset image/audio file from private storage after strict ACL verification.

    Supports both normal authenticated session requests AND short-lived HMAC-signed `?tok=` tokens
    (bound to asset_id + user_id) so sandboxed srcdoc iframes (opaque origin, no cookies) can render
    images/audio live without ever granting allow-same-origin.
    """
    asset = get_object_or_404(
        WebProjectAsset.objects.select_related('resource', 'course_item__module__course__classroom', 'owner'),
        pk=asset_id,
    )
    authorized = False
    if request.user and request.user.is_authenticated:
        authorized = _can_access_web_asset(request.user, asset)
    if not authorized:
        tok = (request.GET.get('tok') or '').strip()
        uid = verify_web_asset_token(asset.id, tok)
        if uid:
            UserModel = get_user_model()
            tok_user = UserModel.objects.filter(pk=uid, is_active=True).first()
            if tok_user and _can_access_web_asset(tok_user, asset):
                authorized = True

    if not authorized:
        if not (request.user and request.user.is_authenticated):
            return JsonResponse({'ok': False, 'error': 'Authentication required'}, status=403)
        raise PermissionDenied('Bạn không có quyền truy cập tài nguyên này (chống truy cập chéo).')

    try:
        abs_path = safe_resolve_private_path(asset.file_path)
    except ValidationError:
        raise Http404('Đường dẫn tệp không hợp lệ.')
    if not os.path.isfile(abs_path):
        raise Http404('Tệp tài nguyên không còn tồn tại.')

    from lms.services.storage import build_private_file_response
    ctype = asset.mime_type or mimetypes.guess_type(asset.logical_name)[0] or 'application/octet-stream'
    resp = build_private_file_response(abs_path, content_type=ctype)
    resp['X-Content-Type-Options'] = 'nosniff'
    resp['Cache-Control'] = 'private, max-age=300'
    return resp


@login_required
@require_POST
def api_web_project_upload_asset(request, item_id):
    """Student AJAX upload of an image/audio asset for their own Web Project workspace with per-file & total quota."""
    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        return JsonResponse({'ok': False, 'error': reason}, status=403)

    profile = get_profile(request.user)
    if not profile:
        return JsonResponse({'ok': False, 'error': 'Không tìm thấy hồ sơ người dùng.'}, status=403)

    cfg = effective_item_config(course_item)
    if not cfg.get('allow_student_assets', True):
        return JsonResponse({'ok': False, 'error': 'Giáo viên đã tắt tải ảnh/âm thanh riêng cho bài tập này.'}, status=403)

    uploaded = request.FILES.get('file')
    if not uploaded:
        return JsonResponse({'ok': False, 'error': 'Chưa chọn tệp để tải lên.'}, status=400)

    max_file_mb = max(1, min(20, int(cfg.get('max_asset_mb') or 2)))
    max_total_mb = max(max_file_mb, min(50, int(cfg.get('max_total_asset_mb') or 10)))
    max_file_bytes = max_file_mb * 1024 * 1024
    max_total_bytes = max_total_mb * 1024 * 1024
    allow_audio = bool(cfg.get('allow_audio_assets', True))

    existing_qs = WebProjectAsset.objects.filter(
        course_item=course_item, owner=profile, scope='student_upload',
    )
    used_bytes = int(existing_qs.aggregate(total=Sum('size_bytes'))['total'] or 0)
    incoming_size = int(getattr(uploaded, 'size', 0) or 0)
    if used_bytes + incoming_size > max_total_bytes:
        return JsonResponse({
            'ok': False,
            'error': f'Vượt quá tổng dung lượng cho phép ({max_total_mb} MB/bài). Hiện đã dùng {round(used_bytes / (1024 * 1024), 2)} MB.',
        }, status=400)

    existing_names = list(existing_qs.values_list('logical_name', flat=True))
    try:
        meta = save_web_project_media_asset(
            uploaded,
            subdir=os.path.join('web_projects', f'item_{course_item.id}', f'u_{profile.id}'),
            allow_audio=allow_audio,
            max_file_bytes=max_file_bytes,
            existing_names=existing_names,
        )
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': '; '.join(exc.messages)}, status=400)

    asset = WebProjectAsset.objects.create(
        scope='student_upload',
        asset_kind=meta['asset_kind'],
        resource=course_item.resource,
        course_item=course_item,
        owner=profile,
        logical_name=meta['logical_name'],
        original_filename=meta['original_filename'],
        file_path=meta['file_path'],
        mime_type=meta['mime_type'],
        size_bytes=meta['size_bytes'],
    )
    return JsonResponse({
        'ok': True,
        'asset': {
            'id': asset.id,
            'scope': asset.scope,
            'asset_kind': asset.asset_kind,
            'logical_name': asset.logical_name,
            'virtual_path': asset.virtual_path,
            'size_bytes': asset.size_bytes,
            'size_kb': asset.size_kb,
            'url': f"{reverse('lms:web_project_asset', args=[asset.id])}?tok={sign_web_asset_token(asset.id, request.user.id)}",
        },
    })


@login_required
@require_POST
def api_web_project_delete_asset(request, asset_id):
    """Delete a WebProjectAsset (only owner student for student_upload, or teacher/resource editor)."""
    asset = get_object_or_404(
        WebProjectAsset.objects.select_related('resource', 'course_item__module__course__classroom'),
        pk=asset_id,
    )
    profile = get_profile(request.user)
    can_del = False
    if request.user.is_superuser:
        can_del = True
    elif asset.scope == 'student_upload':
        if profile and asset.owner_id == profile.id:
            can_del = True
        elif asset.course_item and asset.course_item.classroom and is_class_staff(request.user, asset.course_item.classroom):
            can_del = True
    else:
        if can_edit_resource(request.user, asset.resource):
            can_del = True

    if not can_del:
        return JsonResponse({'ok': False, 'error': 'Bạn không có quyền xóa tài nguyên này.'}, status=403)

    try:
        abs_p = safe_resolve_private_path(asset.file_path)
        if os.path.isfile(abs_p):
            os.remove(abs_p)
    except Exception:
        pass
    asset.delete()
    if request.headers.get('Accept', '').startswith('application/json') or request.headers.get('X-Requested-With') == 'XMLHttpRequest' or not request.POST.get('redirect_back'):
        return JsonResponse({'ok': True})
    messages.success(request, 'Đã xóa tệp tài nguyên.')
    return redirect(request.POST.get('redirect_back') or reverse('lms:web_project_manage_assets', args=[asset.resource_id]))


@login_required
@require_POST
def web_project_submit(request, item_id):
    """Submit a Web Project (HTML+CSS+JS + bundled teacher shared & student uploaded assets into an immutable .zip)."""
    from lms.services.group_tasks import check_student_can_submit_group_task, parse_member_checkin_from_post

    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course'), pk=item_id)
    allowed, reason, _staff = check_course_item_entry(request.user, course_item)
    if not allowed:
        raise PermissionDenied(reason)

    profile = get_profile(request.user)
    can_sub_grp, task_grp, grp_block = check_student_can_submit_group_task(course_item, profile)
    if not can_sub_grp:
        messages.error(request, grp_block)
        return redirect('lms:course_item_play', item_id=course_item.id)

    cfg = effective_item_config(course_item)
    max_attempts = int(cfg.get('max_attempts') or 0)
    if task_grp:
        used_count = Attempt.objects.filter(course_item=course_item, task_group=task_grp).count()
    else:
        used_count = Attempt.objects.filter(course_item=course_item, profile=profile).count()
    if max_attempts > 0 and used_count >= max_attempts:
        messages.error(request, f'Đã hết số lần nộp bài cho phép ({max_attempts} lần).')
        return redirect('lms:course_item_play', item_id=course_item.id)

    raw_json = (request.POST.get('web_project_json') or '').strip()
    text_html = (request.POST.get('text_answer') or '').strip()
    note = (request.POST.get('student_note') or '').strip()

    files_map = {}
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                files_map = {k: str(v or '') for k, v in parsed.items()}
        except ValueError:
            files_map = {}
    if not files_map and text_html:
        files_map = {'index.html': text_html}

    if not any(str(v).strip() for v in files_map.values()):
        messages.error(request, 'Vui lòng viết mã HTML/CSS trước khi nộp dự án.')
        return redirect('lms:course_item_play', item_id=course_item.id)

    # Collect teacher shared assets + student/team uploaded assets for bundling into the immutable submission .zip
    extra_bins = {}
    shared_qs = WebProjectAsset.objects.filter(resource=course_item.resource, scope='teacher_shared')
    if task_grp:
        team_pids = list(task_grp.memberships.values_list('profile_id', flat=True)) or [profile.id]
        student_qs = WebProjectAsset.objects.filter(
            course_item=course_item, owner_id__in=team_pids, scope='student_upload',
        )
    else:
        student_qs = WebProjectAsset.objects.filter(course_item=course_item, owner=profile, scope='student_upload')
    for asset in list(shared_qs) + list(student_qs):
        try:
            abs_p = safe_resolve_private_path(asset.file_path)
            if os.path.isfile(abs_p):
                extra_bins[asset.virtual_path] = abs_p
        except ValidationError:
            continue

    try:
        file_rel, orig_name, bundled_names = save_web_project_zip(
            files_map,
            subdir=os.path.join('assignments', f'item_{course_item.id}', f'u_{profile.id}'),
            extra_binary_files=extra_bins,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
        return redirect('lms:course_item_play', item_id=course_item.id)

    now = timezone.now()
    next_num = used_count + 1
    ans_payload = {
        'text_answer': files_map.get('index.html', text_html),
        'student_note': note,
        'file_path': file_rel,
        'original_filename': orig_name,
        'web_project_files': bundled_names,
        'asset_count': len(extra_bins),
    }
    if task_grp:
        ans_payload['group_checkin'] = parse_member_checkin_from_post(request.POST, task_grp)

    Attempt.objects.create(
        course_item=course_item,
        profile=profile,
        task_group=task_grp,
        resource_version=course_item.effective_version,
        attempt_number=next_num,
        status='submitted',
        started_at=now,
        submitted_at=now,
        max_score=course_item.max_score,
        is_late=bool(course_item.due_at and now > course_item.due_at),
        answers=ans_payload,
    )
    sync_attempts_to_grade_entry(course_item, profile)
    if task_grp:
        messages.success(
            request,
            f'Đã nộp dự án web đại diện cho {task_grp.name} (lần #{next_num} · {len(bundled_names)} tệp). '
            'Cả nhóm có thể xem bài nộp này; điểm sẽ được gán sau khi giáo viên hậu kiểm.',
        )
    else:
        messages.success(
            request,
            f'Đã nộp dự án web thành công (lần #{next_num} · {len(bundled_names)} tệp gồm mã nguồn & {len(extra_bins)} tài nguyên ảnh/âm thanh).',
        )
    return redirect('lms:course_item_play', item_id=course_item.id)


@login_required
def web_project_showcase(request, item_id):
    """Classroom Project Showcase Gallery: browse submitted classmate websites safely in sandboxed iframes."""
    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course__classroom'), pk=item_id)
    classroom = course_item.classroom
    if not classroom:
        raise PermissionDenied('Bài tập không thuộc lớp học nào.')

    staff = is_class_staff(request.user, classroom)
    profile = get_profile(request.user)
    cfg = effective_item_config(course_item)
    showcase_enabled = bool(cfg.get('enable_class_showcase', False))
    allow_code = bool(cfg.get('showcase_allow_code', False) or staff)

    if not staff:
        is_member = bool(profile and ClassEnrollment.objects.filter(
            classroom=classroom, profile=profile, status='active',
        ).exists())
        if not is_member:
            raise PermissionDenied('Bạn không thuộc lớp học này.')
        if not showcase_enabled:
            raise PermissionDenied('Giáo viên chưa bật Phòng trưng bày sản phẩm cho bài tập này.')

    # Latest submitted/graded attempt per student
    attempts_qs = (
        Attempt.objects.filter(course_item=course_item, status__in=('submitted', 'graded'))
        .select_related('profile__user')
        .order_by('profile_id', '-attempt_number', '-id')
    )
    latest_by_student = {}
    for att in attempts_qs:
        if att.profile_id not in latest_by_student:
            latest_by_student[att.profile_id] = att

    # Map current student's assigned peer reviews for quick jump
    my_peer_by_attempt = {}
    if profile and not staff:
        for pa in PeerReviewAssignment.objects.filter(course_item=course_item, reviewer=profile):
            my_peer_by_attempt[pa.submission_attempt_id] = pa

    cards = []
    for att in sorted(latest_by_student.values(), key=lambda a: (a.submitted_at or a.started_at), reverse=True):
        prev = inspect_attempt_preview(att, anonymous=False)
        cards.append({
            'attempt': att,
            'student_name': att.profile.user.get_full_name() or att.profile.user.username,
            'username': att.profile.user.username,
            'preview': prev,
            'peer_task': my_peer_by_attempt.get(att.id),
        })

    return render(request, 'lms/web_project/showcase.html', {
        'title': f'Phòng trưng bày dự án: {course_item.display_title}',
        'nav_tab': ['lms'],
        'course_item': course_item,
        'classroom': classroom,
        'is_staff_view': staff,
        'showcase_enabled': showcase_enabled,
        'allow_code': allow_code,
        'cards': cards,
    })


@login_required
@require_POST
def web_project_toggle_showcase(request, item_id):
    """Toggle Class Showcase & optional code viewing per CourseItem (never mutates root Resource)."""
    course_item = get_object_or_404(CourseItem.objects.select_related('resource', 'module__course__classroom'), pk=item_id)
    classroom = course_item.classroom
    if not classroom or not is_class_staff(request.user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được bật/tắt Phòng trưng bày.')

    cfg = dict(course_item.config or {})
    action = request.POST.get('action', 'toggle_showcase')
    if action == 'toggle_code':
        cur = bool(effective_item_config(course_item).get('showcase_allow_code', False))
        cfg['showcase_allow_code'] = not cur
        course_item.config = cfg
        course_item.save(update_fields=['config'])
        messages.success(
            request,
            'Đã CHO PHÉP xem mã nguồn trong Phòng trưng bày.' if not cur else 'Đã ẨN mã nguồn trong Phòng trưng bày (chỉ xem trang web chạy thật).',
        )
    else:
        cur = bool(effective_item_config(course_item).get('enable_class_showcase', False))
        cfg['enable_class_showcase'] = not cur
        course_item.config = cfg
        course_item.save(update_fields=['config'])
        messages.success(
            request,
            'Đã MỞ Phòng trưng bày sản phẩm cho cả lớp xem!' if not cur else 'Đã ĐÓNG Phòng trưng bày sản phẩm của lớp.',
        )
    return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[course_item.id]))


@login_required
def web_project_manage_assets(request, resource_id):
    """Teacher Resource Asset Manager: upload/delete reference mockups, shared starter assets & audit student uploads."""
    resource = get_object_or_404(Resource, pk=resource_id, handler_code='web_project')
    if not can_edit_resource(request.user, resource):
        raise PermissionDenied('Bạn không có quyền quản lý tài nguyên của học liệu này.')

    profile = get_profile(request.user)
    if request.method == 'POST':
        scope = request.POST.get('scope', 'teacher_shared')
        if scope not in ('teacher_reference', 'teacher_shared'):
            scope = 'teacher_shared'
        files = request.FILES.getlist('files')
        if not files:
            messages.error(request, 'Vui lòng chọn ít nhất 1 tệp ảnh/âm thanh.')
        else:
            existing = list(
                WebProjectAsset.objects.filter(resource=resource, scope=scope)
                .values_list('logical_name', flat=True)
            )
            added = 0
            for f in files[:20]:
                try:
                    meta = save_web_project_media_asset(
                        f,
                        subdir=os.path.join('web_projects', f'res_{resource.id}', 'reference' if scope == 'teacher_reference' else 'shared'),
                        allow_audio=(scope == 'teacher_shared'),
                        max_file_bytes=15 * 1024 * 1024,
                        existing_names=existing,
                    )
                    existing.append(meta['logical_name'])
                    WebProjectAsset.objects.create(
                        scope=scope,
                        asset_kind=meta['asset_kind'],
                        resource=resource,
                        owner=profile,
                        logical_name=meta['logical_name'],
                        original_filename=meta['original_filename'],
                        file_path=meta['file_path'],
                        mime_type=meta['mime_type'],
                        size_bytes=meta['size_bytes'],
                        caption=(request.POST.get('caption') or '')[:255],
                    )
                    added += 1
                except ValidationError as exc:
                    messages.warning(request, f'{f.name}: {"; ".join(exc.messages)}')
            if added:
                messages.success(request, f'Đã tải lên {added} tệp tài nguyên.')
        return redirect('lms:web_project_manage_assets', resource_id=resource.id)

    ref_assets = list(WebProjectAsset.objects.filter(resource=resource, scope='teacher_reference').order_by('id'))
    shared_assets = list(WebProjectAsset.objects.filter(resource=resource, scope='teacher_shared').order_by('logical_name', 'id'))
    student_assets = list(
        WebProjectAsset.objects.filter(resource=resource, scope='student_upload')
        .select_related('owner__user', 'course_item__module__course__classroom')
        .order_by('-created_at')[:100]
    )
    total_student_bytes = int(
        WebProjectAsset.objects.filter(resource=resource, scope='student_upload')
        .aggregate(total=Sum('size_bytes'))['total'] or 0
    )

    return render(request, 'lms/web_project/asset_manager.html', {
        'title': f'Quản lý Tài nguyên Web: {resource.title}',
        'nav_tab': ['lms'],
        'resource': resource,
        'ref_assets': ref_assets,
        'shared_assets': shared_assets,
        'student_assets': student_assets,
        'total_student_mb': round(total_student_bytes / (1024 * 1024), 2),
    })
