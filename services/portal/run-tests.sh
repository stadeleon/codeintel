#!/bin/sh
# Tests of the portal, in its image (the code of THIS tree is mounted read-only, no network).
#   ./run-tests.sh                 unit tests + the single sign-in on a real Caddy (server/tests/caddy-sso.sh)
#   ./run-tests.sh -p 'test_auth*' only the named Python files (arguments go to unittest discover; no Caddy run)
# Builds the image from this tree when it is missing (the build needs the network once, for pip).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
IMG="${PORTAL_TEST_IMAGE:-codeintel-portal:0.2.0}"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$HERE/server" >/dev/null || exit 1
rc=0
docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/portal \
  -v "$HERE/server:/opt/portal:ro" -w /opt/portal --entrypoint python "$IMG" \
  -m unittest discover -s tests "$@" || rc=1
if [ $# -eq 0 ]; then
  PORTAL_TEST_IMAGE="$IMG" sh "$HERE/server/tests/caddy-sso.sh" || rc=1
fi
exit $rc
