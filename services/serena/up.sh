#!/bin/sh
# Idempotent: builds (if needed) and starts codeintel-serena (+ -caddy, + -sync), waits for the first mirror pass
# and for MCP, seeds project.yml (languages of each project, read_only).
# Mirror roots come from the project registry (codeintel-projects.yaml of the private overlay): one per parent
# directory of the checkouts, its own volume (serena.volume or codeintel-serena-src-<parent>), only the checkout
# and its work trees copied (serena.mirror). The networks codeintel-net and dev-proxy_default must exist.
set -eu
cd "$(dirname "$0")"
O="${CODEINTEL_DIR:-$(cd ../.. && pwd)}"; export CODEINTEL_DIR="$O"
if [ -z "${CODEINTEL_GENERATE_ONLY:-}" ] && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=codeintel)" ]; then
  echo "[codeintel] the single compose project codeintel is active: use <core>/up.sh <service> (this script would start a second project with the same container names)" >&2; exit 1
fi
for n in codeintel-net dev-proxy_default; do
  docker network inspect "$n" >/dev/null 2>&1 || { echo "немає мережі $n" >&2; exit 1; }
done
mkdir -p "$O/.cache"
OV="$O/.cache/serena-compose.roots.json"
"$O/bin/projects.sh" serena-override > "$OV.tmp" && mv "$OV.tmp" "$OV"
docker compose -p codeintel-serena -f compose.yaml -f "$OV" up -d --build --remove-orphans

wait_for() { # опис, межа в секундах, команда...
  what=$1; limit=$2; shift 2; i=0
  until "$@" >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -le "$limit" ] || { echo "не дочекались: $what ($limit с)" >&2; return 1; }
    sleep 1
  done
  echo "готово: $what"
}
wait_for "перший прохід дзеркала" 900 docker exec codeintel-serena-sync test -f /tmp/last-sync
wait_for "Serena на 127.0.0.1:9122" 60 docker exec codeintel-serena python -c \
  'import socket; socket.create_connection(("127.0.0.1", 9122), 1)'
wait_for "caddy на :9121" 60 docker exec codeintel-serena python -c \
  'import socket; socket.create_connection(("127.0.0.1", 9121), 1)'
./seed-projects.sh --force
