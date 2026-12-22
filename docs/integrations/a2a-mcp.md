# A2A and MCP

External agents can use WoTBot to find, operate, onboard, and analyze Things.
MCP is on by default; A2A has to be turned on. Set the following in `.env`, then
recreate the API service with `docker compose up -d --no-deps wotbot`:

```dotenv
MCP_ENABLED=true
A2A_ENABLED=true
REGISTRY_PUBLIC_URL=http://localhost:8123
PUBLIC_UI_ORIGIN=http://localhost:3000
```

Use backend and UI URLs reachable by your client. In the tenant workspace, create a key under **Settings → API keys** with
`agent:invoke` and send it as `Authorization: Bearer <api-key>`. The agent then
acts with the key's scopes: add `things:read` and `search:read` to let it read
and search the Things shared with it (or its owner), `things:operate` to operate
those shared for use, `things:write` to see every Thing and change the catalog, and
`sources:manage` for discovery sources (see
[what the agent may do](../administration/users.md#what-the-agent-may-do-for-someone)
and [sharing Things](../administration/sharing.md#sharing-things)).

| Connection | URL on the backend | Use it for |
| --- | --- | --- |
| A2A 1.0 HTTP+JSON | `/.well-known/agent-card.json` | Discover WoTBot and connect with an A2A client |
| MCP Streamable HTTP | `/mcp/assistant` | Ask WoTBot to handle a request with `ask_wotbot` |

A2A requests use the `A2A-Version: 1.0` header. The Agent Card lists three
skills, `things`, `analysis` and `virtual_things`; WoTBot routes each message
itself, whatever skill a client has in mind. MCP clients discover tools and
their arguments through `tools/list`: `ask_wotbot` hands a request to the
assistant, which picks the capabilities it needs; the task and artifact tools
follow the work it started. With `things:read` and panels enabled, use
`panel_search` to find a saved panel and `panel_get` to open it. To change it,
include the returned `panelId` in an `ask_wotbot` message or an A2A request.
The agent saves a new version on the same panel. Existing view links keep
showing the version they were made for.

Keep the same `messageId` (A2A) or `requestId` (MCP) when retrying identical work
so actions are not repeated. Reuse the returned `contextId` to continue a
conversation, also one started over A2A. Each API key owns its tasks and
conversations. A disconnect
leaves work running; use task cancellation to stop it.

Files include temporary download links; retrieve the task or artifact again to
refresh an expired link. Generated panels are saved in Panels and returned with
a `panelUrl` that opens the normal WoTBot UI under its existing access controls.
Panels, charts and pictures can also include a [view link](#view-links-and-mcp-apps).
Treat it as a credential. Anyone with the link can open the result without
signing in and may be able to operate the panel's Things.

Run one API execution process per database. Additional origin and retention
settings are listed in [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example).

## Finding and editing saved panels

When the tenant enables panels, MCP keys with `agent:invoke` and `things:read`
can use two read-only tools.

- `panel_search` accepts an optional case-insensitive title substring (`query`),
    exact `thingId`, `limit` (1–50, default 20) and `cursor`. It returns `panels`
    ordered by most recent update and a `nextCursor` for the same key and filters.
- `panel_get` takes a `panelId`. It returns the current title, IDs, timestamps
    and the links `panelUrl` and `embedUrl`. Neither tool returns source code or
    attachment contents.

Both also find panels [shared](../administration/sharing.md#sharing-panels) with
the caller. The creator (same key or account) and administrators with `things:write` can
find and revise the panel. Send the ID and the desired change to `ask_wotbot`
or A2A. The agent reads the saved definition with `get_web_interface` and
submits the complete HTML with `panel_id` and `base_version_id` to
`create_web_interface`. Omitted title, capabilities and attachments are preserved.
Validation failures and stale revisions leave the current panel unchanged.
A successful change saves the version and its artifact reference together in
PostgreSQL. A panel's links always open the current version. Use the administration UI to restore an earlier version.

## View links and MCP Apps

Plotly charts and pictures in a result carry a `viewUrl`
(`<PUBLIC_UI_ORIGIN>/v/<token>`). It shows the result on a page of its own,
without signing in, so it also works inside other sites and chat clients.
Whoever has the link can see the result, but reaches no devices. The link works
for 7 days after the result was made, while the API key it was made for is active
and the artifact is retained. Changing `VIEW_SIGNING_KEY` (by default derived from
`INTERNAL_API_KEY`) revokes every link. Charts are drawn on a host of their own,
like panels. The panel validator's browser also draws a PNG of each chart for
clients that cannot show interactive results.

Panels have no such link, because they can operate devices. People open them with
their own sign-in:

- `panelUrl` opens the panel in WoTBot.
- `embedUrl` (`<PUBLIC_UI_ORIGIN>/embed/panels/<id>?tenant=<tenant>`) shows only
    the panel, for a frame in your own application. Set `EMBED_FRAME_ANCESTORS` on
    the UI to the application's origin. Someone who is signed in with the same
    sign-in provider is signed in to WoTBot without being asked; otherwise the
    frame shows a sign-in button. The application must share WoTBot's main domain
    (`chat.example.com` and `wotbot.example.com`), because browsers send no
    sign-in cookies to frames inside other sites.
- `<PUBLIC_UI_ORIGIN>/embed/share?tenant=<tenant>&panel=<id>` (or `&thing=<id>`)
    shows the sharing dialog in a frame, under the same conditions. Offer it to
    people who may share: they have `access: "manage"` for the Thing, and
    `manages: true` in the panel list of a [delegated token](delegation.md).
    When the dialog closes, the frame posts
    `{ type: "wotbot:sharing-closed", saved: true | false }` to your page. Check
    that the message comes from your frame.

`/mcp/assistant` implements [MCP Apps](https://modelcontextprotocol.io/extensions/apps):
`ask_wotbot`, `task_get`, `task_resume`, `artifact_get` and `panel_get` point at one fixed
`ui://wotbot/view` page. Hosts that support MCP Apps show it with the tool
result. It frames charts and pictures by their view links, and shows a button that
opens a panel in WoTBot. Its only permission is framing `PUBLIC_UI_ORIGIN`; the
views load their libraries and map tiles under WoTBot's own policy. Other hosts get the text and pictures as before.
View pages may be framed by any site; restrict that with
`VIEW_FRAME_ANCESTORS` on the UI (a CSP `frame-ancestors` source list).

## n8n

Use the **MCP Client** node for fixed steps, or attach the **MCP Client Tool** to
an AI Agent. Choose HTTP Streamable, the URL of `/mcp/assistant` and Bearer Auth
with the API key. When n8n reaches WoTBot under another host name than
`REGISTRY_PUBLIC_URL`, such as `wotbot:8123` in a Compose network, add that name to
`MCP_ALLOWED_HOSTS`.

- Set `requestId` to something new for each run, for example `{{ $execution.id }}`.
- Loop over `task_get` with `waitSeconds` until `status` is no longer `submitted`
    or `working`. The node stops after 60 seconds unless you raise its timeout.
- Charts and pictures arrive as binary data. Fetch other files with an HTTP
    Request node from the artifact's `downloadUrl`, which starts with
    `REGISTRY_PUBLIC_URL`; n8n must be able to reach that address.

## Scheduling and automation

WoTBot has no general job scheduler. There are two ways to do something regularly:

- **A new live value**, such as an hourly average that panels and the agent can
    read: ask for a virtual Thing. An event of a virtual Thing can run on an
    interval, keep samples in the Thing's state and publish the result as an event
    and a property.
- **Work with the data**, such as reports, messages or long-term storage: use a
    scheduler or workflow tool (n8n, cron, a CI job). For plain values, let it call
    the [Thing API](thing-api.md). To have the assistant analyze something, call
    WoTBot over MCP or A2A with an API key.

WoTBot does not record sensor values. An average over the last hour needs a source
with its own history, or one of the two ways above to collect samples during that hour.
The state of a virtual Thing is meant for a small number of values, not as a history.
Stacks that ran jobs before follow the [upgrade steps](../deployment/upgrading-to-0.4.md).
