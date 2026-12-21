#!/bin/sh
# Tests of the host scripts bin/rules-report.sh, bin/open-page.sh, codeintel.mk and discover.sh against a real
# service instance (fixture data, fixed clock), in a container that has bash, git, curl and jq and NO network.
#   server/tests/scripts/run.sh            (needs docker; builds the small tools image on first use)
# Also run by ./run-tests.sh (a visible SKIP when the image or this folder is missing); the image needs curl and jq, which the service image does not have.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
SERVER="$(cd "$HERE/../.." && pwd)"
RULES="$(cd "$SERVER/.." && pwd)"
OVERLAY="$(cd "$RULES/../.." && pwd)"
BASE="${RULES_TEST_IMAGE:-codeintel-rules:0.2.0}"
IMG="codeintel-rules-scripts-test:0.3.0"
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$HERE" >/dev/null
rc=0
docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules:/opt/rules/tests -e BASE_IMAGE="$BASE" \
  -v "$SERVER:/opt/rules:ro" -v "$OVERLAY:/overlay:ro" \
  -w /opt/rules --entrypoint python "$IMG" -m unittest discover -s tests/scripts -p 'test_*.py' "$@" || rc=1
sh "$HERE/caddy-redaction.sh" || rc=1  # a real Caddy in front of a stopped upstream: the owner key must not reach its log
sh "$HERE/caddy-owner-gate.sh" || rc=1  # a real Caddy with the rendered snippet in front of the real service: the owner gate (DESIGN 14.3)
sh "$HERE/semgrep-rules.sh" || rc=1  # the Semgrep rules of discovery on the real image: they catch their fixtures and the self-test can fail
[ -n "${ARCHIVE_CHECK_RUNNING:-}" ] || sh "$HERE/archive-check-selftest.sh" || rc=1  # the clean-checkout check must be able to fail (not recursive: skipped inside an archive run)
exit $rc
