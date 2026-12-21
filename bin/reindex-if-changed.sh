#!/usr/bin/env bash
# Переіндексувати граф КОЖНОГО проєкту реєстру (codeintel-projects.yaml), якщо його гілка
# (`branch` реєстру) змінилась з останнього разу. Кличе launchd (install.sh watcher) кожні
# 5 хв. SHA гілки читається з файлів .git без git на хості. Проєкти — по черзі, кожен окремо: стан,
# невдачі й сповіщення одного не змішуються з іншим (переіндексація одна на всіх — замок reindex.sh).
#
# Після КОЖНОГО запуску пише стан свіжості графа проєкту (19.11.2026, після інциденту 18.11: scip-python
# падав OOM 119 разів поспіль мовчки, граф годинами описував старий коміт):
#   $STATUS_ROOT/<проєкт>/status.json — читає graph-сервер (graph_info.stale, попередження tests_for_change)
#   $STATUS_ROOT/<проєкт>/state       — внутрішній стан вотчера (рядки key=value; НЕ підключати через `.`)
#   $STATUS_ROOT/projects.tsv         — останній прочитаний перелік проєктів (запасний, якщо реєстр не читається)
# і показує системне сповіщення macOS, якщо граф ≠ гілці довше LAG_ALERT_SEC або невдач поспіль
# ≥ FAIL_ALERT_N (не частіше ALERT_EVERY_SEC), та одне «відновлено», коли граф наздогнав.
#
# Перевизначення для тесту (у launchd не задані): CODEINTEL_STATUS_DIR (корінь стану), CODEINTEL_REINDEX_CMD,
# CODEINTEL_TEST_PROJECTS (рядки «ім'я<TAB>repo<TAB>гілка» замість реєстру), CODEINTEL_TEST_LOCAL_SHA,
# CODEINTEL_TEST_GRAPH_SHA, CODEINTEL_LAG_ALERT_SEC, CODEINTEL_ALERT_EVERY_SEC, CODEINTEL_FAIL_ALERT_N,
# CODEINTEL_NOTIFY_CMD. З CODEINTEL_TEST_LOCAL_SHA вотчер не чіпає справжнього замка.
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"; export CODEINTEL_DIR="$O"
. "$O/bin/lib.sh"
set +e   # стан мусить записатись за будь-якого результату; помилки обробляються явно

STATUS_ROOT="${CODEINTEL_STATUS_DIR:-$O/.cache/graph-status}"
REINDEX_CMD="${CODEINTEL_REINDEX_CMD:-$O/services/graph/reindex.sh}"
LAG_ALERT_SEC="${CODEINTEL_LAG_ALERT_SEC:-900}"
ALERT_EVERY_SEC="${CODEINTEL_ALERT_EVERY_SEC:-1800}"
FAIL_ALERT_N="${CODEINTEL_FAIL_ALERT_N:-2}"
TEST_LOCAL="${CODEINTEL_TEST_LOCAL_SHA:-}"
SRV_IMG="codeintel-graph:scip2kuzu-3"
GIT_IMG="alpine/git:v2.47.2@sha256:062a01ad7a0eb17cff382bc5e26086b4d710e56dfdfdf001109a49b6d9bd378c"
lock="$O/.cache/reindex.lock"
[ -n "$TEST_LOCAL" ] && lock="$STATUS_ROOT/reindex.lock"
mkdir -p "$O/.cache" "$STATUS_ROOT"
now() { date -u +%FT%TZ; }
iso2epoch() { [ -n "$1" ] && date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$1" +%s 2>/dev/null || true; }
# launchd runs this with the PATH of the plist (install.sh watcher writes the installing shell's docker dir into it): say
# plainly which of the two it is — the binary is not on PATH, or the daemon does not answer
docker_ok=1; docker_why=""
if ! command -v docker >/dev/null 2>&1; then
  docker_ok=0; docker_why="docker not found in PATH=$PATH"
elif ! docker info >/dev/null 2>&1; then
  docker_ok=0; docker_why="docker not running (docker info failed)"
fi
[ "$docker_ok" = 1 ] || say "$(now) $docker_why"


# ---- перелік проєктів ----
list="$STATUS_ROOT/projects.tsv"
if [ -n "${CODEINTEL_TEST_PROJECTS:-}" ]; then
  projects="$CODEINTEL_TEST_PROJECTS"
elif [ "$docker_ok" = 1 ] && projects="$("$O/bin/projects.sh" watch 2>"$STATUS_ROOT/.projects.err")"; then
  printf '%s\n' "$projects" > "$list.tmp" && mv "$list.tmp" "$list"
else
  say "$(now) реєстр проєктів не прочитано ($( [ "$docker_ok" = 1 ] && head -c 300 "$STATUS_ROOT/.projects.err" || echo "$docker_why")); беру останній перелік $list"
  projects="$(cat "$list" 2>/dev/null)"
fi
[ -n "$projects" ] || { say "$(now) проєктів немає (ні реєстру, ні $list) — нічого не роблю"; exit 0; }

watch_one() ( # watch_one <ім'я> <repo_path> <гілка> — у підоболонці: змінні проєктів не змішуються
name="$1"; REPO="$2"; branch="$3"
STATUS_DIR="$STATUS_ROOT/$name"; mkdir -p "$STATUS_DIR"
last_built="$STATUS_DIR/graph-last-built"

# ---- попередній стан ----
st="$STATUS_DIR/state"
get() { [ -f "$st" ] && grep -m1 "^$1=" "$st" | cut -d= -f2- || true; }
fails="$(get consecutive_failures)"; fails="${fails:-0}"
last_success_at="$(get last_success_at)"; last_attempt_at="$(get last_attempt_at)"
last_error="$(get last_error)"; lag_since="$(get lag_since)"
last_alert_at="$(get last_alert_at)"; alert_active="$(get alert_active)"; alert_active="${alert_active:-0}"
graph_sha="$(get graph_sha)"; behind="$(get behind_commits)"; behind_pair="$(get behind_pair)"
note=""

# ---- гілка проєкту ----
sha="$TEST_LOCAL"
ref_file="$REPO/.git/refs/heads/$branch"
if [ -z "$sha" ]; then
  if [ -f "$ref_file" ]; then sha="$(tr -d '[:space:]' < "$ref_file")"
  elif [ -f "$REPO/.git/packed-refs" ]; then sha="$(awk -v r="refs/heads/$branch" '$2==r{print $1}' "$REPO/.git/packed-refs")"; fi
fi

read_graph_sha() {
  if [ -n "${CODEINTEL_TEST_GRAPH_SHA:-}" ]; then echo "$CODEINTEL_TEST_GRAPH_SHA"; return; fi
  [ "$docker_ok" = 1 ] || { echo "$graph_sha"; return; }
  local g; g="$(docker run --rm --network none -v codeintel-graph-db:/db:ro --entrypoint cat "$SRV_IMG" \
                 "/db/$name/CURRENT" 2>/dev/null | tr -d '[:space:]')"
  echo "${g:-$graph_sha}"
}

# ---- спроба переіндексації ----
if [ -z "$sha" ]; then
  say "$(now) [$name] не знайшов refs/heads/$branch у $REPO"; note="refs/heads/$branch not found"
elif [ "$(cat "$last_built" 2>/dev/null)" != "$sha" ]; then
  if [ "$docker_ok" = 0 ]; then
    say "$(now) [$name] $docker_why"; note="$docker_why"
  elif ! mkdir "$lock" 2>/dev/null; then
    say "$(now) [$name] уже йде інша переіндексація"; note="another reindex in progress"
  else
    trap 'rmdir "$lock" 2>/dev/null' EXIT
    say "$(now) [$name] $branch → ${sha:0:12}, переіндексую"
    last_attempt_at="$(now)"
    out="$(mktemp -t codeintel-reindex.XXXXXX)"
    "$REINDEX_CMD" --project "$name" "$sha" >"$out" 2>&1; rc=$?
    cat "$out"   # у лог launchd, як і раніше
    if [ "$rc" = 0 ]; then
      echo "$sha" > "$last_built"
      fails=0; last_success_at="$(now)"; last_error=""
      say "$(now) [$name] готово ${sha:0:12}"
    elif [ "$rc" = 75 ]; then
      note="reindex.sh lock held by another run"; say "$(now) [$name] reindex.sh зайнятий іншим запуском"
    else
      fails=$((fails + 1))
      tail_line="$(grep -v '^[[:space:]]*$' "$out" | tail -n 1 | cut -c1-160)"
      kind="rc=$rc"; [ "$rc" = 137 ] && kind="rc=137 (killed, OOM?)"
      grep -qiE 'out of memory|OOMKilled|exit code 137|Killed' "$out" && kind="$kind; OOM in log"
      last_error="$kind: $tail_line"
      say "$(now) [$name] reindex.sh упав ($kind), невдач поспіль: $fails — спробую наступного разу"
    fi
    rm -f "$out"
    rmdir "$lock" 2>/dev/null; trap - EXIT
  fi
fi

# ---- свіжість ----
graph_sha="$(read_graph_sha)"
t="$(date +%s)"
if [ -n "$sha" ] && [ -n "$graph_sha" ] && [ "$sha" = "$graph_sha" ]; then
  stale=false; lag_since=""; behind=0; behind_pair="$graph_sha..$sha"; fails=0
  if [ -z "$last_success_at" ] && [ "$docker_ok" = 1 ] && [ -z "${CODEINTEL_TEST_GRAPH_SHA:-}" ]; then
    # перший запуск після встановлення: успіх = час побудови поточного графа (DONE)
    last_success_at="$(docker run --rm --network none -v codeintel-graph-db:/db:ro --entrypoint cat \
                       "$SRV_IMG" "/db/$name/$graph_sha/DONE" 2>/dev/null | tr -d '[:space:]')"
  fi
else
  stale=true
  if [ -z "$lag_since" ]; then
    m=""   # відставання почалось, коли гілка зрушила (mtime посилання), інакше — зараз
    [ -z "$TEST_LOCAL" ] && [ -f "$ref_file" ] && m="$(date -u -r "$(stat -f %m "$ref_file")" +%FT%TZ)"
    lag_since="${m:-$(now)}"
  fi
  # скільки комітів позаду — лише коли пара змінилась (один короткий alpine/git)
  if [ -n "$sha" ] && [ -n "$graph_sha" ] && [ "$behind_pair" != "$graph_sha..$sha" ] && [ "$docker_ok" = 1 ]; then
    b="$(docker run --rm --network none -v "$REPO:$REPO:ro" -w "$REPO" "$GIT_IMG" -c safe.directory='*' \
         rev-list --count "$graph_sha..$sha" 2>/dev/null | tr -d '[:space:]')"
    case "$b" in ''|*[!0-9]*) behind="";; *) behind="$b";; esac
    behind_pair="$graph_sha..$sha"
  fi
fi
lag_sec=0; ls_e="$(iso2epoch "$lag_since")"; [ -n "$ls_e" ] && lag_sec=$((t - ls_e))

# ---- сповіщення ----
notify() { # notify <subtitle> <message>
  if [ -n "${CODEINTEL_NOTIFY_CMD:-}" ]; then "$CODEINTEL_NOTIFY_CMD" "$1" "$2"; return; fi
  local s="${1//\"/\'}" m="${2//\"/\'}"
  osascript -e "display notification \"$m\" with title \"codeintel-graph\" subtitle \"$s\" sound name \"Basso\"" >/dev/null 2>&1
}
want=0; why=""
if [ "$stale" = true ] && [ "$lag_sec" -ge "$LAG_ALERT_SEC" ]; then want=1; why="позаду $branch $((lag_sec / 60)) хв"; fi
if [ "$fails" -ge "$FAIL_ALERT_N" ]; then want=1; why="${why:+$why, }$fails невдач поспіль"; fi
if [ "$want" = 1 ]; then
  la="$(iso2epoch "$last_alert_at")"
  if [ -z "$la" ] || [ $((t - la)) -ge "$ALERT_EVERY_SEC" ]; then
    msg="[$name] граф ${graph_sha:0:8} ≠ $branch ${sha:0:8}${behind:+ (позаду $behind комітів)}. ${last_error:+${last_error:0:90}. }tests_for_change може бути неповним. Лог: .cache/reindex.log"
    notify "[$name] Граф відстає: $why" "$msg"; rcn=$?
    last_alert_at="$(now)"; alert_active=1
    say "$(now) СПОВІЩЕННЯ (osascript rc=${rcn}) «[$name] Граф відстає: ${why}» — ${msg}"
  fi
elif [ "$alert_active" = 1 ] && [ "$stale" = false ]; then
  msg="[$name] граф = $branch ${sha:0:8}, tests_for_change знову повний"
  notify "[$name] Граф відновлено" "$msg"; rcn=$?
  alert_active=0; last_alert_at=""
  say "$(now) СПОВІЩЕННЯ (osascript rc=${rcn}) «[$name] Граф відновлено» — ${msg}"
fi

# ---- запис стану (атомарно, rename у тому самому каталозі) ----
clean() { printf '%s' "$1" | tr -d '\000-\037"\\' | cut -c1-240; }
last_error="$(clean "$last_error")"
tmp="$STATUS_DIR/.state.tmp"
{
  echo "consecutive_failures=$fails"; echo "last_success_at=$last_success_at"
  echo "last_attempt_at=$last_attempt_at"; echo "last_error=$last_error"; echo "lag_since=$lag_since"
  echo "last_alert_at=$last_alert_at"; echo "alert_active=$alert_active"; echo "graph_sha=$graph_sha"
  echo "behind_commits=$behind"; echo "behind_pair=$behind_pair"
} > "$tmp" && mv "$tmp" "$st"
js() { if [ -n "$1" ]; then printf '"%s"' "$1"; else printf null; fi; }
num() { if [ -n "$1" ]; then printf '%s' "$1"; else printf null; fi; }
tmp="$STATUS_DIR/.status.json.tmp"
cat > "$tmp" <<EOF
{
  "project": "$name",
  "branch": "$branch",
  "updated_at": "$(now)",
  "local_sha": $(js "$sha"),
  "graph_sha": $(js "$graph_sha"),
  "stale": $stale,
  "behind_commits": $(num "$behind"),
  "lag_since": $(js "$lag_since"),
  "lag_seconds": $lag_sec,
  "last_success_at": $(js "$last_success_at"),
  "last_attempt_at": $(js "$last_attempt_at"),
  "consecutive_failures": $fails,
  "last_error": $(js "$last_error"),
  "note": $(js "$(clean "$note")"),
  "alert_active": $([ "$alert_active" = 1 ] && echo true || echo false),
  "last_alert_at": $(js "$last_alert_at")
}
EOF
chmod 644 "$tmp"; mv "$tmp" "$STATUS_DIR/status.json"
)

printf '%s\n' "$projects" | while IFS="$(printf '\t')" read -r p_name p_repo p_branch; do
  [ -n "$p_name" ] || continue
  watch_one "$p_name" "$p_repo" "$p_branch" </dev/null
done
exit 0
