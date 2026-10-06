"""Explicit release job; one advisory lock across all migration runners."""
from pathlib import Path
import subprocess
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def migrate():
    from app.config import settings
    from app.security import validate_security_settings
    from app.operations_backup import connection_options
    import psycopg
    validate_security_settings()
    with psycopg.connect(
        **connection_options(settings.migration_database_url), autocommit=True
    ) as connection:
        if not connection.execute("SELECT pg_try_advisory_lock(80401003)").fetchone()[0]:
            raise RuntimeError("Migration release job busy")
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True)


if __name__ == "__main__":
    try:
        migrate()
    except Exception:
        print("Migration release job failed; inspect configuration and migration compatibility", file=sys.stderr)
        raise SystemExit(1) from None
