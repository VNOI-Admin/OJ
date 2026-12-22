"""Declarative BaseDataExchangeSpec & FieldSpec: define once, get Excel/JSON/AI Import + Excel/CSV/PDF Export."""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import io
import json
import re

from django.db import transaction
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from lms.services.data_exchange.exporters import (
    export_tabular_csv,
    export_tabular_pdf,
    export_tabular_xlsx,
)


@dataclass
class FieldSpec:
    name: str
    label: str
    required: bool = False
    field_type: str = 'str'  # str | int | decimal | bool | choice | json | list
    choices: list = field(default_factory=list)
    default: object = ''
    example: object = ''
    description: str = ''
    export_only: bool = False
    import_only: bool = False
    width: int = 18


def strip_markdown_code_fence(raw_text):
    """Strip ```json ... ``` wrappers produced by ChatGPT / Gemini / Claude."""
    text = (raw_text or '').strip()
    m = re.match(r'^```(?:json|javascript|js)?\s*(.*?)\s*```$', text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # Fallback: locate first '[' or '{' and matching last ']' or '}'
    first_arr = text.find('[')
    first_obj = text.find('{')
    starts = [i for i in (first_arr, first_obj) if i != -1]
    if starts:
        start = min(starts)
        end = max(text.rfind(']'), text.rfind('}'))
        if end > start:
            return text[start:end + 1]
    return text


def _coerce_value(raw, fspec: FieldSpec):
    """Validate and convert a raw Excel/JSON cell value according to FieldSpec."""
    if raw is None or (isinstance(raw, str) and raw.strip() == ''):
        if fspec.required:
            raise ValueError(f'Thiếu trường bắt buộc "{fspec.label}" ({fspec.name}).')
        return fspec.default

    ft = fspec.field_type
    if ft == 'str':
        return str(raw).strip()
    if ft == 'int':
        try:
            return int(float(str(raw).strip()))
        except (TypeError, ValueError):
            raise ValueError(f'Trường "{fspec.label}" phải là số nguyên (nhận: {raw}).')
    if ft == 'decimal':
        try:
            return Decimal(str(raw).strip().replace(',', '.'))
        except (InvalidOperation, ValueError):
            raise ValueError(f'Trường "{fspec.label}" phải là số thập phân (nhận: {raw}).')
    if ft == 'bool':
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in ('1', 'true', 'yes', 'y', 'có', 'co', 'bật', 'bat', 'x', 'đúng', 'dung'):
            return True
        if s in ('0', 'false', 'no', 'n', 'không', 'khong', 'tắt', 'tat', 'sai'):
            return False
        raise ValueError(f'Trường "{fspec.label}" phải là true/false hoặc Có/Không (nhận: {raw}).')
    if ft == 'choice':
        val = str(raw).strip()
        if fspec.choices:
            # Match exact value or case-insensitive value
            low_map = {str(c).lower(): c for c in fspec.choices}
            if val.lower() in low_map:
                return low_map[val.lower()]
            raise ValueError(f'Trường "{fspec.label}" chỉ nhận một trong {fspec.choices} (nhận: {val}).')
        return val
    if ft == 'list':
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        return [x.strip() for x in str(raw).replace(';', ',').split(',') if x.strip()]
    if ft == 'json':
        if isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(str(raw))
        except ValueError:
            raise ValueError(f'Trường "{fspec.label}" phải là JSON hợp lệ.')
    if ft == 'any':
        return raw if isinstance(raw, (dict, list)) else str(raw).strip()
    return raw


class BaseDataExchangeSpec:
    """Base declarative specification for any LMS catalog / dataset supporting unified Import & Export."""

    slug = ''
    label = ''
    group = 'catalog'  # catalog | content | assessment | report
    icon = 'fa-table'
    description = ''
    supports_import = True
    supports_export = True
    ai_prompt_hint = ''
    back_url_name = 'lms:organization_hub'
    fields = []

    def can_export(self, user, context=None):
        from lms.permissions import is_lms_teacher
        return is_lms_teacher(user)

    def can_import(self, user, context=None):
        if not self.supports_import:
            return False
        from lms.permissions import is_lms_teacher
        return is_lms_teacher(user)

    @property
    def import_fields(self):
        return [f for f in self.fields if not f.export_only]

    @property
    def export_fields(self):
        return [f for f in self.fields if not f.import_only]

    # --- Subclasses implement these 3 data hooks ---

    def get_queryset(self, user, params=None, context=None):
        raise NotImplementedError

    def serialize_row(self, obj):
        raise NotImplementedError

    def import_row(self, row, user, context=None, update_existing=True):
        """Process one validated dict row -> return tuple ('created'|'updated'|'skipped', obj_or_none, note)."""
        raise NotImplementedError

    # --- Built-in Reusable AI Prompt Generator ---

    def build_ai_prompt(self, *, user_note='', count=10, extra_context=''):
        imp_fields = self.import_fields
        schema_lines = []
        example_obj = {}
        for f in imp_fields:
            req_tag = 'BẮT BUỘC' if f.required else 'tùy chọn'
            choice_txt = f' — chỉ chọn một trong {f.choices}' if f.choices else ''
            desc_txt = f' ({f.description})' if f.description else ''
            schema_lines.append(f'  - "{f.name}" ({f.field_type}, {req_tag}): {f.label}{choice_txt}{desc_txt}')
            example_obj[f.name] = f.example if f.example != '' else f.default

        example_json = json.dumps([example_obj], ensure_ascii=False, indent=2)
        lines = [
            f'Bạn là chuyên gia dữ liệu giáo dục cho hệ thống CSOJ LMS (Chương trình GDPT 2018).',
            f'Hãy tạo chính xác {count} bản ghi cho danh mục: "{self.label}".',
        ]
        if user_note:
            lines.append(f'Yêu cầu nội dung cụ thể: {user_note}')
        if extra_context:
            lines.append(f'Ngữ cảnh hiện có trên hệ thống (ưu tiên dùng đúng mã/tên nếu khớp): {extra_context}')
        if self.ai_prompt_hint:
            lines.append(f'Lưu ý nghiệp vụ: {self.ai_prompt_hint}')
        lines.extend([
            '',
            'QUY ĐỊNH ĐỊNH DẠNG ĐẦU RA (BẮT BUỘC):',
            '1. Chỉ trả về DUY NHẤT một mảng JSON hợp lệ (UTF-8), KHÔNG giải thích thêm bên ngoài khối JSON.',
            '2. Mỗi phần tử trong mảng phải tuân thủ đúng các trường sau:',
            *schema_lines,
            '',
            'VÍ DỤ CẤU TRÚC JSON CHUẨN:',
            '```json',
            example_json,
            '```',
        ])
        return '\n'.join(lines)

    # --- Built-in Reusable Template Generators (.xlsx & .json) ---

    def generate_excel_template(self):
        imp_fields = self.import_fields
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'DuLieuNhap'

        hdr_fill = PatternFill(start_color='1E3A8A', end_color='1E3A8A', fill_type='solid')
        hdr_font = Font(color='FFFFFF', bold=True)
        hint_fill = PatternFill(start_color='EFF6FF', end_color='EFF6FF', fill_type='solid')
        hint_font = Font(color='1E40AF', italic=True, size=9)

        # Row 1: Machine column keys (parser reads row 1 or matches labels)
        ws.append([f.name for f in imp_fields])
        for idx in range(1, len(imp_fields) + 1):
            c = ws.cell(row=1, column=idx)
            c.fill = hdr_fill
            c.font = hdr_font
            c.alignment = Alignment(horizontal='center')

        # Row 2: Human Vietnamese labels + required indicator (parser automatically ignores label row!)
        ws.append([f'{f.label}{" (*)" if f.required else ""}' for f in imp_fields])
        for idx in range(1, len(imp_fields) + 1):
            c = ws.cell(row=2, column=idx)
            c.fill = hint_fill
            c.font = hint_font

        # Row 3: Example row
        ex_row = []
        for f in imp_fields:
            v = f.example if f.example != '' else f.default
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
            ex_row.append(v)
        ws.append(ex_row)

        for idx, f in enumerate(imp_fields, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = max(f.width, 16)

        # Sheet 2: Field documentation
        ws2 = wb.create_sheet('HuongDanCot')
        ws2.append(['Mã cột (Dòng 1)', 'Tên tiếng Việt', 'Bắt buộc', 'Kiểu dữ liệu', 'Giá trị hợp lệ', 'Ví dụ', 'Giải thích'])
        for idx in range(1, 8):
            c = ws2.cell(row=1, column=idx)
            c.fill = hdr_fill
            c.font = hdr_font
        for f in imp_fields:
            ws2.append([
                f.name,
                f.label,
                'Có' if f.required else 'Không',
                f.field_type,
                ', '.join(str(x) for x in f.choices) if f.choices else '',
                json.dumps(f.example, ensure_ascii=False) if isinstance(f.example, (list, dict)) else str(f.example),
                f.description,
            ])
        for col in ws2.columns:
            ws2.column_dimensions[col[0].column_letter].width = 24

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()

    def generate_json_template(self):
        obj = {}
        for f in self.import_fields:
            obj[f.name] = f.example if f.example != '' else f.default
        return json.dumps([obj], ensure_ascii=False, indent=2).encode('utf-8')

    # --- Built-in Reusable Parsers (Excel .xlsx & JSON/AI Text) ---

    def validate_raw_rows(self, raw_rows):
        """Validate a list of raw dicts against `import_fields`. Returns (valid_rows, errors)."""
        imp_fields = self.import_fields
        valid_rows = []
        errors = []
        for idx, raw in enumerate(raw_rows, start=1):
            if not isinstance(raw, dict):
                errors.append(f'Dòng {idx}: Dữ liệu không phải đối tượng (object).')
                continue
            # Normalize keys case-insensitively and allow Vietnamese label keys
            key_lookup = {}
            for k, v in raw.items():
                if k is not None:
                    key_lookup[str(k).strip().lower()] = v
            row_clean = {}
            row_errs = []
            for f in imp_fields:
                candidates = [
                    f.name.lower(),
                    f.label.lower(),
                    f'{f.label.lower()} (*)',
                ]
                val = None
                for cand in candidates:
                    if cand in key_lookup:
                        val = key_lookup[cand]
                        break
                try:
                    row_clean[f.name] = _coerce_value(val, f)
                except ValueError as exc:
                    row_errs.append(f'Dòng {idx}: {exc}')
            if row_errs:
                errors.extend(row_errs)
            else:
                valid_rows.append(row_clean)
        return valid_rows, errors

    def parse_json_payload(self, raw_text):
        cleaned = strip_markdown_code_fence(raw_text)
        if not cleaned:
            return [], ['Nội dung JSON trống.']
        try:
            parsed = json.loads(cleaned)
        except ValueError as exc:
            return [], [f'Lỗi cú pháp JSON: {exc}']

        if isinstance(parsed, dict):
            # Support wrapper objects like {"items": [...]} or {"questions": [...]} or {"data": [...]}
            for key in ('items', 'data', 'rows', 'records', 'questions', self.slug):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
            else:
                parsed = [parsed]
        if not isinstance(parsed, list):
            return [], ['JSON phải là một danh sách (mảng `[...]`) các bản ghi.']
        return self.validate_raw_rows(parsed)

    def parse_excel_file(self, file_obj):
        try:
            wb = openpyxl.load_workbook(file_obj, read_only=True, data_only=True)
        except Exception as exc:
            return [], [f'Không đọc được file Excel (.xlsx): {exc}']
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return [], ['File Excel trống.']

        headers = [str(c).strip() if c is not None else '' for c in all_rows[0]]
        imp_names = {f.name.lower() for f in self.import_fields}
        imp_labels = {f.label.lower() for f in self.import_fields}

        start_idx = 1
        # Auto-skip row 2 if it is the template Vietnamese label hint row
        if len(all_rows) > 1:
            row2_vals = [str(c or '').replace('(*)', '').strip().lower() for c in all_rows[1]]
            matched_labels = sum(1 for v in row2_vals if v and (v in imp_labels or v in imp_names))
            if matched_labels >= max(1, len(imp_names) // 2):
                start_idx = 2

        raw_dicts = []
        for row_vals in all_rows[start_idx:]:
            if not any(v is not None and str(v).strip() != '' for v in row_vals):
                continue
            item = {}
            for col_i, h in enumerate(headers):
                if h and col_i < len(row_vals):
                    item[h] = row_vals[col_i]
            raw_dicts.append(item)

        if not raw_dicts:
            return [], ['Không tìm thấy dòng dữ liệu nào trong file Excel.']
        return self.validate_raw_rows(raw_dicts)

    def commit_import(self, valid_rows, user, context=None, update_existing=True):
        stats = {'created': 0, 'updated': 0, 'skipped': 0, 'errors': []}
        with transaction.atomic():
            for idx, row in enumerate(valid_rows, start=1):
                try:
                    status, _obj, note = self.import_row(
                        row, user, context=context, update_existing=update_existing,
                    )
                    if status in stats:
                        stats[status] += 1
                    else:
                        stats['skipped'] += 1
                except Exception as exc:
                    stats['errors'].append(f'Dòng {idx}: {exc}')
        return stats

    # --- Built-in Reusable Exporters (Excel / CSV / PDF) ---

    def _collect_export_table(self, user, params=None, context=None):
        exp_fields = self.export_fields
        headers = [f.label for f in exp_fields]
        widths = [f.width for f in exp_fields]
        objs = self.get_queryset(user, params=params, context=context)
        rows = []
        for obj in objs:
            d = self.serialize_row(obj)
            row_vals = []
            for f in exp_fields:
                v = d.get(f.name, '')
                if isinstance(v, (list, dict)):
                    v = json.dumps(v, ensure_ascii=False)
                elif isinstance(v, bool):
                    v = 'Có' if v else 'Không'
                row_vals.append(v)
            rows.append(row_vals)
        return headers, rows, widths

    def export_xlsx(self, user, params=None, context=None):
        headers, rows, widths = self._collect_export_table(user, params=params, context=context)
        return export_tabular_xlsx(
            f'DANH MỤC: {self.label.upper()}',
            headers,
            rows,
            sheet_name=self.slug[:31],
            col_widths=widths,
        )

    def export_csv(self, user, params=None, context=None):
        headers, rows, _ = self._collect_export_table(user, params=params, context=context)
        return export_tabular_csv(headers, rows)

    def export_pdf(self, user, params=None, context=None):
        headers, rows, widths = self._collect_export_table(user, params=params, context=context)
        return export_tabular_pdf(
            f'CSOJ LMS — {self.label}',
            headers,
            rows,
            col_widths_ratio=widths,
        )
