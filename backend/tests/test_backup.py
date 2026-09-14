from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app.operations_backup import checksum, manifest_path, verify_backup, retention, safe_directory, safe_test_target, OperationsError, postgres_environment


def fixture(directory, date):
    path = Path(directory) / f"vocare-{date}T000000000000Z-12345678.dump"
    path.write_bytes(b"PGDMPfixture")
    manifest_path(path).write_text(json.dumps({"format": "postgresql-custom", "filename": path.name, "created_at": f"{date[:4]}-{date[4:6]}-{date[6:]}T00:00:00+00:00", "alembic_revision": "20260913_0011", "database_name": "fixture_test", "postgresql_version": "17", "table_counts": {}, "size_bytes": path.stat().st_size, "sha256": checksum(path)}))
    return path


class DatabaseBackupTest(unittest.TestCase):
    def test_backup_is_verified_private_and_rotated(self):
        with tempfile.TemporaryDirectory() as directory, patch("app.operations_backup.run_tool"):
            old = fixture(directory, "20260101")
            new = fixture(directory, "20260102")
            unrelated = Path(directory) / "personal.dump"; unrelated.write_bytes(b"keep")
            selected = retention(directory, days=365, count=1, dry_run=True, now=datetime(2026, 1, 3, tzinfo=timezone.utc))
            self.assertEqual(selected, [old.resolve()]); self.assertTrue(old.exists())
            retention(directory, days=365, count=1, dry_run=False, now=datetime(2026, 1, 3, tzinfo=timezone.utc))
            self.assertFalse(old.exists()); self.assertFalse(manifest_path(old).exists())
            self.assertTrue(new.exists()); self.assertTrue(unrelated.exists())

    def test_checksum_mismatch_and_missing_manifest_fail(self):
        with tempfile.TemporaryDirectory() as directory, patch("app.operations_backup.run_tool") as run:
            archive = fixture(directory, "20260101")
            verify_backup(archive)
            archive.write_bytes(b"tampered")
            with self.assertRaises(OperationsError): verify_backup(archive)
            manifest_path(archive).unlink()
            with self.assertRaises(OperationsError): verify_backup(archive)
            self.assertEqual(run.call_count, 1)

    def test_unsafe_paths_and_restore_names_are_rejected(self):
        from app.operations_backup import PROJECT
        for path in ["/", Path.home(), PROJECT, "$BACKUP_DIR", "~/backups"]:
            with self.assertRaises(OperationsError): safe_directory(path)
        for name in ["vocare", "postgres", "../evil_test", "source_test", "x_test;DROP DATABASE foo"]:
            with self.assertRaises(OperationsError): safe_test_target("postgresql://user@localhost/source_test", name)

    def test_password_is_only_in_child_environment(self):
        environment = postgres_environment("postgresql://user:fixture-password@localhost/source_test")
        self.assertEqual(environment["PGPASSWORD"], "fixture-password")
        self.assertNotIn("JWT_SECRET", environment)
