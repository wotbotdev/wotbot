from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from wotbot.core.config import get_settings

DatabaseConnection = psycopg.Connection[DictRow]
_MIGRATION_LOCK_KEY = (1_936_286_819, 1)


def psycopg_conninfo(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg://"):
        return database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    return database_url


def sqlalchemy_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return database_url


@lru_cache
def get_connection_pool() -> ConnectionPool[DatabaseConnection]:
    """Plain psycopg pool with the configured user's full rights.

    It does not switch to the row-level security role, so it sees every
    tenant's rows. Application code uses the ORM session factory instead.
    """
    return ConnectionPool(
        conninfo=psycopg_conninfo(get_settings().DATABASE_URL),
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=10,
        open=True,
    )


@lru_cache
def get_sqlalchemy_engine() -> Engine:
    """Runtime engine. Its connections act as the row-level security role."""
    from wotbot.tenants.rls import install_app_role

    engine = create_engine(sqlalchemy_url(get_settings().DATABASE_URL), pool_pre_ping=True)
    install_app_role(engine)
    return engine


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    from wotbot.tenants import install_tenant_filter
    from wotbot.tenants.rls import install_tenant_settings

    factory = sessionmaker(bind=get_sqlalchemy_engine(), expire_on_commit=False)
    install_tenant_filter(factory)
    install_tenant_settings(factory)
    return factory


def get_connection() -> Iterator[DatabaseConnection]:
    """FastAPI dependency yielding a pooled Postgres connection."""
    with get_connection_pool().connection() as connection:
        yield connection


def get_session() -> Iterator[Session]:
    """FastAPI dependency yielding a SQLAlchemy ORM session."""
    session_factory = get_session_factory()
    with session_factory() as session:
        yield session


def _run_alembic_upgrade() -> None:
    from importlib.resources import files

    from alembic import command
    from alembic.config import Config

    # The alembic config and migrations ship inside the ``wotbot`` package, so
    # they sit next to the code in every install mode. The ini resolves
    # ``script_location`` via ``%(here)s``, so no path overrides are needed.
    config = Config(str(files("wotbot") / "alembic.ini"))
    with psycopg.connect(psycopg_conninfo(get_settings().DATABASE_URL)) as connection:
        connection.execute("SELECT pg_advisory_lock(%s, %s)", _MIGRATION_LOCK_KEY)
        try:
            _refuse_unknown_schema(connection, config)
            command.upgrade(config, "head")
        finally:
            connection.execute("SELECT pg_advisory_unlock(%s, %s)", _MIGRATION_LOCK_KEY)


class UnsupportedDatabaseError(RuntimeError):
    """The database was created by a WoTBot version this one cannot upgrade."""


def _refuse_unknown_schema(connection: psycopg.Connection, config: Any) -> None:
    """Stop before touching a database of WoTBot 0.3 or earlier.

    0.4.0 starts from a new schema; its migrations do not know the old revisions.
    """
    from alembic.script import ScriptDirectory

    table = connection.execute("SELECT to_regclass('alembic_version')").fetchone()[0]
    if table is None:
        return
    stamped = {row[0] for row in connection.execute("SELECT version_num FROM alembic_version")}
    known = {revision.revision for revision in ScriptDirectory.from_config(config).walk_revisions()}
    if stamped - known:
        raise UnsupportedDatabaseError(
            f"The database is at revision {', '.join(sorted(stamped - known))}, from "
            "WoTBot 0.3 or earlier. WoTBot 0.4.0 needs a new, empty database and "
            "cannot upgrade this one. See docs/deployment/upgrading-to-0.4.md."
        )


def init_db() -> None:
    """Create or update the Postgres schema, then check that tenants are isolated."""
    from wotbot.tenants.profiles import profiles, resolve
    from wotbot.tenants.rls import verify_tenant_isolation

    for name in profiles():
        resolve(get_settings(), name)
    _run_alembic_upgrade()
    verify_tenant_isolation(get_sqlalchemy_engine())
