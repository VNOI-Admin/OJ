/* CSOJ LMS Smart Responsive Navigation: Grouped Functional Dropdowns, Priority+ Auto-Overflow, Compact Mode, Collapsible Hide/Show & Mobile Drawer */
(function () {
    'use strict';

    var gettext = (typeof window.gettext === 'function') ? window.gettext : function (s) { return s; };
    var STORAGE_KEY = 'csoj_lms_nav_mode'; // 'normal' | 'compact' | 'hidden'

    function getSavedMode() {
        try {
            var v = localStorage.getItem(STORAGE_KEY);
            if (v === 'normal' || v === 'compact' || v === 'hidden') return v;
        } catch (e) {}
        return 'normal';
    }

    function saveMode(mode) {
        try {
            localStorage.setItem(STORAGE_KEY, mode);
        } catch (e) {}
    }

    function initLmsNav() {
        var bar = document.getElementById('lms-nav-bar');
        var list = document.getElementById('lms-nav-items');
        var moreWrap = document.getElementById('lms-nav-more-wrap');
        var moreBtn = document.getElementById('lms-nav-more-btn');
        var moreMenu = document.getElementById('lms-nav-more-menu');
        var moreCount = document.getElementById('lms-nav-more-count');
        var compactBtn = document.getElementById('lms-nav-compact-btn');
        var hideBtn = document.getElementById('lms-nav-hide-btn');
        var showBtn = document.getElementById('lms-nav-show-btn');
        var mobileToggle = document.getElementById('lms-nav-mobile-toggle');

        if (!bar || !list) return;

        // Snapshot canonical order of top-level nav items (both direct links and grouped dropdowns)
        var allItems = Array.prototype.slice.call(list.children).filter(function (el) {
            return el.classList && el.classList.contains('lms-nav-item');
        });
        allItems.forEach(function (el) {
            if (el.tagName === 'A' && !el.getAttribute('title')) {
                el.setAttribute('title', (el.textContent || '').trim());
            }
        });

        var allGroups = Array.prototype.slice.call(bar.querySelectorAll('.lms-nav-group'));

        function closeAllGroups(exceptEl) {
            allGroups.forEach(function (grp) {
                if (grp !== exceptEl) {
                    grp.classList.remove('open');
                    var btn = grp.querySelector('.lms-nav-group-btn');
                    if (btn) btn.setAttribute('aria-expanded', 'false');
                }
            });
        }

        function closeMoreDropdown() {
            if (moreWrap) moreWrap.classList.remove('open');
            if (moreBtn) moreBtn.setAttribute('aria-expanded', 'false');
        }

        // Bind functional group dropdown toggles
        allGroups.forEach(function (grp) {
            var btn = grp.querySelector('.lms-nav-group-btn');
            if (!btn) return;
            btn.addEventListener('click', function (e) {
                if (window.innerWidth <= 768) return; // Mobile shows sub-items expanded in grid
                e.stopPropagation();
                var willOpen = !grp.classList.contains('open');
                closeAllGroups(grp);
                closeMoreDropdown();
                grp.classList.toggle('open', willOpen);
                btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            });
        });

        function applyMode(mode) {
            bar.classList.remove('is-compact', 'is-hidden');
            if (mode === 'compact') {
                bar.classList.add('is-compact');
            } else if (mode === 'hidden') {
                bar.classList.add('is-hidden');
            }
            if (compactBtn) {
                compactBtn.classList.toggle('is-on', mode === 'compact');
                compactBtn.title = (mode === 'compact') ? gettext('Chuyển sang menu đầy đủ chữ') : gettext('Thu gọn menu chỉ hiện icon');
            }
            if (showBtn) {
                showBtn.style.display = (mode === 'hidden') ? 'inline-flex' : 'none';
            }
            saveMode(mode);
            if (mode !== 'hidden') {
                reflowPriorityNav();
            }
        }

        function totalChildrenWidth() {
            var sum = 0;
            var children = list.children;
            for (var i = 0; i < children.length; i++) {
                sum += children[i].offsetWidth + 4;
            }
            return sum;
        }

        function appendItemToMoreMenu(el) {
            if (el.classList.contains('lms-nav-group')) {
                // Flatten grouped links cleanly inside the "Thêm ▾" menu with a heading
                var wrap = document.createElement('div');
                wrap.className = 'lms-more-group-clone';
                var btnLbl = el.querySelector('.lms-nav-group-btn .lms-nav-lbl');
                var h = document.createElement('div');
                h.className = 'lms-nav-group-heading';
                h.textContent = btnLbl ? btnLbl.textContent.trim() : gettext('Khác');
                wrap.appendChild(h);
                el.querySelectorAll('.lms-nav-group-menu a').forEach(function (lnk) {
                    wrap.appendChild(lnk.cloneNode(true));
                });
                moreMenu.insertBefore(wrap, moreMenu.firstChild);
                el.style.display = 'none';
            } else {
                moreMenu.insertBefore(el, moreMenu.firstChild);
            }
        }

        function reflowPriorityNav() {
            if (!moreWrap || !moreMenu || bar.classList.contains('is-hidden')) return;

            // Restore all items back into the primary bar first
            moreMenu.innerHTML = '';
            allItems.forEach(function (el) {
                el.style.display = '';
                list.appendChild(el);
            });
            moreWrap.style.display = 'none';

            // On mobile drawer layout (<= 768px), keep all items in the grid drawer
            if (window.innerWidth <= 768) {
                closeMoreDropdown();
                return;
            }

            if (totalChildrenWidth() <= list.clientWidth + 2) {
                return;
            }

            // Reserve space for "Thêm ▾", then move overflowing trailing items
            moreWrap.style.display = 'inline-flex';
            var moved = [];
            for (var i = allItems.length - 1; i >= 1; i--) {
                if (totalChildrenWidth() <= list.clientWidth + 2) break;
                moved.unshift(allItems[i]);
                appendItemToMoreMenu(allItems[i]);
            }

            if (moved.length === 0) {
                moreWrap.style.display = 'none';
            } else {
                if (moreCount) moreCount.textContent = '(' + moved.length + ')';
                var hasActiveInMore = moved.some(function (el) { return el.classList.contains('active'); });
                if (moreBtn) moreBtn.classList.toggle('active', hasActiveInMore);
            }
        }

        if (moreBtn && moreWrap) {
            moreBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                var willOpen = !moreWrap.classList.contains('open');
                closeAllGroups(null);
                moreWrap.classList.toggle('open', willOpen);
                moreBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            });
        }

        if (compactBtn) {
            compactBtn.addEventListener('click', function () {
                var next = bar.classList.contains('is-compact') ? 'normal' : 'compact';
                applyMode(next);
            });
        }

        if (hideBtn) {
            hideBtn.addEventListener('click', function () {
                closeAllGroups(null);
                closeMoreDropdown();
                applyMode('hidden');
            });
        }

        if (showBtn) {
            showBtn.addEventListener('click', function () {
                applyMode('normal');
            });
        }

        if (mobileToggle) {
            mobileToggle.addEventListener('click', function () {
                var opened = bar.classList.toggle('mobile-open');
                mobileToggle.setAttribute('aria-expanded', opened ? 'true' : 'false');
            });
        }

        document.addEventListener('click', function (e) {
            if (moreWrap && !moreWrap.contains(e.target)) {
                closeMoreDropdown();
            }
            if (!e.target.closest || !e.target.closest('.lms-nav-group')) {
                closeAllGroups(null);
            }
            // Also handle reusable .lms-action-menu dropdowns anywhere in LMS pages
            var actionBtn = e.target.closest ? e.target.closest('.lms-action-menu-btn') : null;
            if (actionBtn) {
                var parentMenu = actionBtn.closest('.lms-action-menu');
                var willOpen = parentMenu && !parentMenu.classList.contains('open');
                document.querySelectorAll('.lms-action-menu.open').forEach(function (m) {
                    if (m !== parentMenu) {
                        m.classList.remove('open');
                        var b = m.querySelector('.lms-action-menu-btn');
                        if (b) b.setAttribute('aria-expanded', 'false');
                    }
                });
                if (parentMenu) {
                    parentMenu.classList.toggle('open', willOpen);
                    actionBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
                }
                return;
            }
            if (!e.target.closest || !e.target.closest('.lms-action-menu')) {
                document.querySelectorAll('.lms-action-menu.open').forEach(function (m) {
                    m.classList.remove('open');
                    var b = m.querySelector('.lms-action-menu-btn');
                    if (b) b.setAttribute('aria-expanded', 'false');
                });
            }
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') {
                closeMoreDropdown();
                closeAllGroups(null);
                document.querySelectorAll('.lms-action-menu.open').forEach(function (m) {
                    m.classList.remove('open');
                    var b = m.querySelector('.lms-action-menu-btn');
                    if (b) b.setAttribute('aria-expanded', 'false');
                });
            }
        });

        var resizeTimer = null;
        window.addEventListener('resize', function () {
            if (resizeTimer) clearTimeout(resizeTimer);
            resizeTimer = setTimeout(reflowPriorityNav, 80);
        });

        if (typeof ResizeObserver !== 'undefined') {
            try {
                var ro = new ResizeObserver(function () {
                    if (resizeTimer) clearTimeout(resizeTimer);
                    resizeTimer = setTimeout(reflowPriorityNav, 50);
                });
                ro.observe(bar);
            } catch (e) {}
        }

        applyMode(getSavedMode());
        setTimeout(reflowPriorityNav, 250);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initLmsNav);
    } else {
        initLmsNav();
    }
})();
