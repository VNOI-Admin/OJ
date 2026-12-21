/* CSOJ LMS Base Shell Engine: Server Timer, Fullscreen Lockdown, Anti-Inspect, postMessage Bridge, Reading Heartbeat */
(function () {
    'use strict';

    window.initLmsShell = function (cfg) {
        var csrfToken = cfg.csrfToken || '';
        var rootEl = document.getElementById('lms-shell-root');
        var timerEl = document.getElementById('lms-timer-display');
        var alertBanner = document.getElementById('lms-anticheat-banner');
        var statusEl = document.getElementById('lms-shell-status');
        var violBadge = document.getElementById('lms-violation-badge');
        var iframe = document.getElementById('lms-sandbox-iframe');
        var isLocked = !!cfg.isLocked;
        var hasEnteredFullscreen = false;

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

        function loadDeferredIframe() {
            if (!iframe) return;
            var deferred = iframe.getAttribute('data-src');
            if (deferred && (!iframe.getAttribute('src') || iframe.getAttribute('src') === 'about:blank')) {
                iframe.setAttribute('src', deferred);
            }
        }

        function requestShellFullscreen() {
            var target = rootEl || document.documentElement;
            if (target.requestFullscreen) {
                return target.requestFullscreen().catch(function () {});
            } else if (target.webkitRequestFullscreen) {
                target.webkitRequestFullscreen();
            }
            return Promise.resolve();
        }

        function lockExamUI(reasonMsg) {
            isLocked = true;
            if (iframe) iframe.setAttribute('src', 'about:blank');
            setStatus('Đã bị khóa', 'danger');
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
                if (resumeBtn) resumeBtn.style.display = 'none';
            }
        }

        // 1. Server-synchronized countdown timer (resistant to client clock tampering)
        if (timerEl && cfg.remainingSeconds != null && cfg.remainingSeconds > 0 && !isLocked) {
            var localStartMs = Date.now();
            var initialRemaining = parseInt(cfg.remainingSeconds, 10);

            function formatSecs(s) {
                var h = Math.floor(s / 3600);
                var m = Math.floor((s % 3600) / 60);
                var sec = s % 60;
                var pad = function (n) { return n < 10 ? '0' + n : '' + n; };
                return (h > 0 ? pad(h) + ':' : '') + pad(m) + ':' + pad(sec);
            }

            function tick() {
                if (isLocked) return;
                var elapsed = Math.floor((Date.now() - localStartMs) / 1000);
                var left = Math.max(0, initialRemaining - elapsed);
                timerEl.textContent = formatSecs(left);
                if (left <= 60) {
                    timerEl.classList.add('lms-badge-danger');
                }
                if (left <= 0) {
                    clearInterval(timerHandle);
                    setStatus('Hết giờ làm bài!', 'danger');
                    if (cfg.autoSubmitOnTimeout && cfg.enablePostMessage && iframe && iframe.contentWindow) {
                        try {
                            iframe.contentWindow.postMessage({ type: 'CSOJ_LMS_FORCE_SUBMIT', reason: 'timeout' }, '*');
                        } catch (e) {}
                    }
                    if (typeof cfg.onTimeUp === 'function') cfg.onTimeUp();
                }
            }
            tick();
            var timerHandle = setInterval(tick, 1000);
        }

        // 2. Fullscreen helper + Mandatory Fullscreen Exam Lockdown Gate & Exit Warning Overlay
        var fsBtn = document.getElementById('lms-fullscreen-btn');
        var gateOverlay = document.getElementById('lms-fs-gate-overlay');
        var warnOverlay = document.getElementById('lms-fs-warning-overlay');
        var enterBtn = document.getElementById('lms-fs-enter-btn');
        var resumeBtn = document.getElementById('lms-fs-resume-btn');
        var strictFs = !!(cfg.requireFullscreen && !cfg.isStaffView && !cfg.previewMode && !isLocked);

        function activateFullscreenSession() {
            requestShellFullscreen().then(function () {
                hasEnteredFullscreen = true;
                if (gateOverlay) gateOverlay.style.display = 'none';
                if (warnOverlay) warnOverlay.style.display = 'none';
                loadDeferredIframe();
            });
        }

        if (fsBtn) {
            fsBtn.addEventListener('click', function () {
                if (document.fullscreenElement) {
                    document.exitFullscreen && document.exitFullscreen();
                } else {
                    activateFullscreenSession();
                }
            });
        }
        if (enterBtn) {
            enterBtn.addEventListener('click', activateFullscreenSession);
        }
        if (resumeBtn) {
            resumeBtn.addEventListener('click', activateFullscreenSession);
        }

        if (strictFs && gateOverlay) {
            gateOverlay.style.display = 'flex';
        } else {
            loadDeferredIframe();
        }

        // 3. Anti-Cheat & Anti-Inspect Telemetry
        var lastEventMs = 0;
        function reportCheat(eventType, detail, forceImmediate) {
            if (isLocked || cfg.isStaffView || cfg.previewMode || !cfg.antiCheatUrl) return;
            var now = Date.now();
            if (!forceImmediate && (now - lastEventMs < 1500)) return;
            lastEventMs = now;
            postJson(cfg.antiCheatUrl, {
                course_item_id: cfg.courseItemId,
                attempt_id: cfg.attemptId || null,
                event_type: eventType,
                detail: detail
            }).then(function (res) {
                if (!res || !res.ok) return;
                if (violBadge) {
                    violBadge.style.display = 'inline-flex';
                    violBadge.textContent = 'Vi phạm: ' + res.violation_count + (res.max_tab_switches > 0 ? '/' + res.max_tab_switches : '');
                }
                var msg = 'Cảnh báo giám sát: ' + detail + ' (Vi phạm lần ' + res.violation_count;
                if (res.max_tab_switches > 0) msg += '/' + res.max_tab_switches;
                msg += ').';
                if (res.locked) {
                    lockExamUI('Bài làm đã bị TỰ ĐỘNG KHÓA do vượt quá số lần vi phạm quy chế cho phép!');
                } else {
                    if (alertBanner) {
                        alertBanner.style.display = 'block';
                        alertBanner.textContent = msg;
                    }
                    var warnText = document.getElementById('lms-fs-warning-text');
                    if (warnText && warnOverlay && warnOverlay.style.display === 'flex') {
                        warnText.textContent = msg + ' Vui lòng bấm nút bên dưới để quay lại chế độ Toàn màn hình.';
                    }
                }
            }).catch(function () {});
        }

        document.addEventListener('fullscreenchange', function () {
            var isFs = !!document.fullscreenElement;
            if (rootEl) rootEl.classList.toggle('lms-is-fullscreen', isFs);
            if (strictFs && hasEnteredFullscreen && !isFs && !isLocked) {
                if (warnOverlay) warnOverlay.style.display = 'flex';
                reportCheat('exit_fullscreen', 'Thoát chế độ toàn màn hình (ESC / Exit Fullscreen)', true);
            } else if (isFs && warnOverlay && !isLocked) {
                warnOverlay.style.display = 'none';
            }
        });

        if (cfg.antiCheatEnabled && cfg.antiCheatUrl && !cfg.isStaffView && !cfg.previewMode && !isLocked) {
            document.addEventListener('visibilitychange', function () {
                if (document.hidden) reportCheat('tab_switch', 'Chuyển tab hoặc thu nhỏ trình duyệt.');
            });
            window.addEventListener('blur', function () {
                var activeEl = document.activeElement;
                if (activeEl && activeEl.id === 'lms-sandbox-iframe') return;
                reportCheat('window_blur', 'Rời khỏi cửa sổ trình duyệt.');
            });
        }

        // Anti-Inspect lockdown on outer shell (Right-Click, F12, Ctrl+U/S/P, Ctrl+Shift+I/J/C)
        if (cfg.lockdownAntiInspect && !cfg.isStaffView && !cfg.previewMode) {
            document.addEventListener('contextmenu', function (e) {
                e.preventDefault();
                reportCheat('copy_paste', 'Nhấn chuột phải (bị chặn bởi chế độ chống xem mã nguồn).');
            });
            document.addEventListener('keydown', function (e) {
                var k = (e.key || '').toLowerCase();
                var mod = e.ctrlKey || e.metaKey;
                if (
                    e.keyCode === 123
                    || (mod && e.shiftKey && (k === 'i' || k === 'j' || k === 'c'))
                    || (mod && (k === 'u' || k === 's' || k === 'p'))
                ) {
                    e.preventDefault();
                    e.stopPropagation();
                    reportCheat('copy_paste', 'Dùng phím tắt xem mã nguồn / DevTools: ' + (e.key || e.keyCode));
                    return false;
                }
            }, true);
        }

        // 4. Standardized postMessage bridge for HTML+JS AI iframe (supports rich telemetry & Student Preview simulation)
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
                            savedState: cfg.savedState || null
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
                    if (isLocked) return;
                    if (cfg.previewMode) {
                        var simMax = msg.maxScore || cfg.maxScore;
                        var summaryTxt = (msg.detail && msg.detail.summary) ? (' — ' + msg.detail.summary) : '';
                        setStatus('[Xem thử] Học sinh nộp: ' + msg.score + '/' + simMax + summaryTxt + ' (không lưu DB)', 'success');
                        try {
                            iframe.contentWindow.postMessage({
                                type: 'CSOJ_LMS_SUBMIT_ACK',
                                ok: true,
                                result: { score: msg.score, max_score: simMax, preview: true }
                            }, '*');
                        } catch (e) {}
                        return;
                    }
                    setStatus('Đang nộp kết quả...', 'warning');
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
                        if (res && res.ok) {
                            isLocked = true;
                            setStatus('Đã nộp: ' + res.score + '/' + res.max_score, 'success');
                            if (document.fullscreenElement && document.exitFullscreen) {
                                document.exitFullscreen().catch(function () {});
                            }
                            try {
                                iframe.contentWindow.postMessage({ type: 'CSOJ_LMS_SUBMIT_ACK', ok: true, result: res }, '*');
                            } catch (e) {}
                        } else {
                            setStatus('Lỗi nộp bài: ' + ((res && res.error) || 'Không hợp lệ'), 'danger');
                        }
                    }).catch(function () {
                        setStatus('Lỗi kết nối khi nộp bài', 'danger');
                    });
                } else if (msg.type === 'CSOJ_LMS_PROGRESS' || msg.type === 'CSOJ_LMS_SAVE_STATE') {
                    if (cfg.previewMode) {
                        if (msg.progressPct != null) {
                            setStatus('[Xem thử] Tiến độ: ' + msg.progressPct + '%', 'warning');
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
                    if (pctEl) pctEl.textContent = res.completion_pct + '%';
                    if (timeEl) timeEl.textContent = Math.floor(res.active_seconds / 60) + 'p ' + (res.active_seconds % 60) + 's';
                }).catch(function () {});
            }

            setInterval(sendReadingPing, 20000);
        }
    };
})();
