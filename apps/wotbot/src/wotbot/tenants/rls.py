"""Database enforcement of the tenant boundary (Postgres row-level security).

The ORM filter in ``orm`` keeps ordinary queries inside the active tenant. This
module makes Postgres enforce the same boundary, so raw SQL, Core statements and
any query the filter does not see are limited as well:

* Migration ``0012_multi_tenancy`` creates a role for this database, without
  superuser or BYPASSRLS rights, and a policy on every table in
  ``TENANT_TABLES`` that admits only rows of the tenant named by the
  transaction setting ``wotbot.tenant_id`` (or any tenant while
  ``wotbot.all_tenants`` is ``on``).
* Every connection of the runtime engine switches to that role on connect,
  so the policies apply even when the configured database user is a superuser
  or owns the tables. Migrations use their own connection and keep full rights.
* Sessions copy the active tenant (``context``) into those settings for each
  transaction and whenever it changes mid-transaction. Without them, a
  connection sees no tenant rows at all.
* The same goes for who may see which Things inside the tenant
  (``wotbot.thing_access`` and ``wotbot.user_id``, see ``catalog.sharing``).
  Without them, a connection sees only Things shared with the whole tenant.
* ``verify_tenant_isolation`` refuses to start the service when any of this is
  not in effect, or when a policy or one of their functions is missing or was changed.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction

from wotbot.tenants.context import all_tenants_active, current_tenant_id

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
    "user_groups",
    "group_members",
)

# The policies of ``0012_multi_tenancy`` as changed by ``0013_things_per_tenant``,
# ``0015_groups`` and ``0018_group_admins``, in the form Postgres prints them.
# A migration that changes a policy must change it here as well: the service
# does not start with any others.
_ANY_TENANT = "(current_setting('wotbot.all_tenants'::text, true) = 'on'::text)"
_OWN_TENANT = f"((tenant_id = current_setting('wotbot.tenant_id'::text, true)) OR {_ANY_TENANT})"
_MANAGER = f"(current_setting('wotbot.thing_access'::text, true) = 'all'::text) OR {_ANY_TENANT}"
_CALLER = "current_setting('wotbot.user_id'::text, true)"
_CALLERS_GROUPS = (
    f"( SELECT member.group_id FROM group_members member WHERE (member.user_id = {_CALLER}))"
)
_FOR_CALLER = (
    f"((user_id IS NULL) AND (group_id IS NULL)) OR (user_id = {_CALLER}) "
    f"OR (group_id IN {_CALLERS_GROUPS})"
)
_AS_GROUP_ADMIN = "(current_setting('wotbot.thing_access'::text, true) = 'groups'::text)"
_OWN_THING = (
    f"({_AS_GROUP_ADMIN} AND (group_id IN ( SELECT member.group_id FROM group_members member "
    f"WHERE ((member.user_id = {_CALLER}) AND member.is_admin))))"
)
_ITS_THING = f"({_AS_GROUP_ADMIN} AND wotbot_administers_thing(tenant_id, thing_id))"
_SHARE_WITH_OWN_PEOPLE = (
    f"({_AS_GROUP_ADMIN} AND wotbot_administers_thing(tenant_id, thing_id) "
    "AND (wotbot_administers_group(tenant_id, group_id) OR (EXISTS ( SELECT 1 "
    "FROM group_members member WHERE ((member.user_id = thing_shares.user_id) "
    "AND wotbot_administers_group(member.tenant_id, member.group_id))))))"
)
_SHARED = (
    "(EXISTS ( SELECT 1 FROM thing_shares share WHERE ((share.tenant_id = things.tenant_id) AND "
    "(share.thing_id = things.id) AND (((share.user_id IS NULL) AND (share.group_id IS NULL)) OR "
    f"(share.user_id = {_CALLER}) OR (share.group_id IN {_CALLERS_GROUPS})))))"
)
_VISIBLE = (
    "(EXISTS ( SELECT 1 FROM things WHERE ((things.tenant_id = search_index_chunks.tenant_id) "
    "AND (things.id = search_index_chunks.thing_id))))"
)

# (table, policy) -> (kind, command, USING, WITH CHECK)
Policy = tuple[str, str, str, str | None]
POLICIES: dict[tuple[str, str], Policy] = {
    **{
        (table, "tenant_isolation"): ("permissive", "all", _OWN_TENANT, _OWN_TENANT)
        for table in TENANT_TABLES
    },
    ("things", "thing_sharing"): (
        "restrictive",
        "all",
        f"({_MANAGER} OR {_OWN_THING} OR {_SHARED})",
        f"({_MANAGER} OR {_OWN_THING})",
    ),
    ("things", "thing_sharing_update"): (
        "restrictive",
        "update",
        f"({_MANAGER} OR {_OWN_THING})",
        None,
    ),
    ("things", "thing_sharing_delete"): (
        "restrictive",
        "delete",
        f"({_MANAGER} OR {_OWN_THING})",
        None,
    ),
    ("thing_shares", "thing_sharing"): (
        "restrictive",
        "all",
        f"({_MANAGER} OR {_FOR_CALLER} OR {_ITS_THING})",
        f"({_MANAGER} OR {_SHARE_WITH_OWN_PEOPLE})",
    ),
    ("thing_shares", "thing_sharing_update"): (
        "restrictive",
        "update",
        f"({_MANAGER} OR {_ITS_THING})",
        None,
    ),
    ("thing_shares", "thing_sharing_delete"): (
        "restrictive",
        "delete",
        f"({_MANAGER} OR {_ITS_THING})",
        None,
    ),
    ("search_index_chunks", "thing_sharing"): (
        "restrictive",
        "select",
        f"({_MANAGER} OR {_VISIBLE})",
        None,
    ),
    ("thing_credentials", "thing_sharing"): (
        "restrictive",
        "all",
        f"({_MANAGER} OR {_ITS_THING})",
        f"({_MANAGER} OR {_ITS_THING})",
    ),
    ("user_groups", "group_management"): (
        "restrictive",
        "all",
        f"({_MANAGER} OR ({_AS_GROUP_ADMIN} AND wotbot_administers_group(tenant_id, id)))",
        f"({_MANAGER})",
    ),
    ("user_groups", "group_management_delete"): (
        "restrictive",
        "delete",
        f"({_MANAGER})",
        None,
    ),
    ("group_members", "group_management"): (
        "restrictive",
        "all",
        f"({_MANAGER} OR (user_id = {_CALLER}) "
        f"OR ({_AS_GROUP_ADMIN} AND wotbot_administers_group(tenant_id, group_id)))",
        f"({_MANAGER})",
    ),
    ("group_members", "group_management_delete"): (
        "restrictive",
        "delete",
        f"({_MANAGER})",
        None,
    ),
}

# What these policies ask. They run with the rights of the tables' owner, whom no
# policy limits, so what they answer matters as much as the policies themselves.
FUNCTIONS: dict[str, str] = {
    "wotbot_administers_group": (
        "BEGIN ATOMIC SELECT (EXISTS ( SELECT 1 FROM group_members member "
        "WHERE ((member.tenant_id = wotbot_administers_group.of_tenant) "
        "AND (member.group_id = wotbot_administers_group.of_group) "
        f'AND (member.user_id = {_CALLER}) AND member.is_admin))) AS "exists"; END'
    ),
    "wotbot_administers_thing": (
        "BEGIN ATOMIC SELECT (EXISTS ( SELECT 1 FROM (things thing "
        "JOIN group_members member ON (((member.tenant_id = thing.tenant_id) "
        "AND (member.group_id = thing.group_id)))) "
        "WHERE ((thing.tenant_id = wotbot_administers_thing.of_tenant) "
        "AND (thing.id = wotbot_administers_thing.of_thing) "
        f'AND (member.user_id = {_CALLER}) AND member.is_admin))) AS "exists"; END'
    ),
}

# The policies name the role, so a database restored under another name or
# upgraded before each database had its own role keeps working.
_POLICY_ROLE = """
    SELECT role.rolname FROM pg_policy AS policy
    JOIN pg_roles AS role ON role.oid = ANY (policy.polroles)
    WHERE policy.polrelid = to_regclass('things') AND policy.polname = 'tenant_isolation'
"""
_ENTER_ROLE = f"SELECT set_config('role', rolname, false) FROM ({_POLICY_ROLE}) AS policy_role"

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
            cursor.execute(_ENTER_ROLE)
            if cursor.fetchone() is None:
                raise TenantIsolationError(
                    "The database has no tenant policies. Run the database migrations."
                )
    finally:
        dbapi_connection.autocommit = autocommit


def install_app_role(engine: Engine) -> None:
    """Make every new connection of ``engine`` act as the policies' role (idempotent)."""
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


def _policies(connection: Connection) -> dict[tuple[str, str], Policy]:
    """The policies on tenant tables that apply to the current role."""
    rows = connection.execute(
        text(
            "SELECT c.relname, p.polname, "
            "CASE WHEN p.polpermissive THEN 'permissive' ELSE 'restrictive' END AS kind, "
            "CASE p.polcmd WHEN 'r' THEN 'select' WHEN 'a' THEN 'insert' "
            "WHEN 'w' THEN 'update' WHEN 'd' THEN 'delete' ELSE 'all' END AS command, "
            "pg_get_expr(p.polqual, p.polrelid) AS using_rule, "
            "pg_get_expr(p.polwithcheck, p.polrelid) AS check_rule "
            "FROM pg_policy AS p JOIN pg_class AS c ON c.oid = p.polrelid "
            "WHERE c.relname = ANY(:tables) "
            "AND c.relnamespace = to_regnamespace(current_schema()) "
            # 0 stands for every role.
            "AND (0 = ANY(p.polroles) OR "
            "(SELECT oid FROM pg_roles WHERE rolname = current_user) = ANY(p.polroles))"
        ),
        {"tables": list(TENANT_TABLES)},
    )

    def flat(rule: str | None) -> str | None:
        return None if rule is None else " ".join(rule.split())

    return {
        (row.relname, row.polname): (
            row.kind,
            row.command,
            flat(row.using_rule),
            flat(row.check_rule),
        )
        for row in rows
    }


def _functions(connection: Connection) -> dict[str, str]:
    """The functions of the policies, without any that could be led astray."""
    rows = connection.execute(
        text(
            "SELECT p.proname, pg_get_function_sqlbody(p.oid) AS body FROM pg_proc AS p "
            "WHERE p.proname = ANY(:names) "
            "AND p.pronamespace = to_regnamespace(current_schema()) "
            "AND p.proconfig = ARRAY['search_path=pg_catalog, pg_temp']"
        ),
        {"names": list(FUNCTIONS)},
    )
    return {row.proname: " ".join((row.body or "").split()) for row in rows}


def verify_tenant_isolation(engine: Engine) -> None:
    """Raise ``TenantIsolationError`` unless Postgres enforces the tenant boundary."""
    try:
        connection = engine.connect()
    except DBAPIError as exc:
        if "set role" not in str(exc.orig).lower():
            raise
        raise TenantIsolationError(
            "Runtime connections cannot switch to the row-level security role: "
            f"{str(exc.orig).strip()}. The database user needs membership in it: "
            "GRANT <role> TO <database user>."
        ) from exc
    with connection:
        role = connection.execute(
            text(
                "SELECT current_user AS name, rolsuper, rolbypassrls, "
                f"({_POLICY_ROLE}) AS expected "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        if role.name != role.expected or role.rolsuper or role.rolbypassrls:
            raise TenantIsolationError(
                f"Runtime connections act as {role.name!r}, which bypasses row-level "
                f"security. They must act as the role that the migrations create."
            )
        protected = set(
            connection.execute(
                text(
                    "SELECT c.relname FROM pg_class AS c "
                    "WHERE c.relname = ANY(:tables) AND c.relkind = 'r' "
                    "AND c.relnamespace = to_regnamespace(current_schema()) "
                    "AND c.relrowsecurity AND row_security_active(c.oid)"
                ),
                {"tables": list(TENANT_TABLES)},
            ).scalars()
        )
        policies = _policies(connection)
        functions = _functions(connection)
    unprotected = sorted(set(TENANT_TABLES) - protected)
    if unprotected:
        raise TenantIsolationError(
            "Row-level security is not active for the runtime role on: "
            + ", ".join(unprotected)
            + ". Run the database migrations."
        )
    different = sorted(
        f"{name} on {table}"
        for table, name in POLICIES.keys() | policies.keys()
        if POLICIES.get((table, name)) != policies.get((table, name))
    )
    if different:
        raise TenantIsolationError(
            "These row-level security policies are missing or not the ones WoTBot "
            f"creates: {', '.join(different)}. Restore them as in the migrations "
            "0012_multi_tenancy, 0013_things_per_tenant, 0015_groups and 0018_group_admins."
        )
    changed = sorted(name for name, body in FUNCTIONS.items() if functions.get(name) != body)
    if changed:
        raise TenantIsolationError(
            "These functions of the row-level security policies are missing or not the ones "
            f"WoTBot creates: {', '.join(changed)}. Restore them as in the migration "
            "0018_group_admins."
        )
