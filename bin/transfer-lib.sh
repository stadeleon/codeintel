# Shared by bin/project-export.sh and bin/project-import.sh. Source it after O (the core) is set.
# Runtimes run in containers; two seams let tests run them directly:
#   CODEINTEL_PYRUN  command that runs bin/project_transfer.py (default: python of the graph server image, no network)
#   CODEINTEL_GIT    git command (default: alpine/git in a container)
TRANSFER_PY_IMAGE="${CODEINTEL_GRAPH_IMAGE:-codeintel-graph:scip2kuzu-3}"
TRANSFER_GIT_IMAGE="alpine/git:v2.47.2"
PY_RO=(); PY_RW=()   # directories the helper may read / write (mounted at the same path)

tdie() { printf '%s: %s\n' "${TRANSFER_NAME:-project-transfer}" "$1" >&2; exit "${2:-2}"; }
tsay() { printf '%s: %s\n' "${TRANSFER_NAME:-project-transfer}" "$*"; }

realdir() { (cd "$1" && pwd -P); }

pyrun() { # pyrun <helper arguments…>
  if [ -n "${CODEINTEL_PYRUN:-}" ]; then
    # shellcheck disable=SC2086
    $CODEINTEL_PYRUN "$O/bin/project_transfer.py" "$@"; return
  fi
  docker image inspect "$TRANSFER_PY_IMAGE" >/dev/null 2>&1 \
    || docker build -q -t "$TRANSFER_PY_IMAGE" "$O/services/graph/server" >/dev/null
  local m=() d seen=" "
  for d in "${PY_RW[@]+"${PY_RW[@]}"}"; do case "$seen" in *" $d "*) ;; *) m+=(-v "$d:$d"); seen="$seen$d ";; esac; done
  for d in "$O" "${PY_RO[@]+"${PY_RO[@]}"}"; do case "$seen" in *" $d "*) ;; *) m+=(-v "$d:$d:ro"); seen="$seen$d ";; esac; done
  docker run --rm -i --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 "${m[@]}" \
    --entrypoint python "$TRANSFER_PY_IMAGE" -I "$O/bin/project_transfer.py" "$@"
}

gitc() { # gitc <dir> <git arguments…> (read-only)
  local d="$1"; shift
  if [ -n "${CODEINTEL_GIT:-}" ]; then
    # shellcheck disable=SC2086
    $CODEINTEL_GIT -c safe.directory='*' -C "$d" "$@"; return
  fi
  docker run --rm -v "$d:$d:ro" -w "$d" "$TRANSFER_GIT_IMAGE" -c safe.directory='*' --no-optional-locks "$@"
}

# git_state <dir> → JSON object {"sha":…, "branch":…, "dirty":true|false} or null when <dir> is not a git checkout
git_state() {
  local d="$1" sha br dirty=false
  [ -e "$d/.git" ] || { echo null; return; }
  sha="$(gitc "$d" rev-parse HEAD 2>/dev/null)" || { echo null; return; }
  br="$(gitc "$d" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
  [ -z "$(gitc "$d" status --porcelain 2>/dev/null)" ] || dirty=true
  printf '{"sha":"%s","branch":"%s","dirty":%s}' "$sha" "${br//\"/}" "$dirty"
}

# A mode-600 header file with the agent key (never argv, never output). Caller removes it (the work dir trap).
agent_header() { # agent_header <file>
  : > "$1"; chmod 600 "$1"
  printf 'X-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" > "$1"
}

GIT_RO=(); GIT_RW=()   # directories gitx may read / write (mounted at the same path)
gitx() { # gitx <git arguments…> — git with the GIT_RO / GIT_RW mounts (for clone, bundle, cat-file --batch)
  if [ -n "${CODEINTEL_GIT:-}" ]; then
    # shellcheck disable=SC2086
    $CODEINTEL_GIT -c safe.directory='*' "$@"; return
  fi
  local m=() d seen=" "
  for d in "${GIT_RW[@]+"${GIT_RW[@]}"}"; do case "$seen" in *" $d "*) ;; *) m+=(-v "$d:$d"); seen="$seen$d ";; esac; done
  for d in "${GIT_RO[@]+"${GIT_RO[@]}"}"; do case "$seen" in *" $d "*) ;; *) m+=(-v "$d:$d:ro"); seen="$seen$d ";; esac; done
  docker run --rm -i --network none --user "$(id -u):$(id -g)" -e HOME=/tmp "${m[@]}" "$TRANSFER_GIT_IMAGE" \
    -c safe.directory='*' "$@"
}
