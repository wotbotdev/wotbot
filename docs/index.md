# WoTBot

WoTBot is an assistant for the [Web of Things](https://www.w3.org/WoT/). It finds,
operates and analyzes devices and data sources, and builds small web panels for
them. Chat clients reach it over MCP and A2A; a web UI manages Things, sources,
panels and access.

## Where to start

- [Getting started](getting-started.md): run the stack locally.
- [Concepts](concepts.md): Things, Thing Descriptions and WoTBot's own terms.
- [A2A and MCP](integrations/a2a-mcp.md): connect a chat client or agent.
- [Thing API](integrations/thing-api.md): use devices from scripts and workflow tools.
- [Deployment build](deployment/build.md): run it without source mounts.
- [Optional services](deployment/minimal.md): leave out features, or use your own Postgres and Valkey.
- [Upgrading to 0.4.0](deployment/upgrading-to-0.4.md): coming from 0.3 or earlier.
- [Development](development/index.md): work on WoTBot itself.

## Services

```text
browser -> ui ---------\
chat clients (MCP, A2A) -> wotbot -> code-executor
                                  -> wot-runtime -> devices
                                  -> virtual-servient
                                  -> postgres / valkey
```

| Service | Role |
| --- | --- |
| [wotbot](development/wotbot.md) | Python agent, MCP and A2A endpoints, Thing catalog and other APIs |
| [ui](development/ui.md) | Next.js administration UI and proxy to the backend |
| [code-executor](development/code-executor.md) | Runs the agent's Python code |
| [wot-runtime](development/wot-runtime.md) | Reads, writes, invokes and subscribes to Things through node-wot |
| [virtual-servient](development/virtual-servient.md) | Serves computed (virtual) Things |

Docker Compose also starts Postgres with pgvector, Valkey, an RDF service, a Thing
indexer and the panel validator. Several of these are [optional](deployment/minimal.md).
