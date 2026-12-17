#!/bin/sh
# Regression for the blocker of a460b5c: the owner key must not reach the log of the reverse proxy in front of the service.
#
# A real Caddy (the image dev-proxy uses, local only: nothing is pulled) stands in front of an upstream that is DOWN, which is
# the case that made Caddy print the whole request in its error log.  Then:
#   1. CONTROL: a request with the key in a custom header (what the first version of bin/open-page.sh did) shows the key in
#      the Caddy log in the clear, so the check below is not vacuous;
#   2. `bin/open-page.sh rules --owner` runs against that Caddy; its Caddy log must not contain the key, and the request
#      line of the ticket POST must show `"Authorization":["REDACTED"]`.
# The keys are random per run, live only in a throw-away overlay and in the process environment of the containers, and are
# never printed.  Exit code: 0 pass, 1 fail, 0 with a visible SKIP when docker or the caddy image is missing.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
RULES="$(cd "$HERE/../../.." && pwd)"
OVERLAY="${RULES_OVERLAY_DIR:-$(cd "$RULES/../.." && pwd)}"  # overridable to try an older bin/ (the script must fail on it)
CADDY_IMG="${RULES_CADDY_IMAGE:-caddy:2.11.4-alpine}"
CLIENT_IMG="codeintel-rules-scripts-test:0.1.0"
BASE="${RULES_TEST_IMAGE:-codeintel-rules:0.1.0}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$CADDY_IMG" >/dev/null 2>&1; then
  echo "SKIP: caddy-redaction — немає docker або локального образу $CADDY_IMG (RULES_CADDY_IMAGE)"; exit 0
fi
docker image inspect "$CLIENT_IMG" >/dev/null 2>&1 || docker build -q -t "$CLIENT_IMG" "$HERE" >/dev/null
NET="codeintel-rules-caddy-test-net"; CADDY="codeintel-rules-caddy-test"
TMP="$(mktemp -d)"
rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
KEY="caddy-test-owner-$(rand)"; AGENT="caddy-test-agent-$(rand)"; CONTROL="caddy-test-control-$(rand)"
drop() { docker rm -f "$CADDY" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; }
cleanup() { drop; rm -rf "$TMP"; }
trap cleanup EXIT INT TERM
drop
mkdir -p "$TMP/ov/services/rules" "$TMP/shim"
cp -R "$OVERLAY/bin" "$TMP/ov/bin"
umask 077
printf 'CODEINTEL_PROXY_TOKEN=%s\nCODEINTEL_OWNER_TOKEN=%s\n' "$AGENT" "$KEY" > "$TMP/ov/secrets.env"
umask 022
printf '#!/bin/sh\nexit 0\n' > "$TMP/shim/open"; chmod +x "$TMP/shim/open"
# the upstream (127.0.0.1:9) is down: every proxied request ends in Caddy's dial error, which logs the request
cat > "$TMP/Caddyfile" <<'EOF'
{
	admin off
}
:8080 {
	log {
		output stderr
	}
	reverse_proxy 127.0.0.1:9
}
EOF
docker network create "$NET" >/dev/null
docker run -d --rm --name "$CADDY" --network "$NET" -v "$TMP/Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" >/dev/null
client() {  # a container on the same network: curl and jq, bash and git come from the scripts-test image
  entry="$1"; shift
  docker run --rm --network "$NET" -e PATH="/shim:/usr/local/bin:/usr/bin:/bin" -e HOME=/tmp -e CODEINTEL_DIR=/overlay \
    -e RULES_URL="http://$CADDY:8080" -v "$TMP/ov:/overlay" -v "$TMP/shim:/shim:ro" --entrypoint "$entry" "$CLIENT_IMG" "$@" 2>/dev/null
}
ready=0
for _ in $(seq 1 50); do
  if docker run --rm --network "$NET" --entrypoint curl "$CLIENT_IMG" -s -o /dev/null --max-time 2 "http://$CADDY:8080/" 2>/dev/null; then ready=1; break; fi
  sleep 0.2  # a bounded readiness poll, not a pause in a test
done
[ "$ready" = 1 ] || { echo "FAIL: caddy-redaction — Caddy did not come up"; exit 1; }
fail=0
ok() { echo "ok: $1"; }
no() { echo "FAIL: $1"; fail=1; }

# 1. control: a custom header is printed in the clear (the reason the key moved to Authorization)
docker run --rm --network "$NET" --entrypoint curl "$CLIENT_IMG" -s -o /dev/null --max-time 5 -X POST -H "X-Codeintel-Owner: $CONTROL" "http://$CADDY:8080/api/owner-ticket" 2>/dev/null || true
docker run --rm --network "$NET" --entrypoint curl "$CLIENT_IMG" -s -o /dev/null --max-time 5 -X POST -H "Authorization: Bearer $CONTROL-bearer" "http://$CADDY:8080/api/owner-ticket" 2>/dev/null || true
docker logs "$CADDY" > "$TMP/control.log" 2>&1
if grep -qF -- "$CONTROL" "$TMP/control.log"; then ok "control: Caddy prints a custom header in its log in the clear (the check is not vacuous)"
else no "control: Caddy did not print the custom header, so this test would prove nothing"; fi
if grep -qF -- "$CONTROL-bearer" "$TMP/control.log"; then no "control: an Authorization header reached the Caddy log in the clear"
else ok "control: an Authorization: Bearer value is not in the Caddy log"; fi

# 2. the real script against this Caddy (it fails at the 502: nothing is behind it; that is the point)
client bash /overlay/bin/open-page.sh rules --owner >/dev/null || true
docker logs "$CADDY" > "$TMP/after.log" 2>&1
if grep -qF -- "$KEY" "$TMP/after.log"; then no "the owner key is in the Caddy log after open-page.sh rules --owner"
else ok "the owner key is not in the Caddy log after open-page.sh rules --owner"; fi
if grep -qF -- "$AGENT" "$TMP/after.log"; then no "the agent key is in the Caddy log"; else ok "the agent key is not in the Caddy log either"; fi
if grep '/api/owner-ticket' "$TMP/after.log" | grep -qF '"Authorization":["REDACTED"]'; then ok "the ticket request is in the log with Authorization REDACTED"
else no "the ticket request of open-page.sh is not in the Caddy log with Authorization REDACTED (was the request even sent?)"; fi
if [ "$(grep -c '/api/owner-ticket' "$TMP/after.log")" -gt "$(grep -c '/api/owner-ticket' "$TMP/control.log")" ]; then ok "the script's request really went through Caddy"
else no "the script's request did not reach Caddy"; fi
exit "$fail"
