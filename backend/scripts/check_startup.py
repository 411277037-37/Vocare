"""Read-only application startup gate; never migrates or prints driver errors."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check_startup():
    from app.security import validate_security_settings
    from app.database import check_schema_revision
    validate_security_settings()
    check_schema_revision()


if __name__ == '__main__':
    try:
        check_startup()
    except Exception:
        print('Startup refused: configuration / DATABASE_URL / ALEMBIC_REVISION', file=sys.stderr)
        raise SystemExit(1) from None
