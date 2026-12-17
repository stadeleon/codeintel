#!/bin/sh
# UI checks of the day-close screens: fixture server (worklog image) + Playwright chromium on one throw-away network.
#   WORKLOG_TEST_IMAGE=codeintel-worklog:dc-dev server/tests/ui/run-ui.sh      screenshots -> $OUT_DIR (default ./ui-shots)
# playwright-core is installed once into $PW_CACHE (default ./.pw-cache) by the Playwright image, exact version 1.55.0.
set -u
HERE="$(cd "$(dirname "$0")/../../.." && pwd)"      # services/worklog
IMG="${WORKLOG_TEST_IMAGE:-codeintel-worklog:0.1.0}"
PW_IMG="${WORKLOG_PW_IMAGE:-mcr.microsoft.com/playwright:v1.55.0-noble}"
OUT="${OUT_DIR:-$HERE/ui-shots}"; CACHE="${PW_CACHE:-$HERE/.pw-cache}"
"$HERE/server/tests/ui/check-ignore.sh" || exit 1
mkdir -p "$OUT" "$CACHE"
[ -d "$CACHE/node_modules/playwright-core" ] || docker run --rm -v "$CACHE:/pw" -w /pw "$PW_IMG" sh -c \
  'npm init -y >/dev/null && npm install --no-audit --no-fund --save-exact playwright-core@1.55.0 >/dev/null'
docker network create wl-ui >/dev/null 2>&1
docker rm -f wl-ui-server >/dev/null 2>&1
docker run -d --rm --name wl-ui-server --network wl-ui --network-alias wl -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/worklog \
  -v "$HERE/server:/opt/worklog:ro" -v "$HERE/../../examples/private/worklog/projects.yaml:/projects.yaml:ro" -w /opt/worklog --entrypoint python "$IMG" tests/ui/serve_fixture.py >/dev/null
docker run --rm --network wl-ui --entrypoint python "$IMG" -c "
import time, urllib.request
for _ in range(100):
    try:
        urllib.request.urlopen('http://wl:8813/healthz', timeout=1); break
    except Exception: time.sleep(0.2)
else: raise SystemExit('server did not start')" || { docker logs wl-ui-server; docker rm -f wl-ui-server >/dev/null; exit 1; }
docker run --rm --network wl-ui -e BASE_URL=http://wl:8813 -e OUT_DIR=/out -v "$CACHE/node_modules:/work/node_modules:ro" \
  -v "$HERE/server/tests/ui/shots.mjs:/work/shots.mjs:ro" -v "$OUT:/out" -w /work "$PW_IMG" node shots.mjs
rc=$?
docker rm -f wl-ui-server >/dev/null 2>&1
exit $rc
