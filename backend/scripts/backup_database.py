"""Run from any directory: python backend/scripts/backup_database.py --help."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
import logging
import time
from uuid import uuid4
from app.config import settings
from app.http_controls import configure_logging
from app.observability import operation
from app.operations_backup import create_backup, list_backups, verify_backup, retention, restore_backup, restore_drill, backup_lock, OperationsError
from app.operations_cleanup import cleanup_security_data
from app.database import SessionLocal


def main():
    parser = argparse.ArgumentParser(description="VoCare backup, isolated restore, and security-data maintenance")
    parser.add_argument("action", nargs="?", default="backup", choices=["backup", "list", "verify", "restore", "drill", "retention", "cleanup", "schedule"])
    parser.add_argument("--output-directory", type=Path, default=Path(settings.backup_directory))
    parser.add_argument("--retention-count", type=int, default=settings.backup_retention_count)
    parser.add_argument("--retention-days", type=int, default=settings.backup_retention_days)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--target-test-db")
    parser.add_argument("--confirm-replace-test-db")
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--apply", action="store_true", help="Apply retention/security cleanup")
    policy.add_argument("--dry-run", action="store_true", help="Preview retention/security cleanup (default)")
    parser.add_argument("--security-retention-days", type=int, default=settings.security_retention_days)
    parser.add_argument("--interval-seconds", type=int, default=settings.backup_interval_seconds)
    args = parser.parse_args()
    configure_logging()
    try:
        def backup():
            with operation("backup"):
                return create_backup(database_url=settings.database_url, output_directory=args.output_directory, retention_count=args.retention_count, retention_days=args.retention_days)
        if args.action == "schedule":
            if args.interval_seconds < 60: parser.error("Interval must be at least 60 seconds")
            while True:
                backup()
                time.sleep(args.interval_seconds)
        elif args.action == "backup":
            backup()
        elif args.action == "list":
            for path, info in list_backups(args.output_directory): print(json.dumps({"file": path.name, "manifest": path.with_suffix('.manifest.json').name, "created_at": info["created_at"], "size_bytes": info["size_bytes"]}))
        elif args.action == "verify":
            if not args.archive: parser.error("--archive required")
            verify_backup(args.archive); print("Backup verified")
        elif args.action in {"restore", "drill"}:
            if not args.archive: parser.error("--archive required")
            with operation("restore"):
                if args.action == "drill": restore_drill(database_url=settings.database_url, archive=args.archive, target=args.target_test_db)
                else:
                    if not args.target_test_db: parser.error("--target-test-db required")
                    restore_backup(database_url=settings.database_url, archive=args.archive, target=args.target_test_db, confirm_replace=args.confirm_replace_test_db)
        elif args.action == "retention":
            with operation("backup_retention"), backup_lock(settings.database_url):
                selected = retention(args.output_directory, days=args.retention_days, count=args.retention_count, dry_run=not args.apply)
                print(json.dumps({"dry_run": not args.apply, "files": [p.name for p in selected]}))
        elif args.action == "cleanup":
            counts = cleanup_security_data(SessionLocal, retention_days=args.security_retention_days, dry_run=not args.apply)
            print(json.dumps({"dry_run": not args.apply, "counts": counts}))
    except Exception as error:
        reasons = {
            "Backup manifest, format, or checksum is invalid": "invalid_backup",
            "Target exists; exact --confirm-replace-test-db is required": "target_exists",
            "Another backup is already running": "backup_busy",
            "Another cleanup is running": "cleanup_busy",
            "PostgreSQL operation failed": "postgres_operation_failed",
            "Unsafe backup directory": "unsafe_directory",
        }
        code = reasons.get(str(error), "maintenance_failed") if isinstance(error, OperationsError) else "maintenance_failed"
        logging.getLogger("vocare.operations").error("maintenance_failed", extra={"operation_id": str(uuid4()), "failure_code": code})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
