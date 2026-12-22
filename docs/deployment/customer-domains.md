# Customer domains and automatic sign-in

Use this optional OIDC setup to keep each customer's UI, login callback and logout on their own domain. The identity provider still hosts the sign-in form. The central `PUBLIC_UI_ORIGIN` retains tenant selection, `/t/{tenant_id}/login` and `/platform/login`. An account invited to a tenant can still sign in through the central site.

## Configure the deployment

1. Set up [OIDC and the platform administrator](oidc.md). Create the tenants, assign a provider and invite their administrators. Keep the central URL, for example `https://copilot.example.org`, out of the routing file.
2. Copy [the example](https://github.com/wotbotdev/wotbot/blob/main/deploy/tenant-routing.example.yaml) to a private, readable file on the deployment host. Use exact DNS names with an optional port. Each host uses the scheme of `PUBLIC_UI_ORIGIN`. Use HTTPS outside local development. Do not include schemes, paths or wildcards in the YAML.
3. Point DNS for the central and customer domains to the reverse proxy. Configure TLS certificates covering each domain. For panels, keep a separate wildcard host with its own certificate using `PANEL_HOST_TEMPLATE`, or configure wildcard DNS and TLS for `*.panels.<host>` for each UI host.
4. Register the exact callback of each assigned provider for every applicable customer domain, including proxy domains. Use `https://acme.copilot.example.org/api/auth/callback/dex` for the named provider `dex`, or `/api/auth/callback` for `legacy`. Where the provider supports logout, register `https://acme.copilot.example.org/login?signedOut=1`. Retain the central callbacks and central `/login` logout destination for platform access, provider tests and direct links.
5. Set the routing file path in the deployment environment. For the persistent Dex overlay, also list the customer origins served by Dex as a JSON array, without trailing slashes.

```dotenv
WOTBOT_TENANT_ROUTING_FILE=/srv/wotbot/tenant-routing.yaml
DEX_EXTRA_UI_ORIGINS='["https://acme.copilot.example.org","https://assistent.kunde.de","https://embedded.example.org"]'
```

Add the routing overlay last. Omit the Dex overlay when using external identity providers only.

```sh
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.oidc.yaml \
  -f deploy/compose.dex.yaml -f deploy/compose.routing.yaml up -d
```

The overlay enables OIDC and binds the UI to loopback port 3000. Use a Compose version supporting `!override`. Only the API reads the file. The UI uses the same environment setting to enable routing and loads the validated mapping from the API with its internal credential. For non-Compose deployments supply the setting on both services. Restart the API and UI together after editing the file. Recreate Dex after changing its client configuration.

## Reverse proxy

On fixed hosts, remove incoming `X-WoTBot-Tenant` headers. A supplied value must agree with the mapping. The first fixed host for each tenant is the preferred login URL shown in platform settings.

For a host in `proxy_domains`, overwrite the header on **every request** including the callback, logout and API calls. Only the trusted proxy should be able to reach the UI listener. Use an operator-defined value or an authenticated upstream mapping. Never forward a client-selected value. Keep the tenant stable for the whole browser session. A change requires a new sign-in. One browser profile can hold independent sessions on separate hosts.

For nginx, the following snippets belong inside the corresponding TLS server blocks. Configure the certificate, server name and HTTPS listener separately. Preserve the public host and port.

```nginx
# Central or fixed customer domain
location / {
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-WoTBot-Tenant "";
    proxy_pass http://127.0.0.1:3000;
}

# Separate server block for embedded.example.org
location / {
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-WoTBot-Tenant acme;
    proxy_pass http://127.0.0.1:3000;
}
```

For Traefik, use the following dynamic configuration with TLS certificates and a `websecure` entry point. This example runs Traefik on the host. A containerized proxy can instead reach the UI on a private Docker network at `http://ui:3000`.

```yaml
http:
  routers:
    fixed:
      rule: "Host(`copilot.example.org`) || Host(`acme.copilot.example.org`) || Host(`assistent.kunde.de`)"
      entryPoints: [websecure]
      tls: {}
      middlewares: [clear-tenant]
      service: ui
    embedded:
      rule: "Host(`embedded.example.org`)"
      entryPoints: [websecure]
      tls: {}
      middlewares: [select-acme]
      service: ui
  middlewares:
    clear-tenant:
      headers:
        customRequestHeaders:
          X-WoTBot-Tenant: ""
    select-acme:
      headers:
        customRequestHeaders:
          X-WoTBot-Tenant: acme
  services:
    ui:
      loadBalancer:
        passHostHeader: true
        servers:
          - url: http://127.0.0.1:3000
```

## Verify

Open a customer domain at `/settings`. Sign-in returns to that page. Logout and failed sign-in show a retry button. Platform routes return 404 on customer domains. Unknown application hosts return 404, missing or conflicting tenant headers return 403, and a failed routing configuration lookup returns 503. Check the proxy host and header settings and the API startup logs if these responses are unexpected. A missing, suspended or unconfigured tenant cannot start sign-in.

The UI signs the origin, tenant and session token for backend requests. Only use the header on the UI proxy. Continue to authenticate integrations directly with tenant API keys. The development workspace switcher remains independent when routing is disabled.

## Local browser check

Use a disposable stack with the [local Dex settings](../getting-started.md#sign-in), `PUBLIC_UI_ORIGIN=http://localhost:3000` and the following routing file. Set `WOTBOT_TENANT_ROUTING_FILE` to its absolute path and add `-f deploy/compose.routing.yaml` after the base and development Compose files.

```yaml
domains:
  alpha.localhost:3000: alpha
  beta.localhost:3000: beta
proxy_domains: [proxy.localhost:3000]
```

From `apps/ui` with Playwright and Chrome installed, run `OIDC_TEST_DISPOSABLE=1 CHROME_CHANNEL=chrome node scripts/test-tenant-routing.mjs`. It creates the two demo tenants if needed, signs into both and the platform in one browser, simulates a trusted proxy, checks rejected selections and signs out of one workspace.
