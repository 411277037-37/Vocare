from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import jwt
from pwdlib import PasswordHash
from sqlalchemy.engine import make_url

from app.config import settings


password_hash = PasswordHash.recommended()


class InvalidTokenError(Exception):
    pass


def validate_security_settings(candidate=None) -> None:
    current = candidate or settings
    from app.production import local_host, validate_production_settings, weak_secret
    validate_production_settings(current)
    if current.app_env not in {"local", "development", "shared-dev", "test", "staging", "production"}:
        raise RuntimeError("APP_ENV 必須是 development、shared-dev、test、staging 或 production")
    if not current.database_url.startswith("postgresql+"):
        raise RuntimeError("DATABASE_URL 必須使用 PostgreSQL")
    if current.jwt_algorithm != "HS256":
        raise RuntimeError("目前 JWT_ALGORITHM 只允許 HS256")
    if "*" in current.allowed_origins:
        raise RuntimeError("Cookie 登入不可使用萬用 CORS origin")
    if current.app_env in {"shared-dev", "staging", "production"} and current.demo_mode:
        raise RuntimeError("共享或正式環境不可開啟 DEMO_MODE")
    if current.app_env == "shared-dev" and weak_secret(current.jwt_secret):
        raise RuntimeError("shared-dev 不可沿用範例 JWT_SECRET")
    if current.app_env == "shared-dev":
        for key, value in (
            ("DATABASE_URL", current.database_url),
            ("MIGRATION_DATABASE_URL", current.migration_database_url),
        ):
            try:
                database_url = make_url(value)
                valid = (
                    database_url.get_backend_name() == "postgresql"
                    and not local_host(database_url.host)
                    and bool(database_url.username)
                    and bool(database_url.database)
                    and not (database_url.database or "").endswith("_test")
                    and database_url.database
                    not in {"postgres", "template0", "template1"}
                    and database_url.query.get("sslmode")
                    in {"require", "verify-ca", "verify-full"}
                )
            except Exception:
                valid = False
            if not valid:
                raise RuntimeError(f"shared-dev {key} 必須是遠端 TLS PostgreSQL")
    if min(current.login_failure_limit, current.auth_window_minutes, current.registration_limit, current.login_request_limit) < 1:
        raise RuntimeError("登入防護設定必須大於零")
    if len(current.jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET 至少需要 32 個字元")
    if (
        current.app_env not in {"local", "development", "test"}
        and current.jwt_secret.startswith("development-only-")
    ):
        raise RuntimeError("正式環境不可沿用範例 JWT_SECRET")
    if current.access_token_expire_minutes < 1:
        raise RuntimeError("ACCESS_TOKEN_EXPIRE_MINUTES 必須大於 0")
    if current.refresh_token_expire_days < 1:
        raise RuntimeError("REFRESH_TOKEN_EXPIRE_DAYS 必須大於 0")
    if current.password_reset_token_expire_minutes < 5:
        raise RuntimeError("PASSWORD_RESET_TOKEN_EXPIRE_MINUTES 至少需要 5 分鐘")
    if (
        current.app_env not in {"local", "development", "test"}
        and current.password_reset_expose_token
    ):
        raise RuntimeError("正式環境不可在 API 回傳密碼重設 Token")
    if not current.allowed_hosts:
        raise RuntimeError("ALLOWED_HOSTS 至少要設定一個主機")
    deployed_environment = current.app_env in {"staging", "production"}
    if deployed_environment and "*" in current.allowed_hosts:
        raise RuntimeError("部署環境的 ALLOWED_HOSTS 不可使用萬用字元")
    if deployed_environment:
        invalid_origins = [
            origin
            for origin in current.allowed_origins
            if origin == "*" or not origin.startswith("https://")
        ]
        if invalid_origins:
            raise RuntimeError("部署環境的 ALLOWED_ORIGINS 必須使用明確的 HTTPS 網址")
    if current.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise RuntimeError("LOG_LEVEL 設定無效")
    if current.log_format not in {"json", "text"}:
        raise RuntimeError("LOG_FORMAT 必須是 json 或 text")
    if current.max_request_body_bytes < 1024:
        raise RuntimeError("MAX_REQUEST_BODY_BYTES 至少需要 1024")
    if current.database_pool_size < 1:
        raise RuntimeError("DATABASE_POOL_SIZE 必須大於 0")
    if current.database_max_overflow < 0:
        raise RuntimeError("DATABASE_MAX_OVERFLOW 不可小於 0")
    if current.database_pool_timeout_seconds < 1:
        raise RuntimeError("DATABASE_POOL_TIMEOUT_SECONDS 必須大於 0")
    if current.database_pool_recycle_seconds < 30:
        raise RuntimeError("DATABASE_POOL_RECYCLE_SECONDS 至少需要 30")
    if current.backup_retention_count < 1:
        raise RuntimeError("BACKUP_RETENTION_COUNT 必須大於 0")


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, encoded_hash: str) -> bool:
    return password_hash.verify(password, encoded_hash)


def create_access_token(
    *, account_id: int, role: str, profile_id: int, session_id: str
) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    expires_in = settings.access_token_expire_minutes * 60
    payload = {
        "sub": str(account_id),
        "role": role,
        "profile_id": profile_id,
        "sid": session_id,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "jti": str(uuid4()),
        "type": "access",
    }
    return (
        jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm),
        expires_in,
    )


def decode_access_token(token: str) -> dict[str, object]:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["sub", "role", "profile_id", "sid", "iat", "exp", "iss", "aud", "jti", "type"]},
        )
        account_id = int(payload["sub"])
        profile_id = int(payload["profile_id"])
        role = payload["role"]
        session_id = str(payload["sid"])
        if (
            payload["type"] != "access"
            or not isinstance(payload["jti"], str)
            or account_id < 1
            or profile_id < 1
            or role not in {"senior", "family"}
            or len(session_id) != 36
        ):
            raise ValueError("invalid identity claims")
        return {
            "account_id": account_id,
            "profile_id": profile_id,
            "role": role,
            "session_id": session_id,
        }
    except (jwt.PyJWTError, KeyError, TypeError, ValueError) as exc:
        raise InvalidTokenError("登入憑證無效或已過期") from exc


def create_refresh_token() -> str:
    return token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def create_password_reset_token() -> str:
    return token_urlsafe(48)


def hash_password_reset_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()
