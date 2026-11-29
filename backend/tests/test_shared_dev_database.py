from __future__ import annotations

import io
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import config, database
from app.security import validate_security_settings
from scripts import ensure_demo, seed_demo, verify_shared_database


ROOT = Path(__file__).resolve().parents[1]


def shared_settings(**overrides):
    values = {
        "app_env": "shared-dev",
        "database_url": (
            "postgresql+psycopg://app-role:synthetic-password@"
            "pooler.example.invalid/vocare_shared?sslmode=require"
        ),
        "migration_database_url": (
            "postgresql+psycopg://owner-role:synthetic-password@"
            "direct.example.invalid/vocare_shared?sslmode=require"
        ),
        "jwt_secret": token_urlsafe(48),
        "demo_mode": False,
        "password_reset_expose_token": False,
    }
    values.update(overrides)
    return replace(config.settings, **values)


def test_runtime_and_migration_urls_are_separate_with_backward_compatible_fallback():
    runtime = "postgresql://runtime:placeholder@pooler.example.invalid/vocare_shared"
    owner = "postgresql://owner:placeholder@direct.example.invalid/vocare_shared"
    with patch.dict(
        os.environ,
        {"DATABASE_URL": runtime, "MIGRATION_DATABASE_URL": owner},
        clear=False,
    ):
        assert config._database_url() == runtime.replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        assert config._database_url("MIGRATION_DATABASE_URL", runtime) == owner.replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
    with patch.dict(os.environ, {"DATABASE_URL": runtime}, clear=True):
        assert config._database_url("MIGRATION_DATABASE_URL", runtime) == runtime.replace(
            "postgresql://", "postgresql+psycopg://", 1
        )


def test_examples_keep_local_compose_and_use_only_shared_dev_placeholders():
    repository = ROOT.parent
    root_example = (repository / ".env.example").read_text()
    backend_example = (ROOT / ".env.example").read_text()
    compose = (repository / "compose.local.yaml").read_text()
    assert "APP_ENV: development" in compose
    assert "@postgres:5432/vocare" in compose
    assert "APP_ENV=shared-dev" in backend_example
    assert "MIGRATION_DATABASE_URL=" in backend_example
    for placeholder in ("APP_ROLE", "OWNER_ROLE", "POOLER_HOST", "DIRECT_HOST"):
        assert placeholder in backend_example
    assert "shared-dev" in root_example
    assert ".neon.tech" not in root_example + backend_example


def test_shared_dev_policy_rejects_demo_mode_and_public_example_secrets():
    validate_security_settings(shared_settings())
    with pytest.raises(RuntimeError, match="DEMO_MODE"):
        validate_security_settings(shared_settings(demo_mode=True))
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_security_settings(
            shared_settings(jwt_secret="development-only-change-before-deployment-2026")
        )
    for database_url in (
        "postgresql+psycopg://u:p@localhost/vocare?sslmode=require",
        "postgresql+psycopg://u:p@db.example.invalid/vocare_test?sslmode=require",
        "postgresql+psycopg://u:p@db.example.invalid/vocare?sslmode=disable",
    ):
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            validate_security_settings(
                shared_settings(
                    database_url=database_url,
                    migration_database_url=database_url,
                )
            )
    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL"):
        validate_security_settings(
            shared_settings(
                migration_database_url="postgresql+psycopg://u:p@localhost/vocare"
            )
        )


def test_shared_dev_runtime_engine_uses_runtime_url_and_driver_defaults():
    candidate = shared_settings()
    created = Mock()
    with patch.object(database, "settings", candidate), patch.object(
        database, "create_engine", return_value=created
    ) as create:
        assert database.create_database_engine() is created
    assert create.call_args.args == (candidate.database_url,)
    assert "prepare_threshold" not in create.call_args.kwargs["connect_args"]
    assert create.call_args.kwargs["connect_args"]["connect_timeout"] > 0


def test_ephemeral_pglite_alone_disables_prepared_statements():
    candidate = shared_settings()
    created = Mock()
    with patch.object(database, "settings", candidate), patch.dict(
        os.environ, {"VOCARE_TEST_EPHEMERAL_PGLITE": "1"}
    ), patch.object(database, "create_engine", return_value=created) as create:
        assert database.create_database_engine() is created
    assert create.call_args.kwargs["connect_args"]["prepare_threshold"] is None


@pytest.mark.parametrize(
    ("app_env", "url"),
    [
        ("shared-dev", "postgresql+psycopg://u:p@localhost/vocare"),
        ("development", "postgresql+psycopg://u:p@remote.example.invalid/vocare"),
        ("development", "postgresql+psycopg://u:p@localhost/postgres"),
    ],
)
def test_destructive_demo_guard_rejects_shared_or_nonlocal_databases(app_env, url):
    candidate = replace(config.settings, app_env=app_env, database_url=url)
    with pytest.raises(RuntimeError, match="本機 development PostgreSQL"):
        database.require_local_development_database("synthetic test", candidate)


def test_local_compose_database_remains_eligible_for_explicit_demo_tools():
    candidate = replace(
        config.settings,
        app_env="development",
        database_url="postgresql+psycopg://vocare_user:placeholder@postgres:5432/vocare",
    )
    database.require_local_development_database("synthetic test", candidate)


def test_demo_scripts_fail_before_database_access_in_shared_dev():
    refusal = RuntimeError("shared development refused")
    with patch.object(seed_demo, "require_local_development_database", side_effect=refusal), patch.object(
        seed_demo.engine, "begin"
    ) as begin:
        with pytest.raises(RuntimeError, match="shared development refused"):
            seed_demo.reset_demo_data()
        begin.assert_not_called()
    with patch.object(ensure_demo, "require_local_development_database", side_effect=refusal), patch.object(
        ensure_demo, "transaction"
    ) as transaction:
        with pytest.raises(SystemExit, match="shared development refused"):
            ensure_demo.main()
        transaction.assert_not_called()


def test_shared_verifier_is_read_only_and_hides_database_errors():
    candidate = shared_settings()
    fake_engine = Mock()
    with patch.object(verify_shared_database, "settings", candidate), patch.object(
        verify_shared_database, "validate_security_settings"
    ), patch.object(
        verify_shared_database, "create_database_engine", return_value=fake_engine
    ) as create, patch.object(
        verify_shared_database, "check_database"
    ) as connectivity, patch.object(
        verify_shared_database, "check_schema_revision"
    ) as revision:
        verify_shared_database.verify()
    create.assert_called_once_with(candidate.database_url)
    connectivity.assert_called_once_with(fake_engine)
    revision.assert_called_once_with(fake_engine)
    fake_engine.dispose.assert_called_once_with()

    private_detail = candidate.database_url
    stderr = io.StringIO()
    with patch.object(
        verify_shared_database, "verify", side_effect=RuntimeError(private_detail)
    ), patch("sys.stderr", stderr):
        assert verify_shared_database.main() == 1
    assert private_detail not in stderr.getvalue()
    assert "Traceback" not in stderr.getvalue()


def test_alembic_prefers_migration_database_url_on_isolated_database():
    source_value = os.getenv("TEST_DATABASE_URL")
    if not source_value:
        pytest.skip("TEST_DATABASE_URL is required for isolated migration verification")
    source = make_url(source_value)
    assert source.host in {"127.0.0.1", "localhost"}
    assert (source.database or "").endswith("_test")

    name = "vocare_shared_dev_" + uuid4().hex + "_test"
    unused_name = "vocare_runtime_unused_" + uuid4().hex + "_test"
    migration_target = source.set(database=name)
    runtime_target = source.set(database=unused_name)
    command_environment = {
        **os.environ,
        "APP_ENV": "test",
        "VOCARE_SKIP_DOTENV": "1",
        "DATABASE_URL": runtime_target.render_as_string(hide_password=False),
        "MIGRATION_DATABASE_URL": migration_target.render_as_string(hide_password=False),
    }
    admin_url = source.set(drivername="postgresql", database="postgres")
    engine = None
    with psycopg.connect(
        admin_url.render_as_string(hide_password=False), autocommit=True
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            result = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=ROOT,
                env=command_environment,
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, "Isolated shared-dev migration failed"
            engine = create_engine(migration_target)
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "20261130_0025"
            assert admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (unused_name,)
            ).fetchone() is None
        finally:
            if engine is not None:
                engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
