# Virtual Servient

The internal Node.js service that serves the virtual Things defined in `wotbot` through
node-wot and registers their Thing Descriptions in the catalog.

## Development

```bash
docker compose up -d virtual-servient
(cd apps/virtual-servient && npm run gen:types)  # after changing VirtualThingServientView
```

See [Virtual servient](../../docs/development/virtual-servient.md) for how it works, its settings and where
things are.
