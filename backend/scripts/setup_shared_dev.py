"""Safely configure a developer workstation for the shared Neon database."""
from __future__ import annotations

import getpass
import os
import re
import secrets
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = BACKEND_ROOT / ".env"
DEFAULT_ENV_TEMPLATE_PATH = BACKEND_ROOT / ".env.example"
LOCAL_DATABASE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "postgres", "db"})
RESERVED_DATABASES = frozenset({"postgres", "template0", "template1"})
RUNTIME_ROLE = "vocare_app"


def validate_runtime_database_url(value: str) -> str:
    """Validate a shared-dev runtime URL without including it in any error."""
    candidate = value.strip()
    try:
        parsed = urlsplit(candidate)
        username = unquote(parsed.username or "")
        database = unquote(parsed.path.lstrip("/"))
        host = (parsed.hostname or "").lower()
        query = parse_qs(parsed.query, keep_blank_values=True)
        sslmode = query.get("sslmode", [""])[-1]
        pooled_host = (
            host.endswith(".neon.tech")
            and host.split(".", 1)[0].endswith("-pooler")
        )
        valid = (
            parsed.scheme in {"postgresql", "postgresql+psycopg"}
            and bool(parsed.password)
            and bool(host)
            and host not in LOCAL_DATABASE_HOSTS
            and bool(database)
            and database.lower() not in RESERVED_DATABASES
            and not database.lower().endswith("_test")
            and sslmode in {"require", "verify-ca", "verify-full"}
            and pooled_host
            and username == RUNTIME_ROLE
        )
    except (TypeError, ValueError):
        valid = False
        username = ""

    if username == "neondb_owner":
        raise ValueError("請使用 vocare_app runtime role，不可使用 migration owner")
    if not valid:
        raise ValueError(
            "DATABASE_URL 必須是 vocare_app 使用的 Neon pooled TLS PostgreSQL URL，"
            "且不可指向本機、保留資料庫或 _test 資料庫"
        )
    return candidate


def _unquote_env_value(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        return stripped[1:-1]
    return stripped


def _read_env(path: Path) -> tuple[list[str], dict[str, str]]:
    if not path.exists():
        return [], {}
    lines = path.read_text(encoding="utf-8").splitlines()
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        values[key.strip()] = _unquote_env_value(raw_value)
    return lines, values


def _strong_jwt_secret(value: str) -> bool:
    if (
        len(value) < 32
        or len(set(value)) < 10
        or bool(re.fullmatch(r"(.{1,16})\1+", value))
    ):
        return False
    lowered = value.lower()
    return not any(
        marker in lowered
        for marker in (
            "changeme",
            "development",
            "example",
            "local-demo-only",
            "password",
            "secret",
        )
    )


def _updated_lines(lines: list[str], updates: dict[str, str]) -> list[str]:
    remaining = dict(updates)
    output: list[str] = []
    seen: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                if key not in seen:
                    output.append(f"{key}={updates[key]}")
                    seen.add(key)
                    remaining.pop(key, None)
                continue
        output.append(line)
    if remaining and output and output[-1] != "":
        output.append("")
    output.extend(f"{key}={value}" for key, value in remaining.items())
    return output


def configure_shared_dev(
    database_url: str,
    env_path: Path = DEFAULT_ENV_PATH,
    template_path: Path = DEFAULT_ENV_TEMPLATE_PATH,
) -> bool:
    """Write shared-dev settings and return whether a new JWT secret was made."""
    validated_url = validate_runtime_database_url(database_url)
    env_path = Path(env_path)
    template_path = Path(template_path)
    if env_path.exists():
        source_path = env_path
    else:
        if not template_path.exists():
            raise OSError("shared-dev environment template unavailable")
        source_path = template_path
    lines, values = _read_env(source_path)
    existing_jwt = values.get("JWT_SECRET", "")
    generated_jwt = not _strong_jwt_secret(existing_jwt)
    jwt_secret = secrets.token_urlsafe(48) if generated_jwt else existing_jwt

    updates = {
        "APP_ENV": "shared-dev",
        "DATABASE_URL": validated_url,
        "DEMO_MODE": "false",
        "PASSWORD_RESET_EXPOSE_TOKEN": "false",
        "JWT_SECRET": jwt_secret,
    }
    env_path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(_updated_lines(lines, updates)).rstrip("\n") + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".env.shared-dev.", dir=env_path.parent, text=True
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, env_path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return generated_jwt


def main() -> int:
    try:
        database_url = getpass.getpass("請貼上專案負責人提供的 Neon runtime DATABASE_URL：")
        generated_jwt = configure_shared_dev(database_url)
    except (OSError, UnicodeError, ValueError):
        print("Shared-dev 設定失敗：請確認 URL、runtime role、pooled endpoint 與 TLS 設定。")
        return 1
    print("Shared-dev 設定已安全寫入 backend/.env。")
    if generated_jwt:
        print("已產生本機 JWT_SECRET（內容不會顯示）。")
    else:
        print("已保留現有合格 JWT_SECRET。")
    print("未執行 migration、seed、reset 或任何資料庫寫入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
