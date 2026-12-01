"""Who may call the Agent, and with which database (2026-12-01, remote Agent mode; docs/REMOTE_AGENT.md).

The Agent reads and writes one deployment's PostgreSQL (reminders, photos and its own vocare_agent schema under
row-level security). A backend may use it only with that same database: each request carries the backend's
database identity (X-VoCare-Database) and a different one is refused with HTTP 412. Two deployments with their own
databases would otherwise share senior 1's memories and send reminders to the wrong database.

Service tokens: VOCARE_AGENT_TOKEN is the backend on this computer ("local"). A shared Agent also reads
VOCARE_AGENT_TOKENS_FILE, a JSON object {name: "sha256:<hex>"} with one entry per remote backend, re-read when the
file changes, so deleting an entry revokes that backend without a restart. Only hashes are stored; tokens are
shown once by scripts/agent_tokens.py and never logged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from pathlib import Path

import psycopg

LOCAL_CLIENT = "local"
logger = logging.getLogger(__name__)


def token_hash(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


class ServiceTokens:
    def __init__(self, local_token: str, tokens_file: str = ""):
        self.local = token_hash(local_token)
        self.path = Path(tokens_file) if tokens_file else None
        self._lock = threading.Lock()
        self._mtime = None
        self._named: dict[str, str] = {}

    @property
    def shared(self) -> bool:
        return self.path is not None

    def _named_tokens(self) -> dict[str, str]:
        if self.path is None:
            return {}
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime_ns
            except FileNotFoundError:
                self._named, self._mtime = {}, None
                return {}
            if mtime != self._mtime:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    self._named = {str(name): str(digest) for name, digest in data.items()
                                   if str(digest).startswith("sha256:")}
                except (ValueError, AttributeError):
                    logger.error("VOCARE_AGENT_TOKENS_FILE is not a JSON object of sha256 hashes; no remote backend is accepted")
                    self._named = {}  # fail closed
                self._mtime = mtime
            return self._named

    def client(self, authorization: str) -> str | None:
        """The name of the backend presenting this bearer token, or None."""
        if not authorization.startswith("Bearer ") or len(authorization) < 7 + 32:
            return None
        presented = token_hash(authorization[7:])
        if hmac.compare_digest(presented, self.local):
            return LOCAL_CLIENT
        for name, digest in self._named_tokens().items():
            if hmac.compare_digest(presented, digest):
                return name
        return None


def database_identity(dsn: str) -> str | None:
    """A hash of the cluster's system identifier and the database name; the backend computes the same."""
    try:
        with psycopg.connect(dsn, connect_timeout=5) as connection:
            system, name = connection.execute(
                "SELECT system_identifier::text, current_database() FROM pg_control_system()").fetchone()
    except psycopg.Error:
        return None
    return hashlib.sha256(f"{system}:{name}".encode()).hexdigest()[:32]


def require_least_privilege(dsn: str) -> None:
    """A shared Agent must not connect as a role that skips row-level security: senior isolation depends on it."""
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        superuser, bypass = connection.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user").fetchone()
    if superuser or bypass:
        raise RuntimeError("共用 Agent 不可用超級使用者或可略過列層級權限的資料庫帳號連線（長者資料隔離會失效）")
