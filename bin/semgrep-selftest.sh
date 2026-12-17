#!/usr/bin/env bash
# Самоперевірка правил Semgrep на фікстурах semgrep-tests/tree: кожне
# «ruleid: X» мусить дати знахідку X на наступному рядку, кожне «ok: X» — ні.
# Без цього зелений гейт не доводить, що правило взагалі щось ловить.
set -euo pipefail
dir="$1"; image="$2"
fixtures="${3:-$dir/semgrep-tests/tree}"   # каталог фікстур (ruleid:/ok:); типово — semgrep-tests/tree правил гейту
[ -d "$fixtures" ] || { echo "[codeintel] semgrep self-test: немає каталогу фікстур $fixtures — не зміряно" >&2; exit 3; }
trap 'echo "[codeintel] semgrep self-test: збій на рядку $LINENO — не зміряно" >&2' ERR
out="$(mktemp -t codeintel-sgself.XXXXXX)"
# Фікстури скануються з тим самим списком пропусків, що й гейт (<каталог правил>/semgrep.ignore, якщо він є):
# типовий пропускає tests/, і фікстура правила на тести не сканувалась би.
# Копія у тимчасовий каталог — щоб не класти .semgrepignore у дерево фікстур.
tree="$(mktemp -d -t codeintel-sgtree.XXXXXX)"; trap 'rm -rf "$out" "$tree"' EXIT
cp -R "$fixtures/." "$tree/"
[ ! -f "$dir/semgrep.ignore" ] || cp "$dir/semgrep.ignore" "$tree/.semgrepignore"
docker run --rm --network none -v "$dir/semgrep:/rules:ro" -v "$tree:/t:ro" -w /t \
  -e SEMGREP_SEND_METRICS=off "$image" semgrep scan --metrics=off --disable-version-check \
  --config /rules --no-git-ignore --emacs . 2>/dev/null \
  | { grep -oE '^[^:]+:[0-9]+:[0-9]+:[a-z]+\([a-z-]+\)' || true; } \
  | awk -F: '{split($4,a,"[()]"); print $1":"$2":"a[2]}' | sort -u > "$out"
fail=0; checked=0
while IFS= read -r f; do
  awk -v F="$f" '
    match($0, /(#|\/\/) *(ruleid|ok): *[a-z-]+/) {
      s = substr($0, RSTART, RLENGTH); sub(/^(#|\/\/) */, "", s)
      split(s, p, /: */); print p[1], F":"(NR+1)":"p[2]
    }' "$fixtures/$f"
done < <(cd "$fixtures" && find . -type f | sed 's#^\./##') > "$out.exp"
while read -r kind key; do
  checked=$((checked+1))
  if grep -qxF "$key" "$out"; then hit=1; else hit=0; fi
  if [ "$kind" = ruleid ] && [ $hit -eq 0 ]; then echo "   НЕ СПІЙМАНО: $key"; fail=1; fi
  if [ "$kind" = ok ] && [ $hit -eq 1 ]; then echo "   ХИБНА ЗНАХІДКА: $key"; fail=1; fi
done < "$out.exp"
rm -f "$out.exp"
[ "$checked" -gt 0 ] || { echo "[codeintel] semgrep self-test: 0 анотацій — не зміряно" >&2; exit 3; }
[ $fail -eq 0 ] && echo "[codeintel] semgrep self-test: $checked анотацій, усі збігаються" || exit 1
