/* CSOJ LMS Fullscreen Cinema Auto-Hide HUD Controller for PPTX & PDF Decks */
(function () {
    'use strict';

    function isStageFullscreen(stage) {
        var fsEl = document.fullscreenElement || document.webkitFullscreenElement || document.mozFullScreenElement;
        return !!fsEl && (fsEl === stage || stage.contains(fsEl));
    }

    function attachHud(stage) {
        if (!stage || stage.dataset.deckHudAttached === '1') return;
        stage.dataset.deckHudAttached = '1';

        var bar = stage.querySelector(':scope > .lms-deck-bar') || stage.querySelector('.lms-deck-bar');
        var prog = stage.querySelector(':scope > .lms-deck-progress') || stage.querySelector('.lms-deck-progress');
        if (!bar) return;

        // Wrap progress + bar into .lms-deck-dock so fullscreen slides them cleanly as one unit
        var dock = stage.querySelector(':scope > .lms-deck-dock');
        if (!dock) {
            dock = document.createElement('div');
            dock.className = 'lms-deck-dock';
            if (prog && prog.parentNode === stage) {
                stage.insertBefore(dock, prog);
                dock.appendChild(prog);
                dock.appendChild(bar);
            } else {
                stage.insertBefore(dock, bar);
                dock.appendChild(bar);
            }
        }

        // Add fullscreen-only quick-hide button at right end of bar
        var barGroups = bar.querySelectorAll(':scope > .lms-deck-bar-group');
        var rightGroup = barGroups.length ? barGroups[barGroups.length - 1] : bar;
        var hideBtn = document.createElement('button');
        hideBtn.type = 'button';
        hideBtn.className = 'lms-deck-btn is-icon lms-deck-fs-only';
        hideBtn.title = 'Ẩn thanh điều khiển (phím H để hiện/ẩn)';
        hideBtn.innerHTML = '<i class="fa fa-chevron-down"></i>';
        rightGroup.appendChild(hideBtn);

        // Add subtle bottom hover hotspot + floating reveal pill (visible ONLY in fullscreen when dock is hidden)
        var hotspot = document.createElement('div');
        hotspot.className = 'lms-deck-fs-hotspot';
        var pill = document.createElement('button');
        pill.type = 'button';
        pill.className = 'lms-deck-fs-pill';
        pill.title = 'Hiện thanh điều khiển (di chuột xuống cạnh dưới hoặc bấm H)';
        pill.innerHTML = '<i class="fa fa-chevron-up"></i> <span>Điều khiển</span>';
        hotspot.appendChild(pill);
        stage.appendChild(hotspot);

        var hideTimer = null;
        var hoveringDock = false;

        function hasOpenPopover() {
            return !!dock.querySelector('.lms-deck-popover.is-open');
        }

        function clearHideTimer() {
            if (hideTimer) {
                clearTimeout(hideTimer);
                hideTimer = null;
            }
        }

        function hideHud() {
            clearHideTimer();
            if (!isStageFullscreen(stage)) return;
            if (hoveringDock || hasOpenPopover()) return;
            stage.classList.remove('is-hud-open');
        }

        function scheduleHide(delayMs) {
            clearHideTimer();
            if (!isStageFullscreen(stage)) return;
            hideTimer = setTimeout(hideHud, delayMs || 2200);
        }

        function showHud(autoHideMs) {
            if (!isStageFullscreen(stage)) return;
            stage.classList.add('is-hud-open');
            if (autoHideMs !== false && !hoveringDock && !hasOpenPopover()) {
                scheduleHide(autoHideMs || 2400);
            } else {
                clearHideTimer();
            }
        }

        hideBtn.addEventListener('click', function (ev) {
            ev.stopPropagation();
            hoveringDock = false;
            clearHideTimer();
            // Close any open popover before hiding
            dock.querySelectorAll('.lms-deck-popover.is-open').forEach(function (p) {
                p.classList.remove('is-open');
            });
            stage.classList.remove('is-hud-open');
        });

        hotspot.addEventListener('mouseenter', function () {
            showHud(2600);
        });
        pill.addEventListener('click', function (ev) {
            ev.stopPropagation();
            showHud(3200);
        });

        dock.addEventListener('mouseenter', function () {
            hoveringDock = true;
            clearHideTimer();
            if (isStageFullscreen(stage)) stage.classList.add('is-hud-open');
        });
        dock.addEventListener('mouseleave', function () {
            hoveringDock = false;
            if (isStageFullscreen(stage) && !hasOpenPopover()) {
                scheduleHide(1800);
            }
        });
        dock.addEventListener('touchstart', function () {
            clearHideTimer();
            if (isStageFullscreen(stage)) stage.classList.add('is-hud-open');
        }, { passive: true });

        // Moving pointer near bottom edge of stage (works for PDF viewport and outer edges of PPTX)
        stage.addEventListener('mousemove', function (ev) {
            if (!isStageFullscreen(stage)) return;
            var rect = stage.getBoundingClientRect();
            if (rect.bottom - ev.clientY <= 68) {
                showHud(2400);
            }
        }, { passive: true });

        // Tapping outside dock on PDF viewport in fullscreen hides the dock immediately
        stage.addEventListener('click', function (ev) {
            if (!isStageFullscreen(stage)) return;
            if (!stage.classList.contains('is-hud-open')) return;
            if (dock.contains(ev.target) || hotspot.contains(ev.target)) return;
            hoveringDock = false;
            clearHideTimer();
            stage.classList.remove('is-hud-open');
        });

        // Keyboard shortcut 'H' toggles HUD in fullscreen
        document.addEventListener('keydown', function (ev) {
            if (!isStageFullscreen(stage)) return;
            if (ev.target && /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName)) return;
            if (ev.key === 'h' || ev.key === 'H') {
                ev.preventDefault();
                if (stage.classList.contains('is-hud-open')) {
                    hoveringDock = false;
                    clearHideTimer();
                    stage.classList.remove('is-hud-open');
                } else {
                    showHud(3200);
                }
            }
        });

        function onFsChange() {
            clearHideTimer();
            hoveringDock = false;
            if (isStageFullscreen(stage)) {
                // Show briefly on entering fullscreen so user sees Exit/Hide controls, then tuck away cleanly
                stage.classList.add('is-hud-open');
                scheduleHide(1600);
            } else {
                stage.classList.remove('is-hud-open');
            }
        }
        document.addEventListener('fullscreenchange', onFsChange);
        document.addEventListener('webkitfullscreenchange', onFsChange);
        document.addEventListener('mozfullscreenchange', onFsChange);
    }

    function bootAll() {
        document.querySelectorAll('.lms-deck-stage').forEach(attachHud);
    }

    window.initLmsDeckHud = attachHud;
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bootAll);
    } else {
        bootAll();
    }
})();
