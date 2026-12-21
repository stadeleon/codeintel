#!/usr/bin/env bash
# Start or update codeintel as ONE compose project (`codeintel`, ./compose.yaml). Idempotent.
#
#   ./up.sh                      every service
#   ./up.sh rules worklog        only the named services (docs graph serena serena-sync worklog rules portal), recreated
#   ./up.sh --generate-only      write the generated files and stop (then `docker compose config` shows the result)
#
# Steps: refuse while containers of the old per-service projects (codeintel-docs, -graph, ...) exist; make the proxy
# token, the owner key and the portal password when absent; create the networks and every named volume that is missing (they are
# `external: true` in the project, so compose never creates, re-creates or removes them); let each service script write
# its generated override (CODEINTEL_GENERATE_ONLY=1: build, registry check, override, no start); write
# .cache/compose.env (overlay paths) and the Serena mirror roots with external volumes; `docker compose up -d --build`;
# recreate rules and worklog (they read their mounted configuration at start); wait for Serena and seed its projects.
# Never removes a container of another project, a volume or an orphan.
set -euo pipefail
O="$(cd "$(dirname "$0")" && pwd)"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"

LEGACY="codeintel-docs codeintel-graph codeintel-serena codeintel-worklog codeintel-rules"
FIXED_VOLUMES="codeintel-docs-data codeintel-docs-config codeintel-docs-src codeintel-graph-db codeintel-serena-data codeintel-serena-gate codeintel-worklog-data ${RULES_VOLUME:-codeintel-rules-data}"

compose_services() { case "$1" in
  docs) echo docs ;; graph) echo codeintel-graph ;; worklog) echo codeintel-worklog ;; rules) echo codeintel-rules ;;
  serena) echo codeintel-serena codeintel-serena-caddy codeintel-serena-sync ;; portal) echo codeintel-portal ;;
  serena-sync) echo codeintel-serena-sync ;;   # the mirror sync alone: Serena keeps running, no seeding
  *) die "unknown service $1 (docs graph serena serena-sync worklog rules portal)" ;;
esac; }

gen_only=0; names=()
for a in "$@"; do
  case "$a" in --generate-only) gen_only=1 ;; -*) die "unknown option $a" ;; *) names+=("$a") ;; esac
done
targets=""; for n in "${names[@]+"${names[@]}"}"; do targets="$targets $(compose_services "$n")"; done
want() { [ -z "$targets" ] || case " $targets " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

if [ $gen_only = 0 ]; then
  for p in $LEGACY; do
    [ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$p")" ] \
      || die "containers of the old per-service project $p exist; switch over first (stop and remove those containers, volumes stay) — README, 'One compose project'"
  done
fi

ensure_proxy_token
ensure_owner_token
ensure_portal_password
docker network inspect codeintel-net >/dev/null 2>&1 \
  || docker network create --label codeintel=1 codeintel-net >/dev/null
docker network inspect dev-proxy_default >/dev/null 2>&1 || die "no network dev-proxy_default: start dev-proxy first"

# generated files: each service script writes its own override and builds its image, then stops (no compose up)
for s in graph worklog; do CODEINTEL_GENERATE_ONLY=1 "$O/services/$s/up.sh"; done
# rules is optional (as in install.sh): no catalogue directory or no .git — warn and start everything else
rules_ok=1
CODEINTEL_GENERATE_ONLY=1 "$O/services/rules/up.sh" || rules_ok=0
if [ $rules_ok = 0 ]; then
  say "WARNING: rules not started (reason above); the other services are; retry: ./up.sh rules"
  want codeintel-rules && [ -n "$targets" ] && die "rules was asked for and cannot be prepared"
  [ -f "$O/services/rules/compose.override.yaml" ] \
    || printf 'services:\n  codeintel-rules:\n    volumes: []\n' > "$O/services/rules/compose.override.yaml"   # compose needs the file
  targets="docs codeintel-graph codeintel-serena codeintel-serena-caddy codeintel-serena-sync codeintel-worklog codeintel-portal"
fi
mkdir -p "$O/.cache"
OV="$O/.cache/serena-compose.roots.external.json"
"$O/bin/projects.sh" serena-override --external > "$OV.tmp" && mv "$OV.tmp" "$OV"
{ printf 'CODEINTEL_DIR=%s\n' "$O"
  printf 'CODEINTEL_PRIVATE_DIR=%s\n' "$CODEINTEL_PRIVATE_DIR"
  printf 'WORKLOG_PROJECTS_FILE=%s\n' "${WORKLOG_PROJECTS_FILE:-$PRIV/worklog/projects.yaml}"
  printf 'WORKLOG_SEED_DIR=%s\n' "${WORKLOG_SEED_DIR:-$PRIV/worklog/seed}"
  printf 'CODEINTEL_PROJECTS_FILE=%s\n' "${CODEINTEL_PROJECTS:-$PRIV/codeintel-projects.yaml}"   # read by the portal
} > "$O/.cache/compose.env.tmp" && mv "$O/.cache/compose.env.tmp" "$O/.cache/compose.env"
say "generated: .cache/compose.env, $(basename "$OV"), graph/worklog/rules overrides"
[ $gen_only = 0 ] || exit 0

# named volumes: create the missing ones (a fresh install); existing ones are used as they are
mirrors="$(sed -n 's/^ *"name": "\([^"]*\)".*/\1/p' "$OV")"
for v in $FIXED_VOLUMES $mirrors; do
  docker volume inspect "$v" >/dev/null 2>&1 || { docker volume create --label codeintel=1 "$v" >/dev/null; say "volume $v created"; }
done

# Grounded Docs 3.7.0+ in --read-only mode only checks the store's migrations and refuses to start while one is pending.
# So the old server stops, the image of compose applies pending migrations once (`list` opens the store writable; on a
# migrated store it changes nothing), then compose starts the read-only server. No network for this step.
if want docs; then
  docs_img="$(sed -n 's/^ *image: *\(ghcr\.io\/arabold\/docs-mcp-server:[^ ]*\).*/\1/p' "$O/services/docs/compose.yaml")"
  [ -n "$docs_img" ] || die "no docs image in services/docs/compose.yaml"
  docker stop codeintel-docs >/dev/null 2>&1 || true
  say "docs: applying pending migrations of the store (read-only servers cannot)"
  docker run --rm --network none --mount type=volume,source=codeintel-docs-data,target=/data \
    -e DOCS_MCP_TELEMETRY=false -e DOCS_MCP_APP_TELEMETRY_ENABLED=false "$docs_img" list >/dev/null \
    || die "docs: the store migration failed (docker logs of the step above); the read-only server was not started"
fi

# shellcheck disable=SC2086
docker compose -f "$O/compose.yaml" up -d --build $targets
recreate=""; for s in codeintel-rules codeintel-worklog; do want "$s" && recreate="$recreate $s"; done
# shellcheck disable=SC2086
[ -z "$recreate" ] || docker compose -f "$O/compose.yaml" up -d --no-deps --force-recreate $recreate

if want codeintel-serena; then
  wait_for() { # what, limit in seconds, command...
    local what=$1 limit=$2 i=0; shift 2
    until "$@" >/dev/null 2>&1; do
      i=$((i + 1)); [ "$i" -le "$limit" ] || die "timed out: $what ($limit s)"; sleep 1
    done
    say "ready: $what"
  }
  wait_for "first mirror pass" 900 docker exec codeintel-serena-sync test -f /tmp/last-sync
  wait_for "Serena on 127.0.0.1:9122" 60 docker exec codeintel-serena python -c \
    'import socket; socket.create_connection(("127.0.0.1", 9122), 1)'
  wait_for "caddy on :9121" 60 docker exec codeintel-serena python -c \
    'import socket; socket.create_connection(("127.0.0.1", 9121), 1)'
  (cd "$O/services/serena" && ./seed-projects.sh --force)
fi
say "codeintel is up (one project: docker compose -f $O/compose.yaml ps)"
