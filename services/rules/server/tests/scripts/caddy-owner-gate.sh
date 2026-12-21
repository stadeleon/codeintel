#!/bin/sh
# The owner gate of the dev-proxy snippet, on a REAL Caddy in front of the REAL service (DESIGN 14.3, PLAN task T3).
#
# What is under test: `install.sh render-site` (the snippet for host `rules`, both schemes) behind a throw-away Caddy
# (the image dev-proxy uses; nothing is pulled), with the service code of THIS tree (mounted read-only into the service
# image) behind it.  The snippet is the real rendered text; only its site address is rewritten so that it listens on :8080.
#
#   1. no credential                                   -> 403 at Caddy
#   2. a FORGED codeintel_owner cookie                 -> 403, and the service saw only /_auth/owner (its access log)
#   3. a real owner session (ticket -> /api/owner-login) opens the pages and saves settings, with NO agent cookie
#   4. the same session on /mcp                        -> 403
#   5. MCP with the agent header over http             -> initialize 200
#   6. a STOLEN ticket: the thief redeems first and gets no codeintel_token; the owner's second redemption says «used»
#      and the thief's session is revoked
#   7. a client X-Forwarded-Proto: https on the http site does not make the cookie Secure
#   8. the snippet has no branch that lets a non-empty codeintel_owner pass by itself; both schemes have the same body
#   9. `caddy validate` accepts the rendered rules sites
#   C. RED CONTROL: the same snippet without its forward_auth block lets the forged cookie through (so 2 can fail)
# The keys are random per run, live only in a throw-away overlay and in container environments, and are never printed.
# Exit code: 0 pass, 1 fail, 0 with a visible SKIP when docker or the images are missing.  Nothing here touches the live
# codeintel-* containers or the live dev-proxy.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
SERVER="$(cd "$HERE/../.." && pwd)"
RULES="$(cd "$SERVER/.." && pwd)"
OVERLAY="${RULES_OVERLAY_DIR:-$(cd "$RULES/../.." && pwd)}"
CADDY_IMG="${RULES_CADDY_IMAGE:-caddy:2.11.4-alpine}"
CLIENT_IMG="codeintel-rules-scripts-test:0.3.0"
BASE="${RULES_TEST_IMAGE:-codeintel-rules:0.2.0}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$CADDY_IMG" >/dev/null 2>&1 || ! docker image inspect "$BASE" >/dev/null 2>&1; then
  echo "SKIP: caddy-owner-gate — немає docker або локальних образів $CADDY_IMG / $BASE"; exit 0
fi
docker image inspect "$CLIENT_IMG" >/dev/null 2>&1 || docker build -q -t "$CLIENT_IMG" "$HERE" >/dev/null
NET="codeintel-rules-gate-test-net"; CADDY="codeintel-rules-gate-caddy"; CONTROL="codeintel-rules-gate-caddy-control"
SVC="codeintel-rules-gate-svc"; CLI="codeintel-rules-gate-client"
TMP="$(mktemp -d)"
rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
AGENT="gate-test-agent-$(rand)"; OWNER="gate-test-owner-$(rand)"
drop() { docker rm -f "$CADDY" "$CONTROL" "$SVC" "$CLI" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; }
cleanup() { drop; rm -rf "$TMP"; }
trap cleanup EXIT INT TERM
drop
fail=0
ok() { echo "ok: $1"; }
no() { echo "FAIL: $1"; fail=1; }

# ---- the real snippet, rendered by the real install.sh from a throw-away overlay ---------------------------------
mkdir -p "$TMP/ov"
cp -R "$OVERLAY/bin" "$TMP/ov/bin"
cp "$OVERLAY/install.sh" "$TMP/ov/install.sh"
umask 077
printf 'CODEINTEL_PROXY_TOKEN=%s\nCODEINTEL_OWNER_TOKEN=%s\n' "$AGENT" "$OWNER" > "$TMP/ov/secrets.env"
umask 022
CODEINTEL_DIR="$TMP/ov" bash "$TMP/ov/install.sh" render-site > "$TMP/site.txt" 2>/dev/null || { echo "FAIL: install.sh render-site did not run"; exit 1; }
# the two `rules` sites (http and https), verbatim
awk '/^(http|https):\/\/rules\.codeintel\.localhost \{/ {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" > "$TMP/rules-sites.caddy"
awk '/^http:\/\/rules\.codeintel\.localhost \{/ {on=1; next} on && /^\}/ {on=0} on {print}' "$TMP/rules-sites.caddy" > "$TMP/body-http.txt"
awk '/^https:\/\/rules\.codeintel\.localhost \{/ {on=1; next} on && /^\}/ {on=0} on && !/^\ttls internal$/ {print}' "$TMP/rules-sites.caddy" > "$TMP/body-https.txt"
[ -s "$TMP/body-http.txt" ] && [ -s "$TMP/body-https.txt" ] || { echo "FAIL: the rendered snippet has no rules sites (the renderer changed?)"; exit 1; }

# a runnable Caddyfile: the http body on :8080 (explicit hostname kept), and the same minus its forward_auth block (control)
{ printf '{\n\tadmin off\n\tauto_https off\n}\nhttp://rules.codeintel.localhost:8080 {\n'; cat "$TMP/body-http.txt"; printf '}\n'; } > "$TMP/Caddyfile"
awk '/^\t\tforward_auth / {skip=1} skip {if ($0 ~ /^\t\t}$/) skip=0; next} {print}' "$TMP/Caddyfile" > "$TMP/Caddyfile.control"
if cmp -s "$TMP/Caddyfile" "$TMP/Caddyfile.control"; then echo "FAIL: the control could not be built: no forward_auth block found in the snippet"; exit 1; fi

# ---- service (this tree's code) + two Caddies + a client ----------------------------------------------------------
mkdir -p "$TMP/mappings" "$TMP/catalogue"
# a real catalogue repository (the fixture tree of the suite, committed) so that saving settings pins a version
cp -R "$SERVER/tests/testdata/catalogue/5a0d2d7/." "$TMP/catalogue/"
git -C "$TMP/catalogue" init -q -b main
git -C "$TMP/catalogue" add -A
git -C "$TMP/catalogue" -c user.name=gate -c user.email=gate@localhost commit -q -m catalogue
CATSHA="$(git -C "$TMP/catalogue" rev-parse HEAD)"
cat > "$TMP/registry.yaml" <<'EOF'
version: 1
projects:
  sample:
    title: Sample
    repo_path: /nowhere/Sample
    branch: dev
    graph:
      services:
        - {name: server, indexer: scip-python}
EOF
cat > "$TMP/serve.py" <<'EOF'
# the service entry with the uvicorn access log ON (main.py turns it off): the test reads which paths reached the service
import uvicorn
import main
_run = uvicorn.run
uvicorn.run = lambda *a, **k: _run(*a, **{**k, "access_log": True})
main.main()
EOF
docker network create "$NET" >/dev/null
docker run -d --name "$SVC" --network "$NET" --network-alias codeintel-rules --user 10003:10003 --read-only --tmpfs /tmp \
  --tmpfs /data:uid=10003,gid=10003 -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/opt/rules \
  -e CODEINTEL_PROXY_TOKEN="$AGENT" -e CODEINTEL_OWNER_TOKEN="$OWNER" -e RULES_CONFIG=/rules.yaml -e RULES_REGISTRY=/registry.yaml \
  -e RULES_MAPPINGS_DIR=/mappings -e RULES_CATALOGUE_DIR=/catalogue -e RULES_REPOS_DIR=/repos -e RULES_DATA=/data \
  -v "$SERVER:/opt/rules:ro" -v "$OVERLAY/examples/private/rules/rules.yaml:/rules.yaml:ro" -v "$TMP/registry.yaml:/registry.yaml:ro" \
  -v "$TMP/mappings:/mappings:ro" -v "$TMP/catalogue:/catalogue:ro" -v "$TMP/serve.py:/serve.py:ro" \
  -v "$RULES/discovery:/discovery:ro" -v "$OVERLAY/secret-excludes.txt:/codeintel/secret-excludes.txt:ro" \
  -v "$OVERLAY/examples/private/worklog/projects.yaml:/codeintel/worklog-projects.yaml:ro" \
  --entrypoint python "$BASE" /serve.py >/dev/null
docker run -d --name "$CADDY" --network "$NET" -v "$TMP/Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" >/dev/null
docker run -d --name "$CONTROL" --network "$NET" -v "$TMP/Caddyfile.control:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" >/dev/null
docker run -d --name "$CLI" --network "$NET" -e AGENT="$AGENT" -e OWNER="$OWNER" --entrypoint sleep "$CLIENT_IMG" 3600 >/dev/null

HOSTH="Host: rules.codeintel.localhost"
cx() { docker exec -i "$CLI" "$@"; }
# one request through a Caddy: prints "<status>" and leaves headers/body in /tmp of the client (h.txt, b.txt)
req() {  # <caddy> <method> <path> [curl args...]
  _c="$1"; _m="$2"; _p="$3"; shift 3
  cx curl -s -o /tmp/b.txt -D /tmp/h.txt -w '%{http_code}' --max-time 10 -X "$_m" -H "$HOSTH" "$@" "http://$_c:8080$_p" 2>/dev/null || true
}
hdrs() { cx cat /tmp/h.txt; }
body() { cx cat /tmp/b.txt; }
cookie_of() { hdrs | tr -d '\r' | sed -n 's/^[Ss]et-[Cc]ookie: \([^=]*\)=\([^;]*\);.*/\1=\2/p' | grep "^$1=" | head -1 | cut -d= -f2; }

ready=0
for _ in $(seq 1 100); do
  [ "$(req "$CADDY" GET /healthz -H "X-Codeintel-Token: $AGENT")" = 200 ] && { ready=1; break; }
  sleep 0.3  # a bounded readiness poll, not a pause in a test
done
[ "$ready" = 1 ] || { echo "FAIL: caddy-owner-gate — the service did not come up behind Caddy"; docker logs --tail 15 "$SVC" 2>&1 | sed 's/^/    /'; exit 1; }
LOGSKIP="$(docker logs "$CADDY" 2>&1 | wc -l | tr -d " ")"
[ "$(req "$CONTROL" GET /healthz -H "X-Codeintel-Token: $AGENT")" = 200 ] || { echo "FAIL: caddy-owner-gate — the control Caddy is not ready"; exit 1; }

# 9. caddy validate on the real rendered sites (both schemes) and on the runnable one
for f in rules-sites.caddy Caddyfile; do
  if docker run --rm -v "$TMP/$f:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    ok "9. caddy validate accepts $f"
  else no "9. caddy validate rejects $f"; fi
done

# 1. nothing
c="$(req "$CADDY" GET /api/projects)"; [ "$c" = 403 ] && ok "1. no credential -> 403" || no "1. no credential -> $c"
c="$(req "$CADDY" GET /api/projects -H 'Cookie: codeintel_owner=')"; [ "$c" = 403 ] && ok "1. an EMPTY owner cookie -> 403" || no "1. an empty owner cookie -> $c"

# 2. forged owner cookie: refused, and the service saw the gate check only
PROBE="forged-$(rand)"
c="$(req "$CADDY" GET "/api/projects?probe=$PROBE" -H 'Cookie: codeintel_owner=forged-session-id')"
[ "$c" = 403 ] && ok "2. a forged codeintel_owner cookie -> 403 at Caddy" || no "2. a forged owner cookie -> $c"
c="$(req "$CADDY" PUT "/api/projects/sample/settings?probe=$PROBE" -H 'Cookie: codeintel_owner=forged-session-id' -H 'Content-Type: application/json' --data '{}')"
[ "$c" = 403 ] && ok "2. the forged cookie cannot save settings either -> 403" || no "2. forged cookie on PUT settings -> $c"
if body | grep -q "open-page.sh rules --owner"; then ok "2. the 403 for a stale owner cookie (through forward_auth) tells the owner to run open-page.sh rules --owner"; else no "2. the stale-cookie 403 has no open-page.sh hint"; fi
if body | grep -qF -e "$OWNER" -e "$AGENT" -e forged-session-id; then no "2. the stale-cookie 403 leaks a key or the cookie value"; else ok "2. the stale-cookie 403 leaks nothing"; fi
docker logs "$SVC" > "$TMP/svc.log" 2>&1 || true
if grep -q '/_auth/owner' "$TMP/svc.log"; then ok "2. the service was asked at /_auth/owner (forward_auth is in the road)"; else no "2. the service log has no /_auth/owner request"; fi
if grep "$PROBE" "$TMP/svc.log" | grep -qv "\"GET /_auth/owner"; then no "2. a forged-cookie request reached a service route (the probe is in its access log)"; else ok "2. no forged-cookie request reached a service route"; fi

c="$(req "$CADDY" POST /api/catalogue/import -H "X-Codeintel-Token: $AGENT" -H 'Content-Type: application/json' --data "{\"sha\":\"$CATSHA\",\"dirty\":false}")"
[ "$c" = 200 ] && ok "3. the catalogue is imported (settings can be pinned)" || { no "3. the catalogue import -> $c"; body | head -c 300; }
# 3. a real owner session
T="$(cx sh -c 'curl -s --max-time 10 -X POST -H "Host: rules.codeintel.localhost" -H "Authorization: Bearer $OWNER" http://'"$CADDY"':8080/api/owner-ticket' | jq -r .ticket)"
[ -n "$T" ] && [ "$T" != null ] && ok "3. the owner key gets a ticket through Caddy (@open)" || { no "3. no ticket"; T=none; }
c="$(req "$CADDY" POST /api/owner-login -H 'Content-Type: application/json' --data "{\"ticket\":\"$T\"}")"
SID="$(cookie_of codeintel_owner)"
[ "$c" = 200 ] && [ -n "$SID" ] && ok "3. POST /api/owner-login redeems the ticket and sets codeintel_owner" || no "3. owner-login -> $c, cookie '${SID:+set}'"
if hdrs | grep -qi 'codeintel_token'; then no "3. the owner login set a codeintel_token cookie"; else ok "3. the owner login sets NO agent cookie"; fi
OWNERH="Cookie: codeintel_owner=$SID"
for p in /api/projects /api/session /; do
  c="$(req "$CADDY" GET "$p" -H "$OWNERH")"; [ "$c" = 200 ] && ok "3. GET $p with the owner session only -> 200" || no "3. GET $p with the owner session -> $c"
done
[ "$(req "$CADDY" GET /api/session -H "$OWNERH")" = 200 ] && body | jq -e '.owner == true' >/dev/null && ok "3. /api/session says owner" || no "3. /api/session does not say owner"
SETTINGS='{"profile":"none","approaches":[],"facets":[],"dims":{},"level":"strict"}'
c="$(req "$CADDY" PUT /api/projects/sample/settings -H "$OWNERH" -H 'Content-Type: application/json' --data "$SETTINGS")"
[ "$c" = 200 ] && ok "3. the owner session saves settings through Caddy -> 200" || { no "3. PUT settings with the owner session -> $c"; body | head -c 300; }
c="$(req "$CADDY" GET /api/projects/sample/settings -H "$OWNERH")"
[ "$c" = 200 ] && body | jq -e '.level == "strict"' >/dev/null && ok "3. the saved settings read back" || no "3. the saved settings did not read back"

# 4. the owner session never opens /mcp
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"gate-test","version":"0"}}}'
MCPH="Content-Type: application/json"; ACC="Accept: application/json, text/event-stream"
c="$(req "$CADDY" POST /mcp -H "$OWNERH" -H "$MCPH" -H "$ACC" --data "$INIT")"
[ "$c" = 403 ] && ok "4. an owner session on /mcp -> 403" || no "4. an owner session on /mcp -> $c"
c="$(req "$CADDY" POST /mcp/ -H "$OWNERH" -H "$MCPH" -H "$ACC" --data "$INIT")"
[ "$c" = 403 ] && ok "4. an owner session on /mcp/ -> 403" || no "4. an owner session on /mcp/ -> $c"

# 5. MCP with the agent key header, over http
c="$(req "$CADDY" POST /mcp -H "X-Codeintel-Token: $AGENT" -H "$MCPH" -H "$ACC" --data "$INIT")"
[ "$c" = 200 ] && ok "5. MCP initialize with X-Codeintel-Token over http -> 200" || no "5. MCP initialize with the agent header -> $c"

# 6. a stolen ticket
T="$(cx sh -c 'curl -s --max-time 10 -X POST -H "Host: rules.codeintel.localhost" -H "Authorization: Bearer $OWNER" http://'"$CADDY"':8080/api/owner-ticket' | jq -r .ticket)"
c="$(req "$CADDY" POST /api/owner-login -H 'Content-Type: application/json' --data "{\"ticket\":\"$T\"}")"
THIEF="$(cookie_of codeintel_owner)"
[ "$c" = 200 ] && [ -n "$THIEF" ] && ok "6. the thief redeems the ticket first and gets a session" || no "6. the thief's redemption -> $c"
if hdrs | grep -qi 'codeintel_token'; then no "6. the thief received a codeintel_token cookie"; else ok "6. the thief receives NO agent key cookie"; fi
c="$(req "$CADDY" GET /api/projects -H "Cookie: codeintel_owner=$THIEF")"
[ "$c" = 200 ] && ok "6. the thief's session works on this host (as before)" || no "6. the thief's session -> $c"
# the owner session is a credential of the `rules` host only: no other site of the snippet mentions codeintel_owner, and
# the sites without a browser page accept the agent key header alone (a cookie, any cookie, cannot pass there).
# (A request with another Host header to THIS Caddy proves nothing: it has no other site, and the owner session is valid here.)
if awk '/^(http|https):\/\/[a-z]+\.codeintel\.localhost \{/ {site=$1} /codeintel_owner/ && site !~ /\/\/rules\./ {bad=1} END {exit !bad}' "$TMP/site.txt"; then no "6. a site other than rules mentions codeintel_owner"
else ok "6. no other site of the snippet knows the owner cookie"; fi
for h in docs serena graph; do
  if awk -v h="$h" '$0 ~ "^(http|https)://" h "\\.codeintel\\.localhost \\{" {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" | grep -q 'not header X-Codeintel-Token' \
     && ! awk -v h="$h" '$0 ~ "^(http|https)://" h "\\.codeintel\\.localhost \\{" {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" | grep -qi 'cookie'; then ok "6. $h accepts the agent key header only (no cookie of any kind)"
  else no "6. $h does not require the agent key header alone"; fi
done
c="$(req "$CADDY" POST /api/owner-login -H 'Content-Type: application/json' --data "{\"ticket\":\"$T\"}")"
if [ "$c" = 403 ] && body | grep -q 'використано'; then ok "6. the owner's second redemption -> 403 «квиток уже використано»"; else no "6. the owner's second redemption -> $c"; fi
c="$(req "$CADDY" GET /api/projects -H "Cookie: codeintel_owner=$THIEF")"
[ "$c" = 403 ] && ok "6. the thief's session is revoked: 403 on everything" || no "6. the thief's session survived the owner's attempt -> $c"

# 7. a client X-Forwarded-Proto does not make the cookie Secure (Caddy overwrites it; the site is http)
T="$(cx sh -c 'curl -s --max-time 10 -X POST -H "Host: rules.codeintel.localhost" -H "Authorization: Bearer $OWNER" http://'"$CADDY"':8080/api/owner-ticket' | jq -r .ticket)"
c="$(req "$CADDY" POST /api/owner-login -H 'Content-Type: application/json' -H 'X-Forwarded-Proto: https' --data "{\"ticket\":\"$T\"}")"
if [ "$c" = 200 ] && hdrs | tr -d '\r' | grep -i '^set-cookie: codeintel_owner=' | grep -qi ';[[:space:]]*secure'; then no "7. a client X-Forwarded-Proto: https made the cookie Secure"
elif [ "$c" = 200 ]; then ok "7. a client X-Forwarded-Proto: https on the http site does not set Secure"
else no "7. the login with a forged X-Forwarded-Proto -> $c"; fi

# 8. the snippet itself
if grep -E '^\t@allowed' "$TMP/body-http.txt" | grep -q 'codeintel_owner'; then no "8. @allowed mentions codeintel_owner (a cookie alone could pass)"
else ok "8. @allowed compares the agent key only (no owner cookie in it)"; fi
if grep -q 'forward_auth' "$TMP/body-http.txt" && grep -q 'uri /_auth/owner' "$TMP/body-http.txt"; then ok "8. the owner branch asks the service (forward_auth uri /_auth/owner)"
else no "8. no forward_auth to /_auth/owner in the snippet"; fi
# every handle that reverse-proxies without the agent comparison must come after forward_auth: the only proxying handles are
# @open, @allowed, @owner (forward_auth to the service) and @sso (forward_auth to the portal, services/portal); the last
# handle answers 403
if awk '/^\thandle/ {n++; name=$2} /reverse_proxy/ {print name}' "$TMP/body-http.txt" | sort -u | tr '\n' ' ' | grep -qx '@allowed @open @owner @sso '; then ok "8. only @open, @allowed, @owner and @sso reach the service"
else no "8. an unexpected handle proxies to the service"; fi
if awk '/^\thandle @sso/ {on=1} on && /forward_auth codeintel-portal:8815/ {fa=NR} on && /uri \/auth$/ {u=NR} on && /reverse_proxy/ {rp=NR; exit} END {exit !(fa && u && rp && fa < rp)}' "$TMP/body-http.txt"; then
  ok "8. @sso asks the portal (forward_auth uri /auth) before it proxies"
else no "8. @sso proxies without the portal's forward_auth"; fi
# the owner and session matchers test the Cookie HEADER: in a Caddy CEL expression `{cookie.x} != ""` is true when the
# cookie is absent (measured on 2.11.4), which used to send every request without credentials to /_auth/owner
if grep -q '{cookie\.[a-z_]*} != ""' "$TMP/body-http.txt"; then no "8. a matcher compares {cookie.x} with \"\" (true for an absent cookie)"
else ok "8. no matcher relies on {cookie.x} != \"\""; fi
# a request without any owner cookie no longer reaches the service's owner check (its access log shows the probe path)
NPROBE="noowner-$(rand)"
req "$CADDY" GET "/api/projects?probe=$NPROBE" >/dev/null
docker logs "$SVC" > "$TMP/svc3.log" 2>&1 || true
if grep -q "_auth/owner.*$NPROBE\|$NPROBE" "$TMP/svc3.log"; then no "8. a request without credentials reached the service (owner check or route)"
else ok "8. a request without credentials stops at Caddy (403), not at the service's owner check"; fi
if grep -q 'not path /mcp /mcp/\*' "$TMP/body-http.txt"; then ok "8. @owner excludes /mcp"; else no "8. @owner does not exclude /mcp"; fi
if cmp -s "$TMP/body-http.txt" "$TMP/body-https.txt"; then ok "8. the http and https sites have the same body"; else no "8. the http and https bodies differ"; fi
if grep -F -e "$AGENT" -e "$OWNER" "$TMP/site.txt" | grep -q 'codeintel_owner'; then no "8. a key is compared with the owner cookie"; else ok "8. no key is compared with the owner cookie"; fi

# 10. the portal's owner endpoints (services/portal: logout revokes every owner session, the home page counts them):
#     on the public site Caddy answers 403 whatever the request carries; inside codeintel-net the owner key works and the
#     agent key does not; a revoke kills the owner session of a browser; owner sessions live 7 days
APROBE="portal-only-$(rand)"
for p in /api/owner-revoke /api/owner-sessions; do
  for how in "agent" "owner" "both" "none"; do
    case "$how" in
      agent) set -- -H "X-Codeintel-Token: $AGENT" ;;
      owner) set -- -H "Authorization: Bearer $OWNER" ;;
      both)  set -- -H "X-Codeintel-Token: $AGENT" -H "Authorization: Bearer $OWNER" ;;
      none)  set -- ;;
    esac
    m=GET; [ "$p" = /api/owner-revoke ] && m=POST
    c="$(cx sh -c 'curl -s -o /tmp/b.txt -w "%{http_code}" --max-time 10 -X '"$m"' -H "Host: rules.codeintel.localhost" "$@" "http://'"$CADDY"':8080'"$p"'?probe='"$APROBE"'"' _ "$@")"
    [ "$c" = 403 ] && ok "10. $m $p through Caddy with $how -> 403" || no "10. $m $p through Caddy with $how -> $c"
  done
done
docker logs "$SVC" > "$TMP/svc4.log" 2>&1 || true
if grep -q "$APROBE" "$TMP/svc4.log"; then no "10. a public request to the portal-only paths reached the service"
else ok "10. no public request to the portal-only paths reached the service"; fi
inside() {  # <method> <path> [curl args]: straight to the service inside the network, as the portal calls it
  _m="$1"; _p="$2"; shift 2
  cx curl -s -o /tmp/b.txt -w '%{http_code}' --max-time 10 -X "$_m" -H "Host: rules.codeintel.localhost" "$@" "http://codeintel-rules:8814$_p" 2>/dev/null || true
}
c="$(inside GET /api/owner-sessions -H "Authorization: Bearer $OWNER")"
n="$(body | jq -r '.sessions // empty')"
[ "$c" = 200 ] && [ -n "$n" ] && [ "$n" -ge 1 ] && ok "10. inside the network the owner key counts the owner sessions ($n)" || no "10. owner-sessions with the owner key -> $c ($n)"
if body | grep -q "$SID"; then no "10. the session count leaks a session id"; else ok "10. the count carries no session id"; fi
for hdr in "X-Codeintel-Token: $AGENT" "Authorization: Bearer $AGENT"; do
  c="$(inside POST /api/owner-revoke -H "$hdr")"
  [ "$c" = 403 ] && ok "10. inside the network the agent key cannot revoke (403)" || no "10. revoke with the agent key -> $c"
done
c="$(inside POST /api/owner-revoke)"; [ "$c" = 403 ] && ok "10. inside the network no credential cannot revoke (403)" || no "10. revoke with nothing -> $c"
[ "$(req "$CADDY" GET /api/session -H "$OWNERH")" = 200 ] && ok "10. the owner session from 3 is alive before the revoke" || no "10. the owner session from 3 died before the revoke"
c="$(inside POST /api/owner-revoke -H "Authorization: Bearer $OWNER")"
[ "$c" = 200 ] && body | jq -e '.revoked_sessions >= 1' >/dev/null && ok "10. the owner key revokes every owner session" || no "10. revoke with the owner key -> $c"
c="$(req "$CADDY" GET /api/projects -H "$OWNERH")"
[ "$c" = 403 ] && ok "10. after the revoke the browser's owner cookie opens nothing (403)" || no "10. the owner cookie survived the revoke -> $c"
T="$(cx sh -c 'curl -s --max-time 10 -X POST -H "Host: rules.codeintel.localhost" -H "Authorization: Bearer $OWNER" http://'"$CADDY"':8080/api/owner-ticket' | jq -r .ticket)"
req "$CADDY" POST /api/owner-login -H 'Content-Type: application/json' --data "{\"ticket\":\"$T\"}" >/dev/null
if hdrs | tr -d '\r' | grep -i '^set-cookie: codeintel_owner=' | grep -qi 'max-age=604800'; then ok "10. a new owner session lives 7 days (Max-Age=604800)"
else no "10. the owner cookie is not 7 days: $(hdrs | tr -d '\r' | grep -io 'max-age=[0-9]*' | head -1)"; fi

# C. red control: without forward_auth the forged cookie is proxied to the service (its own guard still says 403, so the
#    status is the same; what differs is that the request REACHES the service, which its access log shows)
CPROBE="control-$(rand)"
req "$CONTROL" GET "/api/session?probe=$CPROBE" -H 'Cookie: codeintel_owner=forged-session-id' >/dev/null
docker logs "$SVC" > "$TMP/svc2.log" 2>&1 || true
if grep "$CPROBE" "$TMP/svc2.log" | grep -qv "\"GET /_auth/owner"; then ok "C. control: without forward_auth a forged owner cookie is proxied to the service, so check 2 can fail"
else no "C. control: the snippet without forward_auth did not forward the forged request; check 2 would prove nothing"; fi
# (the readiness poll above runs while the service starts: Caddy then logs the failed dial with the request headers in the clear,
#  the agent header included; that is the reason caddy-redaction.sh exists, and it is not what is checked here)
docker logs "$CADDY" 2>&1 | tail -n +$((LOGSKIP + 1)) | grep -qF -e "$OWNER" -e "$AGENT" && no "the Caddy log contains a key" || ok "no key in the Caddy log after the service was ready"
exit "$fail"
