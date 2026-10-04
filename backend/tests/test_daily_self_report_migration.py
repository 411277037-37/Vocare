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


def test_daily_report_migration_preserves_existing_data():
    source = make_url(os.environ["TEST_DATABASE_URL"])
    assert source.host in {"127.0.0.1", "localhost"} and source.database.endswith("_test")
    name = "vocare_daily_" + uuid4().hex + "_test"
    target = source.set(database=name)
    env = {**os.environ, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1", "DATABASE_URL": target.render_as_string(hide_password=False)}
    def migrate(command, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", command, revision], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True)
        assert result.returncode == 0, "Isolated daily report migration failed"
    engine = None
    with psycopg.connect(source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade", "20260930_0013")
            engine = create_engine(target)
            with engine.begin() as db:
                sid = db.scalar(text("INSERT INTO seniors (name) VALUES ('synthetic daily fixture') RETURNING id"))
                db.execute(text("INSERT INTO senior_settings (senior_id, weight_kg) VALUES (:id, 65)"), {"id": sid})
            migrate("upgrade", "20261001_0014")
            with engine.begin() as db:
                db.execute(text("INSERT INTO daily_self_reports (senior_id, report_date) VALUES (:id, '2026-01-01')"), {"id": sid})
                with pytest.raises(IntegrityError), db.begin_nested():
                    db.execute(text("INSERT INTO daily_self_reports (senior_id, report_date) VALUES (:id, '2026-01-01')"), {"id": sid})
                with pytest.raises(IntegrityError), db.begin_nested():
                    db.execute(text("UPDATE daily_self_reports SET sleep_status='invalid'"))
            migrate("downgrade", "-1")
            assert "daily_self_reports" not in inspect(engine).get_table_names()
            with engine.connect() as db:
                assert db.scalar(text("SELECT weight_kg FROM senior_settings WHERE senior_id=:id"), {"id": sid}) == 65
            migrate("upgrade", "20261001_0014")
            with engine.connect() as db:
                assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20261001_0014"
        finally:
            if engine is not None: engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
