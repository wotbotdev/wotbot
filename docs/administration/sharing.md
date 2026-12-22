# Sharing and groups

## Sharing Things

Admins manage a tenant's Things. Anyone with `things:write`, `things:delete`,
`credentials:read` or `credentials:write` sees and operates all of them. Everyone else sees a
Thing only once it is shared with them, a group they are in, or the whole tenant:

| Level | May |
| --- | --- |
| `view` | see the Thing, find it in search, read its properties, observe and subscribe |
| `use` | also write its properties and invoke its actions, with its stored credentials, which they never see |

A new Thing is shared with nobody. Use **Share** on the Thing's page, or
`GET` and `PUT /api/thing-shares/{id}` (`things:write`). `PUT` replaces all shares:

```json
{"shares": [
  {"user_id": "<user id>", "level": "use"},
  {"group_id": "<group id>", "level": "use"},
  {"level": "view"}
]}
```

An entry with neither ID is for everyone in the tenant. The highest level counts. Shares
disappear with their Thing, user or group.

Thing listings and details include the caller's `access`: `manage`, `use` or `view`. Managers
also get `sharing`, with the tenant-wide level (or `null`) and the number of groups and people
with their own share. Virtual Thing definitions are visible only to those who may change Things.

Writing or invoking on a Thing shared to view returns `403`.

## Sharing panels

A panel is private to its creator and the tenant's admins until one of them shares it, with
**Share** in the opened panel or `GET` and `PUT /api/panels/{id}/shares`. People open it with
their own sign-in, find it in their panel list and always see its current version. They cannot
change it, but may ask the agent for a changed copy of their own.

| Level | May |
| --- | --- |
| `view` | open the panel and see live data |
| `use` | also write properties and invoke actions through it |

**With whom:** members share with their groups and the people in them, admins with anyone or the
whole tenant. Shares disappear with their panel, user or group and can be stopped at any time,
also for panels that are open.

**Its Things:** a panel never does more than it declares, nor more than its creator may do at that
moment. Beyond that:

- By default people also need access to the Things themselves. The same goes for admins who open
  someone else's panel.
- A share can *include access to the Things*. The panel then works for people who have no access
  to them, and gives them none outside the panel. Only someone who manages all Things of the panel
  can include them; group admins only for their groups and the people in them.
- Included access covers what the panel did when it was shared. If the panel later gets another
  Thing or operation, someone who may include it has to approve it in the same dialog.

If the creator loses access to a Thing, leaves or is paused, the panel loses that access for
everyone. Data saved inside a panel is visible to everyone who can open it.

`PUT` replaces all shares. `version_id`, from `GET`, is needed to include Things and must still be
the current version (`409` otherwise). `approve_changes` extends existing shares to what the panel
does now:

```json
{"version_id": "<version id>", "approve_changes": false, "shares": [
  {"group_id": "<group id>", "level": "use", "include_things": true},
  {"user_id": "<user id>", "level": "view"}
]}
```

The [audit log](tenants.md) records changes to shares (`panel.share`) and each write and action
through a panel (`panel.writeProperty`, `panel.invokeAction`) with the person who made it, the
panel, the Thing and the affordance.

## Groups

Admins create groups under **Settings → Groups**. Members see what is shared with the group as
soon as they join and lose it when they leave. Groups affect Things and panels, not
conversations or roles.

| Task | API |
| --- | --- |
| List and create | `GET` and `POST /api/groups` |
| Rename and delete | `PATCH` and `DELETE /api/groups/{id}` |
| Add and remove members | `PUT` and `DELETE /api/groups/{id}/members/{user_id}` |

All need `users:manage` and `things:write`. Members cannot list groups.

### Groups from the sign-in provider

Set `login_group` in the group's dialog or with `PATCH`, for example
`{"login_group": "/lakeside"}`. Each sign-in then puts the person into exactly the linked groups
their ID token names. A name starting with `/` is a path, as Keycloak sends them, and includes
the groups below it.

Linking removes members added by hand, and while linked, members cannot be changed by hand
(`409`). `null` unlinks and keeps the current members. Provider groups that nothing is linked to
are ignored.

## Group admins

A Thing can belong to one group. The group's admins, besides the tenant's, add, change, delete
and share the group's Things and keep their credentials. They cannot manage tenant settings,
users, groups, sources or virtual Things.

**Choosing them:** pick group members in the group's dialog or with `PUT` and
`DELETE /api/groups/{id}/admins/{user_id}` (`404` for someone who is not a member). For a linked
group, set `admin_login_group`, for example `{"admin_login_group": "/lakeside/admins"}`:

- People in that provider group become members and admins at each sign-in, even without being in
  `login_group`.
- Setting it resets admins chosen by hand and blocks choosing them (`409`). `null` unlinks it and
  keeps the current ones.
- It needs `login_group`; unlinking that unlinks both.

**Adding Things:** a Thing a group admin adds belongs to their group and is shared with it to
view. Admins of several groups must name one with `?group_id=` on `POST /api/things` or
`PUT /api/things/{id}`, or get `422` with the choices. Tenant admins' Things belong to no group
unless they name one.

**Moving Things:** `group_id` in `PUT /api/thing-shares/{id}` moves a Thing to another group, or
to none with `null`. Group admins can move Things only among their own groups. Virtual Things
belong to no group (`409`). Deleting a group leaves its Things to the tenant's admins.

**Sharing Things:** group admins share only with their groups and the people in them (`403`
otherwise). They can stop other shares but not change them, and do not see the names behind them.
`GET /api/thing-shares/{id}` returns the Thing's `group` and, in `may_share_with`, whom they can
choose.

Losing the role takes effect with the next request, also for running code. API keys never carry
it.

## How it is enforced

Postgres policies on Things, the search index, shares, groups and credentials check who the
caller is and what they manage
([`catalog/sharing.py`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/catalog/sharing.py)), so SQL, search, SPARQL,
agent tools and code all see the same Things. The policies use two functions,
`wotbot_administers_group` and `wotbot_administers_thing`; WoTBot does not start if one is
missing or changed.

Code that acts for nobody sees only Things shared with the whole tenant. Background services
that need every Thing, such as the search indexer, act for the operator.
