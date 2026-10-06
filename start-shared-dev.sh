#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f backend/.env ]]; then
  echo "找不到 backend/.env，請先執行 ./setup-shared-dev.sh。" >&2
  exit 1
fi

docker compose -f compose.shared-dev.yaml build backend frontend
docker compose -f compose.shared-dev.yaml run --rm verify-shared
docker compose -f compose.shared-dev.yaml up
