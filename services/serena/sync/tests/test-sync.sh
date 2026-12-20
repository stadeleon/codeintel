#!/bin/sh
# Tests of sync.sh (mirrors for Serena), inside the sync image, on throw-away directories:
#   services/serena/run-tests.sh   (builds the image when missing, runs this with --network none)
# Two modes: the change detector, which must work on every container runtime, and file events, an accelerator used
# only after they were seen working. Every wait is on a state (a log line, a file in the mirror) with a deadline;
# the few fixed pauses assert that something did NOT happen, and say so; settle waits for the log to go quiet first.
set -u
SYNC=/t/sync.sh
W=$(mktemp -d)
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL $*"; [ -z "${LOG:-}" ] || tail -6 "$LOG" | sed 's/^/         | /'; }
check() { what=$1; shift; if "$@"; then ok "$what"; else bad "$what"; fi; }

wait_for() {   # wait_for <seconds> <command...>: poll every 0.2 s until it succeeds; 1 on the deadline
  _lim=$1; shift; _w=0   # not n: the tests keep a log line number in n across waits
  while ! "$@" >/dev/null 2>&1; do
    _w=$((_w + 1)); [ "$_w" -le $((_lim * 5)) ] || return 1; sleep 0.2
  done
}
logcount() { c=$(grep -c "$1" "$LOG" 2>/dev/null); echo "${c:-0}"; }   # grep -c prints 0 itself on no match
has() { grep -q "$1" "$LOG"; }
mirror_has() { [ -e "$M/$1" ]; }
mirror_lacks() { [ ! -e "$M/$1" ]; }
mirror_says() { grep -q "$2" "$M/$1" 2>/dev/null; }
mirror_not_says() { ! grep -q "$2" "$M/$1" 2>/dev/null; }
lines() { wc -l < "$LOG" | tr -d ' '; }
pass_after() { tail -n +"$(($1 + 1))" "$LOG" | grep -q "$2"; }   # pass_after <line> <regex>: logged after that line
settle() {   # the log has been quiet for 2.5 s (the passes a previous change still causes are over); 20 s at most
  s=0
  while [ "$s" -lt 8 ]; do
    a=$(lines); sleep 2.5; [ "$(lines)" != "$a" ] || return 0; s=$((s + 1))
  done
  bad "the log never went quiet"
}

# layout: root 0 keeps "app wt-*" (app is a checkout with .git, wt-one a work tree whose .git file points into
# app/.git/worktrees/wt-one by the HOST path, as git writes it); root 1 keeps "lib" with an extra exclude.
# Everything is aged by a minute, so that only what a test does afterwards is new to the detector.
setup() {
  rm -rf "$W/case"; S="$W/case/src"; M="$W/case/mirror"; LOG="$W/case/log"
  mkdir -p "$S/0/app/src" "$S/0/app/.git/worktrees/wt-one" "$S/0/app/node_modules/x" "$S/0/app/deploy" \
           "$S/0/wt-one/src" "$S/0/other/src" "$S/1/lib/models" "$S/1/unrelated" "$M/0" "$M/1"
  echo a > "$S/0/app/src/a.py"; echo ref > "$S/0/app/.git/HEAD"; echo i > "$S/0/app/.git/index"
  echo i > "$S/0/app/.git/worktrees/wt-one/index"; echo ref > "$S/0/app/.git/worktrees/wt-one/HEAD"
  echo "gitdir: /Users/someone/src/app/.git/worktrees/wt-one" > "$S/0/wt-one/.git"
  echo n > "$S/0/app/node_modules/x/i.js"; echo s > "$S/0/app/.env"; echo k > "$S/0/app/deploy/key"
  echo w > "$S/0/wt-one/src/w.py"; echo o > "$S/0/other/src/o.py"
  echo l > "$S/1/lib/l.py"; echo m > "$S/1/lib/models/big.onnx"; echo u > "$S/1/unrelated/u.py"
  find "$S" -exec touch -d "@$(( $(date +%s) - 60 ))" {} +
  : > "$LOG"
}
start() {   # start [env...]: sync.sh in the background with short timings, its log in $LOG
  env SYNC_SRC="$S" SYNC_MIRROR="$M" SYNC_ROOTS=2 SYNC_ROOT_0_KEEP='app wt-*' SYNC_ROOT_0_EXCLUDES='' \
      SYNC_ROOT_1_KEEP='lib' SYNC_ROOT_1_EXCLUDES='/models/' SYNC_STAMP="$W/case/stamp" SYNC_TRIGGER="$W/case/now" \
      SYNC_INTERVAL=600 SYNC_SCAN_INTERVAL=1 SYNC_CLOCK_MARGIN=1 SYNC_DEBOUNCE=1 SYNC_MAX_WAIT=4 SYNC_POLL=0.2 \
      "$@" sh "$SYNC" >> "$LOG" 2>&1 &
  PID=$!
  wait_for 30 test -f "$W/case/stamp" || bad "first pass never finished (log: $(tail -3 "$LOG"))"
}
stop() { kill "$PID" 2>/dev/null; pkill -P "$PID" 2>/dev/null; pkill inotifywait 2>/dev/null; wait "$PID" 2>/dev/null
  pkill socat 2>/dev/null; true; }

echo "== 1. start: one full pass, the mode said once, kept trees only, every exclusion"
setup; start SYNC_EVENTS=0
check "a full pass at start, its files counted" has 'sync: full (start) .*files='
check "the mode line: detector, its scan interval, the safety pass and the trigger" has 'sync: mode detector (scan every 1s); full pass every 600s and on '
check "events off is said" has 'events off (SYNC_EVENTS=0)'
check "the mode is said once" [ "$(logcount 'sync: mode ')" = 1 ]
check "app and wt-one mirrored" sh -c "[ -f '$M/0/app/src/a.py' ] && [ -f '$M/0/wt-one/src/w.py' ]"
check "a directory that matches no keep pattern is not mirrored" mirror_lacks 0/other
check ".git, node_modules, .env, deploy/ never reach the mirror" sh -c "[ ! -e '$M/0/app/.git' ] && [ ! -e '$M/0/app/node_modules' ] && [ ! -e '$M/0/app/.env' ] && [ ! -e '$M/0/app/deploy' ]"
check "root 1: lib mirrored, its extra exclude /models/ applied, unrelated not mirrored" sh -c "[ -f '$M/1/lib/l.py' ] && [ ! -e '$M/1/lib/models' ] && [ ! -e '$M/1/unrelated' ]"

echo "== 2. detector (SYNC_EVENTS=0, the baseline on any runtime): only changed trees are rsynced"
n=$(lines); sleep 3
check "no change, no pass: three scans and no rsync (a negative claim: 3 s)" sh -c "! tail -n +$((n + 1)) '$LOG' | grep -q 'sync: changed'"
n=$(lines); echo b > "$S/0/app/src/b.py"
check "a new file reaches the mirror" wait_for 10 mirror_has 0/app/src/b.py
check "... by the detector, for 0/app only" wait_for 5 pass_after "$n" 'sync: changed trees=0/app files=.* (detector)'
mv "$S/1/lib/l.py" "$S/1/lib/l2.py"
check "a rename (what an atomic save does) reaches the mirror" wait_for 10 mirror_has 1/lib/l2.py
check "... and the old name leaves it" mirror_lacks 1/lib/l.py
settle; n=$(lines)
echo n2 > "$S/0/app/node_modules/x/j.js"; echo h > "$S/0/app/.git/ORIG_HEAD.lock"; echo o2 > "$S/0/other/src/o2.py"
sleep 3
check "noise (node_modules, other git files, untracked dirs) causes no pass (a negative claim: 3 s)" sh -c "! tail -n +$((n + 1)) '$LOG' | grep -q 'sync: changed'"
echo inplace >> "$S/0/app/src/a.py"
sleep 3
check "an in-place edit is invisible to the detector by construction (a negative claim: 3 s)" mirror_not_says 0/app/src/a.py inplace
touch "$S/0/app/.git/index"   # git status, add, commit, checkout: the index changes
check "... but a git index refresh catches it" wait_for 10 mirror_says 0/app/src/a.py inplace
echo inplace2 >> "$S/0/wt-one/src/w.py"; touch "$S/0/app/.git/worktrees/wt-one/index"
check "a work tree: its index under the checkout's .git/worktrees/<name> (host path in .git) is followed" wait_for 10 mirror_says 0/wt-one/src/w.py inplace2
echo inplace3 >> "$S/1/lib/l2.py"; touch "$W/case/now"
check "... and the trigger catches it: a full pass" wait_for 10 has 'sync: full (trigger)'
check "the edit reached the mirror, the trigger file was consumed" sh -c "grep -q inplace3 '$M/1/lib/l2.py' && [ ! -e '$W/case/now' ]"
mkdir -p "$S/0/wt-two/src"; echo t > "$S/0/wt-two/src/t.py"
check "a new work tree is mirrored" wait_for 10 mirror_has 0/wt-two/src/t.py
rm -rf "$S/0/wt-one"
check "a removed work tree leaves the mirror" wait_for 10 mirror_lacks 0/wt-one
mkdir -p "$S/0/notkept"; echo x > "$S/0/notkept/x"; sleep 3
check "a new directory that matches no pattern is not mirrored (a negative claim: 3 s)" mirror_lacks 0/notkept
stop

echo "== 3. the safety pass: SYNC_INTERVAL catches what nothing else saw"
setup; start SYNC_EVENTS=0 SYNC_INTERVAL=3
echo late >> "$S/0/app/src/a.py"
check "interval: a full pass without any trigger" wait_for 10 has 'sync: full (interval)'
check "... and the in-place edit is in the mirror" wait_for 5 mirror_says 0/app/src/a.py late
stop

echo "== 4. events: watched, but used only after they were seen working"
setup; start SYNC_SCAN_INTERVAL=2
check "the mode line says events are watched and wait for confirmation" has 'sync: mode detector .*events: watching 3 trees, used once confirmed'
settle; n=$(lines)
echo early >> "$S/0/app/src/a.py"    # an event arrives, but the detector sees nothing: no confirmation, no sync
sleep 3
check "an unconfirmed event syncs nothing (a negative claim: 3 s)" sh -c "! tail -n +$((n + 1)) '$LOG' | grep -q 'sync: events\|confirmed' && ! grep -q early '$M/0/app/src/a.py'"
echo c > "$S/0/app/src/c.py"          # the detector sees it, and so do events: confirmed
check "events are confirmed when the detector finds the same tree changed" wait_for 10 has 'sync: mode detector+events (events confirmed on 0/app)'
check "the pending in-place edit arrived with that pass" wait_for 5 mirror_says 0/app/src/a.py early
settle; n=$(lines); echo fast >> "$S/1/lib/l.py"   # in place: only events can see it
check "after confirmation an in-place edit arrives by events" wait_for 10 mirror_says 1/lib/l.py fast
check "... in an events pass for 1/lib" wait_for 5 pass_after "$n" 'sync: events trees=1/lib files='
settle; n=$(lines); i=0; while [ $i -lt 40 ]; do echo $i >> "$S/0/app/src/a.py"; i=$((i + 1)); done
check "a burst of in-place edits arrives" wait_for 10 mirror_says 0/app/src/a.py 39
settle
check "... in one events pass after the quiet period" [ "$(tail -n +$((n + 1)) "$LOG" | grep -c 'sync: events')" = 1 ]
stop

echo "== 5. confirmation also comes from a full pass that found the change"
setup; start SYNC_SCAN_INTERVAL=600
echo early >> "$S/1/lib/l.py"; sleep 1
touch "$W/case/now"
check "the trigger pass transfers the evented tree and confirms events" wait_for 10 has 'sync: mode detector+events (events confirmed on 1/lib)'
stop

echo "== 6. a dead watcher: back to the detector, events confirmed again later"
setup; start
echo c > "$S/0/app/src/c.py"
wait_for 10 has 'events confirmed' || bad "precondition: events never confirmed"
pkill inotifywait
check "the loss is said, the mode goes back to the detector" wait_for 10 has 'sync: mode detector (events lost: watcher stopped)'
check "a full pass covers the gap" wait_for 10 has 'sync: full (watcher)'
check "the watcher is restarted" wait_for 10 has 'sync: events: watching 3 trees, used once confirmed'
echo d > "$S/0/app/src/d.py"
check "the detector still syncs" wait_for 10 mirror_has 0/app/src/d.py
echo e > "$S/0/app/src/e.py"
check "and events are confirmed again" wait_for 10 sh -c "[ \$(grep -c 'events confirmed' '$LOG') -ge 2 ]"
stop

echo "== 7. no inotifywait at all: the detector alone, said at start"
setup
mkdir -p "$W/nobin"
for b in sh rsync find touch date sed grep tr mkfifo mkdir rm mv cat basename wc sleep nice tail head cut; do
  p=$(command -v "$b") && ln -sf "$p" "$W/nobin/$b"
done
start PATH="$W/nobin"
check "says events are unavailable" has 'events unavailable (no inotifywait)'
echo f > "$S/0/app/src/f.py"
check "the detector syncs" wait_for 10 mirror_has 0/app/src/f.py
stop

echo "== 8. the stamp: up.sh waits for it after the first pass"
setup; start SYNC_EVENTS=0
check "the stamp holds an ISO time" grep -Eq '^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$' "$W/case/stamp"
stop

echo "== 9. the sync gate: «is the mirror fresh?» before a Serena call (Caddy forward_auth over a unix socket)"
# gate: one HTTP request to the gate socket, as Caddy's forward_auth sends it; prints the response
gate() { printf 'GET /sync HTTP/1.1\r\nHost: gate\r\n\r\n' | socat -t 10 - "UNIX-CONNECT:$GS" 2>/dev/null; }
gate_says() { gate | tr -d '\r' | grep -qi "^X-Codeintel-Sync: $1"; }
setup; GS="$W/case/gate.sock"
start SYNC_EVENTS=0 SYNC_SCAN_INTERVAL=600 SYNC_GATE_SOCKET="$GS" SYNC_GATE_CACHE=2 SYNC_GATE_TIMEOUT=3
check "the mode line names the gate, its cache and timeout" has "gate on $GS (cache 2s, timeout 3s)"
check "the socket is there" wait_for 10 test -S "$GS"
echo g > "$S/0/app/src/g.py"
r=$(gate | tr -d '\r')
check "the gate answers 200" sh -c "echo '$r' | head -1 | grep -q '^HTTP/1.1 200'"
check "... after a fresh check" sh -c "echo '$r' | grep -qi '^X-Codeintel-Sync: fresh'"
check "the change is in the mirror when the answer arrives — no waiting" mirror_has 0/app/src/g.py
check "the gate pass is logged as such" has 'sync: changed trees=0/app files=.* (gate)'
n=$(lines)
check "a second call within the cache window: cached" gate_says cached
check "... and no scan" sh -c "! tail -n +$((n + 1)) '$LOG' | grep -q 'sync: changed'"
sleep 2.5
check "after the window: a fresh check again (nothing changed, nothing logged)" gate_says fresh
c=0; bp=""; while [ $c -lt 8 ]; do gate >/dev/null & bp="$bp $!"; c=$((c + 1)); done
for p in $bp; do wait "$p"; done   # not a bare wait: sync.sh is a background child too
check "a burst of 8 parallel calls: all answered, the gate still serves" gate_says '\(fresh\|cached\)'
pkill socat
check "a dead listener is restarted" wait_for 10 has 'sync: gate: listener stopped; restarted'
check "... and answers again" wait_for 10 gate_says '\(fresh\|cached\)'
stop
check "the socket is removed on stop" test ! -e "$GS"

setup; GS="$W/case/gate.sock"
start SYNC_EVENTS=0 SYNC_SCAN_INTERVAL=600 SYNC_GATE_SOCKET="$GS" SYNC_GATE_CACHE=0 SYNC_GATE_TIMEOUT=0
wait_for 10 test -S "$GS" || bad "precondition: no socket"
echo h > "$S/0/app/src/h.py"
check "timeout 0: the call is answered at once, marked timeout" gate_says timeout
check "... and the check still finishes in the background" wait_for 10 mirror_has 0/app/src/h.py
stop

# a client that half-closes after its request (socat, curl --http1.0 …) while the check takes longer than socat's
# default 0.5 s: measured live 20.12.2026 — the answer was dropped. A big new tree makes the gate pass slow.
setup; GS="$W/case/gate.sock"
mkdir -p "$S/0/app/big"; i=0; while [ $i -lt 20000 ]; do : > "$S/0/app/big/f$i"; i=$((i + 1)); done
start SYNC_EVENTS=0 SYNC_SCAN_INTERVAL=600 SYNC_GATE_SOCKET="$GS" SYNC_GATE_CACHE=0 SYNC_GATE_TIMEOUT=3
wait_for 30 test -S "$GS" || bad "precondition: no socket"
rm -rf "$S/0/app/big"; mkdir -p "$S/0/app/big2"; i=0; while [ $i -lt 20000 ]; do : > "$S/0/app/big2/g$i"; i=$((i + 1)); done
t0=$(date +%s); r=$(gate | tr -d '\r'); t1=$(date +%s)
check "a half-closing client still gets the answer of a slow check ($((t1 - t0))s)" sh -c "echo '$r' | grep -qi '^X-Codeintel-Sync: \(fresh\|timeout\)'"
stop

setup; GS="$W/case/gate.sock"
start SYNC_SCAN_INTERVAL=600 SYNC_DEBOUNCE=60 SYNC_MAX_WAIT=120 SYNC_GATE_SOCKET="$GS" SYNC_GATE_CACHE=0 SYNC_GATE_TIMEOUT=3
wait_for 10 test -S "$GS" || bad "precondition: no socket"
echo c > "$S/0/app/src/c.py"; sleep 1   # inotify delivers within a moment; the gate request must come after the event
gate >/dev/null
check "events are confirmed by a gate check" wait_for 10 has 'events confirmed on 0/app'
wait_for 10 sh -c "! tail -1 '$LOG' | grep -q confirmed" ; sleep 1
echo inplace >> "$S/1/lib/l.py"; sleep 1
check "with events confirmed, a pending in-place edit is flushed by the gate, not after the debounce" gate_says fresh
check "... it is in the mirror when the answer arrives" mirror_says 1/lib/l.py inplace
stop

setup; start SYNC_EVENTS=0
check "no SYNC_GATE_SOCKET: the gate is off, said in the mode line" has 'gate off'
stop

rm -rf "$W"
printf '\nPASS %s  FAIL %s\n' "$PASS" "$FAIL"
[ "$FAIL" = 0 ]
