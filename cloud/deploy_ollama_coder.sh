#!/usr/bin/env bash
# ============================================================
# Lumo Trade - 云端编码 Agent 一键部署脚本
# 目标：在云 GPU 服务器上部署 Ollama + qwen3-coder:30b-a3b
#       给本地 VS Code 的 Cline 当作编码 Agent 大脑
# 适用：智星云 / 星海智算 等 4090 24G Ubuntu 镜像
# 用法：在云机 SSH 登录后：  bash deploy_ollama_coder.sh
# ============================================================
set -euo pipefail

# ---------- 可配置区 ----------
MODEL="qwen3-coder:30b-a3b"        # 编码 Agent 主模型（Q4，~18G 显存，需 24G 卡）
CONTEXT_LENGTH="131072"            # 上下文长度，编码 Agent 多文件/长改动用，设 128K
OLLAMA_PORT="11434"                # 默认端口
HOST="0.0.0.0"                     # 监听全网，配合安全组/防火墙白名单（必须配）
# ---------- 结束 ----------

echo "==> [1/5] 安装系统依赖"
apt-get update -y
apt-get install -y curl jq

echo "==> [2/5] 安装 Ollama"
if ! command -v ollama >/dev/null 2>&1; then
  curl -fsSL https://ollama.com/install.sh | sh
else
  echo "    Ollama 已存在，跳过安装"
fi

echo "==> [3/5] 下载模型 ${MODEL}（首次约 20~30G，请耐心等待）"
ollama pull "${MODEL}"

echo "==> [4/5] 配置 systemd 服务（远程监听 + 长上下文）"
mkdir -p /etc/systemd/system/ollama.service.d
cat > /etc/systemd/system/ollama.service.d/override.conf <<EOF
[Service]
Environment="OLLAMA_HOST=${HOST}"
Environment="OLLAMA_CONTEXT_LENGTH=${CONTEXT_LENGTH}"
EOF
systemctl daemon-reload
systemctl restart ollama
systemctl enable ollama

echo "==> [5/5] 验证服务"
sleep 3
set +e
HEALTH=$(curl -s -m 5 http://localhost:${OLLAMA_PORT}/api/tags 2>/dev/null)
set -e
if echo "${HEALTH}" | jq -e '.models[] | select(.name=="'"${MODEL}"'")' >/dev/null 2>&1; then
  echo ""
  echo "======================================================"
  echo "  部署成功！"
  echo "  服务地址(公网): http://<你的云机公网IP>:${OLLAMA_PORT}/v1"
  echo "  模型名: ${MODEL}"
  echo "  上下文: ${CONTEXT_LENGTH} token"
  echo ""
  echo "  下一步（务必做）："
  echo "  1. 安全组只放行你本地公网IP的 11434 端口"
  echo "  2. 本地 Cline 配置：Provider=OpenAI Compatible"
  echo "     Base URL = http://<公网IP>:${OLLAMA_PORT}/v1"
  echo "     Model    = ${MODEL}"
  echo "======================================================"
else
  echo "!!! 服务未正常返回模型列表，请检查 Ollama 日志：journalctl -u ollama -n 50"
fi
