"""Remote Agent mode (2026-12-01): named service tokens, revocation, and the same-database check."""
import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.integration import access
from app.integration.access import LOCAL_CLIENT, ServiceTokens, token_hash
from app.integration.server import Registry, create_app

LOCAL = "local-backend-token-0123456789abcdef"
REMOTE = "remote-backend-token-0123456789abcdef"
DSN = os.getenv("VOCARE_INTEGRATION_TEST_DATABASE_URL", "")


def bearer(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def tokens_file(tmp_path):
    path = tmp_path / "agent-tokens.json"
    path.write_text(json.dumps({"teammate-windows": token_hash(REMOTE)}))
    return path


def test_local_and_named_tokens_are_told_apart_and_only_hashes_are_kept(tokens_file):
    tokens = ServiceTokens(LOCAL, str(tokens_file))
    assert tokens.client("Bearer " + LOCAL) == LOCAL_CLIENT
    assert tokens.client("Bearer " + REMOTE) == "teammate-windows"
    assert tokens.client("Bearer " + REMOTE + "x") is None
    assert tokens.client("Bearer short") is None and tokens.client(REMOTE) is None
    assert REMOTE not in tokens_file.read_text()


def test_removing_an_entry_revokes_that_backend_without_a_restart(tokens_file):
    tokens = ServiceTokens(LOCAL, str(tokens_file))
    assert tokens.client("Bearer " + REMOTE) == "teammate-windows"
    tokens_file.write_text("{}")
    os.utime(tokens_file, ns=(1, 1))  # a different modification time, as an edit gives
    assert tokens.client("Bearer " + REMOTE) is None
    assert tokens.client("Bearer " + LOCAL) == LOCAL_CLIENT


def test_a_malformed_tokens_file_accepts_no_remote_backend(tokens_file):
    tokens_file.write_text("not json")
    assert ServiceTokens(LOCAL, str(tokens_file)).client("Bearer " + REMOTE) is None


def app_for(database, monkeypatch, tokens_file=None):
    if tokens_file:
        monkeypatch.setenv("VOCARE_AGENT_TOKENS_FILE", str(tokens_file))
    else:
        monkeypatch.delenv("VOCARE_AGENT_TOKENS_FILE", raising=False)
    return create_app(Registry(database=database, stack_factory=lambda *a: None), LOCAL)


def test_a_remote_backend_must_prove_its_database(monkeypatch, tokens_file):
    # No database identity can be computed here (no DSN): a named backend is refused, the local one is not.
    with TestClient(app_for(None, monkeypatch, tokens_file)) as client:
        assert client.get("/health", headers=bearer(LOCAL)).json()["client"] == LOCAL_CLIENT
        assert client.get("/health", headers=bearer(REMOTE)).status_code == 412
        assert client.get("/health", headers=bearer(REMOTE) | {"X-VoCare-Database": "x" * 32}).status_code == 412
        assert client.get("/health", headers=bearer("wrong-token-0123456789abcdef0123")).status_code == 401


def test_a_shared_agent_refuses_a_role_that_skips_row_level_security(monkeypatch):
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def execute(self, sql):
            class Result:
                def fetchone(self): return (True, False)
            return Result()

    monkeypatch.setattr(access.psycopg, "connect", lambda *a, **k: Connection())
    with pytest.raises(RuntimeError, match="超級使用者"):
        access.require_least_privilege("postgresql://ignored")


@pytest.mark.skipif(not DSN, reason="Disposable PostgreSQL integration database not configured")
def test_same_database_is_accepted_and_another_is_refused(monkeypatch, tokens_file):
    class Database:
        dsn = DSN

    ours = access.database_identity(DSN)
    with psycopg.connect(DSN) as connection:
        system, name = connection.execute(
            "SELECT system_identifier::text, current_database() FROM pg_control_system()").fetchone()
    other = access.hashlib.sha256(f"{system}:another_database".encode()).hexdigest()[:32]
    assert ours and ours != other
    with TestClient(app_for(Database(), monkeypatch, tokens_file)) as client:
        same = client.get("/health", headers=bearer(REMOTE) | {"X-VoCare-Database": ours})
        body = same.json()
        assert same.status_code == 200 and body["database"] == ours and body["client"] == "teammate-windows"
        assert body["rag_corpus"] == "v8-limited"  # the shipped default (app/rag/corpus.py, 2026-12-02)
        assert body["rag"]["configured"]["corpus_version"] == "v8-limited" and body["rag"]["loaded"] == []
        assert client.get("/health", headers=bearer(REMOTE) | {"X-VoCare-Database": other}).status_code == 412
        assert client.get("/health", headers=bearer(REMOTE)).status_code == 412          # must say which database
        assert client.get("/health", headers=bearer(LOCAL) | {"X-VoCare-Database": other}).status_code == 412
        assert client.get("/health", headers=bearer(LOCAL)).status_code == 200          # the local backend, as before
