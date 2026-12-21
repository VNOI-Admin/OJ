/* CSOJ LMS Base Shell Engine: Server Timer, Anti-Cheat, postMessage Bridge, Reading Heartbeat */
(function () {
    'use strict';

    window.initLmsShell = function (cfg) {
        var csrfToken = cfg.csrfToken || '';
        var timerEl = document.getElementById('lms-timer-display');
        var alertBanner = document.getElementById('lms-anticheat-banner');
        var statusEl = document.getElementById('lms-shell-status');
        var isLocked = !!cfg.isLocked;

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
                    if (typeof cfg.onTimeUp === 'function') cfg.onTimeUp();
                }
            }
            tick();
            var timerHandle = setInterval(tick, 1000);
        }

        // 2. Fullscreen helper & optional enforcement
        var fsBtn = document.getElementById('lms-fullscreen-btn');
        function enterFullscreen() {
            var root = document.getElementById('lms-shell-root') || document.documentElement;
            if (root.requestFullscreen) root.requestFullscreen().catch(function () {});
        }
        if (fsBtn) {
            fsBtn.addEventListener('click', function () {
                if (document.fullscreenElement) {
                    document.exitFullscreen && document.exitFullscreen();
                } else {
                    enterFullscreen();
                }
            });
        }

        // 3. Anti-Cheat listener (visibilitychange, window.blur, fullscreen exit)
        if (cfg.antiCheatEnabled && cfg.antiCheatUrl && !cfg.isStaffView && !cfg.previewMode && !isLocked) {
            var lastEventMs = 0;
            function reportCheat(eventType, detail) {
                if (isLocked) return;
                var now = Date.now();
                if (now - lastEventMs < 1500) return; // debounce duplicate blur + hidden
                lastEventMs = now;
                postJson(cfg.antiCheatUrl, {
                    course_item_id: cfg.courseItemId,
                    attempt_id: cfg.attemptId || null,
                    event_type: eventType,
                    detail: detail
                }).then(function (res) {
                    if (!res || !res.ok) return;
                    if (alertBanner) {
                        alertBanner.style.display = 'block';
                        var msg = 'Cảnh báo giám sát: phát hiện rời khỏi màn hình làm bài (lần ' + res.violation_count;
                        if (res.max_tab_switches > 0) msg += '/' + res.max_tab_switches;
                        msg += ').';
                        if (res.locked) {
                            isLocked = true;
                            msg = 'Bài làm đã bị TỰ ĐỘNG KHÓA do vượt quá số lần chuyển tab cho phép!';
                            var frame = document.getElementById('lms-sandbox-iframe');
                            if (frame) frame.src = 'about:blank';
                            setStatus('Đã bị khóa', 'danger');
                        }
                        alertBanner.textContent = msg;
                    }
                }).catch(function () {});
            }

            document.addEventListener('visibilitychange', function () {
                if (document.hidden) reportCheat('tab_switch', 'Chuyển tab hoặc thu nhỏ trình duyệt.');
            });
            window.addEventListener('blur', function () {
                // Ignore blur caused by clicking inside our own sandboxed iframe
                var activeEl = document.activeElement;
                if (activeEl && activeEl.id === 'lms-sandbox-iframe') return;
                reportCheat('window_blur', 'Rời khỏi cửa sổ trình duyệt.');
            });
            if (cfg.requireFullscreen) {
                document.addEventListener('fullscreenchange', function () {
                    if (!document.fullscreenElement) {
                        reportCheat('exit_fullscreen', 'Thoát chế độ toàn màn hình.');
                    }
                });
            }
        }

        // 4. Standardized postMessage bridge for HTML+JS AI iframe (supports local simulation in Student Preview)
        if (cfg.enablePostMessage && ((cfg.attemptId && cfg.attemptToken) || cfg.previewMode)) {
            var iframe = document.getElementById('lms-sandbox-iframe');
            var effectiveToken = cfg.attemptToken || 'LMS_PREVIEW_SIMULATION';
            if (iframe) {
                iframe.addEventListener('load', function () {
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

                if (msg.type === 'CSOJ_LMS_SUBMIT') {
                    if (isLocked) return;
                    if (cfg.previewMode) {
                        var simMax = msg.maxScore || cfg.maxScore;
                        setStatus('[Xem thử] Học sinh nộp: ' + msg.score + '/' + simMax + ' (không lưu DB)', 'success');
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
                    postJson(cfg.submitUrl, {
                        attemptToken: cfg.attemptToken,
                        score: msg.score,
                        maxScore: msg.maxScore || cfg.maxScore,
                        answers: msg.answers || {},
                        detail: msg.detail || {}
                    }).then(function (res) {
                        if (res && res.ok) {
                            isLocked = true;
                            setStatus('Đã nộp: ' + res.score + '/' + res.max_score, 'success');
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
