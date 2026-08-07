from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.backup_database import create_backup


class DatabaseBackupTest(unittest.TestCase):
    def test_backup_is_verified_private_and_rotated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_directory = Path(directory)
            oldest = output_directory / "vocare-20260101T000000Z.dump"
            newer = output_directory / "vocare-20260102T000000Z.dump"
            oldest.write_bytes(b"oldest")
            newer.write_bytes(b"newer")
            os.utime(oldest, (1, 1))
            os.utime(newer, (2, 2))

            def fake_run(command, **_):
                if "--file" in command:
                    Path(command[command.index("--file") + 1]).write_bytes(b"backup")
                return None

            with patch("scripts.backup_database.shutil.which") as which, patch(
                "scripts.backup_database.subprocess.run", side_effect=fake_run
            ) as run:
                which.side_effect = lambda name: f"/usr/bin/{name}"
                backup = create_backup(
                    database_url=(
                        "postgresql+psycopg://vocare_user:secret@db:5432/vocare"
                    ),
                    output_directory=output_directory,
                    retention_count=2,
                    timestamp=datetime(2026, 8, 7, 1, 2, 3, tzinfo=timezone.utc),
                )

            self.assertEqual(backup.name, "vocare-20260807T010203Z.dump")
            self.assertEqual(backup.read_bytes(), b"backup")
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertFalse(oldest.exists())
            self.assertTrue(newer.exists())
            self.assertEqual(run.call_count, 2)
            pg_dump_environment = run.call_args_list[0].kwargs["env"]
            self.assertEqual(pg_dump_environment["PGHOST"], "db")
            self.assertEqual(pg_dump_environment["PGPASSWORD"], "secret")

    def test_failed_backup_removes_partial_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_directory = Path(directory)
            with patch(
                "scripts.backup_database.shutil.which", return_value="/usr/bin/tool"
            ), patch(
                "scripts.backup_database.subprocess.run",
                side_effect=RuntimeError("pg_dump failed"),
            ):
                with self.assertRaises(RuntimeError):
                    create_backup(
                        database_url="postgresql+psycopg://user:pass@db/vocare",
                        output_directory=output_directory,
                        retention_count=2,
                        timestamp=datetime(2026, 8, 7, tzinfo=timezone.utc),
                    )
            self.assertEqual(list(output_directory.glob("*.partial")), [])


if __name__ == "__main__":
    unittest.main()
