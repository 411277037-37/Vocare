#!/usr/bin/env bash
# 檢查執行中的 VoCare 真人陪伴（Anam）是否可用
set -euo pipefail
cd "$(dirname "$0")"
exec python3 scripts/check_avatar.py "$@"
