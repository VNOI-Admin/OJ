/* CSOJ LMS Reusable Searchable Select Component + Smart Conditional Forms
 * Zero external CDN dependencies, Vietnamese diacritic-insensitive search,
 * <optgroup> support, multi-select chips, remote AJAX lookup, cascading reload,
 * and automatic HTMX re-initialization.
 */
(function () {
    'use strict';

    function foldVietnamese(str) {
        if (!str) return '';
        return String(str)
            .replace(/đ/g, 'd')
            .replace(/Đ/g, 'D')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toLowerCase()
            .trim();
    }

    function escapeHtml(s) {
        return String(s || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    var instances = new WeakMap();
    var activeWrap = null;

    function closeAll(exceptWrap) {
        document.querySelectorAll('.lms-select-wrap.open').forEach(function (w) {
            if (w !== exceptWrap) {
                w.classList.remove('open');
                var dd = w.querySelector('.lms-select-dropdown');
                if (dd) dd.style.display = 'none';
            }
        });
        if (!exceptWrap) activeWrap = null;
    }

    document.addEventListener('click', function (e) {
        if (!activeWrap) return;
        if (!activeWrap.contains(e.target)) closeAll(null);
    });

    function enhanceSelect(selectEl) {
        if (!selectEl || selectEl.tagName !== 'SELECT') return null;
        if (selectEl.getAttribute('data-lms-no-search') === '1') return null;
        if (instances.has(selectEl)) {
            instances.get(selectEl).refresh();
            return instances.get(selectEl);
        }

        var isMultiple = selectEl.multiple;
        var placeholder = selectEl.getAttribute('data-placeholder') || (isMultiple ? 'Gõ để tìm & chọn nhiều...' : '-- Chọn hoặc gõ để tìm... --');
        var remoteUrl = selectEl.getAttribute('data-remote-url') || '';
        var dependsOn = selectEl.getAttribute('data-depends-on') || '';
        var allowClear = !isMultiple && selectEl.getAttribute('data-allow-clear') !== '0';

        // Build wrapper right next to native <select>
        var wrap = document.createElement('div');
        wrap.className = 'lms-select-wrap';
        selectEl.parentNode.insertBefore(wrap, selectEl);
        wrap.appendChild(selectEl);
        selectEl.style.display = 'none';

        var control = document.createElement('div');
        control.className = 'lms-select-control';
        control.tabIndex = 0;

        var valuesBox = document.createElement('div');
        valuesBox.className = 'lms-select-values';

        var actions = document.createElement('div');
        actions.className = 'lms-select-actions';
        var clearBtn = document.createElement('span');
        clearBtn.className = 'lms-select-clear';
        clearBtn.innerHTML = '&times;';
        clearBtn.title = 'Xóa lựa chọn';
        clearBtn.style.display = 'none';
        var caret = document.createElement('span');
        caret.innerHTML = '<i class="fa fa-caret-down"></i>';
        actions.appendChild(clearBtn);
        actions.appendChild(caret);

        control.appendChild(valuesBox);
        control.appendChild(actions);

        var dropdown = document.createElement('div');
        dropdown.className = 'lms-select-dropdown';
        dropdown.style.display = 'none';

        var searchBox = document.createElement('div');
        searchBox.className = 'lms-select-search-box';
        var searchInput = document.createElement('input');
        searchInput.type = 'text';
        searchInput.className = 'lms-select-search-input';
        searchInput.placeholder = 'Gõ từ khóa để tìm (hỗ trợ không dấu)...';
        searchInput.autocomplete = 'off';
        searchBox.appendChild(searchInput);

        var optionsList = document.createElement('div');
        optionsList.className = 'lms-select-options';

        dropdown.appendChild(searchBox);
        dropdown.appendChild(optionsList);
        wrap.appendChild(control);
        wrap.appendChild(dropdown);

        var highlightedIdx = -1;
        var remoteTimer = null;

        function getSelectedOptions() {
            var res = [];
            for (var i = 0; i < selectEl.options.length; i++) {
                var o = selectEl.options[i];
                if (o.selected && o.value !== '') res.push(o);
            }
            return res;
        }

        function renderControl() {
            var selected = getSelectedOptions();
            valuesBox.innerHTML = '';
            if (selected.length === 0) {
                var emptyText = placeholder;
                if (!isMultiple && selectEl.options.length && selectEl.options[0].value === '') {
                    emptyText = selectEl.options[0].textContent || placeholder;
                }
                valuesBox.innerHTML = '<span class="lms-select-placeholder">' + escapeHtml(emptyText) + '</span>';
                clearBtn.style.display = 'none';
            } else if (!isMultiple) {
                valuesBox.innerHTML = '<span class="lms-select-single-text">' + escapeHtml(selected[0].textContent) + '</span>';
                clearBtn.style.display = allowClear ? 'inline' : 'none';
            } else {
                selected.forEach(function (opt) {
                    var chip = document.createElement('span');
                    chip.className = 'lms-select-chip';
                    chip.innerHTML = escapeHtml(opt.textContent) + ' <span class="lms-select-chip-rm" data-val="' + escapeHtml(opt.value) + '">&times;</span>';
                    valuesBox.appendChild(chip);
                });
                clearBtn.style.display = 'none';
            }
        }

        function renderOptions(filterQuery) {
            var q = foldVietnamese(filterQuery || '');
            optionsList.innerHTML = '';
            highlightedIdx = -1;
            var totalShown = 0;

            function appendOptionRow(opt) {
                if (opt.value === '' && (isMultiple || q || (remoteUrl && searchInput.value.trim()))) return;
                var text = opt.textContent || '';
                if (q && foldVietnamese(text).indexOf(q) === -1 && foldVietnamese(opt.value).indexOf(q) === -1) {
                    return;
                }
                var row = document.createElement('div');
                row.className = 'lms-select-option' + (opt.selected && opt.value !== '' ? ' selected' : '');
                row.setAttribute('data-value', opt.value);
                row.innerHTML = '<span>' + escapeHtml(text) + '</span>' + (opt.selected && opt.value !== '' ? '<i class="fa fa-check"></i>' : '');
                row.addEventListener('click', function (ev) {
                    ev.stopPropagation();
                    chooseValue(opt.value);
                });
                optionsList.appendChild(row);
                totalShown++;
            }

            // Walk direct children to preserve <optgroup> hierarchy
            Array.prototype.forEach.call(selectEl.children, function (child) {
                if (child.tagName === 'OPTGROUP') {
                    var matchedInGroup = [];
                    Array.prototype.forEach.call(child.children, function (opt) {
                        var txt = opt.textContent || '';
                        if (!q || foldVietnamese(txt).indexOf(q) !== -1 || foldVietnamese(opt.value).indexOf(q) !== -1) {
                            matchedInGroup.push(opt);
                        }
                    });
                    if (matchedInGroup.length > 0) {
                        var gl = document.createElement('div');
                        gl.className = 'lms-select-group-label';
                        gl.textContent = child.label;
                        optionsList.appendChild(gl);
                        matchedInGroup.forEach(appendOptionRow);
                    }
                } else if (child.tagName === 'OPTION') {
                    appendOptionRow(child);
                }
            });

            if (totalShown === 0) {
                var empty = document.createElement('div');
                empty.className = 'lms-select-empty';
                empty.textContent = q ? ('Không tìm thấy kết quả cho "' + filterQuery + '"') : 'Danh sách trống.';
                optionsList.appendChild(empty);
            }
        }

        function chooseValue(val) {
            if (!isMultiple) {
                selectEl.value = val;
                closeAll(null);
            } else {
                for (var i = 0; i < selectEl.options.length; i++) {
                    if (selectEl.options[i].value === val) {
                        selectEl.options[i].selected = !selectEl.options[i].selected;
                        break;
                    }
                }
                renderOptions(searchInput.value);
            }
            renderControl();
            selectEl.dispatchEvent(new Event('change', { bubbles: true }));
        }

        function buildDependsParams(query) {
            var params = new URLSearchParams();
            if (query) params.set('q', query);
            if (dependsOn) {
                var scopeRoot = selectEl.closest('form') || document;
                dependsOn.split(',').forEach(function (sel) {
                    var el = scopeRoot.querySelector(sel.trim()) || document.querySelector(sel.trim());
                    if (el && el.name && el.value !== '') {
                        params.set(el.name, el.value);
                    }
                });
            }
            return params;
        }

        function fetchRemoteOptions(query, keepCurrent) {
            if (!remoteUrl) return;
            var prevVal = selectEl.value;
            var prevText = (selectEl.selectedOptions && selectEl.selectedOptions[0]) ? selectEl.selectedOptions[0].textContent : '';
            var params = buildDependsParams(query);
            var url = remoteUrl + (remoteUrl.indexOf('?') === -1 ? '?' : '&') + params.toString();

            optionsList.innerHTML = '<div class="lms-select-empty"><i class="fa fa-spinner fa-spin"></i> Đang tìm...</div>';
            fetch(url, { credentials: 'same-origin' })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    if (!data || !data.ok) return;
                    // Rebuild native <select> options cleanly
                    var blankLabel = (!isMultiple && selectEl.options.length && selectEl.options[0].value === '')
                        ? selectEl.options[0].textContent
                        : placeholder;
                    selectEl.innerHTML = '';
                    if (!isMultiple) {
                        var blankOpt = document.createElement('option');
                        blankOpt.value = '';
                        blankOpt.textContent = blankLabel;
                        selectEl.appendChild(blankOpt);
                    }

                    var foundPrev = false;
                    if (Array.isArray(data.groups)) {
                        data.groups.forEach(function (g) {
                            var og = document.createElement('optgroup');
                            og.label = g.label;
                            (g.options || []).forEach(function (o) {
                                var opt = document.createElement('option');
                                opt.value = String(o.id);
                                opt.textContent = o.text;
                                if (keepCurrent && String(o.id) === String(prevVal)) {
                                    opt.selected = true;
                                    foundPrev = true;
                                }
                                og.appendChild(opt);
                            });
                            selectEl.appendChild(og);
                        });
                    } else if (Array.isArray(data.options)) {
                        data.options.forEach(function (o) {
                            var opt = document.createElement('option');
                            opt.value = String(o.id);
                            opt.textContent = o.text;
                            if (keepCurrent && String(o.id) === String(prevVal)) {
                                opt.selected = true;
                                foundPrev = true;
                            }
                            selectEl.appendChild(opt);
                        });
                    }
                    if (keepCurrent && prevVal && !foundPrev && prevText) {
                        var keepOpt = document.createElement('option');
                        keepOpt.value = prevVal;
                        keepOpt.textContent = prevText;
                        keepOpt.selected = true;
                        selectEl.appendChild(keepOpt);
                    }
                    renderControl();
                    renderOptions('');
                })
                .catch(function () {
                    renderOptions(query);
                });
        }

        function openDropdown() {
            closeAll(wrap);
            wrap.classList.add('open');
            dropdown.style.display = 'block';
            activeWrap = wrap;
            searchInput.value = '';
            if (remoteUrl) {
                fetchRemoteOptions('', true);
            } else {
                renderOptions('');
            }
            setTimeout(function () { searchInput.focus(); }, 10);
        }

        control.addEventListener('click', function (ev) {
            if (ev.target.classList.contains('lms-select-chip-rm')) {
                ev.stopPropagation();
                chooseValue(ev.target.getAttribute('data-val'));
                return;
            }
            if (ev.target === clearBtn) {
                ev.stopPropagation();
                chooseValue('');
                return;
            }
            if (wrap.classList.contains('open')) {
                closeAll(null);
            } else {
                openDropdown();
            }
        });

        control.addEventListener('keydown', function (ev) {
            if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'ArrowDown') {
                ev.preventDefault();
                openDropdown();
            }
        });

        searchInput.addEventListener('input', function () {
            var q = searchInput.value;
            if (remoteUrl) {
                clearTimeout(remoteTimer);
                remoteTimer = setTimeout(function () { fetchRemoteOptions(q, true); }, 200);
            } else {
                renderOptions(q);
            }
        });

        searchInput.addEventListener('keydown', function (ev) {
            var rows = optionsList.querySelectorAll('.lms-select-option');
            if (ev.key === 'Escape') {
                closeAll(null);
                control.focus();
            } else if (ev.key === 'ArrowDown') {
                ev.preventDefault();
                if (!rows.length) return;
                highlightedIdx = (highlightedIdx + 1) % rows.length;
                rows.forEach(function (r, idx) { r.classList.toggle('highlighted', idx === highlightedIdx); });
                rows[highlightedIdx].scrollIntoView({ block: 'nearest' });
            } else if (ev.key === 'ArrowUp') {
                ev.preventDefault();
                if (!rows.length) return;
                highlightedIdx = (highlightedIdx - 1 + rows.length) % rows.length;
                rows.forEach(function (r, idx) { r.classList.toggle('highlighted', idx === highlightedIdx); });
                rows[highlightedIdx].scrollIntoView({ block: 'nearest' });
            } else if (ev.key === 'Enter') {
                ev.preventDefault();
                if (highlightedIdx >= 0 && rows[highlightedIdx]) {
                    rows[highlightedIdx].click();
                } else if (rows.length === 1) {
                    rows[0].click();
                }
            }
        });

        // Cascading reload when parent select (e.g. Subject / Grade) changes
        if (dependsOn && remoteUrl) {
            var scopeRoot = selectEl.closest('form') || document;
            dependsOn.split(',').forEach(function (sel) {
                var parentEl = scopeRoot.querySelector(sel.trim()) || document.querySelector(sel.trim());
                if (parentEl) {
                    parentEl.addEventListener('change', function () {
                        fetchRemoteOptions('', false);
                    });
                }
            });
        }

        renderControl();

        var api = {
            refresh: function () {
                renderControl();
                if (wrap.classList.contains('open')) renderOptions(searchInput.value);
            },
            setValue: function (val, text, optgroupLabel) {
                var valStr = String(val);
                var existing = selectEl.querySelector('option[value="' + valStr.replace(/"/g, '\\"') + '"]');
                if (!existing) {
                    var opt = document.createElement('option');
                    opt.value = valStr;
                    opt.textContent = text;
                    if (optgroupLabel) {
                        var grp = selectEl.querySelector('optgroup[label="' + optgroupLabel.replace(/"/g, '\\"') + '"]');
                        if (!grp) {
                            grp = document.createElement('optgroup');
                            grp.label = optgroupLabel;
                            selectEl.appendChild(grp);
                        }
                        grp.appendChild(opt);
                    } else {
                        selectEl.appendChild(opt);
                    }
                    existing = opt;
                }
                if (!isMultiple) {
                    selectEl.value = valStr;
                } else {
                    existing.selected = true;
                }
                renderControl();
                selectEl.dispatchEvent(new Event('change', { bubbles: true }));
            }
        };
        instances.set(selectEl, api);
        return api;
    }

    function initSmartForms(root) {
        var container = root || document;

        // 1. Auto-show/hide shared_departments & organization based on share_scope
        container.querySelectorAll('select[name="share_scope"]').forEach(function (scopeSel) {
            if (scopeSel.dataset.smartScopeBound) return;
            scopeSel.dataset.smartScopeBound = '1';
            var form = scopeSel.closest('form');
            if (!form) return;

            function syncScopeFields() {
                var v = scopeSel.value;
                var deptEl = form.querySelector('[name="shared_departments"]');
                var orgEl = form.querySelector('[name="organization"]');
                if (deptEl) {
                    var deptRow = deptEl.closest('p') || deptEl.parentElement;
                    if (deptRow) deptRow.classList.toggle('lms-field-hidden', v !== 'department');
                }
                if (orgEl) {
                    var orgRow = orgEl.closest('p') || orgEl.parentElement;
                    if (orgRow) orgRow.classList.toggle('lms-field-hidden', v !== 'school');
                }
            }
            scopeSel.addEventListener('change', syncScopeFields);
            syncScopeFields();
        });

        // 2. Auto-show/hide target_groups based on target_scope in CourseItem config
        container.querySelectorAll('select[name="target_scope"]').forEach(function (targetSel) {
            if (targetSel.dataset.smartTargetBound) return;
            targetSel.dataset.smartTargetBound = '1';
            var form = targetSel.closest('form');
            if (!form) return;

            function syncTargetFields() {
                var grpEl = form.querySelector('[name="target_groups"]');
                if (grpEl) {
                    var grpRow = grpEl.closest('p') || grpEl.parentElement;
                    if (grpRow) grpRow.classList.toggle('lms-field-hidden', targetSel.value !== 'groups');
                }
            }
            targetSel.addEventListener('change', syncTargetFields);
            syncTargetFields();
        });
    }

    function initAll(root) {
        var container = root || document;
        // Enhance explicitly marked selects AND any select inside LMS forms/cards with >= 6 options
        var selects = container.querySelectorAll('select[data-lms-select="1"], .lms-card select, .lms-form select, .lms-slide-panel select, .lms-modal select');
        selects.forEach(function (sel) {
            if (sel.getAttribute('data-lms-no-search') === '1') return;
            var force = sel.getAttribute('data-lms-select') === '1' || !!sel.getAttribute('data-remote-url');
            if (force || sel.multiple || sel.options.length >= 6) {
                enhanceSelect(sel);
            }
        });
        initSmartForms(container);
    }

    window.LmsSelect = {
        enhance: enhanceSelect,
        initAll: initAll,
        refresh: function (sel) {
            var inst = instances.get(sel);
            if (inst) inst.refresh();
        },
        setValue: function (sel, val, text, optgroupLabel) {
            var inst = instances.get(sel);
            if (inst) {
                inst.setValue(val, text, optgroupLabel);
            } else if (sel) {
                var opt = sel.querySelector('option[value="' + val + '"]');
                if (!opt) {
                    opt = document.createElement('option');
                    opt.value = val;
                    opt.textContent = text;
                    sel.appendChild(opt);
                }
                sel.value = String(val);
            }
        }
    };

    document.addEventListener('DOMContentLoaded', function () { initAll(document); });
    document.addEventListener('htmx:afterSwap', function (evt) { initAll(evt.detail && evt.detail.target ? evt.detail.target : document); });
})();
