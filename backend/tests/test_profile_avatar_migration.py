"""Validate avatar migration only against an isolated disposable PostgreSQL database."""
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


def test_profile_avatar_migration_upgrade_preserves_accounts_and_downgrades():
    value = os.getenv("TEST_DATABASE_URL")
    if not value:
        pytest.skip("TEST_DATABASE_URL is required")
    source = make_url(value)
    assert source.host in {"localhost", "127.0.0.1"} and (source.database or "").endswith("_test")
    name = "vocare_avatar_" + uuid4().hex + "_test"
    target = source.set(database=name)
    env = {**os.environ, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1", "DATABASE_URL": target.render_as_string(hide_password=False)}
    root = Path(__file__).resolve().parents[1]

    def migrate(action, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", action, revision], cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == 0, "isolated profile avatar migration failed"

    engine = None
    with psycopg.connect(source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade", "20261013_0017")
            engine = create_engine(target)
            with engine.begin() as db:
                sid = db.scalar(text("INSERT INTO seniors(name) VALUES ('synthetic') RETURNING id"))
                account = db.scalar(text("INSERT INTO user_accounts(email,password_hash,role,senior_id,email_verified) VALUES ('avatar@example.invalid','x','senior',:sid,true) RETURNING id"), {"sid": sid})
            migrate("upgrade", "head")
            inspector = inspect(engine)
            assert "profile_avatars" in inspector.get_table_names()
            assert {constraint["name"] for constraint in inspector.get_unique_constraints("profile_avatars")} == {"uq_profile_avatars_storage_key"}
            with engine.begin() as db:
                assert db.scalar(text("SELECT email FROM user_accounts WHERE id=:id"), {"id": account}) == "avatar@example.invalid"
                values = {"id": account, "key": "profile-avatars/1/one.png"}
                db.execute(text("INSERT INTO profile_avatars(account_id,storage_key,mime_type,size_bytes,width,height,sha256) VALUES (:id,:key,'image/png',10,10,10,repeat('a',64))"), values)
                with pytest.raises(IntegrityError), db.begin_nested():
                    second = db.scalar(text("INSERT INTO seniors(name) VALUES ('second') RETURNING id"))
                    second_account = db.scalar(text("INSERT INTO user_accounts(email,password_hash,role,senior_id,email_verified) VALUES ('avatar2@example.invalid','x','senior',:sid,true) RETURNING id"), {"sid": second})
                    db.execute(text("INSERT INTO profile_avatars(account_id,storage_key,mime_type,size_bytes,width,height,sha256) VALUES (:id,:key,'image/png',10,10,10,repeat('b',64))"), {"id": second_account, "key": values["key"]})
            migrate("downgrade", "20261013_0017")
            assert "profile_avatars" not in inspect(engine).get_table_names()
            with engine.connect() as db:
                assert db.scalar(text("SELECT email FROM user_accounts WHERE id=:id"), {"id": account}) == "avatar@example.invalid"
        finally:
            if engine:
                engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
