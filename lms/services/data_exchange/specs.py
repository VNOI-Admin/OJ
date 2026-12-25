"""Built-in Data Exchange specs covering all LMS catalogs, content banks, classrooms & open scores."""

from decimal import Decimal
import json
import re

from django.db.models import Count, Q
from django.utils import timezone

from lms.models import (
    Classroom,
    Department,
    OpenAccessShare,
    OpenSubmission,
    Question,
    Quiz,
    Resource,
    ResourceTag,
    Rubric,
    RubricCriterion,
    Subject,
    Topic,
)
from lms.permissions import (
    can_manage_official_catalog,
    get_profile,
    get_user_department_ids,
    is_lms_admin,
    is_lms_teacher,
    visible_questions_queryset,
    visible_quizzes_queryset,
    visible_resources_queryset,
    visible_topics_queryset,
)
from lms.services.catalogs import find_or_create_tag_smart, find_or_create_topic_smart
from lms.services.data_exchange.base import BaseDataExchangeSpec, FieldSpec
from lms.services.data_exchange.registry import register_exchange_spec
from lms.services.open_access import deduplicate_open_submissions, filter_open_submissions


# ===========================================================================
# 1. SUBJECTS (Môn học chuẩn Trường)
# ===========================================================================

@register_exchange_spec
class SubjectExchangeSpec(BaseDataExchangeSpec):
    slug = 'subjects'
    label = 'Danh mục Môn học'
    group = 'catalog'
    icon = 'fa-book'
    description = 'Quản lý danh mục Môn học chuẩn cấp Trường/Hệ thống.'
    ai_prompt_hint = 'Mã môn viết hoa không dấu (VD: TIN, TOAN, LY, HOA, ANH, VAN, SINH, SU, DIA).'
    back_url_name = 'lms:organization_hub'
    fields = [
        FieldSpec('code', 'Mã môn', required=True, example='TIN', description='Mã viết hoa không dấu duy nhất', width=14),
        FieldSpec('name', 'Tên môn học', required=True, example='Tin học', width=24),
        FieldSpec('icon', 'Icon FontAwesome', default='fa-book', example='fa-laptop', width=16),
        FieldSpec('color', 'Màu nhãn (HEX)', default='#2563eb', example='#2563eb', width=14),
        FieldSpec('order', 'Thứ tự', field_type='int', default=0, example=1, width=10),
        FieldSpec('is_active', 'Đang bật', field_type='bool', default=True, example=True, width=12),
    ]

    def can_import(self, user, context=None):
        return is_lms_admin(user)

    def get_queryset(self, user, params=None, context=None):
        qs = Subject.objects.all().order_by('order', 'name')
        q = ((params or {}).get('q') or '').strip()
        if q:
            qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q))
        active = ((params or {}).get('active') or '').strip()
        if active == '1':
            qs = qs.filter(is_active=True)
        elif active == '0':
            qs = qs.filter(is_active=False)
        return qs

    def serialize_row(self, obj):
        return {
            'code': obj.code,
            'name': obj.name,
            'icon': obj.icon,
            'color': obj.color,
            'order': obj.order,
            'is_active': obj.is_active,
        }

    def import_row(self, row, user, context=None, update_existing=True):
        code = row['code'].upper().replace(' ', '')[:32]
        existing = Subject.objects.filter(code__iexact=code).first()
        if existing:
            if not update_existing:
                return 'skipped', existing, 'Đã tồn tại'
            existing.name = row['name']
            existing.icon = row['icon'] or existing.icon
            existing.color = row['color'] or existing.color
            existing.order = row['order']
            existing.is_active = row['is_active']
            existing.save()
            return 'updated', existing, 'Đã cập nhật'
        obj = Subject.objects.create(
            code=code,
            name=row['name'],
            icon=row['icon'] or 'fa-book',
            color=row['color'] or '#2563eb',
            order=row['order'],
            is_active=row['is_active'],
        )
        return 'created', obj, 'Đã tạo mới'


# ===========================================================================
# 2. DEPARTMENTS (Tổ chuyên môn)
# ===========================================================================

@register_exchange_spec
class DepartmentExchangeSpec(BaseDataExchangeSpec):
    slug = 'departments'
    label = 'Danh mục Tổ chuyên môn'
    group = 'catalog'
    icon = 'fa-users'
    description = 'Quản lý các Tổ chuyên môn và các môn học phụ trách.'
    ai_prompt_hint = 'subject_codes là danh sách mã môn học phụ trách (cách nhau dấu phẩy, VD: "TIN, TOAN").'
    back_url_name = 'lms:organization_hub'
    fields = [
        FieldSpec('name', 'Tên Tổ chuyên môn', required=True, example='Tổ Tin học - Công nghệ', width=28),
        FieldSpec('description', 'Mô tả', default='', example='Phụ trách giảng dạy Tin học & STEM', width=32),
        FieldSpec('subject_codes', 'Mã các môn phụ trách', field_type='list', default=[], example=['TIN'], width=22),
        FieldSpec('is_active', 'Đang hoạt động', field_type='bool', default=True, example=True, width=14),
        FieldSpec('member_count', 'Số giáo viên', export_only=True, width=14),
    ]

    def can_import(self, user, context=None):
        return is_lms_admin(user)

    def get_queryset(self, user, params=None, context=None):
        qs = Department.objects.prefetch_related('subjects', 'memberships').annotate(
            mem_cnt=Count('memberships', distinct=True),
        ).order_by('name')
        q = ((params or {}).get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(description__icontains=q))
        return qs

    def serialize_row(self, obj):
        return {
            'name': obj.name,
            'description': obj.description,
            'subject_codes': ', '.join(s.code for s in obj.subjects.all()),
            'is_active': obj.is_active,
            'member_count': getattr(obj, 'mem_cnt', obj.memberships.count()),
        }

    def import_row(self, row, user, context=None, update_existing=True):
        existing = Department.objects.filter(name__iexact=row['name']).first()
        subj_codes = [c.upper() for c in (row.get('subject_codes') or [])]
        subjs = list(Subject.objects.filter(code__in=subj_codes)) if subj_codes else []
        if existing:
            if not update_existing:
                return 'skipped', existing, 'Đã tồn tại'
            existing.description = row['description']
            existing.is_active = row['is_active']
            existing.save()
            if subjs:
                existing.subjects.set(subjs)
            return 'updated', existing, 'Đã cập nhật'
        obj = Department.objects.create(
            name=row['name'],
            description=row['description'],
            is_active=row['is_active'],
        )
        if subjs:
            obj.subjects.set(subjs)
        return 'created', obj, 'Đã tạo mới'


# ===========================================================================
# 3. TOPICS (Chủ đề / Chương CT 2018 — Chuẩn Trường & Cá nhân GV)
# ===========================================================================

@register_exchange_spec
class TopicExchangeSpec(BaseDataExchangeSpec):
    slug = 'topics'
    label = 'Danh mục Chủ đề (Topic CT 2018)'
    group = 'catalog'
    icon = 'fa-sitemap'
    description = 'Nhập/xuất chủ đề theo Môn học & Khối lớp (tự đối chiếu tránh trùng giữa chuẩn Trường/Tổ và Cá nhân GV).'
    ai_prompt_hint = (
        'subject_code phải khớp mã môn có sẵn (VD: TIN, TOAN). grade_level là 0 (chung) hoặc 10, 11, 12. '
        'scope là "official" hoặc "personal". Mã chủ đề (code) phải DUY NHẤT trong cùng một môn học '
        '(nếu nhiều khối có cùng ký hiệu A.1 thì gắn tiền tố khối phía trước, VD: K10_A.1, K11_A.1, K12_A.1).'
    )
    back_url_name = 'lms:organization_hub'
    fields = [
        FieldSpec('subject_code', 'Mã môn', required=True, example='TIN', description='Mã môn học (VD: TIN)', width=12),
        FieldSpec('grade_level', 'Khối lớp', field_type='int', default=0, example=10, description='0=Chung, 10/11/12', width=10),
        FieldSpec('code', 'Mã chủ đề', default='', example='A', description='VD: A, B, C, FCS', width=12),
        FieldSpec('name', 'Tên chủ đề', required=True, example='Máy tính và xã hội tri thức', width=34),
        FieldSpec('scope', 'Phạm vi', field_type='choice', choices=['official', 'personal'], default='personal', example='official', width=14),
        FieldSpec('order', 'Thứ tự', field_type='int', default=0, example=1, width=10),
        FieldSpec('description', 'Mô tả ngắn', default='', example='Chủ đề A - Tin học 10 CT 2018', width=28),
    ]

    def get_queryset(self, user, params=None, context=None):
        qs = visible_topics_queryset(user).select_related('subject', 'owner__user', 'department')
        p = params or {}
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(description__icontains=q))
        subj = (p.get('subject') or '').strip()
        if subj.isdigit():
            qs = qs.filter(subject_id=int(subj))
        grade = (p.get('grade') or '').strip()
        if grade.isdigit():
            qs = qs.filter(grade_level=int(grade))
        scope = (p.get('scope') or '').strip()
        if scope in ('official', 'personal'):
            qs = qs.filter(scope=scope)
        return qs.order_by('scope', 'subject__order', 'grade_level', 'order', 'name')

    def serialize_row(self, obj):
        return {
            'subject_code': obj.subject.code if obj.subject_id else '',
            'grade_level': obj.grade_level,
            'code': obj.code,
            'name': obj.name,
            'scope': obj.scope,
            'order': obj.order,
            'description': obj.description,
        }

    def import_row(self, row, user, context=None, update_existing=True):
        subj = Subject.objects.filter(
            Q(code__iexact=row['subject_code']) | Q(name__iexact=row['subject_code'])
        ).first()
        if not subj:
            raise ValueError(f'Không tìm thấy môn học "{row["subject_code"]}". Hãy tạo môn học trước.')
        req_scope = row['scope'] if can_manage_official_catalog(user) else 'personal'
        res = find_or_create_topic_smart(
            user,
            subject=subj,
            name=row['name'],
            grade_level=int(row['grade_level'] or 0),
            code=row['code'],
            requested_scope=req_scope,
            description=row['description'],
            order=int(row['order'] or 0),
        )
        if res['created']:
            return 'created', res['topic'], res['message']
        if update_existing and not res['reused_official']:
            t = res['topic']
            new_code = (row['code'] or '').strip().upper()
            if new_code and new_code != t.code:
                if not Topic.objects.filter(subject=subj, code__iexact=new_code).exclude(pk=t.pk).exists():
                    t.code = new_code
            t.name = row['name'] or t.name
            t.description = row['description'] or t.description
            t.order = int(row['order'] or t.order)
            t.save()
            return 'updated', t, 'Đã cập nhật'
        return 'skipped', res['topic'], res['message']


# ===========================================================================
# 4. TAGS (Thẻ phân loại)
# ===========================================================================

@register_exchange_spec
class TagExchangeSpec(BaseDataExchangeSpec):
    slug = 'tags'
    label = 'Danh mục Thẻ (Tags)'
    group = 'catalog'
    icon = 'fa-tags'
    description = 'Quản lý các thẻ gắn cho Học liệu và Ngân hàng câu hỏi.'
    ai_prompt_hint = 'category chỉ chọn trong ["general", "topic", "grade", "level"].'
    back_url_name = 'lms:organization_hub'
    fields = [
        FieldSpec('name', 'Tên thẻ', required=True, example='CT2018', width=24),
        FieldSpec('category', 'Nhóm thẻ', field_type='choice', choices=['general', 'topic', 'grade', 'level'], default='general', example='topic', width=14),
        FieldSpec('is_official', 'Thẻ chuẩn Trường', field_type='bool', default=False, example=True, width=16),
    ]

    def get_queryset(self, user, params=None, context=None):
        qs = ResourceTag.objects.all().order_by('-is_official', 'category', 'name')
        p = params or {}
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(name__icontains=q)
        cat = (p.get('category') or '').strip()
        if cat:
            qs = qs.filter(category=cat)
        return qs

    def serialize_row(self, obj):
        return {
            'name': obj.name,
            'category': obj.category,
            'is_official': obj.is_official,
        }

    def import_row(self, row, user, context=None, update_existing=True):
        req_official = bool(row['is_official']) and can_manage_official_catalog(user)
        res = find_or_create_tag_smart(
            user,
            name=row['name'],
            category=row['category'],
            requested_official=req_official,
        )
        if res['created']:
            return 'created', res['tag'], res['message']
        if update_existing and can_manage_official_catalog(user):
            tg = res['tag']
            tg.category = row['category']
            if req_official:
                tg.is_official = True
            tg.save()
            return 'updated', tg, 'Đã cập nhật'
        return 'skipped', res['tag'], res['message']


# ===========================================================================
# 5. RUBRICS (Bảng tiêu chí đánh giá & Chấm chéo)
# ===========================================================================

@register_exchange_spec
class RubricExchangeSpec(BaseDataExchangeSpec):
    slug = 'rubrics'
    label = 'Danh mục Rubric (Bảng tiêu chí)'
    group = 'assessment'
    icon = 'fa-list-alt'
    description = 'Nhập/xuất Rubric kèm các tiêu chí đánh giá chi tiết.'
    ai_prompt_hint = (
        'criteria là mảng JSON các tiêu chí ma trận 2 chiều, mỗi tiêu chí gồm title, max_points, description '
        'và levels (4 mức: L4 Xuất sắc 100%, L3 Khá 75%, L2 Đạt 50%, L1 Chưa đạt 25% kèm mô tả desc cụ thể từng ô). '
        'Trong Excel có thể nhập gọn "Tiêu chí 1:4 | Tiêu chí 2:3 | Tiêu chí 3:3" (hệ thống tự sinh 4 mức quy đổi điểm).'
    )
    back_url_name = 'lms:rubric_list'
    fields = [
        FieldSpec('title', 'Tên Rubric', required=True, example='Rubric chấm Dự án Web Tin 12', width=28),
        FieldSpec('subject_code', 'Mã môn', default='', example='TIN', width=12),
        FieldSpec('share_scope', 'Phạm vi chia sẻ', field_type='choice', choices=['private', 'department', 'public_teachers'], default='private', example='public_teachers', width=16),
        FieldSpec('description', 'Mô tả', default='', example='Đánh giá sản phẩm nhóm cuối học kỳ', width=26),
        FieldSpec(
            'criteria',
            'Các tiêu chí đánh giá',
            field_type='any',
            default=[],
            example=[
                {'title': 'Đúng yêu cầu chức năng', 'max_points': 4, 'description': 'Chạy đúng toàn bộ chức năng'},
                {'title': 'Giao diện & Trải nghiệm', 'max_points': 3, 'description': 'Bố cục rõ ràng, dùng được trên điện thoại'},
                {'title': 'Trình bày & Mã nguồn sạch', 'max_points': 3, 'description': 'Code dễ đọc, thuyết trình tự tin'},
            ],
            description='JSON mảng tiêu chí hoặc chuỗi "Tiêu chí A:4 | Tiêu chí B:6"',
            width=42,
        ),
        FieldSpec('total_points', 'Tổng điểm', export_only=True, width=12),
    ]

    def get_queryset(self, user, params=None, context=None):
        if user.is_superuser:
            qs = Rubric.objects.all()
        else:
            profile = get_profile(user)
            dept_ids = get_user_department_ids(user)
            q = Q(owner=profile) | Q(share_scope='public_teachers')
            if dept_ids:
                q |= Q(share_scope='department', shared_departments__id__in=dept_ids)
            qs = Rubric.objects.filter(q).distinct()
        qs = qs.select_related('subject', 'owner__user').prefetch_related('criteria')
        p = params or {}
        kw = (p.get('q') or '').strip()
        if kw:
            qs = qs.filter(Q(title__icontains=kw) | Q(description__icontains=kw))
        subj = (p.get('subject') or '').strip()
        if subj.isdigit():
            qs = qs.filter(subject_id=int(subj))
        scope = (p.get('scope') or '').strip()
        if scope:
            qs = qs.filter(share_scope=scope)
        return qs.order_by('-id')

    def serialize_row(self, obj):
        crits = list(obj.criteria.all().order_by('order', 'id'))
        crit_text = ' | '.join(f'{c.title}:{c.max_points}' for c in crits)
        return {
            'title': obj.title,
            'subject_code': obj.subject.code if obj.subject_id else '',
            'share_scope': obj.share_scope,
            'description': obj.description,
            'criteria': crit_text,
            'total_points': str(sum((c.max_points for c in crits), Decimal('0.00'))),
        }

    def _parse_criteria(self, raw):
        if isinstance(raw, list):
            return raw
        if not raw:
            return []
        s = str(raw).strip()
        if s.startswith('['):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return parsed
            except ValueError:
                pass
        items = []
        for part in re.split(r'[|;\n]+', s):
            part = part.strip()
            if not part:
                continue
            if ':' in part:
                title, pts_raw = part.rsplit(':', 1)
                try:
                    pts = float(pts_raw.strip().replace(',', '.'))
                except ValueError:
                    pts = 2.0
                items.append({'title': title.strip(), 'max_points': pts, 'description': ''})
            else:
                items.append({'title': part, 'max_points': 2.0, 'description': ''})
        return items

    def import_row(self, row, user, context=None, update_existing=True):
        profile = get_profile(user)
        subj = None
        if row.get('subject_code'):
            subj = Subject.objects.filter(
                Q(code__iexact=row['subject_code']) | Q(name__iexact=row['subject_code'])
            ).first()
        existing = Rubric.objects.filter(owner=profile, title__iexact=row['title']).first()
        crit_list = self._parse_criteria(row.get('criteria'))
        from lms.services.rubric_matrix import build_default_levels_for_criterion

        def _create_criteria(rubric_obj):
            for idx, c in enumerate(crit_list):
                mp = Decimal(str(c.get('max_points', 2))).quantize(Decimal('0.01'))
                desc = str(c.get('description', ''))
                raw_lvs = c.get('levels') if isinstance(c.get('levels'), list) and c.get('levels') else build_default_levels_for_criterion(mp, base_desc=desc)
                RubricCriterion.objects.create(
                    rubric=rubric_obj,
                    title=str(c.get('title', f'Tiêu chí {idx + 1}'))[:200],
                    description=desc,
                    max_points=mp,
                    levels=raw_lvs,
                    order=idx,
                )

        if existing:
            if not update_existing:
                return 'skipped', existing, 'Đã tồn tại'
            existing.description = row['description']
            existing.subject = subj or existing.subject
            existing.share_scope = row['share_scope']
            existing.save()
            if crit_list:
                existing.criteria.all().delete()
                _create_criteria(existing)
            return 'updated', existing, 'Đã cập nhật'

        obj = Rubric.objects.create(
            title=row['title'][:255],
            description=row['description'],
            owner=profile,
            subject=subj,
            share_scope=row['share_scope'],
        )
        _create_criteria(obj)
        return 'created', obj, 'Đã tạo mới'


# ===========================================================================
# 6. QUESTIONS (Ngân hàng câu hỏi chuẩn CT 2018)
# ===========================================================================

@register_exchange_spec
class QuestionExchangeSpec(BaseDataExchangeSpec):
    slug = 'questions'
    label = 'Ngân hàng câu hỏi (Chuẩn CT 2018)'
    group = 'assessment'
    icon = 'fa-database'
    description = 'Xuất/Nhập 4 dạng câu hỏi CT 2018: MCQ (Dạng 1), Đúng/Sai 4 ý (Dạng 2), Trả lời ngắn (Dạng 3), Tự luận.'
    ai_prompt_hint = (
        'question_type chọn trong ["mcq", "true_false", "short_answer", "essay", "reading_passage", "cluster"]. '
        'cognitive_level chọn trong ["NB", "TH", "VD"]. '
        'stem, choices[*].text, statements[*].text, model_answer, grading_guide và explanation hỗ trợ Markdown chuẩn (**đậm**, *nghiêng*, ~~gạch ngang~~, `code`, bảng, ```code```) và LaTeX AMS ($...$, $$...$$, chuẩn hóa VNOJ ~...~ sang $...$, escape \\\\ trong JSON, tiền tệ \\\\$100); KHÔNG lặp tiền tố "A. "/"a) ", KHÔNG dùng thẻ HTML thô và KHÔNG dùng macro bị chặn (\\def, \\input, \\href{javascript:...}). Riêng accepted_answers giữ văn bản thuần không mở đầu bằng dấu = thừa. '
        'payload cho mcq: {"choices":[{"key":"A","text":"..."},{"key":"B","text":"..."},{"key":"C","text":"..."},{"key":"D","text":"..."}],"correct":"A"}; '
        'cho true_false: {"statements":[{"key":"a","text":"...","is_true":true},{"key":"b","text":"...","is_true":false},{"key":"c","text":"...","is_true":true},{"key":"d","text":"...","is_true":false}]}; '
        'cho short_answer: {"accepted_answers":["1024"],"case_sensitive":false}; '
        'cho essay: {"model_answer":"...","grading_guide":"..."}.'
    )
    back_url_name = 'lms:question_bank_list'
    fields = [
        FieldSpec('question_type', 'Dạng câu hỏi', required=True, field_type='choice', choices=['mcq', 'true_false', 'short_answer', 'essay', 'reading_passage', 'cluster'], default='mcq', example='mcq', width=16),
        FieldSpec('cognitive_level', 'Mức độ', field_type='choice', choices=['NB', 'TH', 'VD', 'VDC'], default='NB', example='NB', width=10),
        FieldSpec('subject_code', 'Mã môn', default='', example='TIN', width=10),
        FieldSpec('grade_level', 'Khối', field_type='int', default=0, example=10, width=8),
        FieldSpec('stem', 'Nội dung câu hỏi', required=True, example='1 Byte bằng bao nhiêu bit?', width=40),
        FieldSpec(
            'payload',
            'Phương án / Đáp án (JSON)',
            field_type='json',
            default={},
            example={
                'choices': [
                    {'key': 'A', 'text': '4 bit'},
                    {'key': 'B', 'text': '8 bit'},
                    {'key': 'C', 'text': '16 bit'},
                    {'key': 'D', 'text': '32 bit'},
                ],
                'correct': 'B',
            },
            width=36,
        ),
        FieldSpec('default_points', 'Điểm', field_type='decimal', default=Decimal('1.00'), example='0.25', width=10),
        FieldSpec('explanation', 'Lời giải chi tiết', default='', example='Theo chuẩn nhị phân, 1 Byte = 8 bit.', width=26),
        FieldSpec('tags', 'Thẻ', field_type='list', default=[], example=['CT2018', 'K10'], width=16),
    ]

    def get_queryset(self, user, params=None, context=None):
        qs = visible_questions_queryset(user).filter(is_archived=False).select_related(
            'subject', 'topic', 'owner__user',
        ).prefetch_related('tags')
        p = params or {}
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(stem__icontains=q) | Q(tags__name__icontains=q)).distinct()
        if (p.get('subject') or '').isdigit():
            qs = qs.filter(subject_id=int(p['subject']))
        if (p.get('topic') or '').isdigit():
            qs = qs.filter(topic_id=int(p['topic']))
        if (p.get('grade') or '').isdigit():
            qs = qs.filter(grade_level=int(p['grade']))
        if p.get('level'):
            qs = qs.filter(cognitive_level=p['level'])
        if p.get('type'):
            qs = qs.filter(question_type=p['type'])
        return qs.order_by('-id')

    def serialize_row(self, obj):
        return {
            'question_type': obj.question_type,
            'cognitive_level': obj.cognitive_level,
            'subject_code': obj.subject.code if obj.subject_id else '',
            'grade_level': obj.grade_level,
            'stem': obj.stem,
            'payload': obj.payload or {},
            'default_points': str(obj.default_points),
            'explanation': obj.explanation,
            'tags': ', '.join(t.name for t in obj.tags.all()),
        }

    def import_row(self, row, user, context=None, update_existing=True):
        profile = get_profile(user)
        subj = None
        if row.get('subject_code'):
            subj = Subject.objects.filter(
                Q(code__iexact=row['subject_code']) | Q(name__iexact=row['subject_code'])
            ).first()
        payload = row['payload'] if isinstance(row['payload'], dict) else {}
        obj = Question.objects.create(
            owner=profile,
            subject=subj,
            grade_level=int(row['grade_level'] or 0),
            question_type=row['question_type'],
            cognitive_level=row['cognitive_level'],
            stem=row['stem'],
            payload=payload,
            explanation=row['explanation'],
            default_points=row['default_points'] or Decimal('1.00'),
        )
        tag_objs = []
        for tname in (row.get('tags') or []):
            tg, _ = ResourceTag.objects.get_or_create(name=tname[:64])
            tag_objs.append(tg)
        if tag_objs:
            obj.tags.set(tag_objs)
        return 'created', obj, 'Đã tạo câu hỏi'


# ===========================================================================
# 7. RESOURCES (Kho học liệu gốc — Export & Import Embed/Assignment nhanh)
# ===========================================================================

@register_exchange_spec
class ResourceExchangeSpec(BaseDataExchangeSpec):
    slug = 'resources'
    label = 'Kho học liệu gốc'
    group = 'content'
    icon = 'fa-archive'
    description = 'Xuất danh mục Kho học liệu và nhập nhanh hàng loạt học liệu liên kết (embed_url) hoặc bài tập tự luận (assignment).'
    ai_prompt_hint = (
        'handler_code hỗ trợ nhập nhanh là "embed_url" (điền embed_url) hoặc "assignment" '
        '(điền description làm đề bài — hỗ trợ đầy đủ Markdown chuẩn & LaTeX $...$, không dùng thẻ HTML thô).'
    )
    back_url_name = 'lms:library_list'
    fields = [
        FieldSpec('title', 'Tiêu đề học liệu', required=True, example='Mô phỏng GeoGebra Đồ thị hàm số', width=32),
        FieldSpec('handler_code', 'Loại học liệu', field_type='choice', choices=['embed_url', 'assignment'], default='embed_url', example='embed_url', width=14),
        FieldSpec('subject_code', 'Mã môn', default='', example='TOAN', width=10),
        FieldSpec('grade_level', 'Khối', field_type='int', default=0, example=10, width=8),
        FieldSpec('share_scope', 'Phạm vi', field_type='choice', choices=['private', 'department', 'public_teachers'], default='private', example='department', width=14),
        FieldSpec('embed_url', 'Liên kết nhúng (embed_url)', default='', example='https://www.geogebra.org/calculator', width=30),
        FieldSpec('description', 'Mô tả / Đề bài', default='', example='Học sinh tương tác và rút ra nhận xét.', width=30),
        FieldSpec('tags', 'Thẻ', field_type='list', default=[], example=['GeoGebra', 'K10'], width=16),
        FieldSpec('owner_username', 'Tác giả', export_only=True, width=14),
        FieldSpec('version', 'Phiên bản', export_only=True, width=10),
    ]

    def get_queryset(self, user, params=None, context=None):
        qs = visible_resources_queryset(user).select_related('owner__user', 'subject', 'current_version').prefetch_related('tags')
        p = params or {}
        qs = qs.filter(is_archived=(p.get('archived') == '1'))
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q) | Q(tags__name__icontains=q)).distinct()
        if p.get('handler'):
            qs = qs.filter(handler_code=p['handler'])
        if (p.get('subject') or '').isdigit():
            qs = qs.filter(subject_id=int(p['subject']))
        if (p.get('grade') or '').isdigit():
            qs = qs.filter(grade_level=int(p['grade']))
        return qs.order_by('-updated_at')

    def serialize_row(self, obj):
        ver = obj.current_version
        return {
            'title': obj.title,
            'handler_code': obj.handler_code,
            'subject_code': obj.subject.code if obj.subject_id else '',
            'grade_level': obj.grade_level,
            'share_scope': obj.share_scope,
            'embed_url': (ver.payload or {}).get('embed_url', '') if ver else '',
            'description': obj.description,
            'tags': ', '.join(t.name for t in obj.tags.all()),
            'owner_username': obj.owner.user.username if obj.owner_id else '',
            'version': f'v{ver.version_number}' if ver else '-',
        }

    def import_row(self, row, user, context=None, update_existing=True):
        from lms.resources.registry import get_handler

        profile = get_profile(user)
        subj = None
        if row.get('subject_code'):
            subj = Subject.objects.filter(
                Q(code__iexact=row['subject_code']) | Q(name__iexact=row['subject_code'])
            ).first()
        handler_code = row['handler_code']
        handler = get_handler(handler_code)
        if not handler:
            raise ValueError(f'Loại học liệu "{handler_code}" không hợp lệ.')
        if handler_code == 'embed_url' and not (row.get('embed_url') or '').startswith(('http://', 'https://')):
            raise ValueError('Học liệu embed_url cần trường embed_url bắt đầu bằng http:// hoặc https://.')

        res = Resource.objects.create(
            title=row['title'][:255],
            description=row['description'],
            owner=profile,
            subject=subj,
            grade_level=int(row['grade_level'] or 0),
            handler_code=handler_code,
            share_scope=row['share_scope'],
        )
        if handler_code == 'embed_url':
            handler.on_save(res, {'embed_url': row['embed_url'], 'iframe_height': 620, 'allow_self_complete': True}, user=user)
        else:
            handler.on_save(res, {'prompt_body': row['description'] or row['title'], 'allow_text_answer': True, 'allow_link_url': True}, user=user)

        tag_objs = [ResourceTag.objects.get_or_create(name=t[:64])[0] for t in (row.get('tags') or [])]
        if tag_objs:
            res.tags.set(tag_objs)
        return 'created', res, 'Đã tạo học liệu'


# ===========================================================================
# 8. QUIZZES (Danh sách Đề kiểm tra)
# ===========================================================================

@register_exchange_spec
class QuizExchangeSpec(BaseDataExchangeSpec):
    slug = 'quizzes'
    label = 'Danh sách Đề kiểm tra (Quiz)'
    group = 'assessment'
    icon = 'fa-check-square-o'
    description = 'Xuất danh sách đề kiểm tra và nhập nhanh khung đề kiểm tra theo kế hoạch giảng dạy.'
    ai_prompt_hint = 'tf_scoring_mode chọn trong ["progressive", "equal", "custom_count", "per_statement"].'
    back_url_name = 'lms:quiz_list'
    fields = [
        FieldSpec('title', 'Tên đề kiểm tra', required=True, example='Kiểm tra 15 phút Chương 2 - Tin 10', width=32),
        FieldSpec('subject_code', 'Mã môn', default='', example='TIN', width=10),
        FieldSpec('grade_level', 'Khối', field_type='int', default=0, example=10, width=8),
        FieldSpec('tf_scoring_mode', 'Thang chấm Đ/S', field_type='choice', choices=['progressive', 'equal', 'custom_count', 'per_statement'], default='progressive', example='progressive', width=14),
        FieldSpec('shuffle_questions', 'Trộn câu hỏi', field_type='bool', default=True, example=True, width=12),
        FieldSpec('shuffle_choices', 'Trộn đáp án', field_type='bool', default=True, example=True, width=12),
        FieldSpec('description', 'Mô tả', default='', example='Đề luyện tập trắc nghiệm chuẩn CT 2018', width=28),
        FieldSpec('question_count', 'Số câu hỏi', export_only=True, width=12),
    ]

    def get_queryset(self, user, params=None, context=None):
        qs = visible_quizzes_queryset(user).select_related('subject', 'owner__user').annotate(
            q_cnt=Count('quiz_questions', distinct=True),
        )
        p = params or {}
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
        if (p.get('subject') or '').isdigit():
            qs = qs.filter(subject_id=int(p['subject']))
        if (p.get('grade') or '').isdigit():
            qs = qs.filter(grade_level=int(p['grade']))
        return qs.order_by('-updated_at')

    def serialize_row(self, obj):
        return {
            'title': obj.title,
            'subject_code': obj.subject.code if obj.subject_id else '',
            'grade_level': obj.grade_level,
            'tf_scoring_mode': obj.tf_scoring_mode,
            'shuffle_questions': obj.shuffle_questions,
            'shuffle_choices': obj.shuffle_choices,
            'description': obj.description,
            'question_count': getattr(obj, 'q_cnt', obj.quiz_questions.count()),
        }

    def import_row(self, row, user, context=None, update_existing=True):
        profile = get_profile(user)
        subj = None
        if row.get('subject_code'):
            subj = Subject.objects.filter(
                Q(code__iexact=row['subject_code']) | Q(name__iexact=row['subject_code'])
            ).first()
        obj = Quiz.objects.create(
            title=row['title'][:255],
            description=row['description'],
            owner=profile,
            subject=subj,
            grade_level=int(row['grade_level'] or 0),
            tf_scoring_mode=row['tf_scoring_mode'],
            shuffle_questions=row['shuffle_questions'],
            shuffle_choices=row['shuffle_choices'],
        )
        return 'created', obj, 'Đã tạo đề kiểm tra'


# ===========================================================================
# 9. CLASSROOMS (Danh sách Lớp học — Export Excel/CSV/PDF)
# ===========================================================================

@register_exchange_spec
class ClassroomExchangeSpec(BaseDataExchangeSpec):
    slug = 'classrooms'
    label = 'Danh sách Lớp học'
    group = 'report'
    icon = 'fa-graduation-cap'
    description = 'Xuất danh sách lớp học kèm mã tham gia, năm học và sĩ số.'
    supports_import = False
    back_url_name = 'lms:classroom_list'
    fields = [
        FieldSpec('code', 'Mã lớp', export_only=True, width=16),
        FieldSpec('name', 'Tên lớp học', export_only=True, width=28),
        FieldSpec('subject', 'Môn học', export_only=True, width=16),
        FieldSpec('academic_year', 'Năm học', export_only=True, width=14),
        FieldSpec('semester', 'Học kỳ', export_only=True, width=10),
        FieldSpec('student_count', 'Sĩ số HS', export_only=True, width=10),
        FieldSpec('join_code', 'Mã tham gia', export_only=True, width=14),
    ]

    def get_queryset(self, user, params=None, context=None):
        profile = get_profile(user)
        p = params or {}
        if user.is_superuser:
            qs = Classroom.objects.all()
        else:
            qs = Classroom.objects.filter(
                Q(created_by=profile) | Q(enrollments__profile=profile, enrollments__status='active')
            ).distinct()
        qs = qs.filter(is_archived=(p.get('archived') == '1')).select_related('course__subject').annotate(
            student_count=Count(
                'enrollments',
                filter=Q(enrollments__role='student', enrollments__status='active'),
                distinct=True,
            )
        )
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(academic_year__icontains=q))
        if (p.get('subject') or '').isdigit():
            qs = qs.filter(course__subject_id=int(p['subject']))
        return qs.order_by('-id')

    def serialize_row(self, obj):
        return {
            'code': obj.code,
            'name': obj.name,
            'subject': obj.course.subject.name if obj.course_id and obj.course.subject_id else '',
            'academic_year': obj.academic_year,
            'semester': obj.semester,
            'student_count': getattr(obj, 'student_count', 0),
            'join_code': obj.join_code,
        }


# ===========================================================================
# 10. OPEN SUBMISSIONS (Điểm Học liệu mở QR / Mã — Export Excel/CSV/PDF)
# ===========================================================================

@register_exchange_spec
class OpenSubmissionExchangeSpec(BaseDataExchangeSpec):
    slug = 'open_submissions'
    label = 'Bảng điểm Học liệu mở (QR / Mã)'
    group = 'report'
    icon = 'fa-qrcode'
    description = 'Xuất bảng điểm học sinh/khách tham gia Học liệu mở theo đúng bộ lọc hiện tại.'
    supports_import = False
    back_url_name = 'lms:open_manage_dashboard'
    fields = [
        FieldSpec('receipt_code', 'Mã biên nhận', export_only=True, width=12),
        FieldSpec('access_code', 'Mã phiên', export_only=True, width=10),
        FieldSpec('full_name', 'Họ và tên', export_only=True, width=22),
        FieldSpec('class_name', 'Lớp', export_only=True, width=10),
        FieldSpec('student_code', 'Mã HS/SBD', export_only=True, width=12),
        FieldSpec('cohort_label', 'Đối tượng', export_only=True, width=14),
        FieldSpec('account', 'Tài khoản', export_only=True, width=14),
        FieldSpec('status', 'Trạng thái', export_only=True, width=14),
        FieldSpec('score', 'Điểm', export_only=True, width=10),
        FieldSpec('max_score', 'Thang điểm', export_only=True, width=10),
        FieldSpec('violations', 'Vi phạm', export_only=True, width=10),
        FieldSpec('submitted_at', 'Thời điểm nộp', export_only=True, width=18),
    ]

    def get_queryset(self, user, params=None, context=None):
        profile = get_profile(user)
        p = params or {}
        shares_qs = OpenAccessShare.objects.all() if user.is_superuser else OpenAccessShare.objects.filter(owner=profile)
        qs = OpenSubmission.objects.filter(share__in=shares_qs).select_related('share', 'profile__user')
        qs = filter_open_submissions(qs, p).order_by('-submitted_at', '-started_at', '-id')
        dedup = p.get('dedup', 'all')
        return deduplicate_open_submissions(list(qs[:2000]), mode=dedup)

    def serialize_row(self, obj):
        return {
            'receipt_code': obj.receipt_code,
            'access_code': obj.share.access_code,
            'full_name': obj.full_name,
            'class_name': obj.class_name,
            'student_code': obj.student_code,
            'cohort_label': obj.cohort_label,
            'account': obj.profile.user.username if obj.profile_id else 'Khách',
            'status': obj.get_status_display(),
            'score': str(obj.score) if obj.score is not None else '',
            'max_score': str(obj.max_score),
            'violations': obj.violation_count,
            'submitted_at': timezone.localtime(obj.submitted_at).strftime('%d/%m/%Y %H:%M') if obj.submitted_at else '',
        }
