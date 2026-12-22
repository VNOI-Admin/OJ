/**
 * CSOJ LMS Universal Reusable Monaco Editor IDE Engine (v1 — Local Offline / LAN-Ready)
 *
 * Plug-and-play integration in ANY view/template/form:
 *   1. Declarative HTML attribute (zero JS needed):
 *      <textarea name="source" data-lms-monaco="1" data-monaco-lang="cpp"
 *                data-monaco-height="460" data-monaco-lang-select="#lang-sel"></textarea>
 *   2. Read-only syntax-highlighted code viewer on <pre> or <textarea>:
 *      <pre data-lms-monaco="1" data-monaco-readonly="1" data-monaco-lang="python">...</pre>
 *   3. Jinja partial: {% include "lms/partials/monaco_editor.html" %}
 *   4. Django Form widget: LmsMonacoEditorWidget(language='html', height=440)
 *   5. Programmatic JS API: window.LmsMonaco.mount(el, opts) / .mountAll(root) / .get(elOrId)
 */
(function (global) {
    'use strict';

    var PREF_KEY = 'csoj_lms_monaco_prefs_v1';
    var DEFAULT_LANG_OPTIONS = [
        { id: 'cpp', label: 'C++' },
        { id: 'c', label: 'C' },
        { id: 'python', label: 'Python' },
        { id: 'pascal', label: 'Pascal' },
        { id: 'java', label: 'Java' },
        { id: 'html', label: 'HTML' },
        { id: 'css', label: 'CSS' },
        { id: 'javascript', label: 'JavaScript' },
        { id: 'typescript', label: 'TypeScript' },
        { id: 'json', label: 'JSON' },
        { id: 'sql', label: 'SQL' },
        { id: 'csharp', label: 'C#' },
        { id: 'go', label: 'Go' },
        { id: 'rust', label: 'Rust' },
        { id: 'php', label: 'PHP' },
        { id: 'shell', label: 'Bash / Shell' },
        { id: 'markdown', label: 'Markdown' },
        { id: 'xml', label: 'XML' },
        { id: 'plaintext', label: 'Văn bản thuần' }
    ];

    var EXT_BY_LANG = {
        cpp: 'cpp', c: 'c', python: 'py', pascal: 'pas', java: 'java',
        html: 'html', css: 'css', javascript: 'js', typescript: 'ts',
        json: 'json', sql: 'sql', csharp: 'cs', go: 'go', rust: 'rs',
        php: 'php', shell: 'sh', markdown: 'md', xml: 'xml', yaml: 'yml',
        plaintext: 'txt'
    };

    var monacoLoadPromise = null;
    var registry = new Map();
    var seqId = 1;

    function loadPrefs() {
        var isDark = document.body && document.body.getAttribute('data-theme') === 'dark';
        var def = {
            theme: isDark ? 'vs-dark' : 'vs',
            fontSize: 14,
            wordWrap: false,
            minimap: false
        };
        try {
            var raw = localStorage.getItem(PREF_KEY);
            if (!raw) return def;
            var obj = JSON.parse(raw);
            return {
                theme: (obj.theme === 'vs' || obj.theme === 'vs-dark' || obj.theme === 'hc-black') ? obj.theme : def.theme,
                fontSize: Math.max(11, Math.min(26, parseInt(obj.fontSize, 10) || 14)),
                wordWrap: !!obj.wordWrap,
                minimap: !!obj.minimap
            };
        } catch (e) {
            return def;
        }
    }

    function savePrefs(patch) {
        try {
            var cur = loadPrefs();
            Object.keys(patch).forEach(function (k) { cur[k] = patch[k]; });
            localStorage.setItem(PREF_KEY, JSON.stringify(cur));
        } catch (e) {}
    }

    /**
     * Normalize CSOJ language keys (CPP20, PY3, PAS...), ACE modes (c_cpp, golang...),
     * filenames (.cpp, .py, .html...), or Monaco IDs into a valid Monaco language ID.
     */
    function resolveLanguage(hint) {
        var s = String(hint || '').trim().toLowerCase();
        if (!s) return 'plaintext';

        // Extract extension if filename/path is passed
        if (s.indexOf('.') >= 0 && s.indexOf(' ') < 0) {
            var ext = s.split('.').pop();
            var extMap = {
                cpp: 'cpp', cc: 'cpp', cxx: 'cpp', hpp: 'cpp', hh: 'cpp',
                c: 'c', h: 'c',
                py: 'python', pyw: 'python',
                pas: 'pascal', pp: 'pascal', dpr: 'pascal',
                java: 'java',
                htm: 'html', html: 'html', xhtml: 'html',
                css: 'css', scss: 'scss', less: 'less',
                js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript',
                ts: 'typescript', tsx: 'typescript',
                json: 'json',
                sql: 'sql',
                cs: 'csharp',
                go: 'go',
                rs: 'rust',
                php: 'php',
                sh: 'shell', bash: 'shell', zsh: 'shell',
                md: 'markdown', markdown: 'markdown',
                xml: 'xml', svg: 'xml',
                yml: 'yaml', yaml: 'yaml',
                rb: 'ruby', kt: 'kotlin', swift: 'swift', r: 'r', lua: 'lua',
                txt: 'plaintext', text: 'plaintext', in: 'plaintext', out: 'plaintext'
            };
            if (extMap[ext]) return extMap[ext];
        }

        // Exact ACE / Monaco / CSOJ key aliases
        var direct = {
            c_cpp: 'cpp', 'c++': 'cpp', cpp: 'cpp', gpp: 'cpp', clangpp: 'cpp',
            c: 'c', gcc: 'c', clang: 'c',
            py: 'python', py2: 'python', py3: 'python', pypy: 'python', pypy3: 'python', python: 'python', python3: 'python',
            pas: 'pascal', fpc: 'pascal', pascal: 'pascal', delphi: 'pascal',
            java: 'java', java8: 'java', java11: 'java', java17: 'java', java21: 'java',
            html: 'html', htm: 'html',
            css: 'css', scss: 'scss',
            js: 'javascript', node: 'javascript', nodejs: 'javascript', v8js: 'javascript', javascript: 'javascript',
            ts: 'typescript', typescript: 'typescript',
            json: 'json',
            sql: 'sql', sqlite: 'sql', sqlite3: 'sql', mysql: 'sql', postgres: 'sql',
            csharp: 'csharp', 'c#': 'csharp', mono: 'csharp', dotnet: 'csharp',
            golang: 'go', go: 'go',
            rust: 'rust', rs: 'rust',
            php: 'php',
            sh: 'shell', bash: 'shell', shell: 'shell',
            md: 'markdown', markdown: 'markdown',
            xml: 'xml', svg: 'xml',
            yaml: 'yaml', yml: 'yaml',
            plain_text: 'plaintext', plaintext: 'plaintext', text: 'plaintext', txt: 'plaintext',
            kotlin: 'kotlin', kt: 'kotlin', ruby: 'ruby', swift: 'swift', lua: 'lua', perl: 'perl', scratch: 'plaintext'
        };
        if (direct[s]) return direct[s];

        // Prefix heuristics for CSOJ language keys (CPP17, CPP20, PYPY3, JAVA17, C11, CSHARP...)
        if (s.indexOf('cpp') === 0 || s.indexOf('c++') >= 0 || s.indexOf('g++') >= 0) return 'cpp';
        if (s.indexOf('py') === 0) return 'python';
        if (s.indexOf('pas') === 0 || s.indexOf('fpc') === 0) return 'pascal';
        if (s.indexOf('java') === 0) return 'java';
        if (s.indexOf('node') === 0 || s.indexOf('js') === 0) return 'javascript';
        if (s.indexOf('c11') === 0 || s.indexOf('c99') === 0 || s.indexOf('c17') === 0 || s === 'c') return 'c';
        if (s.indexOf('cs') === 0 || s.indexOf('c#') >= 0) return 'csharp';
        if (s.indexOf('go') === 0) return 'go';
        if (s.indexOf('rust') === 0) return 'rust';
        if (s.indexOf('php') === 0) return 'php';
        if (s.indexOf('sql') >= 0) return 'sql';
        if (s.indexOf('html') >= 0) return 'html';
        if (s.indexOf('css') >= 0) return 'css';
        if (s.indexOf('json') >= 0) return 'json';
        return 'plaintext';
    }

    function getVsBaseUrl() {
        var raw = global.LMS_MONACO_VS_URL || '/static/lms/vendor/monaco/vs';
        if (raw.charAt(raw.length - 1) === '/') raw = raw.slice(0, -1);
        if (raw.indexOf('http://') === 0 || raw.indexOf('https://') === 0) return raw;
        return location.origin + (raw.charAt(0) === '/' ? raw : '/' + raw);
    }

    /**
     * Lazy-load local Monaco AMD loader.js + vs/editor/editor.main ONLY once per page.
     */
    function ensureMonacoLoaded() {
        if (global.monaco && global.monaco.editor) {
            return Promise.resolve(global.monaco);
        }
        if (monacoLoadPromise) return monacoLoadPromise;

        var vsUrl = getVsBaseUrl();

        // Blob worker proxy works reliably even under strict static URLs & avoids cross-path worker errors
        global.MonacoEnvironment = {
            getWorkerUrl: function (workerId, label) {
                var proxy = [
                    'self.MonacoEnvironment = { baseUrl: ' + JSON.stringify(vsUrl + '/') + ' };',
                    'importScripts(' + JSON.stringify(vsUrl + '/base/worker/workerMain.js') + ');'
                ].join('\n');
                return 'data:text/javascript;charset=utf-8,' + encodeURIComponent(proxy);
            }
        };

        monacoLoadPromise = new Promise(function (resolve, reject) {
            function bootRequire() {
                var amdReq = global.require;
                if (!amdReq || typeof amdReq.config !== 'function') {
                    reject(new Error('Monaco AMD loader unavailable'));
                    return;
                }
                amdReq.config({ paths: { vs: vsUrl } });
                amdReq(['vs/editor/editor.main'], function () {
                    if (global.monaco && global.monaco.editor) resolve(global.monaco);
                    else reject(new Error('Monaco failed to initialize'));
                }, function (err) {
                    reject(err || new Error('Failed to load Monaco editor.main'));
                });
            }

            if (global.require && typeof global.require.config === 'function') {
                bootRequire();
                return;
            }
            var script = document.createElement('script');
            script.src = vsUrl + '/loader.js';
            script.async = true;
            script.onload = bootRequire;
            script.onerror = function () {
                monacoLoadPromise = null;
                reject(new Error('Could not load ' + vsUrl + '/loader.js'));
            };
            document.head.appendChild(script);
        });

        return monacoLoadPromise;
    }

    function readElementText(el) {
        if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') return el.value || '';
        var code = el.querySelector('code');
        return (code ? code.textContent : el.textContent) || '';
    }

    function getLangFromSelectEl(sel) {
        if (!sel || sel.selectedIndex < 0) return '';
        var opt = sel.options[sel.selectedIndex];
        if (!opt) return '';
        return resolveLanguage(
            opt.getAttribute('data-monaco') ||
            opt.getAttribute('data-ace') ||
            opt.value ||
            opt.textContent
        );
    }

    function downloadText(filename, content) {
        var blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        setTimeout(function () {
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
        }, 120);
    }

    /**
     * Mount a full Monaco IDE shell on a <textarea>, <pre>, or container element.
     */
    function mountElement(target, customOpts) {
        var el = (typeof target === 'string') ? document.querySelector(target) : target;
        if (!el) return Promise.resolve(null);
        if (registry.has(el)) return Promise.resolve(registry.get(el));
        if (el.dataset.lmsMonacoMounting === '1') return Promise.resolve(null);
        el.dataset.lmsMonacoMounting = '1';

        var ds = el.dataset || {};
        var opts = Object.assign({
            language: ds.monacoLang || 'plaintext',
            height: parseInt(ds.monacoHeight || '420', 10) || 420,
            readOnly: ds.monacoReadonly === '1' || ds.monacoReadonly === 'true' || el.hasAttribute('readonly') || el.tagName !== 'TEXTAREA',
            showLangPicker: ds.monacoLangPicker === '1' || ds.monacoLangPicker === 'true',
            langSelect: ds.monacoLangSelect || '',
            storageKey: ds.monacoStorageKey || '',
            filename: ds.monacoFilename || '',
            minimap: ds.monacoMinimap === '1',
            compact: ds.monacoCompact === '1'
        }, customOpts || {});

        var externalLangSel = opts.langSelect ? document.querySelector(opts.langSelect) : null;
        var initialLang = externalLangSel ? getLangFromSelectEl(externalLangSel) : resolveLanguage(opts.language);
        var initialValue = readElementText(el);
        var prefs = loadPrefs();
        if (opts.minimap) prefs.minimap = true;

        var instanceId = 'lms-monaco-' + (seqId++);

        // Build clean IDE wrapper right before the original element (original <textarea> stays in form!)
        var shell = document.createElement('div');
        shell.className = 'lms-monaco-shell' + (opts.readOnly ? ' is-readonly' : '');
        shell.id = instanceId;

        var toolbar = document.createElement('div');
        toolbar.className = 'lms-monaco-toolbar';

        var leftGroup = document.createElement('div');
        leftGroup.className = 'lms-monaco-tb-group';

        var rightGroup = document.createElement('div');
        rightGroup.className = 'lms-monaco-tb-group';

        // Language picker OR language badge
        var builtInLangSel = null;
        var langBadge = null;
        if (opts.showLangPicker && !externalLangSel && !opts.readOnly) {
            builtInLangSel = document.createElement('select');
            builtInLangSel.className = 'lms-monaco-select';
            builtInLangSel.title = 'Ngôn ngữ lập trình';
            DEFAULT_LANG_OPTIONS.forEach(function (item) {
                var o = document.createElement('option');
                o.value = item.id;
                o.textContent = item.label;
                if (item.id === initialLang) o.selected = true;
                builtInLangSel.appendChild(o);
            });
            leftGroup.appendChild(builtInLangSel);
        } else {
            langBadge = document.createElement('span');
            langBadge.className = 'lms-monaco-lang-pill';
            langBadge.innerHTML = '<i class="fa fa-code"></i> <span>' + initialLang.toUpperCase() + '</span>';
            leftGroup.appendChild(langBadge);
        }

        // Theme selector
        var themeSel = document.createElement('select');
        themeSel.className = 'lms-monaco-select';
        themeSel.title = 'Giao diện trình soạn thảo';
        [
            ['vs', 'Sáng (Default)'],
            ['vs-dark', 'Tối (VS Dark)'],
            ['hc-black', 'Tương phản cao']
        ].forEach(function (pair) {
            var o = document.createElement('option');
            o.value = pair[0];
            o.textContent = pair[1];
            if (pair[0] === prefs.theme) o.selected = true;
            themeSel.appendChild(o);
        });
        leftGroup.appendChild(themeSel);

        // Font size stepper ( -  14px  + )
        var fontBox = document.createElement('div');
        fontBox.className = 'lms-monaco-stepper';
        var btnFontDec = document.createElement('button');
        btnFontDec.type = 'button';
        btnFontDec.className = 'lms-monaco-icon-btn';
        btnFontDec.title = 'Giảm cỡ chữ';
        btnFontDec.textContent = '−';
        var fontLbl = document.createElement('span');
        fontLbl.className = 'lms-monaco-font-lbl';
        fontLbl.textContent = prefs.fontSize + 'px';
        var btnFontInc = document.createElement('button');
        btnFontInc.type = 'button';
        btnFontInc.className = 'lms-monaco-icon-btn';
        btnFontInc.title = 'Tăng cỡ chữ';
        btnFontInc.textContent = '+';
        fontBox.appendChild(btnFontDec);
        fontBox.appendChild(fontLbl);
        fontBox.appendChild(btnFontInc);
        leftGroup.appendChild(fontBox);

        // Utility icon buttons (Wrap, Minimap, Format, Copy, Download, Expand)
        function makeToolBtn(iconCls, title, text) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'lms-monaco-icon-btn';
            b.title = title;
            b.innerHTML = '<i class="fa ' + iconCls + '"></i>' + (text ? ' <span>' + text + '</span>' : '');
            return b;
        }

        var btnWrap = makeToolBtn('fa-align-left', 'Bật/Tắt tự xuống dòng (Word Wrap)');
        if (prefs.wordWrap) btnWrap.classList.add('active');
        var btnMinimap = makeToolBtn('fa-map-o', 'Bật/Tắt bản đồ code (Minimap)');
        if (prefs.minimap) btnMinimap.classList.add('active');
        var btnFormat = !opts.readOnly ? makeToolBtn('fa-indent', 'Định dạng đẹp mã nguồn (Shift+Alt+F)') : null;
        var btnCopy = makeToolBtn('fa-copy', 'Sao chép toàn bộ mã nguồn');
        var btnDownload = makeToolBtn('fa-download', 'Tải mã nguồn về máy');
        var btnExpand = makeToolBtn('fa-expand', 'Phóng to / Thu nhỏ khung IDE');

        leftGroup.appendChild(btnWrap);
        leftGroup.appendChild(btnMinimap);
        if (btnFormat) leftGroup.appendChild(btnFormat);
        leftGroup.appendChild(btnCopy);
        leftGroup.appendChild(btnDownload);
        rightGroup.appendChild(btnExpand);

        // Draft indicator (when storageKey is enabled)
        var draftBadge = null;
        if (opts.storageKey && !opts.readOnly) {
            draftBadge = document.createElement('span');
            draftBadge.className = 'lms-monaco-status';
            rightGroup.insertBefore(draftBadge, btnExpand);
        }

        toolbar.appendChild(leftGroup);
        toolbar.appendChild(rightGroup);

        var stage = document.createElement('div');
        stage.className = 'lms-monaco-stage';
        stage.style.height = opts.height + 'px';
        stage.innerHTML = '<div class="lms-monaco-loading"><i class="fa fa-spinner fa-spin"></i> Đang khởi tạo Monaco IDE...</div>';

        // Bottom resize bar (Drag handle + height presets matching user's screenshot!)
        var resizer = document.createElement('div');
        resizer.className = 'lms-monaco-resizer';
        resizer.innerHTML =
            '<span class="lms-monaco-drag-grip" title="Kéo lên/xuống để thay đổi chiều cao IDE"><i class="fa fa-bars"></i> Kéo để chỉnh chiều cao</span>' +
            '<div class="lms-monaco-height-presets">' +
                '<button type="button" data-h="360">360px</button>' +
                '<button type="button" data-h="480">480px</button>' +
                '<button type="button" data-h="640">640px</button>' +
                '<button type="button" data-h="max">Tối đa</button>' +
            '</div>';

        shell.appendChild(toolbar);
        shell.appendChild(stage);
        if (!opts.compact) shell.appendChild(resizer);

        el.parentNode.insertBefore(shell, el);

        return ensureMonacoLoaded().then(function (monaco) {
            stage.innerHTML = '';

            // Restore local draft if backing textarea was empty & draft exists
            var startVal = initialValue;
            if (opts.storageKey && !opts.readOnly && !startVal.trim()) {
                try {
                    var savedDraft = localStorage.getItem('csoj_lms_draft_' + opts.storageKey);
                    if (savedDraft && savedDraft.trim()) {
                        startVal = savedDraft;
                        if (el.tagName === 'TEXTAREA') el.value = savedDraft;
                        if (draftBadge) draftBadge.textContent = 'Đã khôi phục nháp';
                    }
                } catch (e) {}
            }

            // Hide original element cleanly once Monaco is ready
            el.style.display = 'none';

            var editor = monaco.editor.create(stage, {
                value: startVal,
                language: initialLang,
                theme: prefs.theme,
                readOnly: !!opts.readOnly,
                fontSize: prefs.fontSize,
                fontFamily: "'JetBrains Mono', 'Fira Code', 'SF Mono', Menlo, Monaco, Consolas, monospace",
                automaticLayout: true,
                scrollBeyondLastLine: false,
                smoothScrolling: true,
                tabSize: 4,
                insertSpaces: true,
                wordWrap: prefs.wordWrap ? 'on' : 'off',
                minimap: { enabled: !!prefs.minimap },
                lineNumbers: 'on',
                renderLineHighlight: opts.readOnly ? 'none' : 'line',
                bracketPairColorization: { enabled: true },
                autoClosingBrackets: 'always',
                autoClosingQuotes: 'always',
                padding: { top: 8, bottom: 8 }
            });

            var currentLang = initialLang;
            var currentFontSize = prefs.fontSize;
            var currentWrap = prefs.wordWrap;
            var currentMinimap = prefs.minimap;
            var isExpanded = false;
            var draftTimer = null;

            function syncToBacking() {
                if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                    el.value = editor.getValue();
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }

            if (!opts.readOnly) {
                editor.onDidChangeModelContent(function () {
                    if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                        el.value = editor.getValue();
                    }
                    if (opts.storageKey) {
                        clearTimeout(draftTimer);
                        draftTimer = setTimeout(function () {
                            try {
                                localStorage.setItem('csoj_lms_draft_' + opts.storageKey, editor.getValue());
                                if (draftBadge) draftBadge.textContent = 'Đã lưu nháp';
                            } catch (e) {}
                        }, 650);
                    }
                });

                var parentForm = el.closest('form');
                if (parentForm) {
                    parentForm.addEventListener('submit', function () {
                        if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                            el.value = editor.getValue();
                        }
                    });
                }
            }

            function applyLanguage(newLang) {
                currentLang = resolveLanguage(newLang);
                var model = editor.getModel();
                if (model) monaco.editor.setModelLanguage(model, currentLang);
                if (langBadge) {
                    var sp = langBadge.querySelector('span');
                    if (sp) sp.textContent = currentLang.toUpperCase();
                }
                if (builtInLangSel && builtInLangSel.value !== currentLang) {
                    builtInLangSel.value = currentLang;
                }
            }

            if (externalLangSel) {
                externalLangSel.addEventListener('change', function () {
                    applyLanguage(getLangFromSelectEl(externalLangSel));
                });
            }
            if (builtInLangSel) {
                builtInLangSel.addEventListener('change', function () {
                    applyLanguage(builtInLangSel.value);
                });
            }

            themeSel.addEventListener('change', function () {
                monaco.editor.setTheme(themeSel.value);
                savePrefs({ theme: themeSel.value });
            });

            function setFontSize(sz) {
                currentFontSize = Math.max(11, Math.min(26, sz));
                editor.updateOptions({ fontSize: currentFontSize });
                fontLbl.textContent = currentFontSize + 'px';
                savePrefs({ fontSize: currentFontSize });
            }
            btnFontDec.addEventListener('click', function () { setFontSize(currentFontSize - 1); });
            btnFontInc.addEventListener('click', function () { setFontSize(currentFontSize + 1); });

            btnWrap.addEventListener('click', function () {
                currentWrap = !currentWrap;
                editor.updateOptions({ wordWrap: currentWrap ? 'on' : 'off' });
                btnWrap.classList.toggle('active', currentWrap);
                savePrefs({ wordWrap: currentWrap });
            });

            btnMinimap.addEventListener('click', function () {
                currentMinimap = !currentMinimap;
                editor.updateOptions({ minimap: { enabled: currentMinimap } });
                btnMinimap.classList.toggle('active', currentMinimap);
                savePrefs({ minimap: currentMinimap });
            });

            if (btnFormat) {
                btnFormat.addEventListener('click', function () {
                    var act = editor.getAction('editor.action.formatDocument');
                    if (act) act.run();
                });
            }

            btnCopy.addEventListener('click', function () {
                var val = editor.getValue();
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(val);
                } else {
                    var ta = document.createElement('textarea');
                    ta.value = val;
                    document.body.appendChild(ta);
                    ta.select();
                    document.execCommand('copy');
                    document.body.removeChild(ta);
                }
                btnCopy.innerHTML = '<i class="fa fa-check" style="color:#059669;"></i>';
                setTimeout(function () { btnCopy.innerHTML = '<i class="fa fa-copy"></i>'; }, 1200);
            });

            btnDownload.addEventListener('click', function () {
                var ext = EXT_BY_LANG[currentLang] || 'txt';
                var fname = opts.filename || ('solution.' + ext);
                downloadText(fname, editor.getValue());
            });

            function setHeight(px) {
                var h = Math.max(180, Math.min(1400, parseInt(px, 10) || 420));
                stage.style.height = h + 'px';
                editor.layout();
                resizer.querySelectorAll('button[data-h]').forEach(function (b) {
                    b.classList.toggle('active', b.getAttribute('data-h') === String(h));
                });
            }

            btnExpand.addEventListener('click', function () {
                isExpanded = !isExpanded;
                shell.classList.toggle('is-fullscreen', isExpanded);
                btnExpand.innerHTML = isExpanded ? '<i class="fa fa-compress"></i>' : '<i class="fa fa-expand"></i>';
                if (isExpanded) {
                    stage.style.height = 'calc(100vh - 96px)';
                } else {
                    stage.style.height = opts.height + 'px';
                }
                setTimeout(function () { editor.layout(); }, 40);
            });

            // Height preset buttons
            resizer.querySelectorAll('button[data-h]').forEach(function (b) {
                if (b.getAttribute('data-h') === String(opts.height)) b.classList.add('active');
                b.addEventListener('click', function () {
                    var v = b.getAttribute('data-h');
                    if (v === 'max') {
                        setHeight(Math.max(540, window.innerHeight - 210));
                        b.classList.add('active');
                    } else {
                        setHeight(parseInt(v, 10));
                    }
                });
            });

            // Drag-to-resize grip
            var grip = resizer.querySelector('.lms-monaco-drag-grip');
            if (grip) {
                grip.addEventListener('mousedown', function (ev) {
                    ev.preventDefault();
                    var startY = ev.clientY;
                    var startH = stage.getBoundingClientRect().height;
                    function onMove(mEv) {
                        var nextH = Math.max(180, Math.min(1200, Math.round(startH + (mEv.clientY - startY))));
                        stage.style.height = nextH + 'px';
                        editor.layout();
                    }
                    function onUp() {
                        document.removeEventListener('mousemove', onMove);
                        document.removeEventListener('mouseup', onUp);
                    }
                    document.addEventListener('mousemove', onMove);
                    document.addEventListener('mouseup', onUp);
                });
            }

            // Auto-relayout when revealed inside <details> or hidden tabs
            var parentDetails = shell.closest('details');
            if (parentDetails) {
                parentDetails.addEventListener('toggle', function () {
                    if (parentDetails.open) setTimeout(function () { editor.layout(); }, 30);
                });
            }

            var controller = {
                id: instanceId,
                element: el,
                shell: shell,
                editor: editor,
                getValue: function () { return editor.getValue(); },
                setValue: function (v) { editor.setValue(String(v == null ? '' : v)); syncToBacking(); },
                setLanguage: applyLanguage,
                setTheme: function (t) { themeSel.value = t; monaco.editor.setTheme(t); },
                setHeight: setHeight,
                layout: function () { editor.layout(); },
                clearDraft: function () {
                    if (opts.storageKey) {
                        try { localStorage.removeItem('csoj_lms_draft_' + opts.storageKey); } catch (e) {}
                    }
                },
                dispose: function () {
                    editor.dispose();
                    if (shell.parentNode) shell.parentNode.removeChild(shell);
                    el.style.display = '';
                    delete el.dataset.lmsMonacoMounting;
                    registry.delete(el);
                }
            };

            registry.set(el, controller);
            if (el.id) registry.set(el.id, controller);
            return controller;
        }).catch(function () {
            // Graceful fallback: remove empty shell and keep native <textarea> / <pre> fully functional!
            if (shell.parentNode) shell.parentNode.removeChild(shell);
            el.style.display = '';
            delete el.dataset.lmsMonacoMounting;
            return null;
        });
    }

    function mountAll(root) {
        var scope = root || document;
        var nodes = scope.querySelectorAll('[data-lms-monaco="1"]');
        if (!nodes.length) return;
        nodes.forEach(function (node) {
            mountElement(node);
        });
    }

    function layoutAll() {
        registry.forEach(function (ctrl, key) {
            if (typeof key !== 'string' && ctrl && ctrl.editor) {
                try { ctrl.editor.layout(); } catch (e) {}
            }
        });
    }

    global.LmsMonaco = {
        mount: mountElement,
        mountAll: mountAll,
        layoutAll: layoutAll,
        get: function (elOrId) {
            if (typeof elOrId === 'string') {
                return registry.get(elOrId) || registry.get(document.getElementById(elOrId)) || null;
            }
            return registry.get(elOrId) || null;
        },
        resolveLanguage: resolveLanguage,
        ensureLoaded: ensureMonacoLoaded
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
