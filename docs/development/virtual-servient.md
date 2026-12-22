# Virtual servient

`virtual-servient` is the internal Node.js service that produces WoTBot Virtual Things as concrete Web of Things Things. It watches virtual Thing definitions stored by `wotbot`, exposes them through node-wot, and registers the produced Thing Descriptions back into the catalog.

## What This Service Owns

- Producing virtual Things through node-wot.
- Concrete HTTP forms for virtual properties, actions, and events.
- Event trigger loops for interval and source-event emitted bindings.
- Explicit virtual event emission from wotbot's Thing event stream.
- Catalog registration and cleanup for produced virtual Thing TDs.

It does not own virtual Thing definitions or handler code. `wotbot` remains the source of truth for definitions, bindings, handler execution, and catalog storage.

## Runtime Shape

```text
wotbot VirtualThingStore
  -> Redis thing_events stream
  -> virtual-servient
     -> node-wot producer servient
     -> concrete virtual Thing TDs in wotbot catalog
     -> wot-runtime consumes them like normal Things
```

Property reads and action invocations call back into `wotbot`'s virtual Thing dispatcher. Emitted events are evaluated by `wotbot`; this service owns the live WoT event emission on the produced Thing.

### Things of several tenants

This service produces the virtual Things of every tenant, and two tenants may use the same ID or title. `wotbot` therefore names every Thing to it by an internal ID, `urn:wotbot:thing:<tenant>:<Thing ID>`, and converts it back before a handler or a user sees it. Change events carry it as `internalId`.

Each Thing is served below a path made from that ID, never from its title. node-wot would make it from the title and number equal ones in the order in which they start, so that after a restart a path could lead to another tenant's Thing.

One Thing must not disturb the others. If one cannot start, for example because the device it listens to is gone or does not answer within `HTTP_REQUEST_TIMEOUT_MS`, that is logged and the next one starts. An error that nothing catches ends the process and stops the Things of every tenant.

## Development

### With Docker Compose

```bash
docker compose up -d virtual-servient
```

The dev override builds the local service, bind-mounts the app, and runs `tsx watch`.

### Directly

```bash
cd apps/virtual-servient
npm install
npm run dev
```

Use `npm run build` for TypeScript compilation, `npm run test` for unit tests, and `npm run lint` for ESLint.

### Generated contract types

The wotbot↔servient wire shape has a single source of truth: wotbot's `VirtualThingServientView` Pydantic model. The committed `schema/servient-view.schema.json` and `src/types.generated.ts` are derived from it, so `npm run build` and the tests need no extra step.

Regenerate them after changing the model:

```bash
npm run gen:types      # exports the schema from wotbot, then regenerates the TS
npm run check:contract # regenerates and fails (git diff) if anything is stale
```

`gen:types` runs wotbot's contract exporter with `${PYTHON:-python3}`. Use `PYTHON=../../.venv/bin/python npm run gen:types` from this directory when you want the repo venv explicitly. `check:contract` runs in CI to catch drift. Do not hand-edit `src/types.generated.ts`.

## Environment

The Docker image defaults to:

- `REGISTRY_URL=http://wotbot:8123`
- `REDIS_URL=redis://valkey:6379`
- `PORT=3013`
- `WOT_PORT=3014`
- `VIRTUAL_SERVIENT_PUBLIC_URL=http://virtual-servient:3014`
- `VIRTUAL_SERVIENT_EVENTS_GROUP=virtual_servient`
- `VIRTUAL_SERVIENT_RECONCILE_INTERVAL_MS=30000`

Compose also sets `VIRTUAL_SERVIENT_REGISTRY_TOKEN` from the root environment. See [`src/config.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/config.ts) and the root [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example).

## Important Files

- [`src/index.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/index.ts): service startup and health routes.
- [`src/config.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/config.ts): environment parsing.
- [`src/manager.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/manager.ts): definition reconciliation, production lifecycle, and event emission.
- [`src/td.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/td.ts): concrete Thing Description/form generation.
- [`src/triggers.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/triggers.ts): interval and source-event trigger setup.
- [`src/types.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/types.ts): runtime type aliases over the generated contract (`ThingDescription` plus re-exports of `src/types.generated.ts`).
- [`src/types.generated.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/types.generated.ts): generated definition-view types (do not edit; see [Generated contract types](#generated-contract-types)).
- [`src/events.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/events.ts): Redis stream consumer for definition and emission events.
- [`src/servient.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/servient.ts): node-wot servient setup.
- [`src/clients/wotbot.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/clients/wotbot.ts): internal wotbot API client.
- [`src/redis.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/virtual-servient/src/redis.ts): shared Redis client.

## Contributor Notes

- Keep definition persistence and handler execution in `wotbot`; this service should stay focused on producing WoT Things.
- Prefer adding event trigger behavior in `manager.ts` and reusing the existing `thing_events` stream for cross-process delivery.
