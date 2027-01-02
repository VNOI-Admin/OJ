#!/usr/bin/env bash
# CSOJ LMS i18n build & validation tool (Zero-Touch Core — operates strictly inside lms/locale/)
# Usage:
#   ./lms/scripts/lms_i18n.sh extract   # Extract strings from lms/ & lms_templates/ into .po files
#   ./lms/scripts/lms_i18n.sh check     # Strict msgfmt --check validation on all LMS .po files
#   ./lms/scripts/lms_i18n.sh compile   # Compile .mo files + compilejsi18n
#   ./lms/scripts/lms_i18n.sh all       # extract -> check -> compile

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OJ_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-/home/diepbinh/vnojsite/bin/python}"
PYBABEL_BIN="${PYBABEL_BIN:-/usr/bin/pybabel}"
LOCALE_DIR="${OJ_ROOT}/lms/locale"
TMP_POT_DIR="${OJ_ROOT}/tmp/lms_i18n"
LANGS=("en" "vi")

mkdir -p "${TMP_POT_DIR}"
for lang in "${LANGS[@]}"; do
    mkdir -p "${LOCALE_DIR}/${lang}/LC_MESSAGES"
done

ensure_po_header() {
    local po_file="$1"
    local pot_file="$2"
    local lang="$3"
    if [ ! -f "${po_file}" ]; then
        "${PYBABEL_BIN}" init \
            -i "${pot_file}" \
            -d "${LOCALE_DIR}" \
            -l "${lang}" \
            -D "$(basename "${po_file}" .po)" \
            --no-wrap
    else
        msgmerge --update --backup=none --no-wrap --no-fuzzy-matching "${po_file}" "${pot_file}"
    fi
}

cmd_extract() {
    echo "==> Extracting Python + Jinja2 messages (domain: django)..."
    cd "${OJ_ROOT}"
    PYTHONPATH="${OJ_ROOT}:${PYTHONPATH:-}" "${PYBABEL_BIN}" extract \
        -F "${OJ_ROOT}/lms/babel.cfg" \
        --charset=utf-8 \
        --no-wrap \
        --project="CSOJ LMS" \
        --keywords="_:1" \
        --keywords="gettext:1" \
        --keywords="gettext_lazy:1" \
        --keywords="gettext_noop:1" \
        --keywords="ngettext:1,2" \
        --keywords="ngettext_lazy:1,2" \
        --keywords="pgettext:1c,2" \
        --keywords="pgettext_lazy:1c,2" \
        -o "${TMP_POT_DIR}/django.pot" \
        lms lms_templates

    echo "==> Extracting JavaScript messages (domain: djangojs)..."
    "${PYBABEL_BIN}" extract \
        -F "${OJ_ROOT}/lms/babel_js.cfg" \
        --charset=utf-8 \
        --no-wrap \
        --project="CSOJ LMS JS" \
        --keywords="gettext:1" \
        --keywords="ngettext:1,2" \
        --keywords="pgettext:1c,2" \
        --keywords="npgettext:1c,2,3" \
        -o "${TMP_POT_DIR}/djangojs.pot" \
        lms/static/lms/js

    for lang in "${LANGS[@]}"; do
        echo "==> Updating ${lang}/LC_MESSAGES/django.po ..."
        ensure_po_header "${LOCALE_DIR}/${lang}/LC_MESSAGES/django.po" "${TMP_POT_DIR}/django.pot" "${lang}"
        echo "==> Updating ${lang}/LC_MESSAGES/djangojs.po ..."
        ensure_po_header "${LOCALE_DIR}/${lang}/LC_MESSAGES/djangojs.po" "${TMP_POT_DIR}/djangojs.pot" "${lang}"
    done
    echo "==> Extraction complete."
}

cmd_check() {
    echo "==> Validating LMS .po files with msgfmt --check..."
    local failed=0
    for lang in "${LANGS[@]}"; do
        for domain in django djangojs; do
            local po_file="${LOCALE_DIR}/${lang}/LC_MESSAGES/${domain}.po"
            if [ -f "${po_file}" ]; then
                if ! msgfmt --check --check-format -o /dev/null "${po_file}"; then
                    echo "ERROR: Invalid PO file: ${po_file}" >&2
                    failed=1
                else
                    echo "  OK: ${lang}/LC_MESSAGES/${domain}.po"
                fi
            fi
        done
    done
    if [ "${failed}" -ne 0 ]; then
        exit 1
    fi
}

cmd_compile() {
    cmd_check
    echo "==> Compiling LMS .mo catalogs..."
    for lang in "${LANGS[@]}"; do
        for domain in django djangojs; do
            local po_file="${LOCALE_DIR}/${lang}/LC_MESSAGES/${domain}.po"
            local mo_file="${LOCALE_DIR}/${lang}/LC_MESSAGES/${domain}.mo"
            if [ -f "${po_file}" ]; then
                msgfmt --check -o "${mo_file}" "${po_file}"
                echo "  Compiled: ${mo_file}"
            fi
        done
    done

    echo "==> Compiling static JS i18n catalogs (compilejsi18n)..."
    cd "${OJ_ROOT}"
    "${PYTHON_BIN}" manage.py compilejsi18n
    echo "==> Done. Remember to run collectstatic (if needed) and reload uWSGI for production."
}

ACTION="${1:-all}"
case "${ACTION}" in
    extract) cmd_extract ;;
    check)   cmd_check ;;
    compile) cmd_compile ;;
    all)     cmd_extract && cmd_compile ;;
    *)
        echo "Usage: $0 {extract|check|compile|all}" >&2
        exit 2
        ;;
esac
