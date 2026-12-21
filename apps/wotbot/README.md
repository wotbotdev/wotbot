# WoTBot

`wotbot` is the Python agent service behind WoTBot. It builds the LangGraph assistant, owns the Thing registry and automation job backend, persists conversation and registry state, and provides worker roles used by the stack.

## What This Service Owns

- LangGraph agent assembly, routing, prompts, and tool binding.
- Backend API composition for chat transport, threads, Things, virtual Things, credentials, API keys, jobs, panels, media, and speech.
- Postgres persistence for LangGraph checkpoints, thread metadata, Thing registry data, virtual Thing definitions, credentials, API keys, search vectors, panels, and jobs.
- Redis-backed job events, Thing event outbox delivery, and scheduling coordination through Taskiq.
- LiveKit agent worker integration for local voice and camera-assisted sessions.
- The worker entrypoints for job execution, scheduling, Thing indexing, and LiveKit.

It is intended to run on an internal network behind `ui`.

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

The frontend `chatId`, LangGraph SDK `threadId`, backend LangGraph `thread_id`,
and code-executor session id are intentionally the same value so chat
continuity stays aligned across services.

## Agent Architecture

The graph is assembled in [`src/wotbot/agent/builder.py`](./src/wotbot/agent/builder.py). A router selects a branch, then the selected branch alternates between an LLM node and its allowed tools.

```text
START
  -> router
     -> respond -> respond_tools -> respond -> END
     -> control_llm -> control_tools -> control_llm -> END
     -> analysis_llm -> analysis_tools -> analysis_llm -> END
     -> jobs_llm -> jobs_tools -> jobs_llm -> END
     -> virtual_things_llm -> virtual_things_tools -> virtual_things_llm -> END
```

- `chat`: lightweight conversational responses.
- `control`: device discovery and control.
- `analysis`: device/data analysis plus Python execution.
- `jobs`: automation job creation, inspection, debugging, manual runs, and deletion.
- `virtual_things`: standalone computed properties/actions and emitted virtual events backed by `wotbot.virtual_things` and produced by `virtual-servient`.

Prompts live in [`src/wotbot/agent/prompts`](./src/wotbot/agent/prompts). Tool grouping lives in [`src/wotbot/agent/tool_groups.py`](./src/wotbot/agent/tool_groups.py).

## Jobs And Live Media

Automation jobs use the same graph and persistence model as normal conversations, with hidden per-job checkpoint threads when a job needs user input. Structured-record jobs persist record rows in `wotbot.jobs.records` and register record-backed bindings through the generic virtual Thing path. The Docker stack runs separate `job-worker` and `job-scheduler` processes from the same image.

Live voice uses a self-hosted LiveKit Server plus the `wotbot livekit-agent` worker. The worker handles realtime media, speech-to-text, text-to-speech, interruption handling, transcription forwarding, and the bridge back into the LangGraph assistant.

## A2A and MCP

See [A2A and MCP setup](../../README.md#a2a-and-mcp) for connection URLs,
authentication, and how to retrieve results.

Both interfaces run in this API service. Shared execution and persistence live
in [`agent_api`](./src/wotbot/agent_api); [`a2a`](./src/wotbot/a2a) and
[`mcp`](./src/wotbot/mcp) adapt their respective protocols. Assistant calls use
the existing LangGraph assistant; raw MCP calls execute tools directly. Generated
panels use the existing panel service and are returned as links to the UI.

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
The UI and API/MCP pin these resolved references, not the expiring source file
IDs. Pinning retains snapshots for every saved panel version, including after
source export expiry or chat deletion. Edits receive references and HTML, never
the attached content. Version restoration restores the corresponding references.
Omitting `data` during an AI edit preserves the current references automatically;
an explicit mapping replaces them. Snapshots share the existing operator/panel
access scopes. Temporary snapshots
expire with their source export and are pruned on subsequent imports; deleting
a panel removes snapshots no other panel or version uses. Existing panels and
Thing bridges remain compatible. Startup applies migration `0009_panel_data`;
downgrading refuses to discard data attached to saved panels.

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
a time, with a 25-second hard deadline. It checks runtime/console errors, resource
failures, a completed nonempty `panelChecks` verdict, and a uniform blank screenshot
at 1000×650. After one second of observation it captures that viewport, resizes
the same panel to 390×650, observes another second and captures it again. This
does not reload the panel or repeat initial property reads. Each attempt saves its
diagnostics, self-checks, document hash and captured PNGs in Postgres. The chat's
**View validation** control shows the attempt history, saved reports and screenshots;
it also appears on the delivered panel. Screenshot bytes stay out of the generating
conversation and tool results. No user interaction testing is performed.
The readiness result is read-only from the moment the wrapper loads. A browser
pass requires individual passing assertions and both screenshots; a status label
without that evidence is rejected.
Direct manual panel API edits do not go through this creation-time gate.
Saved-panel AI edits return validation evidence on both success and failure.
The drawer shows the latest edit's warnings, diagnostics, attempt history and
screenshots. Failed edits preserve the saved panel; applying a manual edit or
restoring a version clears the previous AI edit's feedback from the drawer.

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

Migration `0010_panel_validation_reports` adds evidence storage;
`0011_panel_narrow_screenshot` adds the second PNG. Reports expire
after 30 days, become inaccessible on expiry and are pruned when any tenant saves
a later report.
Deleting their source chat also deletes them. A report is limited to 128 KiB and
each PNG to 4 MiB. Saving evidence must succeed before delivery. Read endpoints
`/api/panel-validation/{id}` and `/api/panel-validation/{id}/screenshot` use the
existing panel read scope and private, uncached responses. The screenshot endpoint
accepts `?viewport=normal` (default) or `?viewport=narrow`. External A2A/MCP
conversation evidence is excluded from these UI routes. Temporary panel-edit
reports without a saved chat use the same expiry. Reports are collected for new
attempts only; screenshots from earlier chats cannot be recovered retroactively.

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

The application schema is owned by Alembic migrations in [`src/wotbot/migrations`](./src/wotbot/migrations). They ship inside the `wotbot` package so `alembic upgrade head` resolves them in every install mode. App startup calls `alembic upgrade head`, so API, worker, LiveKit, and indexer processes share the same schema path.

Migration versions intentionally skip `0002`; the dropped revision was superseded before release, and the remaining chain starts at `0001` then continues with `0003`.

Run migrations manually from `apps/wotbot` when needed (the config lives in the package, so pass it with `-c`):

```bash
python -m alembic -c src/wotbot/alembic.ini upgrade head
python -m alembic -c src/wotbot/alembic.ini current
python -m alembic -c src/wotbot/alembic.ini check
```

LangGraph checkpoints use `AGENT_STATE_DATABASE_URL` when set, otherwise `REGISTRY_DATABASE_URL`. Keep `SEARCH_VECTOR_DIMENSIONS` stable for an existing database because the pgvector column is migrated with that dimension.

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
wotbot job-worker
wotbot job-scheduler
wotbot thing-indexer
wotbot rdf-service
wotbot livekit-agent start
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
- Redis, Taskiq jobs, WoT runtime, virtual-servient, RDF service, and event stream settings.
- LiveKit, speech-to-text, and text-to-speech settings.
- Code-executor URL, timeout, and retry settings.
- Reasoning-effort settings (see below).

### Live camera context

Set `OPENAI_MODEL_SUPPORTS_VISION=true` when the model behind `OPENAI_MODEL`
accepts image inputs. While a LiveKit camera feed is active, WoTBot freezes one
current frame at the first foreground model call of a user turn and reuses it
throughout that turn. The image is prompt-only and is never written to chat
history or checkpoints. There is no separate vision model or camera-analysis
tool. The model is told to ignore the frame for unrelated requests.
`CAMERA_FRAME_MAX_DIMENSION` and `CAMERA_FRAME_JPEG_QUALITY` control the
pre-encoded frame size.

This applies to voice mode only. Frames live in a per-process in-memory
registry that only the LiveKit agent worker writes to, so the API process that
serves text chat never has one to attach — asking about the camera from the
chat pane reaches a model with no image, even while live mode is running.

### Reasoning effort

`REASONING_EFFORT_ENABLED`, `REASONING_EFFORT_LEVELS` (comma-separated allow-list), and `REASONING_EFFORT_DEFAULT` let a reasoning-capable model (o-series, gpt-5, etc. — whatever's behind `OPENAI_MODEL`/`OPENAI_API_BASE_URL`) be told how hard to think. The full chat UI reads these same variables from its runtime environment, so the shared root `.env` controls both services without rebuilding the UI image. `REASONING_EFFORT_DEFAULT`, when set, becomes the baseline `reasoning_effort` on every LLM call ([`src/wotbot/core/llm.py`](./src/wotbot/core/llm.py)); the chat UI can additionally request a level per turn as plain LangGraph state. The respond/control/analysis/jobs/virtual_things branches honor it only when the requested level is in `REASONING_EFFORT_LEVELS` (see `_resolve_reasoning_effort` in [`src/wotbot/agent/nodes.py`](./src/wotbot/agent/nodes.py)). Disabled by default. There's no standardized way to query which levels a given model/endpoint actually supports — this allow-list is how an operator declares it.

`REASONING_EFFORT_STYLE` controls *how* the resolved level is sent, since not every backend speaks the OpenAI field the same way: `openai` (default) sends the level as the `reasoning_effort` request field. `qwen` instead sets Qwen's own `enable_thinking` chat-template flag via `extra_body` — vLLM is supposed to translate `reasoning_effort` into that automatically, but it's known to be unreliable for Qwen3.5 specifically ([vllm-project/vllm#35574](https://github.com/vllm-project/vllm/issues/35574)), so this talks to the model natively instead. The mapping lives in [`src/wotbot/core/reasoning_effort.py`](./src/wotbot/core/reasoning_effort.py). Qwen's switch is binary, not graduated: the literal level `"none"` means thinking off, every other configured level means on — so a Qwen deployment typically only needs `REASONING_EFFORT_LEVELS=none,think` (or similar) rather than the full OpenAI-style scale.

## Tenants

Several organizations can share one deployment, each in its own tenant. Tenancy is always on: a single-organization deployment simply has one tenant, `default`, which the migrations create and which cannot be deleted.

- Each workspace API key belongs to exactly one tenant. Requests made with it, including A2A and MCP agent runs, only see that tenant's Things, discovery sources, search results, chat threads and SPARQL results.
- Thing IDs are unique within a tenant. Two tenants can register the same device under the same ID, each with its own document and credentials, and neither notices the other.
- Internal services (WoT runtime, virtual servient) read every tenant's Things. A Thing's own ID does not say whose it is, so WoTBot gives them an internal one with the tenant in it, `urn:wotbot:thing:<tenant>:<Thing ID>` ([`tenants/thing_ids.py`](./src/wotbot/tenants/thing_ids.py)). They cannot use the plain ID. WoTBot converts in both directions: users, agents, panels, handlers and API clients only meet the Thing's own ID, with one exception: it also names the Thing's graph in the knowledge graph, so `GRAPH ?g` returns it.
- A tenant's `prompt_extra` is added to every agent prompt in that tenant, after `AGENT_SYSTEM_PROMPT_EXTRA`.
- A tenant's `branding` holds white-label settings for the UI: `app_name`, `logo_url` (https only) and `primary_color` (`#rrggbb`). They are stored and validated but not rendered yet. Updating `branding` replaces the whole object; `{}` clears it.
- Per-Thing credentials belong to the tenant of their Thing and can only be stored for a Thing the caller's tenant can see. Keys and users with `keys:manage` (admins) list and revoke every API key of the active tenant, whoever created it. This includes integration keys from before tenants existed, which belong to no account.
- Jobs (with their runs, events and records), panels and virtual Things belong to a tenant too. A job runs in its tenant, whichever worker picks it up; the scheduler and event triggers serve every tenant, and after a restart each event job subscribes again in its tenant, for its owner. Job events reach only subscribers in the same tenant. Panel hosts render a panel by its unguessable ID through the UI server, in any tenant. Voice sessions run in the tenant of their chat thread. The virtual servient writes each virtual Thing into the tenant that owns it.
- Active API keys, Things, virtual Things, discovery sources, users, jobs and panels block deletion. Deletion waits for tracked local runs to stop and closes the Python sessions for all remaining threads. If the executor is unavailable, both chat and tenant deletion return HTTP 503 and retain the thread records for a retry. Cleanup removes revoked keys, chats, hidden MCP and A2A threads, checkpoints, run tokens, temporary panel data and remaining search chunks. The default tenant cannot be suspended or deleted.

Postgres enforces the boundary itself with row-level security, on top of the central ORM filter. Every table with tenant data (Things, their credentials, discovery sources and their credentials, the search index, users and their groups, jobs, panels, virtual Things) has a policy that admits only rows of the tenant set for the current transaction. Runtime connections switch to a role of this database, `wotbot_app_<database name>`, which has no superuser or `BYPASSRLS` rights, so the policies apply even if `REGISTRY_DATABASE_URL` names a superuser or the owner of the tables. A query that does not set a tenant sees no tenant rows. Migrations, the LangGraph checkpointer and the plain psycopg pool keep the configured user's full rights. The application alone protects API keys, login sessions and run tokens (looked up before the tenant is known), chat threads, the tasks, messages, artifacts and subscriptions of the agent API, the Thing event outbox, and the LangGraph checkpoints with the content of every chat. Code that reads those tables must check the tenant or owner itself.

Migration `0012_multi_tenancy` adds tenant foreign keys so that concurrent writes cannot leave orphaned data when a tenant is deleted. `0013_things_per_tenant` makes tenant and ID together the key of Things, virtual Things, record Things and search entries. Code that looks one up by ID must do so within a tenant, with `tenant_key(thing_id)`; across all tenants that fails instead of finding somebody's. Routes about a Thing take its ID as `ThingInPath` ([`catalog/addressing.py`](./src/wotbot/catalog/addressing.py)), which also accepts the internal ID from the services.

The migrations create the role and grant it to the configured user, which therefore needs `CREATEROLE` (or superuser) the first time. On managed Postgres without that right, have an administrator run `CREATE ROLE "wotbot_app_<database name>" NOLOGIN; GRANT "wotbot_app_<database name>" TO <database user>;` beforehand. For database names longer than 52 characters or with other characters than letters, digits, `-` and `_`, the role name ends in a hash instead; the migration's error message shows it. The role may use WoTBot's own tables and no others in the schema.

Roles belong to the whole Postgres server, and whoever is a member of this one can read and change every tenant's data in its database. Grant it only to that installation's database user. A downgrade removes the policies and privileges but keeps the role. Before restoring a backup on another server, create the role there.

The service refuses to start if its connections would bypass row-level security or cannot switch to the role, or if a policy on a tenant table is missing, was changed or was added.

### Upgrading to Thing IDs per tenant

Migration `0013_things_per_tenant` keeps all data. Stop WoTBot, the WoT runtime and the virtual servient and update them together: the services have to use the internal IDs from then on, and older versions do not know them. On its first start the RDF service builds the knowledge graph anew, with one graph per tenant and Thing. The search index stays.

A downgrade is refused once two tenants share an ID, because the version before allows each only once. The message names the IDs; delete all but one Thing of each first.

### Upgrading to groups

Migration `0014_groups` keeps all data. Stop every WoTBot process and update them together with the UI: before groups, a share that names no person was for everyone, so an older version would show a Thing shared with a group to the whole tenant.

A downgrade is refused for the same reason while groups exist. The message names them; delete them first.

Migration `0015_login_groups` adds groups and accounts that come from the sign-in provider. It changes nothing until a tenant gets a rule for joining or a group is linked. Everyone signs in once more after the update, because the provider settings now include the claim for groups.

Migration `0016_session_checks` adds the checks during a session. Nobody's keys or jobs pause because of it: the 30 days count from the last sign-in before the update.

Migration `0017_group_admins` adds [group admins](#group-admins) and the group a Thing belongs to. Existing Things belong to no group, so nothing changes until a group gets admins. The migration deletes stored credentials whose Thing no longer exists, which older versions could leave behind; from then on credentials go with their Thing. Update the WoT runtime and the virtual servient as well: they no longer reach `file:` URLs, which gave whoever may write Things the files of these services.

### Upgrading platform accounts and keys

The last single-tenant revision is `0011_panel_narrow_screenshot`. Migration `0012_multi_tenancy` creates the default tenant, assigns existing workspace data to it and introduces separate platform administration. Fresh databases can go directly to head.

1. Stop all application services and back up the database. Startup automatically upgrades the schema. Use the same `REGISTRY_DATABASE_URL`, migration role, OIDC settings and current `INIT_ADMIN_TOKEN` for the inventory and upgrade. The token identifies the bootstrap key by its hash. If the internal credential has the same value, change `INTERNAL_API_KEY` across services.
2. From `apps/wotbot` in the new checkout, bring older databases up to the last single-tenant revision, then run the read-only inventory. Review the initial sign-in provider, affected keys, jobs, threads and panels privately. `agent_keys_losing_tools` lists the keys whose agents could use every tool so far, as the README of 0.3.0 suggested, and the scopes they lack for that from now on.

   ```bash
   python -m alembic -c src/wotbot/alembic.ini upgrade 0011_panel_narrow_screenshot
   python -m wotbot.tenants.preflight
   ```

3. Run `python -m alembic -c src/wotbot/alembic.ini upgrade head` and start the updated services together. [Set up tenant sign-in](#upgrading-tenant-sign-in) and invite a tenant administrator. The configured bootstrap key and keys with `platform:manage` retain only platform access. Other keys belong to the default tenant. As a tenant administrator, issue replacement integration keys with [the scopes they need](#what-the-agent-may-do-for-someone) through **Settings → API keys** or `POST /api/keys`; the scopes of an existing key cannot be changed. Update clients including MCP and A2A.
4. Jobs and panels inherit the API key of their source conversation, or of the job that made them. These jobs need attention in the tenant workspace:
   - Jobs owned by platform keys stay disabled.
   - Jobs whose source conversation no longer exists are paused, because their owner is unknown: agent conversations are deleted after `A2A_TASK_RETENTION_DAYS`. This includes jobs from chats that somebody deleted.
   - Jobs of other keys keep running, but only with the scopes of their key. Those of revoked keys fail.

   Review each affected job and select **Take ownership**, after pausing it if it is enabled. It then runs with the rights of that administrator. In development mode provide an active tenant administrator's email. The equivalent request is `POST /api/tenant/jobs/{id}/reassign` with `{}` for signed-in administrators or `{"administrator_email":"ada@example.org"}` in development. Resume the job separately. Old queue entries remain invalid.
5. For a full rollback, restore the backup. A schema downgrade cannot recover previous key scopes or job schedules. It refuses to discard additional tenants, user accounts or platform audit history.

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
  "features": {"code_execution": false, "automation": false}
}
```

Omitted features retain their values. Use `"inference_profile": null` to return to the deployment defaults. The profile list at `GET /api/inference-profiles` shows names and model IDs to platform admins. A tenant admin can edit the usual metadata on `/api/tenant`. Only platform admins can assign profiles, change features or change status.

| Feature | Effect when disabled |
| --- | --- |
| `external_discovery` | Blocks external source discovery and onboarding. The local catalog remains searchable. |
| `thing_operations` | Blocks property writes and action calls. Read access still follows Thing sharing. |
| `code_execution` | Blocks Python, analysis jobs and computed virtual handlers. |
| `automation` | Pauses jobs and removes their runtime event subscriptions and schedules. |
| `virtual_things` | Blocks virtual handlers and creation, and pauses jobs with structured record output. |
| `panels` | Blocks panel creation, editing and rendering, including a direct panel URL. |

Feature switches restrict the permissions already granted by role, key scopes and Thing sharing. Authorized cleanup and cancellation remain available to active tenants. Changes apply to the API, agent tools and worker execution. MCP lists the allowed tools for the calling key.

Set `"status": "suspended"` to stop tenant access through sessions, keys, MCP and A2A. Suspension keeps data, job definitions and credentials. It cancels tracked local runs and withdraws job schedules and subscriptions. External operations already dispatched may finish. Set `"status": "active"` to restore access and future schedules. The worker discards queued tasks from before the pause and skips missed one-time jobs.

The database policy takes effect immediately. If updating schedules or event subscriptions fails, the admin API reports `sync_pending: true` and Settings shows **Sync pending**. The API retries pending updates every 15 seconds, including after a restart. A newer change stays pending until its own update succeeds.

### Configuring inference profiles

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
  job-worker: *inference
  thing-indexer: *inference
  livekit-agent: *inference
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

The agent acts with the rights of whoever it works for: the signed-in user in a chat or voice session (a voice session uses the chat's owner), the API key that invoked it over A2A or MCP (its scopes, capped by its owner's role), or the user editing a panel. Without sign-in (`OIDC_ISSUER` empty) the UI acts for the operator with tenant administrator scopes after explicit workspace entry. The agent's tools run inside this service, so the scope checks of the HTTP routes don't cover them; instead each tool needs the same scopes as the matching route ([`agent/tool_access.py`](./src/wotbot/agent/tool_access.py)):

| Tools | Scopes |
| --- | --- |
| Read Things and live data, observe and subscribe | `things:read` |
| Write properties, invoke actions | `things:operate`, and the Thing [shared for use](#sharing-things) |
| Search the catalog (`things_search`, SPARQL) | `search:read` |
| Add or change Things, virtual Things | `things:write` |
| Delete Things or virtual Things | `things:delete` |
| Add, change or delete Things of one's groups | `group-things:manage` |
| Search external sources and onboard from them | `sources:manage` (onboarding also `things:write`) |

The model is only offered the tools the person may use and is told what they may not do. A call to any other tool is refused before it runs, whichever way it arrives (chat, a job, raw MCP). Raw MCP lists only the tools the key may call. A run that has nobody to act for may use no tools at all.

`things:operate` is what writing properties and invoking actions takes, over HTTP (`/api/wot/runtime`) as well as through the agent; members and admins have it. A key with only `things:read` can read and observe but not act. Keys that had `things:write` received `things:operate` when it was introduced.

Code the agent runs (`run_code`, analysis jobs) reaches devices with the same rights: each execution gets a short-lived token for the person and tenant it runs for, limited to reading and operating Things, which the code executor presents to `/api/wot/runtime` ([`auth/run_tokens.py`](./src/wotbot/auth/run_tokens.py)). The token works for those device routes only and is revoked when the execution returns. Virtual Thing handlers act for their virtual Thing: they read and operate Things of its own tenant.

Live subscriptions (observing a property, subscribing to an event) belong to whoever started them, the user or key in the tenant they act in. Only they can stop one or stream its events; for anyone else its ID behaves like one that does not exist. Jobs subscribe for their owner.

So a member can ask about, search and read the Things shared with them through the agent and operate those shared for use, but not change the catalog or use discovery sources. An API key that only has `agent:invoke` can no longer use the agent's Thing tools: give it the scopes it needs, such as `things:read` and `search:read`.

### Sharing Things

Things (devices, datasets, APIs, dataspace assets, MCP tools) are managed by the tenant's admins, and those that belong to a group also by [its admins](#group-admins). Whoever may change or delete Things or their credentials (`things:write`, `things:delete`, `credentials:read`, `credentials:write`), sees and operates every Thing of the tenant. Everyone else, members and keys without those scopes, sees a Thing only once it is shared with them, with a group they are in or with the whole tenant, at one of two levels:

| Level | May |
| --- | --- |
| `view` | see the Thing, find it in search, read its properties, observe and subscribe |
| `use` | also write its properties and invoke its actions, with the credentials stored for it, which they never see |

A new Thing is shared with nobody. Admins share it from the Thing's page in the UI (**Share**), with everyone in the tenant, with groups and with particular members, in any combination; the highest level counts. `GET /api/things/{id}/shares` lists a Thing's shares and `PUT /api/things/{id}/shares` replaces them (both need `things:write`), with a body like `{"shares": [{"user_id": "<user id>", "level": "use"}, {"level": "view"}]}`; a share with a `group_id` is for that group, and one with neither for everyone in the tenant. Shares go away with their Thing, user or group. When the migration introduced sharing, every existing Thing was shared with its whole tenant to view.

Thing listings and details say what the caller may do: `access` is `manage`, `use` or `view`. Managers also get `sharing`, with the level shared with everyone in the tenant (or `null`) and how many groups and people have a share of their own; members do not learn who else has access. Virtual Thing definitions (handler code, config, capability grants) are for those who may change Things; reading a virtual Thing's property needs the Thing to be visible.

Postgres enforces this like the tenant boundary ([`catalog/sharing.py`](./src/wotbot/catalog/sharing.py), migrations `0012_multi_tenancy` to `0017_group_admins`): each transaction carries whether the caller manages Things and who they are, and policies on `things`, the search index and Thing credentials admit only what the caller may see. Raw SQL, search, SPARQL, agent tools and code all see the same Things. Only Thing managers can write Things, shares, groups or credentials, and only they see credentials; group admins only those of their groups' Things. Writing a property or invoking an action is checked against the share before WoTBot forwards it to the WoT runtime (`403` for a Thing shared to view). Code that acts for nobody sees only Things shared with the whole tenant; background services that need every Thing, such as the search indexer, act for the operator. An event-triggered job runs only while its owner may still see the Thing whose event triggers it.

### Groups

Admins create groups under **Settings → Groups** and put members of the tenant into them. Whoever joins a group sees the Things shared with it at once, and whoever leaves it loses that access. Deleting a group takes its shares along. Groups only decide about Things: chats, jobs and panels stay with their owners, and a member's role does not change.

`GET` and `POST /api/groups` list and create groups, `PATCH` and `DELETE /api/groups/{id}` rename and delete one, and `PUT` and `DELETE /api/groups/{id}/members/{user_id}` change who is in it. Being in a group gives access to Things, so all of them need both `users:manage` and `things:write`. Members cannot list groups; Postgres shows them only their own memberships.

A group can take its members from a group of the sign-in provider instead: link it with `login_group`, in the group's dialog or with `PATCH /api/groups/{id}` and e.g. `{"login_group": "/lakeside"}`. At every sign-in WoTBot puts the person into exactly those linked groups that the ID token names. A name starting with `/` is a path, as Keycloak sends them, and includes the groups below it. Linking removes members added by hand, and while a group is linked nobody can be added or removed by hand (`409`). `null` unlinks it and keeps the members it has. WoTBot ignores the provider's groups that no group is linked to and creates none by itself.

### Group admins

A group's admins manage the Things that belong to it, besides the tenant's admins: they add, change, delete and share them and keep their credentials. Tenant settings, users, groups, sources and virtual Things stay with the tenant's admins. A tenant admin who also administers a group keeps all their rights.

Admins are chosen among the group's members, in the group's dialog or with `PUT` and `DELETE /api/groups/{id}/admins/{user_id}` (`404` for someone who is not a member). A group linked to the sign-in provider can take its admins from the provider too: set `admin_login_group`, e.g. `{"admin_login_group": "/lakeside/admins"}`. Whoever is in that group becomes a member and an admin at each sign-in, even without being in `login_group`, and while it is set nobody is made admin by hand (`409`). Setting it resets the admins chosen by hand; `null` unlinks it and keeps them. It needs `login_group`, and unlinking `login_group` unlinks it as well.

A Thing belongs to at most one group. A Thing a group admin adds belongs to their group and is shared with it to view. Someone who administers several groups names one with `?group_id=` on `POST /api/things` or `PUT /api/things/{id}`, and gets `422` with the choices otherwise. Tenant admins add Things to no group unless they name one. `group_id` in the body of `PUT /api/things/{id}/shares` moves a Thing to another group, or to none with `null`; group admins move Things only among their own groups. Virtual Things belong to no group (`409`). Deleting a group leaves its Things with the tenant's admins.

Group admins share their groups' Things with those groups and the people in them, and with nobody else (`403`). They see the Things' other shares, without the names of groups and people outside their own, and may stop them but not change them. `GET /api/things/{id}/shares` names the Thing's `group` and offers them, in `may_share_with`, their groups and those groups' members; they cannot list the tenant's users or groups.

Being a group admin gives a member's session `group-things:manage`; whoever stops being one loses it with their next request, and so do their running jobs and code. API keys never get it, whoever owns them. In Postgres the policies on Things, shares, credentials and groups admit an admin of the Thing's group; two functions, `wotbot_administers_group` and `wotbot_administers_thing`, answer that for them, and only WoTBot's database role may call them. A missing or changed function stops WoTBot from starting, like a missing policy.

### Jobs belong to whoever creates them

A job belongs to the person who created it, through a chat or the jobs API, or to the API key whose agent run created it (a key a user created counts as that user). Only the owner, and keys or users with `jobs:manage` (admins), see the job, its runs and its events, change, run or delete it. To everyone else it does not exist (404). A run acts for the owner with the rights they have when it runs, so a job never does more than its owner could do now. If the owner has been deactivated or deleted, or the key revoked, each due run fails with a message saying so. An admin can delete the job, or take over one that belongs to a key once it is paused (**Take ownership** on the job's page); it then runs with the admin's rights.

Jobs created without sign-in have no owner: they run for the operator and only `jobs:manage` sees them. Existing jobs took the owner of the chat or agent API conversation they were created from.

### Panels belong to whoever makes them

Panels are private the same way: a panel the agent generates in a chat or for an API key belongs to that user or key, and only they and people who manage Things (`things:write`, so tenant admins) see, open or render it. Others get 404. Panels without an owner (made without sign-in, or before panels had owners) are for admins only; existing panels took the owner of the conversation they came from.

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

After switching providers, verify each identity independently. Platform administrators use **Administrators → Reset identity** for tenant admins (`POST /api/tenants/{id}/admins/{user_id}/reset-identity`). Tenant admins do the same for members in **Settings → Users** (`POST /api/users/{user_id}/reset-identity`). This ends the account’s sessions and lets the next verified sign-in for that address bind the new identity. Review the audit log for assignment and reset events. Account IDs, job ownership and API keys remain unchanged. Revoke integration keys separately if ownership is changing.

#### Who can join

By default only people an administrator invited can sign in. With a rule for joining, others get an account at their first sign-in. Platform administrators set it under **Tenants → Manage → Authentication** or with `join_rule` on `POST /api/tenants` and `PATCH /api/tenants/{id}`:

- `{"group": "/region"}` admits everyone in this group of the provider. Its claim is `groups_claim` of the provider (`OIDC_GROUPS_CLAIM` for `legacy`), `groups` by default.
- `{"claim": "tenant_id", "value": "valley"}` admits everyone with this value in a claim of the ID token. Claims that people can often edit themselves, such as `name`, are refused.
- `null` admits only invited people.

New accounts are members and need a verified email address that no other account of the tenant has. The rule is checked again at every sign-in: whoever no longer meets it is refused, and their sessions and memberships from the login end. Invited people do not have to meet it. Removing the rule keeps the accounts that exist. Someone who was removed but still meets the rule gets a new account, so deactivate them instead. Their API keys and jobs depend on [signing in now and then](#when-people-leave). Nobody becomes an administrator this way, and WoTBot creates no tenants from a login.

Only the ID token counts. A provider that leaves out the groups claim, also because there are too many groups, grants no groups.

#### When people leave

While someone works, WoTBot asks the sign-in provider every 10 minutes whether they still may. It redeems the refresh token that came with the sign-in:

- **Accepted:** the session goes on, and groups and the rule for joining are applied as at a sign-in. A provider that sends no ID token with the answer only confirms the session.
- **Refused:** the session ends. This also happens if the person was idle for longer than the provider allows, so it has no effect on their API keys and jobs.
- **Rule for joining no longer met:** all sessions of that person end, and their API keys and jobs pause at once.
- **No answer:** people can keep working for an hour after the last one. After that, requests are refused until the provider answers again.

An open browser tab counts as work while it is visible. Streams of job events and device values end at most a minute after the session, with the next event.

This needs a refresh token. Keycloak sends one by default. Dex and Microsoft Entra ID need `offline_access` in `scopes`. Do not add it for Keycloak: its offline tokens outlive a logout. The test sign-in shows whether a token arrives. Without one, sessions are not checked and last up to `SESSION_TTL_HOURS`. WoTBot stores the token encrypted with a key derived from the session token, which only the browser's cookie holds, so a copy of the database does not reveal it.

Nobody can ask the provider about a person who is not signed in. API keys and jobs of people who joined by the rule therefore pause 30 days after the provider last confirmed them, and go on at their next sign-in. Runs that were due in between are not made up for. A paused key gets `403` with an explanation (`401` over MCP). **Settings → Users** and **API keys** warn a week before. Keys and jobs of invited people never pause; deactivate or remove these accounts when someone leaves.

#### Customer domains

Use [tenant routing](../../deploy/tenant-routing.md) to bind a UI domain to a tenant or accept a tenant from a trusted reverse proxy on designated hosts. The central login remains available. The UI loads the routing table through the internal `GET /api/auth/routing` endpoint. Platform tenant responses include `login_url` when routing is enabled. A null value means the central direct link applies.

#### Upgrading tenant sign-in

Follow the [upgrade sequence](#upgrading-platform-accounts-and-keys) before starting the new services. With both `OIDC_ISSUER` and `OIDC_CLIENT_ID` configured during migration, the default tenant starts with the `legacy` provider. Otherwise, assign a provider under **Tenants → Manage → Authentication** before inviting the first tenant administrator. Platform sign-in uses `WOTBOT_PLATFORM_OIDC_PROVIDER` independently.

The routes the UI server calls on someone's behalf (chat threads, voice sessions, jobs, discovery downloads, the configuration report) require the user's session when sign-in is enabled. Development mode uses `INTERNAL_API_KEY`. Signed in, chats are private: a user lists and uses only the threads they started in the active tenant, and other users' thread IDs answer 404. Voice sessions need an existing thread of the user's own. With sign-in disabled, chat and voice requests still require a thread in the selected tenant. Jobs need `agent:invoke`; the configuration report needs `platform:manage`.

A signed-in user calls the API with a session token (`wbs_…`) instead of an API key. API keys a user creates belong to that user: they stop working when the user is deactivated or deleted, and never have more scopes than the user's current role. Keys from configuration, such as `INIT_ADMIN_TOKEN`, have no owner.

## Security Boundary

`wotbot` assumes an internal-service deployment model. Public traffic should terminate at `ui`, with `wotbot`, `code-executor`, `wot-runtime`, `virtual-servient`, `rdf-service`, Postgres, and Valkey kept off the public internet.

Shared internal credentials protect service-to-service calls when configured. Registry API keys are intended for registry management and search, not direct unrestricted device control.

## Important Files

- [`src/wotbot/api/main.py`](./src/wotbot/api/main.py): FastAPI app composition.
- [`src/wotbot/cli.py`](./src/wotbot/cli.py): process role entrypoint.
- [`src/wotbot/agent`](./src/wotbot/agent): graph builder, nodes, prompts, tools, and voice adapter.
- [`src/wotbot/catalog`](./src/wotbot/catalog): Thing registry, credentials, validation, and event outbox.
- [`src/wotbot/jobs`](./src/wotbot/jobs): job definitions, runs, scheduler integration, records, events, and stores.
- [`src/wotbot/media`](./src/wotbot/media): LiveKit token, dispatch, and media helpers.
- [`src/wotbot/panels`](./src/wotbot/panels): generated panel rendering, persistence, versions, and edit helpers.
- [`src/wotbot/rdf`](./src/wotbot/rdf): RDF graph indexing and SPARQL query service.
- [`src/wotbot/speech`](./src/wotbot/speech): text-to-speech and transcription proxy routes.
- [`src/wotbot/threads`](./src/wotbot/threads): thread metadata, message loading, titles, and routes.
- [`src/wotbot/search`](./src/wotbot/search): embedding and vector search for Things.
- [`src/wotbot/thing_indexer`](./src/wotbot/thing_indexer): Thing indexing worker.
- [`src/wotbot/virtual_things`](./src/wotbot/virtual_things): virtual Thing definitions, bindings, validation, dispatch, and record-backed registration.
- [`src/wotbot/workers`](./src/wotbot/workers): process role implementations.
- [`src/wotbot/migrations`](./src/wotbot/migrations): Alembic migrations.

## Contributor Notes

- Keep the LangGraph stream wire contract and run lifecycle in
  `wotbot.threads.runs`.
- Keep thread ids aligned across UI, LangGraph, and code execution.
- Keep prompts concise and prefer clearer tool boundaries over longer instructions.
- Treat schema changes as migration changes and verify with `alembic check`.
- Keep direct device/runtime access behind internal services.
