# UI

The Next.js administration UI. It manages what the agent works with (Things, sources,
panels, users and keys) and proxies browser requests to `wotbot`.

## Development

```bash
docker compose up -d ui
docker compose exec ui npm run lint
docker compose exec ui npm run typecheck
docker compose exec ui npm run test
```

See [UI](../../docs/development/ui.md) for how it works, its settings and where
things are.
