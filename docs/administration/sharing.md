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

## Groups

Admins create groups under **Settings → Groups**. Members see what is shared with the group as
soon as they join and lose it when they leave. Groups only affect Things, not conversations,
panels or roles.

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
