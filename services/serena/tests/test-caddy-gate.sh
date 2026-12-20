#!/bin/sh
# The sync gate in front of Serena, end to end, with the REAL caddy/Caddyfile and the sync image:
#   services/serena/run-tests.sh caddy
# Throw-away containers, all without network (one loopback shared through --network container:…): an upstream
# standing in for Serena on 127.0.0.1:9122 (socat + a tiny responder), Caddy as in compose (uid 65534, read-only, no caps but
# NET_BIND_SERVICE) and the gate in a throw-away volume. Unique names; everything is removed on exit.
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
SYNC_IMG="${SERENA_SYNC_TEST_IMAGE:-codeintel-serena-sync:3.5.2-gate-1}"
# the Caddy image of compose.yaml, digest included: the test runs what production runs
CADDY_IMG=$(sed -n 's/^ *image: \(caddy:[^ ]*\).*/\1/p' "$HERE/compose.yaml" | head -1)
ALPINE=alpine:3.24.3@sha256:be2656061b536c1883c4034790e21d0a09c5aaaf51968b89368a3c0371ea2c9a
ID="$$-$(date +%s)"; U="codeintel-gtest-up-$ID"; C="codeintel-gtest-caddy-$ID"; G="codeintel-gtest-gate-$ID"
VOL="codeintel-gtest-vol-$ID"
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { what=$1; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }
cleanup() { docker rm -f "$C" "$G" "$U" >/dev/null 2>&1; docker volume rm "$VOL" >/dev/null 2>&1; }
trap cleanup EXIT INT TERM
wait_for() { _l=$1; shift; _w=0; while ! "$@" >/dev/null 2>&1; do _w=$((_w + 1)); [ $_w -le $((_l * 5)) ] || return 1; sleep 0.2; done; }

[ -n "$CADDY_IMG" ] || { echo "no caddy image in compose.yaml"; exit 1; }
docker volume create "$VOL" >/dev/null
# the stand-in for Serena: socat on 127.0.0.1:9122, one tiny HTTP responder per connection (alpine's busybox has no httpd)
docker run -d --name "$U" --network none --entrypoint sh "$SYNC_IMG" -c '
  cat > /tmp/up.sh <<"EOF"
read -r m _rest; len=0; cr=$(printf "\r")
while IFS= read -r h; do h=${h%"$cr"}; [ -n "$h" ] || break
  case "$h" in [Cc]ontent-[Ll]ength:*) len=${h#*: } ;; esac; done
[ "$len" -gt 0 ] 2>/dev/null && head -c "$len" >/dev/null
b="upstream-ok $m"
printf "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: %s\r\nConnection: close\r\n\r\n%s\n" $((${#b} + 1)) "$b"
EOF
  exec socat TCP-LISTEN:9122,bind=127.0.0.1,fork,reuseaddr "EXEC:sh /tmp/up.sh"' >/dev/null
docker run -d --name "$C" --network "container:$U" --user 65534:65534 --read-only \
  --tmpfs /data:uid=65534,gid=65534 --tmpfs /config:uid=65534,gid=65534 --cap-drop ALL --cap-add NET_BIND_SERVICE \
  --security-opt no-new-privileges:true \
  -v "$HERE/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" -v "$VOL:/run/gate:ro" "$CADDY_IMG" >/dev/null

# req <GET|POST> [host]: the status line and the body of one request through Caddy, then «elapsed=<s>», measured
# inside the client container (the docker run overhead is not counted); elapsed_of pulls the number out
req() {
  if [ "$1" = POST ]; then _d="--post-data={}"; else _d=""; fi
  docker run --rm --network "container:$U" "$ALPINE" sh -c '
    t0=$(date +%s); wget -S -q -O - -T 20 --header "Host: $1" $2 http://127.0.0.1:9121/cgi-bin/mcp 2>&1
    echo "elapsed=$(($(date +%s) - t0))"' req "${2:-codeintel-serena}" "$_d"
}
elapsed_of() { echo "$1" | sed -n 's/^elapsed=//p'; }
caddy_up() { req GET | grep -q upstream-ok; }
wait_for 20 caddy_up || { bad "Caddy never answered: $(docker logs "$C" 2>&1 | tail -3)"; exit 1; }

echo "== 1. what the filter already did still holds"
check "a foreign Host is refused" sh -c "docker run --rm --network container:$U $ALPINE wget -q -O - --header 'Host: evil.example' http://127.0.0.1:9121/cgi-bin/mcp 2>&1 | grep -q 403"

echo "== 2. fail-open: no gate at all (empty volume) — Serena still answers"
r=$(req POST)
check "POST reaches the upstream" sh -c "echo '$r' | grep -q 'upstream-ok POST'"
e=$(elapsed_of "$r"); check "... quickly (${e}s < 3s)" [ "${e:-99}" -lt 3 ]

echo "== 3. the gate up: a POST waits for a fresh mirror, a GET does not ask"
docker run -d --name "$G" --network none --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
  --security-opt no-new-privileges:true -v "$VOL:/run/gate" \
  -e SYNC_GATE_SOCKET=/run/gate/gate.sock -e SYNC_ROOTS=1 -e SYNC_ROOT_0_KEEP=p -e SYNC_SCAN_INTERVAL=600 \
  -e SYNC_EVENTS=0 -e SYNC_GATE_CACHE=0 --entrypoint sh "$SYNC_IMG" \
  -c 'mkdir -p /src/0/p /mirror/0 && echo a > /src/0/p/a && exec sh /usr/local/bin/codeintel-sync' >/dev/null
check "the gate socket appears" wait_for 20 docker exec "$G" test -S /run/gate/gate.sock
docker exec "$G" sh -c 'echo b > /src/0/p/b'
r=$(req POST)
check "POST reaches the upstream through the gate" sh -c "echo '$r' | grep -q 'upstream-ok POST'"
check "... and the change was in the mirror before it did" docker exec "$G" test -f /mirror/0/p/b
check "the gate logged its pass" sh -c "docker logs $G 2>&1 | grep -q 'sync: changed trees=0/p .*(gate)'"
docker exec "$G" sh -c 'echo c > /src/0/p/c'
r=$(req GET)
check "GET reaches the upstream" sh -c "echo '$r' | grep -q 'upstream-ok GET'"
check "... without asking the gate (the change is not in the mirror)" docker exec "$G" test ! -e /mirror/0/p/c
docker rm -f "$G" >/dev/null

echo "== 4. fail-open: a gate that accepts and never answers — Serena answers after Caddy's timeout"
docker run -d --name "$G" --network none --cap-drop ALL --cap-add DAC_OVERRIDE -v "$VOL:/run/gate" \
  --entrypoint socat "$SYNC_IMG" UNIX-LISTEN:/run/gate/gate.sock,fork,mode=666,unlink-early 'EXEC:sleep 60' >/dev/null
wait_for 20 docker exec "$G" test -S /run/gate/gate.sock || bad "precondition: no silent socket"
r=$(req POST)
check "POST reaches the upstream" sh -c "echo '$r' | grep -q 'upstream-ok POST'"
e=$(elapsed_of "$r"); check "... within the bound (${e}s <= 8s)" [ "${e:-99}" -le 8 ]

printf '\nPASS %s  FAIL %s\n' "$PASS" "$FAIL"
[ "$FAIL" = 0 ]
