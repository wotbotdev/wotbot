# Tenants

Several organizations can share one deployment, each in its own tenant. There is
always at least one, `default`, which cannot be suspended or deleted.

## What belongs to a tenant

- **Everything people work with:** Things and their credentials, sources, search
  results, conversations, panels, virtual Things, users, groups and API keys. An API
  key belongs to exactly one tenant, and agent runs over A2A and MCP see only that
  tenant.
- **Thing IDs** are unique within a tenant. Two tenants can register the same device
  under the same ID with their own document and credentials.
- **`prompt_extra`** is added to every agent prompt in the tenant, after
  `AGENT_SYSTEM_PROMPT_EXTRA`.
- **`branding`** holds `app_name`, `logo_url` (https only) and `primary_color`
  (`#rrggbb`). It is stored and validated but not rendered yet. An update replaces the
  whole object; `{}` clears it.

Credentials can only be stored for a Thing the caller can see. Admins (`keys:manage`)
list and revoke every API key of the tenant, including keys without an owner.

## Platform controls

Platform administrators manage tenants at `/platform` under **Tenants**, or with
`POST /api/tenants` and `PATCH` and `DELETE /api/tenants/{id}`. They have no access to
workspaces. Sessions and keys cannot switch tenant with `X-WoTBot-Tenant`.

| Task | API |
| --- | --- |
| Add the first administrator while creating a tenant | `"administrator": {"email": "ada@example.org"}` in `POST /api/tenants` |
| List and invite tenant administrators | `GET` and `POST /api/tenants/{id}/admins` |
| Edit, deactivate or remove one | `PATCH` and `DELETE /api/tenants/{id}/admins/{user_id}` |
| Manage platform keys (`name`, optional `expires_at`) | `GET` and `POST /api/platform/keys`, `DELETE /api/platform/keys/{id}` |
| Read the audit log | `GET /api/platform/audit-logs` with `tenant_id`, `actor`, `action`, `since` (inclusive), `until` (exclusive), `offset`, `limit` |

A new platform key's secret is shown once. To rotate the bootstrap key, change it in the
deployment configuration, restart and revoke the old one. The audit log is append-only
for the application and outlives deleted tenants.

Tenant administrators (`tenant:manage`) change their tenant's title, description,
`prompt_extra` and `branding` with `PATCH /api/tenant`. Any tenant key can read it with
`GET /api/tenant`.

In [development mode](../getting-started.md#sign-in), **Enter workspace** opens an active
tenant and **Return to platform** leaves it; both are recorded. Anyone who can open that UI
has these privileges.

### Features and models

New tenants have every feature enabled and use the deployment's default models. Only
platform administrators change this, for example with `PATCH /api/tenants/example-team`:

```json
{
  "inference_profile": "example-team",
  "features": {"code_execution": false, "panels": false}
}
```

Omitted features keep their values. `"inference_profile": null` returns to the default
models. `GET /api/inference-profiles` lists the [configured profiles](../deployment/models.md).

| Feature | Effect when disabled |
| --- | --- |
| `external_discovery` | Blocks external source discovery and onboarding. The local catalog remains searchable. |
| `thing_operations` | Blocks property writes and action calls. Read access still follows Thing sharing. |
| `code_execution` | Blocks Python and computed virtual handlers. |
| `virtual_things` | Blocks virtual handlers and creation. |
| `panels` | Blocks panel creation, editing and rendering, including a direct panel URL. |

A deployment can also [leave out features](../deployment/minimal.md) for every tenant. The
tenant editor marks these; `GET /api/deployment-features` lists them.

Features only restrict what roles, key scopes and sharing already allow. Cleanup and
cancellation stay available.

### Suspending a tenant

`"status": "suspended"` stops access through sessions, keys, MCP and A2A and cancels
running agent turns. Operations already sent to a device or provider may still finish. Data
and credentials are kept; `"status": "active"` restores access.

Changes apply at once. If cancelling the running turns fails, the API reports
`sync_pending: true`, the UI shows **Sync pending**, and the API retries every 15 seconds,
also after a restart.

### Deleting a tenant

Remove its active API keys, Things, virtual Things, sources, users and panels first; they
block deletion. Deletion waits for running turns to stop, closes the tenant's Python
sessions and removes its conversations, checkpoints and other leftovers. If the code
executor is unavailable it returns `503` and can be retried.

## How tenants are kept apart

Postgres enforces the boundary with row-level security, on top of the application's own
filter. Tables with tenant data admit only rows of the current transaction's tenant, and a
query that sets no tenant sees none.

Runtime connections switch to the role `wotbot_app_<database name>`, which has no superuser
or `BYPASSRLS` rights, so the policies apply even if `REGISTRY_DATABASE_URL` names a
superuser. WoTBot refuses to start if its connections would bypass the policies, cannot
switch to the role, or if a policy is missing, changed or added.

**Not covered by Postgres:** API keys, login sessions, run tokens, conversation threads, the
agent API's tasks, messages, artifacts and subscriptions, the Thing event outbox and
LangGraph checkpoints. Migrations, the checkpointer and the plain psycopg pool also keep the
configured user's full rights. Code that reads these tables must check the tenant or owner
itself.

### The database role

The first migration creates the role and grants it to the configured user, which needs
`CREATEROLE` for that. Without that right, have an administrator run this beforehand:

```sql
CREATE ROLE "wotbot_app_<database name>" NOLOGIN;
GRANT "wotbot_app_<database name>" TO <database user>;
```

For database names longer than 52 characters, or with characters other than letters,
digits, `-` and `_`, the name ends in a hash; the migration's error message shows it.

Roles belong to the whole Postgres server, and members of this one can read and change every
tenant's data in its database. Grant it only to this installation's user. Create it on a new
server before restoring a backup there.

### Internal Thing IDs

The WoT runtime and virtual servient serve all tenants, so WoTBot names Things to them as
`urn:wotbot:thing:<tenant>:<Thing ID>`
([`tenants/thing_ids.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/tenants/thing_ids.py)). Everyone else
sees the Thing's own ID, except in SPARQL, where `GRAPH ?g` returns the internal one.

For contributors: Things, virtual Things and search entries are keyed by tenant and ID. Look
them up within a tenant with `tenant_key(thing_id)`; it fails across tenants. Routes take the
ID as `ThingInPath`
([`catalog/addressing.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/catalog/addressing.py)), which accepts
both forms.
