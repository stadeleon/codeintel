#!/bin/sh
# Читає реєстр проєктів codeintel-projects.yaml (перевірка — services/graph/server/projects.py)
# у контейнері образу graph-сервера (там Python і PyYAML; на хості Python не вживаємо).
#   bin/projects.sh check | names | default | env <name> | which <abs path> | services <name> | watch | docs | compose-override
# Код виходу 1 і рядок «ПОМИЛКА: <поле>: …» — реєстр невалідний; check також вимагає, щоб repo_path кожного
# проєкту був git-чекаутом на цьому хості.
set -eu
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
PRIV="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"
REG="${CODEINTEL_PROJECTS:-$PRIV/codeintel-projects.yaml}"
IMG="${CODEINTEL_GRAPH_IMAGE:-codeintel-graph:scip2kuzu-2}"
[ -f "$REG" ] || { echo "codeintel-projects: ERROR: no registry $REG (start from examples/private/codeintel-projects.yaml)" >&2; exit 1; }
run() { # the registry reader: in the graph server image (CODEINTEL_PYRUN in tests: a python with PyYAML)
  if [ -n "${CODEINTEL_PYRUN:-}" ]; then
    # shellcheck disable=SC2086
    $CODEINTEL_PYRUN "$O/services/graph/server/projects.py" "$REG" "$@"; return
  fi
  docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$O/services/graph/server" >/dev/null
  # Модуль монтується з оверлею (не з образу): перевірка завжди та, що в git, навіть до перезбирання.
  docker run --rm --network none -v "$REG:/r/codeintel-projects.yaml:ro" \
    -v "$O/services/graph/server/projects.py:/r/projects.py:ro" --entrypoint python "$IMG" \
    -I /r/projects.py /r/codeintel-projects.yaml "$@"
}
[ "${1:-}" = check ] || { run "$@"; exit $?; }
# check: the registry validates, AND every repo_path is a git checkout on THIS host (the container cannot see host paths).
# An entry left from examples/private (repo /home/dev/src/demo-app) would otherwise reach install.sh services and fail there.
run "$@"
tab="$(printf '\t')"; bad=0
list="$(run watch)"
while IFS="$tab" read -r name repo _branch; do
  [ -n "$name" ] || continue
  if [ ! -d "$repo" ]; then
    echo "codeintel-projects: ПОМИЛКА: projects.$name.repo_path: $repo does not exist on this host" >&2; bad=1
  elif [ ! -e "$repo/.git" ]; then
    echo "codeintel-projects: ПОМИЛКА: projects.$name.repo_path: $repo is not a git checkout (no .git)" >&2; bad=1
  fi
done <<LIST
$list
LIST
if [ "$bad" = 1 ]; then
  echo "codeintel-projects: fix repo_path or remove the project from $REG (an untouched example project: bin/project-import.sh <archive> --repo-path <checkout> --drop-example)" >&2
  exit 1
fi
