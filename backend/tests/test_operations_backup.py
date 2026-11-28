"""Integration drill runs only on the dedicated disposable operations database."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy.engine import make_url
import psycopg
from app.operations_backup import create_backup, restore_backup, restore_drill, verify_backup, backup_lock, connection_options, OperationsError, manifest_path, drop_test_database


@unittest.skipUnless(os.getenv("OPERATIONS_TEST_DATABASE_URL"), "Requires isolated operations database")
class OperationsBackupTest(unittest.TestCase):
    def test_full_backup_restore_checksums_locks_and_failed_publish(self):
        url = os.environ["OPERATIONS_TEST_DATABASE_URL"]
        if not (make_url(url).database or "").endswith("_test"): raise RuntimeError("Isolated database required")
        root = Path(__file__).resolve().parents[1]
        env = {**os.environ, "DATABASE_URL": url}
        process = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=root, env=env, capture_output=True)
        self.assertEqual(process.returncode, 0, "Migration failed")
        with psycopg.connect(**connection_options(url)) as db:
            db.execute("INSERT INTO seniors (name) VALUES ('備份演練長者')")
        with tempfile.TemporaryDirectory(prefix="vocare-operations-", dir=os.getenv("OPERATIONS_BACKUP_DIRECTORY")) as directory:
            archive = create_backup(database_url=url, output_directory=Path(directory))
            info = verify_backup(archive)
            self.assertEqual(info["alembic_revision"], "20261122_0023")
            self.assertGreater(info["table_counts"]["seniors"], 0)
            self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("password", manifest_path(archive).read_text().replace("password_reset_tokens", ""))
            # The operational CLI is usable from the project root, not only
            # through imports or a backend working directory.
            for action in [["list", "--output-directory", directory], ["verify", "--archive", str(archive)], ["retention", "--output-directory", directory, "--dry-run"], ["cleanup", "--dry-run"]]:
                command = subprocess.run([sys.executable, str(root / "scripts/backup_database.py"), *action], cwd=root.parent, env=env, capture_output=True)
                self.assertEqual(command.returncode, 0, "Operations CLI failed")
            # Same timestamp cannot overwrite the previous archive.
            second = create_backup(database_url=url, output_directory=Path(directory))
            self.assertNotEqual(archive, second)
            target = os.getenv("OPERATIONS_RESTORE_TEST_DB", "vocare_restore_test")
            restored = restore_drill(database_url=url, archive=archive, target=target)
            self.assertEqual(restored["table_counts"], info["table_counts"])
            with psycopg.connect(**{**connection_options(url), "dbname": "postgres"}, autocommit=True) as admin:
                self.assertIsNone(admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (target,)).fetchone())
            restore_backup(database_url=url, archive=archive, target=target)
            try:
                with self.assertRaises(OperationsError):
                    restore_backup(database_url=url, archive=archive, target=target)
                # Only an exact target-name confirmation permits replacement.
                restore_backup(database_url=url, archive=archive, target=target, confirm_replace=target)
            finally:
                drop_test_database(url, target)
            # Current source is protected even with a replace confirmation.
            with self.assertRaises(OperationsError):
                restore_backup(database_url=url, archive=archive, target=make_url(url).database, confirm_replace=make_url(url).database)
            with backup_lock(url):
                with self.assertRaises(OperationsError): create_backup(database_url=url, output_directory=Path(directory))
            before = set(Path(directory).iterdir())
            with patch("app.operations_backup.run_tool", side_effect=OperationsError("Failed")):
                with self.assertRaises(OperationsError): create_backup(database_url=url, output_directory=Path(directory))
            self.assertEqual(set(Path(directory).iterdir()), before)
            with patch("app.operations_backup.retention", side_effect=OperationsError("Retention failed")):
                with self.assertRaises(OperationsError):
                    create_backup(database_url=url, output_directory=Path(directory))
            retained = set(Path(directory).resolve().glob("*.dump")) - {archive, second}
            self.assertEqual(len(retained), 1)
            verify_backup(retained.pop())
            archive.write_bytes(b"corrupted")
            with self.assertRaises(OperationsError): restore_drill(database_url=url, archive=archive, target=target)
