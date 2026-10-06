"""Read-only shared development database connectivity and schema verification."""
from __future__ import annotations

import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.database import (  # noqa: E402
    check_database,
    check_schema_revision,
    create_database_engine,
)
from app.security import validate_security_settings  # noqa: E402


def verify() -> None:
    if settings.app_env != "shared-dev":
        raise RuntimeError("APP_ENV 必須設為 shared-dev")
    validate_security_settings()
    database_engine = create_database_engine(settings.database_url)
    try:
        check_database(database_engine)
        check_schema_revision(database_engine)
    finally:
        database_engine.dispose()


def main() -> int:
    try:
        verify()
    except Exception:
        print(
            "Shared development database verification failed; "
            "check local credentials, TLS, access, and migration status.",
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "status": "passed",
                "database_health": "ready",
                "schema_revision": "current",
                "writes_performed": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
