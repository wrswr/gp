#!/usr/bin/env bash
# ============================================================
# 云机防火墙白名单 —— 只放行你的本地公网IP访问 Ollama 11434
# 目的：防止 Ollama 无鉴权端口被全网扫到盗用算力
# 用法：bash lock_ollama_ufw.sh  <你的本地公网IP>
#   你的本地公网IP查询：在家里浏览器打开 https://myip.ipip.net 或 http://whatismyip.akamai.com
#   注意：家庭宽带IP多为动态，变动后需重新执行本脚本
# ============================================================
set -euo pipefail

MY_IP="${1:-}"
if [ -z "$MY_IP" ]; then
  echo "用法: bash lock_ollama_ufw.sh  <你的本地公网IP>"
  echo "示例: bash lock_ollama_ufw.sh  123.45.67.89"
  exit 1
fi

PORT=11434
echo "==> 启用 UFW 防火墙"
ufw allow 22/tcp                # SSH 必须放行，否则把自己锁在门外
ufw allow from "${MY_IP}" to any port "${PORT}" proto tcp   # 只放行你的IP
ufw deny  "${PORT}"/tcp         # 拒绝其余所有来源访问 Ollama
echo "y" | ufw enable
ufw status verbose

echo ""
echo "完成。现在只有 ${MY_IP} 能访问 ${PORT} 端口的 Ollama。"
echo "若你本地IP变动，重新运行：bash lock_ollama_ufw.sh  <新IP>"
