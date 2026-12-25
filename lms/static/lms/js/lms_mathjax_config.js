/**
 * CSOJ LMS Unified Local MathJax 3.2.0 Configuration (Offline / LAN-Ready & Hardened)
 *
 * Supports ALL math syntaxes used across CSOJ / VNOJ / CT 2018 exams:
 *   - Inline:  $...$, \(...\), ~...~ (VNOJ standard)
 *   - Display: $$...$$, \[...\], \begin{align|cases|matrix|equation|...}...\end{...}
 *
 * Security & Cross-Platform:
 *   - Disables dynamic `require` / `autoload` extensions and limits macro expansion (DoS protection).
 *   - Skips `<code>`, `<pre>`, `<textarea>`, `.no-mathjax`, and Monaco editor containers.
 *   - Uses local bundled MathJax WOFF2 fonts (`/static/vnoj/mathjax/3.2.0/es5`) so Windows/macOS/Linux/iOS/Android render identically.
 */
(function (global) {
    'use strict';

    var mjBase = (global.LMS_MATHJAX_BASE || '/static/vnoj/mathjax/3.2.0/es5');
    global.MathJax = {
        loader: {
            load: ['[tex]/color'],
            paths: {
                mathjax: mjBase
            }
        },
        tex: {
            packages: {
                '[+]': ['color'],
                '[-]': ['require', 'autoload', 'newcommand', 'configmacros']
            },
            inlineMath: [
                ['$', '$'],
                ['\\(', '\\)'],
                ['~', '~']
            ],
            displayMath: [
                ['$$', '$$'],
                ['\\[', '\\]']
            ],
            processEscapes: true,
            processEnvironments: true,
            maxMacros: 1000,
            maxBuffer: 8192
        },
        chtml: {
            fontURL: mjBase + '/output/chtml/fonts/woff-v2',
            mtextInheritFont: true,
            displayAlign: 'center',
            displayIndent: '0'
        },
        options: {
            enableMenu: false,
            skipHtmlTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'annotation', 'annotation-xml'],
            ignoreHtmlClass: 'no-mathjax|lms-monaco-host|monaco-editor',
            processHtmlClass: 'lms-math|lms-md-body|lms-md-inline|content-description|tex-text'
        }
    };
})(window);
