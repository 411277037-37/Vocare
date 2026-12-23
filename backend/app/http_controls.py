from __future__ import annotations

import json
import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import PROFILE_AVATAR_MAX_BYTES, PROFILE_AVATAR_MAX_MIB, settings
from app.observability import http_requests, http_latency, http_inflight, report_error, current_operation
from app.services import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
)


logger = logging.getLogger("vocare.http")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
MEMORY_IMAGE_UPLOAD_PATTERN = re.compile(r"^/api/v1/memory-moments/[0-9]+/image$")
AVATAR_UPLOAD_PATH = "/api/v1/me/avatar"
# Health checks and metrics must still answer while the API sheds load.
OVERLOAD_EXEMPT_PATHS = frozenset({"/health", "/health/live", "/health/ready", "/metrics"})


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage() if record.name.startswith("vocare.") and re.fullmatch(r"[a-z_]{1,60}", record.getMessage()) else "runtime_event",
        }
        for name in ("request_id", "method", "route", "status_code", "duration_ms", "operation_id", "operation", "result", "counts", "failure_code"):
            value = getattr(record, name, None)
            if name == "operation_id" and value is None: value = current_operation.get()
            if value is not None:
                payload[name] = value
        return json.dumps(payload, ensure_ascii=False)


class ReadableFormatter(JsonFormatter):
    def format(self, record):
        fields = json.loads(super().format(record))
        return " ".join(f"{key}={value}" for key, value in fields.items())


def configure_logging() -> None:
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    formatter: logging.Formatter
    if settings.app_env == "production" or settings.log_format == "json":
        formatter = JsonFormatter()
    else:
        formatter = ReadableFormatter()
    for name in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(name).disabled = True
    for handler in root.handlers:
        handler.setFormatter(formatter)
    # Uvicorn installs non-propagating handlers before importing the app.
    # Apply the same allowlist there so startup exceptions cannot bypass it.
    for name in ("uvicorn", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)


def safe_method(request):
    return request.method if request.method in {"GET", "POST", "PATCH", "DELETE", "PUT", "OPTIONS", "HEAD"} else "OTHER"


def _request_id(request: Request) -> str:
    value = request.headers.get("X-Request-ID", "")
    if REQUEST_ID_PATTERN.fullmatch(value):
        return value
    return str(uuid4())


def error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, object]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", str(uuid4()))
    error: dict[str, object] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return JSONResponse(
        status_code=status_code,
        content={"detail": message, "error": error, "request_id": request_id},
        headers=headers,
    )


async def _request_body_exceeds_limit(request: Request) -> bool:
    """Enforce the limit even when Content-Length is absent or incorrect."""
    body_limit = 8 * 1024 * 1024 if request.url.path == "/api/v1/assistant/transcribe" else settings.max_request_body_bytes
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > body_limit:
                return True
        except ValueError:
            return True

    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > body_limit:
            return True
        chunks.append(chunk)

    # BaseHTTPMiddleware's cached request will replay this bounded body to FastAPI.
    request._body = b"".join(chunks)
    return False


class RequestControlsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, max_inflight: int | None = None) -> None:
        super().__init__(app)
        self.max_inflight = settings.max_inflight_requests if max_inflight is None else max_inflight
        self.inflight = 0

    def _overloaded(self, request: Request) -> bool:
        return (
            self.max_inflight > 0
            and self.inflight >= self.max_inflight
            and request.url.path not in OVERLOAD_EXEMPT_PATHS
        )

    async def dispatch(self, request: Request, call_next):
        started = time.perf_counter()
        code = 500
        if self._overloaded(request):
            # Answer at once instead of queueing work the client may abandon.
            request.state.request_id = _request_id(request)
            response = error_response(
                request,
                status_code=503,
                code="overloaded",
                message="伺服器目前忙碌，請稍後再試",
                headers={"Retry-After": "1"},
            )
            self._set_headers(request, response)
            logger.warning(
                "request_rejected",
                extra={
                    "request_id": request.state.request_id,
                    "method": safe_method(request),
                    "route": "__overloaded__",
                    "status_code": 503,
                },
            )
            http_requests.labels(safe_method(request), "__overloaded__", "503").inc()
            return response
        self.inflight += 1
        http_inflight.inc()
        try:
            response = await self._dispatch(request, call_next)
            code = response.status_code
            return response
        finally:
            method = safe_method(request)
            route = getattr(request.scope.get("route"), "path", "__unmatched__")
            http_requests.labels(method, route, str(code)).inc()
            http_latency.labels(method, route).observe(time.perf_counter() - started)
            http_inflight.dec()
            self.inflight -= 1

    async def _dispatch(self, request: Request, call_next):
        request.state.request_id = _request_id(request)
        started_at = time.perf_counter()
        is_memory_upload = request.method == "PUT" and bool(MEMORY_IMAGE_UPLOAD_PATTERN.fullmatch(request.url.path))
        is_avatar_upload = request.method == "PUT" and request.url.path == AVATAR_UPLOAD_PATH
        upload_limit = settings.memory_image_max_bytes if is_memory_upload else PROFILE_AVATAR_MAX_BYTES
        upload_length_exceeded = False
        if (is_memory_upload or is_avatar_upload) and request.headers.get("content-length"):
            try:
                upload_length_exceeded = int(request.headers["content-length"]) > upload_limit
            except ValueError:
                upload_length_exceeded = True
        if upload_length_exceeded or (not (is_memory_upload or is_avatar_upload) and await _request_body_exceeds_limit(request)):
            response = error_response(
                request,
                status_code=413,
                code="payload_too_large",
                message=f"頭貼圖片不可超過 {PROFILE_AVATAR_MAX_MIB} MiB" if is_avatar_upload else "請求內容超過允許大小",
            )
            self._set_headers(request, response)
            logger.info(
                "request_rejected",
                extra={
                    "request_id": request.state.request_id,
                    "method": safe_method(request),
                    "route": getattr(request.scope.get("route"), "path", "__unmatched__"),
                    "status_code": 413,
                    "duration_ms": round(
                        (time.perf_counter() - started_at) * 1000, 2
                    ),
                },
            )
            return response

        try:
            response = await call_next(request)
        except Exception:
            await asyncio.to_thread(report_error, "http", request.state.request_id)
            logger.error(
                "unhandled_exception",
                extra={"request_id": request.state.request_id},
            )
            response = error_response(
                request,
                status_code=500,
                code="internal_error",
                message="伺服器發生未預期錯誤",
            )
        self._set_headers(request, response)
        duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logger.info(
            "request_completed",
            extra={
                "request_id": request.state.request_id,
                "method": safe_method(request),
                "route": getattr(request.scope.get("route"), "path", "__unmatched__"),
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @staticmethod
    def _set_headers(request: Request, response) -> None:
        if request.url.path.startswith("/api/v1/auth/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if settings.hsts_enabled and request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )


def install_exception_handlers(app: FastAPI) -> None:
    service_errors = (
        (NotFoundError, 404, "not_found"),
        (ConflictError, 409, "conflict"),
        (AuthenticationError, 401, "unauthenticated"),
        (AuthorizationError, 403, "forbidden"),
    )
    for exception_type, status_code, code in service_errors:
        async def handler(request, exc, status_code=status_code, code=code):
            headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
            return error_response(
                request,
                status_code=status_code,
                code=code,
                message=str(exc),
                headers=headers,
            )

        app.add_exception_handler(exception_type, handler)

    async def http_exception_handler(request: Request, exc: HTTPException):
        message = exc.detail if isinstance(exc.detail, str) else "HTTP 請求失敗"
        code = {
            401: "unauthenticated",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
        }.get(exc.status_code, "http_error")
        return error_response(
            request,
            status_code=exc.status_code,
            code=code,
            message=message,
            details=(exc.detail if isinstance(exc.detail, list) else None),
            headers=exc.headers,
        )

    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ):
        details = [
            {
                "location": [str(part) for part in item.get("loc", ())],
                "message": item.get("msg", "輸入資料無效"),
                "type": item.get("type", "validation_error"),
            }
            for item in exc.errors()
        ]
        return error_response(
            request,
            status_code=422,
            code="validation_error",
            message="輸入資料驗證失敗",
            details=details,
        )

    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
