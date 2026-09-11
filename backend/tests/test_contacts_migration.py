"""Run against a dedicated disposable database, never the application database."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url


class ContactsMigrationTest(unittest.TestCase):
    @unittest.skipUnless(os.getenv("MIGRATION_TEST_DATABASE_URL"), "需要獨立 migration 測試資料庫")
    def test_upgrade_downgrade_upgrade_preserves_users_and_seed(self):
        url = os.environ["MIGRATION_TEST_DATABASE_URL"]
        if not (make_url(url).database or "").endswith("_test"):
            self.fail("Migration 必須使用獨立 _test 資料庫")
        root = Path(__file__).resolve().parent.parent
        env = {"PATH": os.defpath, "DATABASE_URL": url, "APP_ENV": "development"}
        def run(*args):
            result = subprocess.run([sys.executable, *args], cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, "Migration/setup command failed: " + result.stderr)
        run("-m", "alembic", "upgrade", "20260908_0008")
        engine = create_engine(url)
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            senior_id = conn.scalar(text("INSERT INTO seniors (name) VALUES ('保留的既有長者') RETURNING id"))
            account_id = conn.scalar(text("INSERT INTO user_accounts (email,password_hash,role,senior_id) VALUES ('preserved@example.com','not-a-login-hash','senior',:sid) RETURNING id"), {"sid": senior_id})
        run("-m", "alembic", "upgrade", "head")
        self.assertTrue({"senior_contacts", "call_records"}.issubset(inspect(engine).get_table_names()))
        run("scripts/ensure_demo.py")
        run("scripts/ensure_demo.py")
        run("scripts/seed_demo.py")
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM senior_contacts")), 3)
            self.assertEqual(conn.scalar(text("SELECT count(*) FROM user_accounts")), 3)
        run("-m", "alembic", "downgrade", "-1")
        self.assertNotIn("call_records", inspect(engine).get_table_names())
        run("-m", "alembic", "upgrade", "head")
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT email FROM user_accounts WHERE id=:id"), {"id": account_id}), "preserved@example.com")
            self.assertEqual(conn.scalar(text("SELECT name FROM seniors WHERE id=:id"), {"id": senior_id}), "保留的既有長者")
            self.assertEqual(conn.scalar(text("SELECT version_num FROM alembic_version")), "20260911_0009")
