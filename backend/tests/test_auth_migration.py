import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
import unittest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url


class AuthMigrationTest(unittest.TestCase):
    @unittest.skipUnless(os.getenv("AUTH_MIGRATION_TEST_DATABASE_URL"), "需要獨立 auth migration 測試資料庫")
    def test_upgrade_downgrade_upgrade_preserves_accounts_and_seed(self):
        url = os.environ["AUTH_MIGRATION_TEST_DATABASE_URL"]
        self.assertTrue((make_url(url).database or "").endswith("_test"))
        root = Path(__file__).resolve().parent.parent
        env = {"PATH": os.defpath, "DATABASE_URL": url, "APP_ENV": "development", "VOCARE_SKIP_DOTENV": "1", "JWT_SECRET": token_urlsafe(64), "DEMO_MODE": "true"}
        def run(*args):
            result = subprocess.run([sys.executable, *args], cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        run("-m", "alembic", "upgrade", "20260911_0009")
        engine = create_engine(url)
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            sid = db.scalar(text("INSERT INTO seniors (name) VALUES ('保留長者') RETURNING id"))
            aid = db.scalar(text("INSERT INTO user_accounts (email,password_hash,role,senior_id) VALUES ('preserved@example.com','existing-hash','senior',:sid) RETURNING id"), {"sid": sid})
        # Current seed uses current models; run it only against the complete schema.
        run("-m", "alembic", "upgrade", "head")
        run("scripts/ensure_demo.py")
        run("scripts/ensure_demo.py")
        run("scripts/seed_demo.py")
        with engine.connect() as db:
            self.assertEqual(db.scalar(text("SELECT count(*) FROM senior_contacts")), 3)
            self.assertEqual(db.scalar(text("SELECT count(*) FROM user_accounts")), 3)
            self.assertFalse(db.scalar(text("SELECT email_verification_required FROM user_accounts WHERE id=:id"), {"id": aid}))
            self.assertFalse(db.scalar(text("SELECT email_verified FROM user_accounts WHERE id=:id"), {"id": aid}))
        # Explicit auth boundary, independent of later migrations.
        run("-m", "alembic", "downgrade", "20260913_0010")
        self.assertNotIn("purpose", [column["name"] for column in inspect(engine).get_columns("password_reset_tokens")])
        self.assertIn("call_records", inspect(engine).get_table_names())
        run("-m", "alembic", "upgrade", "20260913_0011")
        with engine.connect() as db:
            self.assertEqual(db.scalar(text("SELECT password_hash FROM user_accounts WHERE id=:id"), {"id": aid}), "existing-hash")
            self.assertEqual(db.scalar(text("SELECT count(*) FROM senior_contacts")), 3)
            self.assertEqual(db.scalar(text("SELECT version_num FROM alembic_version")), "20260913_0011")
