from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import settings


def _postgres_environment(database_url: str) -> dict[str, str]:
    url = make_url(database_url)
    if not url.drivername.startswith("postgresql") or not url.database:
        raise RuntimeError("備份只支援包含資料庫名稱的 PostgreSQL DATABASE_URL")
    environment = os.environ.copy()
    environment.update(
        {
            "PGHOST": url.host or "127.0.0.1",
            "PGPORT": str(url.port or 5432),
            "PGUSER": url.username or "",
            "PGDATABASE": url.database,
        }
    )
    if url.password:
        environment["PGPASSWORD"] = url.password
    sslmode = url.query.get("sslmode")
    if sslmode:
        environment["PGSSLMODE"] = sslmode
    return environment


def _rotate_backups(output_directory: Path, retention_count: int) -> list[Path]:
    backups = sorted(
        output_directory.glob("vocare-*.dump"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed: list[Path] = []
    for old_backup in backups[retention_count:]:
        old_backup.unlink()
        removed.append(old_backup)
    return removed


def create_backup(
    *,
    database_url: str,
    output_directory: Path,
    retention_count: int,
    timestamp: datetime | None = None,
) -> Path:
    if retention_count < 1:
        raise RuntimeError("retention_count 必須大於 0")
    pg_dump = shutil.which("pg_dump")
    pg_restore = shutil.which("pg_restore")
    if not pg_dump or not pg_restore:
        raise RuntimeError("找不到 pg_dump 或 pg_restore，請先安裝 PostgreSQL client")

    output_directory.mkdir(parents=True, exist_ok=True)
    output_directory.chmod(0o700)
    now = timestamp or datetime.now(timezone.utc)
    filename = f"vocare-{now.strftime('%Y%m%dT%H%M%SZ')}.dump"
    final_path = output_directory / filename
    partial_path = output_directory / f".{filename}.partial"
    environment = _postgres_environment(database_url)

    try:
        subprocess.run(
            [
                pg_dump,
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                "--file",
                str(partial_path),
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [pg_restore, "--list", str(partial_path)],
            check=True,
            capture_output=True,
            text=True,
        )
        if not partial_path.exists() or partial_path.stat().st_size == 0:
            raise RuntimeError("pg_dump 未產生有效備份檔")
        partial_path.chmod(0o600)
        os.replace(partial_path, final_path)
        _rotate_backups(output_directory, retention_count)
        return final_path
    except Exception:
        partial_path.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="建立並驗證 VoCare PostgreSQL 備份")
    parser.add_argument(
        "--output-directory",
        type=Path,
        default=Path(settings.backup_directory),
    )
    parser.add_argument(
        "--retention-count",
        type=int,
        default=settings.backup_retention_count,
    )
    arguments = parser.parse_args()
    backup_path = create_backup(
        database_url=settings.database_url,
        output_directory=arguments.output_directory,
        retention_count=arguments.retention_count,
    )
    print(f"Backup created: {backup_path}")


if __name__ == "__main__":
    main()
