#!/usr/bin/env bash
# Підняти codeintel-worklog (ідемпотентно); збирає образ, якщо його немає або змінився код.
# Токен проксі — із secrets.env ядра. Проєкти — worklog/projects.yaml приватного оверлею ($CODEINTEL_PRIVATE_DIR),
# seed — worklog/seed там само. Секрети проєктів — secrets/<файл> поруч (у .gitignore) або файл у репозиторії
# проєкту (jira.repo_env, лише читання; репозиторій — з реєстру оверлею). Запис у Jira вмикається в projects.yaml
# (writes_enabled: true) — лише словом власника проєкту — і цим самим ./up.sh.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export CODEINTEL_DIR="${CODEINTEL_DIR:-$(cd "$HERE/../.." && pwd)}"
. "$CODEINTEL_DIR/bin/lib.sh"
if [ -z "${CODEINTEL_GENERATE_ONLY:-}" ] && [ -n "$(docker ps -aq --filter label=com.docker.compose.project=codeintel)" ]; then
  echo "[codeintel] the single compose project codeintel is active: use <core>/up.sh <service> (this script would start a second project with the same container names)" >&2; exit 1
fi
load_secrets
[ -n "${CODEINTEL_PROXY_TOKEN:-}" ] || die "немає CODEINTEL_PROXY_TOKEN — спершу ./install.sh proxy"
export CODEINTEL_PROXY_TOKEN
export WORKLOG_PROJECTS_FILE="${WORKLOG_PROJECTS_FILE:-$PRIV/worklog/projects.yaml}"
export WORKLOG_SEED_DIR="${WORKLOG_SEED_DIR:-$PRIV/worklog/seed}"
[ -f "$WORKLOG_PROJECTS_FILE" ] || die "немає $WORKLOG_PROJECTS_FILE (зразок — examples/private/worklog/projects.yaml)"
mkdir -p "$WORKLOG_SEED_DIR"
mkdir -p "$HERE/secrets" && chmod 700 "$HERE/secrets"
docker volume create codeintel-worklog-data >/dev/null
docker compose -p codeintel-worklog -f "$HERE/compose.yaml" build -q
pyrun() { docker run --rm --network none -e PYTHONDONTWRITEBYTECODE=1 -v "$HERE/server:/o:ro" \
  -v "$WORKLOG_PROJECTS_FILE:/p.yaml:ro" -w /o --entrypoint python codeintel-worklog:0.1.0 /o/projects.py /p.yaml "$@"; }
# Закриття днів із комітами: .git проєктів з day_close.git монтується лише для читання, гілка — з реєстру оверлею.
GIT_IDS="$(pyrun git-projects)" || die "projects.yaml невалідний (див. вище)"
# Файли секретів у репозиторіях проєктів (jira.repo_env): лише читання, під іменем jira.secrets.
REPO_ENVS="$(pyrun repo-env)" || die "projects.yaml невалідний (див. вище)"
OV="$CODEINTEL_DIR/.cache/worklog-compose.git.yaml"; mkdir -p "$CODEINTEL_DIR/.cache"
{ echo "services:"; echo "  codeintel-worklog:"; echo "    volumes:"; BR=""; n=0
  for id in $GIT_IDS; do
    repo="$(project_repo "$id")" || die "day_close.git: проєкту $id немає в реєстрі оверлею"
    branch="$("$CODEINTEL_DIR/bin/projects.sh" watch | awk -F'\t' -v n="$id" '$1==n{print $3}')"
    echo "      - $repo/.git:/run/worklog-git/$id:ro"; BR="$BR${BR:+,}$id=$branch"; n=$((n + 1))
  done
  while IFS=$'\t' read -r id renv sec; do
    [ -n "$id" ] || continue
    repo="$(project_repo "$id")" || die "jira.repo_env: проєкту $id немає в реєстрі оверлею"
    [ -f "$repo/$renv" ] || die "немає $repo/$renv (jira.repo_env проєкту $id)"
    echo "      - $repo/$renv:/run/worklog-secrets-repo/$sec:ro"; n=$((n + 1))
  done <<< "$REPO_ENVS"
  [ $n -gt 0 ] || echo "      []"
  echo "    environment:"; echo "      WORKLOG_GIT_BRANCHES: \"$BR\""; } > "$OV.tmp" && mv "$OV.tmp" "$OV"
[ -z "${CODEINTEL_GENERATE_ONLY:-}" ] || exit 0   # <core>/up.sh: override written, image built
docker compose -p codeintel-worklog -f "$HERE/compose.yaml" -f "$OV" up -d --build --force-recreate
say "worklog піднято; проєкти й writes_enabled — $WORKLOG_PROJECTS_FILE (журнал: docker logs codeintel-worklog)"
