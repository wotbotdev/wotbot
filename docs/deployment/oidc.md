# OIDC providers and Dex

WoTBot uses OpenID Connect for browser authentication. Operators supply providers and application credentials. Platform administrators assign a provider to each tenant. WoTBot invitations grant access to existing identities. The identity provider manages passwords, recovery and MFA.

Use the [local demo](../getting-started.md#sign-in) only in a disposable environment. Its passwords are public. The optional deployment below uses a separate configuration and PostgreSQL volume.

## Configure providers

Build the application images from this branch. Coming from WoTBot 0.3 or earlier, see [Upgrading to 0.4.0](upgrading-to-0.4.md). Use distinct internal and bootstrap credentials. Set these values in the deployment environment, replacing the example origins, directory and administrator.

```dotenv
WOTBOT_AUTH_MODE=oidc
PUBLIC_UI_ORIGIN=https://app.example.org
PLATFORM_ADMIN_EMAILS=operator@example.org
WOTBOT_PLATFORM_OIDC_PROVIDER=dex
OIDC_CONFIG_DIR=/srv/wotbot/oidc
```

1. Copy [the provider example](https://github.com/wotbotdev/wotbot/blob/main/deploy/oidc-providers.example.yaml) to `$OIDC_CONFIG_DIR/providers.yaml`. Keep only providers you use. For external SSO alone, set the platform provider to the ID of an external entry and omit the Dex overlay.
2. Enter each exact discovery issuer, including any trailing slash. Provider IDs use the same slug format as tenants. The ID `legacy` is reserved for the original environment configuration. Leave the old `OIDC_*` settings empty on new deployments. Supply client secrets through individual files under the mounted directory or use `client_secret_env` with an environment variable supplied only to the API. Never put credentials in the registry or shared Compose environment file.
3. Register `https://app.example.org/api/auth/callback/{provider_id}` and the post-logout URL `https://app.example.org/login` with each provider. Allow the authorization code flow with PKCE. Use HTTPS for public endpoints. Set `internal_issuer_url` only for an operator-controlled internal route. If discovery lists endpoints on other hosts, add their trusted HTTPS origins to `additional_origins`. For legacy providers use the comma-separated `OIDC_ADDITIONAL_ORIGINS` variable. Enable `trust_email` only for a provider whose directory controls all claimed email addresses. To use the provider's groups, have it add them to the ID token and name the claim in `groups_claim` (default `groups`). Keycloak needs a group membership mapper on the client for that; with full paths the groups look like `/town/admins`.
4. Keep these files outside the repository. Limit read permissions to the intended service users. Restart the API after changing a provider or rotating a client secret. The API reads the private registry once per process.

For external providers alone, run from the repository root with the usual production environment.

```sh
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.oidc.yaml up -d
```

## Optional persistent Dex

Use this for an operator-managed set of local accounts. Choose a suitable external provider if customers need self-service accounts or MFA.

Supply the following additional variables. The two password files contain different, randomly generated single-line values, for example generated separately with `openssl rand -hex 32`. The client secret file must be the same one referenced by the Dex profile in the registry. Keep the database password and account list outside the API directory.

```dotenv
DEX_ISSUER=https://login.example.org/dex
DEX_CLIENT_FILE=/srv/wotbot/oidc/dex-client
DEX_DATABASE_FILE=/srv/wotbot/dex/database-password
DEX_ACCOUNTS_FILE=/srv/wotbot/dex/accounts.yaml
```

Create the private accounts file as a YAML list. Generate a unique user ID per person and a bcrypt hash using a password prompt such as `htpasswd -nBC 12 operator`. Copy only the hash after the username. Replace both placeholders before starting Dex.

```yaml
- email: operator@example.org
  username: operator
  userID: "<stable unique ID>"
  hash: "<bcrypt hash>"
```

Use a dedicated account for each administrator. Keep user IDs stable when rotating passwords. Ensure Dex (container UID 1001), the API and PostgreSQL can read their respective mounted files. Compose uses file mounts for these secrets.

```sh
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.oidc.yaml -f deploy/compose.dex.yaml up -d
```

Terminate HTTPS at your reverse proxy. Route the issuer path unchanged to `127.0.0.1:5556` on the Docker host. Adjust `DEX_PORT` if needed. The API can reach Dex over the private Compose path `http://dex-persistent:5556/dex` while validating the external issuer. The operator must supply a reachable HTTPS UI origin separately. Monitor the Dex and database health checks and back up the separate `dex-data` volume.

To rotate accounts, update the private list and recreate `dex-persistent`. Recreate both the API and Dex when rotating the shared client secret. For the database, change the existing PostgreSQL role password as well as the mounted file. Replacing the initialization file alone leaves an existing role unchanged. Deactivate departing users in WoTBot immediately to end their application sessions and disable owned keys.

For multiple UI domains, register the additional origins with [tenant routing](customer-domains.md) and set `DEX_EXTRA_UI_ORIGINS` for persistent Dex.

## Verify and assign

Sign in at `/platform/login`. Open **Authentication providers** and run **Test connection** and **Test sign-in**. The second test uses a new tab and preserves your administration session. Assign providers under **Tenants → Manage → Authentication**, including for the initial default tenant. Invite an administrator and share the tenant link. Every invited Dex user also needs a corresponding entry in the private account list.

When switching a tenant, follow the [identity reset procedure](../administration/sign-in.md#managing-authentication). Keep the old provider available until the migration is verified.
