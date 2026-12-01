"""Policy migration rollback retains all original and newly added evidence."""
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from sqlalchemy.engine import make_url


def test_policy_migration_preserves_rows_through_upgrade_rollback_and_reupgrade():
    value = os.getenv("TEST_DATABASE_URL")
    if not value:
        pytest.skip("Disposable TEST_DATABASE_URL is required")
    source = make_url(value)
    assert source.host in {"localhost", "127.0.0.1"} and (source.database or "").endswith("_test")
    name = "vocare_policy_" + uuid4().hex + "_test"
    target = source.set(database=name)
    uri = target.set(drivername="postgresql").render_as_string(hide_password=False)
    env = dict(os.environ, APP_ENV="test", VOCARE_SKIP_DOTENV="1",
        DATABASE_URL=target.render_as_string(hide_password=False), MIGRATION_DATABASE_URL=target.render_as_string(hide_password=False))
    root = Path(__file__).resolve().parents[1]
    def migrate(action, revision):
        result = subprocess.run([sys.executable, "-m", "alembic", action, revision], cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    with psycopg.connect(source.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migrate("upgrade", "20261117_0021")
            with psycopg.connect(uri) as db:
                senior = db.execute("INSERT INTO public.seniors(name) VALUES ('synthetic') RETURNING id").fetchone()[0]
                db.execute("SELECT set_config('vocare.senior_id',%s,true)", (str(senior),))
                db.execute("""INSERT INTO vocare_agent.memories
                    (type,content,source_text,first_source_text,personalization,future_relevance,persistence,
                     total_score,confidence,sensitive,created_at,updated_at)
                    VALUES ('preference','喜歡茶','我喜歡茶','我喜歡茶',2,1,2,5,'high','none','2026-11-17','2026-11-17')""")
            migrate("upgrade", "head")
            with psycopg.connect(uri) as db:
                db.execute("SELECT set_config('vocare.senior_id',%s,true)", (str(senior),))
                row = db.execute("SELECT content,source_text,source_kind,observed_at FROM vocare_agent.memories").fetchone()
                assert row == ('喜歡茶','我喜歡茶','legacy',None)
                db.execute("UPDATE vocare_agent.memories SET source_kind='user_statement',observed_at='2026-11-17T02:00:00+00:00'")
                db.execute("INSERT INTO vocare_agent.memory_processed_turns(turn_id,processed_at) VALUES ('receipt','2026-11-17')")
            migrate("downgrade", "20261117_0021")
            migrate("upgrade", "head")
            with psycopg.connect(uri) as db:
                db.execute("SELECT set_config('vocare.senior_id',%s,true)", (str(senior),))
                assert db.execute("SELECT content,source_kind,observed_at FROM vocare_agent.memories").fetchone() == ('喜歡茶','user_statement','2026-11-17T02:00:00+00:00')
                assert db.execute("SELECT turn_id FROM vocare_agent.memory_processed_turns").fetchone() == ('receipt',)
                assert db.execute("SELECT version_num FROM public.alembic_version").fetchone() == ('20261201_0027',)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
