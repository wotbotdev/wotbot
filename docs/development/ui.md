# UI

`ui` is the Next.js administration UI for WoTBot. People talk to the agent from their own chat client over MCP or A2A; this UI manages what the agent works with, and keeps backend services behind server-side proxy routes.

## What This App Owns

- Thing registry views for listing, creating, uploading, inspecting, and credential management.
- Sources for external discovery, and saved panels with their live WoT bridge.
- Sign-in through the backend's OpenID Connect flow, and settings screens for
    users and API keys.
- Server-side proxying to `wotbot` for administration and embedded result views.

## Runtime Shape

```text
browser
  -> Next.js UI
  -> server-side proxy routes
  -> wotbot
```

The browser talks to the Next.js app. The Next.js app forwards internal requests to backend services using environment-configured service URLs, and either the signed-in user's session or, without sign-in, shared internal credentials.

## Sign-in

With [sign-in](../administration/sign-in.md) on, the UI acts for each person:

- **Session:** `/api/auth/callback` stores it in the HttpOnly cookie `__Host-wotbot-session`
  (`wotbot-session` without HTTPS), which panel subdomains cannot replace. It accepts only a sign-in this
  browser started.
- **Backend calls:** `fetchWotbot` and `wotFetch` forward the session as a bearer token, and send no
  credential without one. `INTERNAL_API_KEY` is used only for the sign-in handshake and panel hosts. If the
  UI cannot learn whether sign-in is on, it assumes it is.
- **Session checks:** `SessionProvider` asks `/api/me` on load, after a 401 and when the tab becomes visible.
  While the backend cannot answer, it keeps the session it knows.
- **Permissions:** the UI hides what scopes and each Thing's `access` do not allow. The backend enforces it.
- **Panel hosts** need a 60-second ticket bound to the panel ID. Panels embedded with a delegated token use an encrypted ticket, so
  the generated script cannot read the view token from its URL, and `/api/views/document` rechecks that token
  on every request.
- **Other origins:** `proxy.ts` refuses state-changing `/api` requests from them (`Sec-Fetch-Site`, or `Origin` on plain HTTP),
  including from panel hosts.
- **Embedding:** only `/embed/panels/<id>` (by sites in `EMBED_FRAME_ANCESTORS`) and `/v/<token>` may be
  framed; see [view links](../integrations/a2a-mcp.md#view-links-and-mcp-apps).
- **Frames** on app pages may load only panel hosts (`frame-src`). This also keeps a panel from navigating
  its own frame to another site with what it read.
- **Device calls of a panel** name it (`?panel=<id>`). The backend works out for each call what the panel may
  do for the signed-in person; the checks in the bridge are only a convenience.

Platform administrators land at `/platform`, where workspace requests stay disabled. Tenant users land on
their Things.

In development mode the UI uses `INIT_ADMIN_TOKEN` for the platform and `INTERNAL_API_KEY` for a workspace. The
chosen workspace is kept in a session-only HttpOnly cookie, which is cleared if the tenant is suspended or
deleted. A signed-in session ignores it.

With [customer domains](../deployment/customer-domains.md), the UI proxy restricts platform routes to the
central host and overwrites internal routing headers. Requests carry a signed binding to the origin and tenant.

### Browser test

Use a disposable local deployment with the demo Dex accounts: the test creates a tenant and resets its
administrator's identity. From `apps/ui`:

```bash
npm install --no-save --package-lock=false playwright
npx playwright install chromium
OIDC_TEST_DISPOSABLE=1 node scripts/test-oidc.mjs
```

Set `OIDC_TEST_UI`, `OIDC_TEST_DEX` and `OIDC_TEST_PROVIDER` for other origins and provider IDs.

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
from installed packages and the repository's [license texts](https://github.com/wotbotdev/wotbot/tree/main/licenses).
The UI links to it from System info. Run `node ../../scripts/check-licenses.mjs web`
after a build to verify the generated notices.

## Version Label

The sidebar version label comes from `NEXT_PUBLIC_APP_VERSION` at build time.
The [deployment helper](https://github.com/wotbotdev/wotbot/blob/main/build-images.sh) sets it from the root
`VERSION` file. To override the label during local development, run

```bash
APP_VERSION="$(git describe --tags --always --dirty)" docker compose up -d --build ui
```

## Environment

Most UI settings are backend URLs and shared internal credentials. See [`src/lib/backend-env.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/ui/src/lib/backend-env.ts), [`src/lib/app-version.ts`](https://github.com/wotbotdev/wotbot/blob/main/apps/ui/src/lib/app-version.ts), and the root [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example).

## Important Files

- [`src/app`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/app): Next.js routes and server-side route handlers.
- [`src/components/panels`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/components/panels): the panel list, frame, rename and delete controls, version history, restore action and WoT bridge. Ask the agent to edit a saved panel.
- [`src/components/things`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/components/things): Thing registry screens and credential dialogs.
- [`src/components/settings`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/components/settings): settings panels.
- [`src/lib`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/lib): backend clients, formatters, and tests.
- [`src/hooks`](https://github.com/wotbotdev/wotbot/tree/main/apps/ui/src/hooks): browser-side hooks for unsaved changes and the mobile layout.

## Contributor Notes

- Keep backend service calls in server-side helpers or route handlers.
- Keep Next.js route handlers thin; business logic belongs in shared libs or backend services.
- Prefer focused tests around parsing, formatting and the panel bridge.
