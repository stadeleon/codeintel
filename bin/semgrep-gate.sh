#!/usr/bin/env bash
# Гейт Semgrep оверлею codeintel на САНІТИЗОВАНІЙ копії дерева (bin/safe-copy.sh):
# секрети в контейнер не монтуються. Копія без .git, тож --no-git-ignore.
# Порожній скан — ЧЕРВОНИЙ (вимір 12.11.2026: невдале монтування дало «0 файлів, зелено»).
# Використання: semgrep-gate.sh <копія> <каталог правил> <образ> [ERROR|ALL] [<каталог звітів>]
# Каталог звітів (його задає лише прогонник сервісу rules через CI_REPORTS): SARIF -> semgrep.sarif, текст -> semgrep.log,
# код виходу -> semgrep.rc. Без нього скрипт поводиться так, як завжди.
set -euo pipefail
copy="$1"; rules="$2"; image="$3"; mode="${4:-ERROR}"
reports="${5:-}"

# Власний список пропусків замість типового: типовий пропускає tests/, і правило
# на тести було б зеленим без жодного просканованого тесту (вимір 02.12.2026).
# Копія належить оверлею, тож файл кладеться в неї, а не в дерево проєкту.
# Чужий .semgrepignore у корені копії не перезаписується, а доповнюється нашим
# списком: правила проєкту про пропуски мають лишитись чинними.
# Наш блок упізнається за першим рядком: він замінюється цілком (і застарілий теж),
# чужі рядки над ним лишаються як є.
# Список — semgrep.ignore поруч із каталогом правил (приватний оверлей), інакше типовий список ядра.
ours="$(cd "$rules/.." && pwd)/semgrep.ignore"
[ -f "$ours" ] || ours="$(cd "$(dirname "$0")/.." && pwd)/semgrep.ignore"
target="$copy/.semgrepignore"
header="$(head -1 "$ours")"
foreign=""
[ -e "$target" ] && foreign="$(awk -v h="$header" '$0 == h {exit} {print}' "$target")"
if [ -n "$(printf '%s' "$foreign" | tr -d '[:space:]')" ]; then
  { printf '%s\n\n' "$foreign"; cat "$ours"; } > "$target.new" && mv "$target.new" "$target"
else
  cp "$ours" "$target"
fi
sev=(--severity ERROR --error)
[ "$mode" = ALL ] && sev=()
out="$(mktemp -t codeintel-semgrep.XXXXXX)"
trap 'rm -f "$out"' EXIT
extra=(); mounts=()
if [ -n "$reports" ]; then
  mkdir -p "$reports"
  mounts=(-v "$reports:/reports"); extra=(--sarif-output=/reports/semgrep.sarif)
  rm -f "$reports/semgrep.sarif"
fi
set +e
docker run --rm --network none --cpus 2 --memory 2g -v "$copy:/src:ro" \
  ${mounts[@]+"${mounts[@]}"} -v "$rules:/rules:ro" -w /src -e SEMGREP_SEND_METRICS=off "$image" \
  semgrep scan --metrics=off --disable-version-check --no-git-ignore --config /rules \
  ${sev[@]+"${sev[@]}"} ${extra[@]+"${extra[@]}"} . >"$out" 2>&1
rc=$?
set -e
if [ -n "$reports" ]; then cp "$out" "$reports/semgrep.log"; fi
grep -vE '^\s*$' "$out" | grep -vE '^\s*(◦|•|┌|└|│)' | sed 's/^/   /' | tail -40
files="$(grep -Eo 'Ran [0-9]+ rules? on [0-9]+ files?' "$out" | grep -Eo 'on [0-9]+' | grep -Eo '[0-9]+' || true)"
if [ -z "$files" ] || [ "$files" -eq 0 ]; then
  echo "[codeintel] semgrep: просканано 0 файлів — гейт НЕ зміряно (червоне)." >&2
  [ -z "$reports" ] || { rm -f "$reports/semgrep.sarif"; echo 3 > "$reports/semgrep.rc"; }
  exit 3
fi
echo "[codeintel] semgrep: файлів $files, код $rc"
[ -z "$reports" ] || echo "$rc" > "$reports/semgrep.rc"
exit "$rc"
