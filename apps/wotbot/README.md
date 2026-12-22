# WoTBot

The Python service behind WoTBot: the LangGraph agent, the MCP and A2A endpoints, the
Thing catalog and the other HTTP APIs, and the workers for indexing and RDF.

## Development

```bash
docker compose up -d wotbot
docker compose exec wotbot sh -lc "cd /app && python -m pytest tests"
```

See [WoTBot service](../../docs/development/wotbot.md) for how it works, its settings and where
things are.

Related: [A2A and MCP](../../docs/integrations/a2a-mcp.md),
[tenants](../../docs/administration/tenants.md),
[users and permissions](../../docs/administration/users.md),
[sign-in](../../docs/administration/sign-in.md),
[panel validation](../../docs/panels/validation.md).
