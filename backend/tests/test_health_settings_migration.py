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


def test_health_settings_migration_preserves_existing_data():
    source = make_url(os.environ["TEST_DATABASE_URL"])
    assert source.host in {"127.0.0.1", "localhost"} and source.database.endswith("_test")
    name = "vocare_health_" + uuid4().hex + "_test"
    target = source.set(database=name)
    env = {**os.environ, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1", "DATABASE_URL": target.render_as_string(hide_password=False)}
    def migrate(command, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", command, revision], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True)
        assert result.returncode == 0, "Isolated health settings migration failed"
    engine = None
    with psycopg.connect(source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade", "20260916_0012")
            engine = create_engine(target)
            with engine.begin() as db:
                sid = db.scalar(text("INSERT INTO seniors (name) VALUES ('synthetic migration fixture') RETURNING id"))
                db.execute(text("INSERT INTO senior_settings (senior_id, font_scale) VALUES (:id, 1.4)"), {"id": sid})
            migrate("upgrade", "20260930_0013")
            with engine.begin() as db:
                row = db.execute(text("SELECT height_cm, weight_kg, font_scale FROM senior_settings WHERE senior_id=:id"), {"id": sid}).one()
                assert row.height_cm is None and row.weight_kg is None and float(row.font_scale) == 1.4
                db.execute(text("UPDATE senior_settings SET height_cm=170.5, weight_kg=65.5 WHERE senior_id=:id"), {"id": sid})
                with pytest.raises(IntegrityError), db.begin_nested():
                    db.execute(text("UPDATE senior_settings SET weight_kg=0 WHERE senior_id=:id"), {"id": sid})
            migrate("downgrade", "-1")
            assert "weight_kg" not in {column["name"] for column in inspect(engine).get_columns("senior_settings")}
            with engine.connect() as db:
                assert float(db.scalar(text("SELECT font_scale FROM senior_settings WHERE senior_id=:id"), {"id": sid})) == 1.4
            migrate("upgrade", "20260930_0013")
            with engine.connect() as db:
                assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20260930_0013"
        finally:
            if engine is not None: engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
