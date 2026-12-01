"""FastAPI gateway to the authenticated VoCare Agent.

Local mode (the original): the Agent runs on this computer (VOCARE_AGENT_URL on 127.0.0.1/localhost).
Remote mode (2026-12-01): VOCARE_AGENT_URL names a shared Agent server, reached only over HTTPS with its own
service token. The Agent reads and writes this deployment's PostgreSQL directly (reminders, photos, its
vocare_agent schema under row-level security), so a remote Agent must use the SAME database as this backend.
Every request carries this database's identity and the Agent refuses one from another database (HTTP 412):
otherwise senior 1 of two different deployments would share memories, and reminders would land elsewhere.
Failures are explicit errors with their own codes; nothing falls back to made-up answers.
"""
from __future__ import annotations

import hashlib
import ssl
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from app.config import settings

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_identity: dict[str, str | None] = {}


class AgentServiceError(HTTPException):
    """An Agent failure with a stable error code (shown as error.code) and a message the page can show."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(status_code, message)
        self.error_code = code


def agent_mode() -> str:
    return "local" if (urlparse(settings.agent_url).hostname or "") in LOOPBACK_HOSTS else "remote"


def agent_host() -> str:
    url = urlparse(settings.agent_url)
    return url.hostname + (f":{url.port}" if url.port else "") if url.hostname else settings.agent_url


def configuration_problem() -> str | None:
    """Why the Agent cannot be used with these settings, in words for the page; None when it can."""
    if settings.assistant_provider != "agent":
        return "尚未啟用 Agent 整合服務"
    if len(settings.agent_token) < 32:
        return "Agent 服務金鑰未設定（VOCARE_AGENT_TOKEN 至少 32 個字元）"
    url = urlparse(settings.agent_url)
    if url.scheme not in {"http", "https"} or not url.hostname:
        return "VOCARE_AGENT_URL 格式不正確"
    if agent_mode() == "remote" and url.scheme != "https" and not settings.agent_allow_http:
        return "遠端 Agent 必須使用 HTTPS（VOCARE_AGENT_URL 要以 https:// 開頭）"
    if settings.agent_ca_file and not Path(settings.agent_ca_file).is_file():
        return "找不到 VOCARE_AGENT_CA_FILE 指定的憑證檔"
    return None


def database_identity() -> str | None:
    """This backend's database: a hash of the cluster's system identifier and the database name (no secrets).
    The Agent computes the same from its own connection; equal values mean one and the same database."""
    if "value" not in _identity:
        try:
            from sqlalchemy import text
            from app.database import engine
            with engine.connect() as connection:
                system, name = connection.execute(text(
                    "SELECT system_identifier::text, current_database() FROM pg_control_system()")).one()
            _identity["value"] = hashlib.sha256(f"{system}:{name}".encode()).hexdigest()[:32]
        except Exception:  # noqa: BLE001 - e.g. a role that may not read pg_control_system(); the Agent decides
            _identity["value"] = None
    return _identity["value"]


def _verify():
    return settings.agent_ca_file or True


def _timeout():
    return httpx.Timeout(settings.agent_timeout_seconds, connect=settings.agent_connect_timeout_seconds)


def _caused_by_tls(exc: BaseException) -> bool:
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(exc):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _unreachable(exc: Exception) -> AgentServiceError:
    if agent_mode() == "local":
        return AgentServiceError(503, "agent_unreachable", "本機 AI 服務暫時無法連線；若已送出對話，請查詢原請求結果")
    if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
        return AgentServiceError(503, "agent_timeout",
                                 f"遠端 AI 服務（{agent_host()}）太久沒有回應；若已送出對話，請查詢原請求結果")
    if isinstance(exc, httpx.ConnectError) and _caused_by_tls(exc):
        return AgentServiceError(503, "agent_tls_failed",
                                 f"遠端 AI 服務（{agent_host()}）的 HTTPS 憑證無法驗證，已停止連線；請確認 VOCARE_AGENT_CA_FILE")
    return AgentServiceError(503, "agent_unreachable",
                             f"連不上遠端 AI 服務（{agent_host()}）。請確認網路與 Agent 主機；其他功能仍可使用")


async def agent_request(path, *, method="POST", content_type=None, **kwargs):
    problem = configuration_problem()
    if problem:
        raise AgentServiceError(503, "agent_not_configured", problem)
    headers = {"Authorization": "Bearer " + settings.agent_token}
    identity = database_identity()
    if identity:
        headers["X-VoCare-Database"] = identity
    if content_type:
        headers["Content-Type"] = content_type
    try:
        # Never retry: an interrupted response can follow a committed tool action.
        async with httpx.AsyncClient(timeout=_timeout(), trust_env=False, verify=_verify()) as client:
            response = await client.request(method, settings.agent_url + path, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        raise _unreachable(exc) from None
    if not response.is_success:
        if response.status_code == 401:
            raise AgentServiceError(503, "agent_auth_failed",
                                    "AI 服務拒絕這台伺服器的服務金鑰（可能已撤銷或填錯）；其他功能仍可使用")
        if response.status_code == 412:
            raise AgentServiceError(503, "agent_database_mismatch",
                                    "AI 服務使用的是另一個資料庫，為保護長者資料已停止連線；請改用與 Agent 相同的資料庫")
        code = response.status_code if response.status_code in {400, 404, 409, 413, 422} else 503
        messages = {400: "錄音內容或格式不正確，請重新錄製",
                    404: "找不到這張照片，可能已經刪除" if path == "/respond" else "找不到這次回覆",
                    409: "這次操作結果尚未確認，請查詢原請求", 413: "錄音超過 8 MB",
                    422: "請求欄位不正確"}
        default = "本機 AI 服務暫時無法完成，仍可使用其他功能" if agent_mode() == "local" else \
            f"遠端 AI 服務（{agent_host()}）暫時無法完成，仍可使用其他功能"
        raise HTTPException(code, messages.get(code, default))
    return response


async def agent_json(path, payload=None, *, method="POST", params=None):
    response = await agent_request(path, method=method, json=payload, params=params)
    return response.json()


async def agent_status() -> dict:
    """Mode, reachability and database match, for the page and for check scripts; never raises."""
    status = {"mode": agent_mode(), "host": agent_host(), "configured": False, "reachable": False,
              "database_match": None, "latency_ms": None, "message": ""}
    problem = configuration_problem()
    if problem:
        status["message"] = problem
        return status
    status["configured"] = True
    started = time.monotonic()
    try:
        health = (await agent_request("/health", method="GET")).json()
    except AgentServiceError as exc:
        status["message"], status["code"] = exc.detail, exc.error_code
        return status
    except HTTPException as exc:
        status["message"] = exc.detail
        return status
    status["latency_ms"] = round((time.monotonic() - started) * 1000)
    status["reachable"] = True
    status["rag_corpus"] = health.get("rag_corpus")  # which 衛教 corpus answers (v7.1 / v8), docs/HEALTH_RAG.md
    mine, theirs = database_identity(), health.get("database")
    status["database_match"] = None if not (mine and theirs) else mine == theirs
    status["message"] = "AI 服務正常" if status["database_match"] is not False else "AI 服務使用的是另一個資料庫"
    return status
