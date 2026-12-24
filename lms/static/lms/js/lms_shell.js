/* CSOJ LMS Unified Base Shell Engine (Classroom & Open QR/Link):
   Server Timer, Fullscreen Lockdown (PC/Android + iOS fallback), Anti-Inspect, Anti-Copy, postMessage Bridge, Reading Heartbeat */
(function () {
    'use strict';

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
            examEl.innerHTML = '<div class="alert alert-info" style="margin:12px 0;"><i class="fa fa-lock"></i> Bài làm đã được nộp hoặc kết thúc. Đang tải lại trạng thái mới nhất...</div>';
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
        var alertBanner = document.getElementById('lms-anticheat-banner');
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
                violBadge.textContent = 'Vi phạm: ' + count + (maxSw > 0 ? '/' + maxSw : '');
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

        var supportsNativeFs = !!(
            (rootEl && (rootEl.requestFullscreen || rootEl.webkitRequestFullscreen))
            || document.documentElement.requestFullscreen
            || document.documentElement.webkitRequestFullscreen
        );

        function requestShellFullscreen() {
            var target = rootEl || document.documentElement;
            if (target.requestFullscreen) {
                return target.requestFullscreen().then(function () { return true; }).catch(function () { return false; });
            } else if (target.webkitRequestFullscreen) {
                try {
                    target.webkitRequestFullscreen();
                    return Promise.resolve(true);
                } catch (e) {
                    return Promise.resolve(false);
                }
            }
            // iOS Safari fallback: CSS full-viewport lockdown mode
            if (rootEl) rootEl.classList.add('lms-is-fullscreen');
            document.body.classList.add('lms-lockdown-scroll');
            return Promise.resolve(true);
        }

        function lockExamUI(reasonMsg) {
            isLocked = true;
            window.lmsMarkExamSubmitted(shellLockKey);
            if (iframe) {
                iframe.setAttribute('src', 'about:blank');
                iframe.removeAttribute('data-src');
            }
            if (examContentEl) {
                examContentEl.innerHTML = '';
                examContentEl.classList.add('lms-exam-masked');
            }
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
                if (resumeBtn) {
                    if (cfg.receiptUrl) {
                        resumeBtn.style.display = 'inline-flex';
                        resumeBtn.textContent = 'Xem biên nhận bài làm';
                        resumeBtn.onclick = function () { window.location.replace(cfg.receiptUrl); };
                    } else {
                        resumeBtn.style.display = 'none';
                    }
                }
            } else if (cfg.receiptUrl) {
                setTimeout(function () { window.location.replace(cfg.receiptUrl); }, 1200);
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
                    // Guaranteed server-side expire fallback if HTML iframe didn't respond to FORCE_SUBMIT
                    if (cfg.forceExpireUrl) {
                        setTimeout(function () {
                            if (isLocked || isSubmitting) return;
                            postJson(cfg.forceExpireUrl, { attemptToken: cfg.attemptToken }).then(function (res) {
                                isLocked = true;
                                if (res && res.receipt_url) {
                                    window.lmsMarkExamSubmitted(shellLockKey);
                                    window.location.replace(res.receipt_url);
                                } else if (cfg.receiptUrl) {
                                    window.lmsMarkExamSubmitted(shellLockKey);
                                    window.location.replace(cfg.receiptUrl);
                                }
                            }).catch(function () {
                                if (cfg.receiptUrl) {
                                    window.lmsMarkExamSubmitted(shellLockKey);
                                    window.location.replace(cfg.receiptUrl);
                                }
                            });
                        }, 2500);
                    }
                }
            }
            tick();
            var timerHandle = setInterval(tick, 1000);
        }

        // 2. Fullscreen Lockdown Gate (masks ALL exam types: HTML+JS, Quiz, Assignment, Embed until fullscreen active)
        var fsBtn = document.getElementById('lms-fullscreen-btn');
        var gateOverlay = document.getElementById('lms-fs-gate-overlay');
        var warnOverlay = document.getElementById('lms-fs-warning-overlay');
        var enterBtn = document.getElementById('lms-fs-enter-btn');
        var resumeBtn = document.getElementById('lms-fs-resume-btn');
        var strictFs = !!(cfg.requireFullscreen && !cfg.isStaffView && !cfg.previewMode && !isLocked);

        function activateFullscreenSession() {
            if (isLocked) return;
            requestShellFullscreen().then(function (entered) {
                if (supportsNativeFs && !entered && !document.fullscreenElement) {
                    if (alertBanner) {
                        alertBanner.style.display = 'block';
                        alertBanner.textContent = 'Trình duyệt chưa cho phép Toàn màn hình. Vui lòng bấm lại nút Bắt đầu Toàn màn hình.';
                    }
                    return;
                }
                hasEnteredFullscreen = true;
                if (gateOverlay) gateOverlay.style.display = 'none';
                if (warnOverlay) warnOverlay.style.display = 'none';
                maskExamContent(false);
                loadDeferredIframe();
            });
        }

        if (fsBtn) {
            fsBtn.addEventListener('click', function () {
                if (document.fullscreenElement) {
                    document.exitFullscreen && document.exitFullscreen();
                } else if (!supportsNativeFs && rootEl && rootEl.classList.contains('lms-is-fullscreen') && !strictFs) {
                    rootEl.classList.remove('lms-is-fullscreen');
                    document.body.classList.remove('lms-lockdown-scroll');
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
            maskExamContent(true);
            gateOverlay.style.display = 'flex';
        } else {
            maskExamContent(false);
            loadDeferredIframe();
        }

        // 3. Anti-Cheat, Anti-Inspect & Anti-Copy Telemetry
        var lastEventMs = 0;
        function reportCheat(eventType, detail, forceImmediate) {
            if (isLocked || cfg.isStaffView || cfg.previewMode || !cfg.antiCheatUrl) return;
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
                maskExamContent(true);
                if (warnOverlay) warnOverlay.style.display = 'flex';
                reportCheat('exit_fullscreen', 'Thoát chế độ toàn màn hình (ESC / Exit Fullscreen)', true);
            } else if (isFs && warnOverlay && !isLocked) {
                warnOverlay.style.display = 'none';
                maskExamContent(false);
            }
        });

        if (cfg.antiCheatEnabled && cfg.antiCheatUrl && !cfg.isStaffView && !cfg.previewMode && !isLocked) {
            document.addEventListener('visibilitychange', function () {
                if (document.hidden) {
                    if (strictFs && !supportsNativeFs && hasEnteredFullscreen) {
                        maskExamContent(true);
                        if (warnOverlay) warnOverlay.style.display = 'flex';
                    }
                    reportCheat('tab_switch', 'Chuyển tab, chuyển ứng dụng hoặc thu nhỏ trình duyệt.');
                }
            });
            window.addEventListener('pagehide', function () {
                if (!isLocked && !isSubmitting) {
                    reportCheat('tab_switch', 'Rời khỏi trang làm bài (pagehide).', true);
                }
            });
            window.addEventListener('blur', function () {
                var activeEl = document.activeElement;
                if (activeEl && activeEl.id === 'lms-sandbox-iframe') return;
                reportCheat('window_blur', 'Rời khỏi cửa sổ thi / mở ứng dụng khác.');
            });
        }

        // Anti-Inspect & Anti-Copy lockdown on outer shell (protects Quiz, Assignment & HTML shell)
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
                reportCheat('copy_paste', 'Cố in nội dung đề thi (Print).', true);
            });
            document.addEventListener('keydown', function (e) {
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
                    if (isLocked || isSubmitting) return;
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
                    isSubmitting = true;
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
                        isSubmitting = false;
                        if (res && res.ok) {
                            isLocked = true;
                            window.lmsMarkExamSubmitted(shellLockKey);
                            setStatus('Đã nộp: ' + res.score + '/' + res.max_score, 'success');
                            if (document.fullscreenElement && document.exitFullscreen) {
                                document.exitFullscreen().catch(function () {});
                            }
                            document.body.classList.remove('lms-lockdown-scroll');
                            try {
                                iframe.contentWindow.postMessage({ type: 'CSOJ_LMS_SUBMIT_ACK', ok: true, result: res }, '*');
                            } catch (e) {}
                            var nextDest = res.receipt_url || cfg.receiptUrl || cfg.postSubmitUrl;
                            setTimeout(function () {
                                wipeExamDomImmediately();
                                if (nextDest) {
                                    window.location.replace(nextDest);
                                }
                            }, 700);
                        } else {
                            setStatus('Lỗi nộp bài: ' + ((res && res.error) || 'Không hợp lệ'), 'danger');
                        }
                    }).catch(function () {
                        isSubmitting = false;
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
                    var badgeEl = document.getElementById('lms-lesson-status-badge');
                    if (pctEl) pctEl.textContent = res.completion_pct + '%';
                    if (timeEl) timeEl.textContent = Math.floor(res.active_seconds / 60) + 'p ' + (res.active_seconds % 60) + 's';
                    if (badgeEl) {
                        if (res.is_studied) {
                            badgeEl.className = 'lms-badge lms-badge-success';
                            badgeEl.innerHTML = '<i class="fa fa-check-circle"></i> Đã học';
                        } else if (res.active_seconds > 0) {
                            badgeEl.className = 'lms-badge lms-badge-info';
                            badgeEl.innerHTML = '<i class="fa fa-clock-o"></i> Đang học';
                        }
                    }
                }).catch(function () {});
            }

            setInterval(sendReadingPing, 20000);
        }
    };
})();
