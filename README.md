# WoTBot

WoTBot is a multi-service Web of Things assistant stack. It combines a Python LangGraph WoTBot service that chat clients reach over MCP and A2A, a Next.js administration UI, a Python code execution service, a node-wot runtime for Web of Things device access, and a virtual Thing producer for computed Things.

## Services

```text
browser
  -> ui
  -> wotbot
     -> code-executor
     -> wot-runtime
     -> virtual-servient
     -> postgres / valkey
```

- [`apps/ui`](./apps/ui/README.md): Next.js administration UI for Things, sources, panels, settings, and backend proxying.
- [`apps/wotbot`](./apps/wotbot/README.md): FastAPI + LangGraph service for agent orchestration, Thing registry APIs, and persistence.
- [`apps/code-executor`](./apps/code-executor/README.md): internal Python worker service used by the agent's `run_code` tool.
- [`apps/wot-runtime`](./apps/wot-runtime/README.md): internal node-wot runtime that reads, writes, invokes, and subscribes against Thing Descriptions.
- [`apps/virtual-servient`](./apps/virtual-servient/README.md): internal node-wot producer that turns wotbot virtual Thing definitions into concrete catalog Thing Descriptions.

Docker Compose also starts Postgres with pgvector, Valkey, and an RDF service.

Starting with 0.3.0, build WoTBot's five application images from source.
Compose builds them automatically for development. For a deployment without
source mounts, use the [deployment build](#deployment-build). Postgres with
pgvector and Valkey still come from their upstream registries.

## Concepts

This stack is built on the [W3C Web of Things](https://www.w3.org/WoT/) standard,
and its vocabulary is used throughout the code without further explanation.

**From the standard:**

| Term | Meaning |
| --- | --- |
| **Thing** | Any addressable device or service — a lamp, a weather API, a dataset. |
| **Thing Description** (TD) | The JSON-LD document describing one Thing: its metadata, what it can do, and the concrete network calls to do it. The central data structure of this codebase. |
| **Affordance** | One capability declared by a TD. Three kinds: a **property** (readable/writable state), an **action** (an invocable operation), and an **event** (a subscribable stream). |
| **Form** | The transport details inside an affordance — URL, method, content type. The part that turns an abstract capability into an actual HTTP call. |
| **Servient** | A runtime that *consumes* TDs (calling other Things) and/or *produces* them (exposing its own). `wot-runtime` consumes; `virtual-servient` produces. |
| **node-wot** | The reference JavaScript implementation of the standard. Both Node services are built on it. |

**Specific to WoTBot:**

| Term | Meaning |
| --- | --- |
| **Catalog** | The registry of every TD this deployment knows about, owned by `wotbot` and stored in Postgres. |
| **Virtual Thing** | A Thing WoTBot defines itself rather than discovering — computed properties, custom actions, derived events. Defined in `wotbot`, produced as a real TD by `virtual-servient`, then consumed like any other Thing. |
| **Source** | An external catalog to search for new Things (a data portal, an MCP registry, a dataspace connector). Stored separately from the Thing catalog; a source is *not* a TD. |
| **Onboarding** | Turning one search result from a source into a real Thing in the catalog. The search result is a temporary **candidate** until onboarded. |
| **Panel** | A small web interface the agent generates, saved and served on its own isolated origin. |
| **Intent** | Which branch of the agent graph handles a turn — `things`, `analysis`, or `virtual_things`. A router picks one per turn; general questions go to `analysis`. |

**External protocols referenced in the discovery code:** [A2A](https://a2a-protocol.org/)
and [MCP](https://modelcontextprotocol.io/) are agent-to-agent and agent-to-tool
protocols WoTBot both speaks and exposes. [DCAT](https://www.w3.org/TR/vocab-dcat-3/)
and [uData](https://github.com/opendatateam/udata) are open-data catalog standards.
A [WoT Thing Description Directory](https://www.w3.org/TR/wot-discovery/#exploration-directory-api)
(TDD) is the W3C WoT Discovery service that lists registered TDs. The OGC
[SensorThings API](https://docs.ogc.org/is/18-088/18-088.html) (STA) serves sensor
Things, their Datastreams, and Observations over an OData-style REST API.
[EDC](https://eclipse-edc.github.io/documentation/) is the Eclipse Dataspace
Connector, where access to a dataset is negotiated against an
[ODRL](https://www.w3.org/TR/odrl-model/) policy before any transfer.

## Getting Started

If your stack includes LiveKit or jobs, follow the [LiveKit](#upgrading-from-a-stack-with-livekit) and [jobs](#upgrading-from-a-stack-with-jobs) upgrade steps before starting Compose.

1. Copy [`.env.example`](./.env.example) to `.env`.
2. Set the five values listed under [Required settings](#required-settings).
3. From the repository root, start the development stack with Docker Compose and Buildx.

```bash
docker compose up -d --build
```

4. Open `http://localhost:3000`.

### Required settings

Everything else in `.env.example` has a working Compose default and can stay as
shipped for local development.

| Variable | Why |
| --- | --- |
| `OPENAI_API_KEY` | No default. The agent cannot answer without it. |
| `WOT_RUNTIME_REGISTRY_TOKEN` | Startup **fails** if empty. Shared secret between `wotbot` and `wot-runtime`. |
| `WOT_RUNTIME_API_TOKEN` | Startup **fails** if empty. Authenticates calls into `wot-runtime`. |
| `INTERNAL_API_KEY` | Separate credential for the UI server, including sign-in, development workspace entry and isolated panel rendering. |
| `INIT_ADMIN_TOKEN` | Bootstrap key for platform administration. Use a different value from `INTERNAL_API_KEY`. |

`OPENAI_MODEL` defaults to `gpt-4o`; set it if you use a different model or an
OpenAI-compatible endpoint. The four shared secrets can be any value you
choose — they authenticate services in this stack to each other, and are not
credentials for anything external.

### Sign-in

The local example sets `WOTBOT_AUTH_MODE=development`. In this mode everyone who can open the UI starts on **Platform administration** at `/platform`. Select **Enter workspace** on an active tenant, including `default`, to use its data. **Return to platform** clears the selection. Use this mode only in a trusted development environment.

Use [OpenID Connect](./apps/wotbot/README.md#sign-in) outside local development. This is the default when `WOTBOT_AUTH_MODE` is unset. Each tenant has an assigned provider. Open `/login` to enter a tenant ID, or use `/t/{tenant_id}/login` directly. At `/platform/login`, platform administrators manage tenant settings and tenant administrators. They have no workspace membership. Tenant users open their own workspace automatically. A tenant administrator manages members and integration keys under **Settings**.

**Upgrading an existing deployment?** Run the [platform migration inventory](./apps/wotbot/README.md#upgrading-platform-accounts-and-keys) before starting the new backend. The bootstrap key and keys with `platform:manage` become platform-only. Replace any of those used for MCP or A2A with tenant keys.

For local development, the `login` profile starts [Dex](https://dexidp.io) with
test users `admin@example.org`, `ada@example.org` and `mia@example.org`, all
with the password `password` ([`deploy/dex/config.yaml`](./deploy/dex/config.yaml)).
Add to `.env`:

```dotenv
WOTBOT_AUTH_MODE=oidc
OIDC_ISSUER=http://localhost:5556/dex
OIDC_INTERNAL_ISSUER_URL=http://dex:5556/dex
OIDC_CLIENT_ID=wotbot-ui
OIDC_CLIENT_SECRET=wotbot-dev-secret
PLATFORM_ADMIN_EMAILS=admin@example.org
```

```bash
docker compose --profile login up -d
```

Open [`/platform/login`](http://localhost:3000/platform/login) and log in as `admin@example.org`. In **Tenants → Manage → Authentication**, assign `legacy` to the default tenant if needed. Open **Administrators** and invite
`ada@example.org` to an existing tenant. In a separate browser session, open `/t/default/login` as Ada and invite
`mia@example.org` through **Settings → Users**. The Dex accounts and client
secret are public. Keep this setup on your machine.

For customer domains, automatic sign-in and trusted reverse-proxy tenant selection, see [Tenant routing](deploy/tenant-routing.md).

For customer SSO or an optional Dex installation with dedicated PostgreSQL storage, see [Deploying OIDC and Dex](./deploy/dex/README.md).

The root Compose files are compatibility wrappers around the canonical stack in [`deploy/compose.yaml`](./deploy/compose.yaml) and its local development override in [`deploy/compose.override.yaml`](./deploy/compose.override.yaml).

### Upgrading from a stack with LiveKit

1. Remove `livekit` and `livekit-agent` from local Compose overrides, including
   the `livekit-agent: *inference` line in [`deploy/compose.inference.yaml`](./apps/wotbot/README.md#configuring-inference-profiles) if present.
2. Keep the same Compose project name and include all your usual Compose files.
   On the first upgrade, add `--remove-orphans` to your usual `up -d` command
   (for example, `docker compose up -d --build --remove-orphans` for development).
   This removes the old `livekit` and `livekit-agent` containers, freeing ports
   7880–7882. It also removes any other containers in the project whose services
   are missing from the selected Compose files.

### Upgrading from a stack with `/mcp/intents` or `/mcp/raw`

Point clients at `/mcp/assistant` and its `ask_wotbot` tool. The same API key
can still retrieve and resume retained intent tasks through this endpoint.
Raw tasks are inaccessible and expire under the task retention policy.

The migration drops raw MCP subscription leases. After upgrading, run
`docker compose restart wot-runtime` with your usual Compose files and project
name to close any subscriptions still held in memory. A rebuild followed by
`up -d` can leave an unchanged runtime running.

### Upgrading from a stack with jobs

WoTBot no longer schedules work, reacts to events by itself or stores structured
records. A scheduler or workflow tool such as n8n does this instead, calling
WoTBot over MCP or A2A, or the Thing API directly. A virtual Thing can compute a
value on every read or emit an event when a condition is met.

1. Back up the database. Migration `0020_remove_jobs` deletes all jobs, their
   runs and events, their hidden threads, and the record Things of
   structured-record jobs. Its downgrade restores only empty tables. To keep job
   definitions as a reference, export them with `GET /api/jobs` on the old
   version first. If a virtual Thing mixes record bindings with other bindings,
   the migration stops and lists the tenant and Thing IDs. On the old version,
   use `PUT /api/virtual-things/definitions/{thing_id}` to remove the record
   affordances and their bindings, keeping the other handlers, events and
   shared state. Retry the upgrade after updating all listed definitions.
2. Remove `job-worker` and `job-scheduler` from local Compose overrides,
   including their `*inference` lines in `deploy/compose.inference.yaml` if
   present. On the first upgrade add `--remove-orphans` to your usual `up -d`
   command, as for [LiveKit](#upgrading-from-a-stack-with-livekit), to remove
   their containers.
3. After the old job containers are gone, run `docker compose restart wot-runtime`
   to close event-job subscriptions held in memory. One restart after both
   upgrades also closes any old raw MCP subscriptions.
4. The migration also removes the `automation` tenant feature and the
   `jobs:manage` key scope. Keys keep their other scopes. `JOB_*` and `JOBS_*`
   settings in `.env` are ignored and can be deleted.
5. Optionally clean up what the database cannot reach. In Valkey the jobs used
   the streams `wotbot_jobs` and `jobs_run_events`, keys starting with
   `wotbot_jobs_schedule` and the consumer group `job_runner` on
   `wot_runtime_events`:

   ```bash
   docker compose exec valkey valkey-cli DEL wotbot_jobs jobs_run_events
   docker compose exec valkey valkey-cli XGROUP DESTROY wot_runtime_events job_runner
   docker compose exec valkey valkey-cli --scan --pattern 'wotbot_jobs_schedule*'
   ```

   Delete the keys the last command lists. LangGraph checkpoints of threads
   whose ID starts with `job:` or `job-analysis:` stay in the database. WoTBot
   no longer serves them.

### Upgrading from a stack with the chat UI

The UI no longer has a chat. Use an MCP or A2A client such as F13, LibreChat or
Open WebUI with `/mcp/assistant` (see [A2A and MCP](#a2a-and-mcp)). The UI opens
at Things.

- The backend's `/threads` routes are gone. Saved chats stay in the `threads`
  table with `kind = 'chat'`, together with their LangGraph checkpoints, but
  nothing serves them any more. Back up the database if you want to keep them.
- The UI no longer reads `REASONING_EFFORT_*`; the backend still does. A
  per-turn level can no longer be chosen, so only `REASONING_EFFORT_DEFAULT`
  takes effect. `SSE_HEARTBEAT_SECONDS` is ignored and can be deleted.

### Deployment build

If you previously ran LiveKit, the retired MCP profiles or jobs, follow the
[LiveKit](#upgrading-from-a-stack-with-livekit),
[MCP](#upgrading-from-a-stack-with-mcpintents-or-mcpraw) and
[jobs](#upgrading-from-a-stack-with-jobs) upgrade steps that apply to your stack.

Check out the version you want to run and configure `.env` as above. On the
Docker host, run the following from the repository root.

```bash
./build-images.sh
docker compose -f docker-compose.yaml --env-file .env --env-file .generated/images.env up -d
```

The helper loads five images into Docker for the builder's platform and
tags them with [`VERSION`](./VERSION). The API, workers, scheduler, indexer,
RDF service and panel validator share the backend image. Specifying
`-f docker-compose.yaml` skips the development override, which uses separate
`:dev` tags, source mounts and hot reload. Keep using the same Compose
arguments for subsequent deployment commands.

To push to a registry you control, sign in with Docker, install `jq` and
run `./build-images.sh --registry registry.example.org/team`. This is the
only mode that pushes. It writes digest-pinned references to
`.generated/images.env`. Copy that file to the matching checkout on the
deployment host, sign in there and run the same Compose command. Use
`--output DIR` to change the output directory. Shell variables override
settings in environment files, so unset any old image overrides first.

**Updating from 0.2.2** — Keep your Compose project name, volumes and
`.env`. Replace old application image references in deployment overrides.
Keep a local copy of any previous images you need for rollback. The image
change requires no database migration.

## A2A and MCP

External agents can use WoTBot to find, operate, onboard, and analyze Things.
Enable either connection type in `.env`, then recreate the API service with
`docker compose up -d --no-deps wotbot`:

```dotenv
A2A_ENABLED=true
MCP_ENABLED=true
REGISTRY_PUBLIC_URL=http://localhost:8123
PUBLIC_UI_ORIGIN=http://localhost:3000
```

Use backend and UI URLs reachable by your client. In the tenant workspace, create a key under **Settings → API keys** with
`agent:invoke` and send it as `Authorization: Bearer <api-key>`. The agent then
acts with the key's scopes: add `things:read` and `search:read` to let it read
and search the Things shared with it (or its owner), `things:operate` to operate
those shared for use, `things:write` to see every Thing and change the catalog, and
`sources:manage` for discovery sources (see
[what the agent may do](apps/wotbot/README.md#what-the-agent-may-do-for-someone)
and [sharing Things](apps/wotbot/README.md#sharing-things)).

| Connection | URL on the backend | Use it for |
| --- | --- | --- |
| A2A 1.0 HTTP+JSON | `/.well-known/agent-card.json` | Discover WoTBot and connect with an A2A client |
| MCP Streamable HTTP | `/mcp/assistant` | Ask WoTBot to handle a request with `ask_wotbot` |

A2A requests use the `A2A-Version: 1.0` header. The Agent Card lists three
skills, `things`, `analysis` and `virtual_things`; WoTBot routes each message
itself, whatever skill a client has in mind. MCP clients discover tools and
their arguments through `tools/list`: `ask_wotbot` hands a request to the
assistant, which picks the capabilities it needs; the task and artifact tools
follow the work it started. WoTBot's own tools are not offered to MCP clients
one by one.

Keep the same `messageId` (A2A) or `requestId` (MCP) when retrying identical work
so actions are not repeated. Reuse the returned `contextId` to continue a
conversation, also one started over A2A. Each API key owns its tasks and
conversations. A disconnect
leaves work running; use task cancellation to stop it.

Files include temporary download links; retrieve the task or artifact again to
refresh an expired link. Generated panels are saved in Panels and returned with
a `panelUrl` that opens the normal WoTBot UI under its existing access controls.

Run one API execution process per database. Additional origin and retention
settings are listed in [`.env.example`](./.env.example).

### Thing API

Software that only needs devices, not the agent, can use them directly: a
workflow tool such as n8n, a script or a dashboard. The routes are under
`/api/wot/runtime` on the backend and take a tenant API key as
`Authorization: Bearer <api-key>`. A key acts like its owner: it reaches the
Things shared with them, reads those shared to view and operates those shared to
use. An unknown or unshared Thing answers `404`, one shared only to view `403`
for writes and actions.

| Route | Scope | Body |
| --- | --- | --- |
| `POST /read-property` | `things:read` | `thing_id`, `property_name`, optional `uri_variables` |
| `POST /write-property` | `things:operate` | `thing_id`, `property_name`, `value` |
| `POST /invoke-action` | `things:operate` | `thing_id`, `action_name`, `input`, optional `idempotency_key` |
| `POST /observe-property` | `things:read` | `thing_id`, `property_name` |
| `POST /subscribe-event` | `things:read` | `thing_id`, `event_name`, optional `subscription_input` |
| `GET /events?subscriptions=<id>,<id>` | `things:read` | Server-sent events for your subscriptions |
| `POST /renew-subscription` | `things:read` | `subscription_id` |
| `POST /remove-subscription` | `things:read` | `subscription_id` |

```bash
curl -X POST http://localhost:8123/api/wot/runtime/read-property \
  -H "Authorization: Bearer $WOTBOT_API_KEY" -H "Content-Type: application/json" \
  -d '{"thing_id": "urn:example:meter", "property_name": "power"}'
```

Reads and actions answer with `result.payload`: `{"kind": "inline", "data": ...}`
for JSON and text, or `{"kind": "binary", "body_base64": ...}`. Observing or
subscribing returns a `subscription` with its `subscriptionId` and `expiresAt`.
A subscription belongs to the key that started it; for every other caller its
ID behaves like one that does not exist. It stops after an hour without use
(`WOT_SUBSCRIPTION_IDLE_TTL_SECONDS`). Subscribing again, `/renew-subscription`
or an open `/events` stream keep it running. Writing properties and invoking
actions also need the tenant's `thing_operations` feature.

## External discovery

External catalogs live in a dedicated persistent source registry, separate from
the Thing catalog. The agent first uses `sources_search`, then searches exactly
one selected source with `discover_external`, and finally uses
`onboard_candidate` to create a resource Thing.

Built-in providers cover ToolHive, uData, bounded DCAT catalogs, WoT Thing
Description Directories, SensorThings API 1.0/1.1 services, the EDC v3 Management
API, and direct OpenAPI 3.0/3.1 or Swagger 2.0 documents. uData portals are
detected through a generic API probe, a TDD through its `/.well-known/wot`
introduction, and an STA service through its `/v1.x` root document. ToolHive, EDC,
private endpoints, and sources that cannot be detected are registered explicitly
through the dedicated Sources page or API. When the agent proposes a source, the
task pauses with the draft. The caller registers it through the Sources page or
API and replies with its `source_id`; nothing is probed or stored before that.

A deployment can add its own providers without patching WoTBot: set
`WOTBOT_DISCOVERY_PROVIDER_MODULES` to a comma-separated list of
`module:attribute` entries naming `DiscoveryProvider` subclasses or instances on
`PYTHONPATH`. Only this operator-controlled variable can load code; source
configuration never can.

The source record contains provider configuration, network policy, semantic
metadata, and the required security scheme. Secret values are entered in the
source credential dialog and stored separately; they never pass through chat or
action inputs. Sources are not Thing Descriptions, are not semantically indexed
as Things, and are never created at startup.

Source search results are temporary and scoped to the conversation. Onboarding
one selected result creates one resource Thing linked to its trusted source record:
a dataset Thing for uData/DCAT, an MCP-backed Thing for ToolHive, an asset
Thing for EDC, the unmodified published TD for a TDD entry, or a sensor Thing for
an STA Thing: one property per Datastream reads its latest Observation directly,
one `<datastream>_history` action returns Observations for a `from`/`to`
window, and, when the service advertises an MQTT broker on its own host, one
`<datastream>_observation` event pushes each new Observation to its
subscribers. An OpenAPI source deterministically groups supported operations
and compiles the selected group into ordinary HTTP-backed TD actions; the raw
specification never enters model context. Generated OpenAPI Things can be
regenerated explicitly from their detail page after reviewing a bounded diff.
Each downloadable dataset distribution becomes a descriptive,
metadata-rich TD action. EDC assets with valid tx-bootstrap OpenAPI metadata
instead compile up to 30 supported operations into ordinary WoT actions. The
raw specification, deployment servers, and security definitions are not copied
into the Thing; only bounded action and schema data needed for those operations
is retained. Invoking an API action negotiates an EDC transfer, resolves the
endpoint data reference, and calls the acquired endpoint for that invocation.
EDC assets without usable API metadata expose `download_asset`; malformed
metadata also records an onboarding warning. Resource selection, negotiation,
temporary capabilities, and upstream credentials remain inside the provider
binding.

EDC Things can also be regenerated from their source. Refresh detects changes
to the metadata fingerprint, supports transitions between generated API actions
and downloadable assets, and preserves local titles, descriptions, and
manually added affordances.

The opt-in live smoke tests exercise provider registration, discovery, and
onboarding against public sources and the integration Postgres/Valkey services:

```bash
RUN_EXTERNAL_DISCOVERY_TESTS=1 .venv/bin/python -m pytest -q \
  -c apps/wotbot/pyproject.toml apps/wotbot/tests/integration/test_provider_smoke_live.py
```


## Development

The default local setup uses Docker Compose with bind mounts and hot reload where practical:

```bash
docker compose up -d --build
```

Service-specific setup, test commands, and implementation notes live in the service READMEs:

- [UI README](./apps/ui/README.md)
- [WoTBot README](./apps/wotbot/README.md)
- [Code Executor README](./apps/code-executor/README.md)
- [WoT Runtime README](./apps/wot-runtime/README.md)
- [Virtual Servient README](./apps/virtual-servient/README.md)

## Versioning

The stack uses one shared version in [`VERSION`](./VERSION). Update every service
manifest from that source of truth with:

```bash
scripts/set-version.sh 0.3.0
scripts/check-version.sh
```

Release tags should be `v<version>` (for example `v0.3.0`). CI checks tag
and manifest versions, the virtual-servient contract, both Compose modes
and the notices inside all five builds. CI has read-only repository access
and does not publish container images.

## Licensing

WoTBot's original code is [MIT licensed](./LICENSE). See the
[project notice](./NOTICE.md), [third-party credits](./THIRD_PARTY_NOTICES.md)
and [license texts](./licenses/). Each application image includes these
files in `/usr/share/doc/wotbot/`. Open **Settings → System info → Licenses
and notices** or `/licenses.json` for the UI's dependency notices.

To check the source and deployment settings locally, run the following
with Node.js 22, Docker Compose and `jq`. The test uses simulated Buildx
calls, including for the registry path.

```bash
node scripts/check-licenses.mjs source
scripts/test-build-images.sh
```

## Top-Level Files

- [`docker-compose.yaml`](./docker-compose.yaml): root wrapper for the default stack.
- [`docker-compose.override.yaml`](./docker-compose.override.yaml): root wrapper for local development overrides.
- [`deploy/compose.yaml`](./deploy/compose.yaml): canonical multi-service stack definition.
- [`.env.example`](./.env.example): documented environment template.
- [`VERSION`](./VERSION): shared stack version used by all service manifests.
- [`LICENSE`](./LICENSE): project license.
