# Users and permissions

Members and admins belong to one tenant. Platform admins have a separate account outside
all tenants.

| Role | Scopes |
| --- | --- |
| `member` | `agent:invoke`, `things:read`, `things:operate`, `search:read` |
| `admin` | every scope except `platform:manage` |
| `platform_admin` | `platform:manage` only |

Members who [administer a group](sharing.md#group-admins) also have
`group-things:manage`. API keys never do.

Admins manage users under **Settings → Users** or through `/api/users` (`users:manage`), with
`email`, `role` (`member` or `admin`), `display_name` and `is_active`. Email addresses are
unique within a tenant; those of platform administrators are reserved. Nobody can change their
own role, or deactivate or delete themselves. Deactivating or deleting a user ends their
sessions.

## API keys

A key a user creates belongs to them. It never has more scopes than their current role and
stops working when they are deactivated or deleted. Keys from the configuration, such as
`INIT_ADMIN_TOKEN`, have no owner. See also [when people leave](sign-in.md#when-people-leave).

## What the agent may do for someone

Over A2A and MCP the agent has the API key's scopes, capped by its owner's role. Each tool
needs the same scopes as the matching HTTP route
([`agent/tool_access.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/agent/tool_access.py)):

| Tools | Scopes |
| --- | --- |
| Read Things and live data, observe and subscribe | `things:read` |
| Write properties, invoke actions | `things:operate`, and the Thing [shared for use](sharing.md#sharing-things) |
| Search the catalog (`things_search`, SPARQL) | `search:read` |
| Add or change Things, virtual Things | `things:write` |
| Delete Things or virtual Things | `things:delete` |
| Add, change or delete Things of one's groups | `group-things:manage` |
| Search external sources and onboard from them | `sources:manage` (onboarding also `things:write`) |

The model is offered only the permitted tools, and any other call is refused before it runs. A
key with only `agent:invoke` therefore cannot use Things. A run that acts for nobody gets no
tools.

- **Code the agent runs** reaches devices with the same rights. Each execution gets a token for
  that person and tenant that only works on `/api/wot/runtime` and is revoked when the
  execution returns ([`auth/run_tokens.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/auth/run_tokens.py)).
- **Virtual Thing handlers** act for their virtual Thing and can read and operate Things of its
  tenant.
- **Live subscriptions** belong to the user or key that started them; nobody else can stop or
  stream them. They stop after an hour unless [renewed](../integrations/thing-api.md).
- **In development mode** the UI acts as a tenant administrator once you enter a workspace.

## Panels belong to whoever makes them

A panel belongs to its creator; a personal API key counts as its owner. Only the creator and
users with `things:write` can open it in the UI. Others get `404`. Panels without an owner are
visible to administrators only. [View links](../integrations/a2a-mcp.md#view-links-and-mcp-apps)
grant separate access.
