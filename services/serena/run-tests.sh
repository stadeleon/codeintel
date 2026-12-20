#!/bin/sh
# Tests of the Serena mirror sync (sync/sync.sh) and of the sync gate in front of Serena (caddy/Caddyfile):
#   services/serena/run-tests.sh            both
#   services/serena/run-tests.sh sync|caddy one of them
# The sync tests run in the sync image without network; the Caddy ones in throw-away containers (tests/test-caddy-gate.sh).
# Builds the image of THIS tree first (the first build needs the network, for apk). Every container has a unique
# name and is removed on exit, also when a test hangs (a hard deadline inside the container).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
IMG="${SERENA_SYNC_TEST_IMAGE:-codeintel-serena-sync:3.5.2-gate-1}"
export SERENA_SYNC_TEST_IMAGE="$IMG"
# always built (cached layers make it quick): the Caddy test runs the sync.sh baked into the image, not a mount
docker build -q -t "$IMG" "$HERE/sync" >/dev/null || exit 1
rc=0
if [ "${1:-sync}" = sync ] || [ -z "${1:-}" ]; then
  name="codeintel-sync-test-$$"
  trap 'docker rm -f "$name" >/dev/null 2>&1' EXIT INT TERM
  docker run --rm --name "$name" --network none -v "$HERE/sync:/t:ro" --entrypoint timeout "$IMG" \
    600 sh /t/tests/test-sync.sh || rc=1
fi
if [ "${1:-caddy}" = caddy ] || [ -z "${1:-}" ]; then
  sh "$HERE/tests/test-caddy-gate.sh" || rc=1
fi
exit $rc
