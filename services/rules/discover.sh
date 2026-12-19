#!/usr/bin/env bash
# Хост-частина discovery структури (DESIGN 15.10): Semgrep-оцінювачі на копії КОМІТУ й (за --with-guards) сторожі проєкту.
#
#   services/rules/discover.sh --project <ім'я> [--commit <sha>] [--with-guards] [--tree <чекаут>]
#
# На хості лише git, docker, curl, jq (і make через прогонник сторожів). Дерево проєкту не змінюється: скрипт сканує
# `git archive <sha>` → санітизована копія (bin/safe-copy.sh, фільтр secret-excludes.txt) у <оверлей>/.cache/copies/, а
# `git status` дерева до й після порівнює.
#
# 1. discovery для коміту: береться запис, що вже є в історії сервісу (GET .../discoveries), інакше рахується голова гілки
#    реєстру (POST); коміт, що не є головою й не мав discovery, — відмова з поясненням (сервіс рахує лише голову).
# 2. самоперевірка правил discovery/semgrep (bin/semgrep-selftest.sh з фікстурами discovery/semgrep/fixtures) і скан копії:
#    набір `discovery-semgrep`, canonical-json, rule_id каталогу — з metadata.rule правила. Теки скану — шар domain проєкту (назви й
#    аліаси шару віддає сервіс: structure.detail.scopes за scope_layer із bindings.yaml); у коміті їх немає — «не застосовно», не помилка. Скан 0 файлів у наявних теках або збій самоперевірки —
#    «не зміряно» (--tool-error), а не зелене.
# 3. --with-guards: прогонник проєкту (runners/<проєкт>.sh --tree <чекаут> --commit <sha> --branch <гілка реєстру> --dirty false) — лише
#    коли HEAD чекаута = <sha> (гілка чи відділена голова — байдуже: прогони йдуть під гілкою реєстру й комітом discovery) і дерево
#    чисте (інакше відмова зі списком файлів); `git status` — з --no-optional-locks, index.lock у дереві проєкту не береться. Інакше друкується
#    причина й команда. Чекаут — головний із реєстру, або --tree <каталог> (робоче дерево wt-* того самого репозиторію: його
#    запускає агент проєкту зі свого дерева; сервіс і Semgrep усе одно беруть КОМІТ голови гілки реєстру).
# 4. PUT .../discoveries/{id} з переліком прогонів. Налаштувань це не торкається: сервіс не дає хост-частині такого права.
# RULES_URL — інша адреса сервісу (як у bin/rules-report.sh).
set -euo pipefail
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
RULES_DIR="$O/services/rules"

project=""; want_commit=""; with_guards=0; tree_arg=""
while [ $# -gt 0 ]; do
  case "$1" in
    --project) project="${2:?--project потребує імені}"; shift 2 ;;
    --commit) want_commit="${2:?--commit потребує sha}"; shift 2 ;;
    --with-guards) with_guards=1; shift ;;
    --tree) tree_arg="${2:?--tree потребує каталогу}"; shift 2 ;;
    *) die "невідомий прапорець: $1 (використання: discover.sh --project <ім'я> [--commit <sha>] [--with-guards] [--tree <чекаут>])" ;;
  esac
done
[ -n "$project" ] || die "потрібен --project <ім'я>"
for c in git docker curl jq; do command -v "$c" >/dev/null 2>&1 || die "потрібен $c"; done
load_secrets
unset CODEINTEL_OWNER_TOKEN   # ключ власника не їде ні з яким запитом скрипта
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"

row="$("$O/bin/projects.sh" watch | awk -F'\t' -v n="$project" '$1==n{print; f=1} END{exit !f}')" || die "проєкт $project не в реєстрі"
repo="$(printf '%s' "$row" | cut -f2)"; branch="$(printf '%s' "$row" | cut -f3)"
[ -d "$repo/.git" ] || [ -f "$repo/.git" ] || die "$repo не є деревом git"
if [ -n "$want_commit" ]; then
  sha="$(git -C "$repo" rev-parse --verify --quiet "$want_commit^{commit}")" || die "коміту $want_commit немає в $repo"
else
  sha="$(git -C "$repo" rev-parse --verify --quiet "refs/heads/$branch^{commit}")" || die "гілки $branch немає в $repo"
fi
# чекаут, який міряють сторожі: головний із реєстру або --tree (те саме сховище, перевіряється за спільним каталогом git)
gtree="$repo"
if [ -n "$tree_arg" ]; then
  gtree="$(git -C "$tree_arg" rev-parse --show-toplevel 2>/dev/null)" || die "--tree $tree_arg не є деревом git"
  [ "$(git -C "$gtree" rev-parse --path-format=absolute --git-common-dir)" = "$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)" ] \
    || die "--tree $gtree не з того сховища, що $repo (реєстр проєкту $project)"
fi
before="$(git --no-optional-locks -C "$gtree" status --porcelain)"
if [ "$with_guards" -eq 1 ] && [ -n "$before" ]; then   # uncommitted code must never be measured as the commit
  echo "discover.sh: у дереві $gtree є незакомічені зміни — сторожі міряли б не коміт ${sha:0:12}:" >&2
  printf '%s\n' "$before" | head -20 | sed 's/^/   /' >&2
  die "закоміть або прибери їх (чи прибери --with-guards) і повтори"
fi
started="$(date +%s)"

url="${RULES_URL:-http://rules.codeintel.localhost}"
hdr="$(mktemp -t codeintel-hdr.XXXXXX)"; out="$(mktemp -t codeintel-out.XXXXXX)"; work="$(mktemp -d -t codeintel-discover.XXXXXX)"
trap 'rm -rf "$hdr" "$out" "$work"' EXIT
chmod 600 "$hdr"; printf 'X-Codeintel-Token: %s\n' "$CODEINTEL_PROXY_TOKEN" > "$hdr"
# api <метод> <шлях> [тіло json]: друкує тіло відповіді в $out, повертає HTTP-код
api() {
  local method="$1" path="$2"; shift 2
  local args=(-s -o "$out" -w '%{http_code}' --max-time 300 -H @"$hdr" -X "$method")
  [ $# -eq 0 ] || args+=(-H 'Content-Type: application/json' --data-binary "$1")
  curl "${args[@]}" "$url$path" || true
}

# ---- 1. discovery цього коміту -------------------------------------------------------------------------------
code="$(api GET "/api/projects/$project/discoveries?limit=200")"
[ "$code" = 200 ] || die "історія discovery недоступна: HTTP $code"
did="$(jq -r --arg c "$sha" '[.discoveries[]|select(.commit==$c and .status=="ok")][0].id // empty' "$out")"
if [ -z "$did" ]; then
  [ -z "$want_commit" ] || [ "$sha" = "$(git -C "$repo" rev-parse "refs/heads/$branch")" ] \
    || die "для коміту $sha не було discovery, а сервіс рахує лише голову гілки $branch: порахуй його, коли коміт був головою"
  code="$(api POST "/api/projects/$project/discoveries")"
  case "$code" in 200|202) ;; *) cat "$out"; die "discovery не пораховано: HTTP $code" ;; esac
  did="$(jq -r '.discovery_id // empty' "$out")"; got="$(jq -r '.commit // empty' "$out")"
  [ -n "$did" ] && [ "$got" = "$sha" ] || die "сервіс порахував коміт ${got:-?}, а не $sha: гілка рухалась, повтори"
fi
say "discovery #$did, коміт ${sha:0:12}"

# ---- 2. Semgrep-оцінювачі на копії коміту ----------------------------------------------------------------------
SG_IMAGE="$(sed -n 's/^CI_SG_IMAGE *:= *//p' "$O/codeintel.mk" | head -1)"
[ -n "$SG_IMAGE" ] || die "не прочитав CI_SG_IMAGE з codeintel.mk"
sg_version="$(printf '%s' "$SG_IMAGE" | sed -n 's/^[^:]*:\([0-9][0-9.]*\).*/\1/p')"
tree="$work/tree"; copy="$O/.cache/copies/discovery-$project-$sha"
mkdir -p "$tree"
git -C "$repo" archive "$sha" | tar -x -C "$tree"
"$O/bin/safe-copy.sh" --project "$project" "$tree" "$copy" || die "санітизована копія не вдалась (код $?)"
runs=()
submit() { # submit <файл|-> [--tool-error N]: набір discovery-semgrep на коміті discovery; додає run_id у runs
  local file="$1"; shift
  local reply
  reply="$(RULES_TOOL=semgrep RULES_TRIGGER=agent "$O/bin/rules-report.sh" "$project" discovery-semgrep "$file" --format canonical-json \
    --dir "$repo" --commit "$sha" --branch "$branch" --dirty false "$@")" || { echo "$reply"; return 1; }
  local id; id="$(printf '%s' "$reply" | grep -Eo '"run_id": *[0-9]+' | grep -Eo '[0-9]+' | head -1 || true)"
  [ -z "$id" ] || runs+=("$id")
}
rules_dir="$RULES_DIR/discovery/semgrep"
# Per-step state, so one failing step does not hide the others (the PUT carries only ok|error|partial; the steps go to the log):
#   semgrep: ok | na (nothing to scan: not an error) | unmeasured;  guards: skipped | ok | failed
sg_state=ok; guards_state=skipped; sg_note=""
# The scope of a rule file: the directories of the layer its binding names (bindings.yaml scope_layer), resolved by the service from
# the approach and layer_aliases (structure.detail.scopes: rule id -> directory names). The rule file keeps its default scope in
# `paths.include`; here it is replaced by the project's directories, in a copy.
scopes="{}"; scopes_known=0
# The structure step runs after the discovery is recorded and takes tens of seconds (it reads the commit's imports and asks the
# graph), so a fresh discovery has no structure yet: poll for it, bounded by RULES_STRUCTURE_WAIT_S (default 180; 0 = no wait).
wait_s="${RULES_STRUCTURE_WAIT_S:-180}"; waited=0
while :; do
  code="$(api GET "/api/projects/$project/discoveries/$did")"
  if [ "$code" = 200 ] && jq -e '.structure.detail.scopes | type == "object"' "$out" >/dev/null 2>&1; then
    scopes_known=1; scopes="$(jq -c '.structure.detail.scopes' "$out")"; break
  fi
  [ "$waited" -lt "$wait_s" ] || break
  [ "$waited" -gt 0 ] || echo "── очікую крок структури discovery #$did (до ${wait_s} с, RULES_STRUCTURE_WAIT_S)"
  sleep 2; waited=$((waited + 2))
done
if [ "$scopes_known" -eq 0 ]; then
  sg_note="крок структури discovery #$did не завершився за ${waited} с (HTTP $code): теки шарів правил невідомі; повтори пізніше або збільш RULES_STRUCTURE_WAIT_S"
fi
scan_rules="$work/semgrep-rules"; mkdir -p "$scan_rules"
scanned_files=(); na_notes=()
if [ "$scopes_known" -eq 1 ]; then
  for f in "$rules_dir"/*.yml; do
    rule="$(grep -hEo 'metadata: *\{rule: *[A-Z]+-[0-9]+\}' "$f" | grep -Eo '[A-Z]+-[0-9]+' | head -1)"
    if ! jq -e --arg r "$rule" 'has($r)' <<<"$scopes" >/dev/null; then   # the binding names no layer: the default scope of the file
      cp "$f" "$scan_rules/$(basename "$f")"; scanned_files+=("$(basename "$f")"); continue
    fi
    names=(); present=()
    while IFS= read -r n; do [ -z "$n" ] || names+=("$n"); done < <(jq -r --arg r "$rule" '.[$r][]' <<<"$scopes")
    for n in ${names[@]+"${names[@]}"}; do
      printf '%s' "$n" | grep -Eq '^[A-Za-z0-9_.@-]+(/[A-Za-z0-9_.@-]+)*$' || { sg_note="недопустима назва теки шару: $n"; break 2; }
      [ -z "$(find "$copy" -type d -path "*/$n" -print -quit)" ] || present+=("$n")
    done
    if [ "${#present[@]}" -eq 0 ]; then
      na_notes+=("$rule: у коміті немає тек шару domain (перевірено: ${names[*]:-шару немає в підході проєкту})")
      continue
    fi
    inc="$(printf '"**/%s/**", ' "${present[@]}")"; inc="[${inc%, }]"
    sed "s#include: \[\"\*\*/domain/\*\*\"\]#include: $inc#" "$f" > "$scan_rules/$(basename "$f")"
    scanned_files+=("$(basename "$f") → ${present[*]}")
  done
fi
if [ "$scopes_known" -eq 0 ] || [ -n "$sg_note" ]; then
  sg_state=unmeasured
  echo "── semgrep: не зміряно — ${sg_note:-сервіс не віддав теки шарів правил (структуру коміту не пораховано або сервіс старіший за цю версію скрипта)}"
  submit - --tool-error 3 || true
elif [ -z "$(ls "$scan_rules")" ]; then
  sg_state=na
  printf '── semgrep: не застосовно — %s\n' "${na_notes[@]}"
elif ! "$O/bin/semgrep-selftest.sh" "$RULES_DIR/discovery" "$SG_IMAGE" "$rules_dir/fixtures"; then
  echo "── самоперевірка правил discovery не пройшла: Semgrep-оцінювачі не зміряно"
  submit - --tool-error 3 || true
  sg_state=unmeasured
else
  [ "${#na_notes[@]}" -eq 0 ] || printf '── semgrep: не застосовно — %s\n' "${na_notes[@]}"
  json="$work/semgrep.json"; log="$work/semgrep.log"
  set +e
  docker run --rm --network none --cpus 2 --memory 2g -v "$copy:/src:ro" -v "$scan_rules:/rules:ro" -w /src \
    -e SEMGREP_SEND_METRICS=off "$SG_IMAGE" semgrep scan --metrics=off --disable-version-check --no-git-ignore \
    --config /rules --json . > "$json" 2> "$log"
  rc=$?
  set -e
  files="$(jq -r '.paths.scanned | length' "$json" 2>/dev/null || echo 0)"
  if [ "$rc" -ge 125 ] && [ "$rc" -le 127 ]; then
    submit - --tool-error "$rc" || true; sg_state=unmeasured
    echo "── semgrep: не зміряно — docker завершився з кодом $rc"
  elif [ -z "$files" ] || [ "$files" -eq 0 ]; then
    # there IS an in-scope directory but nothing was scanned: a failed mount or a broken scope stays red
    echo "── semgrep: просканано 0 файлів у теках шару (${scanned_files[*]}) — не зміряно"
    submit - --tool-error 3 || true; sg_state=unmeasured
  else
    # id правил каталогу, які виконано (metadata.rule з файлів правил, що пішли в скан): перевірка є, навіть коли знахідок 0;
    # правило без тек шару в коміті не «виконано» — воно не застосовне
    checked="$(grep -hEo 'metadata: *\{rule: *[A-Z]+-[0-9]+\}' "$scan_rules"/*.yml | grep -Eo '[A-Z]+-[0-9]+' | sort -u | jq -R . | jq -sc .)"
    jq -c --argjson checked "$checked" --arg ver "$sg_version" '
      {tool:"semgrep", tool_version:$ver, tests_total:($checked|length), checked_rules:$checked,
       findings:[.results[] | {rule_id:(.extra.metadata.rule // empty), path:.path, line:.start.line,
                              message:(.extra.message // .check_id)}]}' "$json" > "$work/canonical.json"
    echo "── semgrep: ${scanned_files[*]}; файлів $files, знахідок $(jq '.findings|length' "$work/canonical.json")"
    submit "$work/canonical.json" || sg_state=unmeasured
  fi
fi

# ---- 3. сторожі проєкту (лише на потрібному коміті) -------------------------------------------------------------
if [ "$with_guards" -eq 1 ]; then
  runner="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}/rules/runners/$project.sh"   # private overlay
  if [ ! -x "$runner" ]; then
    echo "── --with-guards: прогонника $runner немає"
  elif [ "$(git -C "$gtree" rev-parse HEAD)" != "$sha" ]; then
    echo "── --with-guards пропущено: HEAD чекаута $gtree ($(git -C "$gtree" rev-parse --short HEAD)) не є ${sha:0:12}, а сторожі міряють чекаут."
    echo "   Перейди в чекаут цього коміту й виконай: $runner --tree <каталог>"
  else
    guards_log="$work/guards.log"
    # the runs are filed under the discovery's registry branch and commit: a worktree cannot check out the registry branch,
    # so its own branch (or a detached HEAD) says nothing about where the runs belong
    "$runner" --tree "$gtree" --commit "$sha" --branch "$branch" --dirty false | tee "$guards_log" && guards_state=ok || guards_state=failed
    while read -r id; do runs+=("$id"); done < <(grep -Eo '"run_id": *[0-9]+' "$guards_log" | grep -Eo '[0-9]+' | sort -un || true)
  fi
fi

# ---- 4. хост-частина в сервіс -------------------------------------------------------------------------------------------
# The status says what the steps say together: ok (nothing failed; a step that does not apply is not a failure), partial (some
# step was measured and another was not), error (a step failed and none was measured). The per-step line is the exact account.
measured=0; failed=0
[ "$sg_state" != ok ] || measured=$((measured + 1))
[ "$sg_state" != unmeasured ] || failed=$((failed + 1))
[ "$guards_state" != ok ] || measured=$((measured + 1))
[ "$guards_state" != failed ] || failed=$((failed + 1))
if [ "$failed" -eq 0 ]; then status=ok; elif [ "$measured" -gt 0 ]; then status=partial; else status=error; fi
echo "── кроки: semgrep=$sg_state, сторожі=$guards_state → статус $status"
duration_ms=$(( ($(date +%s) - started) * 1000 ))
runs_json="$({ printf '%s\n' ${runs[@]+"${runs[@]}"} | grep -E '^[0-9]+$' || true; } | jq -sc 'map(tonumber)|unique' 2>/dev/null || echo '[]')"
[ -n "$runs_json" ] || runs_json='[]'
body="$(jq -nc --arg commit "$sha" --arg status "$status" --argjson runs "$runs_json" --arg ver "$sg_version" --argjson ms "$duration_ms" \
  '{commit:$commit, status:$status, runs:$runs, tools:{semgrep:$ver}, duration_ms:$ms}')"
code="$(api PUT "/api/projects/$project/discoveries/$did" "$body")"
cat "$out"; echo
[ "$code" = 200 ] || die "хост-частину відхилено: HTTP $code"

after="$(git --no-optional-locks -C "$gtree" status --porcelain)"
[ "$before" = "$after" ] || echo "discover.sh: УВАГА: git status дерева $gtree змінився під час прогону" >&2
say "готово: discovery #$did, прогони [${runs[*]:-}], статус $status"
[ "$status" = ok ]
