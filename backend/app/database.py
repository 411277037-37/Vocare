from __future__ import annotations

import os
from contextlib import contextmanager
from functools import lru_cache
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings


LOCAL_DEVELOPMENT_DATABASE_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "::1", "postgres", "db"}
)


def require_local_development_database(action: str, candidate=None) -> None:
    """Fail before destructive Demo tooling can reach a shared database."""
    current = candidate or settings
    try:
        url = make_url(current.database_url)
        local_database = (
            url.get_backend_name() == "postgresql"
            and url.host in LOCAL_DEVELOPMENT_DATABASE_HOSTS
            and (url.database or "") not in {"", "postgres", "template0", "template1"}
        )
    except Exception:
        local_database = False
    if current.app_env != "development" or not local_database:
        raise RuntimeError(f"{action} 只允許使用本機 development PostgreSQL")


def create_database_engine(database_url: str | None = None) -> Engine:
    connect_args = (
        {"prepare_threshold": None}
        if os.getenv("VOCARE_TEST_EPHEMERAL_PGLITE") == "1"
        else {}
    )
    connect_args["connect_timeout"] = settings.database_connect_timeout_seconds
    # Keep freshly written and reloaded timestamp representations identical.
    connect_args["options"] = "-c timezone=UTC"
    return create_engine(
        database_url or settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
        pool_recycle=settings.database_pool_recycle_seconds,
        connect_args=connect_args,
    )


engine = create_database_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def transaction(
    session_factory: sessionmaker[Session] | None = None,
) -> Iterator[Session]:
    factory = session_factory or SessionLocal
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_database(database_engine: Engine | None = None) -> None:
    with (database_engine or engine).connect() as connection:
        connection.execute(text("SELECT 1"))


@lru_cache(maxsize=1)
def required_schema_heads() -> tuple[str, ...]:
    """Migration heads shipped with this process.

    The files cannot change while the process runs, so they are read once.
    Reading them on every readiness probe took most of the probe's time.
    """
    from pathlib import Path
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    root = Path(__file__).resolve().parents[1]
    config = Config(root / "alembic.ini")
    config.set_main_option("script_location", str(root / "alembic"))
    return tuple(ScriptDirectory.from_config(config).get_heads())


def check_schema_revision(database_engine: Engine | None = None) -> None:
    required = list(required_schema_heads())
    with (database_engine or engine).connect() as connection:
        current = list(connection.scalars(text("SELECT version_num FROM alembic_version")))
        if len(required) != 1 or current != required:
            raise RuntimeError("Migration is not current")
        from app.models import Base
        tables = set(connection.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
        if not set(Base.metadata.tables).issubset(tables):
            raise RuntimeError("Required tables unavailable")
