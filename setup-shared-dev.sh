#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

python3 backend/scripts/setup_shared_dev.py
