from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.services import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
)


logger = logging.getLogger("vocare.http")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in ("request_id", "method", "path", "status_code", "duration_ms"):
            value = getattr(record, name, None)
            if value is not None:
                payload[name] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> None:
    root = logging.getLogger()
    root.setLevel(settings.log_level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    formatter: logging.Formatter
    if settings.log_format == "json":
        formatter = JsonFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] %(message)s"
        )
    for handler in root.handlers:
        handler.setFormatter(formatter)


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
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.max_request_body_bytes:
                return True
        except ValueError:
            return True

    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > settings.max_request_body_bytes:
            return True
        chunks.append(chunk)

    # BaseHTTPMiddleware's cached request will replay this bounded body to FastAPI.
    request._body = b"".join(chunks)
    return False


class RequestControlsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request.state.request_id = _request_id(request)
        started_at = time.perf_counter()
        if await _request_body_exceeds_limit(request):
            response = error_response(
                request,
                status_code=413,
                code="payload_too_large",
                message="請求內容超過允許大小",
            )
            self._set_headers(request, response)
            logger.info(
                "request_rejected",
                extra={
                    "request_id": request.state.request_id,
                    "method": request.method,
                    "path": request.url.path,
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
                "method": request.method,
                "path": request.url.path,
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
