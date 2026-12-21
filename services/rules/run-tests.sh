#!/bin/sh
# Тести сервісу в образі (код монтується з дерева, без мережі).
#   ./run-tests.sh                 усі: Python (unittest) + логіка сторінок (JS-тести в контейнері Node) + тести скриптів
#   ./run-tests.sh -p 'test_x*'    лише вибрані Python-файли (аргументи йдуть у unittest discover; JS не ганяється)
#   ./run-tests.sh --from-archive <ref>   the whole run on a clean `git archive <ref>` (no untracked or ignored files), so a fixture that
#                                  exists only in the working tree cannot hide; the exit code is that of the run
# Обидва прогони виконуються завжди; код виходу ненульовий, якщо впав хоч один.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
if [ "${1:-}" = "--from-archive" ]; then
  ref="${2:-}"
  [ -n "$ref" ] || { echo "run-tests.sh: --from-archive needs a git ref" >&2; exit 2; }
  [ $# -eq 2 ] || { echo "run-tests.sh: --from-archive takes exactly one ref and no other arguments" >&2; exit 2; }
  checker="$HERE/server/tests/scripts/archive-check.sh"
  [ -f "$checker" ] || { echo "run-tests.sh: missing $checker" >&2; exit 2; }
  exec sh "$checker" "$ref"
fi
IMG="${RULES_TEST_IMAGE:-codeintel-rules:0.2.0}"
NODE_IMG="${RULES_NODE_IMAGE:-node:22.23.4-trixie-slim}"
rc=0
# the discovery vocabulary (stack.yaml) is mounted at /discovery once the directory exists (a missing host path would be created by docker)
DISCOVERY_MOUNT=""
[ -d "$HERE/discovery" ] && DISCOVERY_MOUNT="-v $HERE/discovery:/discovery:ro"
# mappings and other project data are fixtures under server/tests/testdata (the real ones live in the private overlay,
# $CODEINTEL_PRIVATE_DIR/tests/rules has their tests)
# shellcheck disable=SC2086
docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules \
  -v "$HERE/server:/opt/rules:ro" $DISCOVERY_MOUNT -w /opt/rules --entrypoint python "$IMG" \
  -m unittest discover -s tests "$@" || rc=1
if [ $# -eq 0 ] && ls "$HERE"/server/tests/js/*.test.js >/dev/null 2>&1; then
  docker run --rm --network none -v "$HERE/server:/s:ro" -w /s "$NODE_IMG" \
    sh -c 'node --test tests/js/*.test.js > /tmp/js.log 2>&1; rc=$?; grep -E "^# (tests|pass|fail)|^not ok" /tmp/js.log; exit $rc' || rc=1
fi
if [ $# -eq 0 ]; then  # tests of the host scripts (rules-report.sh, open-page.sh, the runner): a visible SKIP, never a silent pass
  scripts="$HERE/server/tests/scripts/run.sh"
  if [ ! -f "$scripts" ]; then
    echo "SKIP: тести скриптів — немає $scripts"
  elif ! docker image inspect "$IMG" >/dev/null 2>&1; then
    echo "SKIP: тести скриптів — немає образу $IMG (він потрібен як база)"
  else
    sh "$scripts" || rc=1
  fi
fi
exit $rc
