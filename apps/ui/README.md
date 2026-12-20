# UI

`ui` is the Next.js frontend for WoTBot. It owns the browser experience and keeps backend services behind server-side proxy routes.

## What This App Owns

- Chat and embedded chat experiences rendered with assistant-ui and streamed
  directly from LangGraph.
- Live mode controls for microphone, camera, agent dispatch, transcripts, and artifacts.
- Sidebar thread navigation, search, rename, and delete flows.
- Thing registry views for listing, creating, uploading, inspecting, and credential management.
- Automation job list, creation, detail, run history, conversation, and notification views.
- Sign-in through the backend's OpenID Connect flow, and settings screens for
  users and API keys.
- Server-side proxying to `wotbot`, `code-executor`, and other internal service APIs.

The UI does not persist the active conversation itself. The `chatId` route
parameter, LangGraph SDK `threadId`, and backend LangGraph checkpointer share
the same thread identity.

## Runtime Shape

```text
browser
  -> Next.js UI
  -> server-side proxy routes
  -> wotbot / code-executor
```

The browser talks to the Next.js app. The Next.js app forwards internal requests to backend services using environment-configured service URLs, and either the signed-in user's session or, without sign-in, shared internal credentials.

## Sign-in

When `wotbot` has sign-in configured (see the [wotbot README](../wotbot/README.md#sign-in)), the UI acts for each person instead of for everyone:

- `/api/auth/login` starts a sign-in at the provider and `/api/auth/callback` finishes it, keeping the session in the HttpOnly cookie `__Host-wotbot-session` (`wotbot-session` without HTTPS). Browsers accept the `__Host-` name only from the app's own host, so a panel subdomain cannot replace the session. The callback only accepts the sign-in this browser started (its `state` is in a short-lived cookie). `/api/auth/logout` ends the session. `/login` explains failed sign-ins and is where the provider's logout returns.
- The server-side helpers (`fetchWotbot`, `wotFetch`, `jobRunnerFetch`) forward the browser's session as its bearer token, so the backend applies the user's role, tenant and chat ownership. Without a session they send no credential. The UI uses `INTERNAL_API_KEY` for the sign-in handshake and isolated panel hosts. The UI is not on the code executor's network: generated files come through wotbot (`/api/artifacts/{id}`), and deleting a chat lets wotbot remove its code session. When the UI cannot learn whether sign-in is on, it behaves as if it were.
- `SessionProvider` asks `/api/me` on load, when a request comes back 401 and when the tab becomes visible again, and sends the browser to sign in. While the backend cannot answer, it keeps the session it knows. The sidebar and settings hide what the user's scopes do not allow; the backend enforces it either way.
- Members see only the Things shared with them. Each Thing says what the user may do with it (`access`), so the Thing pages offer **Share**, editing, removal, credentials and virtual-Thing bindings only to those who manage it, and running actions only to those who may use it. Members run virtual Things through the WoT runtime routes, which check the share.
- `proxy.ts` refuses state-changing `/api` requests that the browser marks as coming from another origin (`Sec-Fetch-Site`), including panel hosts, which share the app's site so `SameSite` cookies do not keep them out.
- Embedding the chat in another site does not work with sign-in on: browsers do not send the app's cookie to a cross-site frame.

Signed-in platform admins land at `/platform`. The platform uses the same sidebar and header as tenant workspaces. Only the platform navigation loads for platform accounts. Chat history, job notifications and other workspace requests stay disabled.

Use **New tenant** to open the creation page. **Manage** opens the tenant editor with **Settings**, **Administrators** and **Authentication** tabs. Switching tabs keeps unsaved settings on the page. The **Administrators** link on a tenant row opens that tab directly. The row’s **More actions** menu contains suspension, reactivation and deletion.

Tenant users land in their workspace. The backend returns the current context and optional tenant ID through `/api/me`.

In explicit `WOTBOT_AUTH_MODE=development` the UI starts at `/platform` using `INIT_ADMIN_TOKEN`. **Enter workspace** records an explicit choice in a session-only HttpOnly cookie. The UI server uses the distinct `INTERNAL_API_KEY` for workspace requests. **Return to platform** clears the choice. If the tenant is suspended or deleted, the next session check clears it as well. A signed-in session ignores development selections.

Use `/login` to enter a tenant ID, `/t/{tenant_id}/login` to go directly to the assigned provider, and `/platform/login` for the operator. Named providers return to `/api/auth/callback/{provider_id}`. Only the legacy provider uses the original callback.

With [tenant routing](../../deploy/tenant-routing.md), a customer host skips the tenant form and starts OIDC automatically. The UI proxy restricts platform routes to the central host and overwrites internal routing headers. Session requests carry a signed binding to the validated origin and tenant. The separate customer-domain browser check is documented in that guide.

For browser regression testing use a disposable loopback deployment with the demo Dex accounts and no existing data. The test creates a tenant and resets its administrator’s identity. From `apps/ui`, install Playwright locally if needed with `npm install --no-save --package-lock=false playwright` and `npx playwright install chromium`. Run `OIDC_TEST_DISPOSABLE=1 node scripts/test-oidc.mjs`. Set `OIDC_TEST_UI`, `OIDC_TEST_DEX` and `OIDC_TEST_PROVIDER` for nondefault fixture origins and provider IDs.

## Development

### With Docker Compose

```bash
docker compose up -d ui
docker compose exec ui npm run lint
docker compose exec ui npm run typecheck
docker compose exec ui npm run test
```

The dev override bind-mounts the app and preserves container-owned `node_modules` and `.next`.

### Directly

```bash
cd apps/ui
npm ci
npm run dev
```

Use `npm run build` for a production build and `npm run start` to serve it.

Both development and production builds generate `public/licenses.json`
from installed packages and the repository's [license texts](../../licenses/).
The UI links to it from System info. Run `node ../../scripts/check-licenses.mjs web`
after a build to verify the generated notices.

## Version Label

The sidebar version label comes from `NEXT_PUBLIC_APP_VERSION` at build time.
The [deployment helper](../../build-images.sh) sets it from the root
`VERSION` file. To override the label during local development, run

```bash
APP_VERSION="$(git describe --tags --always --dirty)" docker compose up -d --build ui
```

## Environment

Most UI settings are backend URLs and shared internal credentials. See [`src/lib/backend-env.ts`](./src/lib/backend-env.ts), [`src/lib/app-version.ts`](./src/lib/app-version.ts), and the root [`.env.example`](../../.env.example).

### Reasoning Effort

`REASONING_EFFORT_ENABLED`, `REASONING_EFFORT_LEVELS` (comma-separated), and `REASONING_EFFORT_DEFAULT` control the reasoning-effort selector in the full chat toolbar ([`src/components/wotbot/chat-route/reasoning-effort-select.tsx`](./src/components/wotbot/chat-route/reasoning-effort-select.tsx); parsing lives in [`src/lib/reasoning-effort.ts`](./src/lib/reasoning-effort.ts)). The selector is hidden entirely unless enabled and at least one level is configured; embedded chat has no selector and submits the default level instead (see [Embedded Chat](#embedded-chat)). The selected level is submitted as ordinary LangGraph state on every subsequent run and persists in `localStorage` across reloads.

The chat page reads these values on the server from the container's runtime environment and passes a serialized configuration to the client. The UI and backend share variables from the root `.env`. Changing the selector configuration requires no UI rebuild. The backend still independently validates every requested level against its allow-list.

### Embedded Chat

The embedded chat is available at `/embed/chat`. It creates an ephemeral chat session and cleans up best-effort when the page unloads.

The route supports initial prompt parameters:

```text
/embed/chat?prompt=Show%20the%20warehouse%20throughput
/embed/chat?prompt=Show%20the%20warehouse%20throughput&autosubmit=1
```

Add `jobEvents=0` to suppress the global job notification event stream
(`/api/jobs/events`) for embedded chat pages:

```text
/embed/chat?jobEvents=0
```

The disabled values are `0`, `false`, `no`, and `off`.

When reasoning effort is enabled, embedded chat submits `REASONING_EFFORT_DEFAULT`
with every run. Add `effort=<level>` to choose another configured level; values
not in `REASONING_EFFORT_LEVELS` fall back to the default:

```text
/embed/chat?effort=high
```

The route also accepts runtime prefill messages from its parent frame:

```ts
iframe.contentWindow?.postMessage(
  {
    type: 'deck:prefill',
    prompt: 'Show the warehouse throughput',
    submit: true,
  },
  'https://ui.example',
);
```

Configure trusted parent origins with the runtime environment variable:

```bash
EMBED_CHAT_ALLOWED_ORIGINS=https://deck.example,http://localhost:8080
```

Only exact `http` and `https` origins are accepted. Wildcards, opaque `null` origins, invalid URLs, and non-HTTP protocols are ignored. The embed page is rendered dynamically, so this value is read at UI server runtime rather than at image build time.

## Important Files

- [`src/app`](./src/app): Next.js routes and server-side route handlers.
- [`src/components/wotbot`](./src/components/wotbot): chat, live mode, tool-call cards, and artifact rendering.
- [`src/components/jobs`](./src/components/jobs): automation job list, form, detail, run, and conversation UI.
- [`src/components/things`](./src/components/things): Thing registry screens and credential dialogs.
- [`src/components/settings`](./src/components/settings): settings panels.
- [`src/lib`](./src/lib): backend clients, stream helpers, deletion flow, formatters, and tests.
- [`src/hooks`](./src/hooks): browser-side hooks for job events and live media.

## Contributor Notes

- Keep backend service calls in server-side helpers or route handlers.
- Keep `chatId`, LangGraph SDK `threadId`, backend `thread_id`, and
  code-executor session ids aligned.
- Keep Next.js route handlers thin; business logic belongs in shared libs or backend services.
- Preserve thread-delete cleanup across chat metadata, LangGraph state, and code-executor sessions.
- Prefer focused component tests around parsing, formatting, streaming, and cleanup behavior.
