"""Upgrade/downgrade only a database created and owned by this test."""
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
import psycopg
from psycopg import sql
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
import pytest


def test_family_rank_migration_preserves_existing_data():
    source = make_url(os.environ["TEST_DATABASE_URL"])
    assert source.host in {"127.0.0.1", "localhost"} and source.database.endswith("_test")
    name = "vocare_family_" + uuid4().hex + "_test"
    target = source.set(database=name)
    env = {**os.environ, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1", "DATABASE_URL": target.render_as_string(hide_password=False)}
    def migrate(command, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", command, revision], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True)
        assert result.returncode == 0, "Isolated daily report migration failed"
    engine = None
    with psycopg.connect(source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade", "20261002_0015")
            engine = create_engine(target)
            with engine.begin() as db:
                sid = db.scalar(text("INSERT INTO seniors (name) VALUES ('synthetic daily fixture') RETURNING id"))
                fid = db.scalar(text("INSERT INTO family_members (name, relationship_label) VALUES ('synthetic family', '家人') RETURNING id"))
                db.execute(text("INSERT INTO senior_family_links (senior_id, family_member_id, can_use_messages) VALUES (:sid, :fid, false)"), {"sid":sid,"fid":fid})
            migrate("upgrade", "head")
            with engine.begin() as db:
                assert db.scalar(text("SELECT emergency_priority FROM senior_family_links")) is None
                assert db.scalar(text("SELECT can_use_messages FROM senior_family_links")) is False
                with pytest.raises(IntegrityError), db.begin_nested():
                    db.execute(text("UPDATE senior_family_links SET emergency_priority=3"))
                db.execute(text("UPDATE senior_family_links SET emergency_priority=1"))
            migrate("downgrade", "20261002_0015")
            assert "emergency_priority" not in {c["name"] for c in inspect(engine).get_columns("senior_family_links")}
            with engine.connect() as db:
                assert db.scalar(text("SELECT can_use_messages FROM senior_family_links")) is False
                assert db.scalar(text("SELECT count(*) FROM seniors")) == 1
            migrate("upgrade", "head")
            with engine.connect() as db:
                assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20261201_0026"
                assert db.scalar(text("SELECT emergency_priority FROM senior_family_links")) is None
        finally:
            if engine is not None: engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
