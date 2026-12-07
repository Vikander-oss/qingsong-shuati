#!/usr/bin/env bash
# 轻松刷题 一键部署脚本（适用于飞牛 fnOS / Debian 系 Linux）
# 用法：sudo bash install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${PORT:-8099}"

info() { printf '\033[1;34m[*]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[✓]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[!]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash install.sh"
command -v python3 >/dev/null 2>&1 || die "未找到 python3，请先安装：apt install -y python3"
PY="$(command -v python3)"
mkdir -p "$APP_DIR/data"

info "写入 systemd 服务 /etc/systemd/system/shuati.service ..."
cat > /etc/systemd/system/shuati.service <<EOF
[Unit]
Description=ShuaTi (fnOS quiz app)
After=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
Environment=PORT=${PORT}
Environment=SHUATI_DB=${APP_DIR}/data/shuati.db
Environment=PYTHONUNBUFFERED=1
ExecStart="${PY}" "${APP_DIR}/app/server.py" --host 0.0.0.0 --port ${PORT}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable shuati >/dev/null 2>&1 || true
systemctl restart shuati

info "等待服务就绪..."
for i in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/overview" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "http://127.0.0.1:${PORT}/api/overview" >/dev/null 2>&1 \
  || die "服务未起来，执行 journalctl -u shuati -n 50 查看日志"

IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
ok "部署完成（systemd）"
echo
ok "访问地址： http://${IP:-<NAS_IP>}:${PORT}"
echo "   本机调试： http://127.0.0.1:${PORT}"
echo "   数据文件： ${APP_DIR}/data/shuati.db"
echo "   飞牛桌面固定：优先安装 dist 下的 FPK，从桌面图标打开"
