#!/bin/sh
# Every SYNC_INTERVAL seconds: rsync --delete of the project trees into the sanitised mirrors of Serena.
#   SYNC_ROOTS=<n> roots, generated from the registry (services/graph/server/projects.py serena-override):
#   /src/<i> — a parent directory of project checkouts (:ro) -> /mirror/<i> (its mirror volume, which Serena
#              sees :ro under the same absolute path). Only the directories named by SYNC_ROOT_<i>_KEEP
#              (glob patterns: the checkout and its work trees) are copied; nothing else of the parent ever is.
#   SYNC_ROOT_<i>_EXCLUDES — extra rsync --exclude patterns of that root (registry serena.mirror_excludes).
# Exclusions apply at any depth; --delete-excluded removes them from the mirror too.
set -u
INTERVAL="${SYNC_INTERVAL:-15}"
STAMP=/tmp/last-sync

# sync_root <джерело> <дзеркало> "<шаблони тек>" [додаткові опції rsync...]
# Копіює лише теки джерела, чиї імена підходять під шаблони; з дзеркала прибирає все інше
# і теки, яких у джерелі вже немає (видалені робочі дерева).
sync_root() {
  src=$1; dst=$2; pats=$3; shift 3
  [ -d "$src" ] || return 0
  cd "$src" || return 0
  for name in $pats; do   # шаблони розкриваються тут, у $src: лише теки, що в джерелі є
      [ -d "$src/$name" ] || continue
      nice -n 10 rsync -a --delete --delete-excluded \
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
        "$src/$name/" "$dst/$name/" || echo "sync: rsync $name rc=$?" >&2
  done
  cd /
  for m in "$dst"/*; do
    [ -d "$m" ] || continue
    name=$(basename "$m")
    keep=0
    set -f                # тут шаблони — для case, не для розкриття у файли
    for p in $pats; do
      case "$name" in $p) keep=1 ;; esac
    done
    set +f
    [ "$keep" = 1 ] || { rm -rf "$m"; continue; }
    [ -d "$src/$name" ] || rm -rf "$m"
  done
}

sync_once() {
  i=0
  while [ "$i" -lt "${SYNC_ROOTS:-0}" ]; do
    eval "keep=\${SYNC_ROOT_${i}_KEEP:-}"; eval "exc=\${SYNC_ROOT_${i}_EXCLUDES:-}"
    set --
    set -f
    for e in $exc; do set -- "$@" "--exclude=$e"; done
    set +f
    sync_root "/src/$i" "/mirror/$i" "$keep" "$@"
    i=$((i + 1))
  done
  date -u +%Y-%m-%dT%H:%M:%SZ > "$STAMP"
}

while :; do
  t0=$(date +%s)
  sync_once
  echo "sync: done in $(( $(date +%s) - t0 ))s at $(cat "$STAMP")"
  sleep "$INTERVAL"
done
