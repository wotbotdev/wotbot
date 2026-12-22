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

When `wotbot` has sign-in configured (see the [wotbot README](../wotbot/README.md#sign-in)), the UI acts for each person instead of for everyone:

- `/api/auth/login` starts a sign-in at the provider and `/api/auth/callback` finishes it, keeping the session in the HttpOnly cookie `__Host-wotbot-session` (`wotbot-session` without HTTPS). Browsers accept the `__Host-` name only from the app's own host, so a panel subdomain cannot replace the session. The callback only accepts the sign-in this browser started (its `state` is in a short-lived cookie). `/api/auth/logout` ends the session. `/login` explains failed sign-ins and is where the provider's logout returns.
- The server-side helpers (`fetchWotbot`, `wotFetch`) forward the browser's session as its bearer token, so the backend applies the user's role and tenant. Without a session they send no credential. The UI uses `INTERNAL_API_KEY` for the sign-in handshake and isolated panel hosts. The UI loads charts and images through token-authenticated view routes. MCP and A2A clients download files directly from WoTBot using the links in their results. When the UI cannot learn whether sign-in is on, it behaves as if it were.
- `SessionProvider` asks `/api/me` on load, when a request comes back 401 and when the tab becomes visible again, and sends the browser to sign in. While the backend cannot answer, it keeps the session it knows. The sidebar and settings hide what the user's scopes do not allow; the backend enforces it either way.
- Members see only the Things shared with them. Each Thing says what the user may do with it (`access`), so the Thing pages offer **Share**, editing, removal, credentials and virtual-Thing bindings only to those who manage it, and running actions only to those who may use it. Members run virtual Things through the WoT runtime routes, which check the share.
- Panel hosts require a 60-second document ticket bound to the panel ID. The panel list and drawer request one after the browser passes the backend access check. Shared panels use an encrypted ticket so the generated script cannot read the view bearer from its URL. The UI rechecks that bearer with `/api/views/document` on each document request.
- `proxy.ts` refuses state-changing `/api` requests that the browser marks as coming from another origin (`Sec-Fetch-Site`), including panel hosts, which share the app's site so `SameSite` cookies do not keep them out.
- Embedding the UI in another site does not work with sign-in on: browsers do not send the app's cookie to a cross-site frame.

Signed-in platform admins land at `/platform`. The platform uses the same sidebar and header as tenant workspaces. Only the platform navigation loads for platform accounts; workspace requests stay disabled.

Use **New tenant** to open the creation page. **Manage** opens the tenant editor with **Settings**, **Administrators** and **Authentication** tabs. Switching tabs keeps unsaved settings on the page. The **Administrators** link on a tenant row opens that tab directly. The row’s **More actions** menu contains suspension, reactivation and deletion.

Tenant users land on the Things of their workspace. The backend returns the current context and optional tenant ID through `/api/me`.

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

## Important Files

- [`src/app`](./src/app): Next.js routes and server-side route handlers.
- [`src/components/panels`](./src/components/panels): the panel list, frame, rename and delete controls, version history, restore action and WoT bridge. Ask the agent to edit a saved panel.
- [`src/components/things`](./src/components/things): Thing registry screens and credential dialogs.
- [`src/components/settings`](./src/components/settings): settings panels.
- [`src/lib`](./src/lib): backend clients, formatters, and tests.
- [`src/hooks`](./src/hooks): browser-side hooks for unsaved changes and the mobile layout.

## Contributor Notes

- Keep backend service calls in server-side helpers or route handlers.
- Keep Next.js route handlers thin; business logic belongs in shared libs or backend services.
- Prefer focused tests around parsing, formatting and the panel bridge.
