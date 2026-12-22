# Code executor

`code-executor` is the internal Python execution service used by the wotbot agent's `run_code` tool and virtual Thing handlers. It runs Python snippets in long-lived per-session worker processes, captures stdout and chart/image artifacts, and returns compact results to `wotbot`.

## What This Service Owns

- Python execution for analysis workflows.
- Virtual Thing computed-property, computed-action, and emitted-event handler execution.
- One worker process per agent conversation or virtual Thing handler session.
- Session-local variables and imports that survive successful calls.
- Matplotlib, Plotly, and explicit image artifact capture.
- Cleanup of idle sessions and expired artifacts.

The UI never executes Python directly, and browsers should not call this service directly.

## Runtime Shape

```text
wotbot run_code / virtual Thing dispatcher
  -> code-executor
     -> session worker process
     -> stdout / image / Plotly artifacts
  -> wotbot tool result / handler result
  -> MCP and A2A downloads and view links for agent results
```

MCP and A2A turns use the thread ID as the code-executor session id so analysis state follows the conversation. Virtual Thing bindings use their own stable session ids.

## Device Access

Executed code reaches devices through the `wot` module (`read_property`, `write_property`, `invoke_action`). It holds no service credential. Each `POST /execute` carries a `wot_token` that `wotbot` issues for that execution: it acts for whoever runs the code (an API key or a virtual Thing) in their tenant, and allows at most reading and operating Things, within that person's rights. The `wot` client sends its calls with this token to `wotbot`'s runtime routes (`WOTBOT_URL` + `/api/wot/runtime/...`), which check it like any other credential. The token is only set while its execution runs, and `wotbot` revokes it as soon as the execution returns. Without a token, device calls fail.

## Session Model

Each session has its own Python worker process, started as a fresh interpreter (not a fork of the server). On POSIX systems, execution happens in a forked child of the worker's current good state:

- successful execution promotes the child to the new live worker
- failed execution keeps the previous good worker state
- timed-out execution terminates the child and keeps the previous good worker state

This gives the agent practical rollback behavior without resetting the whole session after every mistake.

`POST /execute` returns an explicit `ok` status. Python failures return `ok: false`,
a bounded `error` summary, and completed `wot_calls`, even when stdout is truncated.
Failed runs discard generated artifacts. Rolling back Python
state does not undo device actions that already completed.

The backend retries only connection/pool failures before sending a request. Lost
responses, read/write transport failures and HTTP errors never automatically replay
code. An uncertain outcome asks the caller to inspect device state before retrying.
Deploy the executor and backend together: the backend requires a boolean `ok` in
execution responses and treats missing status as an uncertain outcome.

## Execution Environment

Workers preload common analysis tools:

- `pandas` as `pd`
- `numpy` as `np`
- `matplotlib.pyplot` as `plt`
- `plotly.io` as `pio`
- `requests`
- `save_image(...)`
- a small `wot` helper client for runtime reads, writes, and action invocation

Installed packages are defined in [`pyproject.toml`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/pyproject.toml).

## Artifacts

Artifacts are written under `ARTIFACTS_DIR`, defaulting to `/tmp/code-executor-artifacts`.

- `plt.show()` captures the current Matplotlib figure as a PNG.
- `fig.show()` captures Plotly figures as JSON that can be rendered by the UI.
- `save_image(...)` stores PIL images, bytes, and file-like images as PNG artifacts.
- `save_artifact(data, filename=..., mime_type=...)` exports bytes, UTF-8 text, or
    an open binary stream.
- A cleanup task removes idle sessions and artifacts older than `ARTIFACTS_TTL_SECONDS`.

Serialize tables explicitly, for example:

```python
save_artifact(df.to_csv(index=False), filename="data.csv", mime_type="text/csv")
```

Files are staged during execution and published by the supervising process
only after success. Failed, cancelled and timed-out runs discard their staged
files. Same-session executions are serialized so their pipe responses and
files cannot be mixed. Results contain descriptors (`id`, filename, MIME type,
byte size, SHA-256 and expiry), without embedding file bodies.

Artifact cleanup is TTL-based rather than tied directly to thread deletion.

Exports use `FILE_ARTIFACTS_TTL_SECONDS` (default seven days from publication), independently of
charts and images (`ARTIFACTS_TTL_SECONDS`, also seven days by default). Reads do not extend retention;
expired exports are unavailable even before cleanup removes their bytes. Limits
default to 64 MiB per file, 16 files per run, and 256 MiB total per run.

WoTBot reads metadata from `/artifacts/{id}/metadata` and original bytes from
`/artifacts/{id}/content`. Both routes require authentication. The content route
returns an attachment, including for JSON and HTML exports. WoTBot renders Plotly
charts in its view service and issues temporary download links to MCP and A2A clients.

Each artifact belongs to the tenant it was made for. WoTBot names the tenant as
`owner` when it runs code and as `X-Artifact-Owner` when it
reads one; another tenant's artifact is answered like a missing one (404). Artifacts
without an owner, from before tenants existed, belong to the `default` tenant.

Compose stores artifacts on the `executor-artifacts` volume at
`/tmp/code-executor-artifacts`.
Standalone deployments should point `ARTIFACTS_DIR` at persistent storage if
exports must survive service replacement.

## Security Boundary

This service is safer than running code in the main agent process, but it is not a strong sandbox or micro-VM.

Current protections include per-session worker processes and Unix users, rollback on failure, read-only Compose configuration, `no-new-privileges`, and CPU, memory, and PID limits.

### Session isolation

With `ISOLATE_SESSIONS=true`, as Compose sets it, every session runs as its own Unix user (`20000`–`59999`) without any capabilities:

- Code reads and writes only what its own session made. It cannot list, read, change or delete published artifacts, what other sessions stage, or their files in `/tmp`.
- It cannot signal the processes of other sessions. When a session ends, everything it still runs is killed and its files are removed.
- `HOME` and `TMPDIR` point to a directory only the session can open. Use `tempfile` for scratch files: a fixed name directly in `/tmp` fails with `PermissionError` while another live session uses it.

To start processes as other users, the server runs as root with only the capabilities `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `KILL`, `SETGID` and `SETUID`. It refuses to start if they are missing. Deployments that do not use [`deploy/compose.yaml`](https://github.com/wotbotdev/wotbot/blob/main/deploy/compose.yaml) must set the variable, the user and the capabilities themselves.

The image itself still defaults to the unprivileged `appuser` with isolation off, for development outside Compose. All sessions then share one user and code can reach the files of every session, so do not run more than one tenant that way. The server logs a warning.

### Secrets

The server also keeps its secrets out of reach of executed code:

- It accepts only JSON from its workers and checks every file they publish, because executed code can write to the worker's connection.
- Workers start as fresh interpreters, holding none of the server's memory, with only an allowlist of environment variables (`PATH`, `HOME`, locale, a few Python and Matplotlib settings; see `SANDBOX_ENV_NAMES` in [`constants.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/constants.py)).
- The server marks itself non-dumpable, so its `/proc` entries (environment with `INTERNAL_API_KEY`, memory) are unreadable to other processes of that user.
- The container has no init process holding the environment; the server adopts and reaps the worker processes it retires. Start it with `python -m code_executor`, which also covers the `--reload` supervisor.
- Compose gives the container only the settings it needs (no `env_file`) and puts it on its own internal `sandbox` network, which only its callers (wotbot, ui) share. Code cannot reach the database, Valkey or the WoT runtime.
- Device access goes through WoTBot with a per-execution token (see [Device Access](#device-access)).

User code still runs through Python `exec(...)`, can import installed packages, and can call the services on the `sandbox` network, which require their own credentials.

## Development

### With Docker Compose

```bash
docker compose up -d code-executor
```

The dev override builds the `builder` stage, bind-mounts the package, exposes port `8888`, and runs `python -m code_executor --reload`.

### Directly

```bash
cd apps/code-executor
pip install -e .
python -m code_executor --reload
```

## Environment

Settings are defined in [`code_executor/models/settings.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/models/settings.py). The main groups are session limits, execution timeout, artifact storage and TTL, logging, internal auth, and `WOTBOT_URL` for device access.

## Important Files

- [`code_executor/api`](https://github.com/wotbotdev/wotbot/tree/main/apps/code-executor/code_executor/api): FastAPI app, routes, cleanup loop, and auth dependencies.
- [`code_executor/session_pool.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/session_pool.py): async session orchestration.
- [`code_executor/worker.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/worker.py): worker process lifecycle and rollback behavior.
- [`code_executor/execution_environment.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/execution_environment.py): globals, stdout capture, and artifact capture.
- [`code_executor/wot_client.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/wot_client.py): WoT runtime helper exposed to executed code.
- [`code_executor/models`](https://github.com/wotbotdev/wotbot/tree/main/apps/code-executor/code_executor/models): settings and request/response schemas.
- [`Dockerfile`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/Dockerfile): container image.

## Current Gaps

- The automated test suite is still small and currently focuses on web artifact behavior.
- Artifact cleanup is TTL-based rather than thread-scoped.
- The service favors practical isolation and rollback over strong sandbox guarantees.
- Open sessions count against the container's limits even while idle, so about 9 fill it. [`execution-model.md`](execution-model.md) has the measurements and a proposed redesign.
