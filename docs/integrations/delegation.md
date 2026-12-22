# Delegated calls from a host application

For a host such as REGINA, use the deployment OIDC client for browser sign-in,
enable MCP and set `MCP_ALLOWED_HOSTS` to the internal host and port. Set
`WOTBOT_DELEGATION_FILE` to an operator-controlled YAML or JSON file. Leave
it unset to keep the usual API-key and invitation flows.

```yaml
tenant_id: regina
title: REGINA
audience: f13-api
agent_client: f13-agent-secret
required_role: agentic-orchestrator-access
admin_role: admin
groups:
  /region: /region/region-admins
  /town: null
tools: [ask_wotbot, task_get, task_resume, task_cancel, panel_search, panel_get, artifact_get]
```

This provisions one tenant using the deployment provider (`legacy`). The
provider must supply `tenant_id`, `realm_roles` and full `groups` paths in
both ID and access tokens. The role mapping controls tenant membership and
administration. They follow the most recently issued token: an older one that is
still valid never restores a removed role or group. The issuer and subject identify a person across both clients.
The account's unique `@oidc.invalid` label is never used to match an invitation.
Group entries map membership paths to optional administrator paths.

Keep the delegated endpoint internal. On `/mcp/delegated`, discovery lists
the configured tools without a user. Each invocation requires an RS256
Keycloak access token for the configured audience with `azp` equal to
`agent_client`. WoTBot retains a personal key record for task and artifact
ownership, discards the raw key and checks revocation on every invocation.
Revoking this key disables delegated MCP for that account.

A gateway forwarding the browser access token can set `X-Delegated-Read: 1`
on the Thing list, Thing detail, property read, panel list and panel embed
endpoints, and on those for sharing (`GET` and `PUT /api/thing-shares/<id>` and
`/api/panels/<id>/shares`), so that the host can offer sharing in its own UI.
WoTBot checks as usual who may share what. These require `azp` equal to `OIDC_CLIENT_ID`. Other operations
reject this marker.

For embedded panels, `GET /api/panels` returns the caller's visible panel IDs,
titles, update times and whether they may change and share them (`manages`). Send `{"panel_id": "..."}` to `POST /api/panels/embed`
and load `/v/<token>` on the configured WoTBot UI origin in a frame. Keep the
Keycloak access token in the host application. Treat the frame URL as a bearer
credential. The response includes `expiresIn` in seconds. Renew before expiry
by including the same `token` in the POST body with a valid host access token.
The read-only grant in Redis expires after at most two minutes or at the
access token's expiry, whichever comes first. Renewal retains the version.
Omit the token to open the latest version. Access still depends on the active
account, on owning the panel, administering the tenant or the panel being shared with the account, and the tenant's panel policy.

The host must restrict its gateway routes and handle approval for any tool
that can perform actions. The normal `/mcp/assistant` endpoint still requires
a WoTBot API key.
