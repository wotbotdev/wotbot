# Code executor

`code-executor` is the internal Python execution service used by the wotbot agent's `run_code` tool and virtual Thing handlers. It runs every Python snippet in a new process, saves the data a chat needs again, captures stdout and chart/image artifacts, and returns compact results to `wotbot`.

## What This Service Owns

- Python execution for analysis workflows.
- Virtual Thing computed-property, computed-action, and emitted-event handler execution.
- A process, a Unix user and limits for every run.
- A folder of saved data per agent conversation.
- Matplotlib, Plotly, and explicit image artifact capture.
- Cleanup of expired saved data and artifacts.

The UI never executes Python directly, and browsers should not call this service directly.

## Runtime Shape

```text
wotbot run_code / virtual Thing dispatcher
  -> code-executor
     -> loader (libraries imported) -> new process per run
     -> saved data of the conversation
     -> stdout / image / Plotly artifacts
  -> wotbot tool result / handler result
  -> MCP and A2A downloads and view links for agent results
```

MCP and A2A turns use the thread ID as `session_id`, so saved data follows the conversation. Virtual Thing handlers send none and keep nothing here; their `state` is stored by WoTBot.

## Device Access

Executed code reaches devices through the `wot` module (`read_property`, `write_property`, `invoke_action`). It holds no service credential. Each `POST /execute` carries a `wot_token` that `wotbot` issues for that execution: it acts for whoever runs the code (an API key or a virtual Thing) in their tenant, and allows at most reading and operating Things, within that person's rights. The `wot` client sends its calls with this token to `wotbot`'s runtime routes (`WOTBOT_URL` + `/api/wot/runtime/...`), which check it like any other credential. The token is only set while its execution runs, and `wotbot` revokes it as soon as the execution returns. Without a token, device calls fail.

## Runs

A **loader** process imports the libraries once. For every run it forks itself, which takes about 20 milliseconds instead of the second an import takes. It never runs submitted code and holds no secrets. If it dies, the server starts a new one.

The process of a run ends with the run, together with everything it started. Nothing stays in memory between runs, so only code that is running needs capacity.

| Limit | Setting | Default |
| --- | --- | --- |
| Runs at the same time | `MAX_CONCURRENT_RUNS` | 8 |
| Kept free for virtual Things when a chat starts one | `RESERVED_HANDLER_RUNS`, less than the above | 2 |
| Waiting for a free run | `RUN_WAIT_SECONDS` | 5 |
| Memory per run, on top of the libraries | `RUN_MEMORY_MB` | 512 |
| Processes and threads per run | `RUN_MAX_PROCESSES` | 32 |
| Time per run | `EXECUTION_TIMEOUT_SECONDS`, or less if the caller says so | 300 |

If no run becomes free, the executor answers with status 429 and says that nothing was run. WoTBot passes this on as an ordinary failure, not as an uncertain outcome. A handler that reads another computed virtual Thing waits for a second run while it holds its own. WoTBot therefore says how many levels of virtual Things lie below a handler, and a run only starts if that many places stay free. So handlers cannot use up the places they are waiting for.

A run is stopped when its time is up, when its chat is deleted, or when nobody waits for its result any more. WoTBot passes on the `timeout_seconds` of a handler (30 by default). If a timer fires while its handler is still running, that turn is left out.

Code that needs too much memory fails with a `MemoryError`; if the container itself runs out, the kernel ends a run before the server or the loader. Maths libraries use one thread per run.

The container's own limits are `CODE_EXECUTOR_CPUS` (0.50), `CODE_EXECUTOR_MEMORY` (1024M) and `CODE_EXECUTOR_PIDS` (320). Raise them together with the number of runs. The memory of all runs may add up to more than the container has, because few runs use their full budget.

## Saved Data

After a successful run, the DataFrames, Series, arrays, dicts, lists and tuples it assigned at top level are saved under their names. A later run of the same conversation reads them:

```python
df = load("df")
```

- Everything else is gone after a run: functions, imports, open connections, numbers and strings.
- A failed run changes nothing that was saved.
- A new value replaces the old one even if it cannot be saved itself, for example because it is empty or a single number. `load()` then no longer finds the name.
- Results list what is saved in `saved_data`, with its shape, when it was saved (`saved_at`) and when its source data was fetched (`data_from`). Data calculated from loaded data keeps the older `data_from`. `not_saved` names what was too large or cannot be saved.
- A conversation keeps up to `SAVED_DATA_MAX_BYTES` (256 MB) and 24 entries. The oldest make room for new ones.
- It is deleted `SAVED_DATA_TTL_SECONDS` (7 days) after its last use, or with the conversation or tenant. It survives a restart of the service.
- Runs of the same conversation wait for each other. Another tenant that names the same conversation gets a folder of its own.

Saved data is stored as pickle under `ARTIFACTS_DIR/.data`. Only runs unpickle it, never the server.

## Results

`POST /execute` returns an explicit `ok` status. Python failures return `ok: false`,
a bounded `error` summary, and completed `wot_calls`, even when stdout is truncated.
Failed runs discard generated artifacts and data. That does not undo device
actions that already completed.

The backend retries only connection/pool failures before sending a request. Lost
responses, read/write transport failures and HTTP errors never automatically replay
code. An uncertain outcome asks the caller to inspect device state before retrying.
Deploy the executor and backend together: the backend requires a boolean `ok` in
execution responses and treats missing status as an uncertain outcome.

## Execution Environment

Every run starts with common analysis tools:

- `pandas` as `pd`
- `numpy` as `np`
- `matplotlib.pyplot` as `plt`
- `plotly.io` as `pio`
- `requests`
- `save_image(...)` and `save_artifact(...)`
- `load(name)` for [saved data](#saved-data)
- a small `wot` helper client for runtime reads, writes, and action invocation

Installed packages are defined in [`pyproject.toml`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/pyproject.toml).

## Artifacts

Artifacts are written under `ARTIFACTS_DIR`, defaulting to `/tmp/code-executor-artifacts`.

- `plt.show()` captures the current Matplotlib figure as a PNG.
- `fig.show()` captures Plotly figures as JSON that can be rendered by the UI.
- `save_image(...)` stores PIL images, bytes, and file-like images as PNG artifacts.
- `save_artifact(data, filename=..., mime_type=...)` exports bytes, UTF-8 text, or
    an open binary stream.
- A cleanup task removes artifacts older than `ARTIFACTS_TTL_SECONDS`.

Serialize tables explicitly, for example:

```python
save_artifact(df.to_csv(index=False), filename="data.csv", mime_type="text/csv")
```

Files are staged during execution and published by the server only after
success. Failed, cancelled and timed-out runs discard their staged files. Results contain descriptors (`id`, filename, MIME type,
byte size, SHA-256 and expiry), without embedding file bodies.

Artifacts are deleted when they expire, not with their conversation.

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

Current protections include a process, a Unix user and limits per run, read-only Compose configuration, `no-new-privileges`, and CPU, memory, and PID limits for the container.

All runs share one kernel. That suits tenants who work in the same organisation. For tenants who do not trust each other, turn code execution off (`CODE_EXECUTION_ENABLED=0`) or give each its own installation.

### Isolation between runs

With `ISOLATE_SESSIONS=true`, as Compose sets it, every run has its own Unix user (`20000`–`59999`) without any capabilities:

- Code reads and writes only what its own run made, and reads the saved data of its own conversation. It cannot list, read, change or delete published artifacts, saved data of others, what other runs stage, or their files in `/tmp`.
- It cannot signal the processes of other runs, or the loader. When a run ends, everything it still runs is killed and its files are removed.
- `HOME` and `TMPDIR` point to a directory only the run can open. Use `tempfile` for scratch files: a fixed name directly in `/tmp` fails with `PermissionError` while another run uses it.

To start processes as other users, the server runs as root with only the capabilities `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `KILL`, `SETGID` and `SETUID`. It refuses to start if they are missing. Deployments that do not use [`deploy/compose.yaml`](https://github.com/wotbotdev/wotbot/blob/main/deploy/compose.yaml) must set the variable, the user and the capabilities themselves.

The image itself still defaults to the unprivileged `appuser` with isolation off, for development outside Compose. All runs then share one user and code can reach the files of every conversation, so do not run more than one tenant that way. The server logs a warning.

### Secrets

The server also keeps its secrets out of reach of executed code:

- It accepts only JSON from runs and checks every file they publish, because executed code can write to the connection.
- The loader starts as a fresh interpreter, holding none of the server's memory, with only an allowlist of environment variables (`PATH`, `HOME`, locale, a few Python and Matplotlib settings; see `SANDBOX_ENV_NAMES` in [`constants.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/constants.py)).
- The server marks itself non-dumpable, so its `/proc` entries (environment with `INTERNAL_API_KEY`, memory) are unreadable to other processes of that user.
- The container has no init process holding the environment; the server adopts and reaps what runs leave behind. Start it with `python -m code_executor`, which also covers the `--reload` supervisor.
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

Settings are defined in [`code_executor/models/settings.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/models/settings.py). The main groups are the limits of runs, saved data, artifact storage and TTL, logging, internal auth, and `WOTBOT_URL` for device access.

## Important Files

- [`code_executor/api`](https://github.com/wotbotdev/wotbot/tree/main/apps/code-executor/code_executor/api): FastAPI app, routes, cleanup loop, and auth dependencies.
- [`code_executor/runner.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/runner.py): the server's side of a run: slots, timeouts, results.
- [`code_executor/slots.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/slots.py): how many runs work at once, and which have to leave places free.
- [`code_executor/loader.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/loader.py): the process with the libraries, and what a forked run does.
- [`code_executor/saved_data.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/saved_data.py) and [`run_data.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/run_data.py): saved data, on the server's side and inside a run.
- [`code_executor/run_users.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/run_users.py): the Unix users of runs.
- [`code_executor/execution_environment.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/execution_environment.py): globals, stdout capture, and artifact capture.
- [`code_executor/wot_client.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/code_executor/wot_client.py): WoT runtime helper exposed to executed code.
- [`code_executor/models`](https://github.com/wotbotdev/wotbot/tree/main/apps/code-executor/code_executor/models): settings and request/response schemas.
- [`Dockerfile`](https://github.com/wotbotdev/wotbot/blob/main/apps/code-executor/Dockerfile): container image.

## Current Gaps

- One container only: the locks per conversation, the Unix users and `.staging` belong to one server.
- The service favours practical isolation over strong sandbox guarantees. [Execution model](execution-model.md) has the reasons and the alternatives.
