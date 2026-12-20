#!/bin/sh
# Mirrors of the project trees for Serena: rsync --delete into sanitised mirror volumes, only of the trees that changed.
#   SYNC_ROOTS=<n> roots, generated from the registry (services/graph/server/projects.py serena-override):
#   $SYNC_SRC/<i> — a parent directory of project checkouts (:ro) -> $SYNC_MIRROR/<i> (its mirror volume, which Serena
#              sees :ro under the same absolute path). Only the directories named by SYNC_ROOT_<i>_KEEP
#              (glob patterns: the checkout and its work trees) are copied; nothing else of the parent ever is.
#   SYNC_ROOT_<i>_EXCLUDES — extra rsync --exclude patterns of that root (registry serena.mirror_excludes).
# Exclusions apply at any depth; --delete-excluded removes them from the mirror too.
#
# Correctness never depends on file events: the container runtime decides whether host edits produce inotify events
# inside a bind mount, and nothing here assumes it does. Three ways a tree is refreshed, the first two everywhere:
#   * the change detector, every SYNC_SCAN_INTERVAL seconds (default 30): per kept tree, the mtime of its DIRECTORIES
#     (not files: a create, delete or rename changes the directory, and so does an atomic save — temp file + rename,
#     what IDEs and agent edit tools do) and of its git index and HEAD (git status, add, commit, checkout), each
#     against the tree's own stamp. A changed tree, a new tree or a removed tree is rsynced; the others are not touched.
#     Logged as «sync: changed trees=… files=… in Ns (detector)». An in-place write (the same inode) is invisible
#     to it by construction — the next two catch it.
#   * a full pass: at start, every SYNC_INTERVAL seconds (default 600), and on the trigger file SYNC_TRIGGER (default
#     /tmp/sync-now: `make codeintel-serena-sync` in a project, or `docker exec codeintel-serena-sync touch …`).
#     Logged as «sync: full (<reason>) trees=… files=… in Ns at <stamp>».
#   * file events, an ACCELERATOR (SYNC_EVENTS=1, the default, and inotifywait in the image): inotifywait watches the
#     kept trees, but its events are used only once confirmed — an event seen for a tree that the detector or a full
#     pass also found changed. From then on an event marks its tree and, after SYNC_DEBOUNCE quiet seconds (or
#     SYNC_MAX_WAIT seconds for edits that never pause), only the marked trees are rsynced — in-place writes included.
#     A watcher that dies drops the mode back to the detector until events are confirmed again.
# The active mode is logged once at start («sync: mode …») and again whenever it changes.
#   * the sync gate (SYNC_GATE_SOCKET, a unix socket in a volume shared with codeintel-serena-caddy): Caddy asks it
#     before every POST to Serena (forward_auth) whether the mirror is fresh. The gate runs the detector (and
#     flushes trees marked by confirmed events) and answers when done — at most SYNC_GATE_TIMEOUT seconds (3), then
#     the call proceeds and the check finishes behind it. A check younger than SYNC_GATE_CACHE seconds (3) is reused.
#     The answer is always 200 with «X-Codeintel-Sync: fresh|cached|timeout»; a gate that is down or silent never
#     blocks Serena (Caddyfile: fail-open). Passes it caused are logged «sync: changed … (gate)». No network needed.
# SYNC_STAMP (default /tmp/last-sync) is written after every pass; up.sh waits for it after the first one.
set -u
SRC="${SYNC_SRC:-/src}"
MIR="${SYNC_MIRROR:-/mirror}"
INTERVAL="${SYNC_INTERVAL:-600}"
SCAN="${SYNC_SCAN_INTERVAL:-30}"
MARGIN="${SYNC_CLOCK_MARGIN:-2}"   # a tree stamp is set this many seconds before its rsync started (1 s mtime precision)
DEBOUNCE="${SYNC_DEBOUNCE:-10}"
MAXWAIT="${SYNC_MAX_WAIT:-60}"
POLL="${SYNC_POLL:-1}"
EVENTS="${SYNC_EVENTS:-1}"
STAMP="${SYNC_STAMP:-/tmp/last-sync}"
TRIGGER="${SYNC_TRIGGER:-/tmp/sync-now}"
GATE_SOCK="${SYNC_GATE_SOCKET:-}"
GATE_CACHE="${SYNC_GATE_CACHE:-3}"
GATE_TIMEOUT="${SYNC_GATE_TIMEOUT:-3}"
TMP="${TMPDIR:-/tmp}"
# the gate handler (a separate process per request) finds the loop's FIFO and its directory by these two
FIFO="${SYNC_FIFO_PATH:-$TMP/codeintel-sync-events.$$}"
GATE_DIR="${SYNC_GATE_DIR:-$TMP/codeintel-sync-gate.$$}"
RSOUT="$TMP/codeintel-sync-rsync.$$"
STAMPS="$TMP/codeintel-sync-stamps.$$"
# directories whose changes never matter: the ones rsync excludes; the detector prunes them, the watcher skips them
NOISE='(/\.git|/node_modules|/\.next|/\.venv|/\.idea|/_data|/\.claude|/deploy|/dump)(/|$)'
WPIDS=""

# rsync_tree <src tree> <mirror tree> [extra rsync options...]: adds the files rsync examined to FILES;
# RS_RC is its exit code, RS_CHANGED the number of files it transferred or deleted
rsync_tree() {
  _s=$1; _d=$2; shift 2
  nice -n 10 rsync -a --delete --delete-excluded --stats \
    --exclude='.env*' \
    --exclude='secrets.env' \
    --exclude='deploy/' \
    --exclude='*.pem' \
    --exclude='*.key' \
    --exclude='_data/' \
    --exclude='.claude/' \
    --exclude='.git' \
    --exclude='node_modules/' \
    --exclude='.next/' \
    --exclude='.venv/' \
    --exclude='dump/' \
    --exclude='*.sql' \
    --exclude='*.sql.gz' \
    --exclude='.idea/' \
    --exclude='http-client.private.env.json' \
    "$@" \
    "$_s/" "$_d/" > "$RSOUT" 2>&1
  RS_RC=$?
  [ "$RS_RC" = 0 ] || echo "sync: rsync $_s rc=$RS_RC: $(grep -iE 'error|failed|denied' "$RSOUT" | head -1)" >&2
  _n=$(sed -n 's/^Number of files: \([0-9,]*\).*/\1/p' "$RSOUT" | tr -d ,)
  _x=$(sed -n 's/^Number of regular files transferred: \([0-9,]*\).*/\1/p' "$RSOUT" | tr -d ,)
  _y=$(sed -n 's/^Number of deleted files: \([0-9,]*\).*/\1/p' "$RSOUT" | tr -d ,)
  FILES=$((FILES + ${_n:-0})); RS_CHANGED=$((${_x:-0} + ${_y:-0}))
}

root_conf() {   # root_conf <i>: KEEP, and the extra excludes as rsync options in EXC (one per line)
  _exc=""
  eval "KEEP=\${SYNC_ROOT_${1}_KEEP:-}"; eval "_exc=\${SYNC_ROOT_${1}_EXCLUDES:-}"
  EXC=""
  set -f
  for _e in $_exc; do EXC="$EXC
--exclude=$_e"; done
  set +f
}

keep_match() {   # keep_match <i> <name>: 0 when <name> matches a keep pattern of root <i>
  root_conf "$1"; _m=1
  set -f
  # shellcheck disable=SC2254  # the keep patterns ARE globs (wt-*): matched as patterns on purpose
  for _p in $KEEP; do case "$2" in $_p) _m=0 ;; esac; done
  set +f
  return $_m
}

kept_names() {   # kept_names <i>: the directories of root <i> that match its keep patterns (glob expansion there)
  root_conf "$1"
  [ -d "$SRC/$1" ] || return 0
  ( cd "$SRC/$1" && for _p in $KEEP; do [ -d "$_p" ] && echo "$_p"; done )
}

all_keys() {   # every kept tree as "<i>/<name>", space separated
  _i=0; _all=""
  while [ "$_i" -lt "${SYNC_ROOTS:-0}" ]; do
    for _name in $(kept_names "$_i"); do _all="$_all $_i/$_name"; done
    _i=$((_i + 1))
  done
  echo "$_all"
}

has_key() { case " $1 " in *" $2 "*) return 0 ;; esac; return 1; }   # has_key "<list>" <key>

stamp_file() { echo "$STAMPS/${1%%/*}_${1#*/}"; }

sync_key() {   # sync_key <i>/<name>: one tree, its stamp moved forward only after a clean rsync
  _ki=${1%%/*}; _kn=${1#*/}; _st=$(stamp_file "$1"); RS_CHANGED=0
  root_conf "$_ki"
  if [ -d "$SRC/$_ki/$_kn" ]; then
    touch -d "@$(($(date +%s) - MARGIN))" "$_st.new"
    _old_ifs=$IFS; IFS='
'
    # shellcheck disable=SC2086  # EXC: one rsync option per line, split on newlines only
    rsync_tree "$SRC/$_ki/$_kn" "$MIR/$_ki/$_kn" $EXC
    IFS=$_old_ifs
    if [ "$RS_RC" = 0 ]; then mv -f "$_st.new" "$_st"; else rm -f "$_st.new"; fi
  else
    rm -rf "${MIR:?}/$_ki/$_kn"; rm -f "$_st"
  fi
}

git_dirs() {   # git_dirs <tree>: its git directory; a work tree's .git file points into the checkout's
  #            .git/worktrees/<name> by a HOST path (or a relative one): resolved by its last components under SRC
  if [ -d "$1/.git" ]; then echo "$1/.git"
  elif [ -f "$1/.git" ]; then
    _gd=$(sed -n 's/^gitdir: *//p' "$1/.git" | head -1)
    case "$_gd" in */.git/worktrees/*) ;; *) return 0 ;; esac
    _wt=${_gd##*/}; _co=${_gd%/.git/worktrees/*}; _co=${_co##*/}
    for _g in "$SRC"/*/"$_co"/.git/worktrees/"$_wt"; do [ -d "$_g" ] && echo "$_g"; done
  fi
}

tree_changed() {   # tree_changed <i>/<name>: a directory, the git index or HEAD newer than the tree's stamp
  _t="$SRC/$1"; _st=$(stamp_file "$1")
  [ -e "$_st" ] || return 0
  [ -n "$(find "$_t" \( -name .git -o -name node_modules -o -name .next -o -name .venv -o -name .idea \
      -o -name _data -o -name .claude -o -name deploy -o -name dump \) -prune -o -type d -newer "$_st" -print \
      2>/dev/null | head -1)" ] && return 0
  for _g in $(git_dirs "$_t"); do
    [ -n "$(find "$_g" -maxdepth 1 \( -name index -o -name HEAD \) -newer "$_st" 2>/dev/null | head -1)" ] && return 0
  done
  return 1
}

write_stamp() { date -u +%Y-%m-%dT%H:%M:%SZ > "$STAMP"; }

full_pass() {   # full_pass <reason>: every kept tree of every root; the mirror keeps nothing else
  _t0=$(date +%s); FILES=0; _trees=0; _i=0
  for _k in $(all_keys); do
    sync_key "$_k"; _trees=$((_trees + 1))
    # evidence only for a tree an event had reported before this pass: the first pass copies everything
    [ "$RS_CHANGED" = 0 ] || ! has_key "$EV_SEEN" "$_k" || found_changed "$_k"
  done
  while [ "$_i" -lt "${SYNC_ROOTS:-0}" ]; do
    for _m in "$MIR/$_i"/*; do   # mirror trees that are no longer kept or no longer in the source
      [ -d "$_m" ] || continue
      _name=$(basename "$_m")
      if ! keep_match "$_i" "$_name" || [ ! -d "$SRC/$_i/$_name" ]; then rm -rf "$_m"; rm -f "$(stamp_file "$_i/$_name")"; fi
    done
    _i=$((_i + 1))
  done
  KEYS=$(all_keys)
  write_stamp
  LAST_FULL=$(date +%s); LAST_SCAN=$LAST_FULL
  echo "sync: full ($1) trees=$_trees files=$FILES in $((LAST_FULL - _t0))s at $(cat "$STAMP")"
}

detect_pass() {   # detect_pass [reason]: the trees whose directories or git index changed, the new ones, the removed ones
  _t0=$(date +%s); FILES=0; _list=""; _keys=$(all_keys)
  for _k in $_keys; do
    if has_key "$KEYS" "$_k"; then tree_changed "$_k" || continue; fi
    sync_key "$_k"; found_changed "$_k"; _list="$_list${_list:+,}$_k"
  done
  for _k in $KEYS; do
    has_key "$_keys" "$_k" && continue
    rm -rf "${MIR:?}/$_k"; rm -f "$(stamp_file "$_k")"; _list="$_list${_list:+,}-$_k"
  done
  [ "$KEYS" = "$_keys" ] || NEED_RESTART=1
  KEYS=$_keys; LAST_SCAN=$(date +%s)
  [ -n "$_list" ] || return 0
  write_stamp
  echo "sync: changed trees=$_list files=$FILES in $((LAST_SCAN - _t0))s (${1:-detector})"
}

gate_pass() {   # gate_pass <request id>: a fresh mirror for a Serena call, unless a check just finished
  _now=$(date +%s)
  if [ "$GATE_CACHE" = 0 ] || [ $((_now - GATE_LAST)) -ge "$GATE_CACHE" ]; then
    detect_pass gate
    [ -z "$PENDING" ] || events_pass   # confirmed events: in-place edits wait for no debounce here
    GATE_LAST=$(date +%s); touch "$GATE_DIR/last"
  fi
  [ ! -e "$GATE_DIR/req.$1" ] || touch "$GATE_DIR/done.$1"   # gone: the caller timed out and left
}

gate_start() {   # the listener: one handler process per connection (this script with --gate)
  rm -f "$GATE_SOCK"
  # -t: after the client half-closes, socat waits this long for the handler before dropping it (default 0.5 s —
  # shorter than a check); the handler answers within GATE_TIMEOUT, so a little more than that is enough
  socat -t "$((GATE_TIMEOUT + 2))" "UNIX-LISTEN:$GATE_SOCK,fork,mode=666,unlink-early" "EXEC:sh $SELF --gate" \
    2>/dev/null &
  GPID=$!
}

gate_handler() {   # one request on stdin/stdout: read its head, ask the loop, answer 200 with the outcome
  _cr=$(printf '\r'); _l=0
  # shellcheck disable=SC3045  # busybox ash has read -t
  while IFS= read -r -t 2 _h; do
    _h=${_h%"$_cr"}
    if [ -z "$_h" ] || [ $_l -ge 100 ]; then break; fi
    _l=$((_l + 1))
  done
  _out=timeout
  _last=$(stat -c %Y "$GATE_DIR/last" 2>/dev/null || echo 0)
  if [ "$GATE_CACHE" != 0 ] && [ $(($(date +%s) - _last)) -lt "$GATE_CACHE" ]; then _out=cached
  else
    _id=$$; : > "$GATE_DIR/req.$_id"
    echo "GATE|$_id" > "$FIFO"
    _w=0
    while [ "$_w" -lt $((GATE_TIMEOUT * 20)) ]; do
      if [ -e "$GATE_DIR/done.$_id" ]; then _out=fresh; break; fi
      sleep 0.05; _w=$((_w + 1))
    done
    rm -f "$GATE_DIR/req.$_id" "$GATE_DIR/done.$_id"
  fi
  printf 'HTTP/1.1 200 OK\r\nX-Codeintel-Sync: %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n' "$_out"
}

events_pass() {   # the trees marked by confirmed events
  _t0=$(date +%s); FILES=0; _list=""
  for _k in $PENDING; do sync_key "$_k"; _list="$_list${_list:+,}$_k"; done
  write_stamp
  echo "sync: events trees=$_list files=$FILES in $(($(date +%s) - _t0))s"
  PENDING=""; FIRST_EV=0
}

confirm() {   # confirm <key>: events proved to work; what they reported before is pending now
  CONFIRMED=1
  echo "sync: mode detector+events (events confirmed on $1)"
  for _k in $EV_SEEN; do has_key "$PENDING" "$_k" || PENDING="$PENDING $_k"; done
  [ -z "$PENDING" ] || { GOT=1; }
}

found_changed() {   # found_changed <key>: the detector or a full pass found this tree changed
  [ "$EVENTS" = 1 ] && [ "$CONFIRMED" = 0 ] || return 0
  has_key "$DET_SEEN" "$1" || DET_SEEN="$DET_SEEN $1"
  if has_key "$EV_SEEN" "$1"; then confirm "$1"; fi
}

watch_stop() {
  for _p in $WPIDS; do kill "$_p" 2>/dev/null; done
  for _p in $WPIDS; do wait "$_p" 2>/dev/null; done
  WPIDS=""
}

watch_start() {   # the roots (new or removed trees) and, recursively, every kept tree; both write into the FIFO
  watch_stop
  _roots=""; _trees=""; WATCHED=0; _i=0
  while [ "$_i" -lt "${SYNC_ROOTS:-0}" ]; do
    if [ -d "$SRC/$_i" ]; then
      _roots="$_roots $SRC/$_i"
      for _name in $(kept_names "$_i"); do _trees="$_trees $SRC/$_i/$_name"; WATCHED=$((WATCHED + 1)); done
    fi
    _i=$((_i + 1))
  done
  [ -n "$_roots" ] || return 0
  # shellcheck disable=SC2086  # word-split lists of paths (mounted roots have no spaces)
  nice -n 10 inotifywait -m -q -e create,delete,moved_to,moved_from --format '%e|%w%f' $_roots >&3 2>/dev/null &
  WPIDS="$!"
  if [ -n "$_trees" ]; then
    # shellcheck disable=SC2086
    nice -n 10 inotifywait -m -q -r --exclude "$NOISE" -e close_write,create,delete,moved_to,moved_from,attrib \
      --format '%e|%w%f' $_trees >&3 2>/dev/null &
    WPIDS="$WPIDS $!"
  fi
}

watch_alive() { for _p in $WPIDS; do kill -0 "$_p" 2>/dev/null || return 1; done; return 0; }

on_event() {   # on_event "<events>|<path>" from inotifywait, or "GATE|<request id>" from the gate handler
  _ev=${1%%|*}; _path=${1#*|}
  if [ "$_ev" = GATE ]; then gate_pass "$_path"; return 0; fi
  case "$_ev" in *Q_OVERFLOW*) [ "$CONFIRMED" = 0 ] || NEED_FULL=overflow; return 0 ;; esac
  _rest=${_path#"$SRC"/}; [ "$_rest" != "$_path" ] || return 0
  _i=${_rest%%/*}; _r2=${_rest#*/}; [ "$_r2" != "$_rest" ] || return 0
  _name=${_r2%%/*}; [ -n "$_name" ] || return 0
  keep_match "$_i" "$_name" || return 0
  if [ "$_r2" = "$_name" ]; then   # a tree itself appeared, was moved or went away
    case "$_ev" in *ISDIR*) NEED_RESTART=1 ;; esac
  fi
  _k="$_i/$_name"
  if [ "$CONFIRMED" = 1 ]; then
    has_key "$PENDING" "$_k" || PENDING="$PENDING $_k"; GOT=1
  else
    has_key "$EV_SEEN" "$_k" || EV_SEEN="$EV_SEEN $_k"
    if has_key "$DET_SEEN" "$_k"; then confirm "$_k"; fi
  fi
}

tick() {   # time-based decisions, between events
  _now=$(date +%s)
  if [ "$GOT" = 1 ]; then LAST_EV=$_now; [ "$FIRST_EV" != 0 ] || FIRST_EV=$_now; GOT=0; fi
  if [ -e "$TRIGGER" ]; then rm -f "$TRIGGER"; PENDING=""; FIRST_EV=0; full_pass trigger
  elif [ -n "$NEED_FULL" ]; then _r=$NEED_FULL; NEED_FULL=""; PENDING=""; FIRST_EV=0; full_pass "$_r"
  elif [ $((_now - LAST_FULL)) -ge "$INTERVAL" ]; then PENDING=""; FIRST_EV=0; full_pass interval
  else
    [ $((_now - LAST_SCAN)) -lt "$SCAN" ] || detect_pass
    if [ -n "$PENDING" ] && { [ $((_now - LAST_EV)) -ge "$DEBOUNCE" ] || [ $((_now - FIRST_EV)) -ge "$MAXWAIT" ]; }; then
      events_pass
    fi
  fi
  if [ -n "$GATE_SOCK" ] && ! kill -0 "$GPID" 2>/dev/null; then
    gate_start; echo "sync: gate: listener stopped; restarted"
  fi
  [ "$EVENTS" = 1 ] || return 0
  if ! watch_alive; then
    if [ "$CONFIRMED" = 1 ]; then echo "sync: mode detector (events lost: watcher stopped)"
    else echo "sync: events: watcher stopped"; fi
    CONFIRMED=0; EV_SEEN=""; DET_SEEN=""; PENDING=""; FIRST_EV=0
    watch_start; echo "sync: events: watching $WATCHED trees, used once confirmed"
    full_pass watcher   # what only events would have seen during the gap: in-place edits
  elif [ "$NEED_RESTART" = 1 ]; then
    NEED_RESTART=0; watch_start
  fi
}

SELF=$0
if [ "${1:-}" = --gate ]; then gate_handler; exit 0; fi

cleanup() {
  watch_stop
  if [ -n "$GATE_SOCK" ]; then kill "$GPID" 2>/dev/null; wait "$GPID" 2>/dev/null; rm -f "$GATE_SOCK"; fi
  rm -rf "$FIFO" "$RSOUT" "$STAMPS" "$GATE_DIR"; exit 0
}
trap cleanup TERM INT HUP

PENDING=""; GOT=0; FIRST_EV=0; LAST_EV=0; NEED_FULL=""; NEED_RESTART=0; LAST_FULL=0; LAST_SCAN=0; SEEN=0
CONFIRMED=0; EV_SEEN=""; DET_SEEN=""; KEYS=""; WATCHED=0; GPID=0; GATE_LAST=0
mkdir -p "$STAMPS" "$GATE_DIR"
rm -f "$FIFO"; mkfifo "$FIFO"; exec 3<>"$FIFO"
if [ -n "$GATE_SOCK" ]; then
  export SYNC_FIFO_PATH="$FIFO" SYNC_GATE_DIR="$GATE_DIR"   # for the handler processes socat starts
  gate_start; _gmode="gate on $GATE_SOCK (cache ${GATE_CACHE}s, timeout ${GATE_TIMEOUT}s)"
else _gmode="gate off"
fi
if [ "$EVENTS" != 1 ]; then _evmode="events off (SYNC_EVENTS=$EVENTS)"
elif ! command -v inotifywait >/dev/null 2>&1; then EVENTS=0; _evmode="events unavailable (no inotifywait)"
else watch_start; _evmode="events: watching $WATCHED trees, used once confirmed"   # before the first pass: no gap
fi
echo "sync: mode detector (scan every ${SCAN}s); full pass every ${INTERVAL}s and on $TRIGGER; $_evmode; $_gmode"
full_pass start

while :; do
  # shellcheck disable=SC3045  # busybox ash (the image's sh) has read -t, fractional seconds included (measured)
  if IFS= read -r -t "$POLL" line <&3; then
    on_event "$line"
    SEEN=$((SEEN + 1))
    [ $((SEEN % 50)) != 0 ] || tick   # an endless stream of events still reaches the time checks
  else
    tick
  fi
done
