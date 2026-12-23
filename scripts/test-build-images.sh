#!/usr/bin/env bash
# Stub Buildx only. Use real Compose to check both entrypoints and merge behavior.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
version=$(cat VERSION)
unset WOTBOT_IMAGE UI_IMAGE CODE_EXECUTOR_IMAGE WOT_RUNTIME_IMAGE VIRTUAL_SERVIENT_IMAGE
mkdir "$tmp/bin"
export CALLS="$tmp/calls"

cat > "$tmp/bin/docker" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == buildx ]]
[[ $2 != version ]] || exit 0
[[ $2 == build && ${!#} == "$PWD" ]]
echo "$*" >> "$CALLS"
while (( $# )); do
  case $1 in
    --file) test -f "$2" ;;
    --metadata-file)
      if [[ ${BAD_DIGEST:-} ]]; then echo '{}' > "$2"
      else printf '{"containerimage.digest":"sha256:%064d"}\n' 1 > "$2"; fi ;;
  esac
  shift
done
STUB
chmod +x "$tmp/bin/docker"

build() { PATH="$tmp/bin:$PATH" ./build-images.sh --output "$tmp" "$@"; }
config() { docker compose --env-file .env.example "$@" config --no-env-resolution --format json; }

config -f deploy/compose.yaml | node scripts/check-licenses.mjs compose
config | jq -e --arg root "$PWD" '
  [.services[] | select(.build)] as $apps |
  ($apps | length == 8) and
  ($apps | map(.image) | unique | length == 5) and
  ($apps | all(.build.context == $root and .pull_policy == "build" and
      (.image | startswith("localhost/") and endswith(":dev")))) and
  .services.ui.build.target == "dev" and .services["code-executor"].build.target == "builder" and
  .services["wot-runtime"].build.target == "deps" and .services["virtual-servient"].build.target == "deps"
' >/dev/null

check_deployment() {
  config "$@" -f docker-compose.yaml > "$tmp/compose"
  jq -e 'all(.services[]; .build == null) and
    (.services.valkey.image | startswith("valkey/")) and
    (.services.postgres.image | startswith("pgvector/"))' "$tmp/compose" >/dev/null
  while IFS='=' read -r key ref; do
    case "$key" in
      WOTBOT_IMAGE) services='wotbot thing-indexer rdf-service panel-validator' ;;
      UI_IMAGE) services=ui ;;
      CODE_EXECUTOR_IMAGE) services=code-executor ;;
      VIRTUAL_SERVIENT_IMAGE) services=virtual-servient ;;
      WOT_RUNTIME_IMAGE) services=wot-runtime ;;
      *) exit 1 ;;
    esac
    for service in $services; do
      [[ $(jq -r --arg service "$service" '.services[$service].image' "$tmp/compose") == "$ref" ]]
    done
  done < "$tmp/images.env"
}

# Each switch leaves out one container; the rest must not depend on it.
count() { config -f docker-compose.yaml | jq '[.services[] | select(.deploy.replicas != 0)] | length'; }
[[ $(count) == 10 ]]
for switch in PANELS_ENABLED CODE_EXECUTION_ENABLED VIRTUAL_THINGS_ENABLED RDF_ENABLED BUNDLED_POSTGRES BUNDLED_VALKEY; do
  [[ $(env "$switch=0" bash -c "$(declare -f config count); count") == 9 ]]
done
REDIS_URL=rediss://cache.example.org:6380/1 config -f docker-compose.yaml | jq -e '
  [.services[].environment.REDIS_URL // empty] | length == 5 and all(. == "rediss://cache.example.org:6380/1")' >/dev/null

build
[[ $(grep -c -- ' --load ' "$CALLS") == 5 ]]
if grep -q -- '--push' "$CALLS"; then exit 1; fi
grep -q -- "--build-arg APP_VERSION=$version " "$CALLS"
[[ $(grep -c '=localhost/wotbot' "$tmp/images.env") == 5 ]]
check_deployment
check_deployment --env-file "$tmp/images.env"

: > "$CALLS"
build --registry registry.example.org:5000/team
[[ $(grep -c -- ' --push ' "$CALLS") == 5 ]]
[[ $(grep -Ec '=registry.example.org:5000/team/wotbot.*@sha256:[0-9a-f]{64}$' "$tmp/images.env") == 5 ]]
check_deployment --env-file "$tmp/images.env"

cp "$tmp/images.env" "$tmp/previous"
if BAD_DIGEST=1 build --registry registry.example.org/team >/dev/null 2>&1; then exit 1; fi
cmp "$tmp/previous" "$tmp/images.env"
: > "$CALLS"
for bad in team https://example.org registry.example.org/../team; do
  if build --registry "$bad" >/dev/null 2>&1; then exit 1; fi
done
[[ ! -s "$CALLS" ]]
echo "Self-build configuration checks passed."
