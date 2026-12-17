#!/usr/bin/env bash
# Санітизована копія дерева проєкту для сторожів: лише теки сервісів графа проєкту (graph.services
# реєстру codeintel-projects.yaml), без секретів
# (secret-excludes.txt). Інкрементально (rsync --delete), тож повтор — частки секунди.
# Використання: safe-copy.sh --project <ім'я> <дерево> <куди>
# Виходи: 2 — виклик; 3 — невідомий проєкт чи в дереві немає теки сервісу; 4 — у копії секретні шаблони.
set -euo pipefail
O="$(cd "$(dirname "$0")/.." && pwd)"
[ "${1:-}" = "--project" ] && [ $# -eq 4 ] || { echo "використання: safe-copy.sh --project <ім'я> <дерево> <куди>" >&2; exit 2; }
project="$2"; src="$3"; dst="$4"
dirs="$("$O/bin/projects.sh" services "$project")" || { echo "[codeintel] невідомий проєкт $project" >&2; exit 3; }
mkdir -p "$dst"
for d in $dirs; do
  [ -d "$src/$d" ] || { echo "[codeintel] у $src немає $d/ (проєкт $project)" >&2; exit 3; }
  rsync -a --delete --delete-excluded --exclude-from="$O/secret-excludes.txt" "$src/$d/" "$dst/$d/"
done
# Сторож копії: жодного файлу за секретними шаблонами
bad="$(find "$dst" \( -name '.env*' ! -name 'env.example' -o -name 'secrets.env' -o -name '*.pem' -o -name '*.key' -o -path '*/deploy/*' -o -path '*/_data/*' -o -path '*/.claude/*' \) -print | head -5)"
[ -z "$bad" ] || { echo "[codeintel] у копії є секретні шаблони: $bad" >&2; exit 4; }
