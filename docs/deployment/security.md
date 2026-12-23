# Security boundary

`wotbot` assumes an internal-service deployment model. Public traffic should terminate at `ui`, with `wotbot`, `code-executor`, `wot-runtime`, `virtual-servient`, `rdf-service`, Postgres, and Valkey kept off the public internet.

Python code of all tenants runs in one container with a shared kernel. Do not offer code execution to tenants who do not trust each other, see [security boundary](../development/code-executor.md#security-boundary).

Shared internal credentials protect service-to-service calls. Use random values: with sign-in on, WoTBot refuses to start with those from `.env.example`. Set `CODE_EXECUTOR_API_KEY` as well, so that the container running the agent's code does not hold `INTERNAL_API_KEY`, which also signs view links and panel tickets.

Generated panels cannot load from or connect to servers outside a fixed list. Browsers offer no such limit for WebRTC. WoTBot removes it from the page and refuses panels that use it or embedded frames, through which it could be reached, which stops mistakes but not every deliberately hostile panel. Such a panel could pass on what it can read for the person looking at it. Registry API keys are intended for registry management and search, not direct unrestricted device control.
