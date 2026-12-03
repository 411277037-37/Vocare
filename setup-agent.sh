#!/usr/bin/env bash
# 第一次使用：準備 repo 內的 Agent（Python 環境、套件、金鑰、模型）
set -euo pipefail
cd "$(dirname "$0")"
exec python3 scripts/setup_agent.py "$@"
