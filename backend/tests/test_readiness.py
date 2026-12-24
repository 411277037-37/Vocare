"""/health/ready reads the migration files once, yet still checks the database on every probe."""
import unittest
from unittest.mock import patch

from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import database, main
from app.models import Base


class ReadinessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = database.engine
        Base.metadata.drop_all(cls.engine)
        Base.metadata.create_all(cls.engine)
        with cls.engine.begin() as db:
            db.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(32) PRIMARY KEY)"))

    @classmethod
    def tearDownClass(cls):
        with cls.engine.begin() as db:
            db.execute(text("DROP TABLE alembic_version"))
        Base.metadata.drop_all(cls.engine)

    def setUp(self):
        database.required_schema_heads.cache_clear()
        self._set_revision(database.required_schema_heads()[0])
        self.client = TestClient(main.app)

    def _set_revision(self, value):
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM alembic_version"))
            db.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": value})

    def test_migration_files_are_read_once(self):
        database.required_schema_heads.cache_clear()
        with patch.object(ScriptDirectory, "from_config", wraps=ScriptDirectory.from_config) as read:
            for _ in range(3):
                self.assertEqual(self.client.get("/health/ready").status_code, 200)
        self.assertEqual(read.call_count, 1)

    def test_wrong_revision_is_detected_after_a_successful_probe(self):
        self.assertEqual(self.client.get("/health/ready").status_code, 200)
        self._set_revision("old_revision")
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "migration_not_current")

    def test_missing_table_is_detected_after_a_successful_probe(self):
        self.assertEqual(self.client.get("/health/ready").status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("ALTER TABLE call_records RENAME TO call_records_moved"))
        try:
            self.assertEqual(self.client.get("/health/ready").status_code, 503)
        finally:
            with self.engine.begin() as db:
                db.execute(text("ALTER TABLE call_records_moved RENAME TO call_records"))

    def test_live_probe_does_not_touch_the_database(self):
        with patch.object(main, "check_database", side_effect=AssertionError("must not be called")):
            self.assertEqual(self.client.get("/health/live").status_code, 200)
