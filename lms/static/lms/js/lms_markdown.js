/**
 * CSOJ LMS Reusable Martor-Style Markdown + LaTeX Editor & Lazy MathJax Typesetter (Offline / LAN-Ready)
 *
 * Declarative usage on ANY <textarea>:
 *   - Full CSOJ Martor Editor (Editor | Preview tabs + full toolbar + image upload):
 *       <textarea name="stem" data-lms-md="1" rows="6"></textarea>
 *   - Compact Markdown Editor (slim toolbar + inline Preview toggle — ideal for MCQ choices, T/F statements, Listening items):
 *       <textarea name="opt_A" data-lms-md="compact" rows="2"></textarea>
 *
 * Programmatic API:
 *   - window.LmsMarkdown.mount(textarea)
 *   - window.LmsMarkdown.mountAll(root)
 *   - window.LmsMarkdown.typesetMath(rootEl)
 */
(function (global) {
    'use strict';

    var mountedMap = new WeakMap();
    var mathJaxPromise = null;

    function getCsrf() {
        var inp = document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (inp && inp.value) return inp.value;
        var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return m ? decodeURIComponent(m[1]) : '';
    }

    function ensureMathJaxLoaded() {
        if (global.MathJax && typeof global.MathJax.typesetPromise === 'function') {
            return Promise.resolve(global.MathJax);
        }
        if (mathJaxPromise) return mathJaxPromise;

        var mjUrl = global.LMS_MATHJAX_URL || '/static/vnoj/mathjax/3.2.0/es5/tex-chtml.min.js';
        var cfgUrl = global.LMS_MATHJAX_CONFIG_URL || '/static/lms/js/lms_mathjax_config.js?v=20261225a';

        mathJaxPromise = new Promise(function (resolve) {
            function loadCore() {
                var s = document.createElement('script');
                s.src = mjUrl;
                s.async = true;
                s.onload = function () {
                    var ready = (global.MathJax && global.MathJax.startup && global.MathJax.startup.promise)
                        ? global.MathJax.startup.promise
                        : Promise.resolve();
                    ready.then(function () { resolve(global.MathJax || null); }).catch(function () { resolve(null); });
                };
                s.onerror = function () { resolve(null); };
                document.head.appendChild(s);
            }
            if (global.MathJax && global.MathJax.tex) {
                loadCore();
            } else {
                var c = document.createElement('script');
                c.src = cfgUrl;
                c.onload = loadCore;
                c.onerror = loadCore;
                document.head.appendChild(c);
            }
        });
        return mathJaxPromise;
    }

    function hasMathInElement(el) {
        if (!el) return false;
        if (el.querySelector && el.querySelector('.lms-math')) return true;
        var txt = el.textContent || '';
        return (
            txt.indexOf('$') !== -1 ||
            txt.indexOf('\\(') !== -1 ||
            txt.indexOf('\\[') !== -1 ||
            txt.indexOf('~') !== -1 ||
            txt.indexOf('\\begin{') !== -1
        );
    }

    function typesetMath(el) {
        var target = el || document.body;
        if (!target || !hasMathInElement(target)) return;
        ensureMathJaxLoaded().then(function (mj) {
            if (mj && typeof mj.typesetPromise === 'function') {
                mj.typesetPromise([target]).catch(function () {});
            }
        });
    }

    function wrapSelection(ta, before, after, placeholder) {
        var start = ta.selectionStart || 0;
        var end = ta.selectionEnd || 0;
        var val = ta.value || '';
        var selected = val.slice(start, end) || placeholder || '';
        var next = val.slice(0, start) + before + selected + after + val.slice(end);
        ta.value = next;
        ta.focus();
        var curStart = start + before.length;
        ta.setSelectionRange(curStart, curStart + selected.length);
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        ta.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function prefixLines(ta, prefix, placeholder) {
        var start = ta.selectionStart || 0;
        var end = ta.selectionEnd || 0;
        var val = ta.value || '';
        var selected = val.slice(start, end) || placeholder || '';
        var lines = selected.split('\n').map(function (ln, idx) {
            if (prefix === '1. ') return (idx + 1) + '. ' + ln;
            return prefix + ln;
        }).join('\n');
        var needLeadingNl = start > 0 && val.charAt(start - 1) !== '\n' ? '\n' : '';
        ta.value = val.slice(0, start) + needLeadingNl + lines + val.slice(end);
        ta.focus();
        var pos = start + needLeadingNl.length + lines.length;
        ta.setSelectionRange(pos, pos);
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        ta.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function insertText(ta, snippet) {
        var start = ta.selectionStart || 0;
        var end = ta.selectionEnd || 0;
        var val = ta.value || '';
        ta.value = val.slice(0, start) + snippet + val.slice(end);
        ta.focus();
        var pos = start + snippet.length;
        ta.setSelectionRange(pos, pos);
        ta.dispatchEvent(new Event('input', { bubbles: true }));
        ta.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function requestServerPreview(rawText, inline) {
        var url = global.LMS_MD_PREVIEW_URL || '/lms/api/markdown/preview/';
        return fetch(url, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrf()
            },
            body: JSON.stringify({ text: rawText || '', inline: !!inline })
        }).then(function (r) { return r.json(); }).then(function (d) {
            if (d && d.ok) return d.html || '';
            return '<div class="lms-muted">(Không thể tải bản xem trước)</div>';
        }).catch(function () {
            var escaped = String(rawText || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            return '<div style="white-space:pre-wrap;">' + escaped + '</div>';
        });
    }

    function uploadImageFile(file) {
        var url = global.LMS_MD_UPLOAD_URL || '/lms/api/markdown/upload-image/';
        var fd = new FormData();
        fd.append('image', file);
        return fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCsrf() },
            body: fd
        }).then(function (r) { return r.json(); });
    }

    var FULL_TOOLS = [
        { act: 'bold', icon: '<strong>B</strong>', title: 'Chữ đậm (Ctrl+B)' },
        { act: 'italic', icon: '<em>I</em>', title: 'Chữ nghiêng (Ctrl+I)' },
        { act: 'hr', icon: '<i class="fa fa-minus"></i>', title: 'Đường kẻ ngang' },
        { act: 'heading', icon: '<strong>H</strong>', title: 'Tiêu đề (Heading)' },
        { act: 'code', icon: '<i class="fa fa-code"></i>', title: 'Mã nguồn / Khối code' },
        { act: 'math', icon: 'x<sup>2</sup>', title: 'Công thức Toán / LaTeX ($...$)' },
        { act: 'quote', icon: '<i class="fa fa-quote-left"></i>', title: 'Trích dẫn (Blockquote)' },
        { act: 'ul', icon: '<i class="fa fa-list-ul"></i>', title: 'Danh sách chấm đầu dòng' },
        { act: 'ol', icon: '<i class="fa fa-list-ol"></i>', title: 'Danh sách đánh số' },
        { act: 'link', icon: '<i class="fa fa-link"></i>', title: 'Chèn liên kết (Ctrl+K)' },
        { act: 'image', icon: '<i class="fa fa-picture-o"></i>', title: 'Chèn ảnh từ URL' },
        { act: 'upload', icon: '<i class="fa fa-upload"></i>', title: 'Tải ảnh từ máy tính lên' },
        { act: 'table', icon: '<i class="fa fa-table"></i>', title: 'Chèn bảng Markdown' },
        { act: 'help', icon: '<i class="fa fa-question-circle"></i>', title: 'Hướng dẫn cú pháp Markdown & LaTeX' }
    ];

    var COMPACT_TOOLS = [
        { act: 'bold', icon: '<strong>B</strong>', title: 'Chữ đậm (Ctrl+B)' },
        { act: 'italic', icon: '<em>I</em>', title: 'Chữ nghiêng (Ctrl+I)' },
        { act: 'code', icon: '<i class="fa fa-code"></i>', title: 'Mã nội dòng (`code`)' },
        { act: 'math', icon: 'x<sup>2</sup>', title: 'Công thức Toán ($...$)' },
        { act: 'ul', icon: '<i class="fa fa-list-ul"></i>', title: 'Danh sách' },
        { act: 'link', icon: '<i class="fa fa-link"></i>', title: 'Chèn liên kết' },
        { act: 'upload', icon: '<i class="fa fa-upload"></i>', title: 'Tải ảnh lên' }
    ];

    function mount(ta) {
        if (!ta || ta.tagName !== 'TEXTAREA') return null;
        if (mountedMap.has(ta)) return mountedMap.get(ta);
        if (ta.getAttribute('data-lms-monaco') === '1') return null;

        var mode = (ta.getAttribute('data-lms-md') || '1').toLowerCase();
        var isCompact = (mode === 'compact');
        var tools = isCompact ? COMPACT_TOOLS : FULL_TOOLS;

        var wrap = document.createElement('div');
        wrap.className = 'lms-md-editor' + (isCompact ? ' is-compact' : '');

        var header = document.createElement('div');
        header.className = 'lms-md-header';

        // Left: Editor | Preview tabs (matches CSOJ Martor style!)
        var tabs = document.createElement('div');
        tabs.className = 'lms-md-tabs';
        var tabEdit = document.createElement('button');
        tabEdit.type = 'button';
        tabEdit.className = 'lms-md-tab active';
        tabEdit.innerHTML = '<i class="fa fa-pencil-square-o"></i> <span>Editor</span>';
        var tabPrev = document.createElement('button');
        tabPrev.type = 'button';
        tabPrev.className = 'lms-md-tab';
        tabPrev.innerHTML = '<i class="fa fa-eye"></i> <span>Preview</span>';
        tabs.appendChild(tabEdit);
        tabs.appendChild(tabPrev);

        // Right: Formatting toolbar
        var bar = document.createElement('div');
        bar.className = 'lms-md-toolbar';

        var fileInput = document.createElement('input');
        fileInput.type = 'file';
        fileInput.accept = 'image/png,image/jpeg,image/gif,image/webp';
        fileInput.style.display = 'none';

        var helpBox = document.createElement('div');
        helpBox.className = 'lms-md-help';
        helpBox.style.display = 'none';
        helpBox.innerHTML =
            '<strong>Cú pháp nhanh (Markdown &amp; LaTeX / chuẩn VNOJ):</strong> ' +
            '<code>**Đậm**</code> · <code>*Nghiêng*</code> · <code>~~Gạch ngang~~</code> · <code>`code`</code> · ' +
            '<code>$x^2 + 1$</code> hoặc <code>~x^2 + 1~</code> · <code>$$\\frac{a}{b}$$</code> · ' +
            '<code>\\(...\\)</code> · <code>\\[...\\]</code> · <code>\\$100</code> (ký hiệu đô la) · ' +
            '<code>[Chữ](https://...)</code> · <code>![Ảnh](url)</code>';

        function runAction(act, btnEl) {
            if (act === 'bold') wrapSelection(ta, '**', '**', 'chữ đậm');
            else if (act === 'italic') wrapSelection(ta, '*', '*', 'chữ nghiêng');
            else if (act === 'hr') insertText(ta, '\n\n---\n\n');
            else if (act === 'heading') prefixLines(ta, '### ', 'Tiêu đề');
            else if (act === 'code') {
                var sel = (ta.value || '').slice(ta.selectionStart || 0, ta.selectionEnd || 0);
                if (sel.indexOf('\n') >= 0 || (!isCompact && !sel)) {
                    wrapSelection(ta, '\n```\n', '\n```\n', 'code');
                } else {
                    wrapSelection(ta, '`', '`', 'code');
                }
            } else if (act === 'math') {
                wrapSelection(ta, '$', '$', 'x^2 + 1');
            } else if (act === 'quote') {
                prefixLines(ta, '> ', 'Trích dẫn');
            } else if (act === 'ul') {
                prefixLines(ta, '- ', 'Mục danh sách');
            } else if (act === 'ol') {
                prefixLines(ta, '1. ', 'Mục số 1');
            } else if (act === 'link') {
                var u = prompt('Nhập địa chỉ liên kết (URL):', 'https://');
                if (u) wrapSelection(ta, '[', '](' + u.trim() + ')', 'Tên liên kết');
            } else if (act === 'image') {
                var imgUrl = prompt('Nhập đường dẫn hình ảnh (URL):', 'https://');
                if (imgUrl) insertText(ta, '![Hình minh họa](' + imgUrl.trim() + ')');
            } else if (act === 'upload') {
                fileInput.value = '';
                fileInput.click();
            } else if (act === 'table') {
                insertText(ta, '\n| Cột 1 | Cột 2 |\n| --- | --- |\n| Dữ liệu 1 | Dữ liệu 2 |\n');
            } else if (act === 'help') {
                helpBox.style.display = (helpBox.style.display === 'none') ? 'block' : 'none';
                if (btnEl) btnEl.classList.toggle('active', helpBox.style.display === 'block');
            }
        }

        tools.forEach(function (t) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'lms-md-tbtn';
            b.title = t.title;
            b.innerHTML = t.icon;
            b.addEventListener('click', function () {
                if (previewBox.style.display !== 'none' && t.act !== 'help') {
                    switchTab('edit');
                }
                runAction(t.act, b);
            });
            bar.appendChild(b);
        });

        fileInput.addEventListener('change', function () {
            var f = fileInput.files && fileInput.files[0];
            if (!f) return;
            var statusNote = '![Đang tải ảnh...]';
            insertText(ta, statusNote);
            uploadImageFile(f).then(function (d) {
                if (d && d.ok && d.url) {
                    var alt = (d.filename || 'image').replace(/[\[\]]/g, '');
                    ta.value = ta.value.replace(statusNote, '![' + alt + '](' + d.url + ')');
                } else {
                    ta.value = ta.value.replace(statusNote, '');
                    alert((d && d.error) || 'Không thể tải ảnh lên.');
                }
                ta.dispatchEvent(new Event('input', { bubbles: true }));
                ta.dispatchEvent(new Event('change', { bubbles: true }));
            }).catch(function () {
                ta.value = ta.value.replace(statusNote, '');
                alert('Lỗi kết nối khi tải ảnh lên.');
            });
        });

        header.appendChild(tabs);
        header.appendChild(bar);
        header.appendChild(fileInput);

        var body = document.createElement('div');
        body.className = 'lms-md-body-wrap';

        var previewBox = document.createElement('div');
        previewBox.className = 'lms-md-preview lms-md-body';
        previewBox.style.display = 'none';

        function switchTab(which) {
            if (which === 'preview') {
                tabEdit.classList.remove('active');
                tabPrev.classList.add('active');
                ta.style.display = 'none';
                previewBox.style.display = 'block';
                var raw = ta.value || '';
                if (!raw.trim()) {
                    previewBox.innerHTML = '<span class="lms-muted">(Chưa có nội dung để xem trước)</span>';
                    return;
                }
                previewBox.innerHTML = '<span class="lms-muted"><i class="fa fa-spinner fa-spin"></i> Đang dựng bản xem trước...</span>';
                requestServerPreview(raw, isCompact).then(function (html) {
                    previewBox.innerHTML = html || '<span class="lms-muted">(Trống)</span>';
                    typesetMath(previewBox);
                });
            } else {
                tabPrev.classList.remove('active');
                tabEdit.classList.add('active');
                previewBox.style.display = 'none';
                ta.style.display = '';
                ta.focus();
            }
        }

        tabEdit.addEventListener('click', function () { switchTab('edit'); });
        tabPrev.addEventListener('click', function () { switchTab('preview'); });

        // Keyboard shortcuts inside editor
        ta.addEventListener('keydown', function (ev) {
            if (ev.ctrlKey || ev.metaKey) {
                var k = (ev.key || '').toLowerCase();
                if (k === 'b') { ev.preventDefault(); runAction('bold'); }
                else if (k === 'i') { ev.preventDefault(); runAction('italic'); }
                else if (k === 'k') { ev.preventDefault(); runAction('link'); }
            }
        });

        // Wrap textarea cleanly without detaching it from its <form>
        ta.classList.add('lms-md-textarea');
        ta.parentNode.insertBefore(wrap, ta);
        wrap.appendChild(header);
        wrap.appendChild(helpBox);
        body.appendChild(ta);
        body.appendChild(previewBox);
        wrap.appendChild(body);

        var api = {
            textarea: ta,
            wrapper: wrap,
            showPreview: function () { switchTab('preview'); },
            showEditor: function () { switchTab('edit'); }
        };
        mountedMap.set(ta, api);
        return api;
    }

    function mountAll(root) {
        var scope = root || document;
        scope.querySelectorAll('textarea[data-lms-md]').forEach(function (ta) {
            mount(ta);
        });
        // Auto-typeset any Markdown + LaTeX viewers on the page if math delimiters or .lms-math nodes exist
        var mdNodes = scope.querySelectorAll('.lms-md-body, .lms-md-inline, .lms-math');
        if (mdNodes.length) {
            for (var i = 0; i < mdNodes.length; i++) {
                if (hasMathInElement(mdNodes[i])) {
                    typesetMath(scope === document ? document.body : scope);
                    break;
                }
            }
        }
    }

    global.LmsMarkdown = {
        mount: mount,
        mountAll: mountAll,
        typesetMath: typesetMath,
        preview: requestServerPreview
    };

    function boot() { mountAll(document); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
    if (document.body) {
        document.body.addEventListener('htmx:afterSwap', function (ev) {
            mountAll(ev.target || document);
        });
    }
})(window);
