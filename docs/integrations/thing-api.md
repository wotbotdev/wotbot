# Thing API

Software that only needs devices, not the agent, can use them directly: a
workflow tool such as n8n, a script or a dashboard. The routes are under
`/api/wot/runtime` on the backend and take a tenant API key as
`Authorization: Bearer <api-key>`. A key acts like its owner: it reaches the
Things shared with them, reads those shared to view and operates those shared to
use. An unknown or unshared Thing answers `404`, one shared only to view `403`
for writes and actions.

| Route | Scope | Body |
| --- | --- | --- |
| `POST /read-property` | `things:read` | `thing_id`, `property_name`, optional `uri_variables` |
| `POST /write-property` | `things:operate` | `thing_id`, `property_name`, `value` |
| `POST /invoke-action` | `things:operate` | `thing_id`, `action_name`, `input` if required by the action |
| `POST /observe-property` | `things:read` | `thing_id`, `property_name` |
| `POST /subscribe-event` | `things:read` | `thing_id`, `event_name`, optional `subscription_input` |
| `GET /events?subscriptions=<id>,<id>` | `things:read` | Server-sent events for your subscriptions |
| `POST /renew-subscription` | `things:read` | `subscription_id` |
| `POST /remove-subscription` | `things:read` | `subscription_id` |

```bash
curl -X POST http://localhost:8123/api/wot/runtime/read-property \
  -H "Authorization: Bearer $WOTBOT_API_KEY" -H "Content-Type: application/json" \
  -d '{"thing_id": "urn:example:meter", "property_name": "power"}'
```

Property reads return `result.payload`. Synchronous actions return
`"outcome": "completed_result"` with the payload in `completed_result.payload`.
In either case, JSON and text use `{"kind": "inline", "data": ...}` and
binary data uses `{"kind": "binary", "body_base64": ...}`.

**Retrying an action can execute it twice.** The runtime accepts
`idempotency_key` but currently ignores it. After a timeout, check the device
state before retrying an action with side effects.

Observing or subscribing returns a `subscription` with its `subscriptionId`
and `expiresAt`. A subscription belongs to the key that started it. Other keys,
even those of the same user, see an unknown ID. It stops after an hour without use
(`WOT_SUBSCRIPTION_IDLE_TTL_SECONDS`). Subscribing again, `/renew-subscription`
or an open `/events` stream keep it running. Writing properties and invoking
actions also need the tenant's `thing_operations` feature.
