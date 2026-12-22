# Optional services

By default, Compose starts everything on one host. You can leave out features you
do not need and use your own Postgres and Valkey.

## Leaving out features

Set a switch to `0` in `.env`. Compose then does not start the container, and
WoTBot turns the feature off for every tenant, whatever the tenant's own
[settings](../administration/tenants.md#features-and-models) say.

| Switch | Container | Without it |
| --- | --- | --- |
| `PANELS_ENABLED` | `panel-validator` | No panels. Existing panels and their view links do not open. Charts stay interactive, but clients that cannot show them get no picture. |
| `CODE_EXECUTION_ENABLED` | `code-executor` | No Python, so no charts, calculations or file exports. Existing charts still open; saved pictures and files do not. Computed virtual Things do not work. |
| `VIRTUAL_THINGS_ENABLED` | `virtual-servient` | No virtual Things. |
| `RDF_ENABLED` | `rdf-service` | No SPARQL queries over the local catalog. Search, and SPARQL endpoints registered as Things, still work. |

Use only `1` or `0`; Compose rejects other values. Apply a change with the same
`docker compose ... up -d` command as before, which also removes the containers no
longer needed. Data is kept, so a feature works again after you switch it back on.

With all four at `0`, six containers remain: `wotbot`, `thing-indexer`,
`wot-runtime`, `ui`, Postgres and Valkey.

## Using your own Postgres

```dotenv
BUNDLED_POSTGRES=0
REGISTRY_DATABASE_URL=postgresql://wotbot:<password>@db.example.org:5432/wotbot?sslmode=require
```

- The server needs the [pgvector](https://github.com/pgvector/pgvector) extension.
    WoTBot is tested with Postgres 17 and pgvector 0.8.2.
- Give WoTBot a database of its own. The user must own it.
- On first start WoTBot creates the `vector` extension and a role without login,
    which keeps tenants apart. If the user may not do this, startup stops with a
    message. An administrator then creates the extension with
    `CREATE EXTENSION vector` or runs the role commands from the message.

`AGENT_STATE_DATABASE_URL` can put conversation state in another database.

## Using your own Valkey

```dotenv
BUNDLED_VALKEY=0
REDIS_URL=rediss://:<password>@cache.example.org:6380/1
```

- Valkey 8 is tested. Redis needs version 6.2 or later.
- Use a database number (`/1` above) that no other application uses.
- Turn on persistence and do not let the server evict keys: it carries the
    catalog changes that the search index and RDF store have yet to read.

Both servers must be reachable from the containers. `localhost` means the
container itself; use the host's name or address. The services connect through
the `egress-api` network.

## Adding WoTBot to another Compose project

Include `deploy/compose.yaml` and set the switches in the environment that
Compose reads:

```yaml
include:
  - path: ../wotbot/deploy/compose.yaml
    env_file: ./wotbot.env
```

The services also read `.env` in the WoTBot checkout. Set
`PANEL_VALIDATOR_SECCOMP_PROFILE` to the absolute path of
`deploy/panel-validator-seccomp.json` if you keep panels.
