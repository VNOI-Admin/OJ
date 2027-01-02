/* CSOJ LMS Unified Base Shell Engine (Classroom & Open QR/Link):
   Server Timer, Fullscreen Lockdown (PC/Android + iOS fallback), Anti-Inspect, Anti-Copy, postMessage Bridge, Reading Heartbeat */
(function () {
    'use strict';

    var gettext = (typeof window.gettext === 'function') ? window.gettext : function (s) { return s; };

    function isEditableElement(el) {
        if (!el) return false;
        var tag = (el.tagName || '').toUpperCase();
        return tag === 'INPUT' || tag === 'TEXTAREA' || el.isContentEditable;
    }

    function wipeExamDomImmediately() {
        var iframeEl = document.getElementById('lms-sandbox-iframe');
        if (iframeEl) {
            try { iframeEl.setAttribute('src', 'about:blank'); } catch (e) {}
            iframeEl.removeAttribute('data-src');
        }
        var examEl = document.getElementById('lms-exam-content');
        if (examEl) {
            examEl.innerHTML = '<div class="alert alert-info" style="margin:12px 0;"><i class="fa fa-lock"></i> ' + gettext('Bài làm đã được nộp hoặc kết thúc. Đang tải lại trạng thái mới nhất...') + '</div>';
        }
    }

    window.lmsMarkExamSubmitted = function (lockKey) {
        if (!lockKey) return;
        try { sessionStorage.setItem('lms_exam_done_' + lockKey, '1'); } catch (e) {}
    };

    window.lmsInstallNoBackGuard = function (lockKey, redirectUrl) {
        function checkAndBounce(ev) {
            var isBfCache = !!(ev && ev.persisted);
            var isBackNav = false;
            try {
                var navs = window.performance && window.performance.getEntriesByType && window.performance.getEntriesByType('navigation');
                if (navs && navs[0] && navs[0].type === 'back_forward') isBackNav = true;
            } catch (e) {}
            var markedDone = false;
            if (lockKey) {
                try { markedDone = sessionStorage.getItem('lms_exam_done_' + lockKey) === '1'; } catch (e) {}
            }
            if (markedDone || isBfCache || isBackNav) {
                wipeExamDomImmediately();
                window.location.replace(redirectUrl || window.location.pathname);
            }
        }
        window.addEventListener('pageshow', checkAndBounce);
        if (lockKey) {
            try {
                if (sessionStorage.getItem('lms_exam_done_' + lockKey) === '1') {
                    wipeExamDomImmediately();
                    window.location.replace(redirectUrl || window.location.pathname);
                }
            } catch (e) {}
        }
    };

    window.initLmsShell = function (cfg) {
        var csrfToken = cfg.csrfToken || '';
        var rootEl = document.getElementById('lms-shell-root');
        var examContentEl = document.getElementById('lms-exam-content');
        var timerEl = document.getElementById('lms-timer-display');
        var timerPillEl = document.getElementById('lms-timer-pill');
        var alertBanner = document.getElementById('lms-anticheat-banner');

        // Keep sticky header bar positioned cleanly right below CSOJ's fixed top navbar (0px in fullscreen / minimal mode)
        function updateStickyTopOffset() {
            if (!rootEl) return;
            var inFs = !!(document.fullscreenElement === rootEl || document.webkitFullscreenElement === rootEl || rootEl.classList.contains('lms-is-fullscreen'));
            if (inFs) {
                rootEl.style.setProperty('--lms-sticky-top', '0px');
                return;
            }
            var topOffset = 0;
            var navEl = document.querySelector('body > nav, nav#navigation, header > nav');
            if (navEl) {
                var st = window.getComputedStyle(navEl);
                if (st && st.position === 'fixed' && st.display !== 'none' && st.visibility !== 'hidden') {
                    var rect = navEl.getBoundingClientRect();
                    if (rect.height > 0 && rect.top <= 4) {
                        topOffset = Math.ceil(rect.bottom);
                    }
                }
            }
            rootEl.style.setProperty('--lms-sticky-top', topOffset + 'px');
        }
        updateStickyTopOffset();
        window.addEventListener('resize', updateStickyTopOffset, { passive: true });
        document.addEventListener('fullscreenchange', updateStickyTopOffset);
        document.addEventListener('webkitfullscreenchange', updateStickyTopOffset);
        var statusEl = document.getElementById('lms-shell-status');
        var violBadge = document.getElementById('lms-violation-badge');
        var iframe = document.getElementById('lms-sandbox-iframe');
        var isLocked = !!cfg.isLocked;
        var hasEnteredFullscreen = false;
        var isSubmitting = false;
        var shellLockKey = cfg.lockKey || (cfg.attemptId ? ('attempt_' + cfg.attemptId) : '');
        var postSubmitTarget = cfg.receiptUrl || cfg.postSubmitUrl || window.location.pathname;

        // Install universal Back-button / BFCache protection for all student exam sessions
        if (!cfg.isStaffView && !cfg.previewMode) {
            window.lmsInstallNoBackGuard(shellLockKey, postSubmitTarget);
        }

        function postJson(url, payload) {
            return fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken
                },
                body: JSON.stringify(payload),
                keepalive: true
            }).then(function (r) { return r.json(); });
        }

        function setStatus(text, type) {
            if (!statusEl) return;
            statusEl.textContent = text;
            statusEl.className = 'lms-badge ' + (type ? 'lms-badge-' + type : '');
        }

        function updateViolationBadge(count, maxSw) {
            if (!violBadge) return;
            if (count > 0) {
                violBadge.style.display = 'inline-flex';
                violBadge.textContent = gettext('Vi phạm:') + ' ' + count + (maxSw > 0 ? '/' + maxSw : '');
            }
        }

        // Restore persisted violation counter immediately on F5 reload
        if (cfg.initialViolationCount > 0) {
            updateViolationBadge(cfg.initialViolationCount, cfg.maxTabSwitches || 0);
        }

        function maskExamContent(hidden) {
            if (!examContentEl) return;
            if (hidden) {
                examContentEl.classList.add('lms-exam-masked');
            } else {
                examContentEl.classList.remove('lms-exam-masked');
            }
        }

        function loadDeferredIframe() {
            if (!iframe) return;
            var deferred = iframe.getAttribute('data-src');
            if (deferred && (!iframe.getAttribute('src') || iframe.getAttribute('src') === 'about:blank')) {
                iframe.setAttribute('src', deferred);
            }
        }

        var ua = navigator.userAgent || '';
        var isMobileDevice = /iPhone|iPad|iPod|Android|Mobile|Silk|Kindle|Zalo|FBAN|FBAV|Line\//i.test(ua)
            || (navigator.maxTouchPoints > 1 && window.innerWidth <= 1024);

        var supportsNativeFs = !!(
            (rootEl && (rootEl.requestFullscreen || rootEl.webkitRequestFullscreen))
            || document.documentElement.requestFullscreen
            || document.documentElement.webkitRequestFullscreen
        );
        // Mobile browsers (iOS Safari, Android Chrome, Zalo/FB WebView) abort native fullscreen on keyboard
        // open or toolbar transitions -> use rock-solid CSS Full-Viewport Lockdown on mobile (0 false strikes!)
        var useCssFullscreenMode = isMobileDevice || !supportsNativeFs;
        var fsGraceUntilMs = 0;

        function enterCssFullscreen() {
            useCssFullscreenMode = true;
            if (rootEl) rootEl.classList.add('lms-is-fullscreen');
            document.body.classList.add('lms-lockdown-scroll');
            updateStickyTopOffset();
            syncFullscreenBtn();
            return Promise.resolve(true);
        }

        function isInShellFullscreen() {
            return !!(
                document.fullscreenElement
                || document.webkitFullscreenElement
                || document.mozFullScreenElement
                || document.msFullscreenElement
                || (rootEl && rootEl.classList.contains('lms-is-fullscreen'))
            );
        }

        function exitShellFullscreen(keepMask) {
            if (rootEl) rootEl.classList.remove('lms-is-fullscreen');
            document.body.classList.remove('lms-lockdown-scroll');
            var gOv = document.getElementById('lms-fs-gate-overlay');
            var wOv = document.getElementById('lms-fs-warning-overlay');
            if (gOv) gOv.style.display = 'none';
            if (wOv && !keepMask) wOv.style.display = 'none';
            if (!keepMask) maskExamContent(false);
            try {
                if (document.fullscreenElement && document.exitFullscreen) {
                    document.exitFullscreen().catch(function () {});
                } else if (document.webkitFullscreenElement && document.webkitExitFullscreen) {
                    document.webkitExitFullscreen();
                } else if (document.mozFullScreenElement && document.mozCancelFullScreen) {
                    document.mozCancelFullScreen();
                } else if (document.msFullscreenElement && document.msExitFullscreen) {
                    document.msExitFullscreen();
                }
            } catch (e) {}
            updateStickyTopOffset();
            syncFullscreenBtn();
        }

        function requestShellFullscreen() {
            fsGraceUntilMs = Date.now() + 2500;
            if (useCssFullscreenMode) {
                return enterCssFullscreen();
            }
            var target = rootEl || document.documentElement;
            if (target.requestFullscreen) {
                return target.requestFullscreen().then(function () {
                    updateStickyTopOffset();
                    syncFullscreenBtn();
                    return true;
                }).catch(function () {
                    // Graceful fallback to CSS Full-Viewport Lockdown instead of blocking or counting violation
                    return enterCssFullscreen();
                });
            } else if (target.webkitRequestFullscreen) {
                try {
                    target.webkitRequestFullscreen();
                    updateStickyTopOffset();
                    syncFullscreenBtn();
                    return Promise.resolve(true);
                } catch (e) {
                    return enterCssFullscreen();
                }
            }
            return enterCssFullscreen();
        }

        // Dynamic Anti-Leak Watermark Overlay (traces leaked photos/screenshots on BOTH PC & Mobile)
        if (cfg.antiCheatEnabled && cfg.watermarkText && rootEl && !cfg.isStaffView && !cfg.previewMode) {
            try {
                var wmText = String(cfg.watermarkText).replace(/[<>&"']/g, ' ').slice(0, 80);
                var wmSvg = '<svg xmlns="http://www.w3.org/2000/svg" width="340" height="190">' +
                    '<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" ' +
                    'fill="#0f172a" fill-opacity="0.065" font-family="sans-serif" font-size="13" font-weight="700" ' +
                    'transform="rotate(-24 170 95)">' + wmText + '</text></svg>';
                var wmDiv = document.createElement('div');
                wmDiv.className = 'lms-anti-leak-watermark';
                wmDiv.style.backgroundImage = 'url("data:image/svg+xml;charset=utf-8,' + encodeURIComponent(wmSvg) + '")';
                rootEl.style.position = rootEl.style.position || 'relative';
                rootEl.appendChild(wmDiv);
            } catch (e) {}
        }

        var privacyBlurTimer = null;
        function flashPrivacyBlur(ms) {
            if (!examContentEl) return;
            examContentEl.classList.add('lms-privacy-blur');
            if (privacyBlurTimer) clearTimeout(privacyBlurTimer);
            privacyBlurTimer = setTimeout(function () {
                if (examContentEl) examContentEl.classList.remove('lms-privacy-blur');
            }, ms || 2200);
        }

        function lockExamUI(reasonMsg) {
            isLocked = true;
            if (typeof disarmMobileGestureGuard === 'function') disarmMobileGestureGuard();
            window.lmsMarkExamSubmitted(shellLockKey);
            if (iframe) {
                iframe.setAttribute('src', 'about:blank');
                iframe.removeAttribute('data-src');
            }
            if (examContentEl) {
                examContentEl.innerHTML = '';
                examContentEl.classList.add('lms-exam-masked');
            }
            setStatus(gettext('Đã bị khóa'), 'danger');
            if (alertBanner) {
                alertBanner.style.display = 'block';
                alertBanner.textContent = reasonMsg;
            }
            var warnOverlay = document.getElementById('lms-fs-warning-overlay');
            var warnText = document.getElementById('lms-fs-warning-text');
            var resumeBtn = document.getElementById('lms-fs-resume-btn');
            if (warnOverlay) {
                warnOverlay.style.display = 'flex';
                if (warnText) warnText.textContent = reasonMsg;
                if (resumeBtn) {
                    if (cfg.receiptUrl) {
                        resumeBtn.style.display = 'inline-flex';
                        resumeBtn.textContent = gettext('Xem biên nhận bài làm');
                        resumeBtn.onclick = function () { window.location.replace(cfg.receiptUrl); };
                    } else {
                        resumeBtn.style.display = 'none';
                    }
                }
            } else if (cfg.receiptUrl) {
                setTimeout(function () { window.location.replace(cfg.receiptUrl); }, 1200);
            }
        }

        // 1. Live Server-Synchronized Countdown Timer (resistant to client clock drift + zero-reload teacher extensions)
        var currentRemaining = (cfg.remainingSeconds != null) ? Math.max(0, parseInt(cfg.remainingSeconds, 10)) : null;
        var localAnchorMs = Date.now();
        var timerIsUnlimited = (currentRemaining === null);
        var lastExtensionCount = parseInt(cfg.initialExtensionCount || 0, 10) || 0;
        var timerHandle = null;
        var clockPollHandle = null;
        var timeoutFinalizing = false;
        var toastEl = null;
        var warned5m = (currentRemaining !== null && currentRemaining <= 300);
        var warned1m = (currentRemaining !== null && currentRemaining <= 60);

        function playGentleChime(beeps) {
            try {
                var AudioCtx = window.AudioContext || window.webkitAudioContext;
                if (!AudioCtx) return;
                var ctx = new AudioCtx();
                var count = beeps || 1;
                for (var i = 0; i < count; i++) {
                    var osc = ctx.createOscillator();
                    var gain = ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.value = count > 1 ? 880 : 660;
                    var t0 = ctx.currentTime + i * 0.22;
                    gain.gain.setValueAtTime(0.001, t0);
                    gain.gain.exponentialRampToValueAtTime(0.08, t0 + 0.02);
                    gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.16);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start(t0);
                    osc.stop(t0 + 0.17);
                }
                setTimeout(function () { try { ctx.close(); } catch (e) {} }, 900);
            } catch (e) {}
        }

        function showTimeSyncToast(message, isPositive) {
            if (!rootEl) return;
            if (!toastEl) {
                toastEl = document.createElement('div');
                toastEl.id = 'lms-time-sync-toast';
                toastEl.style.cssText = 'position:fixed; bottom:18px; right:18px; z-index:99999; max-width:360px; padding:11px 15px; border-radius:9px; font-weight:700; font-size:0.92em; box-shadow:0 8px 24px rgba(15,23,42,0.28); transition:opacity 0.25s ease;';
                // Append inside rootEl so notifications remain visible in native #lms-shell-root:fullscreen!
                (rootEl || document.body).appendChild(toastEl);
            }
            toastEl.style.background = isPositive ? '#059669' : '#d97706';
            toastEl.style.color = '#ffffff';
            toastEl.textContent = message;
            toastEl.style.opacity = '1';
            toastEl.style.display = 'block';
            clearTimeout(toastEl._hideTimer);
            toastEl._hideTimer = setTimeout(function () {
                if (toastEl) {
                    toastEl.style.opacity = '0';
                    setTimeout(function () { if (toastEl) toastEl.style.display = 'none'; }, 300);
                }
            }, 6500);
        }

        function formatSecs(s) {
            var h = Math.floor(s / 3600);
            var m = Math.floor((s % 3600) / 60);
            var sec = s % 60;
            var pad = function (n) { return n < 10 ? '0' + n : '' + n; };
            return (h > 0 ? pad(h) + ':' : '') + pad(m) + ':' + pad(sec);
        }

        function getLocalRemainingSeconds() {
            if (timerIsUnlimited || currentRemaining === null) return null;
            var elapsed = Math.floor((Date.now() - localAnchorMs) / 1000);
            return Math.max(0, currentRemaining - elapsed);
        }

        function notifyIframeTimeUpdate(remSecs, isUnlim, addedMins, totalExtra, reason) {
            if (cfg.enablePostMessage && iframe && iframe.contentWindow) {
                try {
                    iframe.contentWindow.postMessage({
                        type: 'CSOJ_LMS_TIME_UPDATE',
                        remainingSeconds: remSecs,
                        isUnlimited: !!isUnlim,
                        addedMinutes: addedMins || 0,
                        totalExtraMinutes: totalExtra || 0,
                        reason: reason || ''
                    }, '*');
                } catch (e) {}
            }
        }

        function getAllTimerDisplays() {
            var list = [];
            if (timerEl) list.push(timerEl);
            document.querySelectorAll('.js-lms-timer-display').forEach(function (el) {
                if (list.indexOf(el) === -1) list.push(el);
            });
            return list;
        }

        function getAllTimerPills() {
            var list = [];
            var primaryWrap = timerPillEl || (timerEl ? timerEl.closest('.lms-timer-pill, .lms-badge') : null);
            if (primaryWrap) list.push(primaryWrap);
            document.querySelectorAll('.js-lms-timer-pill').forEach(function (el) {
                if (list.indexOf(el) === -1) list.push(el);
            });
            return list;
        }

        function setAllTimersText(text, showWrap) {
            getAllTimerDisplays().forEach(function (el) {
                el.textContent = text;
            });
            if (showWrap) {
                getAllTimerPills().forEach(function (w) {
                    if (w.classList.contains('lms-quiz-clock-box')) {
                        w.style.display = 'flex';
                    } else if (w.style.display === 'none') {
                        w.style.display = 'inline-flex';
                    }
                });
            }
        }

        function updateTimerPillVisual(remSecs, isUnlim) {
            getAllTimerPills().forEach(function (wrap) {
                wrap.classList.remove('is-warning', 'is-critical', 'lms-badge-danger');
                if (isUnlim || remSecs === null) return;
                if (remSecs <= 60) {
                    wrap.classList.add('is-critical');
                } else if (remSecs <= 300) {
                    wrap.classList.add('is-warning');
                }
            });
            if (timerEl) timerEl.classList.remove('lms-badge-danger');
        }

        function flashTimerExtended() {
            getAllTimerPills().forEach(function (wrap) {
                wrap.classList.add('is-extended');
                clearTimeout(wrap._extFlashTimer);
                wrap._extFlashTimer = setTimeout(function () {
                    wrap.classList.remove('is-extended');
                }, 3200);
            });
        }

        function executeTimeoutSubmission() {
            if (isLocked) return;
            isSubmitting = true;
            strictFs = false;
            if (typeof disarmMobileGestureGuard === 'function') disarmMobileGestureGuard();
            if (timerHandle) { clearInterval(timerHandle); timerHandle = null; }
            if (clockPollHandle) { clearTimeout(clockPollHandle); clockPollHandle = null; }
            setStatus(gettext('Hết giờ — đang thu bài...'), 'danger');
            if (cfg.autoSubmitOnTimeout && cfg.enablePostMessage && iframe && iframe.contentWindow) {
                try {
                    iframe.contentWindow.postMessage({ type: 'CSOJ_LMS_FORCE_SUBMIT', reason: 'timeout' }, '*');
                } catch (e) {}
            }
            if (typeof cfg.onTimeUp === 'function') {
                exitShellFullscreen(false);
                cfg.onTimeUp();
            } else if (cfg.autoSubmitOnTimeout) {
                var qForm = document.getElementById('lms-quiz-form');
                if (qForm) {
                    if (window.lmsMarkExamSubmitted) window.lmsMarkExamSubmitted(shellLockKey);
                    exitShellFullscreen(false);
                    qForm.submit();
                    return;
                }
            }
            // Guaranteed server-side auto-submit / expire fallback if HTML iframe didn't respond to FORCE_SUBMIT within 2.5s
            setTimeout(function () {
                if (isLocked) return;
                exitShellFullscreen(false);
                if (cfg.forceExpireUrl) {
                    postJson(cfg.forceExpireUrl, { attemptToken: cfg.attemptToken }).then(function (res) {
                        isLocked = true;
                        window.lmsMarkExamSubmitted(shellLockKey);
                        var dest = (res && res.receipt_url) || cfg.receiptUrl || cfg.postSubmitUrl;
                        if (dest) window.location.replace(dest);
                    }).catch(function () {
                        var dest = cfg.receiptUrl || cfg.postSubmitUrl;
                        if (dest) window.location.replace(dest);
                    });
                } else if (cfg.autoSubmitOnTimeout && cfg.enablePostMessage && cfg.submitUrl && cfg.attemptToken) {
                    postJson(cfg.submitUrl, {
                        attemptToken: cfg.attemptToken,
                        score: 0,
                        maxScore: cfg.maxScore || 10,
                        answers: {},
                        auto_submitted: true,
                        detail: { summary: 'Hết giờ làm bài — hệ thống tự động thu bài', auto_submitted: true }
                    }).then(function (res) {
                        isSubmitting = false;
                        isLocked = true;
                        window.lmsMarkExamSubmitted(shellLockKey);
                        wipeExamDomImmediately();
                        var dest = (res && (res.review_url || res.receipt_url)) || cfg.postSubmitUrl;
                        if (dest) window.location.replace(dest);
                    }).catch(function () {
                        isSubmitting = false;
                        isLocked = true;
                        if (cfg.postSubmitUrl) window.location.replace(cfg.postSubmitUrl);
                    });
                } else if (cfg.postSubmitUrl) {
                    isLocked = true;
                    window.location.replace(cfg.postSubmitUrl);
                }
            }, 2500);
        }

        function applyServerClock(data) {
            if (!data || !data.ok) return false;
            if (data.status === 'locked') {
                lockExamUI(gettext('Bài làm đã bị khóa theo trạng thái máy chủ.'));
                return false;
            }
            if (data.status === 'submitted' || data.status === 'graded') {
                isLocked = true;
                if (timerHandle) clearInterval(timerHandle);
                if (clockPollHandle) clearTimeout(clockPollHandle);
                return false;
            }

            var prevLeft = getLocalRemainingSeconds();
            var prevUnlim = timerIsUnlimited;
            var srvUnlim = !!data.is_unlimited || data.remaining_seconds === null;
            var srvRem = srvUnlim ? null : Math.max(0, parseInt(data.remaining_seconds, 10));
            var extCount = parseInt(data.extension_count || 0, 10);
            var lastExt = data.last_extension || null;

            timerIsUnlimited = srvUnlim;
            currentRemaining = srvRem;
            localAnchorMs = Date.now();

            if (srvUnlim) {
                setAllTimersText(gettext('Không giới hạn'), true);
                updateTimerPillVisual(null, true);
            } else {
                setAllTimersText(formatSecs(srvRem), true);
                updateTimerPillVisual(srvRem, false);
            }

            // Detect meaningful change pushed by teacher (extension, config change, or unlimited toggle)
            var extIncreased = extCount > lastExtensionCount;
            var significantShift = (
                prevUnlim !== srvUnlim
                || (prevLeft !== null && srvRem !== null && Math.abs(srvRem - prevLeft) >= 12)
            );
            if (extIncreased || significantShift) {
                lastExtensionCount = extCount;
                var deltaMins = (lastExt && lastExt.added_minutes)
                    ? parseInt(lastExt.added_minutes, 10)
                    : ((prevLeft !== null && srvRem !== null) ? Math.round((srvRem - prevLeft) / 60) : 0);
                var toastText;
                if (srvUnlim) {
                    toastText = gettext('Giáo viên vừa chuyển bài sang chế độ Không giới hạn thời gian!');
                } else if (deltaMins > 0) {
                    toastText = gettext('Giáo viên vừa cộng thêm +%(mins)s phút! Thời gian còn lại: %(rem)s')
                        .replace('%(mins)s', deltaMins).replace('%(rem)s', formatSecs(srvRem));
                } else {
                    toastText = gettext('Giáo viên vừa cập nhật thời gian làm bài. Còn lại: %(rem)s')
                        .replace('%(rem)s', formatSecs(srvRem));
                }
                if (srvUnlim || deltaMins > 0) flashTimerExtended();
                showTimeSyncToast(toastText, srvUnlim || deltaMins >= 0);
                notifyIframeTimeUpdate(
                    srvRem,
                    srvUnlim,
                    deltaMins,
                    parseInt(data.total_extra_minutes || 0, 10),
                    (lastExt && lastExt.reason) || ''
                );
            }

            // Ensure tick interval is running if a limit was just applied dynamically
            if (!srvUnlim && srvRem > 0 && !timerHandle && !isLocked) {
                timerHandle = setInterval(tick, 1000);
            }
            return true;
        }

        function syncClockFromServer() {
            if (!cfg.clockUrl || isLocked || cfg.isStaffView || cfg.previewMode) {
                return Promise.resolve(null);
            }
            var sep = cfg.clockUrl.indexOf('?') === -1 ? '?' : '&';
            var url = cfg.clockUrl + (cfg.attemptToken ? (sep + 'token=' + encodeURIComponent(cfg.attemptToken)) : '');
            return fetch(url, {
                method: 'GET',
                cache: 'no-store',
                headers: { 'X-Requested-With': 'XMLHttpRequest' }
            }).then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
                if (data) applyServerClock(data);
                return data;
            }).catch(function () { return null; });
        }

        function tick() {
            if (isLocked || timerIsUnlimited || currentRemaining === null) return;
            var left = getLocalRemainingSeconds();
            setAllTimersText(formatSecs(left), false);
            updateTimerPillVisual(left, false);
            if (left <= 300 && left > 60 && !warned5m) {
                warned5m = true;
                showTimeSyncToast(gettext('Còn 5 phút làm bài — hãy kiểm tra lại các câu chưa làm hoặc đã gắn cờ!'), false);
                playGentleChime(1);
            } else if (left <= 60 && left > 0 && !warned1m) {
                warned1m = true;
                showTimeSyncToast(gettext('Chỉ còn 1 phút cuối! Hệ thống sẽ tự động thu bài khi hết giờ.'), false);
                playGentleChime(2);
            }
            if (left <= 0 && !timeoutFinalizing) {
                timeoutFinalizing = true;
                // Spread simultaneous timeout checks/submits across 0..2.5s (within server grace window)
                // to prevent thundering-herd DB lock spikes when hundreds of students hit 00:00 together.
                var jitterMs = Math.floor(Math.random() * 2500);
                setTimeout(function () {
                    // Final-Second Authoritative Check: never auto-submit before confirming teacher didn't just add time!
                    syncClockFromServer().then(function (srvData) {
                        if (isLocked) return;
                        if (srvData && srvData.ok && (srvData.is_unlimited || (srvData.remaining_seconds !== null && srvData.remaining_seconds > 0))) {
                            timeoutFinalizing = false;
                            return;
                        }
                        executeTimeoutSubmission();
                    });
                }, jitterMs);
            }
        }

        function scheduleNextClockPoll() {
            if (isLocked || !cfg.clockUrl) return;
            if (clockPollHandle) clearTimeout(clockPollHandle);
            var rem = (!timerIsUnlimited && currentRemaining !== null) ? getLocalRemainingSeconds() : null;
            // Adaptive jittered polling: 30-35s normally, 10-13s during the final 90s
            var baseMs = (rem !== null && rem <= 90) ? 10000 : 30000;
            var jitterMs = Math.floor(Math.random() * ((rem !== null && rem <= 90) ? 3000 : 5000));
            clockPollHandle = setTimeout(function () {
                if (!isLocked && !timeoutFinalizing) {
                    syncClockFromServer().finally(scheduleNextClockPoll);
                } else {
                    scheduleNextClockPoll();
                }
            }, baseMs + jitterMs);
        }

        if (!isLocked && !cfg.isStaffView && !cfg.previewMode) {
            if (!timerIsUnlimited && currentRemaining !== null) {
                tick();
                timerHandle = setInterval(tick, 1000);
            }
            // Adaptive jittered authoritative server-clock sync (handles live extensions & config changes without F5)
            if (cfg.clockUrl) {
                scheduleNextClockPoll();
                window.addEventListener('online', function () {
                    if (!isLocked) syncClockFromServer();
                });
                document.addEventListener('visibilitychange', function () {
                    if (!isLocked && document.visibilityState === 'visible') {
                        syncClockFromServer();
                    }
                });
            }
        }

        // 2. Fullscreen Lockdown Gate (only active during a live exam session; auto-exits when finished!)
        var fsBtn = document.getElementById('lms-fullscreen-btn');
        var gateOverlay = document.getElementById('lms-fs-gate-overlay');
        var warnOverlay = document.getElementById('lms-fs-warning-overlay');
        var enterBtn = document.getElementById('lms-fs-enter-btn');
        var resumeBtn = document.getElementById('lms-fs-resume-btn');
        var examSessionActive = (cfg.examSessionActive === undefined) ? (!cfg.isStaffView && !cfg.previewMode && !isLocked) : !!cfg.examSessionActive;
        var strictFs = !!(cfg.requireFullscreen && examSessionActive && !cfg.isStaffView && !cfg.previewMode && !isLocked);

        function syncFullscreenBtn() {
            if (!fsBtn) return;
            var inFs = isInShellFullscreen();
            if (strictFs && inFs) {
                // Hide toggle in mandatory fullscreen so students don't accidentally click exit & trigger a strike
                fsBtn.style.display = 'none';
                return;
            }
            fsBtn.style.display = 'inline-flex';
            if (inFs) {
                fsBtn.innerHTML = '<i class="fa fa-compress"></i> ' + gettext('Thoát toàn màn hình');
                fsBtn.title = gettext('Thoát chế độ toàn màn hình');
            } else {
                fsBtn.innerHTML = '<i class="fa fa-expand"></i> ' + (strictFs ? gettext('Vào toàn màn hình') : gettext('Toàn màn hình'));
                fsBtn.title = gettext('Chuyển sang chế độ toàn màn hình');
            }
        }

        function activateFullscreenSession() {
            if (isLocked) return;
            fsGraceUntilMs = Date.now() + 2500;
            requestShellFullscreen().then(function () {
                hasEnteredFullscreen = true;
                if (gateOverlay) gateOverlay.style.display = 'none';
                if (warnOverlay) warnOverlay.style.display = 'none';
                maskExamContent(false);
                loadDeferredIframe();
                syncFullscreenBtn();
            });
        }

        function prepareSubmit(customLockKey) {
            isSubmitting = true;
            strictFs = false;
            if (typeof disarmMobileGestureGuard === 'function') disarmMobileGestureGuard();
            if (timerHandle) { clearInterval(timerHandle); timerHandle = null; }
            if (clockPollHandle) { clearTimeout(clockPollHandle); clockPollHandle = null; }
            window.lmsMarkExamSubmitted(customLockKey || shellLockKey);
            exitShellFullscreen(false);
        }

        function finishExamSession(customLockKey) {
            isSubmitting = false;
            isLocked = true;
            strictFs = false;
            examSessionActive = false;
            if (typeof disarmMobileGestureGuard === 'function') disarmMobileGestureGuard();
            if (timerHandle) { clearInterval(timerHandle); timerHandle = null; }
            if (clockPollHandle) { clearTimeout(clockPollHandle); clockPollHandle = null; }
            window.lmsMarkExamSubmitted(customLockKey || shellLockKey);
            exitShellFullscreen(false);
            if (fsBtn) fsBtn.style.display = 'none';
        }

        function armFullscreenSession() {
            if (cfg.isStaffView || cfg.previewMode || isLocked) return;
            examSessionActive = true;
            if (cfg.configRequireFullscreen) {
                strictFs = true;
                activateFullscreenSession();
            }
        }

        window.lmsShell = {
            prepareSubmit: prepareSubmit,
            finishExamSession: finishExamSession,
            armFullscreenSession: armFullscreenSession,
            exitFullscreen: function () { exitShellFullscreen(false); }
        };

        if (fsBtn) {
            fsBtn.addEventListener('click', function () {
                if (isInShellFullscreen()) {
                    if (!strictFs) exitShellFullscreen(false);
                } else {
                    activateFullscreenSession();
                }
            });
            syncFullscreenBtn();
        }
        if (enterBtn) {
            enterBtn.addEventListener('click', activateFullscreenSession);
        }
        if (resumeBtn) {
            resumeBtn.addEventListener('click', activateFullscreenSession);
        }

        if (!examSessionActive && !cfg.previewMode) {
            // Pre-start, post-submit, review, or completed page -> guarantee normal non-fullscreen mode!
            exitShellFullscreen(false);
            loadDeferredIframe();
        } else if (strictFs) {
            if (useCssFullscreenMode) {
                // On Mobile (iOS/Android/WebView), CSS Full-Viewport needs no extra browser gesture -> seamless 1-tap entry!
                activateFullscreenSession();
                showTimeSyncToast(gettext('Đang ở chế độ làm bài toàn màn hình.'), true);
            } else if (gateOverlay) {
                maskExamContent(true);
                gateOverlay.style.display = 'flex';
            } else {
                activateFullscreenSession();
            }
        } else {
            maskExamContent(false);
            loadDeferredIframe();
        }

        // Automatically disarm anti-cheat & exit fullscreen on any native student form submit inside #lms-exam-content
        if (examSessionActive && !cfg.isStaffView && !cfg.previewMode && examContentEl) {
            examContentEl.querySelectorAll('form').forEach(function (f) {
                f.addEventListener('submit', function () {
                    prepareSubmit();
                });
            });
        }

        // 2B. Mobile & Tablet Pull-to-Refresh + Edge-Swipe Back Protection (Quiz & HTML+JS AI)
        var mobileGuardActive = false;
        var mobileGuardDisarmed = false;

        function isInteractiveTouchTarget(el) {
            if (!el || !el.closest) return false;
            return !!el.closest('button, a, input, label, select, textarea, [role="button"], summary');
        }

        function isAllScrollAncestorsAtTop(el) {
            var scrollTopDoc = window.scrollY || window.pageYOffset || document.documentElement.scrollTop || document.body.scrollTop || 0;
            if (scrollTopDoc > 0) return false;
            var node = el;
            while (node && node !== document.body && node !== document.documentElement) {
                if (node.scrollHeight > node.clientHeight + 1) {
                    var st = window.getComputedStyle(node);
                    var oy = st ? st.overflowY : '';
                    if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') && node.scrollTop > 0) {
                        return false;
                    }
                }
                node = node.parentElement;
            }
            return true;
        }

        var mgTouchStartX = 0;
        var mgTouchStartY = 0;
        var mgStartNearEdge = false;
        var mgAtTopOnStart = false;
        var mgLastBackToastMs = 0;

        function onMobileTouchStart(e) {
            if (!mobileGuardActive || isLocked || isSubmitting) return;
            if (!e.touches || e.touches.length !== 1) return;
            var t = e.touches[0];
            mgTouchStartX = t.clientX;
            mgTouchStartY = t.clientY;
            var vw = window.innerWidth || document.documentElement.clientWidth || 0;
            mgStartNearEdge = (vw > 0 && (mgTouchStartX <= 28 || mgTouchStartX >= (vw - 28)));
            mgAtTopOnStart = isAllScrollAncestorsAtTop(e.target);
            // On iOS / iPadOS Safari, edge-swipe Back/Forward must be cancelled at touchstart
            if (mgStartNearEdge && !isInteractiveTouchTarget(e.target) && e.cancelable) {
                e.preventDefault();
            }
        }

        function onMobileTouchMove(e) {
            if (!mobileGuardActive || isLocked || isSubmitting) return;
            if (!e.touches || e.touches.length !== 1) return;
            var t = e.touches[0];
            var dx = t.clientX - mgTouchStartX;
            var dy = t.clientY - mgTouchStartY;
            var absDx = Math.abs(dx);
            var absDy = Math.abs(dy);
            // 1. Block accidental edge-swipe Back / Forward
            if (mgStartNearEdge && absDx > 6 && absDx > absDy && e.cancelable) {
                e.preventDefault();
                return;
            }
            // 2. Block pull-to-refresh when pulling downward from top of page/container
            if (dy > 0 && absDy >= absDx && mgAtTopOnStart && isAllScrollAncestorsAtTop(e.target) && e.cancelable) {
                e.preventDefault();
            }
        }

        function onMobilePopState() {
            if (!mobileGuardActive || isLocked || isSubmitting) return;
            try {
                window.history.pushState({ lmsExamBackTrap: true }, '', window.location.href);
            } catch (e) {}
            var now = Date.now();
            if (now - mgLastBackToastMs > 2500) {
                mgLastBackToastMs = now;
                showTimeSyncToast(gettext('Đã khóa thao tác vuốt/bấm Quay lại để tránh thoát nhầm bài thi. Hãy bấm Nộp bài khi hoàn thành!'), false);
            }
        }

        function onMobileBeforeUnload(e) {
            if (!mobileGuardActive || isLocked || isSubmitting) return;
            e.preventDefault();
            e.returnValue = '';
            return '';
        }

        function disarmMobileGestureGuard() {
            if (mobileGuardDisarmed) return;
            mobileGuardDisarmed = true;
            mobileGuardActive = false;
            document.documentElement.classList.remove('lms-mobile-exam-guard');
            document.body.classList.remove('lms-mobile-exam-guard');
            document.removeEventListener('touchstart', onMobileTouchStart, { passive: false });
            document.removeEventListener('touchmove', onMobileTouchMove, { passive: false });
            window.removeEventListener('popstate', onMobilePopState);
            window.removeEventListener('beforeunload', onMobileBeforeUnload);
        }

        var isTouchOrTablet = isMobileDevice || (navigator.maxTouchPoints > 0) || ('ontouchstart' in window);
        if (cfg.mobileGestureGuard && examSessionActive && !cfg.isStaffView && !cfg.previewMode && !isLocked) {
            mobileGuardActive = true;
            mobileGuardDisarmed = false;
            document.documentElement.classList.add('lms-mobile-exam-guard');
            document.body.classList.add('lms-mobile-exam-guard');
            document.addEventListener('touchstart', onMobileTouchStart, { passive: false });
            document.addEventListener('touchmove', onMobileTouchMove, { passive: false });
            window.addEventListener('beforeunload', onMobileBeforeUnload);
            if (isTouchOrTablet || cfg.antiCheatEnabled) {
                // Push sentinel state after page scripts finish any initial replaceState (e.g. stripping ?start=1)
                setTimeout(function () {
                    if (!mobileGuardActive || isLocked || isSubmitting) return;
                    try {
                        window.history.pushState({ lmsExamBackTrap: true }, '', window.location.href);
                    } catch (e) {}
                    window.addEventListener('popstate', onMobilePopState);
                }, 60);
            }
        }

        // 3. Anti-Cheat, Anti-Inspect & Anti-Copy Telemetry
        var lastEventMs = 0;
        function reportCheat(eventType, detail, forceImmediate) {
            if (isLocked || isSubmitting || cfg.isStaffView || cfg.previewMode || !cfg.antiCheatUrl) return;
            var now = Date.now();
            if (!forceImmediate && (now - lastEventMs < 1500)) return;
            lastEventMs = now;
            postJson(cfg.antiCheatUrl, {
                course_item_id: cfg.courseItemId,
                attempt_id: cfg.attemptId || null,
                attemptToken: cfg.attemptToken || '',
                event_type: eventType,
                detail: detail
            }).then(function (res) {
                if (!res || !res.ok) return;
                updateViolationBadge(res.violation_count, res.max_tab_switches || 0);
                var msg = gettext('Cảnh báo giám sát:') + ' ' + detail + ' (' + gettext('Vi phạm lần') + ' ' + res.violation_count;
                if (res.max_tab_switches > 0) msg += '/' + res.max_tab_switches;
                msg += ').';
                if (res.locked) {
                    lockExamUI(gettext('Bài làm đã bị TỰ ĐỘNG KHÓA do vượt quá số lần vi phạm quy chế cho phép!'));
                } else {
                    if (alertBanner) {
                        alertBanner.style.display = 'block';
                        alertBanner.textContent = msg;
                    }
                    var warnText = document.getElementById('lms-fs-warning-text');
                    if (warnText && warnOverlay && warnOverlay.style.display === 'flex') {
                        warnText.textContent = msg + ' ' + gettext('Vui lòng bấm nút bên dưới để quay lại chế độ Toàn màn hình.');
                    }
                }
            }).catch(function () {});
        }

        function onNativeFullscreenChange() {
            var isFs = !!(document.fullscreenElement || document.webkitFullscreenElement || document.mozFullScreenElement || document.msFullscreenElement);
            if (rootEl && !useCssFullscreenMode) rootEl.classList.toggle('lms-is-fullscreen', isFs);
            updateStickyTopOffset();
            syncFullscreenBtn();
            if (strictFs && hasEnteredFullscreen && !isFs && !isLocked && !isSubmitting && !useCssFullscreenMode) {
                // If browser aborted native fullscreen immediately during startup animation (grace period),
                // gracefully switch to CSS Full-Viewport Lockdown instead of charging a false strike!
                if (Date.now() < fsGraceUntilMs) {
                    enterCssFullscreen();
                    return;
                }
                maskExamContent(true);
                if (warnOverlay) warnOverlay.style.display = 'flex';
                reportCheat('exit_fullscreen', 'Thoát chế độ toàn màn hình (ESC / Exit Fullscreen)', true);
            } else if (isFs && warnOverlay && !isLocked) {
                warnOverlay.style.display = 'none';
                maskExamContent(false);
            }
        }
        document.addEventListener('fullscreenchange', onNativeFullscreenChange);
        document.addEventListener('webkitfullscreenchange', onNativeFullscreenChange);

        if (cfg.antiCheatEnabled && cfg.antiCheatUrl && !cfg.isStaffView && !cfg.previewMode && !isLocked) {
            document.addEventListener('visibilitychange', function () {
                if (document.hidden) {
                    if (Date.now() < fsGraceUntilMs) return;
                    if (strictFs && useCssFullscreenMode && hasEnteredFullscreen) {
                        maskExamContent(true);
                        if (warnOverlay) warnOverlay.style.display = 'flex';
                    }
                    reportCheat('tab_switch', 'Chuyển tab, chuyển ứng dụng hoặc thu nhỏ trình duyệt.');
                }
            });
            window.addEventListener('pagehide', function () {
                if (!isLocked && !isSubmitting && Date.now() >= fsGraceUntilMs) {
                    reportCheat('tab_switch', 'Rời khỏi trang làm bài (pagehide).', true);
                }
            });
            window.addEventListener('blur', function () {
                if (Date.now() < fsGraceUntilMs) return;
                var activeEl = document.activeElement;
                if (activeEl && activeEl.id === 'lms-sandbox-iframe') return;
                // On mobile, tapping input/keyboard/select fires blur while document is still visible -> skip false blur!
                if (isMobileDevice && document.visibilityState === 'visible') return;
                if (cfg.lockdownAntiInspect && examContentEl) {
                    examContentEl.classList.add('lms-privacy-blur');
                }
                reportCheat('window_blur', 'Rời khỏi cửa sổ thi / mở ứng dụng khác.');
            });
            window.addEventListener('focus', function () {
                if (examContentEl) examContentEl.classList.remove('lms-privacy-blur');
            });
        }

        // Anti-Inspect, Anti-Copy & Screenshot Shortcut Deterrence on outer shell
        if (cfg.lockdownAntiInspect && !cfg.isStaffView && !cfg.previewMode) {
            document.addEventListener('contextmenu', function (e) {
                if (isEditableElement(e.target)) return;
                e.preventDefault();
                reportCheat('copy_paste', 'Nhấn chuột phải (bị chặn bởi chế độ chống xem mã nguồn).');
            });
            if (cfg.blockCopyPaste) {
                document.addEventListener('selectstart', function (e) {
                    if (!isEditableElement(e.target)) e.preventDefault();
                });
                document.addEventListener('copy', function (e) {
                    if (!isEditableElement(e.target)) {
                        e.preventDefault();
                        reportCheat('copy_paste', 'Cố sao chép nội dung đề bài (Ctrl+C / Copy).');
                    }
                });
                document.addEventListener('cut', function (e) {
                    if (!isEditableElement(e.target)) {
                        e.preventDefault();
                        reportCheat('copy_paste', 'Cố cắt nội dung đề bài.');
                    }
                });
            }
            window.addEventListener('beforeprint', function () {
                flashPrivacyBlur(3000);
                reportCheat('copy_paste', 'Cố in nội dung đề thi (Print).', true);
            });
            function handleScreenshotShortcut(e) {
                var k = (e.key || '').toLowerCase();
                var isPrtSc = (k === 'printscreen' || e.keyCode === 44);
                var isMacShot = (e.metaKey && e.shiftKey && (k === '3' || k === '4' || k === '5'));
                var isWinSnip = (e.metaKey && e.shiftKey && k === 's');
                if (isPrtSc || isMacShot || isWinSnip) {
                    e.preventDefault();
                    e.stopPropagation();
                    flashPrivacyBlur(2600);
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        navigator.clipboard.writeText('').catch(function () {});
                    }
                    reportCheat('copy_paste', 'Phát hiện thao tác phím tắt chụp màn hình (' + (e.key || e.keyCode) + ').', true);
                    return true;
                }
                return false;
            }
            document.addEventListener('keyup', handleScreenshotShortcut, true);
            document.addEventListener('keydown', function (e) {
                if (handleScreenshotShortcut(e)) return false;
                var k = (e.key || '').toLowerCase();
                var mod = e.ctrlKey || e.metaKey;
                if (
                    e.keyCode === 123
                    || (mod && e.shiftKey && (k === 'i' || k === 'j' || k === 'c' || k === 'k'))
                    || (mod && (k === 'u' || k === 's' || k === 'p'))
                ) {
                    e.preventDefault();
                    e.stopPropagation();
                    reportCheat('copy_paste', 'Dùng phím tắt xem mã nguồn / DevTools: ' + (e.key || e.keyCode));
                    return false;
                }
            }, true);
        }

        // 4. Standardized postMessage bridge for HTML+JS AI iframe
        if (cfg.enablePostMessage && ((cfg.attemptId && cfg.attemptToken) || cfg.previewMode)) {
            var effectiveToken = cfg.attemptToken || 'LMS_PREVIEW_SIMULATION';
            if (iframe) {
                iframe.addEventListener('load', function () {
                    if (!iframe.getAttribute('src') || iframe.getAttribute('src') === 'about:blank') return;
                    try {
                        iframe.contentWindow.postMessage({
                            type: 'CSOJ_LMS_INIT',
                            attemptToken: effectiveToken,
                            maxScore: cfg.maxScore,
                            savedState: cfg.savedState || null,
                            remainingSeconds: getLocalRemainingSeconds(),
                            isUnlimited: !!timerIsUnlimited,
                            serverControlledTimer: true
                        }, '*');
                    } catch (e) {}
                });
            }

            window.addEventListener('message', function (event) {
                if (!iframe || event.source !== iframe.contentWindow) return;
                var msg = event.data;
                if (!msg || typeof msg !== 'object' || !msg.type) return;

                if (msg.type === 'CSOJ_LMS_VIOLATION') {
                    reportCheat(msg.eventType || 'copy_paste', msg.detail || 'Thao tác bị hạn chế trong bài học.');
                    return;
                }

                if (msg.type === 'CSOJ_LMS_SUBMIT') {
                    if (isLocked || isSubmitting) return;
                    if (cfg.previewMode) {
                        var simMax = msg.maxScore || cfg.maxScore;
                        var summaryTxt = (msg.detail && msg.detail.summary) ? (' — ' + msg.detail.summary) : '';
                        setStatus(gettext('[Xem thử] Học sinh nộp:') + ' ' + msg.score + '/' + simMax + summaryTxt + ' ' + gettext('(không lưu DB)'), 'success');
                        try {
                            iframe.contentWindow.postMessage({
                                type: 'CSOJ_LMS_SUBMIT_ACK',
                                ok: true,
                                result: { score: msg.score, max_score: simMax, preview: true }
                            }, '*');
                        } catch (e) {}
                        return;
                    }
                    isSubmitting = true;
                    setStatus(gettext('Đang nộp kết quả...'), 'warning');
                    var submitPayload = {
                        attemptToken: cfg.attemptToken,
                        score: msg.score,
                        maxScore: msg.maxScore || cfg.maxScore,
                        answers: msg.answers || {},
                        detail: msg.detail || {}
                    };
                    ['summary', 'items', 'hints_used', 'time_spent_sec', 'events', 'correct_count', 'wrong_count', 'total_questions', 'accuracy_pct', 'auto_submitted'].forEach(function (k) {
                        if (msg[k] !== undefined) submitPayload[k] = msg[k];
                    });
                    postJson(cfg.submitUrl, submitPayload).then(function (res) {
                        isSubmitting = false;
                        if (res && res.ok) {
                            finishExamSession();
                            setStatus(gettext('Đã nộp:') + ' ' + res.score + '/' + res.max_score, 'success');
                            try {
                                iframe.contentWindow.postMessage({ type: 'CSOJ_LMS_SUBMIT_ACK', ok: true, result: res }, '*');
                                if (cfg.reviewAfterSubmit === 'keep_html_review' && res.scores_published !== false) {
                                    iframe.contentWindow.postMessage({
                                        type: 'CSOJ_LMS_REVIEW',
                                        readOnly: true,
                                        score: res.score,
                                        maxScore: res.max_score,
                                        answers: submitPayload.answers || {},
                                        detail: submitPayload.detail || {},
                                        showCorrectAnswers: true
                                    }, '*');
                                }
                            } catch (e) {}
                            var nextDest = res.review_url || res.receipt_url || cfg.receiptUrl || cfg.postSubmitUrl;
                            if (cfg.reviewAfterSubmit === 'keep_html_review' && res.scores_published !== false) {
                                // Keep interactive HTML visible so student sees answers right away; offer review reload
                                if (nextDest && cfg.receiptUrl) {
                                    setTimeout(function () { window.location.replace(nextDest); }, 1400);
                                }
                            } else {
                                setTimeout(function () {
                                    wipeExamDomImmediately();
                                    if (nextDest) {
                                        window.location.replace(nextDest);
                                    }
                                }, 700);
                            }
                        } else {
                            setStatus(gettext('Lỗi nộp bài:') + ' ' + ((res && res.error) || gettext('Không hợp lệ')), 'danger');
                        }
                    }).catch(function () {
                        isSubmitting = false;
                        setStatus(gettext('Lỗi kết nối khi nộp bài'), 'danger');
                    });
                } else if (msg.type === 'CSOJ_LMS_PROGRESS' || msg.type === 'CSOJ_LMS_SAVE_STATE') {
                    if (cfg.previewMode) {
                        if (msg.progressPct != null) {
                            setStatus(gettext('[Xem thử] Tiến độ:') + ' ' + msg.progressPct + '%', 'warning');
                        }
                        return;
                    }
                    if (isLocked || !cfg.progressUrl) return;
                    postJson(cfg.progressUrl, {
                        attemptToken: cfg.attemptToken,
                        progressPct: msg.progressPct,
                        state: msg.state
                    }).catch(function () {});
                }
            });
        }

        // 5. Active Reading Heartbeat (visible + user interaction within last 60s)
        if (cfg.enableReadingHeartbeat && cfg.readingPingUrl) {
            var lastInteractionMs = Date.now();
            var markActive = function () { lastInteractionMs = Date.now(); };
            ['mousemove', 'keydown', 'scroll', 'click', 'touchstart'].forEach(function (ev) {
                window.addEventListener(ev, markActive, { passive: true });
            });

            window.lmsReadingState = { currentPage: 1, totalPages: cfg.initialTotalPages || 1 };
            window.lmsMarkReadingInteraction = markActive;

            function sendReadingPing() {
                if (document.visibilityState !== 'visible') return;
                if (Date.now() - lastInteractionMs > 60000) return;
                postJson(cfg.readingPingUrl, {
                    course_item_id: cfg.courseItemId,
                    current_page: window.lmsReadingState.currentPage || 1,
                    total_pages: window.lmsReadingState.totalPages || 1
                }).then(function (res) {
                    if (!res || !res.ok) return;
                    var pctEl = document.getElementById('lms-reading-pct');
                    var timeEl = document.getElementById('lms-reading-time');
                    var badgeEl = document.getElementById('lms-lesson-status-badge');
                    if (pctEl) pctEl.textContent = res.completion_pct + '%';
                    if (timeEl) timeEl.textContent = Math.floor(res.active_seconds / 60) + 'p ' + (res.active_seconds % 60) + 's';
                    if (badgeEl) {
                        if (res.is_studied) {
                            badgeEl.className = 'lms-badge lms-badge-success';
                            badgeEl.innerHTML = '<i class="fa fa-check-circle"></i> ' + gettext('Đã học');
                        } else if (res.active_seconds > 0) {
                            badgeEl.className = 'lms-badge lms-badge-info';
                            badgeEl.innerHTML = '<i class="fa fa-clock-o"></i> ' + gettext('Đang học');
                        }
                    }
                }).catch(function () {});
            }

            setInterval(sendReadingPing, 25000 + Math.floor(Math.random() * 5000));
        }
    };
})();
