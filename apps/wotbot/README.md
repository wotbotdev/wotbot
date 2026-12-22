# WoTBot

`wotbot` is the Python agent service behind WoTBot. It builds the LangGraph assistant, owns the Thing registry, persists conversation and registry state, and provides worker roles used by the stack.

## What This Service Owns

- LangGraph agent assembly, routing, prompts, and tool binding.
- MCP and A2A task handling and HTTP APIs for Things, virtual Things, credentials, API keys, and panels.
- Postgres persistence for LangGraph checkpoints, thread metadata, Thing registry data, virtual Thing definitions, credentials, API keys, search vectors, and panels.
- Redis-backed Thing event outbox delivery and relaying of runtime events.
- The worker entrypoints for Thing indexing and the RDF service.

The administration UI proxies browser requests. MCP, A2A and Thing API clients connect to the backend.

## Runtime Shape

```text
ui
  -> wotbot FastAPI app
     -> LangGraph agent
     -> code-executor for run_code
     -> wot-runtime for Thing operations
     -> virtual-servient for produced virtual Thing TDs
     -> rdf-service for SPARQL/RDF graph queries
     -> Postgres / Valkey
```

MCP and A2A clients reuse the returned `contextId` to continue a conversation
with the same API key. It identifies the LangGraph thread and code-executor
session. Python variables remain available until the executor evicts the session.

## Agent Architecture

The graph is assembled in [`src/wotbot/agent/builder.py`](./src/wotbot/agent/builder.py). A router selects a branch, then the selected branch alternates between an LLM node and its allowed tools.

```text
START
  -> router
     -> things_llm -> things_tools -> things_llm -> END
     -> analysis_llm -> analysis_tools -> analysis_llm -> END
     -> virtual_things_llm -> virtual_things_tools -> virtual_things_llm -> END
```

- `things`: finding, inspecting and operating Things, control panels, external sources, onboarding, and hand-written Thing Descriptions.
- `analysis`: device/data analysis plus Python execution, dashboards, and general questions. It is the default when nothing else fits.
- `virtual_things`: standalone computed properties/actions and emitted virtual events backed by `wotbot.virtual_things` and produced by `virtual-servient`.

Prompts live in [`src/wotbot/agent/prompts`](./src/wotbot/agent/prompts). Tool grouping lives in [`src/wotbot/agent/tool_groups.py`](./src/wotbot/agent/tool_groups.py).

## Scheduling and automation

WoTBot runs nothing on its own schedule and does not act on events by itself. A scheduler or workflow tool (n8n, cron, a CI job) calls WoTBot over MCP or A2A with an API key, or uses the Thing routes under `/api/wot/runtime` directly. A virtual Thing can compute a value on each read or emit an event when a condition is met. Stacks that ran jobs before follow the [upgrade steps](../../README.md#upgrading-to-040).

## A2A and MCP

See [A2A and MCP setup](../../README.md#a2a-and-mcp) for connection URLs,
authentication, and how to retrieve results.

Both interfaces run in this API service. Shared execution and persistence live
in [`agent_api`](./src/wotbot/agent_api); [`a2a`](./src/wotbot/a2a) and
[`mcp`](./src/wotbot/mcp) adapt their respective protocols. Both hand requests
to the LangGraph assistant, whose router picks the branch and tools; external
agents never call WoTBot's tools directly. Generated panels use the existing
panel service and are returned as links to the UI.

### Finding and editing saved panels

When the tenant enables panels, MCP keys with `agent:invoke` and `things:read`
can use two read-only tools.

- `panel_search` accepts an optional case-insensitive title substring (`query`),
  exact `thingId`, `limit` (1–50, default 20) and `cursor`. It returns `panels`
  ordered by most recent update and a `nextCursor` for the same key and filters.
- `panel_get` takes a `panelId`. It returns the current title, IDs, timestamps
  and signed-in `panelUrl`. It also returns a `viewUrl` when view links are enabled
  and the calling key owns an artifact for that panel. Neither tool returns
  source code or attachment contents.

The creator (same key or account) and administrators with `things:write` can
find and revise the panel. Send the ID and the desired change to `ask_wotbot`
or A2A. The agent reads the saved definition with `get_web_interface` and
submits the complete HTML with `panel_id` and `base_version_id` to
`create_web_interface`. Omitted title, capabilities and attachments are preserved.
Validation failures and stale revisions leave the current panel unchanged.
A successful change saves the version and its artifact reference together in
PostgreSQL. The artifact records that version ID. Opening a view link continues
to load the current panel. Use the administration UI to restore an earlier version.

### View links and MCP Apps

Panels, Plotly charts and pictures in a result carry a `viewUrl`
(`<PUBLIC_UI_ORIGIN>/v/<token>`). It shows the result on a page of its own,
without signing in, so it also works inside other sites and chat clients.
The token is signed, names the artifact and the API key it was made for, and
does not expire: it works while the key is active, the artifact is retained and
the key's owner may still see it, all checked on every request. Revoking the
key revokes its views. Changing `VIEW_SIGNING_KEY` (by default derived from
`INTERNAL_API_KEY`) revokes every view.

The backend checks each view request against the key's current Thing visibility,
the tenant's panels setting and the panel's declared Thing, operation and
affordance. Each open frame has its own subscriptions. A panel may write properties and invoke actions only if the panel declares
those operations and the key has `things:operate`; Thing shares apply as
usual. Charts and pictures reach no devices. Charts are drawn on their own
panel host, like panels, and the panel validator's browser also draws a PNG of
each chart for clients that cannot show interactive results.

`/mcp/assistant` implements [MCP Apps](https://modelcontextprotocol.io/extensions/apps):
`ask_wotbot`, `task_get`, `task_resume`, `artifact_get` and `panel_get` point at one fixed
`ui://wotbot/view` page. Hosts that support MCP Apps show it with the tool
result, and it frames the result's view links. Its only permission is framing
`PUBLIC_UI_ORIGIN`; the views load their libraries, map tiles and device data
under WoTBot's own policy. Other hosts get the text and pictures as before.
View pages may be framed by any site; restrict that with
`VIEW_FRAME_ANCESTORS` on the UI (a CSP `frame-ancestors` source list).

### Delegated calls from a host application

For a host such as REGINA, use the deployment OIDC client for browser sign-in,
enable MCP and set `MCP_ALLOWED_HOSTS` to the internal host and port. Set
`WOTBOT_DELEGATION_FILE` to an operator-controlled YAML or JSON file. Leave
it unset to keep the usual API-key and invitation flows.

```yaml
tenant_id: regina
title: REGINA
audience: f13-api
agent_client: f13-agent-secret
required_role: agentic-orchestrator-access
admin_role: admin
groups:
  /region: /region/region-admins
  /town: null
tools: [ask_wotbot, task_get, task_resume, task_cancel, panel_search, panel_get, artifact_get]
```

This provisions one tenant using the deployment provider (`legacy`). The
provider must supply `tenant_id`, `realm_roles` and full `groups` paths in
both ID and access tokens. The role mapping controls tenant membership and
administration. They follow the most recently issued token: an older one that is
still valid never restores a removed role or group. The issuer and subject identify a person across both clients.
The account's unique `@oidc.invalid` label is never used to match an invitation.
Group entries map membership paths to optional administrator paths.

Keep the delegated endpoint internal. On `/mcp/delegated`, discovery lists
the configured tools without a user. Each invocation requires an RS256
Keycloak access token for the configured audience with `azp` equal to
`agent_client`. WoTBot retains a personal key record for task and artifact
ownership, discards the raw key and checks revocation on every invocation.
Revoking this key disables delegated MCP for that account.

A gateway forwarding the browser access token can set `X-Delegated-Read: 1`
on the Thing list, Thing detail, property read, panel list and panel embed
endpoints. These require `azp` equal to `OIDC_CLIENT_ID`. Other operations
reject this marker.

For embedded panels, `GET /api/panels` returns the caller's visible panel IDs,
titles and update times. Send `{"panel_id": "..."}` to `POST /api/panels/embed`
and load `/v/<token>` on the configured WoTBot UI origin in a frame. Keep the
Keycloak access token in the host application. Treat the frame URL as a bearer
credential. The response includes `expiresIn` in seconds. Renew before expiry
by including the same `token` in the POST body with a valid host access token.
The read-only grant in Redis expires after at most two minutes or at the
access token's expiry, whichever comes first. Renewal retains the version.
Omit the token to open the latest version. Access still depends on the active
account, panel ownership or administration rights, and the tenant's panel policy.

The host must restrict its gateway routes and handle approval for any tool
that can perform actions. The normal `/mcp/assistant` endpoint still requires
a WoTBot API key.

## Data attachments for generated panels

`create_web_interface` accepts an optional `data` mapping from attachment names
to artifact IDs returned by `run_code`. Export the computed result with
`save_artifact(..., mime_type="application/json")` or
`mime_type="application/geo+json"`. Panel JavaScript reads the decoded value
synchronously with `window.panelData.read("areas")`; `panelData.names()` lists
the available names. Each read returns a fresh copy.

The backend verifies the export size/checksum and strict JSON, stores the
original UTF-8 content, and delivers it separately from the agent-authored HTML.
The model sees only references and metadata. There is no coordinate copying,
extra browser network permission, or executor extension. A panel with attached
data can omit Thing capabilities; live Thing calls still require their usual
capability declarations. Limits are eight attachments and 8 MiB combined.

The tool returns reusable `panel-data-...` references in its `data` field.
Saved panel versions retain the snapshots referenced by these IDs even
after the source export expires or the conversation is deleted.
Edits receive references and HTML, never the attached content. Version restoration restores the corresponding references.
Omitting `data` during an AI edit preserves the current references automatically;
an explicit mapping replaces them. Snapshots share the existing operator/panel
access scopes. Temporary snapshots
expire with their source export and are pruned on subsequent imports; deleting
a panel removes snapshots no other panel or version uses.

## Panel browser validation

Generated panels, including live Thing and mixed live/attachment panels, must
pass a Chromium initialization check before `create_web_interface` stores or
returns their HTML artifact. The tool sends the
exact wrapped document and attached snapshots to the separate `panel-validator`
service. A failed check returns structured diagnostics to the agent. An unavailable
validator, timeout or unavailable external dependency withholds the artifact and
is reported separately from broken panel code.

The default WoTBot image includes Playwright, headless Chromium and its system
dependencies. The validator uses that same image with a separate command and
non-root user; it has no separate Dockerfile or image publication.
The image installs only Chromium's headless shell. A local Linux ARM64 build on
2026-09-21 grew from 857 MB to 1.63 GB in unpacked layers: about 770 MB for
Playwright, the browser and system dependencies. Services share these image layers.
Start it with `docker compose up --build -d panel-validator`. Compose configures
`PANEL_VALIDATOR_URL` for the backend and agent workers. For a backend running on
the host, use `PANEL_VALIDATOR_URL=http://localhost:8919` with the development
Compose override, or install `.[browser]`, run `playwright install chromium`, and
start the service:

```bash
uvicorn wotbot.panels.browser_validator:app --host 127.0.0.1 --port 8919 \
  --ws-max-size 134217728
```

The worker runs a new sandboxed Chromium process for each request, one request at
a time, with a 25-second hard deadline. Up to four more requests wait as long as
30 seconds for their turn; chart pictures may take only the first two places. Others
are refused as busy. It checks runtime/console errors, resource
failures, a completed nonempty `panelChecks` verdict, and a uniform blank screenshot
at 1000×650. After one second of observation it captures that viewport, resizes
the same panel to 390×650, observes another second and captures it again. This
does not reload the panel or repeat initial property reads. Each attempt saves its
diagnostics, self-checks, document hash and captured PNGs in Postgres. Screenshot bytes stay out of the generating
conversation and tool results. No user interaction testing is performed.
The readiness result is read-only from the moment the wrapper loads. A browser
pass requires individual passing assertions and both screenshots; a status label
without that evidence is rejected.
Direct manual panel API edits do not go through this creation-time gate.
The agent receives validation diagnostics for both creation and edits.

An independent model call reviews both viewport screenshots for empty content,
missing map tiles, rendered errors, clipped labels and overlap. Its findings are
**advisory**: definite and uncertain findings appear as warnings; they never
change the browser verdict or trigger automatic repair. Reviewer outages and
incomplete responses appear as unavailable, never as a clean review. This does
not verify facts, geography, underlying data, content below the viewport or controls.

`PANEL_VISUAL_REVIEW_ENABLED=true` enables this review by default when
`OPENAI_MODEL_SUPPORTS_VISION=true`. It reuses the configured model endpoint/key;
`PANEL_VISUAL_REVIEW_MODEL` optionally selects a different image-capable model on
that endpoint. An explicit override declares image support for that model.
The call gets only the two screenshots and a fixed rubric, with no generating
conversation, HTML or raw attachments. Visible device values can appear in those
images. Credentials remain in the backend/worker, never the validator. There is
one request, no provider retries, a 30-second deadline and a 2500-token output
limit. Each report records model, rubric version, latency, token usage and cost
when the provider reports it. Token counts are not billed cost.

Each panel has one initial attempt and at most two repairs in a user turn
(`PANEL_MAX_REPAIRS`, default 2).
Accounting uses checkpointed tool history, so changing a title or attachment does
not reset a failed attempt. Static and attachment failures count too. Inconclusive
or unavailable checks stop retries immediately, and simultaneous panel calls are
rejected so they cannot race the limit. After success, a separate panel can start
its own budget; a new user message also starts a fresh budget. Direct programmatic
calls without conversation history return no automatic retry permission.
Missing or expired export IDs are repairable attachment failures; executor
connection failures and server outages stop retries as unavailable.

Reports expire
after 30 days, become inaccessible on expiry and are pruned when any tenant saves
a later report.
Deleting their source conversation also deletes them. A report is limited to 128 KiB and
each PNG to 4 MiB. Saving evidence must succeed before delivery. Read endpoints
`/api/panel-validation/{id}` and `/api/panel-validation/{id}/screenshot` use the
existing panel read scope and private, uncached responses. The screenshot endpoint
accepts `?viewport=normal` (default) or `?viewport=narrow`. External A2A/MCP
conversation evidence is excluded from these routes.

Live panels read real property values through a restricted bridge. A private
WebSocket connects the validator to the calling backend/agent process, which
keeps the runtime credentials and invokes only `read_property`. Both ends enforce
the panel's declared Thing IDs, property names and `readProperty` capability;
URI variables and decoded JSON/binary values follow the UI bridge's contract.
The check allows at most 20 reads, with a five-second timeout per read within the
overall deadline. Runtime failures make validation inconclusive even if the
panel catches the error. Raw property responses are not copied into the tool
result; visual findings may quote text visible in the screenshots.

Writes, actions, property observations and event subscriptions are blocked during
validation and listed as untested in the result. Attempting them during loading
makes the verdict inconclusive and withholds the artifact. Controls are never
clicked: a panel can pass initialization with an action button whose interaction
remains untested. The agent is instructed to use reads for initial state and
wait until rendering finishes before calling `panelChecks`.

Chromium retains its sandbox. The container runs without backend credentials
or persistent storage. Its read relay cannot invoke runtime mutations. Its CSP
matches the UI's policy, and network interception permits only the approved HTTPS dependencies,
checking redirect targets before fetching them. The worker's two synthetic origins
match the production iframe's cross-origin relationship and sandbox flags; they
do not reproduce deployment-specific permissions or authentication. The
[Playwright seccomp profile](https://github.com/microsoft/playwright/blob/v1.63.0/utils/docker/seccomp_profile.json)
is vendored in `deploy/panel-validator-seccomp.json` (license in the sibling
`panel-validator-seccomp.LICENSE`), with `chroot` additionally
allowed so Chromium can enter its own sandbox while container capabilities are
dropped. Hosts must support unprivileged user namespaces; browser launch failures
fail validation instead of disabling the sandbox.
Use the root Compose entrypoint, or set `PANEL_VALIDATOR_SECCOMP_PROFILE` to the
profile's absolute path when using a different Compose project directory.

See [browser tests](tests/browser/README.md) for regression commands.

## Persistence And Migrations

The application schema is owned by Alembic migrations in [`src/wotbot/migrations`](./src/wotbot/migrations). They ship inside the `wotbot` package so `alembic upgrade head` resolves them in every install mode. App startup calls `alembic upgrade head`, so API, worker, and indexer processes share the same schema path.

The schema of 0.4.0 starts with `0001_initial`: the statements in [`0001_initial.sql`](./src/wotbot/migrations/versions/0001_initial.sql), Postgres's own dump of the schema, plus the database role and the default tenant. Later changes are new revisions on top of it. A database of WoTBot 0.3 or earlier carries revisions this chain does not know; startup refuses it instead of guessing (see [Upgrading to 0.4.0](../../README.md#upgrading-to-040)).

Run migrations manually from `apps/wotbot` when needed (the config lives in the package, so pass it with `-c`):

```bash
python -m alembic -c src/wotbot/alembic.ini upgrade head
python -m alembic -c src/wotbot/alembic.ini current
python -m alembic -c src/wotbot/alembic.ini check
```

LangGraph checkpoints use `AGENT_STATE_DATABASE_URL` when set, otherwise `REGISTRY_DATABASE_URL`. Keep `SEARCH_VECTOR_DIMENSIONS` stable for an existing database: the pgvector column is created with that size.

## Development

### With Docker Compose

```bash
docker compose up -d wotbot
docker compose exec wotbot sh -lc "cd /app && python -m pytest tests"
```

The dev override builds the local image, bind-mounts source, migrations, and tests, and runs the API with reload.

### Directly

```bash
cd apps/wotbot
pip install -e ".[dev]"
wotbot serve --reload
```

Other local process roles:

```bash
wotbot thing-indexer
wotbot rdf-service
```

Container-backed integration tests start disposable pgvector Postgres and Valkey services:

```bash
.venv/bin/python -m pip install -e "apps/wotbot[test]"
.venv/bin/python -m pytest -c apps/wotbot/pyproject.toml \
  apps/wotbot/tests/integration -m integration
```

## Environment

The root [`.env.example`](../../.env.example) documents required and optional settings. Runtime settings are defined in [`src/wotbot/core/settings.py`](./src/wotbot/core/settings.py). [`src/wotbot/core/config.py`](./src/wotbot/core/config.py) keeps the legacy cached `get_settings()` import path.

Common groups:

- LLM and embedding settings, including the main model's image-input capability.
- Shared internal API keys and registry tokens.
- Postgres, pgvector, and LangGraph checkpoint configuration.
- Redis, WoT runtime, virtual-servient, RDF service, and event stream settings.
- Code-executor URL, timeout, and retry settings.
- Reasoning-effort settings (see below).

### Reasoning effort

`REASONING_EFFORT_ENABLED`, `REASONING_EFFORT_LEVELS` (comma-separated allow-list), and `REASONING_EFFORT_DEFAULT` let a reasoning-capable model (o-series, gpt-5, etc. — whatever's behind `OPENAI_MODEL`/`OPENAI_API_BASE_URL`) be told how hard to think. `REASONING_EFFORT_DEFAULT`, when set, becomes the baseline `reasoning_effort` on every LLM call ([`src/wotbot/core/llm.py`](./src/wotbot/core/llm.py)). It must be one of `REASONING_EFFORT_LEVELS`. Disabled by default. There's no standardized way to query which levels a given model/endpoint actually supports — this allow-list is how an operator declares it.

`REASONING_EFFORT_STYLE` controls *how* the resolved level is sent, since not every backend speaks the OpenAI field the same way: `openai` (default) sends the level as the `reasoning_effort` request field. `qwen` instead sets Qwen's own `enable_thinking` chat-template flag via `extra_body` — vLLM is supposed to translate `reasoning_effort` into that automatically, but it's known to be unreliable for Qwen3.5 specifically ([vllm-project/vllm#35574](https://github.com/vllm-project/vllm/issues/35574)), so this talks to the model natively instead. The mapping lives in [`src/wotbot/core/reasoning_effort.py`](./src/wotbot/core/reasoning_effort.py). Qwen's switch is binary, not graduated: the literal level `"none"` means thinking off, every other configured level means on — so a Qwen deployment typically only needs `REASONING_EFFORT_LEVELS=none,think` (or similar) rather than the full OpenAI-style scale.

## Tenants

Several organizations can share one deployment, each in its own tenant. Tenancy is always on: a single-organization deployment simply has one tenant, `default`, which the first migration creates and which cannot be deleted.

- Each workspace API key belongs to exactly one tenant. Requests made with it, including A2A and MCP agent runs, only see that tenant's Things, discovery sources, search results, conversations and SPARQL results.
- Thing IDs are unique within a tenant. Two tenants can register the same device under the same ID, each with its own document and credentials, and neither notices the other.
- Internal services (WoT runtime, virtual servient) read every tenant's Things. A Thing's own ID does not say whose it is, so WoTBot gives them an internal one with the tenant in it, `urn:wotbot:thing:<tenant>:<Thing ID>` ([`tenants/thing_ids.py`](./src/wotbot/tenants/thing_ids.py)). They cannot use the plain ID. WoTBot converts in both directions: users, agents, panels, handlers and API clients only meet the Thing's own ID, with one exception: it also names the Thing's graph in the knowledge graph, so `GRAPH ?g` returns it.
- A tenant's `prompt_extra` is added to every agent prompt in that tenant, after `AGENT_SYSTEM_PROMPT_EXTRA`.
- A tenant's `branding` holds white-label settings for the UI: `app_name`, `logo_url` (https only) and `primary_color` (`#rrggbb`). They are stored and validated but not rendered yet. Updating `branding` replaces the whole object; `{}` clears it.
- Per-Thing credentials belong to the tenant of their Thing and can only be stored for a Thing the caller's tenant can see. Keys and users with `keys:manage` (admins) list and revoke every API key of the active tenant, whoever created it. This includes integration keys from before tenants existed, which belong to no account.
- Panels and virtual Things belong to a tenant too. Panel hosts render a panel by its unguessable ID through the UI server, in any tenant. The virtual servient writes each virtual Thing into the tenant that owns it.
- Active API keys, Things, virtual Things, discovery sources, users and panels block deletion. Deletion waits for tracked local runs to stop and closes the Python sessions for all remaining threads. If the executor is unavailable, tenant deletion returns HTTP 503 and retains the thread records for a retry. Cleanup removes revoked keys, MCP and A2A conversations, checkpoints, run tokens, temporary panel data and remaining search chunks. The default tenant cannot be suspended or deleted.

Postgres enforces the boundary itself with row-level security, on top of the central ORM filter. Every table with tenant data (Things, their credentials, discovery sources and their credentials, the search index, users and their groups, panels, virtual Things) has a policy that admits only rows of the tenant set for the current transaction. Runtime connections switch to a role of this database, `wotbot_app_<database name>`, which has no superuser or `BYPASSRLS` rights, so the policies apply even if `REGISTRY_DATABASE_URL` names a superuser or the owner of the tables. A query that does not set a tenant sees no tenant rows. Migrations, the LangGraph checkpointer and the plain psycopg pool keep the configured user's full rights. The application alone protects API keys, login sessions and run tokens (looked up before the tenant is known), conversation threads, the tasks, messages, artifacts and subscriptions of the agent API, the Thing event outbox, and the LangGraph checkpoints with the content of every conversation. Code that reads those tables must check the tenant or owner itself.

Tenant foreign keys keep concurrent writes from leaving orphaned data when a tenant is deleted. Tenant and ID together are the key of Things, virtual Things and search entries. Code that looks one up by ID must do so within a tenant, with `tenant_key(thing_id)`; across all tenants that fails instead of finding somebody's. Routes about a Thing take its ID as `ThingInPath` ([`catalog/addressing.py`](./src/wotbot/catalog/addressing.py)), which also accepts the internal ID from the services.

The first migration creates the role and grants it to the configured user, which therefore needs `CREATEROLE` (or superuser) the first time. On managed Postgres without that right, have an administrator run `CREATE ROLE "wotbot_app_<database name>" NOLOGIN; GRANT "wotbot_app_<database name>" TO <database user>;` beforehand. For database names longer than 52 characters or with other characters than letters, digits, `-` and `_`, the role name ends in a hash instead; the migration's error message shows it. The role may use WoTBot's own tables and no others in the schema.

Roles belong to the whole Postgres server, and whoever is a member of this one can read and change every tenant's data in its database. Grant it only to that installation's database user. Before restoring a backup on another server, create the role there.

The service refuses to start if its connections would bypass row-level security or cannot switch to the role, or if a policy on a tenant table is missing, was changed or was added.

### Platform controls

Open **Platform administration → Tenants** at `/platform` to create a tenant, edit its guidance and branding, assign profiles, manage features, suspend or reactivate access and delete an empty tenant. The same operations use `POST /api/tenants`, `PATCH /api/tenants/{id}` and `DELETE /api/tenants/{id}`. Platform administrators have no workspace access. Signed-in sessions and keys cannot select a different tenant using `X-WoTBot-Tenant`.

- Include `"administrator": {"email":"ada@example.org"}` during creation to add the first administrator in the same transaction. Use **Administrators** or `GET` and `POST /api/tenants/{id}/admins` to list and invite tenant administrators. Use `PATCH` or `DELETE` on `/api/tenants/{id}/admins/{user_id}` to edit, deactivate or remove one. Ordinary members stay in the tenant's user directory.
- `GET /api/platform/keys`, `POST /api/platform/keys` and `DELETE /api/platform/keys/{id}` manage platform-only keys. Supply a name and optional `expires_at` on creation. Copy the returned secret once. Rotate the bootstrap key in deployment configuration, restart and revoke the superseded key.
- **Audit log** reads `GET /api/platform/audit-logs` with optional `tenant_id`, `actor`, `action`, `since`, `until`, `offset` and `limit` filters. The time range includes the start and excludes the end. The application role can append and read records. Deleting a tenant retains its audit history.
- Without sign-in the UI starts at platform administration. **Enter workspace** on an active tenant starts a development session, including for `default`. The UI uses a separate internal credential and records entry and exit. **Return to platform** clears the selection. Anyone with access to this UI has development privileges.
- In the workspace, `tenant:manage` changes the tenant's title, description, `prompt_extra` and `branding` through `PATCH /api/tenant`. A tenant key may read its tenant with `GET /api/tenant`.

All tenants start active with every feature enabled and the deployment's default models. For example, send this body to `PATCH /api/tenants/example-team` to change a subset of the settings.

```json
{
  "inference_profile": "example-team",
  "features": {"code_execution": false, "panels": false}
}
```

Omitted features retain their values. Use `"inference_profile": null` to return to the deployment defaults. The profile list at `GET /api/inference-profiles` shows names and model IDs to platform admins. A tenant admin can edit the usual metadata on `/api/tenant`. Only platform admins can assign profiles, change features or change status.

| Feature | Effect when disabled |
| --- | --- |
| `external_discovery` | Blocks external source discovery and onboarding. The local catalog remains searchable. |
| `thing_operations` | Blocks property writes and action calls. Read access still follows Thing sharing. |
| `code_execution` | Blocks Python and computed virtual handlers. |
| `virtual_things` | Blocks virtual handlers and creation. |
| `panels` | Blocks panel creation, editing and rendering, including a direct panel URL. |

Feature switches restrict the permissions already granted by role, key scopes and Thing sharing. Authorized cleanup and cancellation remain available to active tenants. Changes apply to the API and the tools available to the agent.

Set `"status": "suspended"` to stop tenant access through sessions, keys, MCP and A2A. Suspension keeps data and credentials. It cancels the tenant's running agent turns. External operations already dispatched may finish. Set `"status": "active"` to restore access.

The database policy takes effect immediately. If cancelling the running turns fails, the admin API reports `sync_pending: true` and Settings shows **Sync pending**. The API retries pending updates every 15 seconds, including after a restart. A newer change stays pending until its own update succeeds.

### Configuring inference profiles

**Upgrading an existing override?** Remove `livekit-agent: *inference` and
`job-worker: *inference` from `deploy/compose.inference.yaml` before running
Compose. The base file no longer defines these services, so the old entries fail
validation. See [upgrading to 0.4.0](../../README.md#upgrading-to-040).

Copy [the YAML example](../../deploy/inference-profiles.example.yaml) and supply OpenAI-compatible endpoints and model IDs. Use separate environment variable names for chat and embedding credentials. Keep secret values outside the YAML, the tenant database and the shared Compose environment file.

For Docker Compose, save the following as `deploy/compose.inference.yaml`. Run `docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.inference.yaml up -d` from the repository root to mount the same configuration for each inference service. Put credentials in a private environment file outside the repository. Set `PROFILE_FILE` and `PROFILE_SECRETS` to absolute host paths before starting Compose.

```yaml
x-inference: &inference
  env_file:
    - ${PROFILE_SECRETS}
  volumes:
    - ${PROFILE_FILE}:/etc/wotbot/profiles.yaml:ro
  environment:
    WOTBOT_INFERENCE_PROFILES_FILE: /etc/wotbot/profiles.yaml
services:
  wotbot: *inference
  thing-indexer: *inference
```

Restart these processes together after changing the file or rotating credentials. Keep the default models configured for unassigned tenants. Without `WOTBOT_INFERENCE_PROFILES_FILE`, the profile list is empty. A missing credential or incompatible declared embedding dimension fails startup. A missing assigned profile prevents inference with that profile. Reassign tenants before removing a profile.

Embeddings must match the existing `SEARCH_VECTOR_DIMENSIONS`. Changing the embedding endpoint or model schedules a tenant-only rebuild. Reactivation also rebuilds the index to catch skipped events. The indexer checks assignments every 15 seconds. A rebuild keeps what it has indexed and continues there after an interruption. A Thing that cannot be indexed, for example because its summary exceeds the embedding model's input limit, does not stop the others: the index becomes `partial`, search works without that Thing, and the indexer log names it. Retries back off, up to 10 minutes while the index is `failed` and up to a day while it is `partial`. Changing the Thing indexes it again at once. Semantic search returns HTTP 503 while the index is pending, rebuilding, failed or incompatible. Check the index status in **Platform administration → Tenants** or `GET /api/tenants/{id}`. A chat model change alone leaves compatible vectors intact. When a profile is reassigned, existing agent runs stop at their next policy check. Start a new run to use the new credentials. Calls already sent to a provider may finish.

## Users

Members and tenant admins belong to one tenant. Platform admins have a separate account outside all tenants.

| Role | Scopes |
| --- | --- |
| `member` | `agent:invoke`, `things:read`, `things:operate`, `search:read` |
| `admin` | every scope except `platform:manage` |
| `platform_admin` | `platform:manage` only |

A member who [administers a group](#group-admins) also has `group-things:manage` for as long as they do. It is not a role, and no API key ever has it.

Keys with `users:manage` add, change and remove the users of their tenant through `/api/users` (`email`, `role` of `member` or `admin`, `display_name`, `is_active`). Email addresses are unique within each tenant. Platform administrator addresses are reserved. Nobody can change their own role, deactivate or delete themselves. Platform accounts never appear in tenant user lists. Deactivating or deleting a user ends their sessions.

### What the agent may do for someone

For A2A and MCP, the agent acts with the API key's scopes, capped by its owner's role. In development mode the UI acts for the operator with tenant administrator scopes after explicit workspace entry. The agent's tools run inside this service, so the scope checks of the HTTP routes don't cover them; instead each tool needs the same scopes as the matching route ([`agent/tool_access.py`](./src/wotbot/agent/tool_access.py)):

| Tools | Scopes |
| --- | --- |
| Read Things and live data, observe and subscribe | `things:read` |
| Write properties, invoke actions | `things:operate`, and the Thing [shared for use](#sharing-things) |
| Search the catalog (`things_search`, SPARQL) | `search:read` |
| Add or change Things, virtual Things | `things:write` |
| Delete Things or virtual Things | `things:delete` |
| Add, change or delete Things of one's groups | `group-things:manage` |
| Search external sources and onboard from them | `sources:manage` (onboarding also `things:write`) |

The model is only offered the tools the person may use and is told what they may not do. A call to any other tool is refused before it runs, whether it comes from A2A or MCP. A run that has nobody to act for may use no tools at all.

`things:operate` is what writing properties and invoking actions takes, over HTTP (`/api/wot/runtime`) as well as through the agent; members and admins have it. A key with only `things:read` can read and observe but not act. Keys that had `things:write` received `things:operate` when it was introduced.

Code the agent runs (`run_code`) reaches devices with the same rights: each execution gets a short-lived token for the person and tenant it runs for, limited to reading and operating Things, which the code executor presents to `/api/wot/runtime` ([`auth/run_tokens.py`](./src/wotbot/auth/run_tokens.py)). The token works for those device routes only and is revoked when the execution returns. Virtual Thing handlers act for their virtual Thing: they read and operate Things of its own tenant.

Live subscriptions (observing a property, subscribing to an event) belong to whoever started them, the user or key in the tenant they act in. Only they can stop one or stream its events; for anyone else its ID behaves like one that does not exist. A subscription nobody renews stops after an hour; see the [Thing API](../../README.md#thing-api).

So a member can ask about, search and read the Things shared with them through the agent and operate those shared for use, but not change the catalog or use discovery sources. An API key that only has `agent:invoke` can no longer use the agent's Thing tools: give it the scopes it needs, such as `things:read` and `search:read`.

### Sharing Things

Things (devices, datasets, APIs, dataspace assets, MCP tools) are managed by the tenant's admins, and those that belong to a group also by [its admins](#group-admins). Whoever may change or delete Things or their credentials (`things:write`, `things:delete`, `credentials:read`, `credentials:write`), sees and operates every Thing of the tenant. Everyone else, members and keys without those scopes, sees a Thing only once it is shared with them, with a group they are in or with the whole tenant, at one of two levels:

| Level | May |
| --- | --- |
| `view` | see the Thing, find it in search, read its properties, observe and subscribe |
| `use` | also write its properties and invoke its actions, with the credentials stored for it, which they never see |

A new Thing is shared with nobody. Admins share it from the Thing's page in the UI (**Share**), with everyone in the tenant, with groups and with particular members, in any combination; the highest level counts. `GET /api/thing-shares/{id}` lists a Thing's shares and `PUT /api/thing-shares/{id}` replaces them (both need `things:write`), with a body like `{"shares": [{"user_id": "<user id>", "level": "use"}, {"level": "view"}]}`; a share with a `group_id` is for that group, and one with neither for everyone in the tenant. Shares go away with their Thing, user or group. When the migration introduced sharing, every existing Thing was shared with its whole tenant to view.

Thing listings and details say what the caller may do: `access` is `manage`, `use` or `view`. Managers also get `sharing`, with the level shared with everyone in the tenant (or `null`) and how many groups and people have a share of their own; members do not learn who else has access. Virtual Thing definitions (handler code, config, capability grants) are for those who may change Things; reading a virtual Thing's property needs the Thing to be visible.

Postgres enforces this like the tenant boundary ([`catalog/sharing.py`](./src/wotbot/catalog/sharing.py)): each transaction carries whether the caller manages Things and who they are, and policies on `things`, the search index and Thing credentials admit only what the caller may see. Raw SQL, search, SPARQL, agent tools and code all see the same Things. Only Thing managers can write Things, shares, groups or credentials, and only they see credentials; group admins only those of their groups' Things. Writing a property or invoking an action is checked against the share before WoTBot forwards it to the WoT runtime (`403` for a Thing shared to view). Code that acts for nobody sees only Things shared with the whole tenant; background services that need every Thing, such as the search indexer, act for the operator.

### Groups

Admins create groups under **Settings → Groups** and put members of the tenant into them. Whoever joins a group sees the Things shared with it at once, and whoever leaves it loses that access. Deleting a group takes its shares along. Groups only decide about Things: conversations and panels stay with their owners, and a member's role does not change.

`GET` and `POST /api/groups` list and create groups, `PATCH` and `DELETE /api/groups/{id}` rename and delete one, and `PUT` and `DELETE /api/groups/{id}/members/{user_id}` change who is in it. Being in a group gives access to Things, so all of them need both `users:manage` and `things:write`. Members cannot list groups; Postgres shows them only their own memberships.

A group can take its members from a group of the sign-in provider instead: link it with `login_group`, in the group's dialog or with `PATCH /api/groups/{id}` and e.g. `{"login_group": "/lakeside"}`. At every sign-in WoTBot puts the person into exactly those linked groups that the ID token names. A name starting with `/` is a path, as Keycloak sends them, and includes the groups below it. Linking removes members added by hand, and while a group is linked nobody can be added or removed by hand (`409`). `null` unlinks it and keeps the members it has. WoTBot ignores the provider's groups that no group is linked to and creates none by itself.

### Group admins

A group's admins manage the Things that belong to it, besides the tenant's admins: they add, change, delete and share them and keep their credentials. Tenant settings, users, groups, sources and virtual Things stay with the tenant's admins. A tenant admin who also administers a group keeps all their rights.

Admins are chosen among the group's members, in the group's dialog or with `PUT` and `DELETE /api/groups/{id}/admins/{user_id}` (`404` for someone who is not a member). A group linked to the sign-in provider can take its admins from the provider too: set `admin_login_group`, e.g. `{"admin_login_group": "/lakeside/admins"}`. Whoever is in that group becomes a member and an admin at each sign-in, even without being in `login_group`, and while it is set nobody is made admin by hand (`409`). Setting it resets the admins chosen by hand; `null` unlinks it and keeps them. It needs `login_group`, and unlinking `login_group` unlinks it as well.

A Thing belongs to at most one group. A Thing a group admin adds belongs to their group and is shared with it to view. Someone who administers several groups names one with `?group_id=` on `POST /api/things` or `PUT /api/things/{id}`, and gets `422` with the choices otherwise. Tenant admins add Things to no group unless they name one. `group_id` in the body of `PUT /api/thing-shares/{id}` moves a Thing to another group, or to none with `null`; group admins move Things only among their own groups. Virtual Things belong to no group (`409`). Deleting a group leaves its Things with the tenant's admins.

Group admins share their groups' Things with those groups and the people in them, and with nobody else (`403`). They see the Things' other shares, without the names of groups and people outside their own, and may stop them but not change them. `GET /api/thing-shares/{id}` names the Thing's `group` and offers them, in `may_share_with`, their groups and those groups' members; they cannot list the tenant's users or groups.

Being a group admin gives a member's session `group-things:manage`; whoever stops being one loses it with their next request, and so does their running code. API keys never get it, whoever owns them. In Postgres the policies on Things, shares, credentials and groups admit an admin of the Thing's group; two functions, `wotbot_administers_group` and `wotbot_administers_thing`, answer that for them, and only WoTBot's database role may call them. A missing or changed function stops WoTBot from starting, like a missing policy.

### Panels belong to whoever makes them

A panel belongs to its creator. A personal API key counts as its owner.
The creator and users with `things:write` can open the panel in the administration
UI. Other users receive a 404. Only administrators can see panels without an owner.
[View links](#view-links-and-mcp-apps) grant separate access to the result.

### Sign-in

WoTBot delegates authentication to OpenID Connect. Set `WOTBOT_AUTH_MODE=oidc` (the default), a distinct `INTERNAL_API_KEY`, `PUBLIC_UI_ORIGIN` and the operator’s `PLATFORM_ADMIN_EMAILS`. Explicit `WOTBOT_AUTH_MODE=development` enables unrestricted local development access. Missing or invalid provider configuration in OIDC mode stops API startup. Provider outages affect sign-ins through that provider.

Use [named providers or bundled Dex](../../deploy/dex/README.md). The API loads `WOTBOT_OIDC_PROVIDERS_FILE` at startup and selects `WOTBOT_PLATFORM_OIDC_PROVIDER` for platform sign-in. Existing `OIDC_ISSUER` and `OIDC_CLIENT_ID` settings define the reserved `legacy` provider with the original callback. Named providers use `<PUBLIC_UI_ORIGIN>/api/auth/callback/{provider_id}`. Register `<PUBLIC_UI_ORIGIN>/login` for post-logout redirects.

1. `/login` asks for a tenant ID. `/t/{tenant_id}/login` and `/platform/login` start sign-in directly. The UI sends `POST /api/auth/login` with `{"context":"tenant","tenant_id":"acme","return_to":"/settings"}` or `{"context":"platform"}`. A one-use state, PKCE verifier, nonce, destination and provider version are bound for ten minutes. The browser holds a matching HttpOnly state cookie.
2. The UI sends the code, state, provider ID and optional response issuer to `POST /api/auth/callback`. Both routes require the UI server credential. The backend checks the intended provider before redeeming the code and validates the signed token, exact issuer, audience, expiry and nonce.
3. Identity matching is scoped to the destination. A verified email can bind an invitation on first login. Subsequent logins require the bound issuer and subject. If the tenant has a rule for joining, someone who meets it gets a new member account instead of being refused. Only the platform login can provision an allowlisted platform account. Removing that address from the list disables platform access after restart. Each tenant has independent invitations, roles and ownership even if the same person uses one provider across several tenants.
4. A WoTBot session lasts up to `SESSION_TTL_HOURS`. Logout revokes it and uses the original provider’s logout endpoint if available. A provider assignment change ends tenant sessions and invalidates outstanding logins. Changing a provider’s credentials or settings invalidates existing sessions through its configuration version.

#### Managing authentication

Platform administrators list providers and assignments at `GET /api/platform/auth-providers` and test discovery and signing keys at `POST /api/platform/auth-providers/{id}/test`. The answer names configured scopes that the provider does not offer (`missing_scopes`); many providers then refuse every sign-in, so leave those out of `scopes`. The interactive test uses `?interactive=true` and a separate browser tab. It verifies an actual sign-in without issuing a session or binding an account, and shows the email address, groups and other claims that arrived. Test using an authorized account for that provider.

Provide `oidc_provider` on `POST /api/tenants` in OIDC mode. To change it, send `PATCH /api/tenants/{id}` with e.g. `{"oidc_provider":"customer"}` or use **Tenants → Manage → Authentication**. The pre-created default tenant and development tenants without a provider remain inaccessible until assigned. No fallback provider is selected.

After switching providers, verify each identity independently. Platform administrators use **Administrators → Reset identity** for tenant admins (`POST /api/tenants/{id}/admins/{user_id}/reset-identity`). Tenant admins do the same for members in **Settings → Users** (`POST /api/users/{user_id}/reset-identity`). This ends the account’s sessions and lets the next verified sign-in for that address bind the new identity. Review the audit log for assignment and reset events. Account IDs, panel ownership and API keys remain unchanged. Revoke integration keys separately if ownership is changing.

#### Who can join

By default only people an administrator invited can sign in. With a rule for joining, others get an account at their first sign-in. Platform administrators set it under **Tenants → Manage → Authentication** or with `join_rule` on `POST /api/tenants` and `PATCH /api/tenants/{id}`:

- `{"group": "/region"}` admits everyone in this group of the provider. Its claim is `groups_claim` of the provider (`OIDC_GROUPS_CLAIM` for `legacy`), `groups` by default.
- `{"claim": "tenant_id", "value": "valley"}` admits everyone with this value in a claim of the ID token. Claims that people can often edit themselves, such as `name`, are refused.
- `null` admits only invited people.

New accounts are members and need a verified email address that no other account of the tenant has. The rule is checked again at every sign-in: whoever no longer meets it is refused, and their sessions and memberships from the login end. Invited people do not have to meet it. Removing the rule keeps the accounts that exist. Someone who was removed but still meets the rule gets a new account, so deactivate them instead. Their API keys depend on [signing in now and then](#when-people-leave). Nobody becomes an administrator this way, and WoTBot creates no tenants from a login.

Only the ID token counts. A provider that leaves out the groups claim, also because there are too many groups, grants no groups.

#### When people leave

While someone works, WoTBot asks the sign-in provider every 10 minutes whether they still may. It redeems the refresh token that came with the sign-in:

- **Accepted:** the session goes on, and groups and the rule for joining are applied as at a sign-in. A provider that sends no ID token with the answer only confirms the session.
- **Refused:** the session ends. This also happens if the person was idle for longer than the provider allows, so it has no effect on their API keys.
- **Rule for joining no longer met:** all sessions of that person end, and their API keys pause at once.
- **No answer:** people can keep working for an hour after the last one. After that, requests are refused until the provider answers again.

An open browser tab counts as work while it is visible. Streams of device values and events end at most a minute after the session, with the next event.

This needs a refresh token. Keycloak sends one by default. Dex and Microsoft Entra ID need `offline_access` in `scopes`. Do not add it for Keycloak: its offline tokens outlive a logout. The test sign-in shows whether a token arrives. Without one, sessions are not checked and last up to `SESSION_TTL_HOURS`. WoTBot stores the token encrypted with a key derived from the session token, which only the browser's cookie holds, so a copy of the database does not reveal it.

Nobody can ask the provider about a person who is not signed in. API keys of people who joined by the rule therefore pause 30 days after the provider last confirmed them, and work again after their next sign-in. A paused key gets `403` with an explanation (`401` over MCP). **Settings → Users** and **API keys** warn a week before. Keys of invited people never pause; deactivate or remove these accounts when someone leaves.

#### Customer domains

Use [tenant routing](../../deploy/tenant-routing.md) to bind a UI domain to a tenant or accept a tenant from a trusted reverse proxy on designated hosts. The central login remains available. The UI loads the routing table through the internal `GET /api/auth/routing` endpoint. Platform tenant responses include `login_url` when routing is enabled. A null value means the central direct link applies.

#### The default tenant's sign-in

With both `OIDC_ISSUER` and `OIDC_CLIENT_ID` configured when the database is created, the default tenant starts with the `legacy` provider. Otherwise, assign a provider under **Tenants → Manage → Authentication** before inviting the first tenant administrator. Platform sign-in uses `WOTBOT_PLATFORM_OIDC_PROVIDER` independently.

The routes the UI server calls on someone's behalf (discovery downloads, the configuration report) require the user's session when sign-in is enabled. Development mode uses `INTERNAL_API_KEY`. The configuration report needs `platform:manage`.

A signed-in user calls the API with a session token (`wbs_…`) instead of an API key. API keys a user creates belong to that user: they stop working when the user is deactivated or deleted, and never have more scopes than the user's current role. Keys from configuration, such as `INIT_ADMIN_TOKEN`, have no owner.

## Security Boundary

`wotbot` assumes an internal-service deployment model. Public traffic should terminate at `ui`, with `wotbot`, `code-executor`, `wot-runtime`, `virtual-servient`, `rdf-service`, Postgres, and Valkey kept off the public internet.

Shared internal credentials protect service-to-service calls when configured. Registry API keys are intended for registry management and search, not direct unrestricted device control.

## Important Files

- [`src/wotbot/api/main.py`](./src/wotbot/api/main.py): FastAPI app composition.
- [`src/wotbot/cli.py`](./src/wotbot/cli.py): process role entrypoint.
- [`src/wotbot/agent`](./src/wotbot/agent): graph builder, nodes, prompts, and tools.
- [`src/wotbot/catalog`](./src/wotbot/catalog): Thing registry, credentials, validation, and event outbox.
- [`src/wotbot/panels`](./src/wotbot/panels): generated panel rendering, persistence, versions, and validation.
- [`src/wotbot/rdf`](./src/wotbot/rdf): RDF graph indexing and SPARQL query service.
- [`src/wotbot/threads`](./src/wotbot/threads): metadata and titles of A2A and MCP conversations.
- [`src/wotbot/search`](./src/wotbot/search): embedding and vector search for Things.
- [`src/wotbot/thing_indexer`](./src/wotbot/thing_indexer): Thing indexing worker.
- [`src/wotbot/virtual_things`](./src/wotbot/virtual_things): virtual Thing definitions, bindings, validation, and dispatch.
- [`src/wotbot/workers`](./src/wotbot/workers): process role implementations.
- [`src/wotbot/migrations`](./src/wotbot/migrations): Alembic migrations.

## Contributor Notes

- Keep the LangGraph stream wire contract and run lifecycle in
  `wotbot.threads.runs`.
- Keep thread ids aligned across UI, LangGraph, and code execution.
- Keep prompts concise and prefer clearer tool boundaries over longer instructions.
- Treat schema changes as migration changes and verify with `alembic check`.
- Keep direct device/runtime access behind internal services.
