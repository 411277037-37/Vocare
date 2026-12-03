#!/usr/bin/env sh
set -eu

# Require TLS on all TCP connections; keep local Unix socket for in-container pg_isready / pg_dump.
sed -i 's/^host[[:space:]]\+all[[:space:]]\+all[[:space:]]\+all[[:space:]]\+scram-sha-256/hostssl all all all scram-sha-256/' "${PGDATA}/pg_hba.conf"

