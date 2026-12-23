"""Pure, fail-closed production policy. Errors contain field names, never values."""
import ipaddress
import re
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url


def weak_secret(value, minimum=32):
    return (len(value) < minimum or len(set(value)) < 10 or bool(re.fullmatch(r"(.{1,16})\1+", value)) or
            any(word in value.lower() for word in ("changeme", "secret", "development", "password", "example", "vocare_password", "local-demo-only-")))


def https_origin(value):
    try:
        url = urlsplit(value)
        return bool(url.scheme == "https" and url.hostname and not url.username and
                    not url.password and not url.query and not url.fragment and
                    url.path in {"", "/"} and not local_host(url.hostname))
    except ValueError:
        return False


def local_host(host):
    if not host or host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
        return address.is_loopback or address.is_unspecified
    except ValueError:
        return False


def validate_production_settings(s):
    if s.app_env != "production":
        return
    errors = set()
    def require(condition, key):
        if not condition:
            errors.add(key)
    require(not weak_secret(s.jwt_secret), "JWT_SECRET")
    require(not s.demo_mode, "DEMO_MODE")
    require(not s.password_reset_expose_token, "PASSWORD_RESET_EXPOSE_TOKEN")
    require(https_origin(s.public_frontend_url), "PUBLIC_APP_URL")
    require(https_origin(s.public_api_url), "PUBLIC_API_URL")
    require(bool(s.allowed_origins) and all(https_origin(x) and "*" not in x for x in s.allowed_origins), "ALLOWED_ORIGINS")
    require(s.public_frontend_url.rstrip("/") in s.allowed_origins, "ALLOWED_ORIGINS")
    require(bool(s.allowed_hosts) and all(re.fullmatch(r"[A-Za-z0-9.-]+", x) and "*" not in x for x in s.allowed_hosts), "TRUSTED_HOSTS")
    try:
        require(urlsplit(s.public_api_url).hostname in s.allowed_hosts, "TRUSTED_HOSTS")
    except ValueError:
        errors.add("PUBLIC_API_URL")
    proxies = s.forwarded_allow_ips.split(",")
    try:
        require(bool(proxies) and all(ipaddress.ip_network(x.strip(), strict=False).prefixlen > 0 for x in proxies), "FORWARDED_ALLOW_IPS")
    except ValueError:
        errors.add("FORWARDED_ALLOW_IPS")
    for key, value in (
        ("DATABASE_URL", s.database_url),
        ("MIGRATION_DATABASE_URL", s.migration_database_url),
    ):
        try:
            db = make_url(value)
            require(db.drivername.startswith("postgresql") and not local_host(db.host) and bool(db.username), key)
            require(not weak_secret(db.password or "", 20), key)
            require(bool(db.database) and not re.search(r"(^|[_-])(test|ci|demo)([_-]|$)", db.database or "", re.I) and db.database not in {"postgres", "template0", "template1"}, key)
            require(set(db.query).issubset({"sslmode", "sslrootcert", "sslcert", "sslkey", "channel_binding"}), key)
            require(db.query.get("sslmode") in {"require", "verify-ca", "verify-full"}, key)
        except Exception:
            errors.add(key)
    require(s.database_pool_size > 0, "DATABASE_POOL_SIZE")
    require(s.database_max_overflow >= 0, "DATABASE_MAX_OVERFLOW")
    require(s.database_pool_timeout_seconds > 0, "DATABASE_POOL_TIMEOUT_SECONDS")
    require(s.database_connect_timeout_seconds > 0, "DATABASE_CONNECT_TIMEOUT_SECONDS")
    require(s.refresh_cookie_secure, "REFRESH_COOKIE_SECURE")
    require(s.refresh_cookie_samesite in {"strict", "lax", "none"}, "REFRESH_COOKIE_SAMESITE")
    require(s.refresh_cookie_path in {"/api/v1", "/api/v1/auth"}, "REFRESH_COOKIE_PATH")
    if s.refresh_cookie_domain:
        try:
            host = urlsplit(s.public_api_url).hostname or ""
            require(s.refresh_cookie_domain == host and "." in host, "REFRESH_COOKIE_DOMAIN")
        except ValueError:
            errors.add("REFRESH_COOKIE_DOMAIN")
    require(not s.metrics_enabled or not weak_secret(s.metrics_token), "METRICS_TOKEN")
    # Account verification/recovery is required, so production SMTP is required.
    require(bool(s.smtp_host) and not local_host(s.smtp_host) and "mailpit" not in s.smtp_host.lower(), "SMTP_HOST")
    require(bool(s.smtp_username), "SMTP_USERNAME")
    require(bool(s.smtp_password), "SMTP_PASSWORD")
    require(s.smtp_tls and s.smtp_port in {587, 2525}, "SMTP_TLS/SMTP_PORT")
    # local@domain, where the domain has a dot that is neither its first nor its last character.
    smtp_from = re.fullmatch(r"[^\s@]+@([^\s@]+)", s.smtp_from)
    smtp_from_valid = bool(smtp_from) and "." in smtp_from.group(1)[1:-1]
    require(smtp_from_valid and not re.search(r"(?:^test@)|(?:@example\.)|(?:\.(?:test|invalid|localhost)$)", s.smtp_from, re.I), "SMTP_FROM")
    require(bool(s.openai_api_key), "OPENAI_API_KEY")
    require(s.hsts_enabled, "HSTS_ENABLED")
    require(s.memory_storage_backend in {"disabled", "s3"}, "MEMORY_STORAGE_BACKEND")
    if s.memory_storage_backend == "s3":
        require(bool(s.memory_s3_bucket), "MEMORY_S3_BUCKET")
        if s.memory_s3_endpoint_url:
            try:
                endpoint = urlsplit(s.memory_s3_endpoint_url)
                require(endpoint.scheme == "https" and bool(endpoint.hostname), "MEMORY_S3_ENDPOINT_URL")
            except ValueError:
                errors.add("MEMORY_S3_ENDPOINT_URL")
        require(bool(s.memory_s3_access_key_id) == bool(s.memory_s3_secret_access_key), "MEMORY_S3_ACCESS_KEY_ID/MEMORY_S3_SECRET_ACCESS_KEY")
    if s.sentry_dsn:
        try:
            sentry_endpoint(s.sentry_dsn)
        except ValueError:
            errors.add("SENTRY_DSN")
    if s.error_tracking_dsn:
        try:
            url = urlsplit(s.error_tracking_dsn)
            require(url.scheme == "https" and bool(url.hostname) and not url.username and not url.fragment, "ERROR_TRACKING_DSN")
        except ValueError:
            errors.add("ERROR_TRACKING_DSN")
    if errors:
        raise RuntimeError("Invalid production configuration: " + ", ".join(sorted(errors)))


def sentry_endpoint(dsn):
    url = urlsplit(dsn)
    if (url.scheme != "https" or not url.hostname or url.password or url.query or url.fragment
            or not re.fullmatch(r"[a-zA-Z0-9]+", url.username or "")
            or not re.fullmatch(r"/[0-9]+", url.path)):
        raise ValueError("SENTRY_DSN")
    host = url.hostname + (":" + str(url.port) if url.port else "")
    return "https://" + host + "/api" + url.path + "/store/", url.username
