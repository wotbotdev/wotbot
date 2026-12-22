# WoTBot service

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
session. Data a run leaves is saved for later runs of the same thread, see
[saved data](code-executor.md#saved-data).

## Agent Architecture

The graph is assembled in [`src/wotbot/agent/builder.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/agent/builder.py). A router selects a branch, then the selected branch alternates between an LLM node and its allowed tools.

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

Prompts live in [`src/wotbot/agent/prompts`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/agent/prompts). Tool grouping lives in [`src/wotbot/agent/tool_groups.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/agent/tool_groups.py).

## A2A and MCP

See [A2A and MCP](../integrations/a2a-mcp.md) for how clients connect.

Both interfaces run in this API service. Shared execution and persistence live
in [`agent_api`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/agent_api); [`a2a`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/a2a) and
[`mcp`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/mcp) adapt their respective protocols. Both hand requests
to the LangGraph assistant, whose router picks the branch and tools; external
agents never call WoTBot's tools directly. Generated panels use the existing
panel service and are returned as links to the UI.

## Persistence And Migrations

The application schema is owned by Alembic migrations in [`src/wotbot/migrations`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/migrations). They ship inside the `wotbot` package so `alembic upgrade head` resolves them in every install mode. App startup calls `alembic upgrade head`, so API, worker, and indexer processes share the same schema path.

The schema of 0.4.0 starts with `0001_initial`: the statements in [`0001_initial.sql`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/migrations/versions/0001_initial.sql), Postgres's own dump of the schema, plus the database role and the default tenant. Later changes are new revisions on top of it. A database of WoTBot 0.3 or earlier carries revisions this chain does not know; startup refuses it instead of guessing (see [Upgrading to 0.4.0](../deployment/upgrading-to-0.4.md)).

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

The root [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example) documents required and optional settings. Runtime settings are defined in [`src/wotbot/core/settings.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/core/settings.py). [`src/wotbot/core/config.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/core/config.py) keeps the legacy cached `get_settings()` import path.

Common groups:

- LLM and embedding settings, including the main model's image-input capability.
- Shared internal API keys and registry tokens.
- Postgres, pgvector, and LangGraph checkpoint configuration.
- Redis, WoT runtime, virtual-servient, RDF service, and event stream settings.
- Code-executor URL, timeout, and retry settings.
- [Inference profiles and reasoning effort](../deployment/models.md).

## Important Files

- [`src/wotbot/api/main.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/api/main.py): FastAPI app composition.
- [`src/wotbot/cli.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/cli.py): process role entrypoint.
- [`src/wotbot/agent`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/agent): graph builder, nodes, prompts, and tools.
- [`src/wotbot/catalog`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/catalog): Thing registry, credentials, validation, and event outbox.
- [`src/wotbot/panels`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/panels): generated panel rendering, persistence, versions, and validation.
- [`src/wotbot/rdf`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/rdf): RDF graph indexing and SPARQL query service.
- [`src/wotbot/threads`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/threads): metadata and titles of A2A and MCP conversations.
- [`src/wotbot/search`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/search): embedding and vector search for Things.
- [`src/wotbot/thing_indexer`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/thing_indexer): Thing indexing worker.
- [`src/wotbot/virtual_things`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/virtual_things): virtual Thing definitions, bindings, validation, and dispatch.
- [`src/wotbot/workers`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/workers): process role implementations.
- [`src/wotbot/migrations`](https://github.com/wotbotdev/wotbot/tree/main/apps/wotbot/src/wotbot/migrations): Alembic migrations.

## Contributor Notes

- Keep the LangGraph stream wire contract and run lifecycle in
    `wotbot.threads.runs`.
- Keep thread ids aligned across UI, LangGraph, and code execution.
- Keep prompts concise and prefer clearer tool boundaries over longer instructions.
- Treat schema changes as migration changes and verify with `alembic check`.
- Keep direct device/runtime access behind internal services.
