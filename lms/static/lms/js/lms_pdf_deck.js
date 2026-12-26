/* CSOJ LMS Unified Cinema PDF Deck Engine (Continuous Scroll + Single Page, Zoom, Page Grid Popover, Fullscreen & Reading Telemetry) */
(function () {
    'use strict';

    window.initLmsPdfDeck = function (opts) {
        if (!opts || !opts.stageId || !opts.pdfUrl) return null;
        if (!window.pdfjsLib) return null;

        var stage = document.getElementById(opts.stageId);
        if (!stage || stage.dataset.pdfDeckBooted === '1') return null;
        stage.dataset.pdfDeckBooted = '1';

        if (opts.workerSrc) {
            window.pdfjsLib.GlobalWorkerOptions.workerSrc = opts.workerSrc;
        }

        var viewportEl = stage.querySelector('.js-pdf-viewport');
        var pagesHost = stage.querySelector('.js-pdf-pages');
        var curEl = stage.querySelector('.js-pdf-cur');
        var totEl = stage.querySelector('.js-pdf-tot');
        var fillEl = stage.querySelector('.js-pdf-fill');
        var trackEl = stage.querySelector('.js-pdf-track');
        var cntBtn = stage.querySelector('.js-pdf-counter');
        var popEl = stage.querySelector('.js-pdf-popover');
        var popClose = stage.querySelector('.js-pdf-pop-close');
        var gridEl = stage.querySelector('.js-pdf-grid');
        var zoomLbl = stage.querySelector('.js-pdf-zoom-lbl');
        var modeBtn = stage.querySelector('.js-pdf-mode-btn');
        var fsBtn = stage.querySelector('.js-pdf-fs-btn');
        var sidePrev = stage.querySelector('.js-pdf-side-prev');
        var sideNext = stage.querySelector('.js-pdf-side-next');

        var pdfDoc = null;
        var totalPages = 1;
        var currentPage = 1;
        var viewMode = opts.initialMode === 'single' ? 'single' : 'scroll'; // default: continuous scroll
        var zoomFactor = 1.0; // relative to fit-width
        var basePageWidth = 612;
        var basePageHeight = 792;
        var renderEpoch = 0;
        var renderedAtEpoch = {};
        var renderingPages = {};
        var io = null;
        var scrollDebounce = null;

        function computeScale(page) {
            var vp1 = page.getViewport({ scale: 1.0 });
            var availW = Math.max(280, (viewportEl ? viewportEl.clientWidth : 800) - 36);
            var fitScale = Math.min(2.0, availW / Math.max(1, vp1.width));
            return Math.max(0.45, Math.min(3.5, fitScale * zoomFactor));
        }

        function updateZoomLabel() {
            if (zoomLbl) zoomLbl.textContent = Math.round(zoomFactor * 100) + '%';
        }

        function updateModeBtn() {
            if (modeBtn) {
                modeBtn.innerHTML = viewMode === 'scroll'
                    ? '<i class="fa fa-file-o"></i> <span class="lms-deck-lbl-hide-sm">Từng trang</span>'
                    : '<i class="fa fa-align-justify"></i> <span class="lms-deck-lbl-hide-sm">Cuộn liên tục</span>';
                modeBtn.title = viewMode === 'scroll'
                    ? 'Chuyển sang chế độ xem từng trang riêng lẻ'
                    : 'Chuyển sang chế độ cuộn trang liên tục';
            }
            if (sidePrev) sidePrev.style.display = (viewMode === 'single') ? 'inline-flex' : 'none';
            if (sideNext) sideNext.style.display = (viewMode === 'single') ? 'inline-flex' : 'none';
            stage.classList.toggle('is-pdf-single', viewMode === 'single');
        }

        function renderPageGrid() {
            if (!gridEl) return;
            if (gridEl.childElementCount !== totalPages) {
                gridEl.innerHTML = '';
                for (var i = 1; i <= totalPages; i++) {
                    (function (n) {
                        var b = document.createElement('button');
                        b.type = 'button';
                        b.className = 'lms-deck-grid-item' + (n === currentPage ? ' is-active' : '');
                        b.textContent = String(n);
                        b.addEventListener('click', function () {
                            goToPage(n, true);
                            if (popEl) popEl.classList.remove('is-open');
                        });
                        gridEl.appendChild(b);
                    })(i);
                }
            } else {
                Array.prototype.forEach.call(gridEl.children, function (b, idx) {
                    b.classList.toggle('is-active', idx + 1 === currentPage);
                });
            }
        }

        function syncProgressUI(pageNum) {
            currentPage = Math.max(1, Math.min(totalPages, pageNum || 1));
            if (curEl) curEl.textContent = String(currentPage);
            if (totEl) totEl.textContent = String(totalPages);
            if (fillEl) fillEl.style.width = Math.min(100, (currentPage / Math.max(1, totalPages)) * 100).toFixed(2) + '%';
            renderPageGrid();
            if (window.lmsReadingState) {
                window.lmsReadingState.currentPage = currentPage;
                window.lmsReadingState.totalPages = totalPages;
            }
            if (window.lmsMarkReadingInteraction) window.lmsMarkReadingInteraction();
        }

        function renderSlotCanvas(num) {
            if (!pdfDoc || !pagesHost) return;
            var slot = pagesHost.querySelector('.lms-pdf-page-slot[data-page="' + num + '"]');
            if (!slot) return;
            if (renderedAtEpoch[num] === renderEpoch || renderingPages[num]) return;
            renderingPages[num] = true;
            var myEpoch = renderEpoch;

            pdfDoc.getPage(num).then(function (page) {
                if (myEpoch !== renderEpoch) {
                    renderingPages[num] = false;
                    return;
                }
                var scale = computeScale(page);
                var vp = page.getViewport({ scale: scale });
                var dpr = Math.min(window.devicePixelRatio || 1, 2);
                var canvas = slot.querySelector('canvas');
                if (!canvas) {
                    canvas = document.createElement('canvas');
                    canvas.className = 'lms-pdf-page-canvas';
                    slot.innerHTML = '';
                    slot.appendChild(canvas);
                }
                canvas.width = Math.floor(vp.width * dpr);
                canvas.height = Math.floor(vp.height * dpr);
                canvas.style.width = Math.floor(vp.width) + 'px';
                canvas.style.height = Math.floor(vp.height) + 'px';
                slot.style.width = Math.floor(vp.width) + 'px';
                slot.style.minHeight = Math.floor(vp.height) + 'px';

                var ctx = canvas.getContext('2d');
                ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
                return page.render({ canvasContext: ctx, viewport: vp }).promise.then(function () {
                    renderedAtEpoch[num] = myEpoch;
                    renderingPages[num] = false;
                    slot.classList.add('is-rendered');
                });
            }).catch(function () {
                renderingPages[num] = false;
            });
        }

        function buildSlots() {
            if (!pagesHost || !pdfDoc) return;
            renderEpoch++;
            renderedAtEpoch = {};
            renderingPages = {};
            if (io) { try { io.disconnect(); } catch (e) {} io = null; }

            var availW = Math.max(280, (viewportEl ? viewportEl.clientWidth : 800) - 36);
            var estW = Math.floor(Math.min(availW, basePageWidth * Math.min(2.0, availW / basePageWidth)) * zoomFactor);
            var estH = Math.floor(estW * (basePageHeight / Math.max(1, basePageWidth)));

            pagesHost.innerHTML = '';
            for (var i = 1; i <= totalPages; i++) {
                var slot = document.createElement('div');
                slot.className = 'lms-pdf-page-slot';
                slot.setAttribute('data-page', String(i));
                slot.style.width = estW + 'px';
                slot.style.minHeight = estH + 'px';
                slot.innerHTML = '<div class="lms-pdf-page-loading"><i class="fa fa-spinner fa-spin"></i> Trang ' + i + '</div>';
                if (viewMode === 'single' && i !== currentPage) {
                    slot.style.display = 'none';
                }
                pagesHost.appendChild(slot);
            }

            if (viewMode === 'scroll') {
                if ('IntersectionObserver' in window && viewportEl) {
                    io = new IntersectionObserver(function (entries) {
                        entries.forEach(function (ent) {
                            if (ent.isIntersecting) {
                                var p = parseInt(ent.target.getAttribute('data-page'), 10);
                                if (p) renderSlotCanvas(p);
                            }
                        });
                    }, { root: viewportEl, rootMargin: '420px 0px', threshold: 0.01 });
                    pagesHost.querySelectorAll('.lms-pdf-page-slot').forEach(function (s) { io.observe(s); });
                } else {
                    for (var k = 1; k <= Math.min(totalPages, 5); k++) renderSlotCanvas(k);
                }
                renderSlotCanvas(currentPage);
                if (currentPage < totalPages) renderSlotCanvas(currentPage + 1);
            } else {
                renderSlotCanvas(currentPage);
            }
        }

        function detectMostVisiblePage() {
            if (viewMode !== 'scroll' || !viewportEl || !pagesHost) return;
            var vRect = viewportEl.getBoundingClientRect();
            var bestPage = currentPage;
            var bestVis = -1;
            var slots = pagesHost.querySelectorAll('.lms-pdf-page-slot');
            for (var i = 0; i < slots.length; i++) {
                var r = slots[i].getBoundingClientRect();
                var vis = Math.max(0, Math.min(r.bottom, vRect.bottom) - Math.max(r.top, vRect.top));
                if (vis > bestVis) {
                    bestVis = vis;
                    bestPage = parseInt(slots[i].getAttribute('data-page'), 10) || bestPage;
                }
            }
            if (bestPage !== currentPage) {
                syncProgressUI(bestPage);
            }
            renderSlotCanvas(bestPage);
            if (bestPage > 1) renderSlotCanvas(bestPage - 1);
            if (bestPage < totalPages) renderSlotCanvas(bestPage + 1);
        }

        function goToPage(num, smooth) {
            if (!pdfDoc) return;
            var target = Math.max(1, Math.min(totalPages, parseInt(num, 10) || 1));
            syncProgressUI(target);
            if (viewMode === 'single') {
                pagesHost.querySelectorAll('.lms-pdf-page-slot').forEach(function (s) {
                    var p = parseInt(s.getAttribute('data-page'), 10);
                    s.style.display = (p === target) ? 'flex' : 'none';
                });
                if (viewportEl) viewportEl.scrollTop = 0;
                renderSlotCanvas(target);
            } else {
                var slot = pagesHost.querySelector('.lms-pdf-page-slot[data-page="' + target + '"]');
                if (slot && viewportEl) {
                    var topPos = Math.max(0, slot.offsetTop - 12);
                    try {
                        viewportEl.scrollTo({ top: topPos, behavior: smooth ? 'smooth' : 'auto' });
                    } catch (e) {
                        viewportEl.scrollTop = topPos;
                    }
                }
                renderSlotCanvas(target);
                if (target < totalPages) renderSlotCanvas(target + 1);
            }
        }

        function applyZoom(newFactor) {
            zoomFactor = Math.max(0.5, Math.min(2.5, Math.round(newFactor * 20) / 20));
            updateZoomLabel();
            var keepPage = currentPage;
            buildSlots();
            goToPage(keepPage, false);
        }

        // Bind toolbar controls
        var bFirst = stage.querySelector('.js-pdf-first');
        var bPrev = stage.querySelector('.js-pdf-prev');
        var bNext = stage.querySelector('.js-pdf-next');
        var bZOut = stage.querySelector('.js-pdf-zout');
        var bZIn = stage.querySelector('.js-pdf-zin');
        var bZReset = stage.querySelector('.js-pdf-zreset');
        var bTheme = stage.querySelector('.js-pdf-theme');

        if (bTheme) {
            bTheme.addEventListener('click', function () {
                var siteDark = document.body && document.body.getAttribute('data-theme') === 'dark';
                var currentlyDark = stage.classList.contains('is-deck-dark')
                    || (siteDark && !stage.classList.contains('is-deck-light'));
                stage.classList.toggle('is-deck-dark', !currentlyDark);
                stage.classList.toggle('is-deck-light', currentlyDark);
            });
        }

        if (bFirst) bFirst.addEventListener('click', function () { goToPage(1, true); });
        if (bPrev) bPrev.addEventListener('click', function () { goToPage(currentPage - 1, true); });
        if (bNext) bNext.addEventListener('click', function () { goToPage(currentPage + 1, true); });
        if (sidePrev) sidePrev.addEventListener('click', function () { goToPage(currentPage - 1, false); });
        if (sideNext) sideNext.addEventListener('click', function () { goToPage(currentPage + 1, false); });
        if (bZOut) bZOut.addEventListener('click', function () { applyZoom(zoomFactor - 0.15); });
        if (bZIn) bZIn.addEventListener('click', function () { applyZoom(zoomFactor + 0.15); });
        if (bZReset) bZReset.addEventListener('click', function () { applyZoom(1.0); });

        if (modeBtn) {
            modeBtn.addEventListener('click', function () {
                viewMode = (viewMode === 'scroll') ? 'single' : 'scroll';
                updateModeBtn();
                var keepPage = currentPage;
                buildSlots();
                goToPage(keepPage, false);
            });
        }

        if (cntBtn && popEl) {
            cntBtn.addEventListener('click', function (ev) {
                ev.stopPropagation();
                popEl.classList.toggle('is-open');
            });
        }
        if (popClose && popEl) {
            popClose.addEventListener('click', function () { popEl.classList.remove('is-open'); });
        }
        document.addEventListener('click', function (ev) {
            if (popEl && popEl.classList.contains('is-open') && !popEl.contains(ev.target) && ev.target !== cntBtn) {
                popEl.classList.remove('is-open');
            }
        });

        if (trackEl) {
            trackEl.addEventListener('click', function (ev) {
                var r = trackEl.getBoundingClientRect();
                if (r.width <= 0) return;
                var pct = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
                var tgt = Math.min(totalPages, Math.max(1, Math.floor(pct * totalPages) + 1));
                goToPage(tgt, true);
            });
        }

        if (viewportEl) {
            viewportEl.addEventListener('scroll', function () {
                if (viewMode !== 'scroll') return;
                clearTimeout(scrollDebounce);
                scrollDebounce = setTimeout(detectMostVisiblePage, 90);
            }, { passive: true });
        }

        if (fsBtn) {
            fsBtn.addEventListener('click', function () {
                if (document.fullscreenElement === stage || document.webkitFullscreenElement === stage) {
                    if (document.exitFullscreen) document.exitFullscreen().catch(function () {});
                    else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
                } else if (stage.requestFullscreen) {
                    stage.requestFullscreen().catch(function () {});
                } else if (stage.webkitRequestFullscreen) {
                    try { stage.webkitRequestFullscreen(); } catch (e) {}
                }
            });
            function onFsChange() {
                var inFs = !!(document.fullscreenElement === stage || document.webkitFullscreenElement === stage);
                fsBtn.innerHTML = inFs
                    ? '<i class="fa fa-compress"></i> <span class="lms-deck-lbl-hide-sm">Thoát</span>'
                    : '<i class="fa fa-expand"></i> <span class="lms-deck-lbl-hide-sm">Toàn màn hình</span>';
                if (pdfDoc) {
                    setTimeout(function () {
                        var keep = currentPage;
                        buildSlots();
                        goToPage(keep, false);
                    }, 120);
                }
            }
            document.addEventListener('fullscreenchange', onFsChange);
            document.addEventListener('webkitfullscreenchange', onFsChange);
        }

        document.addEventListener('keydown', function (e) {
            if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
            if (stage.offsetParent === null) return;
            if (viewMode === 'single') {
                if (e.key === 'ArrowRight' || e.key === 'PageDown') { e.preventDefault(); goToPage(currentPage + 1, false); }
                else if (e.key === 'ArrowLeft' || e.key === 'PageUp') { e.preventDefault(); goToPage(currentPage - 1, false); }
            }
            if ((e.ctrlKey || e.metaKey) && (e.key === '+' || e.key === '=')) { e.preventDefault(); applyZoom(zoomFactor + 0.15); }
            else if ((e.ctrlKey || e.metaKey) && e.key === '-') { e.preventDefault(); applyZoom(zoomFactor - 0.15); }
        });

        updateZoomLabel();
        updateModeBtn();

        if (pagesHost) {
            pagesHost.innerHTML = '<div class="lms-pdf-page-loading" style="padding:48px 16px;"><i class="fa fa-spinner fa-spin"></i> Đang tải tài liệu PDF...</div>';
        }

        window.pdfjsLib.getDocument(opts.pdfUrl).promise.then(function (doc) {
            pdfDoc = doc;
            totalPages = Math.max(1, doc.numPages || 1);
            return doc.getPage(1).then(function (p1) {
                var vp1 = p1.getViewport({ scale: 1.0 });
                basePageWidth = vp1.width || 612;
                basePageHeight = vp1.height || 792;
                syncProgressUI(1);
                buildSlots();
            });
        }).catch(function () {
            if (pagesHost) {
                pagesHost.innerHTML = '<div class="alert alert-warning" style="margin:18px;">Không thể tải tệp PDF. Vui lòng thử tải lại trang.</div>';
            }
        });

        return {
            goToPage: goToPage,
            setZoom: applyZoom
        };
    };
})();
