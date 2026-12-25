"""Teacher views for Per-CourseItem Group Setup (excluding absent students) & Post-Submission Group Grade Audit."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from judge.models import Profile
from lms.models import (
    Attempt,
    ClassEnrollment,
    ClassGroup,
    CourseItem,
    CourseItemGroup,
    GroupingSession,
)
from lms.permissions import get_profile, is_class_staff
from lms.services.group_tasks import (
    approve_group_attempt_grades,
    auto_split_item_groups,
    get_classroom_today_absent_ids,
    get_effective_absent_ids,
    get_group_audit_summary,
    get_group_task_settings,
    import_groups_from_class_groups,
    import_groups_from_session,
    move_student_to_item_group,
    save_item_absent_ids,
)


def _require_item_staff(user, course_item):
    classroom = course_item.classroom
    if not classroom or not is_class_staff(user, classroom):
        raise PermissionDenied('Chỉ giáo viên/trợ giảng lớp mới được quản lý nhóm cho bài tập này.')
    return classroom


@login_required
def item_group_setup(request, item_id):
    """Unified Group Task configuration, absent-student attendance exclusion, auto-split & roster management."""
    course_item = get_object_or_404(
        CourseItem.objects.select_related('module__course__classroom', 'resource'),
        pk=item_id,
    )
    classroom = _require_item_staff(request.user, course_item)

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()

        if action == 'save_settings':
            cfg = dict(course_item.config or {})
            cfg['is_group_task'] = request.POST.get('is_group_task') in ('1', 'on', 'true')
            policy = request.POST.get('group_submit_policy', 'any_member')
            cfg['group_submit_policy'] = policy if policy in ('any_member', 'leader_only') else 'any_member'
            cfg['group_allow_solo_fallback'] = request.POST.get('group_allow_solo_fallback') in ('1', 'on', 'true')
            course_item.config = cfg
            course_item.save(update_fields=['config', 'updated_at'])
            messages.success(request, 'Đã lưu cấu hình chế độ Làm bài theo nhóm.')

        elif action == 'save_absent':
            raw_ids = request.POST.getlist('absent_profile_ids')
            res = save_item_absent_ids(course_item, raw_ids)
            extra = f' (đã tự động gỡ {res["removed_from_groups"]} HS vắng khỏi nhóm)' if res['removed_from_groups'] else ''
            messages.success(request, f'Đã lưu danh sách {len(res["absent_ids"])} học sinh vắng — không xếp nhóm{extra}.')

        elif action == 'auto_split':
            raw_ids = request.POST.getlist('absent_profile_ids')
            # Always respect the submitted attendance checkboxes when auto-splitting
            mode = request.POST.get('split_mode', 'by_group_count')
            try:
                val = max(1, int(request.POST.get('split_value') or 4))
            except ValueError:
                val = 4
            prefix = (request.POST.get('prefix') or 'Nhóm').strip()[:40] or 'Nhóm'
            save_hist = request.POST.get('save_history', '1') in ('1', 'on', 'true')
            res = auto_split_item_groups(
                course_item,
                mode=mode,
                value=val,
                prefix=prefix,
                absent_profile_ids=raw_ids,
                acting_user=request.user,
                save_history=save_hist,
            )
            if res['ok']:
                msg = f'Đã chia thành công {res["groups_created"]} nhóm cho {res["present_count"]} học sinh có mặt'
                if res['absent_count']:
                    msg += f' (đã loại trừ {res["absent_count"]} học sinh vắng — không xếp nhóm)'
                messages.success(request, msg + '.')
            else:
                messages.error(request, res.get('error') or 'Không thể chia nhóm.')

        elif action == 'import_session':
            sid = (request.POST.get('session_id') or '').strip()
            if sid.isdigit():
                profile = get_profile(request.user)
                sess = GroupingSession.objects.filter(
                    pk=int(sid),
                ).filter(Q(owner=profile) | Q(classroom=classroom)).first()
                if sess:
                    res = import_groups_from_session(course_item, sess)
                    if res['ok']:
                        msg = f'Đã nạp {res["groups_created"]} nhóm ({res["assigned_students"]} HS) từ phiên "{sess.title}"'
                        if res['skipped_absent']:
                            msg += f' (bỏ qua {res["skipped_absent"]} HS đang đánh dấu vắng)'
                        messages.success(request, msg + '.')
                    else:
                        messages.warning(request, 'Không khớp được học sinh nào từ phiên chia nhóm đã chọn (hoặc tất cả đang vắng).')

        elif action == 'import_class_groups':
            res = import_groups_from_class_groups(course_item)
            if res['ok']:
                msg = f'Đã nạp {res["groups_created"]} nhóm ({res["assigned_students"]} HS) từ Nhóm cố định của lớp'
                if res['skipped_absent']:
                    msg += f' (bỏ qua {res["skipped_absent"]} HS đang đánh dấu vắng)'
                messages.success(request, msg + '.')
            else:
                messages.warning(request, 'Lớp học chưa có Nhóm cố định (ClassGroup) nào hợp lệ.')

        elif action == 'create_group':
            gname = (request.POST.get('group_name') or '').strip()[:120]
            if not gname:
                gname = f'Nhóm {course_item.task_groups.count() + 1}'
            if CourseItemGroup.objects.filter(course_item=course_item, name=gname).exists():
                messages.error(request, f'Nhóm "{gname}" đã tồn tại trong bài tập này.')
            else:
                cfg = dict(course_item.config or {})
                cfg['is_group_task'] = True
                course_item.config = cfg
                course_item.save(update_fields=['config', 'updated_at'])
                CourseItemGroup.objects.create(
                    course_item=course_item,
                    name=gname,
                    order=course_item.task_groups.count() + 1,
                )
                messages.success(request, f'Đã thêm "{gname}".')

        elif action == 'delete_group':
            gid = (request.POST.get('group_id') or '').strip()
            if gid.isdigit():
                grp = CourseItemGroup.objects.filter(pk=int(gid), course_item=course_item).first()
                if grp:
                    nm = grp.name
                    grp.delete()
                    messages.info(request, f'Đã xóa nhóm "{nm}".')

        elif action == 'move_member':
            pid = (request.POST.get('profile_id') or '').strip()
            gid = (request.POST.get('target_group_id') or '').strip()
            set_leader = request.POST.get('set_as_leader') in ('1', 'on', 'true')
            if pid.isdigit():
                prof = Profile.objects.filter(pk=int(pid)).first()
                target_grp = CourseItemGroup.objects.filter(pk=int(gid), course_item=course_item).first() if gid.isdigit() else None
                if prof:
                    move_student_to_item_group(course_item, prof, target_grp, set_as_leader=set_leader)
                    if target_grp:
                        messages.success(request, f'Đã xếp {prof.user.username} vào {target_grp.name}.')
                    else:
                        messages.info(request, f'Đã gỡ {prof.user.username} khỏi nhóm.')

        elif action == 'set_leader':
            pid = (request.POST.get('profile_id') or '').strip()
            gid = (request.POST.get('group_id') or '').strip()
            if pid.isdigit() and gid.isdigit():
                prof = Profile.objects.filter(pk=int(pid)).first()
                grp = CourseItemGroup.objects.filter(pk=int(gid), course_item=course_item).first()
                if prof and grp:
                    move_student_to_item_group(course_item, prof, grp, set_as_leader=True)
                    messages.success(request, f'Đã chỉ định {prof.user.username} làm Nhóm trưởng {grp.name}.')

        elif action == 'clear_all_groups':
            course_item.task_groups.all().delete()
            messages.info(request, 'Đã xóa toàn bộ phân nhóm của bài tập này.')

        return redirect('lms:item_group_setup', item_id=course_item.id)

    settings_data = get_group_task_settings(course_item)
    absent_ids = set(get_effective_absent_ids(course_item))
    today_absent_ids = set(get_classroom_today_absent_ids(classroom))
    summary = get_group_audit_summary(course_item)

    enrollments = list(
        ClassEnrollment.objects.filter(classroom=classroom, role='student', status='active')
        .select_related('profile__user')
        .order_by('profile__user__last_name', 'profile__user__first_name', 'profile__user__username')
    )
    groups = list(
        course_item.task_groups.select_related('leader__user', 'source_session')
        .prefetch_related('memberships__profile__user', 'attempts__profile__user')
        .order_by('order', 'name', 'id')
    )
    # Attach latest attempt per group for quick status & audit link
    for g in groups:
        atts = sorted(g.attempts.all(), key=lambda a: (a.submitted_at or a.started_at, a.id), reverse=True)
        g.latest_attempt = atts[0] if atts else None

    profile = get_profile(request.user)
    saved_sessions = list(
        GroupingSession.objects.filter(Q(classroom=classroom) | Q(owner=profile))
        .order_by('-created_at', '-id')[:25]
    )
    class_groups_count = ClassGroup.objects.filter(classroom=classroom).count()

    return render(request, 'lms/group_tasks/setup.html', {
        'title': f'Chia nhóm & Hậu kiểm: {course_item.display_title}',
        'course_item': course_item,
        'classroom': classroom,
        'group_settings': settings_data,
        'absent_ids': absent_ids,
        'today_absent_ids': today_absent_ids,
        'summary': summary,
        'enrollments': enrollments,
        'groups': groups,
        'saved_sessions': saved_sessions,
        'class_groups_count': class_groups_count,
    })


@login_required
@require_POST
def item_group_approve_grades(request, attempt_id):
    """Mandatory Teacher Post-Submission Audit: approve group score & distribute to verified group members."""
    attempt = get_object_or_404(
        Attempt.objects.select_related('course_item__module__course__classroom', 'course_item__resource', 'task_group'),
        pk=attempt_id,
    )
    course_item = attempt.course_item
    _require_item_staff(request.user, course_item)

    if not attempt.task_group_id:
        messages.error(request, 'Bài nộp này không thuộc chế độ bài làm theo nhóm.')
        return redirect(request.POST.get('next') or reverse('lms:course_item_play', args=[course_item.id]))

    raw_score = (request.POST.get('group_score') or '').strip()
    if raw_score == '' and attempt.score is not None:
        raw_score = str(attempt.score)
    try:
        group_score = Decimal(raw_score)
    except Exception:
        messages.error(request, 'Vui lòng nhập điểm chung của nhóm hợp lệ trước khi duyệt.')
        return redirect(request.POST.get('next') or reverse('lms:assignment_grade_split', args=[attempt.id]))

    group_feedback = (request.POST.get('group_feedback') or '').strip()
    quick_all = request.POST.get('quick_approve_all') in ('1', 'on', 'true')

    # Apply optional per-item score edits for HTML+JS AI group attempts before approving
    raw_items_json = (request.POST.get('items_scores_json') or '').strip()
    if raw_items_json and isinstance((attempt.result_detail or {}).get('items'), list):
        import json as _json
        try:
            overrides = _json.loads(raw_items_json)
        except ValueError:
            overrides = None
        if isinstance(overrides, dict):
            det = dict(attempt.result_detail or {})
            if attempt.score is not None and det.get('original_auto_score') is None:
                det['original_auto_score'] = str(attempt.score)
            updated_items = []
            new_correct = 0
            for idx, it in enumerate(det['items']):
                item_copy = dict(it) if isinstance(it, dict) else {'label': f'Câu {idx + 1}'}
                k = str(idx)
                if k in overrides:
                    try:
                        mx = float(item_copy.get('max_score', 1) or 0)
                        nv = max(0.0, min(mx if mx > 0 else 999.0, float(overrides[k])))
                        if abs(nv - float(item_copy.get('score', 0) or 0)) > 1e-6:
                            item_copy['teacher_adjusted'] = True
                        item_copy['score'] = round(nv, 2)
                        item_copy['is_correct'] = (nv >= mx * 0.999) if mx > 0 else (nv > 0)
                    except (TypeError, ValueError):
                        pass
                if item_copy.get('is_correct'):
                    new_correct += 1
                updated_items.append(item_copy)
            det['items'] = updated_items
            total_q = len(updated_items)
            if total_q > 0:
                det['correct_count'] = new_correct
                det['wrong_count'] = max(0, total_q - new_correct)
                det['total_questions'] = total_q
                det['accuracy_pct'] = round((new_correct / total_q) * 100)
            attempt.result_detail = det
            attempt.save(update_fields=['result_detail', 'updated_at'])

    member_decisions = None
    if not quick_all:
        member_decisions = {}
        for mem in attempt.task_group.memberships.all():
            pid = str(mem.profile_id)
            part_st = request.POST.get(f'mem_part_{pid}', 'present')
            pct = request.POST.get(f'mem_pct_{pid}', '100')
            indiv = (request.POST.get(f'mem_indiv_{pid}') or '').strip()
            excuse = request.POST.get(f'mem_excuse_{pid}') in ('1', 'on', 'true')
            note = (request.POST.get(f'mem_note_{pid}') or '').strip()
            member_decisions[mem.profile_id] = {
                'participation_status': part_st,
                'contribution_pct': pct,
                'individual_score': indiv if indiv != '' else None,
                'excuse_if_absent': excuse,
                'member_note': note,
            }

    ok, msg = approve_group_attempt_grades(
        attempt,
        group_score=group_score,
        group_feedback=group_feedback,
        member_decisions=member_decisions,
        acting_user=request.user,
    )
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)

    return redirect(request.POST.get('next') or reverse('lms:assignment_grade_split', args=[attempt.id]))
