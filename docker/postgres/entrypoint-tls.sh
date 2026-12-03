#!/usr/bin/env sh
set -eu

CERT_DIR="/var/lib/postgresql/certs"
CERT_FILE="${CERT_DIR}/server.crt"
KEY_FILE="${CERT_DIR}/server.key"

mkdir -p "${CERT_DIR}"

if [ ! -f "${CERT_FILE}" ] || [ ! -f "${KEY_FILE}" ]; then
  openssl req -new -x509 -days 3650 -nodes \
    -newkey rsa:2048 \
    -subj "/CN=db" \
    -addext "subjectAltName=DNS:db,DNS:postgres,DNS:localhost,IP:127.0.0.1" \
    -keyout "${KEY_FILE}" \
    -out "${CERT_FILE}"
fi

chown -R postgres:postgres "${CERT_DIR}"
chmod 700 "${CERT_DIR}"
chmod 600 "${KEY_FILE}"
chmod 644 "${CERT_FILE}"

exec docker-entrypoint.sh "$@" \
  -c ssl=on \
  -c ssl_cert_file="${CERT_FILE}" \
  -c ssl_key_file="${KEY_FILE}" \
  -c timezone=UTC

