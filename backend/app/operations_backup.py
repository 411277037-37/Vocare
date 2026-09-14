"""PostgreSQL custom archives; destructive operations are restricted to test DBs."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from uuid import uuid4

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

BACKUP_LOCK = 80401001
NAME = re.compile(r"^vocare-\d{8}T\d{12}Z-[0-9a-f]{8}\.dump$")
TEST_DB = re.compile(r"^[a-z][a-z0-9_]{0,55}_test$")
PROJECT = Path(__file__).resolve().parents[2]


class OperationsError(RuntimeError):
    pass


def connection_options(url):
    parsed = make_url(url)
    if not parsed.drivername.startswith("postgresql") or not parsed.database:
        raise OperationsError("PostgreSQL database configuration required")
    result = dict(host=parsed.host or "127.0.0.1", port=parsed.port or 5432, user=parsed.username or "", dbname=parsed.database, connect_timeout=5)
    if parsed.password: result["password"] = parsed.password
    for key in ("sslmode", "sslrootcert"):
        if key in parsed.query: result[key] = parsed.query[key]
    return result


def postgres_environment(url, database=None):
    options = connection_options(url)
    result = {"PATH": os.environ.get("PATH", os.defpath)}
    for key, value in options.items():
        result["PG" + {"dbname": "DATABASE", "connect_timeout": "CONNECT_TIMEOUT"}.get(key, key.upper())] = str(value)
    if database: result["PGDATABASE"] = database
    return result


def run_tool(name, args, *, environment=None):
    executable = shutil.which(name)
    if not executable: raise OperationsError("PostgreSQL client tools are unavailable")
    try:
        return subprocess.run([executable, *args], env=environment, check=True, capture_output=True, timeout=3600)
    except (OSError, subprocess.SubprocessError):
        # stderr may contain object names or credentials. Never propagate it.
        raise OperationsError("PostgreSQL operation failed") from None


def safe_directory(directory):
    path = Path(directory)
    if "$" in str(path) or "~" in str(path) or path.is_symlink():
        raise OperationsError("Unsafe backup directory")
    resolved = path.resolve()
    if resolved in {Path("/"), Path.home().resolve(), PROJECT, PROJECT / "backend"}:
        raise OperationsError("Unsafe backup directory")
    return resolved


def checksum(path):
    digest = sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""): digest.update(block)
    return digest.hexdigest()


def manifest_path(path):
    return Path(path).with_suffix(".manifest.json")


def verify_backup(path):
    path = Path(path)
    meta = manifest_path(path)
    if not NAME.fullmatch(path.name) or path.is_symlink() or meta.is_symlink():
        raise OperationsError("Invalid backup name or symbolic link")
    try:
        info = json.loads(meta.read_text())
        if info["format"] != "postgresql-custom" or info["filename"] != path.name or not info["alembic_revision"]:
            raise ValueError()
        created = datetime.fromisoformat(info["created_at"])
        if created.utcoffset() != timedelta(0): raise ValueError()
        if not re.fullmatch(r"[0-9a-f]{64}", info["sha256"]): raise ValueError()
        if not isinstance(info["size_bytes"], int) or isinstance(info["size_bytes"], bool): raise ValueError()
        if not isinstance(info.get("database_name"), str) or not isinstance(info.get("postgresql_version"), str): raise ValueError()
        if not isinstance(info.get("table_counts"), dict) or any(not isinstance(n, int) or isinstance(n, bool) or n < 0 for n in info["table_counts"].values()): raise ValueError()
        if path.stat().st_size <= 0 or path.stat().st_size != info["size_bytes"] or checksum(path) != info["sha256"]:
            raise ValueError()
        with path.open("rb") as source:
            if source.read(5) != b"PGDMP": raise ValueError()
        run_tool("pg_restore", ["--list", str(path)])
    except (OSError, ValueError, KeyError, TypeError):
        raise OperationsError("Backup manifest, format, or checksum is invalid") from None
    return info


def list_backups(directory):
    directory = safe_directory(directory)
    return [(path, verify_backup(path)) for path in sorted(directory.glob("vocare-*.dump")) if NAME.fullmatch(path.name) and not path.is_symlink() and manifest_path(path).is_file()]


def retention(directory, *, days=30, count=14, dry_run=True, now=None):
    if days < 1 or count < 1: raise OperationsError("Retention settings must be positive")
    directory = safe_directory(directory)
    rows = sorted(list_backups(directory), key=lambda pair: pair[1]["created_at"], reverse=True)
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    selected = [path for index, (path, meta) in enumerate(rows) if index >= count or datetime.fromisoformat(meta["created_at"]) < cutoff]
    if not dry_run:
        for path in selected:
            # Never follow links or remove anything outside this directory.
            if path.parent != directory or path.is_symlink() or manifest_path(path).is_symlink():
                raise OperationsError("Unsafe retention target")
            path.unlink()
            manifest_path(path).unlink()
    return selected


@contextmanager
def backup_lock(url):
    with psycopg.connect(**connection_options(url), autocommit=True) as connection:
        if not connection.execute("SELECT pg_try_advisory_lock(%s)", (BACKUP_LOCK,)).fetchone()[0]:
            raise OperationsError("Another backup is already running")
        try: yield connection
        finally: connection.execute("SELECT pg_advisory_unlock(%s)", (BACKUP_LOCK,))


def create_backup(*, database_url, output_directory, retention_count=14, retention_days=30, timestamp=None):
    from app.models import Base
    from app.config import settings
    if retention_days < 1 or retention_count < 1:
        raise OperationsError("Retention settings must be positive")
    directory = safe_directory(output_directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    now = timestamp or datetime.now(timezone.utc)
    filename = f"vocare-{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}.dump"
    final = directory / filename
    partial = directory / ("." + filename + ".partial")
    meta = manifest_path(final)
    partial_meta = directory / ("." + meta.name + ".partial")
    published = False
    with backup_lock(database_url) as connection:
        try:
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                snapshot = connection.execute("SELECT pg_export_snapshot()").fetchone()[0]
                revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                counts = {name: connection.execute(sql.SQL("SELECT count(*) FROM {}") .format(sql.Identifier(name))).fetchone()[0] for name in sorted(Base.metadata.tables)}
                info = {"created_at": now.astimezone(timezone.utc).isoformat(), "database_name": connection.info.dbname, "postgresql_version": connection.execute("SHOW server_version").fetchone()[0], "alembic_revision": revision, "application_version": settings.app_version, "filename": filename, "format": "postgresql-custom", "table_counts": counts}
                run_tool("pg_dump", ["--format=custom", "--no-owner", "--no-privileges", "--snapshot", snapshot, "--file", str(partial)], environment=postgres_environment(database_url))
            if not partial.is_file() or partial.stat().st_size == 0: raise OperationsError("Empty backup")
            run_tool("pg_restore", ["--list", str(partial)])
            partial.chmod(0o600)
            info.update(size_bytes=partial.stat().st_size, sha256=checksum(partial))
            with partial.open("rb") as handle: os.fsync(handle.fileno())
            with partial_meta.open("x") as handle:
                json.dump(info, handle, ensure_ascii=False, indent=2)
                handle.flush(); os.fsync(handle.fileno())
            partial_meta.chmod(0o600)
            if final.exists() or meta.exists(): raise OperationsError("Backup name already exists")
            os.replace(partial, final); published = True
            os.replace(partial_meta, meta)
            verify_backup(final)
        except Exception:
            partial.unlink(missing_ok=True); partial_meta.unlink(missing_ok=True)
            if published:
                final.unlink(missing_ok=True); meta.unlink(missing_ok=True)
            raise
        # Retention failure must never remove the newly verified recovery copy.
        retention(directory, days=retention_days, count=retention_count, dry_run=False, now=now)
    return final


def safe_test_target(database_url, target, manifest=None):
    if not TEST_DB.fullmatch(target) or target == make_url(database_url).database or (manifest and target == manifest["database_name"]):
        raise OperationsError("Restore target must be a different explicitly named test database")


def _admin(database_url):
    return psycopg.connect(**{**connection_options(database_url), "dbname": "postgres"}, autocommit=True)


def drop_test_database(database_url, target):
    safe_test_target(database_url, target)
    with _admin(database_url) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(target)))


def restore_backup(*, database_url, archive, target, confirm_replace=None):
    from app.models import Base
    info = verify_backup(archive)
    safe_test_target(database_url, target, info)
    created = False
    with _admin(database_url) as admin:
        if not admin.execute("SELECT pg_try_advisory_lock(hashtext(%s))", ("vocare-restore-" + target,)).fetchone()[0]:
            raise OperationsError("Restore target is busy")
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (target,)).fetchone()
        if exists and confirm_replace != target:
            raise OperationsError("Target exists; exact --confirm-replace-test-db is required")
        if exists:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(target)))
        try:
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(target))); created = True
            run_tool("pg_restore", ["--exit-on-error", "--single-transaction", "--no-owner", "--no-privileges", "--dbname", target, str(archive)], environment=postgres_environment(database_url, target))
            with psycopg.connect(**{**connection_options(database_url), "dbname": target}) as restored:
                restored.execute("SELECT 1")
                if restored.execute("SELECT version_num FROM alembic_version").fetchone()[0] != info["alembic_revision"]:
                    raise OperationsError("Restored revision mismatch")
                for name in Base.metadata.tables:
                    count = restored.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(name))).fetchone()[0]
                    if count != info["table_counts"].get(name): raise OperationsError("Restored table count mismatch")
                if restored.execute("SELECT count(*) FROM pg_constraint WHERE contype='f' AND NOT convalidated").fetchone()[0]:
                    raise OperationsError("Unvalidated foreign keys")
        except Exception:
            if created: admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(target)))
            raise
    return info


def restore_drill(*, database_url, archive, target=None):
    target = target or f"vocare_restore_{uuid4().hex[:12]}_test"
    # restore_backup refuses pre-existing targets and cleans up its own failures.
    result = restore_backup(database_url=database_url, archive=archive, target=target)
    try: return result
    finally: drop_test_database(database_url, target)
