#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

docker compose -f compose.shared-dev.yaml down
