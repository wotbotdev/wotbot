# Getting started

Running WoTBot 0.3 or earlier? 0.4.0 needs a fresh install: see [Upgrading to 0.4.0](deployment/upgrading-to-0.4.md).

1. Copy [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example) to `.env`.
2. Set the five values listed under [Required settings](#required-settings).
3. From the repository root, start the development stack with Docker Compose and Buildx:
   `docker compose up -d --build`
4. Open `http://localhost:3000`.

## Required settings

Everything else in `.env.example` has a working Compose default and can stay as
shipped for local development.

| Variable | Why |
| --- | --- |
| `OPENAI_API_KEY` | No default. The agent cannot answer without it. |
| `WOT_RUNTIME_REGISTRY_TOKEN` | Startup **fails** if empty. Shared secret between `wotbot` and `wot-runtime`. |
| `WOT_RUNTIME_API_TOKEN` | Startup **fails** if empty. Authenticates calls into `wot-runtime`. |
| `INTERNAL_API_KEY` | Separate credential for the UI server, including sign-in, development workspace entry and isolated panel rendering. |
| `INIT_ADMIN_TOKEN` | Bootstrap key for platform administration. Use a different value from `INTERNAL_API_KEY`. |

`OPENAI_MODEL` defaults to `gpt-4o`; set it if you use a different model or an
OpenAI-compatible endpoint. The four shared secrets authenticate the services of
this stack to each other. Whoever knows them can read every stored device
credential, so give each a random value of its own, for example from
`openssl rand -hex 32`. With sign-in on, WoTBot does not start with the values
from `.env.example`.

## Sign-in

The local example sets `WOTBOT_AUTH_MODE=development`. In this mode everyone who can open the UI starts on **Platform administration** at `/platform`. Select **Enter workspace** on an active tenant, including `default`, to use its data. **Return to platform** clears the selection. Use this mode only in a trusted development environment.

Use [OpenID Connect](administration/sign-in.md) outside local development. This is the default when `WOTBOT_AUTH_MODE` is unset. Each tenant has an assigned provider. Open `/login` to enter a tenant ID, or use `/t/{tenant_id}/login` directly. At `/platform/login`, platform administrators manage tenant settings and tenant administrators. They have no workspace membership. Tenant users open their own workspace automatically. A tenant administrator manages members and integration keys under **Settings**.

For local development, the `login` profile starts [Dex](https://dexidp.io) with
test users `admin@example.org`, `ada@example.org` and `mia@example.org`, all
with the password `password` ([`deploy/dex/config.yaml`](https://github.com/wotbotdev/wotbot/blob/main/deploy/dex/config.yaml)).
Add to `.env`:

```dotenv
WOTBOT_AUTH_MODE=oidc
OIDC_ISSUER=http://localhost:5556/dex
OIDC_INTERNAL_ISSUER_URL=http://dex:5556/dex
OIDC_CLIENT_ID=wotbot-ui
OIDC_CLIENT_SECRET=wotbot-dev-secret
PLATFORM_ADMIN_EMAILS=admin@example.org
```

```bash
docker compose --profile login up -d
```

Open [`/platform/login`](http://localhost:3000/platform/login) and log in as `admin@example.org`. In **Tenants → Manage → Authentication**, assign `legacy` to the default tenant if needed. Open **Administrators** and invite
`ada@example.org` to an existing tenant. In a separate browser session, open `/t/default/login` as Ada and invite
`mia@example.org` through **Settings → Users**. The Dex accounts and client
secret are public. Keep this setup on your machine.

For customer domains, automatic sign-in and trusted reverse-proxy tenant selection, see [Customer domains](deployment/customer-domains.md).

For customer SSO or an optional Dex installation with dedicated PostgreSQL storage, see [OIDC providers and Dex](deployment/oidc.md).
