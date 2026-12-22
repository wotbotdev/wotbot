# Execution model

Why the [code executor](code-executor.md) starts a new process for every run since 0.4.0, what was measured, and what else was considered.

## Before 0.4.0

The executor kept one Python process per chat and virtual Thing open until it had been idle for 30 minutes. They all shared one container with 64 processes, 1 GB of memory and half a CPU.

1. **Open sessions used up the capacity, not running ones.** A virtual Thing that was read more often than the idle timeout kept its session forever, although handler code has to be self-contained.
2. **A session that did not fit failed.** It did not wait, and no idle session made room.
3. **The error was misleading.** WoTBot reported an unknown outcome that may have changed devices, although the code never started.
4. **Sessions could disturb each other.** One session could use all processes or all memory of the container, across tenants.
5. **The agent was not told that variables were gone.** It found out through a `NameError`.

## Measurements

### Old model

Taken on 2026-12-20 in a separate container with the limits from `deploy/compose.yaml`, on a host with 6 cores.

| Setup | Result |
| --- | --- |
| Sessions started one after another | 9 fit (54 processes), the 10th fails |
| 4 / 8 / 12 sessions started at once | 4 / 6 / 4 work |
| One maths thread per session, 8 at once | all work (38 processes at most), in 13 to 17 seconds |
| One maths thread per session, memory | about 88 MB per idle session, about 10 in 1 GB |
| Libraries preloaded, sessions forked | 139 MB once, about 21 MB per session, about 40 in 1 GB |
| Start of a session, fresh / preloaded | about 1.0 / 0.1 seconds |

OpenBLAS started one thread per host core in every session, and each counts as a process. The limit was therefore reached sooner on machines with more cores.

### New model

Taken on 2026-12-22 with the default limits, half a CPU and 1 GB.

| Measurement | Result |
| --- | --- |
| Start of the service, with all libraries | 1.4 seconds |
| A run that does nothing | about 0.02 seconds |
| Memory at rest | 114 to 133 MB, however many chats there are |
| 20 chats, and 20 virtual Things with a 5-second timer that are also read about once a second | 320 of 320 reads answered, median 0.6 seconds, at most 1.7; memory at most 155 MB |
| 60 / 150 reads at once | all answered, within 2.7 / 4.9 seconds |

## How others do it

| Approach | Example | After a break |
| --- | --- | --- |
| Own container or VM per session, closed after a while | OpenAI: 20 minutes idle. Azure: 5 to 60 minutes idle, configurable. AWS AgentCore: 15 minutes by default, up to 8 hours. | Variables are gone |
| Own sandbox, paused to disk | E2B. Claude's code execution tool: after about 5 idle minutes, for up to 30 days. | Files and variables are restored |
| New process for every run, optionally with a folder | LibreChat. Its folder is experimental and can be reset at any time. | Saved files are still there |

None of them keeps many live sessions in one small container. The first two approaches need a container or VM per session, which is a lot for an installation with Docker Compose on one machine. LibreChat is closest to the model chosen here.

## Decision

1. **A new process for every run**, forked from a process that has the libraries loaded. There is no idle timeout and no special case for virtual Things.
2. **A folder of saved data per chat.** Data a run leaves is saved automatically, so the agent only has to load it.
3. **A limit on runs at once, with a short wait.** If none becomes free, the answer says that nothing was run.
4. **Limits per run** for processes, memory and maths threads.

What it costs: variables no longer carry over by themselves. The agent has to write `df = load("df")` in a follow-up, and functions and imports have to be repeated.

### What several containers would need

- A staging directory and a range of Unix users for each container. Today every server starts at user 20000.
- Shared storage for saved data and artifacts if they run on more than one machine. On one machine the named volume is enough.
- Locks per conversation and free runs that work across containers.

## Not solved by this

Executed code shares the kernel with the container's host. LibreChat's code interpreter uses a VM for each sandbox in its hardened setup, and calls sandboxes that share the kernel unsuitable for untrusted code from people you do not trust. This matters if tenants do not trust each other, and needs a decision of its own.

## Alternatives considered

- **Keeping sessions and repairing the limits:** less change for the agent, but more rules to maintain, and it still does not scale to several containers.
- **More containers with sessions:** WoTBot would have to send each session to the same container every time. Four containers with 1 GB hold about as many sessions as one with 4 GB.
- **Running old code again to restore variables:** unsafe, because it would repeat device actions.
- **A VM per run with [microsandbox](https://github.com/superradcompany/microsandbox):** stronger isolation, but it needs KVM on the host. It could later replace how a run is started, without changing saved data or limits.

## Sources

Read on 2026-12-20:

- [OpenAI code interpreter](https://developers.openai.com/api/docs/guides/tools-code-interpreter)
- [Azure Container Apps session pools](https://learn.microsoft.com/en-us/azure/container-apps/session-pool)
- [AWS AgentCore code interpreter sessions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-session-characteristics.html)
- [E2B sandbox persistence](https://docs.e2b.dev/sandbox/persistence)
- [Claude code execution tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/code-execution-tool)
- [LibreChat code interpreter](https://www.librechat.ai/docs/features/code_interpreter) and [its service](https://github.com/ClickHouse/code-interpreter)
