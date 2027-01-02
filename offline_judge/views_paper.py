import os
import re
import shutil

from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views import View

from judge.models import Problem, Solution, Submission
from offline_judge.forms import INVALID_IO_FILENAME_RE, OfflineExamPaperForm
from offline_judge.mixins import (
    ExamPackageAccessMixin,
    get_accessible_exam_or_403,
    log_exam_package_event,
)
from offline_judge.models import (
    OfflineExamPackageLog,
    OfflineExamPaper,
    OfflineExamPaperDefaults,
    OfflineExamProblem,
)
from offline_judge.services.exam_packager import (
    build_exam_package,
    get_build_progress,
    purge_exam_packages,
    scan_exam_security,
    set_build_progress,
)
from offline_judge.tasks import build_exam_package_task


def _fmt_bytes(num_bytes: int) -> str:
    n = int(num_bytes or 0)
    if n < 1024:
        return f'{n} B'
    if n < 1024 * 1024:
        return f'{n / 1024:.1f} KB'
    return f'{n / (1024 * 1024):.2f} MB'


def _inspect_existing_artifacts(exam, paper):
    pkg_dir = os.path.realpath(exam.get_private_package_dir())

    def check_file(fname):
        if not fname:
            return {'exists': False, 'name': '', 'size': 0, 'size_label': '0 B'}
        cand = os.path.realpath(os.path.join(pkg_dir, os.path.basename(fname)))
        if cand.startswith(pkg_dir + os.sep) and os.path.isfile(cand):
            sz = os.path.getsize(cand)
            return {'exists': True, 'name': os.path.basename(fname), 'size': sz, 'size_label': _fmt_bytes(sz)}
        return {'exists': False, 'name': '', 'size': 0, 'size_label': '0 B'}

    return {
        'full_zip': check_file(paper.last_full_zip_name),
        'paper_zip': check_file(paper.last_paper_zip_name),
        'docx': check_file(paper.last_docx_name),
        'pdf': check_file(paper.last_pdf_name),
    }


class ExamPaperBuilderView(ExamPackageAccessMixin, View):
    template_name = 'offline_judge/paper_builder.html'

    def _render_page(self, request, exam, paper, paper_form):
        audit = scan_exam_security(exam)
        artifacts = _inspect_existing_artifacts(exam, paper)
        logs = list(
            OfflineExamPackageLog.objects.filter(exam=exam)
            .select_related('actor')
            .order_by('-created_at', '-id')[:25]
        )
        collaborators = list(exam.collaborators.order_by('username'))
        return render(
            request,
            self.template_name,
            {
                'title': _('Soạn đề & Đóng gói: %(name)s') % {'name': exam.name},
                'content_title': exam.name,
                'tab': 'paper',
                'exam': exam,
                'paper': paper,
                'paper_form': paper_form,
                'audit': audit,
                'artifacts': artifacts,
                'logs': logs,
                'collaborators': collaborators,
                'pandoc_available': bool(shutil.which('pandoc')),
                'libreoffice_available': bool(shutil.which('libreoffice') or shutil.which('soffice')),
                'progress': get_build_progress(exam.pk),
            },
        )

    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        paper, _created = OfflineExamPaper.objects.get_or_create(
            exam=exam,
            defaults=OfflineExamPaperDefaults.get_solo().to_paper_defaults(exam),
        )
        paper_form = OfflineExamPaperForm(instance=paper)
        return self._render_page(request, exam, paper, paper_form)

    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        paper, _created = OfflineExamPaper.objects.get_or_create(
            exam=exam,
            defaults=OfflineExamPaperDefaults.get_solo().to_paper_defaults(exam),
        )
        paper_form = OfflineExamPaperForm(request.POST, instance=paper)
        if not paper_form.is_valid():
            messages.error(request, _('Vui lòng kiểm tra lại các trường thông tin đề thi bị lỗi bên dưới.'))
            return self._render_page(request, exam, paper, paper_form)

        exam_problems = list(exam.exam_problems.select_related('problem').order_by('order', 'id'))
        prob_errors = []
        updated_eps = []
        seen_codes = set()

        for ep in exam_problems:
            prefix = f'ep_{ep.pk}_'
            new_code = (request.POST.get(prefix + 'custom_code') or '').strip()
            new_title = (request.POST.get(prefix + 'custom_title') or '').strip()
            new_inp = (request.POST.get(prefix + 'input_file') or '').strip()
            new_out = (request.POST.get(prefix + 'output_file') or '').strip()
            raw_pts = (request.POST.get(prefix + 'max_points') or '').strip()
            raw_tl = (request.POST.get(prefix + 'custom_time_limit') or '').strip()
            raw_ml = (request.POST.get(prefix + 'custom_memory_limit') or '').strip()
            raw_sub = (request.POST.get(prefix + 'solution_submission') or '').strip()

            if new_code and INVALID_IO_FILENAME_RE.search(new_code):
                prob_errors.append(f'Mã bài "{new_code}" chứa ký tự không hợp lệ.')
            if new_inp and INVALID_IO_FILENAME_RE.search(new_inp):
                prob_errors.append(f'Tên file Input "{new_inp}" chứa ký tự đường dẫn không hợp lệ.')
            if new_out and INVALID_IO_FILENAME_RE.search(new_out):
                prob_errors.append(f'Tên file Output "{new_out}" chứa ký tự đường dẫn không hợp lệ.')

            eff_code = (new_code or ep.problem.code).upper()
            if eff_code in seen_codes:
                prob_errors.append(f'Mã bài "{eff_code}" bị trùng giữa 2 bài trong đề.')
            seen_codes.add(eff_code)

            try:
                pts_val = float(raw_pts.replace(',', '.')) if raw_pts else ep.max_points
                if pts_val < 0:
                    raise ValueError()
            except ValueError:
                prob_errors.append(f'Điểm tối đa của bài {ep.problem.code} không hợp lệ.')
                pts_val = ep.max_points

            tl_val = None
            if raw_tl:
                try:
                    tl_val = float(raw_tl.replace(',', '.'))
                    if tl_val <= 0:
                        raise ValueError()
                except ValueError:
                    prob_errors.append(f'Thời gian hiển thị của bài {ep.problem.code} không hợp lệ.')

            ml_val = None
            if raw_ml:
                try:
                    ml_val = int(raw_ml)
                    if ml_val <= 0:
                        raise ValueError()
                except ValueError:
                    prob_errors.append(f'Bộ nhớ hiển thị (MB) của bài {ep.problem.code} không hợp lệ.')

            sub_obj = None
            if raw_sub.isdigit():
                sub_obj = Submission.objects.filter(
                    pk=int(raw_sub),
                    problem=ep.problem,
                    status='D',
                    result='AC',
                ).first()

            ep.custom_code = new_code
            ep.custom_title = new_title
            ep.input_file = new_inp
            ep.output_file = new_out
            ep.max_points = pts_val
            ep.custom_time_limit = tl_val
            ep.custom_memory_limit = ml_val
            ep.solution_submission = sub_obj
            updated_eps.append(ep)

        if prob_errors:
            for err in prob_errors:
                messages.error(request, err)
            return self._render_page(request, exam, paper, paper_form)

        with transaction.atomic():
            paper_form.save()
            for ep in updated_eps:
                ep.save(
                    update_fields=[
                        'custom_code',
                        'custom_title',
                        'input_file',
                        'output_file',
                        'max_points',
                        'custom_time_limit',
                        'custom_memory_limit',
                        'solution_submission',
                    ]
                )

        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_SAVE_PAPER,
            actor=request.user,
            request=request,
            detail=f'Cập nhật cấu hình đầu mục đề thi và {len(updated_eps)} bài tập.',
        )
        messages.success(request, _('Đã lưu cấu hình đầu mục đề thi & đồng bộ danh sách bài với Chấm bài Offline.'))
        return redirect('offline_judge:exam_paper', pk=exam.pk)


class ExamPaperBuildTriggerView(ExamPackageAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        paper, _created = OfflineExamPaper.objects.get_or_create(
            exam=exam,
            defaults=OfflineExamPaperDefaults.get_solo().to_paper_defaults(exam),
        )
        if not exam.exam_problems.exists():
            messages.error(request, _('Kỳ thi chưa có bài tập nào. Hãy vào tab Cấu hình để thêm bài trước khi đóng gói.'))
            return redirect('offline_judge:exam_paper', pk=exam.pk)

        zip_pwd = (request.POST.get('zip_password') or '').strip()
        zip_pwd_confirm = (request.POST.get('zip_password_confirm') or '').strip()
        if zip_pwd:
            if len(zip_pwd) < 4:
                messages.error(request, _('Mật khẩu mã hóa AES-256 phải có ít nhất 4 ký tự (hoặc để trống nếu không đặt mật khẩu).'))
                return redirect('offline_judge:exam_paper', pk=exam.pk)
            if zip_pwd != zip_pwd_confirm:
                messages.error(request, _('Xác nhận mật khẩu mã hóa ZIP không khớp.'))
                return redirect('offline_judge:exam_paper', pk=exam.pk)

        run_sync = request.POST.get('run_sync') == '1'

        set_build_progress(exam.pk, 2, 'Đang đưa yêu cầu đóng gói vào hàng đợi...')
        paper.last_build_status = OfflineExamPaper.BUILD_RUNNING
        paper.last_build_message = 'Đang đóng gói đề Word/PDF, Code chuẩn và Bộ test...'
        paper.save(update_fields=['last_build_status', 'last_build_message', 'updated_at'])

        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_BUILD_START,
            actor=request.user,
            request=request,
            detail=f'Khởi chạy đóng gói gói đề (mã hóa AES-256: {"Có" if zip_pwd else "Không"}).',
        )

        if run_sync:
            try:
                build_exam_package(exam.pk, actor_id=request.user.pk, zip_password=zip_pwd)
                messages.success(request, _('Đóng gói đề Word, PDF, Code chuẩn và Bộ test thành công!'))
            except Exception as exc:
                messages.error(request, _('Đóng gói thất bại: %(err)s') % {'err': exc})
            return redirect('offline_judge:exam_paper', pk=exam.pk)

        try:
            async_res = build_exam_package_task.delay(
                exam.pk,
                actor_id=request.user.pk,
                zip_password=zip_pwd,
            )
            paper.last_build_task_id = str(async_res.id or '')
            paper.save(update_fields=['last_build_task_id'])
            messages.info(request, _('Đã gửi tác vụ đóng gói gói đề chạy ngầm. Tiến độ sẽ tự cập nhật ngay bên dưới...'))
        except Exception:
            # Fallback to synchronous build if Celery broker is unreachable
            try:
                build_exam_package(exam.pk, actor_id=request.user.pk, zip_password=zip_pwd)
                messages.success(request, _('Đóng gói đề Word, PDF, Code chuẩn và Bộ test thành công!'))
            except Exception as exc:
                messages.error(request, _('Đóng gói thất bại: %(err)s') % {'err': exc})

        return redirect('offline_judge:exam_paper', pk=exam.pk)


class ExamPaperApplyDefaultsView(ExamPackageAccessMixin, View):
    """Apply backend OfflineExamPaperDefaults to this exam paper in one click."""

    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        defaults = OfflineExamPaperDefaults.get_solo().to_paper_defaults(exam)
        paper, _created = OfflineExamPaper.objects.get_or_create(exam=exam, defaults=defaults)
        for field_name, val in defaults.items():
            setattr(paper, field_name, val)
        paper.save(update_fields=list(defaults.keys()) + ['updated_at'])
        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_SAVE_PAPER,
            actor=request.user,
            request=request,
            detail='Áp dụng mẫu đầu mục & tùy chọn mặc định từ cấu hình Backend.',
        )
        messages.success(request, _('Đã áp dụng mẫu đầu mục & tùy chọn mặc định từ Backend cho đề thi này.'))
        return redirect('offline_judge:exam_paper', pk=exam.pk)


class ExamPaperBuildProgressAjaxView(ExamPackageAccessMixin, View):
    def get(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        paper = OfflineExamPaper.objects.filter(exam=exam).first()
        prog = get_build_progress(exam.pk) or {}
        artifacts = _inspect_existing_artifacts(exam, paper) if paper else {}

        db_status = paper.last_build_status if paper else OfflineExamPaper.BUILD_IDLE
        if db_status in (OfflineExamPaper.BUILD_SUCCESS, OfflineExamPaper.BUILD_FAILED):
            status = db_status
            percent = 100
            stage = 'Hoàn tất đóng gói! Đang tải lại...' if db_status == OfflineExamPaper.BUILD_SUCCESS else 'Đóng gói thất bại'
            message = paper.last_build_message if paper else ''
        else:
            status = prog.get('status') or db_status
            percent = prog.get('percent', 100 if status in ('SUCCESS', 'FAILED') else 2)
            stage = prog.get('stage') or (paper.last_build_message if paper else 'Đang đóng gói...')
            message = prog.get('message') or (paper.last_build_message if paper else '')

        resp = JsonResponse({
            'ok': True,
            'status': status,
            'percent': percent,
            'stage': stage,
            'message': message,
            'encrypted': bool(paper.last_full_zip_encrypted) if paper else False,
            'pdf_engine': paper.last_pdf_engine if paper else '',
            'artifacts': artifacts,
        })
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        resp['Pragma'] = 'no-cache'
        return resp


class ExamPaperDownloadView(ExamPackageAccessMixin, View):
    ARTIFACT_MAP = {
        'full_zip': ('last_full_zip_name', OfflineExamPackageLog.ACT_DL_FULL_ZIP, 'application/zip'),
        'paper_zip': ('last_paper_zip_name', OfflineExamPackageLog.ACT_DL_PAPER_ZIP, 'application/zip'),
        'docx': (
            'last_docx_name',
            OfflineExamPackageLog.ACT_DL_DOCX,
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        ),
        'pdf': ('last_pdf_name', OfflineExamPackageLog.ACT_DL_PDF, 'application/pdf'),
    }

    def get(self, request, pk, artifact):
        exam = get_accessible_exam_or_403(request, pk)
        if artifact not in self.ARTIFACT_MAP:
            raise Http404('Loại tệp không hợp lệ.')
        paper = get_object_or_404(OfflineExamPaper, exam=exam)
        field_name, audit_action, content_type = self.ARTIFACT_MAP[artifact]
        fname = os.path.basename(getattr(paper, field_name) or '')
        if not fname:
            messages.error(request, _('Chưa có file gói đề trên server (hoặc đã bị xóa để bảo mật). Hãy bấm Đóng gói lại.'))
            return redirect('offline_judge:exam_paper', pk=exam.pk)

        pkg_dir = os.path.realpath(exam.get_private_package_dir())
        filepath = os.path.realpath(os.path.join(pkg_dir, fname))
        if not filepath.startswith(pkg_dir + os.sep) or not os.path.isfile(filepath):
            messages.error(request, _('File gói đề không còn tồn tại trên server. Hãy bấm Đóng gói lại.'))
            return redirect('offline_judge:exam_paper', pk=exam.pk)

        log_exam_package_event(
            exam=exam,
            action=audit_action,
            actor=request.user,
            request=request,
            detail=f'Tải xuống {fname} ({_fmt_bytes(os.path.getsize(filepath))}).',
        )

        resp = FileResponse(open(filepath, 'rb'), as_attachment=True, filename=fname, content_type=content_type)
        resp['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
        resp['Pragma'] = 'no-cache'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp


class ExamHideProblemsView(ExamPackageAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        prob_ids = list(exam.exam_problems.values_list('problem_id', flat=True))
        hidden_probs = Problem.objects.filter(id__in=prob_ids, is_public=True).update(is_public=False)
        hidden_sols = Solution.objects.filter(problem_id__in=prob_ids, is_public=True).update(is_public=False)

        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_HIDE_PROBLEMS,
            actor=request.user,
            request=request,
            detail=f'Đã chuyển {hidden_probs} bài tập và {hidden_sols} lời giải sang chế độ Ẩn (is_public=False).',
        )
        messages.success(
            request,
            _('Đã ẩn %(p)d bài tập và %(s)d lời giải công khai trên CSOJ để chống lộ đề.')
            % {'p': hidden_probs, 's': hidden_sols},
        )
        return redirect('offline_judge:exam_paper', pk=exam.pk)


class ExamPurgePackageView(ExamPackageAccessMixin, View):
    def post(self, request, pk):
        exam = get_accessible_exam_or_403(request, pk)
        existed = purge_exam_packages(exam)
        log_exam_package_event(
            exam=exam,
            action=OfflineExamPackageLog.ACT_PURGE_FILES,
            actor=request.user,
            request=request,
            detail='Đã xóa toàn bộ file gói đề (DOCX/PDF/ZIP) khỏi thư mục bảo mật trên server.',
        )
        if existed:
            messages.success(request, _('Đã xóa toàn bộ file gói đề (Word, PDF, ZIP) khỏi ổ cứng server.'))
        else:
            messages.info(request, _('Không có file gói đề nào đang lưu trên server.'))
        return redirect('offline_judge:exam_paper', pk=exam.pk)


class ExamAcSourcePreviewView(ExamPackageAccessMixin, View):
    def get(self, request, pk, sub_id):
        exam = get_accessible_exam_or_403(request, pk)
        prob_ids = list(exam.exam_problems.values_list('problem_id', flat=True))
        sub = get_object_or_404(
            Submission.objects.select_related('user__user', 'language', 'source', 'problem'),
            pk=sub_id,
            problem_id__in=prob_ids,
            status='D',
            result='AC',
        )
        return JsonResponse({
            'ok': True,
            'id': sub.id,
            'problem': sub.problem.code,
            'username': sub.user.username,
            'is_staff': bool(sub.user.user.is_staff or sub.user.user.is_superuser),
            'language': sub.language.key,
            'time': f'{sub.time:.3f}s' if sub.time is not None else '—',
            'source': sub.source.source if hasattr(sub, 'source') else '',
        })
