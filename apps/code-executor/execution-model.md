# Execution model: limits today and a proposed redesign

Status: proposal from 2026-12-20. Nothing here is built or decided. The [README](README.md) describes how the executor works today.

## Summary

The executor keeps one Python process per chat and virtual Thing open until it has been idle for 30 minutes. They all share one container with 64 processes, 1 GB of memory and half a CPU. It is full after about 9 open sessions on a 6-core machine, even if none of them is running code.

The proposal is to start a new process for every run and to give each chat a folder for the data it wants to keep. Then only running code needs capacity, saved data survives breaks and restarts, and any container can take any run.

## What happens today

A session ends when:

| Event | Session |
| --- | --- |
| No run for `IDLE_TIMEOUT_SECONDS` (30 minutes) | closed, checked every minute |
| The chat or its tenant is deleted | closed |
| A run crashes or stops responding | closed |
| The executor restarts, or the kernel kills the process | gone |
| Code fails or reaches the 5-minute limit | stays, with its variables from before the run |
| An answer is finished, or the browser is closed | stays until the idle timeout |

When a session ends, its variables are lost. The conversation, the code in it and up to 2,000 characters of each run's output remain, and so do exported files and charts for 7 days. Code cannot read exported files back.

Problems:

1. **Open sessions use up the capacity, not running ones.** A virtual Thing that is read more often than the idle timeout keeps its session forever, although handler code has to be self-contained.
2. **A session that does not fit fails.** It does not wait, and no idle session makes room. `MAX_SESSIONS=50` is never reached.
3. **The error is misleading.** The executor answers with a 503, which WoTBot reports as an unknown outcome that may have changed devices, although the code never started.
4. **Sessions can disturb each other.** One session can use all processes or all memory of the container, across tenants. When memory runs out, the kernel kills a session without anyone being told.
5. **The agent is not told that variables are gone.** It finds out through a `NameError`. Live readings that were never exported cannot be loaded again.
6. **It does not scale to several containers.** Sessions live in the memory of one container, and a starting container deletes everything in the shared `.staging` directory.

## Measurements

Taken on 2026-12-20 in a separate container with the limits from `deploy/compose.yaml`, on a host with 6 cores.

| Setup | Result |
| --- | --- |
| Today, sessions started one after another | 9 fit (54 processes), the 10th fails |
| Today, 4 / 8 / 12 sessions started at once | 4 / 6 / 4 work |
| One maths thread per session, 8 at once | all work (38 processes at most), in 13 to 17 seconds |
| One maths thread per session, memory | about 88 MB per idle session, about 10 in 1 GB |
| Libraries preloaded, sessions forked (prototype) | 139 MB once, about 21 MB per session, about 40 in 1 GB |
| Start of a session, today / preloaded | about 1.0 / 0.1 seconds |

Findings:

- OpenBLAS starts one thread per host core in every session, and each counts as a process. The limit is therefore reached sooner on machines with more cores.
- `OPENBLAS_NUM_THREADS=1` only works if `ExecutionEnvironment._prepare_process_environment` sets it, because that function removes all variables that are not on its allowlist.
- `RLIMIT_NPROC` works per session, because each has its own Unix user. With 32 per session and 256 for the container, a session that forked endlessly no longer affected its neighbour.
- `RLIMIT_DATA` turns too much memory into a `MemoryError`, and the session survives. A forked session already starts at 268 MB by this measure, so the limit has to be that base plus a budget. The value is not determined yet.
- In the prototype, running out of memory killed the process with the preloaded libraries, and with it the ability to start sessions. The number of runs at once has to be limited.

## How others do it

| Approach | Example | After a break |
| --- | --- | --- |
| Own container or VM per session, closed after a while | OpenAI: 20 minutes idle. Azure: 5 to 60 minutes idle, configurable. AWS AgentCore: 15 minutes by default, up to 8 hours. | Variables are gone |
| Own sandbox, paused to disk | E2B. Claude's code execution tool: after about 5 idle minutes, for up to 30 days. | Files and variables are restored |
| New process for every run, optionally with a folder | LibreChat. Its folder is experimental and can be reset at any time. | Saved files are still there |

None of them keeps many live sessions in one small container. The first two approaches need a container or VM per session, which is a lot for an installation with Docker Compose on one machine. LibreChat is closest to our setup.

## Proposal

1. **A new process for every run.** It ends with the run, so there is no idle timeout, no closing of old sessions and no special case for virtual Things. The fork that rolls back failed runs is no longer needed.
2. **A folder per chat.** The agent saves data it needs again and loads it in a later run. Virtual Thing handlers get none, because their code is self-contained.
3. **A limit on runs at once, with a short wait.** If nothing frees up, the answer says that the executor is busy and that nothing was run.
4. **Limits per run** for processes, memory and maths threads. Memory, CPU and the number of runs become settings in Compose.
5. **Preloaded libraries.** A separate process without secrets loads them once and forks for each run. Without it every run takes a second longer, which matters most for virtual Things that are read often.

### What the folders need

- Each run has its own Unix user, so the server hands the folder over before a run and takes it back afterwards, with the same checks against links as for published artifacts.
- A failed run must not leave half-written files in it.
- A size limit, an expiry, and deletion together with the chat or the tenant.
- Runs of the same chat must not overlap.
- They belong on a volume. `/tmp` is a 100 MB tmpfs that counts as memory.

### What several containers need

- A staging directory and a range of Unix users for each container. Today every server starts at user 20000.
- Shared storage for folders and artifacts if they run on more than one machine. On one machine the named volume is enough.
- The lock for runs of the same chat has to work across containers.

### Main risk

Variables no longer carry over, so the agent has to save data on purpose. Before deciding, build a prototype and run the demo prompts against it: follow-up questions about loaded data, long analyses in several steps, and a chat that is continued after a break.

## Small fixes that do not depend on it

- One maths thread per session.
- A process limit per session, with a higher limit for the container.
- An answer that says nothing was run when a session cannot start.

## Not solved by this

Executed code shares the kernel with the container's host. LibreChat's code interpreter uses a VM for each sandbox in its hardened setup, and calls sandboxes that share the kernel unsuitable for untrusted code from people you do not trust. This matters if tenants do not trust each other, and needs a decision of its own.

## Alternatives considered

- **Keep sessions and repair the limits:** close virtual Thing sessions after each run, close the longest-idle session when full, shorten the timeout to 10 minutes, and tell the agent when variables are gone. Less change for the agent, but more rules to maintain, and it still does not scale to several containers.
- **More containers with today's sessions:** WoTBot would have to send each session to the same container every time. Four containers with 1 GB hold about as many sessions as one with 4 GB.
- **Running old code again to restore variables:** unsafe, because it would repeat device actions.

## Sources

Read on 2026-12-20:

- [OpenAI code interpreter](https://developers.openai.com/api/docs/guides/tools-code-interpreter)
- [Azure Container Apps session pools](https://learn.microsoft.com/en-us/azure/container-apps/session-pool)
- [AWS AgentCore code interpreter sessions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-session-characteristics.html)
- [E2B sandbox persistence](https://docs.e2b.dev/sandbox/persistence)
- [Claude code execution tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool)
- [LibreChat code interpreter](https://www.librechat.ai/docs/features/code_interpreter) and [its service](https://github.com/ClickHouse/code-interpreter)
