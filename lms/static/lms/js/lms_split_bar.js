/* Global flexible 2-column split width bar for CSOJ LMS workspaces.
 * Automatically attaches a compact [70/30 | 60/40 | 50/50 | 40/60 | 30/70 | 100%] bar
 * above every desktop 2-column workspace container and persists the choice in localStorage.
 */
(function () {
    'use strict';

    var PRESETS = [
        { key: '70-30', label: '70 / 30', cols: 'minmax(0, 7fr) minmax(0, 3fr)', title: 'Cột trái 70% · Cột phải 30%' },
        { key: '60-40', label: '60 / 40', cols: 'minmax(0, 6fr) minmax(0, 4fr)', title: 'Cột trái 60% · Cột phải 40%' },
        { key: '50-50', label: '50 / 50', cols: 'minmax(0, 1fr) minmax(0, 1fr)', title: 'Chia đều 50% / 50%' },
        { key: '40-60', label: '40 / 60', cols: 'minmax(0, 4fr) minmax(0, 6fr)', title: 'Cột trái 40% · Cột phải 60%' },
        { key: '30-70', label: '30 / 70', cols: 'minmax(0, 3fr) minmax(0, 7fr)', title: 'Cột trái 30% · Cột phải 70%' },
        { key: 'stack', label: '100%', icon: 'fa-bars', cols: 'minmax(0, 1fr)', title: 'Xếp trên / dưới để mỗi khung rộng 100%' }
    ];

    var SELECTOR = '.lms-grid-2, .lms-builder-layout, .lms-dash-charts-grid, .lms-dash-stu-grid, [data-lms-split="1"]';

    function visibleElementChildren(el) {
        var out = [];
        for (var i = 0; i < el.children.length; i++) {
            var ch = el.children[i];
            var tag = ch.tagName;
            if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEMPLATE') continue;
            if (ch.hidden) continue;
            var cs = window.getComputedStyle(ch);
            if (cs.display === 'none') continue;
            out.push(ch);
        }
        return out;
    }

    function isInsideModalOrSplit(el) {
        if (el.closest('[data-lms-no-split], .lms-split-workspace, #lms-split-root, .lms-modal, [role="dialog"]')) {
            return true;
        }
        var cur = el.parentElement;
        while (cur && cur !== document.body) {
            var pos = window.getComputedStyle(cur).position;
            if (pos === 'fixed') return true;
            cur = cur.parentElement;
        }
        return false;
    }

    function isSmallFormRow(el, children) {
        // Never attach a split bar to tiny 2-input rows inside forms (e.g. "Start Date | End Date")
        var hasStructuralPane = children.some(function (c) {
            return c.classList.contains('lms-card') ||
                c.classList.contains('lms-panel') ||
                c.classList.contains('lms-dash-chart-card') ||
                c.classList.contains('lms-builder-col') ||
                c.tagName === 'SECTION' ||
                c.querySelector('.lms-card, table, .lms-table, iframe, canvas, .monaco-editor');
        });
        if (hasStructuralPane) return false;
        if (el.closest('form') && el.getBoundingClientRect().height < 160) return true;
        if (el.getBoundingClientRect().height < 105) return true;
        return false;
    }

    function detectInitialPresetKey(el, children) {
        if (el.classList.contains('lms-builder-layout')) return '60-40';
        var r0 = children[0].getBoundingClientRect().width;
        var r1 = children[1].getBoundingClientRect().width;
        if (r0 > 0 && r1 > 0) {
            var pct = (r0 / (r0 + r1)) * 100;
            if (pct >= 65) return '70-30';
            if (pct >= 55) return '60-40';
            if (pct <= 35) return '30-70';
            if (pct <= 45) return '40-60';
        }
        return '50-50';
    }

    function applyPreset(el, bar, key, persistKey, skipResize) {
        var preset = PRESETS.find(function (p) { return p.key === key; }) || PRESETS[2];
        el.setAttribute('data-lms-split-ratio', preset.key);
        if (window.innerWidth > 900) {
            el.style.setProperty('grid-template-columns', preset.cols, 'important');
        } else {
            el.style.removeProperty('grid-template-columns');
        }
        el.classList.toggle('lms-split-stacked', preset.key === 'stack');

        bar.querySelectorAll('.lms-auto-split-btn').forEach(function (btn) {
            var act = btn.getAttribute('data-ratio') === preset.key;
            btn.classList.toggle('is-active', act);
            btn.setAttribute('aria-pressed', act ? 'true' : 'false');
        });

        if (persistKey) {
            try { window.localStorage.setItem(persistKey, preset.key); } catch (e) {}
        }
        if (!skipResize) {
            window.setTimeout(function () {
                try { window.dispatchEvent(new Event('resize')); } catch (e) {}
            }, 35);
        }
    }

    var managed = [];

    function initSplitBars() {
        var nodes = document.querySelectorAll(SELECTOR);
        var idx = 0;
        nodes.forEach(function (el) {
            if (el.getAttribute('data-lms-split-init') === '1') return;
            if (isInsideModalOrSplit(el)) return;

            var children = visibleElementChildren(el);
            if (children.length !== 2) return;
            if (isSmallFormRow(el, children)) return;

            el.setAttribute('data-lms-split-init', '1');
            // Ensure both grid children can shrink cleanly without overflowing their column
            children[0].style.minWidth = '0';
            children[1].style.minWidth = '0';

            var myIdx = idx++;
            var storageKey = 'lms_split_ratio::' + window.location.pathname + '::' + myIdx;
            var defaultKey = detectInitialPresetKey(el, children);
            var savedKey = null;
            try { savedKey = window.localStorage.getItem(storageKey); } catch (e) {}
            var activeKey = PRESETS.some(function (p) { return p.key === savedKey; }) ? savedKey : defaultKey;

            var bar = document.createElement('div');
            bar.className = 'lms-auto-split-bar lms-hide-in-fs';
            bar.setAttribute('role', 'group');
            bar.setAttribute('aria-label', 'Tỷ lệ phân chia 2 cột');

            var lbl = document.createElement('span');
            lbl.className = 'lms-auto-split-label';
            lbl.innerHTML = '<i class="fa fa-columns" aria-hidden="true"></i> Chia cột:';
            bar.appendChild(lbl);

            var grp = document.createElement('div');
            grp.className = 'lms-auto-split-group';
            PRESETS.forEach(function (p) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'lms-auto-split-btn';
                btn.setAttribute('data-ratio', p.key);
                btn.title = p.title;
                btn.innerHTML = p.icon
                    ? '<i class="fa ' + p.icon + '" aria-hidden="true"></i> ' + p.label
                    : p.label;
                btn.addEventListener('click', function () {
                    applyPreset(el, bar, p.key, storageKey, false);
                });
                grp.appendChild(btn);
            });
            bar.appendChild(grp);

            el.parentNode.insertBefore(bar, el);
            managed.push({ el: el, bar: bar, storageKey: storageKey });

            // Only override inline grid-template-columns immediately if user explicitly saved a preference
            if (savedKey) {
                applyPreset(el, bar, activeKey, null, true);
            } else {
                bar.querySelectorAll('.lms-auto-split-btn').forEach(function (btn) {
                    var act = btn.getAttribute('data-ratio') === activeKey;
                    btn.classList.toggle('is-active', act);
                    btn.setAttribute('aria-pressed', act ? 'true' : 'false');
                });
                el.setAttribute('data-lms-split-ratio', activeKey);
            }
        });
    }

    var resizeTimer = null;
    window.addEventListener('resize', function () {
        if (resizeTimer) window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(function () {
            managed.forEach(function (item) {
                var curKey = item.el.getAttribute('data-lms-split-ratio');
                if (!curKey) return;
                if (window.innerWidth <= 900) {
                    item.el.style.removeProperty('grid-template-columns');
                } else {
                    var preset = PRESETS.find(function (p) { return p.key === curKey; });
                    if (preset) {
                        var saved = null;
                        try { saved = window.localStorage.getItem(item.storageKey); } catch (e) {}
                        if (saved) {
                            item.el.style.setProperty('grid-template-columns', preset.cols, 'important');
                        }
                    }
                }
            });
        }, 120);
    });

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initSplitBars);
    } else {
        initSplitBars();
    }

    /* Meaningful Classroom Card Color Accent Switcher (Môn học / Khối lớp / Giáo viên) */
    function initClassroomColorMode() {
        var PALETTE = ['#2563eb', '#059669', '#7c3aed', '#ea580c', '#0891b2', '#dc2626', '#db2777', '#4f46e5'];
        var GRADE_COLORS = {
            '10': '#2563eb',
            '11': '#7c3aed',
            '12': '#ea580c'
        };
        var MODES = [
            { key: 'subject', label: 'Môn học' },
            { key: 'grade', label: 'Khối lớp' },
            { key: 'teacher', label: 'Giáo viên' }
        ];
        var STORAGE_KEY = 'lms_cls_color_mode';

        function hashColor(str) {
            var h = 0;
            for (var i = 0; i < str.length; i++) {
                h = ((h << 5) - h) + str.charCodeAt(i);
                h |= 0;
            }
            return PALETTE[Math.abs(h) % PALETTE.length];
        }

        function gradeColor(lbl) {
            if (lbl.indexOf('10') !== -1) return GRADE_COLORS['10'];
            if (lbl.indexOf('11') !== -1) return GRADE_COLORS['11'];
            if (lbl.indexOf('12') !== -1) return GRADE_COLORS['12'];
            return '#059669';
        }

        document.querySelectorAll('.lms-cls-grid[data-lms-cls-colorable="1"]').forEach(function (grid) {
            if (grid.getAttribute('data-lms-color-init') === '1') return;
            var cards = Array.prototype.slice.call(grid.querySelectorAll(':scope > .lms-cls-card'));
            if (!cards.length) return;
            grid.setAttribute('data-lms-color-init', '1');

            var bar = document.createElement('div');
            bar.className = 'lms-cls-color-bar';

            var legendBox = document.createElement('div');
            legendBox.className = 'lms-cls-legend-items';
            bar.appendChild(legendBox);

            var modeGroup = document.createElement('div');
            modeGroup.className = 'lms-cls-mode-group';
            var modeLbl = document.createElement('span');
            modeLbl.className = 'lms-auto-split-label';
            modeLbl.innerHTML = '<i class="fa fa-paint-brush" aria-hidden="true"></i> Màu viền theo:';
            modeGroup.appendChild(modeLbl);

            function applyColorMode(mode) {
                var legendMap = new Map();
                var teacherOrder = [];
                cards.forEach(function (c) {
                    var t = c.getAttribute('data-teacher') || 'Khác';
                    if (teacherOrder.indexOf(t) === -1) teacherOrder.push(t);
                });

                cards.forEach(function (c) {
                    var label = '';
                    var color = '#2563eb';
                    if (mode === 'grade') {
                        label = c.getAttribute('data-grade') || 'Chuyên đề / Khác';
                        color = gradeColor(label);
                    } else if (mode === 'teacher') {
                        label = c.getAttribute('data-teacher') || 'Chưa phân công';
                        var ti = teacherOrder.indexOf(label);
                        color = PALETTE[(ti >= 0 ? ti : 0) % PALETTE.length];
                    } else {
                        label = c.getAttribute('data-subject') || 'Chưa gắn môn';
                        color = c.getAttribute('data-subject-color') || hashColor(label);
                    }
                    c.style.setProperty('--cls-accent', color);
                    if (!legendMap.has(label)) legendMap.set(label, color);
                });

                var html = '';
                legendMap.forEach(function (col, lbl) {
                    html += '<span class="lms-cls-legend-chip"><span class="lms-cls-legend-dot" style="background:' + col + ';"></span>' +
                        lbl.replace(/</g, '&lt;') + '</span>';
                });
                legendBox.innerHTML = html;

                modeGroup.querySelectorAll('.lms-cls-mode-btn').forEach(function (b) {
                    b.classList.toggle('is-active', b.getAttribute('data-mode') === mode);
                });
            }

            MODES.forEach(function (m) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'lms-cls-mode-btn';
                btn.setAttribute('data-mode', m.key);
                btn.textContent = m.label;
                btn.addEventListener('click', function () {
                    try { window.localStorage.setItem(STORAGE_KEY, m.key); } catch (e) {}
                    applyColorMode(m.key);
                });
                modeGroup.appendChild(btn);
            });
            bar.appendChild(modeGroup);
            grid.parentNode.insertBefore(bar, grid);

            var saved = null;
            try { saved = window.localStorage.getItem(STORAGE_KEY); } catch (e) {}
            var initMode = MODES.some(function (m) { return m.key === saved; }) ? saved : 'subject';
            applyColorMode(initMode);
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initClassroomColorMode);
    } else {
        initClassroomColorMode();
    }
})();
