#!/bin/sh
# Single sign-in end to end, on a REAL Caddy (the image dev-proxy uses; nothing is pulled) with the snippet that the REAL
# `install.sh render-site` writes, the portal code of THIS tree (mounted read-only into its image) and a fake upstream that
# stands in for worklog, rules and graph (tests/e2e/upstream.py). The checks are tests/e2e/checks.py; a second Caddy with
# the portal's forward_auth removed is the red control. Only the site addresses are rewritten (to :8080).
# Keys and the password are random per run, live only in a throw-away overlay and container environments, never printed.
# Exit code: 0 pass, 1 fail; 0 with a visible SKIP when docker or the images are missing. Nothing here touches the live
# codeintel-* containers or the live dev-proxy.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
SERVER="$(cd "$HERE/.." && pwd)"
CORE="${PORTAL_CORE_DIR:-$(cd "$SERVER/../../.." && pwd)}"
CADDY_IMG="${PORTAL_CADDY_IMAGE:-caddy:2.11.4-alpine@sha256:6aeddd44c3078b0f9a35206472a11420648a79c184603ef95957d0a20044cb2b}"
IMG="${PORTAL_TEST_IMAGE:-codeintel-portal:0.2.0}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$CADDY_IMG" >/dev/null 2>&1 || ! docker image inspect "$IMG" >/dev/null 2>&1; then
  echo "SKIP: caddy-sso — no docker or no local image $CADDY_IMG / $IMG"; exit 0
fi
rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
RUN="$(rand | cut -c1-8)"   # unique names: two runs at once do not remove each other's containers
NET="codeintel-portal-sso-$RUN"; CADDY="portal-sso-caddy-$RUN"; CONTROL="portal-sso-control-$RUN"
PORTAL="portal-sso-portal-$RUN"; UP="portal-sso-upstream-$RUN"
TMP="$(mktemp -d)"
AGENT="sso-agent-$(rand)"; OWNER="sso-owner-$(rand)"; PASSWORD="sso-pw-$(rand)"
drop() { docker rm -f "$CADDY" "$CONTROL" "$PORTAL" "$UP" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; }
cleanup() { drop; rm -rf "$TMP"; }
trap cleanup EXIT INT TERM

# ---- the real snippet, rendered by the real install.sh from a throw-away overlay ---------------------------------
mkdir -p "$TMP/ov"
cp -R "$CORE/bin" "$TMP/ov/bin"
cp "$CORE/install.sh" "$TMP/ov/install.sh"
umask 077
printf 'CODEINTEL_PROXY_TOKEN=%s\nCODEINTEL_OWNER_TOKEN=%s\n' "$AGENT" "$OWNER" > "$TMP/ov/secrets.env"
umask 022
CODEINTEL_DIR="$TMP/ov" bash "$TMP/ov/install.sh" render-site > "$TMP/site.txt" 2>/dev/null \
  || { echo "FAIL: caddy-sso — install.sh render-site did not run"; exit 1; }
fail=0
# caddy validate on the whole rendered snippet (both schemes, tls internal, the CEL expression of @sso)
if docker run --rm -v "$TMP/site.txt:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
  echo "ok: caddy validate accepts the whole rendered snippet"
else echo "FAIL: caddy validate rejects the rendered snippet"; fail=1; fi
# the global options of examples/dev-proxy/Caddyfile (the log filter that keeps X-Codeintel-Token out of every log)
awk 'f==0 && /^\{$/ {f=1; next} f==1 && /^\}$/ {f=2} f==1 {print}' "$CORE/examples/dev-proxy/Caddyfile" > "$TMP/global.txt"
grep -q 'request>headers>X-Codeintel-Token delete' "$TMP/global.txt" \
  || { echo "FAIL: caddy-sso — examples/dev-proxy/Caddyfile has no X-Codeintel-Token log filter"; exit 1; }
# the http sites of worklog, rules, graph, docs and the portal, on :8080 (docs has no upstream here: a dial error)
{ printf '{\n\tadmin off\n\tauto_https off\n'; cat "$TMP/global.txt"; printf '}\n'
  awk '/^http:\/\/(worklog|rules|graph|docs)\.codeintel\.localhost \{|^http:\/\/codeintel\.localhost \{/ {on=1; sub(/ \{$/, ":8080 {")} on {print} on && /^\}/ {on=0}' "$TMP/site.txt"
} > "$TMP/Caddyfile"
[ "$(grep -c ':8080 {' "$TMP/Caddyfile")" = 5 ] || { echo "FAIL: caddy-sso — expected 5 http sites in the snippet"; exit 1; }
# control: the same, without the portal's forward_auth blocks (the rules owner forward_auth stays)
awk '/^\t\tforward_auth codeintel-portal/ {skip=1} skip {if ($0 ~ /^\t\t}$/) skip=0; next} {print}' "$TMP/Caddyfile" > "$TMP/Caddyfile.control"
cmp -s "$TMP/Caddyfile" "$TMP/Caddyfile.control" && { echo "FAIL: caddy-sso — no portal forward_auth in the snippet"; exit 1; }
# the snippet's own shape: agents never depend on the portal, graph/docs/serena have no cookie path
for h in docs serena graph; do
  if awk -v h="$h" '$0 ~ "^(http|https)://" h "\\.codeintel\\.localhost \\{" {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" | grep -qi 'cookie\|forward_auth'; then
    echo "FAIL: $h has a cookie or forward_auth path"; fail=1
  else echo "ok: $h stays header-only"; fi
done
if awk '/^http:\/\/worklog\.codeintel\.localhost \{/ {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" \
   | awk '/@allowed expression/ {a=NR} /@sso expression/ {s=NR} END {exit !(a && s && a < s)}'; then
  echo "ok: the agent header (@allowed) is matched before the portal branch (@sso)"
else echo "FAIL: @sso is not after @allowed"; fail=1; fi
# every proxying block of the snippet buffers the request body (install.sh proxy_tail): the agents' branch had the same
# truncation, and on it Caddy logs the agent's own X-Codeintel-Token (3 of 13000 POSTs without, 0 of 17000 with)
rp="$(grep -c 'reverse_proxy ' "$TMP/site.txt")"; rb="$(grep -c 'request_buffers 64KiB' "$TMP/site.txt")"
if [ "$rp" -gt 0 ] && [ "$rp" = "$rb" ]; then echo "ok: all $rp reverse_proxy blocks buffer the request body"
else echo "FAIL: $rp reverse_proxy blocks, $rb with request_buffers"; fail=1; fi
# the race this guards is probabilistic (7 of 2000 POSTs without the buffer), so it is checked by shape, not by load
for h in worklog rules; do
  if awk -v h="$h" '$0 ~ "^(http|https)://" h "\\.codeintel\\.localhost \\{" {on=1} on {print} on && /^\}/ {on=0}' "$TMP/site.txt" \
     | awk '/handle @sso/ {s=1} s && /request_buffers [0-9]/ {b++} s && /^\t}$/ {s=0} END {exit !(b == 2)}'; then
    echo "ok: $h @sso buffers the request body before proxying (both schemes)"
  else echo "FAIL: $h @sso has no request_buffers"; fail=1; fi
done

# ---- containers -----------------------------------------------------------------------------------------------
drop
docker network create "$NET" >/dev/null
docker run -d --name "$UP" --network "$NET" --network-alias codeintel-worklog --network-alias codeintel-rules \
  --network-alias codeintel-graph --read-only -e AGENT="$AGENT" -e OWNER="$OWNER" -v "$HERE/e2e:/e2e:ro" --entrypoint python "$IMG" /e2e/upstream.py >/dev/null
docker run -d --name "$PORTAL" --network "$NET" --network-alias codeintel-portal --user 10004:10004 --read-only --tmpfs /tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -e CODEINTEL_PROXY_TOKEN="$AGENT" -e CODEINTEL_PORTAL_PASSWORD="$PASSWORD" -e CODEINTEL_OWNER_TOKEN="$OWNER" \
  -e PORTAL_REGISTRY=/nonexistent.yaml -v "$SERVER:/opt/portal:ro" -w /opt/portal --entrypoint python "$IMG" /opt/portal/app.py >/dev/null
docker run -d --name "$CADDY" --network "$NET" -v "$TMP/Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" >/dev/null
docker run -d --name "$CONTROL" --network "$NET" -v "$TMP/Caddyfile.control:/etc/caddy/Caddyfile:ro" "$CADDY_IMG" >/dev/null

# readiness: a bounded poll of a STATE, not a pause: through each Caddy the portal answers /healthz 200 AND every fake
# upstream port answers the agent header with 200 (one container polls until all of it holds, or gives up after 60 s)
probe='import http.client,os,sys,time
def up(caddy, host, path, hdr):
    try:
        c=http.client.HTTPConnection(caddy,8080,timeout=2); c.request("GET",path,headers={"Host":host+":8080",**hdr})
        r=c.getresponse(); r.read(); return r.status==200
    except Exception: return False
a={"X-Codeintel-Token":os.environ["AGENT"]}
want=[(cd,"codeintel.localhost","/healthz",{}) for cd in sys.argv[1:]]+[(cd,h+".codeintel.localhost","/x",a) for cd in sys.argv[1:] for h in ("worklog","rules","graph")]
end=time.monotonic()+60
while time.monotonic()<end:
    if all(up(*w) for w in want): sys.exit(0)
    time.sleep(0.3)
sys.exit(1)'
ready=0
docker run --rm --network "$NET" -e AGENT="$AGENT" --entrypoint python "$IMG" -c "$probe" "$CADDY" "$CONTROL" >/dev/null 2>&1 && ready=1
[ "$ready" = 1 ] || { echo "FAIL: caddy-sso — the portal did not come up behind Caddy"; docker logs --tail 20 "$PORTAL" 2>&1 | sed 's/^/    /'; exit 1; }
LOGSKIP="$(docker logs "$CADDY" 2>&1 | wc -l | tr -d ' ')"

docker run --rm --network "$NET" -e CADDY="$CADDY" -e CONTROL="$CONTROL" -e AGENT="$AGENT" -e PASSWORD="$PASSWORD" \
  -e OWNER="$OWNER" -v "$HERE/e2e:/e2e:ro" --entrypoint python "$IMG" /e2e/checks.py || fail=1

# a dial error on purpose (docs has no upstream here), with the agent key and a probe header: Caddy logs the request
# headers of such an error; the log filter of examples/dev-proxy must drop the key and keep the probe
PROBE="probe-$(rand)"
dial='import http.client,os,sys
c=http.client.HTTPConnection(sys.argv[1],8080,timeout=10)
c.request("POST","/mcp",body="{}",headers={"Host":"docs.codeintel.localhost:8080","Content-Type":"application/json","X-Codeintel-Token":os.environ["AGENT"],"X-Other-Probe":os.environ["PROBE"]})
print(c.getresponse().status)'
code="$(docker run --rm --network "$NET" -e AGENT="$AGENT" -e PROBE="$PROBE" --entrypoint python "$IMG" -c "$dial" "$CADDY" 2>/dev/null)"
docker logs "$CADDY" > "$TMP/caddy.log" 2>&1
if [ "$code" = 502 ] && grep -F "$PROBE" "$TMP/caddy.log" | grep -q '"msg":"dial tcp'; then
  echo "ok: a dial error was logged with the request headers (the probe header is there)"
else echo "FAIL: no dial-error entry with the probe header (HTTP $code): the log check below would prove nothing"; fail=1; fi
if grep -F "$PROBE" "$TMP/caddy.log" | grep -qi 'x-codeintel-token'; then
  echo "FAIL: the dial-error entry still has an X-Codeintel-Token header"; fail=1
else echo "ok: the dial-error entry has no X-Codeintel-Token header (log filter of examples/dev-proxy)"; fi
# the whole Caddy log, readiness included: with the filter no key is written even while upstreams start
if grep -qF -e "$AGENT" -e "$PASSWORD" -e "$OWNER" "$TMP/caddy.log"; then
  echo "FAIL: a key or the password is in the Caddy log"; fail=1
else echo "ok: no key and no password anywhere in the Caddy log"; fi
: > "$TMP/caddy.log"
if [ "$fail" != 0 ]; then   # what Caddy and the upstream said, secrets masked
  echo "--- Caddy log after readiness (secrets masked)"
  docker logs "$CADDY" 2>&1 | tail -n +$((LOGSKIP + 1)) | sed -e "s/$AGENT/<agent>/g" -e "s/$PASSWORD/<password>/g" -e "s/$OWNER/<owner>/g" | tail -20 | cut -c1-1500
  echo "--- upstream log"; docker logs "$UP" 2>&1 | tail -10
fi
if docker logs "$PORTAL" 2>&1 | grep -qF -e "$AGENT" -e "$PASSWORD" -e "$OWNER"; then
  echo "FAIL: a key or the password is in the portal log"; fail=1
else echo "ok: no key and no password in the portal log"; fi
exit "$fail"
