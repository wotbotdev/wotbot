"""Guidance text for the MCP assistant profile."""

# Orchestrators decide from this text whether to call WoTBot at all. They cannot
# see which Things exist, so say that WoTBot knows them.
WHEN_TO_ASK = (
    "Ask it whenever data from devices, sensors, meters, public APIs or datasets could "
    "answer the question, such as current values, history, forecasts or analyses. It "
    "knows which Things are registered for this key: ask before concluding that no such "
    "data exists."
)
ASSISTANT_RESULT = (
    "Returns a task snapshot with messages, statusMessage and artifacts. "
    "Use task_get while status is submitted or working; use task_resume when input is required."
)
SERVER_INSTRUCTIONS = (
    "ask_wotbot and task tools return task snapshots in structuredContent and as JSON text. "
    "Assistant replies are in messages/statusMessage; "
    "generated outputs are in artifacts. Image artifacts under 1 MB, and a picture of each "
    "chart, are also returned inline as image content; render those blocks directly and "
    "never link an artifact by "
    "filename, because artifact files are reachable only through their resource link or "
    "artifact_get. A successful MCP call does not mean execution "
    "has finished: inspect status. For submitted or working, use task_get. For input_required "
    "or auth_required, answer every pending request using task_resume and its responseSchema. "
    "Provision credentials through the WoTBot credential API, never in tool arguments or replies. "
    "A timeout or disconnect leaves work running; task_cancel stops it without undoing completed "
    "actions. Failed tasks may also have performed actions; inspect their outcomes before new work. "
    "Use a new requestId for each invocation or resume, retaining it and the original inputs "
    "for identical retries. Omit contextId for a new conversation; reuse the returned contextId "
    "for later calls that need the same Python session or discovery candidates. A context accepts "
    "one running or paused task at a time. Each API key owns its tasks and contexts. A2A and "
    "MCP share conversations. Artifact downloads "
    "expire: use artifact_get for a fresh link while the file is retained. Generated panels "
    "are saved automatically; their panelUrl opens the WoTBot UI under its existing access controls. "
    "Use panel_search to find a saved panel and panel_get to open it. For edits, include "
    "the panelId and requested change in ask_wotbot. "
    "Give the user the panelUrl to open a panel; they sign in to WoTBot there. Panels can be "
    "shared with others from that page, not through these tools. An embedUrl is for host "
    "applications, not for the user. "
    "Charts and pictures can also have a viewUrl: a link that shows them interactively without "
    "signing in, for at most 7 days. Give it to the user when they cannot see the result "
    "otherwise; whoever has it can see the result."
)
