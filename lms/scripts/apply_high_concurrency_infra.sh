#!/usr/bin/env bash
# ==============================================================================
# CSOJ LMS — Script tự động áp dụng Bước 2 & Bước 3 (Nginx + Supervisor + Django)
# Chạy với quyền root:  sudo /home/diepbinh/OJ/lms/scripts/apply_high_concurrency_infra.sh
#
# Việc script thực hiện (idempotent — chạy lại nhiều lần vẫn an toàn):
#   1. Sao lưu /etc/nginx/conf.d/nginx.conf và /etc/supervisor/conf.d/celery.conf
#   2. Thêm `location /_lms_internal/ { internal; alias /var/tmp/lms_private/; }` vào Nginx
#   3. Kiểm tra `nginx -t` (nếu lỗi tự hoàn nguyên ngay) và reload Nginx
#   4. Tách Celery thành 2 worker trên Supervisor:
#        - celery           (-Q celery,lms_fast -c 4)
#        - celery_lms_heavy (-Q lms_heavy -c 2 --max-tasks-per-child=20)
#   5. Bật LMS_USE_X_ACCEL_REDIRECT = True và LMS_CELERY_DEDICATED_QUEUES = True
#      trong /home/diepbinh/OJ/dmoj/local_settings.py
#   6. Kiểm tra `manage.py check`, cập nhật Supervisor và khởi động lại site + celery
# ==============================================================================

set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    echo "[LỖI] Vui lòng chạy script bằng sudo:"
    echo "  sudo $0"
    exit 1
fi

OJ_DIR="/home/diepbinh/OJ"
PY_BIN="/home/diepbinh/vnojsite/bin/python"
LOCAL_SETTINGS="${OJ_DIR}/dmoj/local_settings.py"
NGINX_CONF="/etc/nginx/conf.d/nginx.conf"
SUP_CELERY="/etc/supervisor/conf.d/celery.conf"
SUP_CELERY_HEAVY="/etc/supervisor/conf.d/celery_lms_heavy.conf"
PRIVATE_ROOT="/var/tmp/lms_private"
STAMP="$(date +%Y%m%d_%H%M%S)"

echo "==> [1/6] Kiểm tra quyền thư mục ${PRIVATE_ROOT} cho Nginx..."
mkdir -p "${PRIVATE_ROOT}"
chmod a+rX "${PRIVATE_ROOT}"

echo "==> [2/6] Cấu hình Nginx X-Accel-Redirect (${NGINX_CONF})..."
cp -a "${NGINX_CONF}" "${NGINX_CONF}.bak.${STAMP}"
if ! grep -q "location /_lms_internal/" "${NGINX_CONF}"; then
    "${PY_BIN}" - <<'PYEOF'
from pathlib import Path

conf_path = Path("/etc/nginx/conf.d/nginx.conf")
text = conf_path.read_text(encoding="utf-8")
block = (
    "\n    location /_lms_internal/ {\n"
    "        internal;\n"
    "        alias /var/tmp/lms_private/;\n"
    "    }\n"
)
anchor = "    location /datacache {"
if anchor in text:
    idx = text.index(anchor)
    # Insert right after the closing brace of /datacache
    close_idx = text.index("}", idx) + 1
    new_text = text[:close_idx] + "\n" + block + text[close_idx:]
else:
    # Fallback: insert before last closing brace
    last_brace = text.rindex("}")
    new_text = text[:last_brace] + block + text[last_brace:]
conf_path.write_text(new_text, encoding="utf-8")
PYEOF
    echo "    Đã thêm block location /_lms_internal/ vào ${NGINX_CONF}"
else
    echo "    Block location /_lms_internal/ đã tồn tại, bỏ qua."
fi

echo "==> [3/6] Kiểm tra cú pháp Nginx & reload..."
if ! nginx -t; then
    echo "[LỖI] nginx -t thất bại — đang hoàn nguyên ${NGINX_CONF}..."
    mv -f "${NGINX_CONF}.bak.${STAMP}" "${NGINX_CONF}"
    exit 1
fi
systemctl reload nginx
echo "    Nginx đã reload thành công."

echo "==> [4/6] Cấu hình Supervisor tách 2 hàng đợi Celery (fast / heavy)..."
cp -a "${SUP_CELERY}" "${SUP_CELERY}.bak.${STAMP}"
cat > "${SUP_CELERY}" <<'EOF'
[program:celery]
command=/home/diepbinh/vnojsite/bin/celery -A dmoj_celery worker -Q celery,lms_fast -c 4 -n fast@%%h
directory=/home/diepbinh/OJ
user=diepbinh
group=root
autostart=true
autorestart=true
stdout_logfile=/tmp/celery.stdout.log
stderr_logfile=/tmp/celery.stderr.log
EOF

cat > "${SUP_CELERY_HEAVY}" <<'EOF'
[program:celery_lms_heavy]
command=/home/diepbinh/vnojsite/bin/celery -A dmoj_celery worker -Q lms_heavy -c 2 --max-tasks-per-child=20 -n heavy@%%h
directory=/home/diepbinh/OJ
user=diepbinh
group=root
autostart=true
autorestart=true
stdout_logfile=/tmp/celery_lms_heavy.stdout.log
stderr_logfile=/tmp/celery_lms_heavy.stderr.log
EOF

echo "==> [5/6] Bật LMS_USE_X_ACCEL_REDIRECT & LMS_CELERY_DEDICATED_QUEUES trong local_settings.py..."
cp -a "${LOCAL_SETTINGS}" "${LOCAL_SETTINGS}.bak.${STAMP}"
"${PY_BIN}" - <<'PYEOF'
from pathlib import Path
import re

p = Path("/home/diepbinh/OJ/dmoj/local_settings.py")
txt = p.read_text(encoding="utf-8")
txt = re.sub(r"^LMS_USE_X_ACCEL_REDIRECT\s*=\s*False\b", "LMS_USE_X_ACCEL_REDIRECT = True", txt, flags=re.M)
txt = re.sub(r"^LMS_CELERY_DEDICATED_QUEUES\s*=\s*False\b", "LMS_CELERY_DEDICATED_QUEUES = True", txt, flags=re.M)
p.write_text(txt, encoding="utf-8")
PYEOF

echo "==> Kiểm tra Django system check..."
su -s /bin/bash diepbinh -c "cd ${OJ_DIR} && ${PY_BIN} manage.py check"

echo "==> [6/6] Cập nhật Supervisor và khởi động lại site + celery..."
supervisorctl reread
supervisorctl update
supervisorctl restart site celery celery_lms_heavy
supervisorctl status

echo ""
echo "=================================================================="
echo "HOÀN TẤT! Bước 2 & Bước 3 đã được kích hoạt thành công:"
echo "  - Redis cached_db session + MariaDB CONN_MAX_AGE=60"
echo "  - Nginx X-Accel-Redirect (/_lms_internal/ -> /var/tmp/lms_private/)"
echo "  - Celery tách 2 worker: celery (4) + celery_lms_heavy (2)"
echo "=================================================================="
