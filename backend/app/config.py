from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Load a small .env file without adding another dependency."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return

    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def _database_url() -> str:
    value = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://vocare_user:vocare_password@127.0.0.1:5432/vocare",
    )
    if value.startswith("postgres://"):
        return value.replace("postgres://", "postgresql+psycopg://", 1)
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    return value


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _env_csv(name: str, default: str) -> tuple[str, ...]:
    return tuple(
        item.strip() for item in os.getenv(name, default).split(",") if item.strip()
    )


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "VoCare Backend")
    app_env: str = os.getenv("APP_ENV", "development")
    app_version: str = "1.0.0"
    database_url: str = _database_url()
    app_timezone: str = os.getenv("APP_TIMEZONE", "Asia/Taipei")
    allowed_origins: tuple[str, ...] = _env_csv(
        "ALLOWED_ORIGINS", "http://localhost:5173"
    )
    allowed_hosts: tuple[str, ...] = _env_csv(
        "ALLOWED_HOSTS", "localhost,127.0.0.1,testserver"
    )
    api_docs_enabled: bool = _env_bool(
        "API_DOCS_ENABLED", "false" if os.getenv("APP_ENV") == "production" else "true"
    )
    hsts_enabled: bool = _env_bool(
        "HSTS_ENABLED", "true" if os.getenv("APP_ENV") == "production" else "false"
    )
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    log_format: str = os.getenv("LOG_FORMAT", "json").lower()
    max_request_body_bytes: int = int(
        os.getenv("MAX_REQUEST_BODY_BYTES", str(1024 * 1024))
    )
    database_pool_size: int = int(os.getenv("DATABASE_POOL_SIZE", "5"))
    database_max_overflow: int = int(os.getenv("DATABASE_MAX_OVERFLOW", "10"))
    database_pool_timeout_seconds: int = int(
        os.getenv("DATABASE_POOL_TIMEOUT_SECONDS", "10")
    )
    database_pool_recycle_seconds: int = int(
        os.getenv("DATABASE_POOL_RECYCLE_SECONDS", "1800")
    )
    jwt_secret: str = os.getenv("JWT_SECRET", "")
    demo_mode: bool = _env_bool("DEMO_MODE", "false")
    login_failure_limit: int = int(os.getenv("LOGIN_FAILURE_LIMIT", "5"))
    auth_window_minutes: int = int(os.getenv("AUTH_WINDOW_MINUTES", "15"))
    login_request_limit: int = int(os.getenv("LOGIN_REQUEST_LIMIT", "60"))
    registration_limit: int = int(os.getenv("REGISTRATION_LIMIT", "20"))
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from: str = os.getenv("SMTP_FROM", "")
    smtp_tls: bool = _env_bool("SMTP_TLS", "true")
    public_frontend_url: str = os.getenv("PUBLIC_FRONTEND_URL", "http://localhost:5173")
    email_verification_expire_minutes: int = int(os.getenv("EMAIL_VERIFICATION_EXPIRE_MINUTES", "60"))
    account_email_limit: int = int(os.getenv("ACCOUNT_EMAIL_LIMIT", "3"))
    account_email_source_limit: int = int(os.getenv("ACCOUNT_EMAIL_SOURCE_LIMIT", "20"))
    refresh_cookie_name: str = "vocare_refresh"
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    jwt_issuer: str = os.getenv("JWT_ISSUER", "vocare-backend")
    jwt_audience: str = os.getenv("JWT_AUDIENCE", "vocare-frontend")
    access_token_expire_minutes: int = int(
        os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15")
    )
    refresh_token_expire_days: int = int(
        os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7")
    )
    password_reset_token_expire_minutes: int = int(
        os.getenv("PASSWORD_RESET_TOKEN_EXPIRE_MINUTES", "30")
    )
    password_reset_expose_token: bool = _env_bool(
        "PASSWORD_RESET_EXPOSE_TOKEN", "false"
    )
    reminder_missed_after_minutes: int = int(
        os.getenv("REMINDER_MISSED_AFTER_MINUTES", "30")
    )
    reminder_snooze_minutes: int = int(os.getenv("REMINDER_SNOOZE_MINUTES", "10"))
    reminder_scan_interval_seconds: int = int(
        os.getenv("REMINDER_SCAN_INTERVAL_SECONDS", "60")
    )
    access_log_dedupe_seconds: int = int(
        os.getenv("ACCESS_LOG_DEDUPE_SECONDS", "300")
    )
    metrics_enabled: bool = _env_bool("METRICS_ENABLED", "false")
    metrics_token: str = os.getenv("METRICS_TOKEN", "")
    error_tracking_dsn: str = os.getenv("ERROR_TRACKING_DSN", "")
    backup_retention_days: int = int(os.getenv("BACKUP_RETENTION_DAYS", "30"))
    backup_interval_seconds: int = int(os.getenv("BACKUP_INTERVAL_SECONDS", "86400"))
    security_retention_days: int = int(os.getenv("SECURITY_RETENTION_DAYS", "30"))
    backup_directory: str = os.getenv("BACKUP_DIRECTORY", "backups")
    backup_retention_count: int = int(os.getenv("BACKUP_RETENTION_COUNT", "14"))
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    openai_vision_model: str = os.getenv("OPENAI_VISION_MODEL", "gpt-6-astra")
    openai_chat_model: str = os.getenv("OPENAI_CHAT_MODEL", "gpt-6-astra")
    medication_scan_max_image_bytes: int = int(
        os.getenv("MEDICATION_SCAN_MAX_IMAGE_BYTES", str(5 * 1024 * 1024))
    )


settings = Settings()
