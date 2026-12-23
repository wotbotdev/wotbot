# WoTBot

WoTBot is an assistant for the [Web of Things](https://www.w3.org/WoT/). It finds,
operates and analyzes devices and data sources, and builds small web panels for
them. Chat clients reach it over MCP and A2A; a web UI manages Things, sources,
panels and access.

## Quick start

You need Docker with Compose and Buildx, and an OpenAI-compatible model.

```bash
cp .env.example .env    # then set the five values below
docker compose up -d --build
```

Set `OPENAI_API_KEY`, `WOT_RUNTIME_REGISTRY_TOKEN`, `WOT_RUNTIME_API_TOKEN`,
`INTERNAL_API_KEY` and `INIT_ADMIN_TOKEN`
([what they are for](docs/getting-started.md#required-settings)), then open
`http://localhost:3000`. The example settings have no sign-in: use them only on a
trusted machine.

Version 0.4.0 cannot upgrade a database of 0.3 or earlier. See
[Upgrading to 0.4.0](docs/deployment/upgrading-to-0.4.md).

## Documentation

The documentation is at <https://wotbotdev.github.io/wotbot/>, built from
[`docs/`](docs/index.md):

- [Getting started](docs/getting-started.md) and [concepts](docs/concepts.md)
- [Connect chat clients over A2A and MCP](docs/integrations/a2a-mcp.md), or use the
  [Thing API](docs/integrations/thing-api.md)
- [External discovery](docs/integrations/discovery.md)
- [Deployment](docs/deployment/build.md), [optional services](docs/deployment/minimal.md),
  [sign-in](docs/administration/sign-in.md) and
  [tenants](docs/administration/tenants.md)
- [Development](docs/development/index.md)

To read it as a website:

```bash
python -m pip install -r docs/requirements.txt && mkdocs serve
```

## Services

| Service | Role |
| --- | --- |
| [wotbot](docs/development/wotbot.md) | Python agent, MCP and A2A endpoints, Thing catalog and other APIs |
| [ui](docs/development/ui.md) | Next.js administration UI and proxy to the backend |
| [code-executor](docs/development/code-executor.md) | Runs the agent's Python code |
| [wot-runtime](docs/development/wot-runtime.md) | Reads, writes, invokes and subscribes to Things through node-wot |
| [virtual-servient](docs/development/virtual-servient.md) | Serves computed (virtual) Things |

## License

[MIT](LICENSE). See also the [project notice](NOTICE.md),
[third-party credits](THIRD_PARTY_NOTICES.md) and [license texts](licenses/).
