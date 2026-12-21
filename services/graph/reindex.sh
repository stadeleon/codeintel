#!/bin/sh
# reindex.sh [--force] [--project <name>] [<ref>]
#   project: REQUIRED, a name of codeintel-projects.yaml (private overlay); without it - an error listing the projects
#   ref:     default = the project's `branch`; --force rebuilds an already built SHA
# 1. git archive of <ref> into volume codeintel-graph-src:/<project>/<sha> (repo mounted read-only)
# 2. SCIP indexes of the project's graph.services -> codeintel-graph-scip:/<project>/<sha>/<service>.scip
#    (one container at a time; memory per service from the registry)
# 3. scip2kuzu: .scip -> fresh Kuzu graph codeintel-graph-db:/<project>/<sha>/graph.kuzu
# 4. <project>/CURRENT=<sha> (the MCP server picks it up on the next request), prune old SHAs of the project.
# Idempotent: an already built SHA is only switched; finished .scip files are reused.
# A graph built by an older importer (graph schema != GRAPH_SCHEMA) is rebuilt from the kept .scip
# (graph step only, ~10 s), so a model change reaches the current SHA without re-indexing.
# Projects never share a directory: graph, .scip, export and CURRENT are all under /<project>/.
set -eu
FORCE=0; PROJECT=""   # no implicit project: bin/projects.sh env without a name fails and lists the registered ones
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --project) PROJECT="${2:?--project needs a name}"; shift 2 ;;
    --project=*) PROJECT="${1#--project=}"; shift ;;
    *) break ;;
  esac
done
HERE="$(cd "$(dirname "$0")" && pwd)"
O="$(cd "$HERE/../.." && pwd)"
PRIV="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"
REG_DIR="$(dirname "${CODEINTEL_PROJECTS:-$PRIV/codeintel-projects.yaml}")"   # registry-relative paths (runtime_readers)
GIT_IMG="alpine/git:v2.47.2@sha256:062a01ad7a0eb17cff382bc5e26086b4d710e56dfdfdf001109a49b6d9bd378c"
IDX_IMG="codeintel-graph-indexer:py0.6.8-ts0.5.2"
GO_IMG="codeintel-graph-indexer-go:0.2.9"
SRV_IMG="codeintel-graph:scip2kuzu-3"
# uv only to turn a service's uv.lock into pinned requirements (scip-python `requirements: uv.lock`);
# uv 0.9.5 (digest of the multi-arch index).
UV_IMG="ghcr.io/astral-sh/uv:0.9.5-python3.12-bookworm-slim@sha256:f4a1d5fb780441a485a8e3f88b30344ab858ed8acde3cc35f1ef59516b253ec8"
GRAPH_SCHEMA=5   # = scip2kuzu.GRAPH_SCHEMA
KEEP="${CODEINTEL_GRAPH_KEEP:-3}"
VSRC=codeintel-graph-src; VSCIP=codeintel-graph-scip; VDB=codeintel-graph-db; VCACHE=codeintel-graph-cache
MNT="-v $VSRC:/codeintel/src -v $VSCIP:/codeintel/scip -v $VCACHE:/codeintel/cache"

log() { echo "[reindex $(date -u +%H:%M:%SZ)] $*" >&2; }
t0=$(date +%s)
step() { log "$1 (+$(( $(date +%s) - t0 ))s)"; }

LOCK="${TMPDIR:-/tmp}/codeintel-graph-reindex.lock"   # one reindex at a time for ALL projects (memory)
mkdir "$LOCK" 2>/dev/null || { log "another reindex holds $LOCK; exiting"; exit 75; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT INT TERM

for v in $VSRC $VSCIP $VDB $VCACHE; do docker volume create "$v" >/dev/null; done
docker image inspect "$IDX_IMG" >/dev/null 2>&1 || docker build -t "$IDX_IMG" -f "$HERE/indexer/Dockerfile" "$HERE/indexer"
docker image inspect "$GO_IMG" >/dev/null 2>&1 || docker build -t "$GO_IMG" -f "$HERE/indexer/Dockerfile.go" "$HERE/indexer"
docker image inspect "$SRV_IMG" >/dev/null 2>&1 || docker build -t "$SRV_IMG" "$HERE/server"
# scip-python on another Python minor (registry `python:`, projects.PYTHONS): the same indexer
# Dockerfile with a pinned base; built once per minor. Index digests (multi-arch), as in the Dockerfile.
py_img() {
  case "$1" in
    "") echo "$IDX_IMG"; return 0 ;;
    3.11) base="python:3.11.14-slim-trixie@sha256:c8271b1f627d0068857dce5b53e14a9558603b527e46f1f901722f935b786a39" ;;
    *) log "no pinned base for python $1 (add it here and to projects.PYTHONS)"; return 1 ;;
  esac
  t="$IDX_IMG-python$1"
  docker image inspect "$t" >/dev/null 2>&1 || docker build -q -t "$t" --build-arg PY_BASE="$base" \
    -f "$HERE/indexer/Dockerfile" "$HERE/indexer" >&2 || return 1
  echo "$t"
}

# Project from the registry (invalid registry or unknown project -> exit 1 with the field named)
ENV_OUT="$("$O/bin/projects.sh" env ${PROJECT:+"$PROJECT"})" || exit 1
eval "$ENV_OUT"     # P_NAME P_REPO P_BRANCH P_SERVICES P_RUNTIME_READERS P_CLEANUP P_LAYOUT (shell-quoted by projects.py)
: "${P_NAME:?registry gave no project name}" "${P_REPO:?}" "${P_BRANCH:?}" "${P_SERVICES:?}"
REF="${1:-$P_BRANCH}"
REPO="$P_REPO"
[ -d "$REPO/.git" ] || { log "project $P_NAME: $REPO/.git not found (repo_path must be a main checkout)"; exit 1; }
# api test cleanup registry inside the export (graph.cleanup_registry; empty = no cleanup layer)
CLEANUP_REGISTRY_REL="${CODEINTEL_CLEANUP_REGISTRY:-$P_CLEANUP}"
# declarative runtime readers (private overlay, path relative to the registry): mounted into the graph step;
# sha256(file + test layout) is stored next to SCHEMA; a change rebuilds the graph from the kept .scip (graph step only)
RUNTIME_READERS="${CODEINTEL_RUNTIME_READERS:-${P_RUNTIME_READERS:+$REG_DIR/$P_RUNTIME_READERS}}"
# the project test layout (graph.test_layout or the convention), mounted into the graph step
mkdir -p "$O/.cache"; LAYOUT_FILE="$O/.cache/graph-layout-$P_NAME.json"
L="${P_LAYOUT:-}"; [ -n "$L" ] || L='{}'
printf "%s\n" "$L" > "$LAYOUT_FILE.tmp" && mv "$LAYOUT_FILE.tmp" "$LAYOUT_FILE"

SHA="$(docker run --rm -v "$REPO:$REPO:ro" -w "$REPO" "$GIT_IMG" -c safe.directory='*' rev-parse --verify "$REF^{commit}")"
: "${SHA:?}"
RR_SUM_MNT=""; if [ -n "$RUNTIME_READERS" ] && [ -f "$RUNTIME_READERS" ]; then RR_SUM_MNT="-v $RUNTIME_READERS:/r.json:ro"; fi
RULES_SHA="$(docker run --rm --network none $RR_SUM_MNT -v "$LAYOUT_FILE:/l.json:ro" --entrypoint sh "$SRV_IMG" \
  -c '{ cat /r.json 2>/dev/null; cat /l.json; } | sha256sum' | cut -c1-64)"
log "project=$P_NAME ref=$REF sha=$SHA"
# per-project directories inside the volumes (literal prefixes: never a bare variable in rm -rf)
D="/codeintel/db/$P_NAME"; SC="/codeintel/scip/$P_NAME"; SR="/codeintel/src/$P_NAME"
inv() { docker run --rm -v $VSRC:/codeintel/src -v $VSCIP:/codeintel/scip -v $VDB:/codeintel/db --entrypoint sh "$SRV_IMG" -ec "$1"; }
switch() {
  inv "mkdir -p /codeintel/db/$P_NAME && echo $SHA > /codeintel/db/$P_NAME/CURRENT.tmp && mv /codeintel/db/$P_NAME/CURRENT.tmp /codeintel/db/$P_NAME/CURRENT"
  log "$P_NAME/CURRENT=$SHA (served from the next MCP request; no restart needed)"
}

if [ "$FORCE" = 0 ] && inv "test -f $D/$SHA/DONE && [ \"\$(cat $D/$SHA/SCHEMA 2>/dev/null)\" = $GRAPH_SCHEMA ] \\
    && [ \"\$(cat $D/$SHA/RULES 2>/dev/null)\" = $RULES_SHA ]" 2>/dev/null; then
  log "graph for $P_NAME $SHA already built (schema $GRAPH_SCHEMA, runtime readers $(echo $RULES_SHA | cut -c1-12))"; switch; exit 0
fi

# 1. Source copy. Secrets are never exported (defence in depth: git archive already takes only
#    tracked files, but .claude/ is partly tracked and anything could be committed one day).
#    The same list is checked after export; any hit aborts the run.
EXCLUDES="':(exclude,glob)**/.env*' ':(exclude,glob)**/secrets.env' ':(exclude,glob)**/deploy/**' ':(exclude,glob)**/*.pem' ':(exclude,glob)**/*.key' ':(exclude,glob)**/_data/**' ':(exclude,glob)**/.claude/**'"
EXPORT_MARK=.codeintel-export-v2
if [ "$FORCE" = 1 ] || ! inv "test -f $SR/$SHA/$EXPORT_MARK" 2>/dev/null; then
  # a new export invalidates everything derived from the old one
  inv "rm -rf /codeintel/src/$P_NAME/$SHA /codeintel/scip/$P_NAME/$SHA /codeintel/db/$P_NAME/$SHA /codeintel/db/$P_NAME/$SHA.tmp"
fi
docker run --rm --entrypoint sh -v "$REPO:$REPO:ro" -v $VSRC:/codeintel/src "$GIT_IMG" -ec "
  if [ ! -f /codeintel/src/$P_NAME/$SHA/$EXPORT_MARK ]; then
    rm -rf /codeintel/src/$P_NAME/$SHA && mkdir -p /codeintel/src/$P_NAME/$SHA
    git -c safe.directory='*' -C '$REPO' archive --format=tar $SHA -- . $EXCLUDES | tar -x -C /codeintel/src/$P_NAME/$SHA
    bad=\$(find /codeintel/src/$P_NAME/$SHA \\( -name '.env*' -o -name 'secrets.env' -o -name '*.pem' -o -name '*.key' \\
            -o \\( -type d \\( -name deploy -o -name _data -o -name .claude \\) \\) \\) -print | head -20)
    if [ -n \"\$bad\" ]; then echo \"secret-like paths in export, aborting:\"; echo \"\$bad\"; exit 1; fi
    touch /codeintel/src/$P_NAME/$SHA/$EXPORT_MARK
  fi" >&2
inv "mkdir -p $SC/$SHA"
step "source exported to $VSRC:/$P_NAME/$SHA (secret patterns excluded and checked)"

# 2. SCIP indexers, sequential, in registry order (P_SERVICES: name:indexer:memory:requirements:python)
W="$SR/$SHA"; OUT="$SC/$SHA"
have() { inv "test -s $OUT/$1.scip" 2>/dev/null; }
mb() { case "$1" in *g) echo $(( ${1%g} * 1024 ));; *m) echo "${1%m}";; esac; }
SCIP_ARGS=""
for spec in $P_SERVICES; do
  svc="${spec%%:*}"; rest="${spec#*:}"; kind="${rest%%:*}"; rest="${rest#*:}"; mem="${rest%%:*}"; rest="${rest#*:}"
  case "$rest" in *:*) req="${rest%%:*}"; py="${rest#*:}" ;; *) req="$rest"; py="" ;; esac
  SCIP_ARGS="$SCIP_ARGS $svc=$OUT/$svc.scip"
  have "$svc" && continue
  name="codeintel-graph-idx-$P_NAME-$svc"; lim="--cpus 2 --memory $mem"
  case "$kind" in
    scip-python)
      # Node heap = container memory minus ~1.1 GB for pip/venv and the Python the indexer spawns
      # (api: 6g -> 5000 MB, the value used since the OOM of 2026-11-17)
      heap=$(( $(mb "$mem") - 1144 ))
      img="$(py_img "$py")" || exit 1
      pipx=""
      case "$req" in
        uv.lock|*/uv.lock)
          # uv project: pinned requirements derived from uv.lock (exact versions, no resolution:
          # --frozen) INTO the export of this SHA (never the user's repo); pip below then installs
          # them exactly like a requirements-lock.txt. Offline: --frozen reads only the lock + pyproject.
          udir="$(dirname "$req")"
          # The lock's non-PyPI registries (e.g. torch +cpu wheels from the PyTorch CPU index) are
          # appended as --extra-index-url lines (uv 0.9.5 export cannot emit them); every requirement
          # stays an exact == pin of the lock, so the extra index adds no resolution freedom.
          docker run --rm --network none $MNT -w "$W/$svc/$udir" -e UV_CACHE_DIR=/tmp/uv -e UV_NO_CONFIG=1 \
            --entrypoint sh "$UV_IMG" -ec '
            uv export --frozen --no-hashes --no-emit-project --format requirements-txt \
              --quiet --output-file .codeintel-uv-requirements.txt
            sed -n "s|^source = { registry = \"\(https://[^\"]*\)\" }\$|\1|p" uv.lock | sort -u \
              | grep -vx "https://pypi.org/simple" | sed "s|^|--extra-index-url |" \
              >> .codeintel-uv-requirements.txt || true' >&2
          # uv installs a locked version even when its Requires-Python excludes the venv (e.g.
          # backports-strenum 1.3.1 says <3.11, the server image runs it on 3.11); pip must do the same
          pipx="--ignore-requires-python"
          req="$udir/.codeintel-uv-requirements.txt" ;;
      esac
      docker run --rm --name "$name" $lim $MNT -w "$W/$svc" \
        -e PIP_CACHE_DIR=/codeintel/cache/pip -e PIP_DISABLE_PIP_VERSION_CHECK=1 -e NODE_OPTIONS=--max-old-space-size=$heap \
        "$img" sh -ec "
        # a venv left by an interrupted run on another Python minor (registry python: changed) is unusable
        v=\$(python -c 'import sys; print(\"%d.%d\" % sys.version_info[:2])')
        grep -q \"^version.* = \$v\\.\" .venv/pyvenv.cfg 2>/dev/null || { rm -rf .venv; python -m venv .venv; }
        . .venv/bin/activate
        pip install -q --no-deps $pipx -r '$req'
        scip-python index . --project-name $svc --project-version $SHA --output $OUT/$svc.scip.tmp
        mv $OUT/$svc.scip.tmp $OUT/$svc.scip" ;;
    scip-go)
      docker run --rm --name "$name" $lim $MNT -w "$W/$svc" \
        -e GOMODCACHE=/codeintel/cache/gomod -e GOFLAGS=-mod=readonly "$GO_IMG" sh -ec "
        go mod download
        scip-go index ./... --output $OUT/$svc.scip.tmp
        mv $OUT/$svc.scip.tmp $OUT/$svc.scip" ;;
    scip-typescript)
      # Node heap = container memory minus ~0.5 GB for bun/npm (3g -> 2600 MB, as before 2026-11-21)
      heap=$(( $(mb "$mem") - 472 ))
      # Package manager by the lock file of the service: bun.lock
      # or package-lock.json (npm ci: exactly the lock, no scripts). Neither -> stop, naming the service.
      if inv "test -f $W/$svc/bun.lock" 2>/dev/null; then
        deps="bun install --frozen-lockfile --ignore-scripts"; npm_env=""
      elif inv "test -f $W/$svc/package-lock.json" 2>/dev/null; then
        deps="npm ci --ignore-scripts --no-audit --no-fund"; npm_env="-e npm_config_cache=/codeintel/cache/npm"
      else
        log "$P_NAME/$svc: scip-typescript needs $svc/bun.lock or $svc/package-lock.json (yarn/pnpm not supported)"; exit 1
      fi
      docker run --rm --name "$name" $lim $MNT -w "$W/$svc" \
        -e BUN_INSTALL_CACHE_DIR=/codeintel/cache/bun $npm_env \
        -e NODE_OPTIONS=--max-old-space-size=$heap "$IDX_IMG" sh -ec "
        $deps
        scip-typescript index --output $OUT/$svc.scip.tmp
        mv $OUT/$svc.scip.tmp $OUT/$svc.scip" ;;
    *) log "unknown indexer $kind for $svc"; exit 1 ;;
  esac
  step "$kind $P_NAME/$svc"
done

# Dependencies were needed only by the indexers (they also carry files like certifi's
# cacert.pem); drop them so the source volume holds nothing but the filtered export.
for spec in $P_SERVICES; do
  svc="${spec%%:*}"
  inv "rm -rf /codeintel/src/$P_NAME/$SHA/$svc/.venv /codeintel/src/$P_NAME/$SHA/$svc/node_modules"
done

# 3. Graph
#    The source export is mounted read-only for the test layer (text-read edges, cleanup registry).
RR_MNT=""; RR_ARG=""
if [ -n "$RUNTIME_READERS" ] && [ -f "$RUNTIME_READERS" ]; then
  RR_MNT="-v $RUNTIME_READERS:/codeintel/runtime-readers.json:ro"; RR_ARG="--runtime-readers /codeintel/runtime-readers.json"
fi
CR_ARG=""; [ -n "$CLEANUP_REGISTRY_REL" ] && CR_ARG="--cleanup-registry $W/$CLEANUP_REGISTRY_REL"
docker run --rm --name "codeintel-graph-build-$P_NAME" --cpus 2 --memory 3g --network none -v $VSCIP:/codeintel/scip:ro \
  -v $VSRC:/codeintel/src:ro -v $VDB:/codeintel/db $RR_MNT -v "$LAYOUT_FILE:/codeintel/layout.json:ro" --entrypoint sh "$SRV_IMG" -ec "
  mkdir -p /codeintel/db/$P_NAME
  rm -rf /codeintel/db/$P_NAME/$SHA.tmp && mkdir -p /codeintel/db/$P_NAME/$SHA.tmp
  python /opt/graph/scip2kuzu.py --src $W $CR_ARG $RR_ARG --layout-file /codeintel/layout.json \
    /codeintel/db/$P_NAME/$SHA.tmp/graph.kuzu $SHA '$REF' $SCIP_ARGS
  rm -rf /codeintel/db/$P_NAME/$SHA && mv /codeintel/db/$P_NAME/$SHA.tmp /codeintel/db/$P_NAME/$SHA
  echo $GRAPH_SCHEMA > /codeintel/db/$P_NAME/$SHA/SCHEMA
  echo $RULES_SHA > /codeintel/db/$P_NAME/$SHA/RULES
  date -u +%FT%TZ > /codeintel/db/$P_NAME/$SHA/DONE"
step "graph built"

# 4. Switch + prune (keep the $KEEP newest SHAs of THIS project in db/scip; source copies only for CURRENT)
switch
inv "
  cur=\$(cat /codeintel/db/$P_NAME/CURRENT)
  prune() { ls -1t /codeintel/\$1/$P_NAME | grep -E '^[0-9a-f]{40}\$' | tail -n +\$2 | while read s; do
      [ \"\$s\" = \"\$cur\" ] || { rm -rf \"/codeintel/\$1/$P_NAME/\$s\"; echo \"pruned \$1/$P_NAME/\$s\" >&2; }; done; }
  prune db $((KEEP + 1)); prune scip $((KEEP + 1)); prune src 2"
step "done: $P_NAME/CURRENT=$SHA"
