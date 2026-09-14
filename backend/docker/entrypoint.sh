#!/bin/sh
set -eu

# A new directory per master run avoids stale multiprocess samples without
# recursively deleting any configurable path.
export PROMETHEUS_MULTIPROC_DIR="$(mktemp -d /tmp/vocare-metrics.XXXXXX)"
python scripts/check_startup.py
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout-graceful-shutdown "${GRACEFUL_SHUTDOWN_SECONDS:-30}" \
  --no-access-log \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
