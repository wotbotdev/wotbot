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

Running WoTBot 0.3 or earlier? 0.4.0 needs a fresh install: see [Upgrading to 0.4.0](#upgrading-to-040).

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

### Upgrading to 0.4.0

WoTBot 0.4.0 is headless: it plugs into the chat clients and workflow tools you
already use. It cannot upgrade a database of 0.3 or earlier and refuses to start
on one, saying so. Install it fresh:

1. Back up the old installation outside its volumes. Export each tenant
   separately, using a tenant administrator's key with the scopes below for
   the catalog, virtual Things and sources. For both paginated lists, start at
   `page=1` and increment `page` until the number of saved items matches `total`.

   - With `things:read`, list **all Things** using
     `GET /api/things?page=1&per_page=200`. The list contains summaries only.
     For every ID, call `GET /api/things/{thing_id}` with the ID URL-encoded.
     Save the full `document`, `id` and `origin` together. For discovered Things
     keep the provider, source ID and external ID so you can select the same
     resources and recover your edits.
   - With both `things:read` and `things:write` to cover older releases, save
     `GET /api/virtual-things/definitions?include_disabled=true`. Keep computed
     and emitted bindings, including disabled definitions. Record-backed
     Things (`record` bindings) and their stored records cannot be restored
     in 0.4.0. Archive any records you need separately.
   - With `sources:manage`, save every page of
     `GET /api/discovery/sources?page=1&per_page=100` (the default is 25).
     Keep source and device credentials separately. These exports omit secrets.
   - To save jobs as a reference for replacement workflows, open
     `GET /api/jobs` **on the old UI server** in the tenant's authenticated
     browser session. The UI calls backend `GET /jobs` with session or internal
     UI credentials. An ordinary tenant API key cannot call that backend route.
     On versions with job permissions, use `agent:invoke` and `jobs:manage`
     to include other users' jobs.

   Tenants, users, groups, API keys, panels and conversations are not carried over.
2. **Verify the backup and exports before deleting anything.** Check the page
   totals, open the saved documents and match discovered resources to their
   sources. Keep the backup until you have verified the new installation.
   Then stop the stack and delete its volumes, for example
   `docker compose down --volumes --remove-orphans` with your usual Compose
   files and project name. This removes the database, the RDF store, Valkey and
   the executor's files, as well as the containers of services 0.4.0 no longer
   has (`livekit`, `livekit-agent`, `job-worker`, `job-scheduler`).
3. Remove those services from local Compose overrides, including their
   `*inference` lines in `deploy/compose.inference.yaml`. In `.env`, `JOB_*`,
   `JOBS_*` and `SSE_HEARTBEAT_SECONDS` are ignored and can be deleted.
4. For discovered Things, [install and enable the required discovery plugins](#external-discovery)
   before building the image. Start 0.4.0 and set it up as in [Getting Started](#getting-started).
   Recreate the tenants and restore their resources in dependency order.

   - For each manual Thing, send its saved `document` as the body of
     `POST /api/things`. Skip catalog entries generated by virtual Things
     and restore those from their definitions below. Re-enter device credentials.
   - Register sources with `POST /api/discovery/sources` and restore their
     credentials. Match each old source ID to its new ID. Registration alone
     can leave resources missing. For each discovered Thing, use
     `POST /api/discovery/sources/{source_id}/onboard` with
     `{"external_id": "<saved origin.external_id>"}` and both `sources:manage`
     and `things:write`. If the provider cannot resolve IDs, use
     `discover_external` and `onboard_candidate` to select the saved resource.
     Compare the new ID and document with the export. Reapply edits with
     `PUT /api/things/{thing_id}`, retaining the new provider bindings and
     protected fields. Update references wherever IDs changed.
   - Restore supported virtual definitions with
     `PUT /api/virtual-things/definitions/{thing_id}`. Keep the saved `status`
     and omit the response fields `version` and `shared_state_version`.

What changed for clients:

- Chat happens in an MCP or A2A client such as F13, LibreChat or Open WebUI,
  through `/mcp/assistant` and its `ask_wotbot` tool (see
  [A2A and MCP](#a2a-and-mcp)). The UI keeps Things, panels, sources and
  administration and opens at Things.
- Use the agent to create or revise a saved panel. The separate panel editors
  and the dedicated AI edit route have been removed. The administration UI
  keeps search, open, rename, delete, history and restore.
- The old chat UI's `/api/artifacts/{id}` and `/api/internal/artifacts/{id}`
  proxies are gone. Use the `viewUrl` returned by WoTBot for embedded panels,
  charts and images. Use `downloadUrl` for files and refresh expired links
  through the task or artifact tools.
- `/mcp/intents`, `/mcp/raw` and the backend's `/threads` routes are gone.
- WoTBot no longer schedules work, reacts to events by itself or stores
  structured records. A scheduler or workflow tool such as n8n does this
  instead, calling WoTBot over MCP or A2A, or the [Thing API](#thing-api)
  directly. A virtual Thing can compute a value on every read or emit an event
  when a condition is met.
- The `automation` tenant feature and the `jobs:manage` key scope are gone.
- A per-turn reasoning level can no longer be chosen; `REASONING_EFFORT_DEFAULT`
  applies.

### Deployment build

Coming from 0.3 or earlier, start with [Upgrading to 0.4.0](#upgrading-to-040).

Check out the version you want to run and configure `.env` as above. On the
Docker host, run the following from the repository root.

```bash
./build-images.sh
docker compose -f docker-compose.yaml --env-file .env --env-file .generated/images.env up -d
```

The helper loads five images into Docker for the builder's platform and
tags them with [`VERSION`](./VERSION). The API, Thing indexer, RDF service
and panel validator share the backend image. Specifying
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
follow the work it started. With `things:read` and panels enabled, use
`panel_search` to find a saved panel and `panel_get` to open it. To change it,
include the returned `panelId` in an `ask_wotbot` message or an A2A request.
The agent saves a new version on the same panel. Existing view links still
show the current panel when opened.

Keep the same `messageId` (A2A) or `requestId` (MCP) when retrying identical work
so actions are not repeated. Reuse the returned `contextId` to continue a
conversation, also one started over A2A. Each API key owns its tasks and
conversations. A disconnect
leaves work running; use task cancellation to stop it.

Files include temporary download links; retrieve the task or artifact again to
refresh an expired link. Generated panels are saved in Panels and returned with
a `panelUrl` that opens the normal WoTBot UI under its existing access controls.
Panels, charts and pictures can also include a [view link](apps/wotbot/README.md#view-links-and-mcp-apps).
Treat it as a credential. Anyone with the link can open the result without
signing in and may be able to operate the panel's Things.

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
| `POST /invoke-action` | `things:operate` | `thing_id`, `action_name`, `input` if required by the action |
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

Property reads return `result.payload`. Synchronous actions return
`"outcome": "completed_result"` with the payload in `completed_result.payload`.
In either case, JSON and text use `{"kind": "inline", "data": ...}` and
binary data uses `{"kind": "binary", "body_base64": ...}`.

**Retrying an action can execute it twice.** The runtime accepts
`idempotency_key` but currently ignores it. After a timeout, check the device
state before retrying an action with side effects.

Observing or subscribing returns a `subscription` with its `subscriptionId`
and `expiresAt`. A subscription belongs to the key that started it. Other keys,
even those of the same user, see an unknown ID. It stops after an hour without use
(`WOT_SUBSCRIPTION_IDLE_TTL_SECONDS`). Subscribing again, `/renew-subscription`
or an open `/events` stream keep it running. Writing properties and invoking
actions also need the tenant's `thing_operations` feature.

## External discovery

External catalogs live in a dedicated persistent source registry, separate from
the Thing catalog. The agent first uses `sources_search`, then searches exactly
one selected source with `discover_external`, and finally uses
`onboard_candidate` to create a resource Thing.

### Install and select plugins

The base image has no discovery plugins. The local Thing catalog works on
its own. To enable discovery, build trusted Python wheels from the separate
`wotbot-discovery-plugins` repository. The following example assumes sibling
checkouts, Python 3.12+ and `uv`. Run from the WoTBot root before building the
stack. The output directory must contain no previous wheels.

```sh
python3.12 ../wotbot-discovery-plugins/scripts/build.py \
  --out-dir deploy/discovery-plugins openapi dcat sensorthings
```

Set the active providers in `.env` for this demonstration deployment.

```dotenv
WOTBOT_DISCOVERY_PROVIDERS=openapi,dcat,sensorthings
```

Run `docker compose up -d --build` for development or use the
[deployment build](#deployment-build). The WoTBot Dockerfile installs all
wheels from [deploy/discovery-plugins](deploy/discovery-plugins/) offline.
Keep the wheel set with your deployment artifacts. Git ignores it. Rebuild
the image to change installed packages. To change only the active selection,
recreate the API container with the new environment.

The official IDs are `openapi`, `dcat`, `udata`, `wot-tdd`, `sensorthings`,
`toolhive`, `edc-v3` and `tx-bootstrap`. The plugin build accepts `all` to
build the complete set. Only providers named in the environment are active,
even when others are installed as dependencies. Missing or duplicate entries
stop startup. Check the selection in **Sources** or call
`GET /api/discovery/providers` with `sources:manage`.

The selection applies across the deployment. The tenant feature
`external_discovery` and existing permissions still apply. Set
`WOTBOT_DISCOVERY_PROVIDERS=none` to turn off all plugins. Existing sources
remain visible with `provider_available=false`. Their Things stay in the
catalog. Provider-backed actions, pending discovery downloads and refreshes
need the active plugin. Ordinary HTTP forms work independently. Re-enabling
a provider restores access to its sources without re-registration.

### Custom providers

Install an operator-reviewed package with a `wotbot.discovery.v1` Python
entry point. Its name must match the stable ID of the
[`DiscoveryProvider`](apps/wotbot/src/wotbot/discovery/providers/base.py)
subclass or instance. Plugins run in the API process. Only the operator can
load code. Source configuration and chat input cannot install modules.

Deployments using the older `WOTBOT_DISCOVERY_PROVIDER_MODULES` list of
`module:attribute` references on `PYTHONPATH` can leave
`WOTBOT_DISCOVERY_PROVIDERS` unset. Explicit `none` disables legacy modules
too. To combine private and official plugins, register all of them as entry
points and use one list of IDs.

### Register and use a source

When the agent proposes a source, the task pauses with the draft. The caller
registers it through the Sources page or API and replies with its `source_id`.
Automatic detection probes only enabled providers. Private network detection
requires a dedicated private probe and explicit selection of private access.

The source record contains provider configuration, network policy, semantic
metadata, and the required security scheme. Secret values are entered in the
source credential dialog and stored separately; they never pass through chat or
action inputs. Sources are not Thing Descriptions, are not semantically indexed
as Things, and are never created at startup.

Source search results are temporary and scoped to the conversation. Onboarding
creates an ordinary Thing linked to its source. The plugin repository describes
each supported protocol, generated actions and refresh behavior.

Install the plugins you want to test in the Python environment running pytest
and export their IDs in `WOTBOT_DISCOVERY_PROVIDERS`. Disabled providers are
skipped in the live test suite.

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
scripts/set-version.sh 0.4.0
scripts/check-version.sh
```

Release tags should be `v<version>` (for example `v0.4.0`). CI checks tag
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
