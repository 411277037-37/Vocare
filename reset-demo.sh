#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
docker compose -f compose.local.yaml run --rm reset-demo
