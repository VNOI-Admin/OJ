/* CSOJ LMS Executive Dashboard — Zero-Dependency Interactive SVG Charts & Refined Entrance Animations */
(function () {
    'use strict';

    var SVG_NS = 'http://www.w3.org/2000/svg';
    var prefersReduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    function el(tag, attrs, text) {
        var node = document.createElementNS(SVG_NS, tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) {
                node.setAttribute(k, String(attrs[k]));
            });
        }
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    // Shared sleek floating glass tooltip
    var tooltip = null;
    function getTooltip() {
        if (!tooltip) {
            tooltip = document.createElement('div');
            tooltip.className = 'lms-dash-tooltip';
            tooltip.setAttribute('role', 'tooltip');
            document.body.appendChild(tooltip);
        }
        return tooltip;
    }
    function showTip(ev, html) {
        var t = getTooltip();
        t.innerHTML = html;
        t.classList.add('is-visible');
        moveTip(ev);
    }
    function moveTip(ev) {
        if (!tooltip || !tooltip.classList.contains('is-visible')) return;
        var pad = 14;
        var x = ev.clientX + pad;
        var y = ev.clientY - tooltip.offsetHeight - 10;
        if (x + tooltip.offsetWidth > window.innerWidth - 10) {
            x = ev.clientX - tooltip.offsetWidth - pad;
        }
        if (y < 10) y = ev.clientY + 16;
        tooltip.style.left = Math.max(8, x) + 'px';
        tooltip.style.top = Math.max(8, y) + 'px';
    }
    function hideTip() {
        if (tooltip) tooltip.classList.remove('is-visible');
    }

    // 1. Subtle ease-out count-up animation for KPI numbers
    function animateCounters() {
        var nodes = document.querySelectorAll('.js-dash-count');
        nodes.forEach(function (node) {
            var raw = node.getAttribute('data-target');
            if (raw === null || raw === '' || raw === '—') return;
            var target = parseFloat(raw);
            if (isNaN(target)) return;
            var decimals = parseInt(node.getAttribute('data-decimals') || '0', 10) || 0;
            var suffix = node.getAttribute('data-suffix') || '';
            if (prefersReduced || target === 0) {
                node.textContent = target.toFixed(decimals) + suffix;
                return;
            }
            var startTs = null;
            var duration = 680;
            function step(ts) {
                if (!startTs) startTs = ts;
                var p = Math.min(1, (ts - startTs) / duration);
                var eased = 1 - Math.pow(1 - p, 3);
                var cur = target * eased;
                node.textContent = (decimals > 0 ? cur.toFixed(decimals) : Math.round(cur).toLocaleString('vi-VN')) + suffix;
                if (p < 1) requestAnimationFrame(step);
                else node.textContent = (decimals > 0 ? target.toFixed(decimals) : Math.round(target).toLocaleString('vi-VN')) + suffix;
            }
            requestAnimationFrame(step);
        });
    }

    // Helper: smooth cubic Bezier SVG path through points
    function buildSmoothPath(pts) {
        if (!pts.length) return '';
        if (pts.length === 1) return 'M ' + pts[0].x.toFixed(1) + ' ' + pts[0].y.toFixed(1);
        var d = 'M ' + pts[0].x.toFixed(1) + ' ' + pts[0].y.toFixed(1);
        for (var i = 0; i < pts.length - 1; i++) {
            var p0 = pts[i === 0 ? 0 : i - 1];
            var p1 = pts[i];
            var p2 = pts[i + 1];
            var p3 = pts[i + 2 < pts.length ? i + 2 : pts.length - 1];
            var cp1x = p1.x + (p2.x - p0.x) / 6;
            var cp1y = p1.y + (p2.y - p0.y) / 6;
            var cp2x = p2.x - (p3.x - p1.x) / 6;
            var cp2y = p2.y - (p3.y - p1.y) / 6;
            d += ' C ' + cp1x.toFixed(1) + ' ' + cp1y.toFixed(1) + ', ' +
                cp2x.toFixed(1) + ' ' + cp2y.toFixed(1) + ', ' +
                p2.x.toFixed(1) + ' ' + p2.y.toFixed(1);
        }
        return d;
    }

    // 2. Smooth Multi-Series Area & Line Chart (Activity Trend)
    function renderActivityChart(containerId, labels, seriesList) {
        var box = document.getElementById(containerId);
        if (!box || !labels || !labels.length) return;
        box.innerHTML = '';

        var W = Math.max(320, box.clientWidth || 520);
        var H = 225;
        var padL = 36, padR = 14, padT = 18, padB = 30;
        var plotW = W - padL - padR;
        var plotH = H - padT - padB;

        var maxVal = 0;
        seriesList.forEach(function (s) {
            s.values.forEach(function (v) { if (v > maxVal) maxVal = v; });
        });
        var yMax = maxVal <= 4 ? 4 : Math.ceil(maxVal * 1.18);
        var ticks = 4;

        var svg = el('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'lms-dash-svg', role: 'img', 'aria-label': 'Biểu đồ xu hướng hoạt động' });
        var defs = el('defs');
        seriesList.forEach(function (s, idx) {
            var grad = el('linearGradient', { id: containerId + '_grad_' + idx, x1: '0', y1: '0', x2: '0', y2: '1' });
            grad.appendChild(el('stop', { offset: '0%', 'stop-color': s.color, 'stop-opacity': '0.26' }));
            grad.appendChild(el('stop', { offset: '100%', 'stop-color': s.color, 'stop-opacity': '0.01' }));
            defs.appendChild(grad);
        });
        svg.appendChild(defs);

        // Horizontal grid & Y-axis labels
        for (var t = 0; t <= ticks; t++) {
            var yVal = Math.round((yMax / ticks) * (ticks - t));
            var yPos = padT + (plotH / ticks) * t;
            svg.appendChild(el('line', {
                x1: padL, y1: yPos.toFixed(1), x2: W - padR, y2: yPos.toFixed(1),
                class: 'lms-dash-gridline'
            }));
            svg.appendChild(el('text', {
                x: padL - 7, y: (yPos + 3.5).toFixed(1), 'text-anchor': 'end', class: 'lms-dash-axis-txt'
            }, yVal));
        }

        var stepX = labels.length > 1 ? plotW / (labels.length - 1) : 0;
        var xCoords = labels.map(function (_, i) { return padL + stepX * i; });

        // X-axis labels (thin out automatically on narrow screens)
        var labelStride = W < 420 ? 3 : (labels.length > 10 ? 2 : 1);
        labels.forEach(function (lbl, i) {
            if (i % labelStride === 0 || i === labels.length - 1) {
                svg.appendChild(el('text', {
                    x: xCoords[i].toFixed(1), y: H - 8, 'text-anchor': 'middle', class: 'lms-dash-axis-txt'
                }, lbl));
            }
        });

        // Draw series areas & smooth lines
        seriesList.forEach(function (s, sIdx) {
            var pts = s.values.map(function (v, i) {
                var ratio = yMax > 0 ? (v / yMax) : 0;
                return { x: xCoords[i], y: padT + plotH - ratio * plotH, v: v };
            });
            var lineD = buildSmoothPath(pts);
            var areaD = lineD +
                ' L ' + pts[pts.length - 1].x.toFixed(1) + ' ' + (padT + plotH).toFixed(1) +
                ' L ' + pts[0].x.toFixed(1) + ' ' + (padT + plotH).toFixed(1) + ' Z';

            var areaPath = el('path', { d: areaD, fill: 'url(#' + containerId + '_grad_' + sIdx + ')', class: 'lms-dash-area' });
            svg.appendChild(areaPath);

            var linePath = el('path', {
                d: lineD, fill: 'none', stroke: s.color, 'stroke-width': '2.4',
                'stroke-linecap': 'round', 'stroke-linejoin': 'round', class: 'lms-dash-line'
            });
            svg.appendChild(linePath);

            if (!prefersReduced) {
                requestAnimationFrame(function () {
                    try {
                        var len = linePath.getTotalLength();
                        linePath.style.strokeDasharray = len;
                        linePath.style.strokeDashoffset = len;
                        linePath.getBoundingClientRect();
                        linePath.style.transition = 'stroke-dashoffset 0.9s cubic-bezier(0.22, 1, 0.36, 1) ' + (sIdx * 0.12) + 's';
                        linePath.style.strokeDashoffset = '0';
                    } catch (e) {}
                });
            }

            pts.forEach(function (pt) {
                if (pt.v > 0) {
                    svg.appendChild(el('circle', {
                        cx: pt.x.toFixed(1), cy: pt.y.toFixed(1), r: '3.2',
                        fill: '#ffffff', stroke: s.color, 'stroke-width': '2', class: 'lms-dash-dot'
                    }));
                }
            });
        });

        // Interactive hover crosshair & column hit targets
        var crossLine = el('line', {
            x1: padL, y1: padT, x2: padL, y2: padT + plotH,
            class: 'lms-dash-crosshair', opacity: '0'
        });
        svg.appendChild(crossLine);

        var colW = labels.length > 1 ? Math.max(12, stepX) : plotW;
        labels.forEach(function (lbl, i) {
            var hit = el('rect', {
                x: Math.max(padL, xCoords[i] - colW / 2).toFixed(1),
                y: padT,
                width: colW.toFixed(1),
                height: plotH,
                fill: 'transparent',
                style: 'cursor:pointer;'
            });
            hit.addEventListener('mouseenter', function (ev) {
                crossLine.setAttribute('x1', xCoords[i].toFixed(1));
                crossLine.setAttribute('x2', xCoords[i].toFixed(1));
                crossLine.setAttribute('opacity', '1');
                var lines = ['<div class="lms-dash-tip-title">Ngày ' + lbl + '</div>'];
                seriesList.forEach(function (s) {
                    lines.push('<div class="lms-dash-tip-row"><span class="lms-dash-tip-dot" style="background:' + s.color + '"></span>' +
                        s.name + ': <strong>' + s.values[i] + '</strong></div>');
                });
                showTip(ev, lines.join(''));
            });
            hit.addEventListener('mousemove', moveTip);
            hit.addEventListener('mouseleave', function () {
                crossLine.setAttribute('opacity', '0');
                hideTip();
            });
            svg.appendChild(hit);
        });

        box.appendChild(svg);
    }

    // 3. Rounded Column Bar Chart (TT 22 Score Distribution)
    function renderScoreBandsChart(containerId, bands, total) {
        var box = document.getElementById(containerId);
        if (!box || !bands || !bands.length) return;
        box.innerHTML = '';

        var W = Math.max(300, box.clientWidth || 440);
        var H = 225;
        var padL = 34, padR = 14, padT = 26, padB = 34;
        var plotW = W - padL - padR;
        var plotH = H - padT - padB;

        var maxCnt = 0;
        bands.forEach(function (b) { if (b.count > maxCnt) maxCnt = b.count; });
        var yMax = maxCnt <= 4 ? 4 : Math.ceil(maxCnt * 1.18);

        var svg = el('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'lms-dash-svg', role: 'img', 'aria-label': 'Biểu đồ phân bố phổ điểm TT 22' });

        for (var t = 0; t <= 4; t++) {
            var yVal = Math.round((yMax / 4) * (4 - t));
            var yPos = padT + (plotH / 4) * t;
            svg.appendChild(el('line', { x1: padL, y1: yPos.toFixed(1), x2: W - padR, y2: yPos.toFixed(1), class: 'lms-dash-gridline' }));
            svg.appendChild(el('text', { x: padL - 7, y: (yPos + 3.5).toFixed(1), 'text-anchor': 'end', class: 'lms-dash-axis-txt' }, yVal));
        }

        var slotW = plotW / bands.length;
        var barW = Math.min(54, slotW * 0.54);

        bands.forEach(function (b, idx) {
            var cx = padL + slotW * idx + slotW / 2;
            var x = cx - barW / 2;
            var ratio = yMax > 0 ? (b.count / yMax) : 0;
            var targetH = b.count > 0 ? Math.max(6, ratio * plotH) : 3;
            var targetY = padT + plotH - targetH;

            // Background ghost track
            svg.appendChild(el('rect', {
                x: x.toFixed(1), y: padT, width: barW.toFixed(1), height: plotH,
                rx: '7', ry: '7', class: 'lms-dash-bar-track'
            }));

            var rect = el('rect', {
                x: x.toFixed(1),
                y: prefersReduced ? targetY.toFixed(1) : (padT + plotH).toFixed(1),
                width: barW.toFixed(1),
                height: prefersReduced ? targetH.toFixed(1) : '0',
                rx: '7', ry: '7',
                fill: b.color,
                opacity: b.count > 0 ? '0.92' : '0.28',
                style: 'cursor:pointer; transition: height 0.72s cubic-bezier(0.22,1,0.36,1) ' + (idx * 0.08) + 's, y 0.72s cubic-bezier(0.22,1,0.36,1) ' + (idx * 0.08) + 's, opacity 0.2s;'
            });
            svg.appendChild(rect);

            if (!prefersReduced) {
                requestAnimationFrame(function () {
                    rect.setAttribute('y', targetY.toFixed(1));
                    rect.setAttribute('height', targetH.toFixed(1));
                });
            }

            // Top count + % label
            var lblTop = b.count > 0 ? (b.count + ' (' + b.pct + '%)') : '0';
            svg.appendChild(el('text', {
                x: cx.toFixed(1), y: (targetY - 6).toFixed(1), 'text-anchor': 'middle', class: 'lms-dash-val-txt'
            }, lblTop));

            // X label
            svg.appendChild(el('text', {
                x: cx.toFixed(1), y: H - 10, 'text-anchor': 'middle', class: 'lms-dash-axis-txt'
            }, b.short));

            rect.addEventListener('mouseenter', function (ev) {
                rect.setAttribute('opacity', '1');
                showTip(ev, '<div class="lms-dash-tip-title">' + b.label + '</div>' +
                    '<div class="lms-dash-tip-row"><span class="lms-dash-tip-dot" style="background:' + b.color + '"></span>' +
                    'Số bài: <strong>' + b.count + '</strong> / ' + total + ' (' + b.pct + '%)</div>');
            });
            rect.addEventListener('mousemove', moveTip);
            rect.addEventListener('mouseleave', function () {
                rect.setAttribute('opacity', b.count > 0 ? '0.92' : '0.28');
                hideTip();
            });
        });

        box.appendChild(svg);
    }

    // 4. Animated SVG Donut Chart (Resource Mix)
    function renderDonutChart(containerId, legendId, items, total) {
        var box = document.getElementById(containerId);
        var leg = document.getElementById(legendId);
        if (!box) return;
        box.innerHTML = '';
        if (leg) leg.innerHTML = '';

        var size = 186;
        var cx = size / 2, cy = size / 2;
        var r = 68, strokeW = 20;
        var circ = 2 * Math.PI * r;

        var svg = el('svg', { viewBox: '0 0 ' + size + ' ' + size, class: 'lms-dash-donut-svg', role: 'img', 'aria-label': 'Biểu đồ cơ cấu kho học liệu' });

        // Track ring
        svg.appendChild(el('circle', {
            cx: cx, cy: cy, r: r, fill: 'none', 'stroke-width': strokeW, class: 'lms-dash-donut-track'
        }));

        var sum = items.reduce(function (a, it) { return a + it.count; }, 0);
        var offset = 0;

        items.forEach(function (it, idx) {
            if (!sum) return;
            var frac = it.count / sum;
            var segLen = Math.max(2, frac * circ - (items.length > 1 ? 3 : 0));
            var pct = Math.round(frac * 100);
            var seg = el('circle', {
                cx: cx, cy: cy, r: r, fill: 'none',
                stroke: it.color,
                'stroke-width': strokeW,
                'stroke-linecap': 'round',
                'stroke-dasharray': (prefersReduced ? segLen.toFixed(2) : '0') + ' ' + circ.toFixed(2),
                'stroke-dashoffset': (-offset).toFixed(2),
                transform: 'rotate(-90 ' + cx + ' ' + cy + ')',
                style: 'cursor:pointer; transition: stroke-dasharray 0.8s cubic-bezier(0.22,1,0.36,1) ' + (idx * 0.08) + 's, stroke-width 0.18s ease;'
            });
            svg.appendChild(seg);
            if (!prefersReduced) {
                requestAnimationFrame(function () {
                    seg.setAttribute('stroke-dasharray', segLen.toFixed(2) + ' ' + circ.toFixed(2));
                });
            }
            seg.addEventListener('mouseenter', function (ev) {
                seg.setAttribute('stroke-width', String(strokeW + 4));
                showTip(ev, '<div class="lms-dash-tip-title">' + it.label + '</div>' +
                    '<div class="lms-dash-tip-row"><span class="lms-dash-tip-dot" style="background:' + it.color + '"></span>' +
                    '<strong>' + it.count + '</strong> học liệu (' + pct + '%)</div>');
            });
            seg.addEventListener('mousemove', moveTip);
            seg.addEventListener('mouseleave', function () {
                seg.setAttribute('stroke-width', String(strokeW));
                hideTip();
            });

            if (leg) {
                var row = document.createElement('div');
                row.className = 'lms-dash-legend-item';
                row.innerHTML =
                    '<span class="lms-dash-legend-swatch" style="background:' + it.color + '"></span>' +
                    '<span class="lms-dash-legend-lbl">' + it.label + '</span>' +
                    '<strong class="lms-dash-legend-val">' + it.count + ' <span class="lms-muted">(' + pct + '%)</span></strong>';
                row.addEventListener('mouseenter', function () { seg.setAttribute('stroke-width', String(strokeW + 4)); });
                row.addEventListener('mouseleave', function () { seg.setAttribute('stroke-width', String(strokeW)); });
                leg.appendChild(row);
            }
            offset += frac * circ;
        });

        // Center total readout
        svg.appendChild(el('text', { x: cx, y: cy - 2, 'text-anchor': 'middle', class: 'lms-dash-donut-num' }, total));
        svg.appendChild(el('text', { x: cx, y: cy + 16, 'text-anchor': 'middle', class: 'lms-dash-donut-sub' }, 'học liệu'));

        box.appendChild(svg);
    }

    // 5. Student Progress Ring SVG
    function renderStudentRing(containerId, pct) {
        var box = document.getElementById(containerId);
        if (!box) return;
        box.innerHTML = '';
        var size = 96, cx = 48, cy = 48, r = 38, sw = 9;
        var circ = 2 * Math.PI * r;
        var target = (Math.max(0, Math.min(100, pct)) / 100) * circ;
        var svg = el('svg', { viewBox: '0 0 96 96', width: '96', height: '96' });
        svg.appendChild(el('circle', { cx: cx, cy: cy, r: r, fill: 'none', 'stroke-width': sw, class: 'lms-dash-donut-track' }));
        var fg = el('circle', {
            cx: cx, cy: cy, r: r, fill: 'none', stroke: '#3b82f6', 'stroke-width': sw, 'stroke-linecap': 'round',
            'stroke-dasharray': (prefersReduced ? target.toFixed(1) : '0') + ' ' + circ.toFixed(1),
            transform: 'rotate(-90 48 48)',
            style: 'transition: stroke-dasharray 0.9s cubic-bezier(0.22,1,0.36,1);'
        });
        svg.appendChild(fg);
        svg.appendChild(el('text', { x: cx, y: cy + 5, 'text-anchor': 'middle', class: 'lms-dash-ring-txt' }, pct + '%'));
        box.appendChild(svg);
        if (!prefersReduced) {
            requestAnimationFrame(function () {
                fg.setAttribute('stroke-dasharray', target.toFixed(1) + ' ' + circ.toFixed(1));
            });
        }
    }

    // 6. Animate horizontal progress bars on load
    function animateProgressBars() {
        document.querySelectorAll('.js-dash-hbar').forEach(function (bar, idx) {
            var targetW = bar.getAttribute('data-w') || '0%';
            if (prefersReduced) {
                bar.style.width = targetW;
            } else {
                bar.style.width = '0%';
                setTimeout(function () { bar.style.width = targetW; }, 120 + idx * 55);
            }
        });
    }

    window.initLmsDashboard = function (teacherData, studentData) {
        animateCounters();
        animateProgressBars();

        function drawTeacherCharts() {
            if (!teacherData) return;
            if (teacherData.activity_14d) {
                renderActivityChart('dash-chart-activity', teacherData.activity_14d.labels, [
                    { name: 'Bài làm trong Lớp', values: teacherData.activity_14d.classroom, color: '#4f46e5' },
                    { name: 'Học liệu mở (QR)', values: teacherData.activity_14d.open_qr, color: '#10b981' }
                ]);
            }
            if (teacherData.score_bands) {
                renderScoreBandsChart('dash-chart-scores', teacherData.score_bands, teacherData.score_total || 0);
            }
            if (teacherData.resource_mix) {
                renderDonutChart('dash-chart-resources', 'dash-chart-resources-legend', teacherData.resource_mix, teacherData.resource_total || 0);
            }
        }

        function drawStudentCharts() {
            if (!studentData) return;
            if (studentData.activity_7d) {
                renderActivityChart('dash-stu-chart-activity', studentData.activity_7d.labels, [
                    { name: 'Lượt làm bài của bạn', values: studentData.activity_7d.values, color: '#3b82f6' }
                ]);
            }
            if (typeof studentData.completion_pct === 'number') {
                renderStudentRing('dash-stu-ring', studentData.completion_pct);
            }
        }

        drawTeacherCharts();
        drawStudentCharts();

        var resizeTimer = null;
        window.addEventListener('resize', function () {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(function () {
                drawTeacherCharts();
                drawStudentCharts();
            }, 180);
        }, { passive: true });
    };
})();
