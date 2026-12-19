/* Reusable Inline Quick-Add helpers for CSOJ LMS (Topic, Tag, Rubric) — zero page reload */
(function () {
    'use strict';

    function getCsrf() {
        var el = document.querySelector('input[name="csrfmiddlewaretoken"]');
        return el ? el.value : '';
    }

    function showToast(msg, isWarning) {
        var box = document.getElementById('lms-quick-toast');
        if (!box) {
            box = document.createElement('div');
            box.id = 'lms-quick-toast';
            box.style.cssText = 'position:fixed; bottom:20px; right:20px; z-index:9999; max-width:420px; padding:12px 16px; border-radius:8px; color:#fff; font-weight:600; box-shadow:0 4px 16px rgba(0,0,0,0.25);';
            document.body.appendChild(box);
        }
        box.style.background = isWarning ? '#d97706' : '#059669';
        box.textContent = msg;
        box.style.display = 'block';
        clearTimeout(box._t);
        box._t = setTimeout(function () { box.style.display = 'none'; }, 4500);
    }

    function upsertSelectOption(selectEl, value, text, optgroupLabel) {
        if (!selectEl) return;
        var valStr = String(value);
        var existing = selectEl.querySelector('option[value="' + valStr + '"]');
        if (existing) {
            existing.textContent = text;
            selectEl.value = valStr;
            return;
        }
        var opt = document.createElement('option');
        opt.value = valStr;
        opt.textContent = text;
        if (optgroupLabel) {
            var grp = selectEl.querySelector('optgroup[label="' + optgroupLabel + '"]');
            if (grp) {
                grp.appendChild(opt);
                selectEl.value = valStr;
                return;
            }
        }
        selectEl.appendChild(opt);
        selectEl.value = valStr;
    }

    window.lmsQuickAddTopic = function (opts) {
        var name = window.prompt('Nhập tên Chủ đề mới (hệ thống sẽ tự đối chiếu danh mục chuẩn Trường/Tổ để tránh trùng):');
        if (!name || !name.trim()) return;

        var subjEl = opts.subjectSelector ? document.querySelector(opts.subjectSelector) : null;
        var gradeEl = opts.gradeSelector ? document.querySelector(opts.gradeSelector) : null;
        var targetSelect = document.querySelector(opts.targetSelect);

        var payload = {
            name: name.trim(),
            subject_id: subjEl && subjEl.value ? parseInt(subjEl.value, 10) : (opts.defaultSubjectId || null),
            grade_level: gradeEl && gradeEl.value ? parseInt(gradeEl.value, 10) : (opts.defaultGrade || 0),
            scope: opts.scope || 'personal'
        };

        fetch('/lms/api/quick-add/topic/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
            body: JSON.stringify(payload)
        }).then(function (r) { return r.json(); }).then(function (res) {
            if (!res || !res.ok) {
                showToast((res && res.error) || 'Không thể thêm chủ đề.', true);
                return;
            }
            var grpLabel = res.scope === 'personal' ? 'Chủ đề cá nhân của tôi' : 'Chuẩn Trường / Tổ chuyên môn';
            upsertSelectOption(targetSelect, res.id, res.label, grpLabel);
            showToast(res.message, !!res.reused_official);
        }).catch(function () {
            showToast('Lỗi kết nối khi thêm chủ đề.', true);
        });
    };

    window.lmsQuickAddTag = function (opts) {
        var name = window.prompt('Nhập tên Thẻ mới (ví dụ: CT2018, HSG, Python):');
        if (!name || !name.trim()) return;

        fetch('/lms/api/quick-add/tag/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
            body: JSON.stringify({ name: name.trim() })
        }).then(function (r) { return r.json(); }).then(function (res) {
            if (!res || !res.ok) {
                showToast((res && res.error) || 'Không thể thêm thẻ.', true);
                return;
            }
            var inputEl = document.querySelector(opts.targetInput);
            if (inputEl) {
                var parts = inputEl.value.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
                if (parts.indexOf(res.name) === -1) parts.push(res.name);
                inputEl.value = parts.join(', ');
            }
            showToast(res.message, false);
        }).catch(function () {
            showToast('Lỗi kết nối khi thêm thẻ.', true);
        });
    };

    window.lmsQuickAddRubric = function (opts) {
        var title = window.prompt('Nhập tên Rubric mới:');
        if (!title || !title.trim()) return;
        var criteriaRaw = window.prompt(
            'Nhập nhanh các tiêu chí (cách nhau bằng dấu ; theo dạng "Tên tiêu chí | điểm", có thể để trống để thêm sau):',
            'Tính đúng đắn | 5; Trình bày & Báo cáo | 5'
        );
        var criteriaLines = (criteriaRaw || '').split(';').map(function (s) { return s.trim(); }).filter(Boolean).join('\n');

        fetch('/lms/api/quick-add/rubric/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
            body: JSON.stringify({
                title: title.trim(),
                subject_id: opts.subjectId || null,
                criteria_lines: criteriaLines
            })
        }).then(function (r) { return r.json(); }).then(function (res) {
            if (!res || !res.ok) {
                showToast((res && res.error) || 'Không thể tạo Rubric.', true);
                return;
            }
            var selectEl = document.querySelector(opts.targetSelect);
            upsertSelectOption(selectEl, res.id, res.title);
            showToast(res.message, false);
        }).catch(function () {
            showToast('Lỗi kết nối khi tạo Rubric.', true);
        });
    };
})();
