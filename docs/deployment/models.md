# Model settings

`OPENAI_API_KEY`, `OPENAI_MODEL` and `OPENAI_API_BASE_URL` set the default models. Tenants can use others
through inference profiles.

## Configuring inference profiles

1. Copy [the example](https://github.com/wotbotdev/wotbot/blob/main/deploy/inference-profiles.example.yaml) and enter OpenAI-compatible endpoints and
   model IDs. Name separate environment variables for chat and embedding credentials.
2. Put the credentials in a private environment file outside the repository, not in the YAML or the shared
   `.env`.
3. Save this as `deploy/compose.inference.yaml`:

```yaml
x-inference: &inference
  env_file:
    - ${PROFILE_SECRETS}
  volumes:
    - ${PROFILE_FILE}:/etc/wotbot/profiles.yaml:ro
  environment:
    WOTBOT_INFERENCE_PROFILES_FILE: /etc/wotbot/profiles.yaml
services:
  wotbot: *inference
  thing-indexer: *inference
```

Set `PROFILE_FILE` and `PROFILE_SECRETS` to absolute host paths and start from the repository root:

```bash
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.inference.yaml up -d
```

Then [assign a profile](../administration/tenants.md#features-and-models) to a tenant. Restart both services
after changing the file or credentials. Keep the default models configured for tenants without a profile,
and reassign tenants before removing one: a missing profile stops their inference. A missing credential
or wrong embedding dimension stops startup.

An override from 0.3 also lists `livekit-agent` and `job-worker`. Remove those lines, or Compose refuses the
file. See [Upgrading to 0.4.0](upgrading-to-0.4.md).

### Changing models of a running tenant

A new chat model leaves the search index alone. Agent runs already going stop at their next check; start a new
one.

A new embedding endpoint or model rebuilds the tenant's index, as does reactivating a tenant. Embeddings
must match `SEARCH_VECTOR_DIMENSIONS`.

| Index | Semantic search |
| --- | --- |
| pending, rebuilding, `failed` or incompatible | `503` |
| `partial` | works without the Things that could not be indexed; the indexer log names them |

A rebuild resumes after interruptions. Retries back off up to 10 minutes when `failed` and up to a day when
`partial`; changing a Thing indexes it again at once. The status is under
**Platform administration → Tenants** and in `GET /api/tenants/{id}`.

## Reasoning effort

For models that can be told how hard to think. Off by default.

| Setting | Meaning |
| --- | --- |
| `REASONING_EFFORT_ENABLED` | Turns it on |
| `REASONING_EFFORT_LEVELS` | Comma-separated levels your model supports; there is no standard way to query them |
| `REASONING_EFFORT_DEFAULT` | The level sent with every call; must be one of the above |
| `REASONING_EFFORT_STYLE` | `openai` (default) sends `reasoning_effort`; `qwen` sets Qwen's `enable_thinking` instead |

Use `qwen` for Qwen on vLLM, whose own translation is
[unreliable for Qwen3.5](https://github.com/vllm-project/vllm/issues/35574). Qwen can only switch thinking on
or off: `none` means off and any other level on, so `REASONING_EFFORT_LEVELS=none,think` is enough. The code is
in [`core/reasoning_effort.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/core/reasoning_effort.py).
