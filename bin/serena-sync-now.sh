#!/usr/bin/env bash
# Force a full pass of the Serena mirrors now and wait until it is done (`make codeintel-serena-sync` in a project).
# The sync container passes by file events and a safety pass every 10 minutes; an agent that needs the mirror fresh
# right now (e.g. right after a large checkout, before Serena calls) asks for this pass explicitly.
#   bin/serena-sync-now.sh             trigger and wait (CODEINTEL_SYNC_WAIT seconds, default 300)
# Exit: 0 the pass finished · 1 no running sync container · 2 no finished pass within the wait.
set -euo pipefail
C="${CODEINTEL_SERENA_SYNC_CONTAINER:-codeintel-serena-sync}"
WAIT="${CODEINTEL_SYNC_WAIT:-300}"
TRIGGER=/tmp/sync-now
say() { printf '[codeintel] %s\n' "$*"; }
[ "$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null || true)" = true ] \
  || { say "no running $C (start it: <core>/up.sh serena-sync)" >&2; exit 1; }
since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
t0=$(date +%s)
docker exec "$C" touch "$TRIGGER"
while :; do
  line="$(docker logs --since "$since" "$C" 2>&1 | grep 'sync: full (trigger)' | tail -1 || true)"
  if [ -n "$line" ]; then say "mirror synced in $(( $(date +%s) - t0 ))s — ${line#sync: }"; exit 0; fi
  if [ $(( $(date +%s) - t0 )) -ge "$WAIT" ]; then
    say "no finished pass within ${WAIT}s (trigger still pending: $(docker exec "$C" test -e "$TRIGGER" && echo yes || echo no)); docker logs $C" >&2
    exit 2
  fi
  sleep 1
done
