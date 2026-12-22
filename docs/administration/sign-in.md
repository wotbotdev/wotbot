# Sign-in

WoTBot signs people in with OpenID Connect. Set:

- `WOTBOT_AUTH_MODE=oidc` (the default)
- `PUBLIC_UI_ORIGIN` and `PLATFORM_ADMIN_EMAILS`
- an `INTERNAL_API_KEY` used for nothing else
- at least one provider: see [OIDC providers and Dex](../deployment/oidc.md)

Missing or invalid provider settings stop the API at startup.
`WOTBOT_AUTH_MODE=development` turns sign-in off and gives everyone full access; use it only
locally.

## Providers

`WOTBOT_OIDC_PROVIDERS_FILE` lists named providers, and `WOTBOT_PLATFORM_OIDC_PROVIDER` selects
the one for platform administrators. `OIDC_ISSUER` and `OIDC_CLIENT_ID` define one more, with the
reserved ID `legacy`. Register these URLs with each provider:

| URL | Address |
| --- | --- |
| Callback | `<PUBLIC_UI_ORIGIN>/api/auth/callback/{provider_id}` |
| Callback for `legacy` | `<PUBLIC_UI_ORIGIN>/api/auth/callback` |
| After logout | `<PUBLIC_UI_ORIGIN>/login` |

## Signing in

| Page | For |
| --- | --- |
| `/login` | entering a tenant ID |
| `/t/{tenant_id}/login` | going directly to a tenant's provider |
| `/platform/login` | platform administrators |

- A verified email address binds an invitation at the first sign-in. After that only the same
  issuer and subject can use the account.
- Accounts are separate per tenant, even for the same person at the same provider.
- Only addresses in `PLATFORM_ADMIN_EMAILS` get a platform account. Removing one ends its access
  after a restart.
- A session lasts up to `SESSION_TTL_HOURS`. Logging out also uses the provider's logout if it has
  one.
- Changing a tenant's provider ends its sessions; changing a provider's settings ends the sessions
  made with it.

## Managing authentication

Every tenant needs a provider before anyone can sign in; there is no fallback. Assign it under
**Tenants → Manage → Authentication**, or with `oidc_provider` on `POST /api/tenants` and
`PATCH /api/tenants/{id}`. Only the default tenant starts with one, `legacy`, if `OIDC_ISSUER` and
`OIDC_CLIENT_ID` were set when the database was created.

Test providers under **Authentication providers**:

- **Test connection** checks discovery and signing keys and names configured scopes the provider
  does not offer (`missing_scopes`). Many providers refuse every sign-in with such a scope, so
  remove it. API: `POST /api/platform/auth-providers/{id}/test`.
- **Test sign-in** opens a real sign-in in a new tab and shows the email address, groups and claims
  that arrive, without creating a session (`?interactive=true`).

`GET /api/platform/auth-providers` lists providers and their assignments.

**After switching a provider**, check each person's identity and choose **Reset identity**: under
**Administrators** for tenant admins
(`POST /api/tenants/{id}/admins/{user_id}/reset-identity`), under **Settings → Users** for members
(`POST /api/users/{user_id}/reset-identity`). This ends their sessions, and the next verified
sign-in with that address binds the new identity. Panels and API keys stay; revoke keys separately
if they change hands.

## Who can join

By default only invited people can sign in. A rule for joining gives others a member account at
their first sign-in. Set it under **Tenants → Manage → Authentication** or as `join_rule` on the
tenant:

| `join_rule` | Admits |
| --- | --- |
| `{"group": "/region"}` | everyone in this group of the provider |
| `{"claim": "tenant_id", "value": "valley"}` | everyone with this value in an ID token claim; claims people can often edit, such as `name`, are refused |
| `null` | invited people only |

- They need a verified email address that no other account of the tenant has.
- The rule is checked at every sign-in. Whoever no longer meets it is refused and loses their
  sessions and groups from the login. Invited people do not have to meet it.
- Removing the rule keeps existing accounts. To keep someone out who still meets it, deactivate
  them: a removed person would get a new account.
- Nobody becomes an administrator this way.

Groups come from the claim named by the provider's `groups_claim` (`OIDC_GROUPS_CLAIM` for
`legacy`), by default `groups`. It must be in the ID token. Some providers leave it out when someone
is in too many groups; they then count as being in none.

[Delegated workspaces](../integrations/delegation.md) follow their own role mapping.

## When people leave

While someone works, WoTBot asks the provider every 10 minutes whether they still may, by redeeming
their refresh token:

| Answer | Effect |
| --- | --- |
| Accepted | The session goes on. Groups and the rule for joining are applied again if an ID token comes along. |
| Refused | This session ends. API keys go on, since the person may just have been idle for too long. |
| Rule no longer met | All their sessions end and their API keys pause. |
| None | Work goes on for up to an hour after the last answer, then requests are refused until the provider answers. |

A visible browser tab counts as work. Live streams end at the next event, at most a minute after the
session.

**This needs a refresh token.** Keycloak sends one by default; do not add `offline_access` there, as
those tokens outlive a logout. Dex and Microsoft Entra ID need `offline_access` in `scopes`. **Test
sign-in** shows whether one arrives. Without it, sessions are not checked and simply expire. The token
is stored encrypted with a key only the browser's cookie holds.

**API keys** of people who joined by the rule pause 30 days after the provider last confirmed them and
work again after their next sign-in. A paused key gets `403` (`401` over MCP); the UI warns a week
before. Keys of invited people never pause, so deactivate or remove those accounts when someone leaves.

## Customer domains

[Tenant routing](../deployment/customer-domains.md) binds a domain to a tenant or takes the tenant from
a trusted reverse proxy. The central login keeps working. Tenant responses include `login_url` when
routing is on; `null` means the central link applies.

## How a sign-in works

1. The UI server calls `POST /api/auth/login` with
   `{"context": "tenant", "tenant_id": "acme", "return_to": "/settings"}` or
   `{"context": "platform"}`. WoTBot stores a one-use state with PKCE verifier, nonce, destination and
   provider version for ten minutes. The browser holds a matching HttpOnly cookie.
2. The provider returns to the UI, which sends the code, state and provider ID to
   `POST /api/auth/callback`. WoTBot checks the provider before redeeming the code, then the token's
   signature, issuer, audience, expiry and nonce.
3. The session token (`wbs_…`) goes into an HttpOnly cookie and authenticates later requests in place of
   an API key.

Both routes require the UI server's credential.
