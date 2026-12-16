"""Read-only inventory before upgrading a database on migration 0014 or 0015."""

import json

import psycopg
from psycopg.rows import dict_row

from wotbot.api_keys.store import hash_api_key
from wotbot.core.config import get_settings
from wotbot.core.database import psycopg_conninfo


def main():
    settings = get_settings()
    token = settings.INIT_ADMIN_TOKEN
    bootstrap_hash = hash_api_key(token) if token else None
    with psycopg.connect(psycopg_conninfo(settings.DATABASE_URL), row_factory=dict_row) as conn:
        conn.read_only = True
        report = {}
        report["platform_accounts"] = conn.execute(
            "SELECT id,email,tenant_id FROM users WHERE role='platform_admin'"
        ).fetchall()
        legacy = bool(settings.oidc_issuer and settings.oidc_client_id)
        report["authentication"] = {
            "existing_tenant_provider": "legacy" if legacy else None,
            "sessions_to_expire": conn.execute(
                "SELECT count(*) AS total FROM user_sessions"
            ).fetchone()["total"],
            "tenants": conn.execute("""SELECT t.id, count(u.id) AS accounts,
                count(u.oidc_subject) AS bound_accounts FROM tenants t
                LEFT JOIN users u ON u.tenant_id=t.id GROUP BY t.id ORDER BY t.id""").fetchall(),
        }
        affected = """SELECT id FROM api_keys WHERE key_hash = %s
            OR scopes @> '["platform:manage"]'::jsonb
            OR owner_user_id IN (SELECT id FROM users WHERE role='platform_admin')"""
        report["keys_requiring_replacement"] = conn.execute(
            f"""SELECT id,name,tenant_id FROM api_keys WHERE is_active
                AND scopes <> '["platform:manage"]'::jsonb AND id IN ({affected})""",
            (bootstrap_hash,),
        ).fetchall()
        for table in ("jobs", "threads", "panels"):
            report[table] = conn.execute(
                f"""SELECT id,tenant_id,owner_user_id,owner_api_key_id FROM {table}
                WHERE owner_user_id IN (SELECT id FROM users WHERE role='platform_admin')
                OR owner_api_key_id IN ({affected})""",
                (bootstrap_hash,),
            ).fetchall()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
