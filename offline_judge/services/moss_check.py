import logging
import re
import time
import unicodedata

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from moss import MOSS

from offline_judge.models import (
    OfflineExam,
    OfflineExamMossResult,
    OfflineExamPackageLog,
    OfflineSubmission,
)
from offline_judge.services.progress_store import (
    delete_shared_progress,
    get_shared_progress,
    set_shared_progress,
)

logger = logging.getLogger('offline_judge.moss')

MOSS_PROGRESS_TTL = 3600
SAFE_LABEL_RE = re.compile(r'[^A-Za-z0-9._-]+')


def moss_progress_cache_key(exam_id: int) -> str:
    return f'offline_judge:moss_progress:{exam_id}'


def set_moss_progress(exam_id: int, percent: int, stage: str, status: str = 'RUNNING', message: str = ''):
    return set_shared_progress(
        moss_progress_cache_key(exam_id),
        percent=percent,
        stage=stage,
        status=status,
        message=message,
        ttl=MOSS_PROGRESS_TTL,
    )


def get_moss_progress(exam_id: int):
    return get_shared_progress(moss_progress_cache_key(exam_id))


def clear_moss_progress(exam_id: int):
    delete_shared_progress(moss_progress_cache_key(exam_id))


def resolve_moss_language_group(language) -> str:
    """Map a judge.Language instance to one of OfflineExamMossResult.LANG_MAPPING group names, or ''."""
    if language is None:
        return ''
    cn = (getattr(language, 'common_name', '') or '').strip().lower()
    key = (getattr(language, 'key', '') or '').strip().upper()

    if cn == 'c++' or key.startswith('CPP') or key.startswith('CLANGPP'):
        return 'C++'
    if cn == 'c' or key in ('C', 'C11', 'C99', 'C17', 'C23') or key.startswith('CLANG') and 'PP' not in key:
        return 'C'
    if cn == 'python' or key.startswith('PY'):
        return 'Python'
    if cn == 'pascal' or key.startswith('PAS') or key.startswith('FPC'):
        return 'Pascal'
    if cn == 'java' or key.startswith('JAVA'):
        return 'Java'
    return ''


def _sanitize_moss_label(raw: str, fallback: str = 'student') -> str:
    s = (raw or '').strip().replace('đ', 'd').replace('Đ', 'D')
    s = unicodedata.normalize('NFD', s)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Mn')
    s = SAFE_LABEL_RE.sub('_', s).strip('._-')
    return (s or fallback)[:64]


def _build_student_label(sub: OfflineSubmission, anonymize_names: bool = True) -> str:
    stu = sub.student
    base = (stu.exam_code or stu.student_code or stu.folder_name or f'stu_{stu.pk}').strip()
    if not anonymize_names and stu.full_name and stu.full_name.strip():
        raw_label = f'{base}_{stu.full_name.strip()}'
    else:
        raw_label = base
    ext = ''
    if sub.original_filename and '.' in sub.original_filename:
        ext = '.' + sub.original_filename.rsplit('.', 1)[-1].lower()
        ext = re.sub(r'[^a-z0-9.]', '', ext)[:10]
    return _sanitize_moss_label(raw_label, fallback=f'stu_{stu.pk}') + ext


def run_offline_moss(
    exam_id: int,
    actor_id=None,
    sensitivity: int = 10,
    only_positive_score: bool = False,
    anonymize_names: bool = True,
    exam_problem_id=None,
):
    """
    Submit active matched offline submissions per (problem, language_group) to Stanford MOSS
    and store resulting report URLs in OfflineExamMossResult.
    """
    from django.contrib.auth import get_user_model

    moss_api_key = getattr(settings, 'MOSS_API_KEY', None)
    if moss_api_key is None or str(moss_api_key).strip() == '':
        msg = 'Chưa cấu hình MOSS_API_KEY trong local_settings.py.'
        set_moss_progress(exam_id, 100, 'Lỗi cấu hình', status='FAILED', message=msg)
        raise RuntimeError(msg)

    try:
        moss_user_id = int(moss_api_key)
    except (TypeError, ValueError):
        msg = 'MOSS_API_KEY phải là số nguyên (userid từ Stanford).'
        set_moss_progress(exam_id, 100, 'Lỗi cấu hình', status='FAILED', message=msg)
        raise RuntimeError(msg)

    User = get_user_model()
    exam = OfflineExam.objects.get(pk=exam_id)
    actor = User.objects.filter(pk=actor_id).first() if actor_id else None

    sensitivity = max(2, min(500, int(sensitivity or 10)))

    ep_qs = exam.exam_problems.select_related('problem').order_by('order', 'id')
    if exam_problem_id:
        ep_qs = ep_qs.filter(pk=int(exam_problem_id))
    exam_problems = list(ep_qs)

    if not exam_problems:
        msg = 'Kỳ thi chưa có bài tập nào để quét MOSS.'
        set_moss_progress(exam_id, 100, 'Hoàn tất', status='FAILED', message=msg)
        return {'total_pairs': 0, 'reports_created': 0, 'errors': 1}

    lang_mapping = OfflineExamMossResult.LANG_MAPPING
    total_steps = len(exam_problems) * len(lang_mapping)
    done_steps = 0
    reports_created = 0
    error_count = 0

    set_moss_progress(exam_id, 3, f'Chuẩn bị quét MOSS cho {len(exam_problems)} bài...')

    moss_host = getattr(settings, 'MOSS_HOST', 'moss.stanford.edu')
    moss_port = int(getattr(settings, 'MOSS_PORT', 7690))

    new_results = []

    for ep in exam_problems:
        # Fetch active matched submissions for this problem
        sub_qs = (
            OfflineSubmission.objects.filter(
                exam=exam,
                exam_problem=ep,
                is_active=True,
                match_status=OfflineSubmission.MATCH_MATCHED,
                language__isnull=False,
            )
            .exclude(source_code='')
            .select_related('student', 'language')
            .order_by('-score', 'id')
        )
        if only_positive_score:
            sub_qs = sub_qs.filter(score__gt=0)

        grouped_subs = {lg: [] for lg, _ in lang_mapping}
        seen_student_per_lang = {lg: set() for lg, _ in lang_mapping}

        for sub in sub_qs:
            lg = resolve_moss_language_group(sub.language)
            if not lg or lg not in grouped_subs:
                continue
            if sub.student_id in seen_student_per_lang[lg]:
                continue
            code = (sub.source_code or '').strip()
            if not code:
                continue
            seen_student_per_lang[lg].add(sub.student_id)
            grouped_subs[lg].append(sub)

        for lang_group, moss_lang in lang_mapping:
            done_steps += 1
            pct = 5 + int((done_steps - 1) / max(1, total_steps) * 90)
            subs = grouped_subs[lang_group]

            res = OfflineExamMossResult(
                exam=exam,
                exam_problem=ep,
                language_group=lang_group,
                submission_count=len(subs),
                triggered_by=actor,
            )

            if len(subs) >= 2:
                set_moss_progress(
                    exam_id,
                    pct,
                    f'Đang gửi MOSS: {ep.effective_code_upper} ({lang_group}, {len(subs)} bài)...',
                )
                try:
                    comment = _sanitize_moss_label(
                        f'{exam.name}_{ep.effective_code_upper}_{lang_group}',
                        fallback=f'exam_{exam.pk}_{ep.effective_code_upper}',
                    )
                    moss_call = MOSS(
                        moss_user_id,
                        language=moss_lang,
                        sensitivity=sensitivity,
                        matching_file_limit=200,
                        comment=comment,
                        moss_host=moss_host,
                        moss_port=moss_port,
                    )
                    used_labels = set()
                    for sub in subs:
                        lbl = _build_student_label(sub, anonymize_names=anonymize_names)
                        if lbl in used_labels:
                            lbl = f'{lbl}_{sub.student_id}'
                        used_labels.add(lbl)
                        moss_call.add_file_from_memory(lbl, (sub.source_code or '').encode('utf-8'))

                    url = moss_call.process()
                    res.url = url or ''
                    if res.url:
                        reports_created += 1
                except Exception as exc:
                    error_count += 1
                    res.error_message = str(exc)[:480]
                    logger.exception(
                        'Error running offline MOSS for exam=%s problem=%s lang=%s',
                        exam.pk,
                        ep.effective_code_upper,
                        lang_group,
                    )

            new_results.append(res)

    with transaction.atomic():
        del_qs = OfflineExamMossResult.objects.filter(exam=exam)
        if exam_problem_id:
            del_qs = del_qs.filter(exam_problem_id=int(exam_problem_id))
        del_qs.delete()
        OfflineExamMossResult.objects.bulk_create(new_results)

    summary = (
        f'Hoàn tất kiểm tra MOSS cho {len(exam_problems)} bài: '
        f'tạo được {reports_created} báo cáo'
        + (f', {error_count} lỗi.' if error_count else '.')
    )
    OfflineExamPackageLog.objects.create(
        exam=exam,
        action=OfflineExamPackageLog.ACT_RUN_MOSS,
        actor=actor,
        detail=f'{summary} (m={sensitivity}, điểm>0={"Có" if only_positive_score else "Không"}, ẩn danh={"Có" if anonymize_names else "Không"})',
    )
    set_moss_progress(
        exam_id,
        100,
        'Hoàn tất kiểm tra MOSS!',
        status='FAILED' if (error_count and reports_created == 0) else 'SUCCESS',
        message=summary,
    )
    return {
        'total_pairs': len(new_results),
        'reports_created': reports_created,
        'errors': error_count,
        'summary': summary,
    }
