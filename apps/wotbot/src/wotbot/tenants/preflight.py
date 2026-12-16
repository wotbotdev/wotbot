"""Read-only inventory before upgrading a database on migration 0014."""

import json

import psycopg
from psycopg.rows import dict_row

from wotbot.core.config import get_settings
from wotbot.core.database import psycopg_conninfo


def main():
    with psycopg.connect(
        psycopg_conninfo(get_settings().DATABASE_URL), row_factory=dict_row
    ) as conn:
        conn.read_only = True
        report = {}
        report["platform_accounts"] = conn.execute(
            "SELECT id,email,tenant_id FROM users WHERE role='platform_admin'"
        ).fetchall()
        report["keys_requiring_replacement"] = (
            conn.execute("""SELECT id,name,tenant_id FROM api_keys WHERE is_active AND
            ((scopes @> '["platform:manage"]'::jsonb AND jsonb_array_length(scopes)>1)
            OR (owner_user_id IN (SELECT id FROM users WHERE role='platform_admin')
            AND NOT scopes @> '["platform:manage"]'::jsonb))""").fetchall()
        )
        for table in ("jobs", "threads", "panels"):
            report[table] = (
                conn.execute(f"""SELECT id,tenant_id,owner_user_id,owner_api_key_id FROM {table}
                WHERE owner_user_id IN (SELECT id FROM users WHERE role='platform_admin')
                OR owner_api_key_id IN (SELECT id FROM api_keys WHERE scopes @> '["platform:manage"]'::jsonb
                OR owner_user_id IN (SELECT id FROM users WHERE role='platform_admin'))""").fetchall()
            )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
