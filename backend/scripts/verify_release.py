from __future__ import annotations

import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402


EXPECTED_VERSION = "1.0.0"
EXPECTED_PATHS = 44
EXPECTED_OPERATIONS = 49
EXPECTED_TABLES = 16
EXPECTED_MIGRATION_HEAD = "20260807_0005"


def verify_release() -> list[str]:
    errors: list[str] = []
    schema = app.openapi()
    operations = [
        operation
        for path in schema["paths"].values()
        for method, operation in path.items()
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    ]
    operation_ids = [operation.get("operationId") for operation in operations]

    if settings.app_version != EXPECTED_VERSION or app.version != EXPECTED_VERSION:
        errors.append("應用程式版本不是 1.0.0")
    if len(schema["paths"]) != EXPECTED_PATHS:
        errors.append(f"OpenAPI 路徑應為 {EXPECTED_PATHS} 條")
    if len(operations) != EXPECTED_OPERATIONS:
        errors.append(f"OpenAPI 操作應為 {EXPECTED_OPERATIONS} 項")
    if any(operation_id is None for operation_id in operation_ids):
        errors.append("每項 OpenAPI 操作都必須有 operationId")
    elif len(operation_ids) != len(set(operation_ids)):
        errors.append("OpenAPI operationId 不可重複")
    if len(Base.metadata.tables) != EXPECTED_TABLES:
        errors.append(f"SQLAlchemy 業務資料表應為 {EXPECTED_TABLES} 張")

    alembic_config = Config(PROJECT_ROOT / "alembic.ini")
    alembic_config.set_main_option(
        "script_location", str(PROJECT_ROOT / "alembic")
    )
    heads = ScriptDirectory.from_config(alembic_config).get_heads()
    if heads != [EXPECTED_MIGRATION_HEAD]:
        errors.append(f"Alembic head 應為 {EXPECTED_MIGRATION_HEAD}")

    required_documents = (
        PROJECT_ROOT / "README.md",
        PROJECT_ROOT / "CHANGELOG.md",
        PROJECT_ROOT / "docs" / "API.md",
        PROJECT_ROOT / "docs" / "AUTHORIZATION.md",
        PROJECT_ROOT / "docs" / "DATABASE.md",
        PROJECT_ROOT / "docs" / "DEPLOYMENT.md",
        PROJECT_ROOT / "docs" / "HANDOFF.md",
    )
    for document in required_documents:
        if not document.is_file():
            errors.append(f"缺少文件：{document.relative_to(PROJECT_ROOT)}")

    return errors


def main() -> None:
    errors = verify_release()
    if errors:
        for error in errors:
            print(f"[FAIL] {error}")
        raise SystemExit(1)

    print(
        "[OK] VoCare Backend v1.0.0："
        "44 條路徑、49 項操作、16 張資料表、Alembic head 20260807_0005"
    )


if __name__ == "__main__":
    main()
