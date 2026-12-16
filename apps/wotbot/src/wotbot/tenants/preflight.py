"""Read-only inventory before upgrading the last single-tenant schema."""

import json

import psycopg
from psycopg.rows import dict_row

from wotbot.api_keys.store import hash_api_key
from wotbot.core.config import get_settings
from wotbot.core.database import psycopg_conninfo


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
        affected = """SELECT id FROM api_keys WHERE key_hash = %s
            OR scopes @> '["platform:manage"]'::jsonb"""
        report = {
            "authentication": {"default_tenant_provider": "legacy" if legacy else None},
            "keys_requiring_replacement": conn.execute(
                f"""SELECT id, name FROM api_keys WHERE is_active
                AND scopes <> '["platform:manage"]'::jsonb AND id IN ({affected}) ORDER BY id""",
                (bootstrap_hash,),
            ).fetchall(),
            "threads": conn.execute(
                f"""SELECT id, owner_api_key_id FROM threads
                WHERE owner_api_key_id IN ({affected}) ORDER BY id""",
                (bootstrap_hash,),
            ).fetchall(),
        }
        # The migration recovers owners from the originating conversations.
        for table, source in (("jobs", "created_from_thread_id"), ("panels", "source_thread_id")):
            report[table] = conn.execute(
                f"""SELECT item.id, t.owner_api_key_id FROM {table} AS item
                JOIN threads AS t ON t.id = item.{source}
                WHERE t.owner_api_key_id IN ({affected}) ORDER BY item.id""",
                (bootstrap_hash,),
            ).fetchall()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
