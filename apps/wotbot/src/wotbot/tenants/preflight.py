"""Read-only inventory before upgrading the last single-tenant schema."""

import json
from importlib import import_module

import psycopg
from psycopg.rows import dict_row

from wotbot.agent.tool_access import TOOL_SCOPES
from wotbot.api_keys.store import hash_api_key
from wotbot.core.config import get_settings
from wotbot.core.database import psycopg_conninfo
from wotbot.core.scopes import API_KEY_SCOPES

# Predict owners with the query that the migration assigns them with.
ORIGINS = import_module("wotbot.migrations.versions.0012_multi_tenancy").ORIGINS


def _missing_scopes(scopes: list[str]) -> list[str]:
    """The scopes some agent tool needs that a key will not have after the upgrade."""
    needed = {scope for required in TOOL_SCOPES.values() for scope in required}
    if "things:write" in scopes:
        needed.discard("things:operate")  # The migration adds it.
    return [scope for scope in API_KEY_SCOPES if scope in needed and scope not in scopes]


def main() -> None:
    settings = get_settings()
    token = settings.INIT_ADMIN_TOKEN
    bootstrap_hash = hash_api_key(token) if token else None
    with psycopg.connect(psycopg_conninfo(settings.DATABASE_URL), row_factory=dict_row) as conn:
        conn.read_only = True
        revision = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        if not revision or revision["version_num"] != "0011_panel_narrow_screenshot":
            raise SystemExit(
                "Run the inventory on revision 0011_panel_narrow_screenshot before upgrading."
            )

        legacy = bool(settings.oidc_issuer and settings.oidc_client_id)
        # These become platform keys. All others stay in the default tenant.
        platform = """SELECT id FROM api_keys WHERE key_hash = %(hash)s
            OR scopes @> '["platform:manage"]'::jsonb"""

        def rows(query: str, **parameters) -> list[dict]:
            return conn.execute(query, {"hash": bootstrap_hash, **parameters}).fetchall()

        agent_keys = []
        for key in rows(
            f"""SELECT id, name, scopes FROM api_keys WHERE is_active
            AND scopes @> '["agent:invoke"]'::jsonb AND id NOT IN ({platform}) ORDER BY id"""
        ):
            missing = _missing_scopes(key["scopes"])
            if missing:
                agent_keys.append({"id": key["id"], "name": key["name"], "missing": missing})
        report = {
            "authentication": {"default_tenant_provider": "legacy" if legacy else None},
            "keys_requiring_replacement": rows(
                f"""SELECT id, name FROM api_keys WHERE is_active
                AND scopes <> '["platform:manage"]'::jsonb AND id IN ({platform}) ORDER BY id"""
            ),
            "threads": rows(
                f"""SELECT id, owner_api_key_id FROM threads
                WHERE owner_api_key_id IN ({platform}) ORDER BY id"""
            ),
            # The agent could use every tool for these keys. It will be limited to
            # their scopes, and so will their jobs.
            "agent_keys_losing_tools": agent_keys,
            "jobs_of_agent_keys_losing_tools": rows(
                f"""{ORIGINS} SELECT item.id, item.name, origin.owner AS owner_api_key_id
                FROM jobs AS item JOIN job_origin AS origin ON origin.id = item.id
                WHERE origin.owner = ANY(%(keys)s) ORDER BY item.id""",
                keys=[key["id"] for key in agent_keys],
            ),
            # These ran until now. Their runs will fail until somebody takes them over.
            "jobs_of_revoked_keys": rows(
                f"""{ORIGINS} SELECT item.id, item.name, origin.owner AS owner_api_key_id
                FROM jobs AS item JOIN job_origin AS origin ON origin.id = item.id
                WHERE origin.owner IS NOT NULL AND origin.owner NOT IN ({platform})
                AND NOT EXISTS (
                    SELECT 1 FROM api_keys AS key WHERE key.id = origin.owner AND key.is_active
                ) ORDER BY item.id"""
            ),
            "jobs_paused_without_conversation": rows(
                f"""{ORIGINS} SELECT item.id, item.name, item.enabled
                FROM jobs AS item JOIN job_origin AS origin ON origin.id = item.id
                WHERE origin.lost ORDER BY item.id"""
            ),
        }
        for table, origin in (("jobs", "job_origin"), ("panels", "panel_origin")):
            report[table] = rows(
                f"""{ORIGINS} SELECT origin.id, origin.owner AS owner_api_key_id
                FROM {origin} AS origin WHERE origin.owner IN ({platform}) ORDER BY origin.id"""
            )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
