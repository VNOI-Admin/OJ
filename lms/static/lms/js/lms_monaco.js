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
    var completionsRegistered = false;
    var registry = new Map();
    var seqId = 1;

    /**
     * Register rich offline IntelliSense / Autocomplete providers for all OJ & LMS languages.
     * (HTML, CSS, JS, TS, JSON already have Monaco's built-in workers; this adds full completion
     * for C++, C, Python, Java, Pascal, SQL, plus CP snippets for JS.)
     */
    function registerLanguageCompletions(monaco) {
        if (completionsRegistered || !monaco || !monaco.languages) return;
        completionsRegistered = true;

        var K = monaco.languages.CompletionItemKind;
        var SNIP = monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet;

        function makeItems(specs, range) {
            return specs.map(function (it) {
                return {
                    label: it[0],
                    kind: it[1],
                    insertText: it[2],
                    detail: it[3] || '',
                    insertTextRules: it[4] ? SNIP : undefined,
                    range: range
                };
            });
        }

        function registerSpec(langId, triggerChars, specs) {
            try {
                monaco.languages.registerCompletionItemProvider(langId, {
                    triggerCharacters: triggerChars,
                    provideCompletionItems: function (model, position) {
                        var word = model.getWordUntilPosition(position);
                        var linePrefix = model.getLineContent(position.lineNumber).slice(0, position.column - 1);
                        var startCol = word.startColumn;
                        // Allow #include replacement when user typed '#' before 'inc'
                        if (startCol > 1 && linePrefix.charAt(startCol - 2) === '#') {
                            startCol = startCol - 1;
                        }
                        var range = {
                            startLineNumber: position.lineNumber,
                            endLineNumber: position.lineNumber,
                            startColumn: startCol,
                            endColumn: word.endColumn
                        };
                        return { suggestions: makeItems(specs, range) };
                    }
                });
            } catch (e) {}
        }

        // 1. C++ (STL + Competitive Programming + I/O + Keywords)
        registerSpec('cpp', ['.', ':', '#', '<'], [
            ['#include <bits/stdc++.h>', K.Module, '#include <bits/stdc++.h>\n', 'Toàn bộ thư viện chuẩn C++ (GCC)', false],
            ['#include <iostream>', K.Module, '#include <iostream>\n', 'Nhập xuất cin/cout', false],
            ['#include <vector>', K.Module, '#include <vector>\n', 'Mảng động std::vector', false],
            ['#include <algorithm>', K.Module, '#include <algorithm>\n', 'sort, lower_bound, min, max...', false],
            ['#include <string>', K.Module, '#include <string>\n', 'Chuỗi std::string', false],
            ['#include <cmath>', K.Module, '#include <cmath>\n', 'Hàm toán học sqrt, pow, abs...', false],
            ['#include <iomanip>', K.Module, '#include <iomanip>\n', 'Định dạng số setprecision, fixed', false],
            ['#include <map>', K.Module, '#include <map>\n', 'Cây ánh xạ có thứ tự std::map', false],
            ['#include <unordered_map>', K.Module, '#include <unordered_map>\n', 'Bảng băm O(1) std::unordered_map', false],
            ['#include <set>', K.Module, '#include <set>\n', 'Tập hợp có thứ tự std::set', false],
            ['#include <queue>', K.Module, '#include <queue>\n', 'Hàng đợi queue & priority_queue', false],
            ['#include <stack>', K.Module, '#include <stack>\n', 'Ngăn xếp std::stack', false],
            ['#include <cstdio>', K.Module, '#include <cstdio>\n', 'freopen, scanf, printf', false],
            ['using namespace std;', K.Keyword, 'using namespace std;\n', 'Dùng không gian tên chuẩn std', false],
            ['main', K.Snippet, 'int main() {\n    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n    ${1}\n    return 0;\n}', 'Khung hàm main() Fast I/O', true],
            ['fastio', K.Snippet, 'ios::sync_with_stdio(false);\ncin.tie(nullptr);', 'Tăng tốc cin/cout', true],
            ['fileio', K.Snippet, 'freopen("${1:BAI}.INP", "r", stdin);\nfreopen("${1:BAI}.OUT", "w", stdout);', 'Đọc/ghi File IO (.INP/.OUT)', true],
            ['fori', K.Snippet, 'for (int ${1:i} = 0; ${1:i} < ${2:n}; ++${1:i}) {\n    ${3}\n}', 'Vòng lặp for 0..n-1', true],
            ['for1', K.Snippet, 'for (int ${1:i} = 1; ${1:i} <= ${2:n}; ++${1:i}) {\n    ${3}\n}', 'Vòng lặp for 1..n', true],
            ['forr', K.Snippet, 'for (int ${1:i} = ${2:n} - 1; ${1:i} >= 0; --${1:i}) {\n    ${3}\n}', 'Vòng lặp ngược n-1..0', true],
            ['fora', K.Snippet, 'for (auto &${1:x} : ${2:a}) {\n    ${3}\n}', 'Range-based for loop', true],
            ['while', K.Snippet, 'while (${1:cond}) {\n    ${2}\n}', 'Vòng lặp while', true],
            ['if', K.Snippet, 'if (${1:cond}) {\n    ${2}\n}', 'Câu lệnh rẽ nhánh if', true],
            ['ifelse', K.Snippet, 'if (${1:cond}) {\n    ${2}\n} else {\n    ${3}\n}', 'Câu lệnh if ... else', true],
            ['struct', K.Snippet, 'struct ${1:Node} {\n    ${2:int x;}\n};', 'Khai báo struct', true],
            ['vector', K.Class, 'vector<${1:int}> ${2:a}(${3:n});', 'Mảng động STL vector', true],
            ['pair', K.Class, 'pair<${1:int}, ${2:int}>', 'Cặp giá trị std::pair', true],
            ['map', K.Class, 'map<${1:int}, ${2:int}> ${3:mp};', 'Ánh xạ std::map', true],
            ['unordered_map', K.Class, 'unordered_map<${1:int}, ${2:int}> ${3:mp};', 'Bảng băm unordered_map', true],
            ['set', K.Class, 'set<${1:int}> ${2:s};', 'Tập hợp std::set', true],
            ['multiset', K.Class, 'multiset<${1:int}> ${2:ms};', 'Tập đa phần tử std::multiset', true],
            ['queue', K.Class, 'queue<${1:int}> ${2:q};', 'Hàng đợi FIFO', true],
            ['priority_queue', K.Class, 'priority_queue<${1:int}> ${2:pq};', 'Hàng đợi ưu tiên (max-heap)', true],
            ['stack', K.Class, 'stack<${1:int}> ${2:st};', 'Ngăn xếp LIFO', true],
            ['deque', K.Class, 'deque<${1:int}> ${2:dq};', 'Hàng đợi hai đầu', true],
            ['string', K.Class, 'string ${1:s};', 'Chuỗi ký tự std::string', true],
            ['cin', K.Function, 'cin >> ${1:n};', 'Đọc dữ liệu chuẩn', true],
            ['cout', K.Function, 'cout << ${1:ans} << "\\n";', 'In dữ liệu chuẩn', true],
            ['getline', K.Function, 'getline(cin, ${1:s});', 'Đọc cả dòng có dấu cách', true],
            ['setprecision', K.Function, 'fixed << setprecision(${1:2})', 'Làm tròn chữ số thập phân', true],
            ['sort', K.Function, 'sort(${1:a}.begin(), ${1:a}.end());', 'Sắp xếp tăng dần O(n log n)', true],
            ['reverse', K.Function, 'reverse(${1:a}.begin(), ${1:a}.end());', 'Đảo ngược dãy', true],
            ['lower_bound', K.Function, 'lower_bound(${1:a}.begin(), ${1:a}.end(), ${2:x})', 'Tìm vị trí đầu tiên >= x', true],
            ['upper_bound', K.Function, 'upper_bound(${1:a}.begin(), ${1:a}.end(), ${2:x})', 'Tìm vị trí đầu tiên > x', true],
            ['binary_search', K.Function, 'binary_search(${1:a}.begin(), ${1:a}.end(), ${2:x})', 'Tìm kiếm nhị phân (bool)', true],
            ['min', K.Function, 'min(${1:a}, ${2:b})', 'Giá trị nhỏ hơn', true],
            ['max', K.Function, 'max(${1:a}, ${2:b})', 'Giá trị lớn hơn', true],
            ['swap', K.Function, 'swap(${1:a}, ${2:b});', 'Hoán đổi 2 biến', true],
            ['gcd', K.Function, 'gcd(${1:a}, ${2:b})', 'Ước chung lớn nhất (C++17)', true],
            ['__gcd', K.Function, '__gcd(${1:a}, ${2:b})', 'Ước chung lớn nhất (GCC)', true],
            ['abs', K.Function, 'abs(${1:x})', 'Giá trị tuyệt đối', true],
            ['sqrt', K.Function, 'sqrt(${1:x})', 'Căn bậc hai', true],
            ['pow', K.Function, 'pow(${1:a}, ${2:b})', 'Lũy thừa a^b', true],
            ['push_back', K.Method, 'push_back(${1:x})', 'Thêm phần tử vào cuối', true],
            ['emplace_back', K.Method, 'emplace_back(${1:x})', 'Tạo và thêm vào cuối', true],
            ['pop_back', K.Method, 'pop_back()', 'Xóa phần tử cuối', false],
            ['push', K.Method, 'push(${1:x})', 'Đẩy phần tử vào stack/queue', true],
            ['pop', K.Method, 'pop()', 'Lấy phần tử ra khỏi stack/queue', false],
            ['front', K.Method, 'front()', 'Phần tử đầu tiên', false],
            ['back', K.Method, 'back()', 'Phần tử cuối cùng', false],
            ['top', K.Method, 'top()', 'Phần tử đỉnh stack/pq', false],
            ['size', K.Method, 'size()', 'Số phần tử', false],
            ['length', K.Method, 'length()', 'Độ dài chuỗi', false],
            ['empty', K.Method, 'empty()', 'Kiểm tra rỗng', false],
            ['clear', K.Method, 'clear()', 'Xóa sạch phần tử', false],
            ['begin', K.Method, 'begin()', 'Iterator đầu', false],
            ['end', K.Method, 'end()', 'Iterator cuối', false],
            ['insert', K.Method, 'insert(${1:x})', 'Chèn phần tử', true],
            ['erase', K.Method, 'erase(${1:it})', 'Xóa phần tử', true],
            ['find', K.Method, 'find(${1:x})', 'Tìm phần tử', true],
            ['count', K.Method, 'count(${1:x})', 'Đếm số lần xuất hiện', true],
            ['substr', K.Method, 'substr(${1:pos}, ${2:len})', 'Cắt chuỗi con', true],
            ['memset', K.Function, 'memset(${1:a}, ${2:0}, sizeof(${1:a}));', 'Khởi tạo mảng byte', true],
            ['long long', K.Keyword, 'long long ', 'Số nguyên 64-bit', false],
            ['unsigned long long', K.Keyword, 'unsigned long long ', 'Số nguyên 64-bit không dấu', false],
            ['double', K.Keyword, 'double ', 'Số thực dấu phẩy động 64-bit', false],
            ['bool', K.Keyword, 'bool ', 'Kiểu logic true/false', false],
            ['const', K.Keyword, 'const ', 'Hằng số', false],
            ['auto', K.Keyword, 'auto ', 'Tự suy luận kiểu dữ liệu', false],
            ['return', K.Keyword, 'return ${1:0};', 'Trả về giá trị', true],
            ['break', K.Keyword, 'break;', 'Thoát vòng lặp', false],
            ['continue', K.Keyword, 'continue;', 'Chuyển sang lượt lặp tiếp', false],
            ['INT_MAX', K.Constant, 'INT_MAX', '2147483647', false],
            ['INT_MIN', K.Constant, 'INT_MIN', '-2147483648', false],
            ['LLONG_MAX', K.Constant, 'LLONG_MAX', '9223372036854775807LL', false]
        ]);

        // 2. C (C11 standard library & snippets)
        registerSpec('c', ['#', '<', '.'], [
            ['#include <stdio.h>', K.Module, '#include <stdio.h>\n', 'Nhập xuất chuẩn printf/scanf', false],
            ['#include <stdlib.h>', K.Module, '#include <stdlib.h>\n', 'malloc, qsort, abs...', false],
            ['#include <string.h>', K.Module, '#include <string.h>\n', 'strlen, strcmp, memset...', false],
            ['#include <math.h>', K.Module, '#include <math.h>\n', 'sqrt, pow, fabs...', false],
            ['#include <stdbool.h>', K.Module, '#include <stdbool.h>\n', 'Kiểu bool true/false', false],
            ['#include <limits.h>', K.Module, '#include <limits.h>\n', 'INT_MAX, LLONG_MAX', false],
            ['main', K.Snippet, 'int main(void) {\n    ${1}\n    return 0;\n}', 'Khung hàm main() C', true],
            ['fileio', K.Snippet, 'freopen("${1:BAI}.INP", "r", stdin);\nfreopen("${1:BAI}.OUT", "w", stdout);', 'Đọc/ghi File IO', true],
            ['fori', K.Snippet, 'for (int ${1:i} = 0; ${1:i} < ${2:n}; ++${1:i}) {\n    ${3}\n}', 'Vòng lặp for 0..n-1', true],
            ['printf', K.Function, 'printf("${1:%d\\n}", ${2:x});', 'In định dạng', true],
            ['scanf', K.Function, 'scanf("${1:%d}", &${2:x});', 'Đọc định dạng', true],
            ['fgets', K.Function, 'fgets(${1:buf}, sizeof(${1:buf}), stdin);', 'Đọc một dòng an toàn', true],
            ['freopen', K.Function, 'freopen("${1:input.txt}", "${2:r}", ${3:stdin});', 'Chuyển hướng luồng file', true],
            ['malloc', K.Function, 'malloc(${1:n} * sizeof(${2:int}))', 'Cấp phát bộ nhớ động', true],
            ['free', K.Function, 'free(${1:ptr});', 'Giải phóng bộ nhớ', true],
            ['memset', K.Function, 'memset(${1:a}, ${2:0}, sizeof(${1:a}));', 'Đặt giá trị bộ nhớ', true],
            ['strlen', K.Function, 'strlen(${1:s})', 'Độ dài chuỗi C', true],
            ['strcmp', K.Function, 'strcmp(${1:a}, ${2:b})', 'So sánh 2 chuỗi', true],
            ['strcpy', K.Function, 'strcpy(${1:dst}, ${2:src})', 'Sao chép chuỗi', true],
            ['qsort', K.Function, 'qsort(${1:a}, ${2:n}, sizeof(${1:a}[0]), ${3:cmp});', 'Sắp xếp mảng', true],
            ['struct', K.Snippet, 'typedef struct {\n    ${1:int x;}\n} ${2:Node};', 'Khai báo typedef struct', true]
        ]);

        // 3. Python 3 (Keywords, Builtins, Stdlib CP & Methods)
        registerSpec('python', ['.'], [
            ['main', K.Snippet, 'import sys\n\ndef solve():\n    data = sys.stdin.read().split()\n    if not data:\n        return\n    ${1}\n\nif __name__ == "__main__":\n    solve()\n', 'Khung giải bài Python Fast I/O', true],
            ['fastio', K.Snippet, 'import sys\ninput = sys.stdin.readline', 'Tăng tốc đọc từng dòng', true],
            ['fileio', K.Snippet, 'with open("${1:BAI}.INP", "r", encoding="utf-8") as fin:\n    ${2:data = fin.read().split()}\nwith open("${1:BAI}.OUT", "w", encoding="utf-8") as fout:\n    fout.write(str(${3:ans}) + "\\n")', 'Đọc/ghi File IO (.INP/.OUT)', true],
            ['def', K.Snippet, 'def ${1:func}(${2:args}):\n    ${3:pass}', 'Định nghĩa hàm', true],
            ['class', K.Snippet, 'class ${1:Name}:\n    def __init__(self${2:}):\n        ${3:pass}', 'Định nghĩa lớp', true],
            ['fori', K.Snippet, 'for ${1:i} in range(${2:n}):\n    ${3}', 'Vòng lặp for i in range(n)', true],
            ['forin', K.Snippet, 'for ${1:x} in ${2:items}:\n    ${3}', 'Duyệt từng phần tử', true],
            ['if', K.Snippet, 'if ${1:cond}:\n    ${2}', 'Câu lệnh if', true],
            ['ifelse', K.Snippet, 'if ${1:cond}:\n    ${2}\nelse:\n    ${3}', 'Câu lệnh if ... else', true],
            ['while', K.Snippet, 'while ${1:cond}:\n    ${2}', 'Vòng lặp while', true],
            ['tryexcept', K.Snippet, 'try:\n    ${1}\nexcept ${2:Exception} as e:\n    ${3:pass}', 'Bắt ngoại lệ try/except', true],
            ['print', K.Function, 'print(${1:x})', 'In ra màn hình', true],
            ['input', K.Function, 'input()', 'Đọc 1 dòng từ bàn phím', false],
            ['int', K.Function, 'int(${1:x})', 'Chuyển sang số nguyên', true],
            ['float', K.Function, 'float(${1:x})', 'Chuyển sang số thực', true],
            ['str', K.Function, 'str(${1:x})', 'Chuyển sang chuỗi', true],
            ['list', K.Function, 'list(${1:it})', 'Tạo danh sách', true],
            ['dict', K.Function, 'dict()', 'Tạo từ điển', false],
            ['set', K.Function, 'set(${1:it})', 'Tạo tập hợp', true],
            ['tuple', K.Function, 'tuple(${1:it})', 'Tạo bộ giá trị bất biến', true],
            ['len', K.Function, 'len(${1:a})', 'Độ dài / số phần tử', true],
            ['range', K.Function, 'range(${1:n})', 'Dãy số nguyên', true],
            ['enumerate', K.Function, 'enumerate(${1:a})', 'Duyệt kèm chỉ số (i, val)', true],
            ['zip', K.Function, 'zip(${1:a}, ${2:b})', 'Ghép song song các dãy', true],
            ['map', K.Function, 'map(${1:int}, ${2:input().split()})', 'Ánh xạ hàm lên từng phần tử', true],
            ['filter', K.Function, 'filter(${1:fn}, ${2:it})', 'Lọc phần tử thỏa điều kiện', true],
            ['sorted', K.Function, 'sorted(${1:a})', 'Trả về bản sao đã sắp xếp', true],
            ['reversed', K.Function, 'reversed(${1:a})', 'Duyệt ngược', true],
            ['sum', K.Function, 'sum(${1:a})', 'Tính tổng', true],
            ['min', K.Function, 'min(${1:a}, ${2:b})', 'Giá trị nhỏ nhất', true],
            ['max', K.Function, 'max(${1:a}, ${2:b})', 'Giá trị lớn nhất', true],
            ['abs', K.Function, 'abs(${1:x})', 'Giá trị tuyệt đối', true],
            ['pow', K.Function, 'pow(${1:a}, ${2:b}, ${3:mod})', 'Lũy thừa (có hỗ trợ modulo)', true],
            ['round', K.Function, 'round(${1:x}, ${2:2})', 'Làm tròn số', true],
            ['any', K.Function, 'any(${1:it})', 'True nếu có ít nhất 1 phần tử đúng', true],
            ['all', K.Function, 'all(${1:it})', 'True nếu mọi phần tử đều đúng', true],
            ['open', K.Function, 'open("${1:file.txt}", "${2:r}", encoding="utf-8")', 'Mở tệp tin', true],
            ['sys.stdin.read()', K.Method, 'sys.stdin.read().split()', 'Đọc toàn bộ token đầu vào', false],
            ['sys.stdin.readline()', K.Method, 'sys.stdin.readline()', 'Đọc nhanh 1 dòng', false],
            ['sys.setrecursionlimit', K.Function, 'sys.setrecursionlimit(10**6)', 'Tăng giới hạn đệ quy', false],
            ['math.gcd', K.Function, 'math.gcd(${1:a}, ${2:b})', 'Ước chung lớn nhất', true],
            ['math.lcm', K.Function, 'math.lcm(${1:a}, ${2:b})', 'Bội chung nhỏ nhất', true],
            ['math.isqrt', K.Function, 'math.isqrt(${1:n})', 'Căn bậc hai nguyên chính xác', true],
            ['math.sqrt', K.Function, 'math.sqrt(${1:x})', 'Căn bậc hai thực', true],
            ['collections.deque', K.Class, 'from collections import deque', 'Hàng đợi 2 đầu O(1)', false],
            ['collections.Counter', K.Class, 'from collections import Counter', 'Đếm tần suất phần tử', false],
            ['collections.defaultdict', K.Class, 'from collections import defaultdict', 'Từ điển có giá trị mặc định', false],
            ['heapq.heappush', K.Function, 'heapq.heappush(${1:h}, ${2:x})', 'Thêm phần tử vào min-heap', true],
            ['heapq.heappop', K.Function, 'heapq.heappop(${1:h})', 'Lấy phần tử nhỏ nhất từ heap', true],
            ['bisect.bisect_left', K.Function, 'bisect.bisect_left(${1:a}, ${2:x})', 'Tìm kiếm nhị phân lower_bound', true],
            ['bisect.bisect_right', K.Function, 'bisect.bisect_right(${1:a}, ${2:x})', 'Tìm kiếm nhị phân upper_bound', true],
            ['append', K.Method, 'append(${1:x})', 'Thêm vào cuối list', true],
            ['extend', K.Method, 'extend(${1:items})', 'Nối thêm nhiều phần tử', true],
            ['pop', K.Method, 'pop()', 'Lấy và xóa phần tử cuối', false],
            ['sort', K.Method, 'sort()', 'Sắp xếp list tại chỗ', false],
            ['split', K.Method, 'split()', 'Tách chuỗi thành danh sách', false],
            ['join', K.Method, 'join(${1:items})', 'Nối danh sách thành chuỗi', true],
            ['strip', K.Method, 'strip()', 'Xóa khoảng trắng 2 đầu', false],
            ['replace', K.Method, 'replace(${1:old}, ${2:new})', 'Thay thế chuỗi con', true],
            ['return', K.Keyword, 'return ', 'Trả về giá trị', false],
            ['import', K.Keyword, 'import ', 'Nạp module', false],
            ['from', K.Keyword, 'from ${1:module} import ${2:name}', 'Nạp thành phần từ module', true],
            ['lambda', K.Keyword, 'lambda ${1:x}: ${2:x}', 'Hàm ẩn danh', true],
            ['True', K.Constant, 'True', 'Giá trị đúng', false],
            ['False', K.Constant, 'False', 'Giá trị sai', false],
            ['None', K.Constant, 'None', 'Giá trị rỗng', false]
        ]);

        // 4. Java
        registerSpec('java', ['.'], [
            ['main', K.Snippet, 'import java.util.*;\n\npublic class Main {\n    public static void main(String[] args) {\n        Scanner sc = new Scanner(System.in);\n        ${1}\n    }\n}', 'Khung class Main + Scanner', true],
            ['fastio', K.Snippet, 'BufferedReader br = new BufferedReader(new InputStreamReader(System.in));\nStringTokenizer st = new StringTokenizer(br.readLine());', 'Đọc nhanh BufferedReader', true],
            ['fori', K.Snippet, 'for (int ${1:i} = 0; ${1:i} < ${2:n}; ${1:i}++) {\n    ${3}\n}', 'Vòng lặp for', true],
            ['sout', K.Snippet, 'System.out.println(${1:ans});', 'In ra màn hình + xuống dòng', true],
            ['System.out.println', K.Method, 'System.out.println(${1:x});', 'In dòng', true],
            ['ArrayList', K.Class, 'ArrayList<${1:Integer}> ${2:list} = new ArrayList<>();', 'Danh sách động', true],
            ['HashMap', K.Class, 'HashMap<${1:Integer}, ${2:Integer}> ${3:map} = new HashMap<>();', 'Bảng băm', true],
            ['HashSet', K.Class, 'HashSet<${1:Integer}> ${2:set} = new HashSet<>();', 'Tập hợp', true],
            ['PriorityQueue', K.Class, 'PriorityQueue<${1:Integer}> ${2:pq} = new PriorityQueue<>();', 'Hàng đợi ưu tiên', true],
            ['Arrays.sort', K.Function, 'Arrays.sort(${1:a});', 'Sắp xếp mảng', true],
            ['Collections.sort', K.Function, 'Collections.sort(${1:list});', 'Sắp xếp danh sách', true],
            ['StringBuilder', K.Class, 'StringBuilder ${1:sb} = new StringBuilder();', 'Xây chuỗi tốc độ cao', true],
            ['Integer.parseInt', K.Function, 'Integer.parseInt(${1:s})', 'Chuyển String sang int', true],
            ['Long.parseLong', K.Function, 'Long.parseLong(${1:s})', 'Chuyển String sang long', true]
        ]);

        // 5. Pascal (Free Pascal)
        registerSpec('pascal', ['.'], [
            ['program', K.Snippet, 'program ${1:Main};\nvar\n    ${2:n: longint;}\nbegin\n    ${3}\nend.', 'Khung chương trình Pascal', true],
            ['fileio', K.Snippet, 'assign(input, \'${1:BAI}.INP\'); reset(input);\nassign(output, \'${1:BAI}.OUT\'); rewrite(output);', 'Đọc/ghi File IO Pascal', true],
            ['fori', K.Snippet, 'for ${1:i} := 1 to ${2:n} do\nbegin\n    ${3}\nend;', 'Vòng lặp for tiến', true],
            ['fordown', K.Snippet, 'for ${1:i} := ${2:n} downto 1 do\nbegin\n    ${3}\nend;', 'Vòng lặp for lùi', true],
            ['while', K.Snippet, 'while ${1:cond} do\nbegin\n    ${2}\nend;', 'Vòng lặp while', true],
            ['if', K.Snippet, 'if ${1:cond} then\nbegin\n    ${2}\nend;', 'Câu lệnh if ... then', true],
            ['readln', K.Function, 'readln(${1:n});', 'Đọc dữ liệu và xuống dòng', true],
            ['writeln', K.Function, 'writeln(${1:ans});', 'In dữ liệu và xuống dòng', true],
            ['procedure', K.Snippet, 'procedure ${1:Solve};\nbegin\n    ${2}\nend;', 'Thủ tục', true],
            ['function', K.Snippet, 'function ${1:Calc}(${2:x: longint}): longint;\nbegin\n    ${1:Calc} := ${3:0};\nend;', 'Hàm trả về giá trị', true],
            ['longint', K.Keyword, 'longint', 'Số nguyên 32-bit', false],
            ['int64', K.Keyword, 'int64', 'Số nguyên 64-bit', false],
            ['extended', K.Keyword, 'extended', 'Số thực độ chính xác cao', false],
            ['string', K.Keyword, 'string', 'Chuỗi ký tự', false],
            ['boolean', K.Keyword, 'boolean', 'Kiểu logic', false],
            ['array', K.Keyword, 'array[1..${1:100000}] of ${2:longint}', 'Mảng tĩnh', true]
        ]);

        // 6. JavaScript / Node.js CP snippets (supplements Monaco's built-in TS/JS IntelliSense)
        registerSpec('javascript', [], [
            ['fastio', K.Snippet, 'const fs = require("fs");\nconst tokens = fs.readFileSync(0, "utf8").trim().split(/\\s+/);\n', 'Đọc toàn bộ stdin (Node.js)', true],
            ['fileio', K.Snippet, 'const fs = require("fs");\nconst raw = fs.readFileSync("${1:BAI}.INP", "utf8");\nfs.writeFileSync("${1:BAI}.OUT", String(${2:ans}) + "\\n");', 'Đọc/ghi File IO (Node.js)', true],
            ['fori', K.Snippet, 'for (let ${1:i} = 0; ${1:i} < ${2:n}; ${1:i}++) {\n    ${3}\n}', 'Vòng lặp for', true],
            ['clg', K.Snippet, 'console.log(${1:ans});', 'In ra stdout', true]
        ]);

        // 7. SQL
        registerSpec('sql', [], [
            ['SELECT', K.Snippet, 'SELECT ${1:*}\nFROM ${2:table_name}\nWHERE ${3:condition};', 'Truy vấn dữ liệu', true],
            ['INSERT INTO', K.Snippet, 'INSERT INTO ${1:table_name} (${2:cols}) VALUES (${3:vals});', 'Chèn bản ghi', true],
            ['UPDATE', K.Snippet, 'UPDATE ${1:table_name} SET ${2:col = val} WHERE ${3:condition};', 'Cập nhật bản ghi', true],
            ['DELETE FROM', K.Snippet, 'DELETE FROM ${1:table_name} WHERE ${2:condition};', 'Xóa bản ghi', true],
            ['CREATE TABLE', K.Snippet, 'CREATE TABLE ${1:table_name} (\n    id INT PRIMARY KEY,\n    ${2:name VARCHAR(100)}\n);', 'Tạo bảng mới', true],
            ['INNER JOIN', K.Keyword, 'INNER JOIN ${1:t2} ON ${2:t1.id = t2.id}', 'Nối bảng trong', true],
            ['LEFT JOIN', K.Keyword, 'LEFT JOIN ${1:t2} ON ${2:t1.id = t2.id}', 'Nối bảng trái', true],
            ['GROUP BY', K.Keyword, 'GROUP BY ', 'Nhóm kết quả', false],
            ['ORDER BY', K.Keyword, 'ORDER BY ${1:col} ${2:ASC}', 'Sắp xếp kết quả', true]
        ]);
    }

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
                    if (global.monaco && global.monaco.editor) {
                        registerLanguageCompletions(global.monaco);
                        resolve(global.monaco);
                    } else {
                        reject(new Error('Monaco failed to initialize'));
                    }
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
            opt.getAttribute('data-name') ||
            opt.textContent ||
            opt.value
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
            embedLangSelect: ds.monacoEmbedLangSelect === '1',
            storageKey: ds.monacoStorageKey || '',
            filename: ds.monacoFilename || '',
            presets: ds.monacoPresets || '360,480,640,max',
            starter: ds.monacoStarter === '1',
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

        // Language picker OR embedded external <select> OR language badge
        var builtInLangSel = null;
        var langBadge = null;
        if (externalLangSel && opts.embedLangSelect && !opts.readOnly) {
            // If lms_select.js already wrapped this <select> in .lms-select-wrap, hide/remove the duplicate wrapper!
            var oldSearchWrap = externalLangSel.closest('.lms-select-wrap');
            externalLangSel.setAttribute('data-lms-no-search', '1');
            externalLangSel.classList.add('lms-monaco-select');
            externalLangSel.style.display = '';
            leftGroup.appendChild(externalLangSel);
            if (oldSearchWrap && oldSearchWrap.parentNode) {
                oldSearchWrap.parentNode.removeChild(oldSearchWrap);
            }
        } else if (opts.showLangPicker && !externalLangSel && !opts.readOnly) {
            builtInLangSel = document.createElement('select');
            builtInLangSel.setAttribute('data-lms-no-search', '1');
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
        themeSel.setAttribute('data-lms-no-search', '1');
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

        var btnWrap = makeToolBtn('fa-quote-right', 'Bật/Tắt tự xuống dòng (Word Wrap)');
        if (prefs.wordWrap) btnWrap.classList.add('active');
        var btnMinimap = makeToolBtn('fa-columns', 'Bật/Tắt bản đồ code (Minimap)');
        if (prefs.minimap) btnMinimap.classList.add('active');
        var btnFormat = !opts.readOnly ? makeToolBtn('fa-indent', 'Định dạng đẹp mã nguồn (Shift+Alt+F)') : null;
        var btnStarter = (opts.starter && !opts.readOnly) ? makeToolBtn('fa-file-code-o', 'Chèn khung code mẫu (Boilerplate)', 'Mẫu code') : null;
        var btnCopy = makeToolBtn('fa-copy', 'Sao chép toàn bộ mã nguồn');
        var btnDownload = makeToolBtn('fa-download', 'Tải mã nguồn về máy');
        var btnExpand = makeToolBtn('fa-expand', 'Phóng to / Thu nhỏ khung IDE');

        leftGroup.appendChild(btnWrap);
        leftGroup.appendChild(btnMinimap);
        if (btnFormat) leftGroup.appendChild(btnFormat);
        leftGroup.appendChild(btnCopy);
        leftGroup.appendChild(btnDownload);
        if (btnStarter) leftGroup.appendChild(btnStarter);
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

        // Bottom centered pill resize bar (matches screenshot: ≡ Kéo để chỉnh chiều cao | 480px | 580px | 720px | Tối đa)
        var presetTokens = String(opts.presets || '480,580,720,max').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
        var presetBtnsHtml = presetTokens.map(function (tok) {
            if (tok === 'max') return '<button type="button" data-h="max">Tối đa</button>';
            return '<button type="button" data-h="' + tok + '">' + tok + 'px</button>';
        }).join('');
        var resizer = document.createElement('div');
        resizer.className = 'lms-monaco-resizer';
        resizer.innerHTML =
            '<div class="lms-monaco-resizer-pill">' +
                '<span class="lms-monaco-drag-grip" title="Kéo lên/xuống để thay đổi chiều cao IDE"><i class="fa fa-bars"></i> Kéo để chỉnh chiều cao</span>' +
                '<div class="lms-monaco-height-presets">' + presetBtnsHtml + '</div>' +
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
                autoIndent: 'full',
                quickSuggestions: opts.readOnly ? false : { other: true, comments: false, strings: true },
                quickSuggestionsDelay: 80,
                suggestOnTriggerCharacters: !opts.readOnly,
                acceptSuggestionOnEnter: 'on',
                tabCompletion: 'on',
                snippetSuggestions: 'top',
                wordBasedSuggestions: 'currentDocument',
                parameterHints: { enabled: !opts.readOnly },
                suggest: {
                    showKeywords: true,
                    showSnippets: true,
                    showFunctions: true,
                    showClasses: true,
                    showModules: true,
                    showMethods: true,
                    showWords: true
                },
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

            if (btnStarter) {
                var STARTER_MAP = {
                    cpp: '#include <bits/stdc++.h>\nusing namespace std;\n\nint main() {\n    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n\n    return 0;\n}\n',
                    c: '#include <stdio.h>\n\nint main(void) {\n    \n    return 0;\n}\n',
                    python: 'import sys\n\ndef solve():\n    data = sys.stdin.read().split()\n    if not data:\n        return\n\nif __name__ == "__main__":\n    solve()\n',
                    javascript: 'const fs = require("fs");\nconst input = fs.readFileSync(0, "utf8").trim().split(/\\s+/);\n\n',
                    pascal: 'program Main;\nbegin\n    \nend.\n',
                    java: 'import java.util.*;\n\npublic class Main {\n    public static void main(String[] args) {\n        Scanner sc = new Scanner(System.in);\n    }\n}\n'
                };
                btnStarter.addEventListener('click', function () {
                    var tpl = STARTER_MAP[currentLang] || STARTER_MAP.cpp;
                    if (editor.getValue().trim() && !confirm('Thay thế nội dung hiện tại bằng khung code mẫu cho ' + currentLang.toUpperCase() + '?')) return;
                    editor.setValue(tpl);
                    syncToBacking();
                    editor.focus();
                });
            }

            // F9 shortcut inside Monaco fires custom 'lms-monaco:run' event so any IDE Runner executes active test!
            if (!opts.readOnly && monaco.KeyCode) {
                editor.addCommand(monaco.KeyCode.F9, function () {
                    el.dispatchEvent(new CustomEvent('lms-monaco:run', { bubbles: true }));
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
                getLanguage: function () { return currentLang; },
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
            el.dispatchEvent(new CustomEvent('lms-monaco:ready', { bubbles: true, detail: { controller: controller } }));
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

    // =========================================================================
    // UNIVERSAL RUNNABLE IDE CONTROLLER (Sample Tabs + Standard/File IO + F9 Run)
    // =========================================================================
    function initIdeRunner(root) {
        if (!root || root.dataset.ideBound === '1') return;
        root.dataset.ideBound = '1';

        var runUrl = root.getAttribute('data-run-url') || '/lms/api/ide/run/';
        var taId = root.getAttribute('data-textarea-id');
        var ta = taId ? document.getElementById(taId) : root.querySelector('textarea[data-lms-monaco="1"]');
        var langSelSelector = root.getAttribute('data-lang-select') || '';
        var defaultLang = root.getAttribute('data-default-lang') || 'cpp';
        var submitFormSel = root.getAttribute('data-submit-form') || '';
        var timeLimit = parseFloat(root.getAttribute('data-time-limit') || '2') || 2;
        var memLimit = parseInt(root.getAttribute('data-memory-limit') || '256', 10) || 256;

        var tabsEl = root.querySelector('.js-ide-tabs');
        var addBtn = root.querySelector('.js-ide-add-test');
        var runOneBtn = root.querySelector('.js-ide-run-one');
        var runAllBtn = root.querySelector('.js-ide-run-all');
        var submitBtn = root.querySelector('.js-ide-submit');
        var ioBtns = root.querySelectorAll('.js-ide-io-btn');
        var ioFilesBox = root.querySelector('.js-ide-io-files');
        var inFileEl = root.querySelector('.js-ide-in-file');
        var outFileEl = root.querySelector('.js-ide-out-file');
        var inTa = root.querySelector('.js-ide-input');
        var expWrap = root.querySelector('.js-ide-expected-wrap');
        var expTa = root.querySelector('.js-ide-expected');
        var toggleExpBtn = root.querySelector('.js-ide-toggle-expected');
        var copyInBtn = root.querySelector('.js-ide-copy-in');
        var statusPill = root.querySelector('.js-ide-status');
        var outBox = root.querySelector('.js-ide-output');
        var errBox = root.querySelector('.js-ide-stderr');

        var samplesScript = root.querySelector('.js-ide-samples');
        var cases = [];
        try {
            var parsed = JSON.parse((samplesScript && samplesScript.textContent) || '[]');
            if (Array.isArray(parsed)) cases = parsed;
        } catch (e) { cases = []; }
        if (!cases.length) {
            cases = [{ name: 'Sample 1', input: '', expected: '', is_sample: true }];
        }
        cases.forEach(function (c, i) {
            if (!c.name) c.name = 'Sample ' + (i + 1);
            c.input = c.input || '';
            c.expected = c.expected || '';
            c.result = null;
        });

        var activeIdx = 0;
        var ioMode = (root.getAttribute('data-io-mode') === 'file') ? 'file' : 'stdio';
        var showExpected = cases.some(function (c) { return !!(c.expected && c.expected.trim()); });
        var isRunning = false;

        function getCsrf() {
            var c = document.querySelector('input[name="csrfmiddlewaretoken"]');
            if (c && c.value) return c.value;
            var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
            return m ? decodeURIComponent(m[1]) : '';
        }

        function getSourceAndLang() {
            var ctrl = ta && global.LmsMonaco ? global.LmsMonaco.get(ta) : null;
            var src = ctrl ? ctrl.getValue() : (ta ? ta.value : '');
            var lang = defaultLang;
            if (ctrl && typeof ctrl.getLanguage === 'function') {
                lang = ctrl.getLanguage();
            } else if (langSelSelector) {
                var extSel = document.querySelector(langSelSelector);
                if (extSel && extSel.selectedIndex >= 0) {
                    var opt = extSel.options[extSel.selectedIndex];
                    lang = (opt && (opt.getAttribute('data-monaco') || opt.getAttribute('data-ace') || opt.value)) || defaultLang;
                }
            }
            return { source: src, language: lang };
        }

        function setIoMode(mode) {
            ioMode = (mode === 'file') ? 'file' : 'stdio';
            ioBtns.forEach(function (b) {
                b.classList.toggle('active', b.getAttribute('data-io') === ioMode);
            });
            if (ioFilesBox) ioFilesBox.style.display = (ioMode === 'file') ? 'inline-flex' : 'none';
        }

        function renderTabs() {
            if (!tabsEl) return;
            tabsEl.innerHTML = '';
            cases.forEach(function (c, idx) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'lms-ide-tab' + (idx === activeIdx ? ' active' : '');
                var dot = '';
                if (c.result) {
                    if (c.result.status === 'AC' || c.result.status === 'OK') dot = ' <span style="color:#16a34a;">✓</span>';
                    else dot = ' <span style="color:#dc2626;">✗</span>';
                }
                btn.innerHTML = '<span>' + c.name.replace(/</g, '&lt;') + dot + '</span>';
                if (!c.is_sample && cases.length > 1) {
                    var del = document.createElement('span');
                    del.className = 'lms-ide-tab-del';
                    del.title = 'Xóa test này';
                    del.textContent = '×';
                    del.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        cases.splice(idx, 1);
                        if (activeIdx >= cases.length) activeIdx = cases.length - 1;
                        renderTabs();
                        renderActiveCase();
                    });
                    btn.appendChild(del);
                }
                btn.addEventListener('click', function () {
                    saveActiveInputs();
                    activeIdx = idx;
                    renderTabs();
                    renderActiveCase();
                });
                tabsEl.appendChild(btn);
            });
        }

        function saveActiveInputs() {
            var cur = cases[activeIdx];
            if (!cur) return;
            if (inTa) cur.input = inTa.value;
            if (expTa) cur.expected = expTa.value;
        }

        function setStatusPill(text, cls) {
            if (!statusPill) return;
            statusPill.textContent = text;
            statusPill.className = 'lms-ide-status-pill js-ide-status' + (cls ? (' ' + cls) : '');
        }

        function renderActiveCase() {
            var cur = cases[activeIdx];
            if (!cur) return;
            if (inTa) inTa.value = cur.input || '';
            if (expTa) expTa.value = cur.expected || '';
            if (expWrap) expWrap.style.display = showExpected ? 'block' : 'none';

            var r = cur.result;
            if (!r) {
                setStatusPill('Chưa chạy', '');
                if (outBox) outBox.textContent = '(Chưa có output)';
                if (errBox) { errBox.style.display = 'none'; errBox.textContent = ''; }
                return;
            }
            var cls = (r.status === 'AC' || r.status === 'OK') ? 'ok' : (r.status === 'WA' ? 'warn' : 'err');
            setStatusPill(r.label || r.status, cls);

            var outText = r.output || '';
            if (r.file_note) outText = '[' + r.file_note + ']\n' + outText;
            if (!outText && r.status !== 'CE') outText = '(Output rỗng)';
            if (outBox) outBox.textContent = outText;

            var errParts = [];
            if (r.compile_error) errParts.push('Lỗi biên dịch:\n' + r.compile_error);
            if (r.stderr) errParts.push('Stderr:\n' + r.stderr);
            if (r.status === 'WA' && r.expected) errParts.push('Đáp án mẫu (Expected):\n' + r.expected);
            if (errBox) {
                if (errParts.length) {
                    errBox.textContent = errParts.join('\n\n');
                    errBox.style.display = 'block';
                } else {
                    errBox.style.display = 'none';
                    errBox.textContent = '';
                }
            }
        }

        function finishRunUi() {
            isRunning = false;
            if (runOneBtn) runOneBtn.disabled = false;
            if (runAllBtn) runAllBtn.disabled = false;
        }

        function applyRunResult(d, indices) {
            if (!d || !d.ok) {
                var pillText = d && d.busy ? 'Hệ thống đang bận' : (d && d.disabled ? 'Đang tạm khóa' : 'Không thể chạy');
                var pillCls = d && d.busy ? 'warn' : 'err';
                setStatusPill(pillText, pillCls);
                if (outBox) outBox.textContent = (d && d.error) || 'Lỗi chạy thử mã nguồn.';
                return;
            }
            if (d.compiled === false) {
                indices.forEach(function (idx) {
                    cases[idx].result = {
                        status: 'CE',
                        label: 'Lỗi biên dịch (CE)',
                        output: '',
                        compile_error: d.compile_error || 'Lỗi biên dịch.'
                    };
                });
            } else {
                (d.results || []).forEach(function (res, j) {
                    var targetIdx = indices[j];
                    if (cases[targetIdx]) cases[targetIdx].result = res;
                });
            }
            renderTabs();
            renderActiveCase();
        }

        function pollAsyncResult(pollUrl, indices, startedAt) {
            if (Date.now() - startedAt > 45000) {
                finishRunUi();
                setStatusPill('Quá thời gian chờ', 'err');
                if (outBox) outBox.textContent = 'Hệ thống chạy thử mất quá nhiều thời gian phản hồi. Vui lòng thử lại sau.';
                return;
            }
            fetch(pollUrl, { headers: { 'Accept': 'application/json' } })
                .then(function (r) { return r.json().then(function (data) { return { status: r.status, data: data }; }); })
                .then(function (resp) {
                    var p = resp.data || {};
                    if (!p.ok && p.done) {
                        finishRunUi();
                        applyRunResult(p, indices);
                        return;
                    }
                    if (p.done) {
                        finishRunUi();
                        applyRunResult(p.result || p, indices);
                        return;
                    }
                    setTimeout(function () { pollAsyncResult(pollUrl, indices, startedAt); }, 350);
                })
                .catch(function () {
                    finishRunUi();
                    setStatusPill('Lỗi kết nối', 'err');
                    if (outBox) outBox.textContent = 'Mất kết nối khi lấy kết quả chạy thử.';
                });
        }

        function executeCases(indices) {
            if (isRunning) return;
            if (root.getAttribute('data-runner-allowed') === '0') {
                setStatusPill('Đang tạm khóa', 'warn');
                if (outBox) outBox.textContent = root.getAttribute('data-runner-reason') || 'Chức năng Chạy thử (F9) đang tạm khóa.';
                return;
            }
            saveActiveInputs();
            var info = getSourceAndLang();
            if (!info.source.trim()) {
                setStatusPill('Chưa có mã nguồn', 'err');
                if (outBox) outBox.textContent = 'Vui lòng nhập mã nguồn trước khi chạy thử.';
                return;
            }
            isRunning = true;
            if (runOneBtn) runOneBtn.disabled = true;
            if (runAllBtn) runAllBtn.disabled = true;
            setStatusPill('Đang biên dịch & chạy...', 'running');
            if (outBox) outBox.textContent = 'Đang chạy trên máy chủ...';
            if (errBox) errBox.style.display = 'none';

            var payloadCases = indices.map(function (i) {
                return { name: cases[i].name, input: cases[i].input, expected: cases[i].expected };
            });

            fetch(runUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
                body: JSON.stringify({
                    source: info.source,
                    language: info.language,
                    io_mode: ioMode,
                    input_file: inFileEl ? inFileEl.value : '',
                    output_file: outFileEl ? outFileEl.value : '',
                    time_limit: timeLimit,
                    memory_limit: memLimit,
                    cases: payloadCases
                })
            }).then(function (r) {
                return r.json().then(function (data) { return { status: r.status, data: data }; });
            }).then(function (resp) {
                var d = resp.data || {};
                if (d.ok && d.queued && d.poll_url) {
                    setStatusPill('Đang xếp hàng Celery...', 'running');
                    if (outBox) outBox.textContent = 'Đang xử lý trên hàng đợi Celery worker...';
                    pollAsyncResult(d.poll_url, indices, Date.now());
                    return;
                }
                finishRunUi();
                applyRunResult(d, indices);
            }).catch(function () {
                finishRunUi();
                setStatusPill('Lỗi kết nối', 'err');
                if (outBox) outBox.textContent = 'Không thể kết nối tới máy chủ chạy thử.';
            });
        }

        ioBtns.forEach(function (b) {
            b.addEventListener('click', function () { setIoMode(b.getAttribute('data-io')); });
        });
        if (inTa) inTa.addEventListener('input', saveActiveInputs);
        if (expTa) expTa.addEventListener('input', saveActiveInputs);

        if (addBtn) {
            addBtn.addEventListener('click', function () {
                saveActiveInputs();
                var customNum = cases.length + 1;
                cases.push({ name: 'Test ' + customNum, input: '', expected: '', is_sample: false, result: null });
                activeIdx = cases.length - 1;
                renderTabs();
                renderActiveCase();
                if (inTa) inTa.focus();
            });
        }
        if (toggleExpBtn) {
            toggleExpBtn.addEventListener('click', function () {
                showExpected = !showExpected;
                if (expWrap) expWrap.style.display = showExpected ? 'block' : 'none';
            });
        }
        if (copyInBtn && inTa) {
            copyInBtn.addEventListener('click', function () {
                if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(inTa.value);
                copyInBtn.textContent = 'Đã sao chép!';
                setTimeout(function () { copyInBtn.textContent = 'Sao chép'; }, 1200);
            });
        }
        if (runOneBtn) {
            runOneBtn.addEventListener('click', function () { executeCases([activeIdx]); });
        }
        if (runAllBtn) {
            runAllBtn.addEventListener('click', function () {
                var all = cases.map(function (_, i) { return i; });
                executeCases(all);
            });
        }
        if (submitBtn && submitFormSel) {
            submitBtn.addEventListener('click', function () {
                var f = document.querySelector(submitFormSel);
                if (!f) return;
                var ctrl = ta && global.LmsMonaco ? global.LmsMonaco.get(ta) : null;
                if (ctrl && ta) ta.value = ctrl.getValue();
                if (typeof f.requestSubmit === 'function') f.requestSubmit();
                else f.submit();
            });
        }

        // Listen for F9 fired inside Monaco Editor or anywhere inside the IDE runner
        root.addEventListener('lms-monaco:run', function () { executeCases([activeIdx]); });
        root.addEventListener('keydown', function (ev) {
            if (ev.key === 'F9') {
                ev.preventDefault();
                executeCases([activeIdx]);
            }
        });

        setIoMode(ioMode);
        renderTabs();
        renderActiveCase();
    }

    function mountIdeRunners(root) {
        var scope = root || document;
        scope.querySelectorAll('[data-lms-ide-runner="1"]').forEach(initIdeRunner);
    }

    global.LmsIdeRunner = {
        init: initIdeRunner,
        mountAll: mountIdeRunners
    };

    // =========================================================================
    // UNIVERSAL MONACO WEB STUDIO (HTML + External CSS + JS + Live & Fullscreen Preview)
    // =========================================================================
    var webStudioRegistry = new Map();

    var DEFAULT_WEB_HTML =
        '<!DOCTYPE html>\n' +
        '<html lang="vi">\n' +
        '<head>\n' +
        '    <meta charset="UTF-8">\n' +
        '    <meta name="viewport" content="width=device-width, initial-scale=1.0">\n' +
        '    <title>Trang web của tôi</title>\n' +
        '    <link rel="stylesheet" href="style.css">\n' +
        '</head>\n' +
        '<body>\n' +
        '    <header class="hero">\n' +
        '        <h1>Xin chào Web Studio!</h1>\n' +
        '        <p>Chỉnh sửa <code>index.html</code> và tệp CSS ngoài <code>style.css</code> để xem kết quả ngay lập tức.</p>\n' +
        '    </header>\n' +
        '    <main class="container">\n' +
        '        <section class="card">\n' +
        '            <h2>Giới thiệu</h2>\n' +
        '            <p>Thử bấm nút <strong>Toàn màn hình</strong> ở khung Xem trước để kiểm tra giao diện ở kích thước thật của trình duyệt.</p>\n' +
        '            <button class="btn" onclick="alert(\'Chạy tốt!\')">Thử tương tác</button>\n' +
        '        </section>\n' +
        '    </main>\n' +
        '</body>\n' +
        '</html>\n';

    var DEFAULT_WEB_CSS =
        '* {\n' +
        '    box-sizing: border-box;\n' +
        '}\n\n' +
        'body {\n' +
        '    margin: 0;\n' +
        '    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;\n' +
        '    background: #f8fafc;\n' +
        '    color: #1e293b;\n' +
        '    line-height: 1.6;\n' +
        '}\n\n' +
        '.hero {\n' +
        '    background: linear-gradient(135deg, #2563eb, #0ea5e9);\n' +
        '    color: #ffffff;\n' +
        '    padding: 36px 20px;\n' +
        '    text-align: center;\n' +
        '}\n\n' +
        '.container {\n' +
        '    max-width: 860px;\n' +
        '    margin: 24px auto;\n' +
        '    padding: 0 16px;\n' +
        '}\n\n' +
        '.card {\n' +
        '    background: #ffffff;\n' +
        '    border: 1px solid #e2e8f0;\n' +
        '    border-radius: 12px;\n' +
        '    padding: 20px;\n' +
        '    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);\n' +
        '}\n\n' +
        '.btn {\n' +
        '    padding: 10px 18px;\n' +
        '    border: none;\n' +
        '    border-radius: 8px;\n' +
        '    background: #2563eb;\n' +
        '    color: #ffffff;\n' +
        '    font-weight: 600;\n' +
        '    cursor: pointer;\n' +
        '}\n\n' +
        '.btn:hover {\n' +
        '    background: #1d4ed8;\n' +
        '}\n';

    var BLANK_WEB_HTML = '';
    var BLANK_WEB_CSS = '';

    function normalizeRelFilename(href) {
        var s = String(href || '').trim().split('?')[0].split('#')[0];
        if (!s || /^https?:\/\//i.test(s) || /^\/\//.test(s) || /^data:/i.test(s)) return '';
        s = s.replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\//, '');
        var parts = s.split('/');
        return parts[parts.length - 1].toLowerCase();
    }

    function rewritePreviewAssetUrls(html, assetMap) {
        if (!assetMap || typeof assetMap !== 'object') return html;
        var byPath = {};
        var byBase = {};
        Object.keys(assetMap).forEach(function (k) {
            var norm = String(k || '').replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\//, '').toLowerCase();
            if (!norm) return;
            byPath[norm] = assetMap[k];
            var base = norm.split('/').pop();
            if (byBase[base] === undefined) byBase[base] = assetMap[k];
            else byBase[base] = null; // ambiguous
        });
        if (!Object.keys(byPath).length) return html;

        function resolveRef(rawRef) {
            var clean = String(rawRef || '').trim();
            if (!clean || /^(https?:|\/\/|data:|blob:|mailto:|javascript:|#)/i.test(clean)) return null;
            var stripped = clean.split('?')[0].split('#')[0].replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\//, '').toLowerCase();
            if (byPath[stripped]) return byPath[stripped];
            var base = stripped.split('/').pop();
            if (byBase[base]) return byBase[base];
            return null;
        }

        // 1. HTML src / poster / data-src attributes
        html = html.replace(/(\b(?:src|poster|data-src)\s*=\s*)(["'])([^"']+)\2/gi, function (m, pfx, q, ref) {
            var mapped = resolveRef(ref);
            return mapped ? (pfx + q + mapped + q) : m;
        });
        // 2. CSS url(...)
        html = html.replace(/url\(\s*(["']?)([^)"']+)\1\s*\)/gi, function (m, q, ref) {
            var mapped = resolveRef(ref);
            return mapped ? ('url(' + q + mapped + q + ')') : m;
        });
        // 3. Quoted image/audio literals inside inline JS
        html = html.replace(/(["'`])([^"'`\r\n<>]+?\.(?:png|jpe?g|gif|webp|mp3|wav|ogg|m4a|aac))\1/gi, function (m, q, ref) {
            var mapped = resolveRef(ref);
            return mapped ? (q + mapped + q) : m;
        });
        return html;
    }

    /**
     * Resolve multi-file HTML + external CSS/JS tabs into a single runnable HTML document for srcdoc iframe.
     * - Replaces matching <link rel="stylesheet" href="style.css"> in-place (preserves exact CSS cascade order!)
     * - Replaces matching <script src="script.js"></script> in-place
     * - Reports unlinked non-empty CSS files (pedagogical hint) and external CDN stylesheets
     */
    function buildWebPreviewHtml(filesMap, opts) {
        opts = opts || {};
        var autoInjectUnlinked = opts.autoInjectUnlinked !== false;
        var html = String((filesMap && filesMap['index.html']) || '');
        if (!html.trim()) {
            html = '<!DOCTYPE html><html lang="vi"><head><meta charset="UTF-8"></head><body><p style="color:#64748b;font-family:sans-serif;padding:16px;">Chưa có nội dung HTML...</p></body></html>';
        }

        var cssLookup = {};
        var jsLookup = {};
        Object.keys(filesMap || {}).forEach(function (fname) {
            if (fname === 'index.html') return;
            var low = fname.toLowerCase();
            if (low.slice(-4) === '.css') cssLookup[low] = { name: fname, content: String(filesMap[fname] || '') };
            else if (low.slice(-3) === '.js') jsLookup[low] = { name: fname, content: String(filesMap[fname] || '') };
        });

        var linkedCss = {};
        var linkedJs = {};
        var externalCdnLinks = [];

        // 1. Replace <link ... rel="stylesheet" ... href="..."> matching virtual CSS files in-place
        html = html.replace(/<link\b[^>]*>/gi, function (tag) {
            if (!/\brel\s*=\s*["']?stylesheet["']?/i.test(tag)) return tag;
            var m = tag.match(/\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i);
            if (!m) return tag;
            var rawHref = (m[1] || m[2] || m[3] || '').trim();
            if (/^https?:\/\//i.test(rawHref) || /^\/\//.test(rawHref)) {
                externalCdnLinks.push(rawHref);
                return tag;
            }
            var base = normalizeRelFilename(rawHref);
            if (base && cssLookup[base]) {
                linkedCss[base] = true;
                return '<style data-lms-virtual-css="' + cssLookup[base].name.replace(/"/g, '') + '">\n' + cssLookup[base].content + '\n</style>';
            }
            return tag;
        });

        // 2. Replace <script ... src="..."></script> matching virtual JS files in-place
        html = html.replace(/<script\b([^>]*)>\s*<\/script>/gi, function (tag, attrs) {
            var m = attrs.match(/\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i);
            if (!m) return tag;
            var rawSrc = (m[1] || m[2] || m[3] || '').trim();
            var base = normalizeRelFilename(rawSrc);
            if (base && jsLookup[base]) {
                linkedJs[base] = true;
                return '<script data-lms-virtual-js="' + jsLookup[base].name.replace(/"/g, '') + '">\n' + jsLookup[base].content + '\n<\/script>';
            }
            return tag;
        });

        // 3. Detect non-empty CSS files that student forgot to <link> in index.html
        var unlinkedCss = [];
        var extraStyles = [];
        Object.keys(cssLookup).forEach(function (low) {
            var entry = cssLookup[low];
            if (!linkedCss[low] && entry.content.trim()) {
                unlinkedCss.push(entry.name);
                if (autoInjectUnlinked) {
                    extraStyles.push('<style data-lms-auto-css="' + entry.name.replace(/"/g, '') + '">\n' + entry.content + '\n</style>');
                }
            }
        });

        if (extraStyles.length) {
            var styleBlock = extraStyles.join('\n');
            if (/<\/head>/i.test(html)) html = html.replace(/<\/head>/i, styleBlock + '\n</head>');
            else html = styleBlock + '\n' + html;
        }

        // Also inject unlinked non-empty JS if autoInjectUnlinked is enabled
        var extraScripts = [];
        Object.keys(jsLookup).forEach(function (low) {
            var entry = jsLookup[low];
            if (!linkedJs[low] && entry.content.trim() && autoInjectUnlinked) {
                extraScripts.push('<script data-lms-auto-js="' + entry.name.replace(/"/g, '') + '">\n' + entry.content + '\n<\/script>');
            }
        });
        if (extraScripts.length) {
            var jsBlock = extraScripts.join('\n');
            if (/<\/body>/i.test(html)) html = html.replace(/<\/body>/i, jsBlock + '\n</body>');
            else html = html + '\n' + jsBlock;
        }

        if (opts.assetMap) {
            html = rewritePreviewAssetUrls(html, opts.assetMap);
        }

        return {
            html: html,
            unlinkedCss: unlinkedCss,
            externalCdnLinks: externalCdnLinks
        };
    }

    function openElementFullscreen(el) {
        if (!el) return;
        if (document.fullscreenElement === el) {
            if (document.exitFullscreen) document.exitFullscreen().catch(function () {});
            return;
        }
        if (el.classList.contains('is-ws-fs-fallback')) {
            el.classList.remove('is-ws-fs-fallback');
            document.body.classList.remove('lms-lockdown-scroll');
            return;
        }
        if (el.requestFullscreen) {
            el.requestFullscreen().catch(function () {
                el.classList.add('is-ws-fs-fallback');
                document.body.classList.add('lms-lockdown-scroll');
            });
        } else if (el.webkitRequestFullscreen) {
            try { el.webkitRequestFullscreen(); } catch (e) {
                el.classList.add('is-ws-fs-fallback');
                document.body.classList.add('lms-lockdown-scroll');
            }
        } else {
            el.classList.add('is-ws-fs-fallback');
            document.body.classList.add('lms-lockdown-scroll');
        }
    }

    function exitElementFullscreen(el) {
        if (document.fullscreenElement && document.exitFullscreen) {
            document.exitFullscreen().catch(function () {});
        } else if (document.webkitFullscreenElement && document.webkitExitFullscreen) {
            try { document.webkitExitFullscreen(); } catch (e) {}
        }
        if (el) el.classList.remove('is-ws-fs-fallback');
        document.body.classList.remove('lms-lockdown-scroll');
    }

    function mountWebStudio(target, customOpts) {
        var root = (typeof target === 'string') ? document.querySelector(target) : target;
        if (!root) return Promise.resolve(null);
        if (webStudioRegistry.has(root)) return Promise.resolve(webStudioRegistry.get(root));
        if (root.dataset.wsMounting === '1') return Promise.resolve(null);
        root.dataset.wsMounting = '1';

        var ds = root.dataset || {};
        var opts = Object.assign({
            height: parseInt(ds.wsHeight || '520', 10) || 520,
            storageKey: ds.wsStorageKey || '',
            htmlTarget: ds.wsHtmlTarget || '',
            jsonTarget: ds.wsJsonTarget || '',
            singleFile: ds.wsSingleFile === '1',
            allowJs: ds.wsAllowJs !== '0',
            hideTemplates: ds.wsHideTemplates === '1',
            openAssetsByDefault: ds.wsOpenAssets === '1',
            initialFiles: null,
            assetConfig: null
        }, customOpts || {});

        var htmlTargetEl = opts.htmlTarget ? document.querySelector(opts.htmlTarget) : null;
        var jsonTargetEl = opts.jsonTarget ? document.querySelector(opts.jsonTarget) : null;
        var initHtmlNode = root.querySelector('.js-ws-init-html');
        var initCssNode = root.querySelector('.js-ws-init-css');

        var files = {};
        var initialHtml = (htmlTargetEl && htmlTargetEl.value) || (initHtmlNode && initHtmlNode.textContent) || '';
        var initialCss = (initCssNode && initCssNode.textContent) || '';

        var hasTeacherStarter = !!(opts.initialFiles && typeof opts.initialFiles === 'object' && Object.keys(opts.initialFiles).length);
        var starterSig = '';
        if (hasTeacherStarter) {
            try {
                var rawSig = JSON.stringify(opts.initialFiles);
                var h = 0;
                for (var si = 0; si < rawSig.length; si++) h = ((h << 5) - h + rawSig.charCodeAt(si)) | 0;
                starterSig = '_s' + Math.abs(h).toString(36);
            } catch (e) {}
        }

        // Restore student draft for this exact starter version first; otherwise load teacher starter or blank
        var storagePrefix = (opts.hideTemplates ? 'csoj_lms_ws2_' : 'csoj_lms_ws_');
        var fullStorageKey = opts.storageKey ? (storagePrefix + opts.storageKey + starterSig) : '';
        if (fullStorageKey && !initialHtml.trim() && !initialCss.trim()) {
            try {
                var savedRaw = localStorage.getItem(fullStorageKey);
                if (savedRaw) {
                    var parsedSaved = JSON.parse(savedRaw);
                    if (parsedSaved && typeof parsedSaved === 'object') {
                        var savedHtml = String(parsedSaved['index.html'] || '');
                        if (!(opts.hideTemplates && savedHtml.indexOf('Xin chào Web Studio!') !== -1)) {
                            files = parsedSaved;
                        }
                    }
                }
            } catch (e) {}
        }
        if (!Object.keys(files).length && hasTeacherStarter) {
            Object.keys(opts.initialFiles).forEach(function (k) {
                files[k] = String(opts.initialFiles[k] || '');
            });
        }
        var fallbackHtml = opts.hideTemplates ? BLANK_WEB_HTML : DEFAULT_WEB_HTML;
        var fallbackCss = opts.hideTemplates ? BLANK_WEB_CSS : DEFAULT_WEB_CSS;
        if (!Object.keys(files).length) {
            if (opts.singleFile) {
                files['index.html'] = initialHtml || fallbackHtml;
            } else {
                files['index.html'] = initialHtml || fallbackHtml;
                files['style.css'] = initialHtml ? initialCss : (initialCss || fallbackCss);
                if (opts.allowJs) files['script.js'] = '';
            }
        }
        if (files['index.html'] === undefined) files['index.html'] = '';
        if (!opts.singleFile && files['style.css'] === undefined) files['style.css'] = '';
        if (!opts.singleFile && opts.allowJs && files['script.js'] === undefined) files['script.js'] = '';

        var activeFile = 'index.html';
        var layoutMode = 'split'; // 'split' | 'code' | 'preview'
        var viewportMode = 'desktop'; // 'desktop' | 'tablet' | 'mobile'
        var autoRefresh = true;
        var autoInjectUnlinked = true;
        var lastBuiltHtml = '';

        var assetState = {
            enabled: !!(opts.assetConfig && typeof opts.assetConfig === 'object'),
            shared: (opts.assetConfig && Array.isArray(opts.assetConfig.sharedAssets)) ? opts.assetConfig.sharedAssets.slice() : [],
            student: (opts.assetConfig && Array.isArray(opts.assetConfig.studentAssets)) ? opts.assetConfig.studentAssets.slice() : [],
            allowUpload: !!(opts.assetConfig && opts.assetConfig.allowStudentUpload),
            allowUploadConfigured: !!(opts.assetConfig && (opts.assetConfig.allowStudentUpload || opts.assetConfig.allowStudentUploadConfigured)),
            isPreviewMode: !!(opts.assetConfig && opts.assetConfig.isPreviewMode),
            allowAudio: !!(opts.assetConfig && opts.assetConfig.allowAudio),
            maxFileMb: (opts.assetConfig && opts.assetConfig.maxFileMb) || 2,
            maxTotalMb: (opts.assetConfig && opts.assetConfig.maxTotalMb) || 10,
            uploadUrl: (opts.assetConfig && opts.assetConfig.uploadUrl) || '',
            deleteUrlTemplate: (opts.assetConfig && opts.assetConfig.deleteUrlTemplate) || '',
            csrfToken: (opts.assetConfig && opts.assetConfig.csrfToken) || ''
        };

        function buildCurrentAssetMap() {
            var map = {};
            assetState.shared.forEach(function (a) { if (a && a.virtual_path && a.url) map[a.virtual_path] = a.url; });
            assetState.student.forEach(function (a) { if (a && a.virtual_path && a.url) map[a.virtual_path] = a.url; });
            return map;
        }

        // Build Web Studio DOM
        var starterBtnHtml = opts.hideTemplates
            ? (hasTeacherStarter
                ? '<button type="button" class="lms-ws-btn js-ws-reset-starter" title="Khôi phục lại code khung khởi tạo ban đầu của giáo viên"><i class="fa fa-undo"></i> Code khung GV</button>'
                : '')
            : '<button type="button" class="lms-ws-btn js-ws-starter" title="Chèn bộ khung HTML5 + style.css mẫu"><i class="fa fa-file-code-o"></i> Mẫu HTML+CSS</button>';
        var drawerStartOpen = !!(assetState.enabled && opts.openAssetsByDefault);
        var assetsBtnHtml = assetState.enabled
            ? '<button type="button" class="lms-ws-btn ' + (drawerStartOpen ? 'lms-ws-btn-primary ' : '') + 'js-ws-assets-toggle" title="Quản lý & tải lên ảnh / âm thanh để chèn vào web"><i class="fa fa-picture-o"></i> Tài nguyên &amp; Tải ảnh (<span class="js-ws-asset-cnt">0</span>)</button>'
            : '';
        var assetsDrawerHtml = assetState.enabled
            ? '<div class="js-ws-assets-drawer" style="display:' + (drawerStartOpen ? 'block' : 'none') + '; padding:10px 12px; border-bottom:1px solid #cbd5e1; background:#f8fafc;"></div>'
            : '';

        root.innerHTML =
            '<div class="lms-ws-topbar">' +
                '<div class="lms-ws-files js-ws-files"></div>' +
                '<div class="lms-ws-controls">' +
                    '<div class="lms-ws-seg" title="Chế độ bố cục">' +
                        '<button type="button" class="js-ws-layout active" data-layout="split"><i class="fa fa-columns"></i> Chia đôi</button>' +
                        '<button type="button" class="js-ws-layout" data-layout="code"><i class="fa fa-code"></i> Code</button>' +
                        '<button type="button" class="js-ws-layout" data-layout="preview"><i class="fa fa-eye"></i> Xem trước</button>' +
                    '</div>' +
                    assetsBtnHtml +
                    starterBtnHtml +
                    '<button type="button" class="lms-ws-btn js-ws-download" title="Tải tệp HTML hoàn chỉnh về máy"><i class="fa fa-download"></i> Tải HTML</button>' +
                '</div>' +
            '</div>' +
            assetsDrawerHtml +
            '<div class="lms-ws-hint-bar js-ws-hint" style="display:none;"></div>' +
            '<div class="lms-ws-body is-split js-ws-body" style="height:' + opts.height + 'px;">' +
                '<div class="lms-ws-code-pane js-ws-code-pane">' +
                    '<div class="lms-ws-editor-stage js-ws-editor-stage">' +
                        '<div class="lms-monaco-loading"><i class="fa fa-spinner fa-spin"></i> Đang khởi tạo Monaco Web Studio...</div>' +
                    '</div>' +
                '</div>' +
                '<div class="lms-ws-preview-pane js-ws-preview-pane">' +
                    '<div class="lms-ws-preview-bar">' +
                        '<div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">' +
                            '<strong style="font-size:0.86em;"><i class="fa fa-desktop" style="color:#059669;"></i> Xem trước</strong>' +
                            '<span class="lms-ws-dim-badge js-ws-dim">—</span>' +
                            '<div class="lms-ws-seg">' +
                                '<button type="button" class="js-ws-vp active" data-vp="desktop" title="Kích thước Desktop (100%)"><i class="fa fa-desktop"></i></button>' +
                                '<button type="button" class="js-ws-vp" data-vp="tablet" title="Tablet (768px)"><i class="fa fa-tablet"></i></button>' +
                                '<button type="button" class="js-ws-vp" data-vp="mobile" title="Điện thoại (390px)"><i class="fa fa-mobile"></i></button>' +
                            '</div>' +
                        '</div>' +
                        '<div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">' +
                            '<button type="button" class="lms-ws-btn js-ws-refresh" title="Chạy lại / Làm mới xem trước"><i class="fa fa-refresh"></i> Làm mới</button>' +
                            '<button type="button" class="lms-ws-btn js-ws-newtab" title="Mở kết quả ở tab trình duyệt mới"><i class="fa fa-external-link"></i> Tab mới</button>' +
                            '<button type="button" class="lms-ws-btn lms-ws-btn-primary js-ws-fs" title="Phóng toàn màn hình khung Xem trước đúng kích thước thật của trình duyệt"><i class="fa fa-arrows-alt"></i> Toàn màn hình</button>' +
                        '</div>' +
                    '</div>' +
                    '<div class="lms-ws-iframe-wrap js-ws-iframe-wrap">' +
                        '<iframe class="lms-ws-iframe js-ws-iframe" sandbox="allow-scripts allow-forms allow-modals" referrerpolicy="no-referrer"></iframe>' +
                    '</div>' +
                '</div>' +
            '</div>';

        var filesBar = root.querySelector('.js-ws-files');
        var hintBar = root.querySelector('.js-ws-hint');
        var bodyEl = root.querySelector('.js-ws-body');
        var stageEl = root.querySelector('.js-ws-editor-stage');
        var previewPane = root.querySelector('.js-ws-preview-pane');
        var iframeWrap = root.querySelector('.js-ws-iframe-wrap');
        var iframeEl = root.querySelector('.js-ws-iframe');
        var dimBadge = root.querySelector('.js-ws-dim');
        var fsBtn = root.querySelector('.js-ws-fs');

        var models = {};
        var editor = null;
        var monacoRef = null;
        var renderTimer = null;
        var draftTimer = null;

        function langForFile(fname) {
            return resolveLanguage(fname);
        }

        function syncTargets() {
            if (editor && models[activeFile]) {
                files[activeFile] = models[activeFile].getValue();
            }
            if (htmlTargetEl) htmlTargetEl.value = files['index.html'] || '';
            if (jsonTargetEl) {
                try { jsonTargetEl.value = JSON.stringify(files); } catch (e) {}
            }
            if (fullStorageKey) {
                clearTimeout(draftTimer);
                draftTimer = setTimeout(function () {
                    try { localStorage.setItem(fullStorageKey, JSON.stringify(files)); } catch (e) {}
                }, 600);
            }
        }

        function insertLinkTag(cssFilename) {
            var cur = (models['index.html'] ? models['index.html'].getValue() : files['index.html']) || '';
            var linkTag = '    <link rel="stylesheet" href="' + cssFilename + '">';
            var next;
            if (/<\/head>/i.test(cur)) {
                next = cur.replace(/<\/head>/i, linkTag + '\n</head>');
            } else {
                next = linkTag + '\n' + cur;
            }
            files['index.html'] = next;
            if (models['index.html']) models['index.html'].setValue(next);
            syncTargets();
            updatePreview();
        }

        function updatePreview() {
            syncTargets();
            var built = buildWebPreviewHtml(files, {
                autoInjectUnlinked: autoInjectUnlinked,
                assetMap: assetState.enabled ? buildCurrentAssetMap() : null
            });
            lastBuiltHtml = built.html;
            if (iframeEl) iframeEl.srcdoc = built.html;

            // Update pedagogical external CSS hint bar
            if (hintBar) {
                var notices = [];
                if (built.unlinkedCss.length && !opts.singleFile) {
                    var btns = built.unlinkedCss.map(function (fn) {
                        return '<button type="button" class="lms-ws-hint-btn js-ws-insert-link" data-css="' + fn.replace(/"/g, '') + '">' +
                            '<i class="fa fa-plus"></i> Chèn &lt;link href="' + fn + '"&gt;</button>';
                    }).join(' ');
                    notices.push(
                        '<span><i class="fa fa-exclamation-triangle"></i> Bạn đã viết CSS trong <code>' + built.unlinkedCss.join(', ') +
                        '</code> nhưng chưa gắn thẻ <code>&lt;link rel="stylesheet"&gt;</code> trong <code>index.html</code>.</span> ' +
                        btns +
                        ' <label style="display:inline-flex;align-items:center;gap:4px;margin:0 0 0 6px;font-weight:600;cursor:pointer;">' +
                        '<input type="checkbox" class="js-ws-autoinj"' + (autoInjectUnlinked ? ' checked' : '') + '> Tự áp dụng khi xem thử</label>'
                    );
                }
                if (built.externalCdnLinks.length) {
                    notices.push('<span><i class="fa fa-globe"></i> Đang nhúng CSS từ Internet (<code>' + built.externalCdnLinks.length + '</code> liên kết) — cần kết nối mạng để tải.</span>');
                }
                if (notices.length) {
                    hintBar.innerHTML = notices.join(' · ');
                    hintBar.style.display = 'flex';
                    hintBar.querySelectorAll('.js-ws-insert-link').forEach(function (b) {
                        b.addEventListener('click', function () { insertLinkTag(b.getAttribute('data-css')); });
                    });
                    var cb = hintBar.querySelector('.js-ws-autoinj');
                    if (cb) {
                        cb.addEventListener('change', function () {
                            autoInjectUnlinked = !!cb.checked;
                            updatePreview();
                        });
                    }
                } else {
                    hintBar.style.display = 'none';
                    hintBar.innerHTML = '';
                }
            }
        }

        function schedulePreview() {
            if (!autoRefresh) return;
            clearTimeout(renderTimer);
            renderTimer = setTimeout(updatePreview, 280);
        }

        function updateDimBadge() {
            if (!dimBadge || !iframeEl) return;
            var rect = iframeEl.getBoundingClientRect();
            if (rect.width > 0 && rect.height > 0) {
                dimBadge.textContent = Math.round(rect.width) + ' × ' + Math.round(rect.height) + ' px';
            }
        }

        function renderFileTabs() {
            if (!filesBar) return;
            filesBar.innerHTML = '';
            Object.keys(files).forEach(function (fname) {
                var btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'lms-ws-ftab' + (fname === activeFile ? ' active' : '');
                var icon = fname.slice(-4) === '.css' ? 'fa-css3' : (fname.slice(-3) === '.js' ? 'fa-bolt' : 'fa-html5');
                btn.innerHTML = '<i class="fa ' + icon + '"></i> <span>' + fname.replace(/</g, '&lt;') + '</span>';
                if (fname !== 'index.html' && fname !== 'style.css' && fname !== 'script.js') {
                    var del = document.createElement('span');
                    del.className = 'lms-ws-ftab-del';
                    del.textContent = '×';
                    del.title = 'Xóa tệp ' + fname;
                    del.addEventListener('click', function (ev) {
                        ev.stopPropagation();
                        if (!confirm('Xóa tệp ' + fname + '?')) return;
                        if (models[fname]) { models[fname].dispose(); delete models[fname]; }
                        delete files[fname];
                        if (activeFile === fname) switchFile('index.html');
                        renderFileTabs();
                        updatePreview();
                    });
                    btn.appendChild(del);
                }
                btn.addEventListener('click', function () { switchFile(fname); });
                filesBar.appendChild(btn);
            });

            if (!opts.singleFile) {
                var addCssBtn = document.createElement('button');
                addCssBtn.type = 'button';
                addCssBtn.className = 'lms-ws-ftab-add';
                addCssBtn.title = 'Thêm tệp CSS ngoài phụ (ví dụ layout.css, theme.css)';
                addCssBtn.innerHTML = '<i class="fa fa-plus"></i> Tệp CSS';
                addCssBtn.addEventListener('click', function () {
                    var raw = prompt('Nhập tên tệp CSS mới (ví dụ: layout.css):', 'layout.css');
                    if (!raw) return;
                    var clean = raw.trim().replace(/[^a-zA-Z0-9._-]/g, '');
                    if (!clean) return;
                    if (clean.toLowerCase().slice(-4) !== '.css') clean += '.css';
                    if (files[clean] === undefined) {
                        files[clean] = '/* ' + clean + ' */\n';
                        if (monacoRef) {
                            models[clean] = monacoRef.editor.createModel(files[clean], 'css');
                            models[clean].onDidChangeContent(function () {
                                files[clean] = models[clean].getValue();
                                schedulePreview();
                            });
                        }
                    }
                    switchFile(clean);
                    renderFileTabs();
                    updatePreview();
                });
                filesBar.appendChild(addCssBtn);
            }
        }

        function switchFile(fname) {
            if (!files.hasOwnProperty(fname)) return;
            activeFile = fname;
            if (editor && models[fname]) {
                editor.setModel(models[fname]);
                editor.layout();
                editor.focus();
            }
            renderFileTabs();
        }

        function applyLayout(mode) {
            layoutMode = mode;
            bodyEl.classList.remove('is-split', 'is-code', 'is-preview');
            bodyEl.classList.add('is-' + mode);
            root.querySelectorAll('.js-ws-layout').forEach(function (b) {
                b.classList.toggle('active', b.getAttribute('data-layout') === mode);
            });
            setTimeout(function () {
                if (editor) editor.layout();
                updateDimBadge();
            }, 35);
        }

        function applyViewport(vp) {
            viewportMode = vp;
            iframeWrap.classList.remove('vp-desktop', 'vp-tablet', 'vp-mobile');
            iframeWrap.classList.add('vp-' + vp);
            root.querySelectorAll('.js-ws-vp').forEach(function (b) {
                b.classList.toggle('active', b.getAttribute('data-vp') === vp);
            });
            setTimeout(updateDimBadge, 40);
        }

        root.querySelectorAll('.js-ws-layout').forEach(function (b) {
            b.addEventListener('click', function () { applyLayout(b.getAttribute('data-layout')); });
        });
        root.querySelectorAll('.js-ws-vp').forEach(function (b) {
            b.addEventListener('click', function () { applyViewport(b.getAttribute('data-vp')); });
        });
        root.querySelector('.js-ws-refresh').addEventListener('click', updatePreview);
        root.querySelector('.js-ws-newtab').addEventListener('click', function () {
            updatePreview();
            var blob = new Blob([lastBuiltHtml], { type: 'text/html;charset=utf-8' });
            var url = URL.createObjectURL(blob);
            window.open(url, '_blank', 'noopener,noreferrer');
            setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
        });
        root.querySelector('.js-ws-download').addEventListener('click', function () {
            updatePreview();
            downloadText('index.html', lastBuiltHtml);
        });
        var starterBtn = root.querySelector('.js-ws-starter');
        if (starterBtn) {
            starterBtn.addEventListener('click', function () {
                if ((files['index.html'] || '').trim() && !confirm('Chèn bộ khung mẫu HTML5 + style.css (sẽ thay thế nội dung hiện tại)?')) return;
                files['index.html'] = DEFAULT_WEB_HTML;
                if (models['index.html']) models['index.html'].setValue(DEFAULT_WEB_HTML);
                if (!opts.singleFile) {
                    files['style.css'] = DEFAULT_WEB_CSS;
                    if (models['style.css']) models['style.css'].setValue(DEFAULT_WEB_CSS);
                }
                updatePreview();
            });
        }

        var resetStarterBtn = root.querySelector('.js-ws-reset-starter');
        if (resetStarterBtn && hasTeacherStarter) {
            resetStarterBtn.addEventListener('click', function () {
                if (!confirm('Khôi phục lại đúng code khung ban đầu của giáo viên (mọi chỉnh sửa hiện tại sẽ bị ghi đè)?')) return;
                ['index.html', 'style.css', 'script.js'].forEach(function (fn) {
                    if (files[fn] !== undefined || opts.initialFiles[fn] !== undefined) {
                        var v = String(opts.initialFiles[fn] || '');
                        files[fn] = v;
                        if (models[fn]) models[fn].setValue(v);
                    }
                });
                updatePreview();
            });
        }

        // Built-in Image / Audio Asset Manager Drawer (Teacher Shared + Student Uploads)
        var assetsToggleBtn = root.querySelector('.js-ws-assets-toggle');
        var assetsDrawer = root.querySelector('.js-ws-assets-drawer');
        var assetsCntEl = root.querySelector('.js-ws-asset-cnt');

        function insertSnippetAtCursor(snippet) {
            if (editor && monacoRef) {
                var sel = editor.getSelection();
                editor.executeEdits('lms-asset-insert', [{
                    range: sel || new monacoRef.Range(1, 1, 1, 1),
                    text: snippet,
                    forceMoveMarkers: true
                }]);
                editor.focus();
            } else {
                files[activeFile] = (files[activeFile] || '') + '\n' + snippet;
            }
            updatePreview();
        }

        function escWs(s) {
            return String(s == null ? '' : s)
                .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function renderAssetsDrawer() {
            if (!assetState.enabled || !assetsDrawer) return;
            var totalCount = assetState.shared.length + assetState.student.length;
            if (assetsCntEl) assetsCntEl.textContent = String(totalCount);

            var usedBytes = 0;
            assetState.student.forEach(function (a) { usedBytes += (a.size_bytes || 0); });
            var usedMb = (usedBytes / (1024 * 1024)).toFixed(2);
            var pct = Math.min(100, Math.round((usedBytes / (assetState.maxTotalMb * 1024 * 1024)) * 100));

            function renderCard(a, canDelete) {
                var isAudio = a.asset_kind === 'audio';
                var tagSnippet = isAudio
                    ? ('<audio controls src="' + a.virtual_path + '"></audio>')
                    : ('<img src="' + a.virtual_path + '" alt="' + a.logical_name + '" style="max-width:100%;">');
                var thumb = isAudio
                    ? ('<audio controls preload="none" src="' + escWs(a.url) + '" style="width:160px; height:30px;"></audio>')
                    : ('<img src="' + escWs(a.url) + '" alt="' + escWs(a.logical_name) + '" style="width:46px; height:36px; object-fit:cover; border-radius:4px; border:1px solid #cbd5e1;">');
                return '<div style="display:flex; align-items:center; justify-content:space-between; gap:8px; padding:6px 8px; background:#fff; border:1px solid #e2e8f0; border-radius:6px; flex-wrap:wrap;">' +
                    '<div style="display:flex; align-items:center; gap:8px; min-width:0;">' +
                        thumb +
                        '<div style="min-width:0;">' +
                            '<div style="font-size:0.84em; font-weight:600; word-break:break-all;"><code>' + escWs(a.virtual_path) + '</code></div>' +
                            '<div style="font-size:0.75em; color:#64748b;">' + (isAudio ? 'Âm thanh' : 'Hình ảnh') + ' · ' + (a.size_kb || 0) + ' KB</div>' +
                        '</div>' +
                    '</div>' +
                    '<div style="display:flex; gap:4px; flex-wrap:wrap;">' +
                        '<button type="button" class="lms-ws-btn js-ws-ins-tag" data-snippet="' + escWs(tagSnippet) + '" title="Chèn thẻ vào vị trí con trỏ"><i class="fa fa-plus"></i> Chèn thẻ</button>' +
                        '<button type="button" class="lms-ws-btn js-ws-copy-path" data-path="' + escWs(a.virtual_path) + '" title="Chép đường dẫn tương đối"><i class="fa fa-copy"></i> Copy</button>' +
                        (canDelete ? '<button type="button" class="lms-ws-btn js-ws-del-asset" data-id="' + a.id + '" style="color:#dc2626;" title="Xóa tệp"><i class="fa fa-trash"></i></button>' : '') +
                    '</div>' +
                '</div>';
            }

            var acceptAttr = '.png,.jpg,.jpeg,.gif,.webp' + (assetState.allowAudio ? ',.mp3,.wav,.ogg,.m4a,.aac' : '');
            var uploadBlock = assetState.allowUpload && assetState.uploadUrl
                ? '<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px;">' +
                    '<div><strong>Tài nguyên của bạn (<code>uploads/...</code>)</strong> ' +
                        '<span style="font-size:0.8em; color:#475569;">Đã dùng: <strong>' + usedMb + ' / ' + assetState.maxTotalMb + ' MB</strong> (' + pct + '%) · Tối đa ' + assetState.maxFileMb + ' MB/tệp</span></div>' +
                    '<div style="display:flex; align-items:center; gap:6px;">' +
                        '<input type="file" class="js-ws-asset-file" accept="' + acceptAttr + '" style="display:none;">' +
                        '<button type="button" class="lms-ws-btn lms-ws-btn-primary js-ws-asset-upload-btn"><i class="fa fa-upload"></i> Tải ảnh' + (assetState.allowAudio ? ' / âm thanh' : '') + ' lên</button>' +
                    '</div>' +
                  '</div>' +
                  '<div class="js-ws-asset-msg" style="font-size:0.82em; margin-bottom:6px; display:none;"></div>'
                : (assetState.isPreviewMode && assetState.allowUploadConfigured
                    ? '<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:6px;">' +
                        '<div><strong>Tài nguyên của học sinh (<code>uploads/...</code>)</strong> <span style="font-size:0.8em; color:#64748b;">(Chế độ xem trước — tối đa ' + assetState.maxFileMb + ' MB/tệp, tổng ' + assetState.maxTotalMb + ' MB)</span></div>' +
                        '<button type="button" class="lms-ws-btn lms-ws-btn-primary" disabled title="Khi học sinh làm bài thật trong lớp sẽ bấm nút này để tải tệp lên"><i class="fa fa-upload"></i> Tải ảnh' + (assetState.allowAudio ? ' / âm thanh' : '') + ' lên (Xem trước)</button>' +
                      '</div>'
                    : '<div style="font-size:0.84em; color:#64748b; margin-bottom:6px;"><i class="fa fa-info-circle"></i> Bài tập này dùng tài nguyên có sẵn từ giáo viên (không bật upload tài nguyên riêng).</div>');

            var sharedHtml = assetState.shared.length
                ? '<div style="margin-bottom:10px;"><div style="font-size:0.86em; font-weight:700; color:#1e3a8a; margin-bottom:5px;"><i class="fa fa-folder-open"></i> Tài nguyên Giáo viên cung cấp (<code>shared/...</code>)</div>' +
                  '<div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(290px, 1fr)); gap:6px;">' +
                  assetState.shared.map(function (a) { return renderCard(a, false); }).join('') + '</div></div>'
                : '';

            var studentHtml = assetState.student.length
                ? '<div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(290px, 1fr)); gap:6px;">' +
                  assetState.student.map(function (a) { return renderCard(a, true); }).join('') + '</div>'
                : (assetState.allowUpload ? '<div style="font-size:0.82em; color:#64748b;">Chưa tải tệp nào. Bấm nút <strong>Tải ảnh / âm thanh lên</strong> để thêm tài nguyên dùng trong trang web của bạn.</div>' : '');

            assetsDrawer.innerHTML = sharedHtml + '<div>' + uploadBlock + studentHtml + '</div>';

            assetsDrawer.querySelectorAll('.js-ws-ins-tag').forEach(function (b) {
                b.addEventListener('click', function () {
                    insertSnippetAtCursor(b.getAttribute('data-snippet') || '');
                });
            });
            assetsDrawer.querySelectorAll('.js-ws-copy-path').forEach(function (b) {
                b.addEventListener('click', function () {
                    var p = b.getAttribute('data-path') || '';
                    if (navigator.clipboard) navigator.clipboard.writeText(p).catch(function () {});
                    var old = b.innerHTML;
                    b.innerHTML = '<i class="fa fa-check"></i> Đã chép';
                    setTimeout(function () { b.innerHTML = old; }, 1100);
                });
            });
            var upBtn = assetsDrawer.querySelector('.js-ws-asset-upload-btn');
            var fileInp = assetsDrawer.querySelector('.js-ws-asset-file');
            var msgEl = assetsDrawer.querySelector('.js-ws-asset-msg');
            if (upBtn && fileInp) {
                upBtn.addEventListener('click', function () { fileInp.click(); });
                fileInp.addEventListener('change', function () {
                    var f = fileInp.files && fileInp.files[0];
                    if (!f) return;
                    if (msgEl) { msgEl.style.display = 'block'; msgEl.style.color = '#1d4ed8'; msgEl.textContent = 'Đang tải lên ' + f.name + '...'; }
                    var fd = new FormData();
                    fd.append('file', f);
                    fetch(assetState.uploadUrl, {
                        method: 'POST',
                        headers: { 'X-CSRFToken': assetState.csrfToken },
                        body: fd
                    }).then(function (r) { return r.json(); }).then(function (res) {
                        if (res && res.ok && res.asset) {
                            assetState.student.push(res.asset);
                            renderAssetsDrawer();
                            updatePreview();
                        } else {
                            if (msgEl) { msgEl.style.display = 'block'; msgEl.style.color = '#dc2626'; msgEl.textContent = (res && res.error) || 'Không thể tải tệp lên.'; }
                        }
                    }).catch(function () {
                        if (msgEl) { msgEl.style.display = 'block'; msgEl.style.color = '#dc2626'; msgEl.textContent = 'Lỗi kết nối khi tải tệp.'; }
                    });
                });
            }
            assetsDrawer.querySelectorAll('.js-ws-del-asset').forEach(function (b) {
                b.addEventListener('click', function () {
                    if (!confirm('Xóa tài nguyên này khỏi bài làm?')) return;
                    var aid = b.getAttribute('data-id');
                    var delUrl = assetState.deleteUrlTemplate.replace('0', aid);
                    fetch(delUrl, {
                        method: 'POST',
                        headers: { 'X-CSRFToken': assetState.csrfToken }
                    }).then(function (r) { return r.json(); }).then(function (res) {
                        if (res && res.ok) {
                            assetState.student = assetState.student.filter(function (x) { return String(x.id) !== String(aid); });
                            renderAssetsDrawer();
                            updatePreview();
                        }
                    }).catch(function () {});
                });
            });
        }

        if (assetsToggleBtn && assetsDrawer) {
            renderAssetsDrawer();
            assetsToggleBtn.addEventListener('click', function () {
                var open = assetsDrawer.style.display === 'none';
                assetsDrawer.style.display = open ? 'block' : 'none';
                assetsToggleBtn.classList.toggle('lms-ws-btn-primary', open);
            });
        }

        function syncFsBtn() {
            var isFs = (document.fullscreenElement === previewPane) || previewPane.classList.contains('is-ws-fs-fallback');
            if (fsBtn) {
                fsBtn.innerHTML = isFs
                    ? '<i class="fa fa-compress"></i> Thoát toàn màn hình'
                    : '<i class="fa fa-arrows-alt"></i> Toàn màn hình';
            }
            setTimeout(updateDimBadge, 60);
        }
        fsBtn.addEventListener('click', function () {
            openElementFullscreen(previewPane);
            setTimeout(syncFsBtn, 80);
        });
        document.addEventListener('fullscreenchange', syncFsBtn);
        document.addEventListener('keydown', function (ev) {
            if (ev.key === 'Escape' && previewPane.classList.contains('is-ws-fs-fallback')) {
                exitElementFullscreen(previewPane);
                syncFsBtn();
            }
        });

        if (window.ResizeObserver && iframeEl) {
            try {
                var ro = new ResizeObserver(updateDimBadge);
                ro.observe(iframeEl);
            } catch (e) {}
        }

        // Sync before parent form submits!
        var parentForm = root.closest('form');
        if (parentForm) {
            parentForm.addEventListener('submit', function () { syncTargets(); });
        }

        renderFileTabs();
        applyViewport(viewportMode);

        return ensureMonacoLoaded().then(function (monaco) {
            monacoRef = monaco;
            stageEl.innerHTML = '';
            var prefs = loadPrefs();

            Object.keys(files).forEach(function (fname) {
                var m = monaco.editor.createModel(String(files[fname] || ''), langForFile(fname));
                m.onDidChangeContent(function () {
                    files[fname] = m.getValue();
                    schedulePreview();
                });
                models[fname] = m;
            });

            editor = monaco.editor.create(stageEl, {
                model: models[activeFile],
                theme: prefs.theme,
                fontSize: prefs.fontSize,
                fontFamily: "'JetBrains Mono', 'Fira Code', 'SF Mono', Menlo, Monaco, Consolas, monospace",
                automaticLayout: true,
                scrollBeyondLastLine: false,
                smoothScrolling: true,
                tabSize: 2,
                insertSpaces: true,
                wordWrap: 'on',
                minimap: { enabled: false },
                lineNumbers: 'on',
                bracketPairColorization: { enabled: true },
                autoClosingBrackets: 'always',
                autoClosingQuotes: 'always',
                autoIndent: 'full',
                quickSuggestions: { other: true, comments: false, strings: true },
                quickSuggestionsDelay: 80,
                suggestOnTriggerCharacters: true,
                acceptSuggestionOnEnter: 'on',
                tabCompletion: 'on',
                snippetSuggestions: 'top',
                wordBasedSuggestions: 'currentDocument',
                parameterHints: { enabled: true },
                padding: { top: 8, bottom: 8 }
            });

            updatePreview();
            setTimeout(updateDimBadge, 80);

            var api = {
                root: root,
                editor: editor,
                getFiles: function () { syncTargets(); return Object.assign({}, files); },
                setFile: function (fname, val) {
                    files[fname] = String(val || '');
                    if (models[fname]) models[fname].setValue(files[fname]);
                    updatePreview();
                },
                refresh: updatePreview,
                openFullscreen: function () { openElementFullscreen(previewPane); },
                dispose: function () {
                    syncTargets();
                    if (editor) editor.dispose();
                    Object.keys(models).forEach(function (k) { try { models[k].dispose(); } catch (e) {} });
                    root.innerHTML = '';
                    delete root.dataset.wsMounting;
                    webStudioRegistry.delete(root);
                }
            };
            webStudioRegistry.set(root, api);
            if (root.id) webStudioRegistry.set(root.id, api);
            return api;
        });
    }

    function mountAllWebStudios(root) {
        var scope = root || document;
        scope.querySelectorAll('[data-lms-web-studio="1"]').forEach(function (el) {
            mountWebStudio(el);
        });
    }

    global.LmsWebStudio = {
        mount: mountWebStudio,
        mountAll: mountAllWebStudios,
        get: function (elOrId) {
            if (typeof elOrId === 'string') return webStudioRegistry.get(elOrId) || webStudioRegistry.get(document.getElementById(elOrId)) || null;
            return webStudioRegistry.get(elOrId) || null;
        },
        buildPreviewHtml: buildWebPreviewHtml,
        openFullscreen: openElementFullscreen,
        exitFullscreen: exitElementFullscreen
    };

    function boot() { mountAll(document); mountIdeRunners(document); mountAllWebStudios(document); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
    if (document.body) {
        document.body.addEventListener('htmx:afterSwap', function (ev) {
            mountAll(ev.target || document);
            mountIdeRunners(ev.target || document);
            mountAllWebStudios(ev.target || document);
        });
    }
})(window);
