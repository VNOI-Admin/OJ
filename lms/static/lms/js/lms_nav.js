/* CSOJ LMS Smart Responsive Navigation: Priority+ Auto-Overflow ("Thêm ▾"), Compact Mode, Collapsible Hide/Show & Mobile Drawer */
(function () {
    'use strict';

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

        // Snapshot canonical order of nav links once
        var allItems = Array.prototype.slice.call(list.querySelectorAll('a.lms-nav-item'));
        allItems.forEach(function (a) {
            if (!a.getAttribute('title')) {
                a.setAttribute('title', (a.textContent || '').trim());
            }
        });

        function closeMoreDropdown() {
            if (moreWrap) moreWrap.classList.remove('open');
            if (moreBtn) moreBtn.setAttribute('aria-expanded', 'false');
        }

        function applyMode(mode) {
            bar.classList.remove('is-compact', 'is-hidden');
            if (mode === 'compact') {
                bar.classList.add('is-compact');
            } else if (mode === 'hidden') {
                bar.classList.add('is-hidden');
            }
            if (compactBtn) {
                compactBtn.classList.toggle('is-on', mode === 'compact');
                compactBtn.title = (mode === 'compact') ? 'Chuyển sang menu đầy đủ chữ' : 'Thu gọn menu chỉ hiện icon';
            }
            if (showBtn) {
                showBtn.style.display = (mode === 'hidden') ? 'inline-flex' : 'none';
            }
            saveMode(mode);
            if (mode !== 'hidden') {
                reflowPriorityNav();
            }
        }

        function reflowPriorityNav() {
            if (!moreWrap || !moreMenu || bar.classList.contains('is-hidden')) return;

            // On mobile drawer layout (<= 768px), keep all items in the grid drawer without Priority+ splitting
            if (window.innerWidth <= 768) {
                allItems.forEach(function (a) { list.appendChild(a); });
                moreWrap.style.display = 'none';
                closeMoreDropdown();
                return;
            }

            // 1. Move all items back into the primary bar first to measure accurately
            allItems.forEach(function (a) { list.appendChild(a); });
            moreWrap.style.display = 'none';
            moreMenu.innerHTML = '';

            // Check if everything fits without overflow
            var maxScroll = list.scrollWidth;
            var avail = list.clientWidth;
            if (maxScroll <= avail + 2) {
                return;
            }

            // 2. Reserve space for the "Thêm ▾" trigger, then move overflowing trailing items into dropdown
            moreWrap.style.display = 'inline-flex';
            var moved = [];
            for (var i = allItems.length - 1; i >= 1; i--) {
                if (list.scrollWidth <= list.clientWidth + 2) break;
                moved.unshift(allItems[i]);
                moreMenu.insertBefore(allItems[i], moreMenu.firstChild);
            }

            if (moved.length === 0) {
                moreWrap.style.display = 'none';
            } else {
                if (moreCount) moreCount.textContent = '(' + moved.length + ')';
                var hasActiveInMore = moved.some(function (a) { return a.classList.contains('active'); });
                if (moreBtn) moreBtn.classList.toggle('active', hasActiveInMore);
            }
        }

        if (moreBtn && moreWrap) {
            moreBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                var willOpen = !moreWrap.classList.contains('open');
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
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') closeMoreDropdown();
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
        // Extra pass after web fonts / FontAwesome settle
        setTimeout(reflowPriorityNav, 250);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initLmsNav);
    } else {
        initLmsNav();
    }
})();
