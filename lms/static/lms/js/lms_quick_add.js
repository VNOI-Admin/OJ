/* Reusable Inline Quick-Add Modal helpers for CSOJ LMS (Topic, Tag, Rubric) — zero page reload */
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
            box.style.cssText = 'position:fixed; bottom:20px; right:20px; z-index:9999; max-width:440px; padding:12px 16px; border-radius:8px; color:#fff; font-weight:600; box-shadow:0 4px 16px rgba(0,0,0,0.28);';
            document.body.appendChild(box);
        }
        box.style.background = isWarning ? '#d97706' : '#059669';
        box.textContent = msg;
        box.style.display = 'block';
        clearTimeout(box._t);
        box._t = setTimeout(function () { box.style.display = 'none'; }, 4800);
    }

    function ensureModal() {
        var bd = document.getElementById('lms-quick-modal-backdrop');
        if (bd) return bd;
        bd = document.createElement('div');
        bd.id = 'lms-quick-modal-backdrop';
        bd.className = 'lms-modal-backdrop';
        bd.innerHTML =
            '<div class="lms-modal" style="max-width:520px;">' +
            '  <div class="lms-card-header">' +
            '    <h4 id="lms-qm-title" style="margin:0;">Thêm nhanh</h4>' +
            '    <button type="button" class="lms-btn lms-btn-sm" id="lms-qm-close">✕ Đóng</button>' +
            '  </div>' +
            '  <div id="lms-qm-body" class="lms-form"></div>' +
            '</div>';
        document.body.appendChild(bd);
        bd.addEventListener('click', function (e) {
            if (e.target === bd) closeModal();
        });
        document.getElementById('lms-qm-close').addEventListener('click', closeModal);
        return bd;
    }

    function openModal(title, html) {
        var bd = ensureModal();
        document.getElementById('lms-qm-title').textContent = title;
        document.getElementById('lms-qm-body').innerHTML = html;
        bd.classList.add('open');
        var firstInput = bd.querySelector('input[type="text"], textarea');
        if (firstInput) setTimeout(function () { firstInput.focus(); }, 20);
    }

    function closeModal() {
        var bd = document.getElementById('lms-quick-modal-backdrop');
        if (bd) bd.classList.remove('open');
    }

    function updateSelect(selectEl, val, text, optgroupLabel) {
        if (!selectEl) return;
        if (window.LmsSelect && typeof window.LmsSelect.setValue === 'function') {
            window.LmsSelect.setValue(selectEl, val, text, optgroupLabel);
        } else {
            var opt = document.createElement('option');
            opt.value = String(val);
            opt.textContent = text;
            selectEl.appendChild(opt);
            selectEl.value = String(val);
        }
    }

    window.lmsQuickAddTopic = function (opts) {
        var subjEl = opts.subjectSelector ? document.querySelector(opts.subjectSelector) : null;
        var gradeEl = opts.gradeSelector ? document.querySelector(opts.gradeSelector) : null;
        var targetSelect = document.querySelector(opts.targetSelect);

        var currentSubjId = (subjEl && subjEl.value) ? subjEl.value : (opts.defaultSubjectId || '');
        var currentGrade = (gradeEl && gradeEl.value) ? gradeEl.value : (opts.defaultGrade || 0);

        // Clone subject options from form if available
        var subjOptionsHtml = '';
        if (subjEl && subjEl.options && subjEl.options.length) {
            Array.prototype.forEach.call(subjEl.options, function (o) {
                if (!o.value) return;
                subjOptionsHtml += '<option value="' + o.value + '"' + (String(o.value) === String(currentSubjId) ? ' selected' : '') + '>' + o.textContent + '</option>';
            });
        }

        var html =
            '<p class="lms-muted" style="margin-top:0;">Hệ thống sẽ tự đối chiếu với danh mục <strong>Chuẩn Trường / Tổ</strong>. Nếu đã có sẽ tự chọn mục chuẩn để tránh trùng lặp.</p>' +
            (subjOptionsHtml ? ('<p><label>Môn học:</label><select id="qm-topic-subject">' + subjOptionsHtml + '</select></p>') : '') +
            '<p><label>Khối lớp:</label>' +
            '<select id="qm-topic-grade">' +
            '<option value="0"' + (Number(currentGrade) === 0 ? ' selected' : '') + '>Chung / Đội tuyển</option>' +
            '<option value="6"' + (Number(currentGrade) === 6 ? ' selected' : '') + '>Khối 6</option>' +
            '<option value="7"' + (Number(currentGrade) === 7 ? ' selected' : '') + '>Khối 7</option>' +
            '<option value="8"' + (Number(currentGrade) === 8 ? ' selected' : '') + '>Khối 8</option>' +
            '<option value="9"' + (Number(currentGrade) === 9 ? ' selected' : '') + '>Khối 9</option>' +
            '<option value="10"' + (Number(currentGrade) === 10 ? ' selected' : '') + '>Khối 10</option>' +
            '<option value="11"' + (Number(currentGrade) === 11 ? ' selected' : '') + '>Khối 11</option>' +
            '<option value="12"' + (Number(currentGrade) === 12 ? ' selected' : '') + '>Khối 12</option>' +
            '</select></p>' +
            '<p><label>Tên chủ đề mới:</label><input type="text" id="qm-topic-name" placeholder="VD: Cấu trúc lặp for/while..." required></p>' +
            '<div style="display:flex; gap:8px; justify-content:flex-end; margin-top:14px;">' +
            '  <button type="button" class="lms-btn" id="qm-cancel">Hủy</button>' +
            '  <button type="button" class="lms-btn lms-btn-primary" id="qm-submit"><i class="fa fa-check"></i> Lưu &amp; Chọn</button>' +
            '</div>';

        openModal('Thêm nhanh Chủ đề (Topic)', html);
        document.getElementById('qm-cancel').onclick = closeModal;
        document.getElementById('qm-submit').onclick = function () {
            var name = (document.getElementById('qm-topic-name').value || '').trim();
            if (!name) {
                showToast('Vui lòng nhập tên chủ đề.', true);
                return;
            }
            var sEl = document.getElementById('qm-topic-subject');
            var payload = {
                name: name,
                subject_id: sEl ? parseInt(sEl.value, 10) : (currentSubjId ? parseInt(currentSubjId, 10) : null),
                grade_level: parseInt(document.getElementById('qm-topic-grade').value || '0', 10),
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
                updateSelect(targetSelect, res.id, res.label, grpLabel);
                closeModal();
                showToast(res.message, !!res.reused_official);
            }).catch(function () {
                showToast('Lỗi kết nối khi thêm chủ đề.', true);
            });
        };
    };

    window.lmsQuickAddTag = function (opts) {
        var html =
            '<p><label>Tên thẻ mới:</label><input type="text" id="qm-tag-name" placeholder="VD: CT2018, HSG, Python..." required></p>' +
            '<p><label>Nhóm thẻ:</label>' +
            '<select id="qm-tag-cat">' +
            '<option value="general">Chung</option>' +
            '<option value="topic">Chủ đề</option>' +
            '<option value="grade">Khối lớp</option>' +
            '<option value="level">Mức độ nhận thức</option>' +
            '</select></p>' +
            '<div style="display:flex; gap:8px; justify-content:flex-end; margin-top:14px;">' +
            '  <button type="button" class="lms-btn" id="qm-cancel">Hủy</button>' +
            '  <button type="button" class="lms-btn lms-btn-primary" id="qm-submit"><i class="fa fa-check"></i> Thêm thẻ</button>' +
            '</div>';

        openModal('Thêm nhanh Thẻ (Tag)', html);
        document.getElementById('qm-cancel').onclick = closeModal;
        document.getElementById('qm-submit').onclick = function () {
            var name = (document.getElementById('qm-tag-name').value || '').trim();
            if (!name) {
                showToast('Vui lòng nhập tên thẻ.', true);
                return;
            }
            fetch('/lms/api/quick-add/tag/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
                body: JSON.stringify({ name: name, category: document.getElementById('qm-tag-cat').value })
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
                closeModal();
                showToast(res.message, false);
            }).catch(function () {
                showToast('Lỗi kết nối khi thêm thẻ.', true);
            });
        };
    };

    window.lmsQuickAddRubric = function (opts) {
        var html =
            '<p><label>Tên Rubric:</label><input type="text" id="qm-rb-title" placeholder="VD: Rubric chấm dự án thực hành..." required></p>' +
            '<p><label>Các tiêu chí (mỗi dòng: <code>Tên tiêu chí | điểm</code>):</label>' +
            '<textarea id="qm-rb-criteria" rows="4">Tính đúng đắn thuật toán | 5\nTrình bày &amp; Báo cáo | 3\nSáng tạo &amp; Tối ưu | 2</textarea></p>' +
            '<div style="display:flex; gap:8px; justify-content:flex-end; margin-top:14px;">' +
            '  <button type="button" class="lms-btn" id="qm-cancel">Hủy</button>' +
            '  <button type="button" class="lms-btn lms-btn-primary" id="qm-submit"><i class="fa fa-check"></i> Tạo &amp; Chọn</button>' +
            '</div>';

        openModal('Tạo nhanh Bảng tiêu chí (Rubric)', html);
        document.getElementById('qm-cancel').onclick = closeModal;
        document.getElementById('qm-submit').onclick = function () {
            var title = (document.getElementById('qm-rb-title').value || '').trim();
            if (!title) {
                showToast('Vui lòng nhập tên Rubric.', true);
                return;
            }
            fetch('/lms/api/quick-add/rubric/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
                body: JSON.stringify({
                    title: title,
                    subject_id: opts.subjectId || null,
                    criteria_lines: document.getElementById('qm-rb-criteria').value || ''
                })
            }).then(function (r) { return r.json(); }).then(function (res) {
                if (!res || !res.ok) {
                    showToast((res && res.error) || 'Không thể tạo Rubric.', true);
                    return;
                }
                updateSelect(document.querySelector(opts.targetSelect), res.id, res.title);
                closeModal();
                showToast(res.message, false);
            }).catch(function () {
                showToast('Lỗi kết nối khi tạo Rubric.', true);
            });
        };
    };
})();
