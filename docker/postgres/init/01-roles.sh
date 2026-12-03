#!/usr/bin/env sh
set -eu

RUNTIME_USER="${POSTGRES_RUNTIME_USER:-vocare_runtime}"
RUNTIME_PASSWORD="${POSTGRES_RUNTIME_PASSWORD:?POSTGRES_RUNTIME_PASSWORD is required}"

if [ "${RUNTIME_USER}" = "${POSTGRES_USER}" ]; then
  echo "POSTGRES_RUNTIME_USER must differ from superuser POSTGRES_USER so RLS is enforced." >&2
  exit 1
fi

psql -v ON_ERROR_STOP=1 \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}" \
  -v runtime_user="${RUNTIME_USER}" \
  -v runtime_password="${RUNTIME_PASSWORD}" \
  -v db_name="${POSTGRES_DB}" <<'EOSQL'
SELECT format(
  'CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD %L',
  :'runtime_user',
  :'runtime_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'runtime_user')
\gexec

SELECT format('ALTER DATABASE %I OWNER TO %I', :'db_name', :'runtime_user') \gexec
SELECT format('ALTER SCHEMA public OWNER TO %I', :'runtime_user') \gexec
SELECT format('GRANT ALL PRIVILEGES ON DATABASE %I TO %I', :'db_name', :'runtime_user') \gexec
SELECT format('GRANT ALL PRIVILEGES ON SCHEMA public TO %I', :'runtime_user') \gexec
EOSQL

