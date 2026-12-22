"""2D Rubric Matrix service (Rows = Criteria x Columns = Performance Levels -> Automatic Score Conversion)."""

from decimal import Decimal, ROUND_HALF_UP

LEVEL_PRESETS = {
    '4_levels': [
        {'key': 'L4', 'label': 'Xuất sắc', 'pct': 100, 'default_desc': 'Hoàn thành xuất sắc, đầy đủ, chính xác, có sáng tạo.'},
        {'key': 'L3', 'label': 'Khá', 'pct': 75, 'default_desc': 'Đáp ứng tốt các yêu cầu chính, còn vài chi tiết nhỏ có thể tối ưu.'},
        {'key': 'L2', 'label': 'Đạt', 'pct': 50, 'default_desc': 'Đạt yêu cầu cơ bản nhưng còn thiếu sót hoặc trình bày chưa rõ.'},
        {'key': 'L1', 'label': 'Chưa đạt', 'pct': 25, 'default_desc': 'Chưa đáp ứng yêu cầu cơ bản hoặc còn nhiều lỗi nghiêm trọng.'},
    ],
    '3_levels': [
        {'key': 'L3', 'label': 'Tốt', 'pct': 100, 'default_desc': 'Đạt xuất sắc yêu cầu tiêu chí.'},
        {'key': 'L2', 'label': 'Đạt', 'pct': 60, 'default_desc': 'Đạt yêu cầu cơ bản của tiêu chí.'},
        {'key': 'L1', 'label': 'Chưa đạt', 'pct': 20, 'default_desc': 'Chưa đạt yêu cầu, cần chỉnh sửa lại.'},
    ],
    '5_levels': [
        {'key': 'L5', 'label': 'Xuất sắc', 'pct': 100, 'default_desc': 'Vượt mong đợi, không lỗi, có điểm nổi bật.'},
        {'key': 'L4', 'label': 'Tốt', 'pct': 80, 'default_desc': 'Đáp ứng đầy đủ yêu cầu với chất lượng cao.'},
        {'key': 'L3', 'label': 'Khá', 'pct': 60, 'default_desc': 'Đáp ứng phần lớn yêu cầu, còn lỗi nhỏ.'},
        {'key': 'L2', 'label': 'Đạt', 'pct': 40, 'default_desc': 'Đạt mức tối thiểu, thiếu nhiều chi tiết.'},
        {'key': 'L1', 'label': 'Chưa đạt', 'pct': 0, 'default_desc': 'Không thực hiện hoặc sai hoàn toàn.'},
    ],
}

DEFAULT_PRESET_KEY = '4_levels'


def _q2(val):
    return Decimal(str(val)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def compute_level_points(max_points, pct):
    """Convert a level percentage (0..100) into exact Decimal points for a criterion's max_points."""
    mp = Decimal(str(max_points or '0'))
    p = Decimal(str(pct or 0))
    return _q2((mp * p) / Decimal('100'))


def build_default_levels_for_criterion(max_points, *, preset_key=DEFAULT_PRESET_KEY, base_desc=''):
    """Generate default 2D matrix columns for a criterion with auto-converted points."""
    preset = LEVEL_PRESETS.get(preset_key) or LEVEL_PRESETS[DEFAULT_PRESET_KEY]
    out = []
    for idx, lv in enumerate(preset):
        desc = lv['default_desc']
        if idx == 0 and base_desc:
            desc = base_desc
        out.append({
            'key': lv['key'],
            'label': lv['label'],
            'pct': int(lv['pct']),
            'points': str(compute_level_points(max_points, lv['pct'])),
            'desc': desc,
        })
    return out


def normalize_criterion_levels(criterion):
    """Return a clean list of performance levels for `criterion`, synthesizing default 4-level matrix if empty."""
    raw = criterion.levels if isinstance(criterion.levels, list) and criterion.levels else []
    if not raw:
        return build_default_levels_for_criterion(criterion.max_points, base_desc=criterion.description or '')

    normalized = []
    for idx, lv in enumerate(raw):
        if not isinstance(lv, dict):
            continue
        key = str(lv.get('key') or f'L{len(raw) - idx}').strip()
        label = str(lv.get('label') or f'Mức {idx + 1}').strip()
        try:
            pct = max(0, min(100, int(round(float(lv.get('pct', 0))))))
        except (TypeError, ValueError):
            pct = 0
        if lv.get('points') not in (None, ''):
            try:
                pts = _q2(lv['points'])
                pts = max(Decimal('0.00'), min(criterion.max_points, pts))
            except Exception:
                pts = compute_level_points(criterion.max_points, pct)
        else:
            pts = compute_level_points(criterion.max_points, pct)
        normalized.append({
            'key': key,
            'label': label,
            'pct': pct,
            'points': str(pts),
            'desc': str(lv.get('desc') or lv.get('description') or '').strip(),
        })
    return normalized or build_default_levels_for_criterion(criterion.max_points, base_desc=criterion.description or '')


def build_rubric_matrix(rubric):
    """Build a uniform 2D table structure (columns = levels, rows = criteria) for templates & JSON."""
    if not rubric:
        return None
    criteria = list(rubric.criteria.all().order_by('order', 'id'))
    if not criteria:
        return {
            'rubric': rubric,
            'columns': [
                {'key': lv['key'], 'label': lv['label'], 'pct': lv['pct']}
                for lv in LEVEL_PRESETS[DEFAULT_PRESET_KEY]
            ],
            'rows': [],
            'total_max': Decimal('0.00'),
        }

    first_levels = normalize_criterion_levels(criteria[0])
    columns = [{'key': lv['key'], 'label': lv['label'], 'pct': lv['pct']} for lv in first_levels]

    rows = []
    for c in criteria:
        lvs = normalize_criterion_levels(c)
        # Align cells to column headers (falling back to computed points if criterion has fewer/extra levels)
        lv_by_key = {lv['key']: lv for lv in lvs}
        aligned = []
        for idx, col in enumerate(columns):
            cell = lv_by_key.get(col['key']) or (lvs[idx] if idx < len(lvs) else None)
            if cell is None:
                cell = {
                    'key': col['key'],
                    'label': col['label'],
                    'pct': col['pct'],
                    'points': str(compute_level_points(c.max_points, col['pct'])),
                    'desc': '',
                }
            aligned.append(cell)
        rows.append({
            'criterion': c,
            'levels': aligned,
        })

    return {
        'rubric': rubric,
        'columns': columns,
        'rows': rows,
        'total_max': rubric.total_max_points(),
    }


def resolve_level_score(criterion, level_key):
    """Authoritative server-side lookup converting a selected level_key ('L4', 'L3'...) to exact Decimal points."""
    if not level_key:
        return None, None
    key_clean = str(level_key).strip()
    for lv in normalize_criterion_levels(criterion):
        if lv['key'] == key_clean:
            return _q2(lv['points']), lv['label']
    return None, None


def match_score_to_level_key(criterion, score):
    """Find the closest level key matching an existing saved numeric score (for pre-highlighting in UI)."""
    if score is None:
        return ''
    sc = _q2(score)
    for lv in normalize_criterion_levels(criterion):
        if _q2(lv['points']) == sc:
            return lv['key']
    return ''


def apply_preset_to_rubric(rubric, preset_key):
    """Apply a level preset (3_levels / 4_levels / 5_levels) uniformly to all criteria in a Rubric."""
    preset = LEVEL_PRESETS.get(preset_key)
    if not preset:
        return 0
    updated = 0
    for c in rubric.criteria.all():
        old_lvs = c.levels if isinstance(c.levels, list) else []
        new_lvs = []
        for idx, p_lv in enumerate(preset):
            existing_desc = ''
            if idx < len(old_lvs) and isinstance(old_lvs[idx], dict):
                existing_desc = str(old_lvs[idx].get('desc') or '').strip()
            new_lvs.append({
                'key': p_lv['key'],
                'label': p_lv['label'],
                'pct': int(p_lv['pct']),
                'points': str(compute_level_points(c.max_points, p_lv['pct'])),
                'desc': existing_desc or (c.description if idx == 0 and c.description else p_lv['default_desc']),
            })
        c.levels = new_lvs
        c.save(update_fields=['levels'])
        updated += 1
    return updated
