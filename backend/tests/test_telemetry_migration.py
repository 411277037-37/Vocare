"""Only a newly created, random database is migrated and downgraded here."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4
from datetime import datetime, timezone

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.models import LocationRecord, DeviceStatusRecord


def test_telemetry_upgrade_downgrade_upgrade_preserves_existing_tables():
    source = make_url(os.environ["TEST_DATABASE_URL"])
    assert source.host in {"127.0.0.1", "localhost"} and source.database.endswith("_test")
    name = "vocare_telemetry_" + uuid4().hex + "_test"
    admin_url = source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    target = source.set(database=name)
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1", "DATABASE_URL": target.render_as_string(hide_password=False)}
    def migrate(revision, command="upgrade"):
        result = subprocess.run([sys.executable, "-m", "alembic", command, revision], cwd=backend, env=env, capture_output=True)
        assert result.returncode == 0, "Isolated telemetry migration failed"
    engine = None
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("20260913_0011")
            engine = create_engine(target)
            old_tables = set(inspect(engine).get_table_names())
            with engine.begin() as db:
                sid = db.scalar(text("INSERT INTO seniors (name) VALUES ('preserved telemetry fixture') RETURNING id"))
            migrate("20260916_0012")
            inspector = inspect(engine)
            assert set(inspector.get_table_names()) == old_tables | {"location_records", "device_status_records"}
            for model, constraint, values in [
                (LocationRecord, "uq_location_senior_event", dict(latitude=25, longitude=121, accuracy_m=10, source="manual")),
                (DeviceStatusRecord, "uq_device_senior_event", dict(battery_percent=50, is_charging=False, network_type="offline", app_version="1.0")),
            ]:
                table = model.__tablename__
                assert any(item["name"] == constraint and item["column_names"] == ["senior_id", "client_event_id"] for item in inspector.get_unique_constraints(table))
                assert any(item["column_names"][:2] == ["senior_id", "captured_at"] for item in inspector.get_indexes(table))
                assert next(col for col in inspector.get_columns(table) if col["name"] == "captured_at")["type"].timezone
                payload = dict(senior_id=sid, captured_at=datetime.now(timezone.utc), client_event_id=uuid4(), **values)
                with engine.begin() as db:
                    db.execute(model.__table__.insert().values(**payload))
                    with pytest.raises(IntegrityError), db.begin_nested():
                        db.execute(model.__table__.insert().values(**payload))
                    bad = {**payload, "client_event_id": uuid4(), **({"latitude": 91} if model is LocationRecord else {"battery_percent": 101})}
                    with pytest.raises(IntegrityError), db.begin_nested():
                        db.execute(model.__table__.insert().values(**bad))
            migrate("-1", "downgrade")
            assert set(inspect(engine).get_table_names()) == old_tables
            with engine.connect() as db:
                assert db.scalar(text("SELECT name FROM seniors WHERE id=:id"), {"id": sid}) == "preserved telemetry fixture"
                assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20260913_0011"
            migrate("20260916_0012")
            with engine.connect() as db:
                assert db.scalar(text("SELECT version_num FROM alembic_version")) == "20260916_0012"
                assert db.scalar(text("SELECT count(*) FROM location_records")) == 0
                assert db.scalar(text("SELECT count(*) FROM device_status_records")) == 0
            heads = subprocess.run([sys.executable, "-m", "alembic", "heads"], cwd=backend, env=env, capture_output=True, text=True)
            assert heads.returncode == 0 and heads.stdout.strip() == "20261202_0028 (head)"
        finally:
            if engine is not None:
                engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
