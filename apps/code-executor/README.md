# Code Executor

The internal service that runs Python for the agent's `run_code` tool and for virtual
Thing handlers, in one worker process per session. It is not a strong sandbox: read the
[security boundary](../../docs/development/code-executor.md#security-boundary) before
deploying it outside the provided Compose files.

## Development

```bash
docker compose up -d code-executor
```

See [Code executor](../../docs/development/code-executor.md) for how it works, its settings and where
things are.
