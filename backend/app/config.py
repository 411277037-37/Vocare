from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROFILE_AVATAR_MAX_MIB = 8
PROFILE_AVATAR_MAX_BYTES = PROFILE_AVATAR_MAX_MIB * 1024 * 1024


def _load_dotenv() -> None:
    """Load a small .env file without adding another dependency."""
    if os.getenv("APP_ENV") in {"production", "test"} or os.getenv("VOCARE_SKIP_DOTENV") == "1":
        return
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


def _secret(name: str, default: str = "") -> str:
    value, filename = os.getenv(name, ""), os.getenv(name + "_FILE", "")
    if value and filename:
        raise RuntimeError(name + ": choose environment or container secret")
    if filename:
        try:
            path = Path(filename)
            if not path.is_absolute() or path.stat().st_size > 65536:
                raise ValueError()
            value = path.read_text().strip()
        except (OSError, ValueError, UnicodeError):
            raise RuntimeError(name + ": container secret unavailable") from None
    return value or default


def _database_url(
    name: str = "DATABASE_URL",
    default: str = "postgresql+psycopg://vocare_user:vocare_password@127.0.0.1:5432/vocare",
) -> str:
    value = _secret(
        name,
        default,
    )
    if value.startswith("postgres://"):
        return value.replace("postgres://", "postgresql+psycopg://", 1)
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    return value


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: str) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        raise RuntimeError(name + ": integer required") from None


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
    migration_database_url: str = _database_url("MIGRATION_DATABASE_URL", database_url)
    app_timezone: str = os.getenv("APP_TIMEZONE", "Asia/Taipei")
    allowed_origins: tuple[str, ...] = _env_csv(
        "ALLOWED_ORIGINS", "http://localhost:5173"
    )
    allowed_hosts: tuple[str, ...] = _env_csv(
        "TRUSTED_HOSTS", os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
    )
    api_docs_enabled: bool = _env_bool(
        "API_DOCS_ENABLED", "false" if os.getenv("APP_ENV") == "production" else "true"
    )
    hsts_enabled: bool = _env_bool(
        "HSTS_ENABLED", "true" if os.getenv("APP_ENV") == "production" else "false"
    )
    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()
    log_format: str = os.getenv("LOG_FORMAT", "json").lower()
    max_request_body_bytes: int = _env_int("MAX_REQUEST_BODY_BYTES", str(1024 * 1024))
    database_pool_size: int = _env_int("DATABASE_POOL_SIZE", "5")
    database_max_overflow: int = _env_int("DATABASE_MAX_OVERFLOW", "10")
    database_pool_timeout_seconds: int = _env_int("DATABASE_POOL_TIMEOUT_SECONDS", "10")
    database_pool_recycle_seconds: int = _env_int("DATABASE_POOL_RECYCLE_SECONDS", "1800")
    jwt_secret: str = _secret("JWT_SECRET")
    demo_mode: bool = _env_bool("DEMO_MODE", "false")
    login_failure_limit: int = _env_int("LOGIN_FAILURE_LIMIT", "5")
    auth_window_minutes: int = _env_int("AUTH_WINDOW_MINUTES", "15")
    login_request_limit: int = _env_int("LOGIN_REQUEST_LIMIT", "60")
    registration_limit: int = _env_int("REGISTRATION_LIMIT", "20")
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = _env_int("SMTP_PORT", "587")
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = _secret("SMTP_PASSWORD")
    smtp_from: str = os.getenv("SMTP_FROM", "")
    smtp_tls: bool = _env_bool("SMTP_TLS", "true")
    # APP_PUBLIC_URL: the address other devices (an iPhone scanning the Apple 健康 QR) use to reach this front end.
    public_frontend_url: str = os.getenv("APP_PUBLIC_URL") or os.getenv("PUBLIC_APP_URL") or os.getenv("PUBLIC_FRONTEND_URL", "http://localhost:5173")
    public_api_url: str = os.getenv("PUBLIC_API_URL", "")
    # The iCloud link of the prebuilt VoCare Health Sync Shortcut (no personal data in it); shown as an install QR.
    apple_health_shortcut_url: str = os.getenv("APPLE_HEALTH_SHORTCUT_URL", "")
    forwarded_allow_ips: str = os.getenv("FORWARDED_ALLOW_IPS", "" if os.getenv("APP_ENV") == "production" else "127.0.0.1")
    database_connect_timeout_seconds: int = _env_int("DATABASE_CONNECT_TIMEOUT_SECONDS", "5")
    refresh_cookie_secure: bool = _env_bool("REFRESH_COOKIE_SECURE", "true" if os.getenv("APP_ENV") in {"production", "staging"} else "false")
    refresh_cookie_samesite: str = os.getenv("REFRESH_COOKIE_SAMESITE", "strict").lower()
    refresh_cookie_path: str = os.getenv("REFRESH_COOKIE_PATH", "/api/v1/auth")
    refresh_cookie_domain: str = os.getenv("REFRESH_COOKIE_DOMAIN", "")
    sentry_dsn: str = _secret("SENTRY_DSN")
    email_verification_expire_minutes: int = _env_int("EMAIL_VERIFICATION_EXPIRE_MINUTES", "60")
    account_email_limit: int = _env_int("ACCOUNT_EMAIL_LIMIT", "3")
    account_email_source_limit: int = _env_int("ACCOUNT_EMAIL_SOURCE_LIMIT", "20")
    refresh_cookie_name: str = "vocare_refresh"
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    jwt_issuer: str = os.getenv("JWT_ISSUER", "vocare-backend")
    jwt_audience: str = os.getenv("JWT_AUDIENCE", "vocare-frontend")
    access_token_expire_minutes: int = _env_int("ACCESS_TOKEN_EXPIRE_MINUTES", "15")
    refresh_token_expire_days: int = _env_int("REFRESH_TOKEN_EXPIRE_DAYS", "7")
    # A refresh token rotated away this recently is a race between tabs or a reload, not a stolen copy.
    refresh_reuse_grace_seconds: int = _env_int("REFRESH_REUSE_GRACE_SECONDS", "10")
    password_reset_token_expire_minutes: int = _env_int("PASSWORD_RESET_TOKEN_EXPIRE_MINUTES", "30")
    password_reset_expose_token: bool = _env_bool(
        "PASSWORD_RESET_EXPOSE_TOKEN", "false"
    )
    reminder_missed_after_minutes: int = _env_int("REMINDER_MISSED_AFTER_MINUTES", "30")
    reminder_snooze_minutes: int = _env_int("REMINDER_SNOOZE_MINUTES", "10")
    reminder_scan_interval_seconds: int = _env_int("REMINDER_SCAN_INTERVAL_SECONDS", "60")
    access_log_dedupe_seconds: int = _env_int("ACCESS_LOG_DEDUPE_SECONDS", "300")
    metrics_enabled: bool = _env_bool("METRICS_ENABLED", "false")
    metrics_token: str = _secret("METRICS_TOKEN")
    error_tracking_dsn: str = _secret("ERROR_TRACKING_DSN")
    backup_retention_days: int = _env_int("BACKUP_RETENTION_DAYS", "30")
    backup_interval_seconds: int = _env_int("BACKUP_INTERVAL_SECONDS", "86400")
    security_retention_days: int = _env_int("SECURITY_RETENTION_DAYS", "30")
    backup_directory: str = os.getenv("BACKUP_DIRECTORY", "backups")
    backup_retention_count: int = _env_int("BACKUP_RETENTION_COUNT", "14")
    assistant_provider: str = os.getenv("VOCARE_ASSISTANT_PROVIDER", "openai")
    agent_url: str = os.getenv("VOCARE_AGENT_URL", "http://127.0.0.1:5187").rstrip("/")
    agent_token: str = _secret("VOCARE_AGENT_TOKEN")
    openai_api_key: str = _secret("OPENAI_API_KEY")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    openai_vision_model: str = os.getenv("OPENAI_VISION_MODEL", "gpt-6-astra")
    openai_chat_model: str = os.getenv("OPENAI_CHAT_MODEL", "gpt-6-astra")
    persona_agent_enabled: bool = _env_bool("VOCARE_PERSONA_AGENT_ENABLED", "false")
    persona_agent_adaptive_profiles: bool = _env_bool("VOCARE_PERSONA_AGENT_ADAPTIVE_PROFILES", "true")
    persona_agent_demo_seconds: int = _env_int("VOCARE_PERSONA_AGENT_DEMO_SECONDS", "0")
    reply_preview_enabled: bool = _env_bool("VOCARE_REPLY_PREVIEW_ENABLED", "false")
    reply_preview_model: str = os.getenv("VOCARE_REPLY_PREVIEW_MODEL", "")
    reply_preview_recent: int = _env_int("VOCARE_REPLY_PREVIEW_RECENT", "20")
    reply_preview_examples: int = _env_int("VOCARE_REPLY_PREVIEW_EXAMPLES", "5")
    reply_preview_search: int = _env_int("VOCARE_REPLY_PREVIEW_SEARCH", "250")
    medication_draft_enabled: bool = _env_bool("VOCARE_MEDICATION_DRAFT_ENABLED")
    medication_submit_enabled: bool = _env_bool("VOCARE_MEDICATION_SUBMIT_ENABLED")
    prescription_pickup_enabled: bool = _env_bool("VOCARE_PRESCRIPTION_PICKUP_ENABLED")
    # Days the de-identified raw OCR text stays in recognition history (0 = never stored, max 30).
    medication_ocr_raw_retention_days: int = _env_int("VOCARE_MEDICATION_OCR_RAW_RETENTION_DAYS", "7")
    medication_draft_python: str = os.getenv("VOCARE_MEDICATION_DRAFT_PYTHON", "")
    medication_draft_det_model: str = os.getenv("VOCARE_MEDICATION_DRAFT_DET_MODEL", "")
    medication_draft_rec_model: str = os.getenv("VOCARE_MEDICATION_DRAFT_REC_MODEL", "")
    medication_scan_max_image_bytes: int = _env_int("MEDICATION_SCAN_MAX_IMAGE_BYTES", str(5 * 1024 * 1024))
    memory_storage_backend: str = os.getenv(
        "MEMORY_STORAGE_BACKEND",
        "local" if os.getenv("APP_ENV", "development") in {"development", "test"} else "disabled",
    ).strip().lower()
    memory_storage_local_dir: str = os.getenv("MEMORY_STORAGE_LOCAL_DIR", str(PROJECT_ROOT / ".memory-data"))
    memory_image_max_bytes: int = _env_int("MEMORY_IMAGE_MAX_BYTES", "15728640")
    memory_image_max_pixels: int = _env_int("MEMORY_IMAGE_MAX_PIXELS", "25000000")
    memory_image_max_dimension: int = _env_int("MEMORY_IMAGE_MAX_DIMENSION", "2560")
    memory_s3_bucket: str = os.getenv("MEMORY_S3_BUCKET", "").strip()
    memory_s3_region: str = os.getenv("MEMORY_S3_REGION", "").strip()
    memory_s3_endpoint_url: str = os.getenv("MEMORY_S3_ENDPOINT_URL", "").strip()
    memory_s3_force_path_style: bool = _env_bool("MEMORY_S3_FORCE_PATH_STYLE", "false")
    memory_s3_access_key_id: str = _secret("MEMORY_S3_ACCESS_KEY_ID")
    memory_s3_secret_access_key: str = _secret("MEMORY_S3_SECRET_ACCESS_KEY")


settings = Settings()
from app.production import validate_production_settings
validate_production_settings(settings)
