"""Database enforcement of the tenant boundary (Postgres row-level security).

The ORM filter in ``orm`` keeps ordinary queries inside the active tenant. This
module makes Postgres enforce the same boundary, so raw SQL, Core statements and
any query the filter does not see are limited as well:

* Migration ``0019_tenant_row_security`` creates ``APP_ROLE``, a role without
  superuser or BYPASSRLS rights, and a policy on every table in
  ``TENANT_TABLES`` that admits only rows of the tenant named by the
  transaction setting ``wotbot.tenant_id`` (or any tenant while
  ``wotbot.all_tenants`` is ``on``).
* Every connection of the runtime engine switches to ``APP_ROLE`` on connect,
  so the policies apply even when the configured database user is a superuser
  or owns the tables. Migrations use their own connection and keep full rights.
* Sessions copy the active tenant (``context``) into those settings for each
  transaction and whenever it changes mid-transaction. Without them, a
  connection sees no tenant rows at all.
* The same goes for who may see which Things inside the tenant
  (``wotbot.thing_access`` and ``wotbot.user_id``, see ``catalog.sharing``).
  Without them, a connection sees only Things shared with the whole tenant.
* ``verify_tenant_isolation`` refuses to start the service when any of this is
  not in effect.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction

from wotbot.tenants.context import all_tenants_active, current_tenant_id

APP_ROLE = "wotbot_app"
TENANT_SETTING = "wotbot.tenant_id"
ALL_TENANTS_SETTING = "wotbot.all_tenants"
THING_ACCESS_SETTING = "wotbot.thing_access"
USER_SETTING = "wotbot.user_id"

# Tables whose rows belong to one tenant and carry a row-level security policy.
# Must list the table of every TenantScoped model (a test checks this).
TENANT_TABLES: tuple[str, ...] = (
    "things",
    "thing_credentials",
    "discovery_sources",
    "discovery_source_credentials",
    "search_index_chunks",
    "users",
    "jobs",
    "job_runs",
    "job_run_events",
    "virtual_record_things",
    "virtual_records",
    "panels",
    "panel_versions",
    "panel_data",
    "panel_validation_reports",
    "virtual_things",
    "virtual_thing_bindings",
    "thing_shares",
)

_APPLIED = "wotbot_tenant_settings"
_SET_SETTINGS = text(
    "SELECT set_config(:tenant_setting, :tenant_id, true), "
    "set_config(:all_setting, :all_tenants, true), "
    "set_config(:access_setting, :thing_access, true), "
    "set_config(:user_setting, :user_id, true)"
)
_ENGINE_MARKER = "_wotbot_app_role_installed"
_SESSION_MARKER = "_wotbot_tenant_settings_installed"


class TenantIsolationError(RuntimeError):
    """The database would not enforce the tenant boundary."""


# -- role ------------------------------------------------------------------------


def _enter_app_role(dbapi_connection: Any, _connection_record: Any) -> None:
    # Outside a transaction, so a later ROLLBACK cannot undo the role switch.
    autocommit = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    try:
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET ROLE {APP_ROLE}")
    finally:
        dbapi_connection.autocommit = autocommit


def install_app_role(engine: Engine) -> None:
    """Make every new connection of ``engine`` act as ``APP_ROLE`` (idempotent)."""
    if getattr(engine, _ENGINE_MARKER, False):
        return
    event.listen(engine, "connect", _enter_app_role, insert=True)
    setattr(engine, _ENGINE_MARKER, True)


# -- per-transaction tenant settings ------------------------------------------------


def _desired() -> tuple[str, bool, str, str]:
    from wotbot.catalog.sharing import thing_access

    return current_tenant_id(), all_tenants_active(), *thing_access()


def _apply(connection: Connection, desired: tuple[str, bool, str, str]) -> None:
    tenant_id, all_tenants, access, user_id = desired
    connection.execute(
        _SET_SETTINGS,
        {
            "tenant_setting": TENANT_SETTING,
            "tenant_id": tenant_id,
            "all_setting": ALL_TENANTS_SETTING,
            "all_tenants": "on" if all_tenants else "off",
            "access_setting": THING_ACCESS_SETTING,
            "thing_access": access,
            "user_setting": USER_SETTING,
            "user_id": user_id,
        },
    )


def _after_begin(
    session: Session, _transaction: SessionTransaction, connection: Connection
) -> None:
    desired = _desired()
    _apply(connection, desired)
    session.info[_APPLIED] = desired


def _sync(session: Session) -> None:
    """Re-apply the settings when the active tenant changed since they were set."""
    desired = _desired()
    if session.info.get(_APPLIED) == desired:
        return
    connection = session.connection()  # may begin the transaction (and apply)
    if session.info.get(_APPLIED) != desired:
        _apply(connection, desired)
        session.info[_APPLIED] = desired


def _before_orm_execute(execute_state: ORMExecuteState) -> None:
    _sync(execute_state.session)


def _before_flush(session: Session, _flush_context: Any, _instances: Any) -> None:
    _sync(session)


def _after_transaction_end(session: Session, _transaction: SessionTransaction) -> None:
    # The settings are transaction-local; the next transaction applies them anew.
    session.info.pop(_APPLIED, None)


def install_tenant_settings(target: Any) -> None:
    """Keep the ``wotbot.*`` settings in step with the active tenant and actor.

    ``target`` is a ``sessionmaker`` or ``Session`` bound to Postgres (idempotent).
    """
    if getattr(target, _SESSION_MARKER, False):
        return
    event.listen(target, "after_begin", _after_begin)
    event.listen(target, "do_orm_execute", _before_orm_execute)
    event.listen(target, "before_flush", _before_flush)
    event.listen(target, "after_transaction_end", _after_transaction_end)
    setattr(target, _SESSION_MARKER, True)


# -- startup check ---------------------------------------------------------------


def verify_tenant_isolation(engine: Engine) -> None:
    """Raise ``TenantIsolationError`` unless Postgres enforces the tenant boundary."""
    try:
        connection = engine.connect()
    except DBAPIError as exc:
        if "set role" not in str(exc.orig).lower():
            raise
        raise TenantIsolationError(
            f"Runtime connections cannot switch to the {APP_ROLE!r} role. The database "
            f"user needs membership in it: GRANT {APP_ROLE} TO <database user>."
        ) from exc
    with connection:
        role = connection.execute(
            text(
                "SELECT current_user AS name, rolsuper, rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        if role.name != APP_ROLE or role.rolsuper or role.rolbypassrls:
            raise TenantIsolationError(
                f"Runtime connections act as {role.name!r}, which bypasses row-level "
                f"security. They must act as the {APP_ROLE!r} role that the migrations create."
            )
        protected = set(
            connection.execute(
                text(
                    "SELECT c.relname FROM pg_class AS c "
                    "WHERE c.relname = ANY(:tables) AND c.relkind = 'r' "
                    "AND c.relnamespace = to_regnamespace(current_schema()) "
                    "AND c.relrowsecurity "
                    "AND EXISTS (SELECT 1 FROM pg_policy AS p WHERE p.polrelid = c.oid)"
                ),
                {"tables": list(TENANT_TABLES)},
            ).scalars()
        )
    unprotected = sorted(set(TENANT_TABLES) - protected)
    if unprotected:
        raise TenantIsolationError(
            "Row-level security is not enabled on: "
            + ", ".join(unprotected)
            + ". Run the database migrations."
        )
