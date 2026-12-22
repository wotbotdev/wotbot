# External discovery

External catalogs live in a dedicated persistent source registry, separate from
the Thing catalog. The agent first uses `sources_search`, then searches exactly
one selected source with `discover_external`, and finally uses
`onboard_candidate` to create a resource Thing.

## Install and select plugins

The base image has no discovery plugins. The local Thing catalog works on
its own. To enable discovery, build trusted Python wheels from the separate
`wotbot-discovery-plugins` repository. The following example assumes sibling
checkouts, Python 3.12+ and `uv`. Run from the WoTBot root before building the
stack. The output directory must contain no previous wheels.

```sh
python3.12 ../wotbot-discovery-plugins/scripts/build.py \
  --out-dir deploy/discovery-plugins openapi dcat sensorthings
```

Set the active providers in `.env` for this demonstration deployment.

```dotenv
WOTBOT_DISCOVERY_PROVIDERS=openapi,dcat,sensorthings
```

Run `docker compose up -d --build` for development or use the
[deployment build](../deployment/build.md). The WoTBot Dockerfile installs all
wheels from [deploy/discovery-plugins](https://github.com/wotbotdev/wotbot/tree/main/deploy/discovery-plugins) offline.
Keep the wheel set with your deployment artifacts. Git ignores it. Rebuild
the image to change installed packages. To change only the active selection,
recreate the API container with the new environment.

The official IDs are `openapi`, `dcat`, `udata`, `wot-tdd`, `sensorthings`,
`toolhive`, `edc-v3` and `tx-bootstrap`. The plugin build accepts `all` to
build the complete set. Only providers named in the environment are active,
even when others are installed as dependencies. Missing or duplicate entries
stop startup. Check the selection in **Sources** or call
`GET /api/discovery/providers` with `sources:manage`.

The selection applies across the deployment. The tenant feature
`external_discovery` and existing permissions still apply. Set
`WOTBOT_DISCOVERY_PROVIDERS=none` to turn off all plugins. Existing sources
remain visible with `provider_available=false`. Their Things stay in the
catalog. Provider-backed actions, pending discovery downloads and refreshes
need the active plugin. Ordinary HTTP forms work independently. Re-enabling
a provider restores access to its sources without re-registration.

## Custom providers

Install an operator-reviewed package with a `wotbot.discovery.v1` Python
entry point. Its name must match the stable ID of the
[`DiscoveryProvider`](https://github.com/wotbotdev/wotbot/blob/main/apps/wotbot/src/wotbot/discovery/providers/base.py)
subclass or instance. Plugins run in the API process. Only the operator can
load code. Source configuration and chat input cannot install modules.

Deployments using the older `WOTBOT_DISCOVERY_PROVIDER_MODULES` list of
`module:attribute` references on `PYTHONPATH` can leave
`WOTBOT_DISCOVERY_PROVIDERS` unset. Explicit `none` disables legacy modules
too. To combine private and official plugins, register all of them as entry
points and use one list of IDs.

## Register and use a source

When the agent proposes a source, the task pauses with the draft. The caller
registers it through the Sources page or API and replies with its `source_id`.
Automatic detection probes only enabled providers. Private network detection
requires a dedicated private probe and explicit selection of private access.

The source record contains provider configuration, network policy, semantic
metadata, and the required security scheme. Secret values are entered in the
source credential dialog and stored separately; they never pass through chat or
action inputs. Sources are not Thing Descriptions, are not semantically indexed
as Things, and are never created at startup.

Source search results are temporary and scoped to the conversation. Onboarding
creates an ordinary Thing linked to its source. The plugin repository describes
each supported protocol, generated actions and refresh behavior.

Install the plugins you want to test in the Python environment running pytest
and export their IDs in `WOTBOT_DISCOVERY_PROVIDERS`. Disabled providers are
skipped in the live test suite.

The opt-in live smoke tests exercise provider registration, discovery, and
onboarding against public sources and the integration Postgres/Valkey services:

```bash
RUN_EXTERNAL_DISCOVERY_TESTS=1 .venv/bin/python -m pytest -q \
  -c apps/wotbot/pyproject.toml apps/wotbot/tests/integration/test_provider_smoke_live.py
```
