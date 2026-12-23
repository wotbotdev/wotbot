# Development

The default local setup uses Docker Compose with bind mounts and hot reload where practical:

```bash
docker compose up -d --build
```

Each service has a page with its setup, test commands and implementation notes:
[WoTBot](wotbot.md), [UI](ui.md), [code executor](code-executor.md),
[WoT runtime](wot-runtime.md) and [virtual servient](virtual-servient.md).

## Documentation

These pages live in `docs/` and are built with [MkDocs](https://www.mkdocs.org/).
Keep the READMEs short and put details here.
A push to `main` that changes them publishes them at
<https://wotbotdev.github.io/wotbot/>.

```bash
python -m pip install -r docs/requirements.txt
mkdocs serve            # preview at http://127.0.0.1:8000
mkdocs build --strict   # what CI runs; fails on broken links and anchors
```

## Versioning

The stack uses one shared version in [`VERSION`](https://github.com/wotbotdev/wotbot/blob/main/VERSION). Update every service
manifest from that source of truth with:

```bash
scripts/set-version.sh 0.4.0
scripts/check-version.sh
```

Release tags should be `v<version>` (for example `v0.4.0`). CI checks tag
and manifest versions, the virtual-servient contract, both Compose modes
and the notices inside all five builds. It also runs the unit tests of every
service and the integration tests against Postgres and Valkey, but not the
[browser tests](panel-tests.md). CI has read-only repository access
and does not publish container images.

## Licensing

WoTBot's original code is [MIT licensed](https://github.com/wotbotdev/wotbot/blob/main/LICENSE). See the
[project notice](https://github.com/wotbotdev/wotbot/blob/main/NOTICE.md), [third-party credits](https://github.com/wotbotdev/wotbot/blob/main/THIRD_PARTY_NOTICES.md)
and [license texts](https://github.com/wotbotdev/wotbot/tree/main/licenses). Each application image includes these
files in `/usr/share/doc/wotbot/`. Open **Settings → System info → Licenses
and notices** or `/licenses.json` for the UI's dependency notices.

To check the source and deployment settings locally, run the following
with Node.js 22, Docker Compose and `jq`. The test uses simulated Buildx
calls, including for the registry path.

```bash
node scripts/check-licenses.mjs source
scripts/test-build-images.sh
```

## Top-Level Files

- [`docker-compose.yaml`](https://github.com/wotbotdev/wotbot/blob/main/docker-compose.yaml): root wrapper for `deploy/compose.yaml`.
- [`docker-compose.override.yaml`](https://github.com/wotbotdev/wotbot/blob/main/docker-compose.override.yaml): root wrapper for the development override, `deploy/compose.override.yaml`.
- [`deploy/compose.yaml`](https://github.com/wotbotdev/wotbot/blob/main/deploy/compose.yaml): canonical multi-service stack definition.
- [`.env.example`](https://github.com/wotbotdev/wotbot/blob/main/.env.example): documented environment template.
- [`VERSION`](https://github.com/wotbotdev/wotbot/blob/main/VERSION): shared stack version used by all service manifests.
- [`LICENSE`](https://github.com/wotbotdev/wotbot/blob/main/LICENSE): project license.
