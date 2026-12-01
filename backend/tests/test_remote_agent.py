"""Remote Agent mode (2026-12-01): HTTPS only, explicit error codes, the database identity, and status."""
from dataclasses import replace
from datetime import datetime, timezone
import ssl

from fastapi.testclient import TestClient
import httpx
import pytest

import app.agent_client as agent
import app.main as main
from app.dependencies import get_current_user
from app.schemas import AuthUser

TOKEN = "synthetic-remote-secret-0123456789012345"
IDENTITY = "a" * 32
REAL_CLIENT = httpx.AsyncClient


def configure(monkeypatch, **overrides):
    values = dict(assistant_provider="agent", agent_url="https://agent.example.test", agent_token=TOKEN,
                  agent_ca_file="", agent_allow_http=False)
    settings = replace(main.settings, **(values | overrides))
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(agent, "settings", settings)
    monkeypatch.setattr(agent, "database_identity", lambda: IDENTITY)
    return settings


def transport(monkeypatch, handle):
    seen = {}

    def client(**kwargs):
        seen.update(kwargs)
        return REAL_CLIENT(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(agent.httpx, "AsyncClient", client)
    return seen


@pytest.fixture
def signed_in(monkeypatch):
    class Service:
        def authorize_senior_access(self, current, senior_id, *args):
            assert current.profile_id == senior_id

    monkeypatch.setattr(main, "service", Service())
    user = AuthUser(account_id=1, email="synthetic@example.com", name="測試長者", role="senior", profile_id=3,
                    is_active=True, email_verified=True, created_at=datetime.now(timezone.utc))
    main.app.dependency_overrides[get_current_user] = lambda: user
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def test_a_remote_agent_must_use_https(monkeypatch, tmp_path):
    configure(monkeypatch, agent_url="http://agent.example.test")
    assert "HTTPS" in agent.configuration_problem() and agent.agent_mode() == "remote"
    configure(monkeypatch, agent_url="http://agent.example.test", agent_allow_http=True)
    assert agent.configuration_problem() is None
    configure(monkeypatch, agent_url="http://127.0.0.1:5187")
    assert agent.configuration_problem() is None and agent.agent_mode() == "local"
    configure(monkeypatch, agent_ca_file=str(tmp_path / "missing.pem"))
    assert "VOCARE_AGENT_CA_FILE" in agent.configuration_problem()
    configure(monkeypatch, agent_token="short")
    assert "VOCARE_AGENT_TOKEN" in agent.configuration_problem()


def test_every_request_names_this_database_and_uses_the_configured_tls_and_timeouts(monkeypatch, tmp_path):
    ca = tmp_path / "agent-ca.pem"
    ca.write_text("synthetic")
    configure(monkeypatch, agent_ca_file=str(ca), agent_timeout_seconds=30.0, agent_connect_timeout_seconds=3.0)
    headers = {}

    def handle(request):
        headers.update(request.headers)
        return httpx.Response(200, json={"status": "ok", "database": IDENTITY})

    seen = transport(monkeypatch, handle)
    import asyncio
    asyncio.run(agent.agent_request("/health", method="GET"))
    assert headers["x-vocare-database"] == IDENTITY and headers["authorization"] == "Bearer " + TOKEN
    assert seen["verify"] == str(ca) and seen["timeout"].read == 30.0 and seen["timeout"].connect == 3.0


@pytest.mark.parametrize("status,code", [(401, "agent_auth_failed"), (412, "agent_database_mismatch")])
def test_refusals_by_the_agent_have_their_own_codes(monkeypatch, signed_in, status, code):
    configure(monkeypatch)
    transport(monkeypatch, lambda request: httpx.Response(status, json={"detail": "refused"}))
    response = signed_in.post("/api/v1/assistant/respond", json={"senior_id": 3, "message": "你好"})
    assert response.status_code == 503 and response.json()["error"]["code"] == code


def test_an_unreachable_remote_agent_is_named_and_nothing_is_made_up(monkeypatch, signed_in):
    configure(monkeypatch)

    def handle(request):
        raise httpx.ConnectError("connection refused", request=request)

    transport(monkeypatch, handle)
    response = signed_in.post("/api/v1/assistant/respond", json={"senior_id": 3, "message": "你好"})
    body = response.json()
    assert response.status_code == 503 and body["error"]["code"] == "agent_unreachable"
    assert "agent.example.test" in body["detail"] and "reply" not in body


def test_a_certificate_that_does_not_verify_is_reported_as_such(monkeypatch):
    configure(monkeypatch)
    try:
        try:
            raise ssl.SSLCertVerificationError("certificate verify failed")
        except ssl.SSLError as cause:
            raise httpx.ConnectError("tls failed") from cause
    except httpx.ConnectError as error:
        assert agent._unreachable(error).error_code == "agent_tls_failed"
    timeout = agent._unreachable(httpx.ReadTimeout("slow"))
    assert timeout.error_code == "agent_timeout" and timeout.status_code == 503  # same status as before


def test_local_mode_keeps_its_original_message(monkeypatch):
    configure(monkeypatch, agent_url="http://127.0.0.1:5187")
    assert agent._unreachable(httpx.ConnectError("refused")).detail == "本機 AI 服務暫時無法連線；若已送出對話，請查詢原請求結果"


def test_status_reports_mode_reachability_and_the_same_database(monkeypatch, signed_in):
    configure(monkeypatch)
    transport(monkeypatch, lambda request: httpx.Response(200, json={"status": "ok", "database": IDENTITY}))
    status = signed_in.get("/api/v1/assistant/status").json()
    assert status["mode"] == "remote" and status["reachable"] and status["database_match"] is True
    assert TOKEN not in str(status) and "agent.example.test" == status["host"]
    transport(monkeypatch, lambda request: httpx.Response(200, json={"status": "ok", "database": "b" * 32}))
    assert signed_in.get("/api/v1/assistant/status").json()["database_match"] is False

    def down(request):
        raise httpx.ConnectError("refused", request=request)

    transport(monkeypatch, down)
    status = signed_in.get("/api/v1/assistant/status").json()
    assert status["reachable"] is False and status["code"] == "agent_unreachable"


def test_status_needs_a_signed_in_user():
    main.app.dependency_overrides.clear()
    assert TestClient(main.app).get("/api/v1/assistant/status").status_code == 401
