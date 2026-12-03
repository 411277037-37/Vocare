"""Run the new migration only on an isolated disposable PostgreSQL database."""
import os, subprocess, sys
from pathlib import Path
from uuid import uuid4
import psycopg
from psycopg import sql
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


def test_memory_migration_upgrade_constraints_and_downgrade():
    value = os.getenv("TEST_DATABASE_URL")
    if not value: pytest.skip("TEST_DATABASE_URL is required")
    source = make_url(value)
    assert source.host in {"localhost", "127.0.0.1"} and (source.database or "").endswith("_test")
    name = "vocare_memory_" + uuid4().hex + "_test"; target = source.set(database=name)
    env = {**os.environ, "APP_ENV":"test", "VOCARE_SKIP_DOTENV":"1", "DATABASE_URL":target.render_as_string(hide_password=False)}
    root = Path(__file__).resolve().parents[1]
    def migrate(action, revision):
        result=subprocess.run([sys.executable,"-m","alembic",action,revision],cwd=root,env=env,capture_output=True,text=True)
        assert result.returncode == 0, "isolated memory migration failed"
    engine=None
    with psycopg.connect(source.set(drivername="postgresql",database="postgres").render_as_string(hide_password=False),autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade","20261004_0016"); engine=create_engine(target)
            with engine.begin() as db:
                sid=db.scalar(text("INSERT INTO seniors(name) VALUES ('synthetic') RETURNING id"))
                aid=db.scalar(text("INSERT INTO user_accounts(email,password_hash,role,senior_id,email_verified) VALUES ('memory@example.invalid','x','senior',:sid,true) RETURNING id"),{"sid":sid})
            migrate("upgrade","head")
            inspector=inspect(engine); assert "memory_moments" in inspector.get_table_names()
            columns={c["name"]:c for c in inspector.get_columns("memory_moments")}
            assert columns["storage_key"]["nullable"] and columns["created_by_account_id"]["nullable"]
            assert {i["name"] for i in inspector.get_indexes("memory_moments")} >= {"idx_memory_moments_senior_date","idx_memory_moments_creator"}
            with engine.begin() as db:
                base={"senior_id":sid,"title":"memory","description":"","memory_date":"2026-01-01","created_by_account_id":aid,"created_by_name":"synthetic"}
                for field,value in (("created_by_role","other"),("image_status","other")):
                    with pytest.raises(IntegrityError), db.begin_nested(): db.execute(text(f"INSERT INTO memory_moments ({','.join(base)},created_by_role,image_status) VALUES (:senior_id,:title,:description,:memory_date,:created_by_account_id,:created_by_name,:created_by_role,:image_status)"),{**base,"created_by_role":"senior","image_status":"pending",field:value})
            migrate("downgrade","20261004_0016")
            assert "memory_moments" not in inspect(engine).get_table_names()
            migrate("upgrade","head")
            with engine.connect() as db: assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20261201_0031"
        finally:
            if engine: engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
