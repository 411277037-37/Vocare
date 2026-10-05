#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "已由 .env.example 建立本機 .env（已開啟展示模式）。"
fi

if [[ -z "${OPENAI_API_KEY:-}" ]] && ! grep -Eq '^OPENAI_API_KEY=.+$' .env 2>/dev/null; then
  echo "提示：尚未設定 OPENAI_API_KEY，其他功能可正常使用，藥袋 AI 辨識需先設定。"
  echo "如要使用 AI，請將 API Key 填入 .env。"
fi
docker compose -f compose.local.yaml up --build
