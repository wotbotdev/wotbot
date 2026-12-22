# Deployment build

Build WoTBot's five application images from source. Postgres with pgvector and
Valkey come from their upstream registries. To start fewer services or use your own
database, see [Optional services](minimal.md).

Coming from 0.3 or earlier, start with [Upgrading to 0.4.0](upgrading-to-0.4.md).

Check out the version you want to run and configure `.env` as in [Getting started](../getting-started.md#required-settings). On the
Docker host, run the following from the repository root.

```bash
./build-images.sh
docker compose -f docker-compose.yaml --env-file .env --env-file .generated/images.env up -d
```

The helper loads five images into Docker for the builder's platform and
tags them with [`VERSION`](https://github.com/wotbotdev/wotbot/blob/main/VERSION). The API, Thing indexer, RDF service
and panel validator share the backend image. Specifying
`-f docker-compose.yaml` skips the development override, which uses separate
`:dev` tags, source mounts and hot reload. Keep using the same Compose
arguments for subsequent deployment commands.

To push to a registry you control, sign in with Docker, install `jq` and
run `./build-images.sh --registry registry.example.org/team`. This is the
only mode that pushes. It writes digest-pinned references to
`.generated/images.env`. Copy that file to the matching checkout on the
deployment host, sign in there and run the same Compose command. Use
`--output DIR` to change the output directory. Shell variables override
settings in environment files, so unset any old image overrides first.
