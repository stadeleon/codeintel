#!/bin/sh
# Читає реєстр проєктів codeintel-projects.yaml (перевірка — services/graph/server/projects.py)
# у контейнері образу graph-сервера (там Python і PyYAML; на хості Python не вживаємо).
#   bin/projects.sh check | names | default | env <name> | which <abs path> | services <name> | watch | docs | compose-override
# Код виходу 1 і рядок «ПОМИЛКА: <поле>: …» — реєстр невалідний.
set -eu
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
PRIV="${CODEINTEL_PRIVATE_DIR:-$(cd "$O/.." && pwd)/codeintel-private}"
REG="${CODEINTEL_PROJECTS:-$PRIV/codeintel-projects.yaml}"
IMG="${CODEINTEL_GRAPH_IMAGE:-codeintel-graph:scip2kuzu-2}"
[ -f "$REG" ] || { echo "codeintel-projects: ERROR: no registry $REG (start from examples/private/codeintel-projects.yaml)" >&2; exit 1; }
docker image inspect "$IMG" >/dev/null 2>&1 || docker build -q -t "$IMG" "$O/services/graph/server" >/dev/null
# Модуль монтується з оверлею (не з образу): перевірка завжди та, що в git, навіть до перезбирання.
exec docker run --rm --network none -v "$REG:/r/codeintel-projects.yaml:ro" \
  -v "$O/services/graph/server/projects.py:/r/projects.py:ro" --entrypoint python "$IMG" \
  -I /r/projects.py /r/codeintel-projects.yaml "$@"
