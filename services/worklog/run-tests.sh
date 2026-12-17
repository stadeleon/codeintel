#!/bin/sh
# Тести сервісу в образі (код монтується з дерева, без мережі).
#   ./run-tests.sh                 усі: Python (unittest) + логіка сторінки (node --test)
#   ./run-tests.sh -p 'test_jira*' лише вибрані Python-файли (аргументи йдуть у unittest discover; JS не ганяється)
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
IMG="${WORKLOG_TEST_IMAGE:-codeintel-worklog:0.1.0}"
NODE_IMG="${WORKLOG_NODE_IMAGE:-node:22.23.4-trixie-slim}"
# /projects.yaml in the tests is the neutral example the core ships; seeds are fixtures under server/tests/testdata.
# The real projects.yaml and seed live in the private overlay ($CODEINTEL_PRIVATE_DIR/tests/worklog has their tests).
EXAMPLE="$(cd "$HERE/../.." && pwd)/examples/private/worklog/projects.yaml"
docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/worklog \
  -v "$HERE/server:/opt/worklog:ro" -v "$EXAMPLE:/projects.yaml:ro" -w /opt/worklog --entrypoint python "$IMG" \
  -m unittest discover -s tests "$@"
if [ $# -eq 0 ]; then
  docker run --rm --network none -v "$HERE/server:/s:ro" -w /s "$NODE_IMG" \
    sh -c 'node --test tests/js/*.test.js > /tmp/js.log 2>&1; rc=$?; grep -E "^# (tests|pass|fail)|^not ok" /tmp/js.log; exit $rc'
fi
