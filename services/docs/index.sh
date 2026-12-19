#!/bin/sh
# Ідемпотентна (пере)індексація — по одній бібліотеці:
#   спільні бібліотеки — каталог docs/libraries.txt приватного оверлею (одна версія служить усім проєктам);
#   документи проєктів — бібліотека <project>-docs для кожного проєкту з блоком docs у реєстрі
#   codeintel-projects.yaml приватного оверлею (repo_path, branch, docs.paths, docs.options).
#   ./index.sh               — доіндексувати відсутнє/незавершене/порожнє, оновити <project>-docs
#                              (якщо змінився коміт), видалити все, чого немає ні в libraries.txt, ні в реєстрі
#   FORCE=1 ./index.sh       — переіндексувати все з нуля (--replace)
#   ./index.sh fastapi next  — лише названі (FORCE теж діє; прибирання не робиться)
#   DOCS_REF=dev ./index.sh <project>-docs — документи проєкту з іншої гілки (типово `branch` проєкту)
# Перед роботою: реєстр валідний, і кожна docs.libraries проєкту (name@version) є в libraries.txt —
# інакше код виходу 1 і жодної зміни індексу.
# Голих git/node/jq/python на хості не вживає: git — у alpine/git, JSON — node у контейнері сервісу,
# реєстр — bin/projects.sh (Python у контейнері graph).
# Код виходу 1, якщо хоч одна бібліотека після прогону не `completed` або має 0 документів.
set -eu
cd "$(dirname "$0")"
O="$(cd ../.. && pwd)"
PRIV="${CODEINTEL_PRIVATE_DIR:-$([ -d "$O/private" ] && echo "$O/private" || echo "$(cd "$O/.." && pwd)/codeintel-private")}"
LIBRARIES="${CODEINTEL_DOCS_LIBRARIES:-$PRIV/docs/libraries.txt}"   # catalogue of shared libraries (core: examples/private/docs/libraries.txt)

C=codeintel-docs
GIT_IMAGE=alpine/git:v2.47.2
FORCE=${FORCE:-0}
CLI="node dist/index.js --no-logo"
TAB=$(printf '\t')

docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null | grep -q true || ./up.sh

# Стан індексу: "ім'я<TAB>версія<TAB>статус<TAB>документів<TAB>URL-ів"
# (ім'я в нижньому регістрі, версія "" → "-").
state() {
  docker exec "$C" sh -c "$CLI list --output json 2>/dev/null" | docker exec -i "$C" node -e '
    let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{
      for (const l of JSON.parse(s||"[]")) for (const v of l.versions)
        console.log([l.name.toLowerCase(), v.version||"-", v.status, v.documentCount, v.uniqueUrlCount].join("\t"));
    });'
}

# Документи проєктів з реєстру: ім'я<TAB>repo<TAB>гілка<TAB>бібліотека<TAB>шляхи(,)<TAB>опції<TAB>бібліотеки(,)
PDOCS=$("$O/bin/projects.sh" docs) || { echo "!! реєстр проєктів невалідний — нічого не індексую" >&2; exit 1; }
CATALOG=$(grep -vE '^[[:space:]]*(#|$)' "$LIBRARIES" 2>/dev/null || true)
[ -n "$CATALOG" ] || { echo "$LIBRARIES порожній або відсутній (зразок — examples/private/docs/libraries.txt)" >&2; exit 1; }
# кожна бібліотека проєкту (name@version) мусить бути в каталозі
MISSING=$(printf '%s\n' "$PDOCS" | while IFS="$TAB" read -r pn _r _b _l _p _o plibs; do
  [ -n "$pn" ] || continue
  for nv in $(echo "$plibs" | tr ',' ' '); do
    n=${nv%@*}; v=${nv##*@}
    printf '%s\n' "$CATALOG" | awk -v n="$n" -v v="$v" 'tolower($1)==tolower(n) && $2==v {f=1} END {exit !f}' \
      || echo "  $pn: $nv"
  done
done)
if [ -n "$MISSING" ]; then
  echo "!! у libraries.txt немає бібліотек, названих у codeintel-projects.yaml (docs.libraries):" >&2
  echo "$MISSING" >&2; exit 1
fi
# Рядки бібліотек документів проєктів — у тому самому форматі, що libraries.txt
PLINES=$(printf '%s\n' "$PDOCS" | while IFS="$TAB" read -r pn _r _b plib _p popts _l; do
  if [ -n "$pn" ]; then echo "$plib - file:///src/$plib $popts"; fi
done)
LIBS=$(printf '%s\n%s\n' "$CATALOG" "$PLINES" | grep -v '^$')

# Копія docs-шляхів проєкту з гілки у том codeintel-docs-src:/<бібліотека> (репо — лише ro).
# Повертає 0, якщо коміт відрізняється від уже проіндексованого.
sync_project_docs() { # <бібліотека> <repo_path> <ref> <шляхи через пробіл>
  lib=${1:?}; repo=${2:?}; ref=${3:?}; paths=${4:?}
  docker run --rm -v "${repo}:${repo}:ro" -v codeintel-docs-src:/src --entrypoint sh "$GIT_IMAGE" -c "
    set -e
    git config --global --add safe.directory '*'
    cd '${repo}'
    sha=\$(git rev-parse --verify '${ref}^{commit}')
    old=\$(cat /src/${lib}.indexed-sha 2>/dev/null || true)
    rm -rf /src/${lib}.new && mkdir -p /src/${lib}.new
    # Захист у глибину: archive бере лише відстежене з названих тек, але секретні шаблони
    # виключаємо явно й після розпакування перевіряємо find (знахідка = зупинка, том не чіпаємо).
    git archive --format=tar \"\$sha\" -- ${paths} \
      ':(exclude,glob)**/.env*' ':(exclude,glob)**/secrets.env' ':(exclude,glob)**/deploy/**' \
      ':(exclude,glob)**/*.pem' ':(exclude,glob)**/*.key' ':(exclude,glob)**/_data/**' \
      ':(exclude,glob)**/.claude/**' | tar -x -C /src/${lib}.new
    bad=\$(find /src/${lib}.new \( -name '.env*' ! -name 'env.example' -o -name secrets.env \
      -o -name '*.pem' -o -name '*.key' -o -path '*/deploy/*' -o -path '*/_data/*' -o -path '*/.claude/*' \) -print)
    if [ -n \"\$bad\" ]; then echo \"!! секретні шаблони в копії, зупинка:\" >&2; echo \"\$bad\" >&2; rm -rf /src/${lib}.new; exit 2; fi
    echo \"\$sha\" > /src/${lib}.new/.source-sha
    rm -rf /src/${lib} && mv /src/${lib}.new /src/${lib}
    echo \"${lib}: ${ref} = \$sha (проіндексовано: \${old:-нічого})\" >&2
    [ \"\$sha\" != \"\$old\" ]"
}

mark_project_docs() { # <бібліотека>
  docker run --rm -v codeintel-docs-src:/src --entrypoint sh "$GIT_IMAGE" -c \
    "cp /src/${1:?}/.source-sha /src/${1:?}.indexed-sha"
}

ST=$(state)

printf '%s\n' "$LIBS" | while read -r name version url opts; do
  lname=$(echo "$name" | tr 'A-Z' 'a-z')
  if [ $# -gt 0 ]; then
    case " $* " in *" $name "*) ;; *) continue ;; esac
  fi
  have=$(printf '%s\n' "$ST" | awk -F"$TAB" -v n="$lname" -v v="$version" '$1==n && $2==v {print $3 ":" $4}')
  vflag=""; [ "$version" != "-" ] && vflag="--version $version"
  fresh=0; pdoc=$(printf '%s\n' "$PDOCS" | awk -F"$TAB" -v l="$name" '$4==l')
  if [ -n "$pdoc" ]; then
    pn=$(echo "$pdoc" | cut -f1); prepo=$(echo "$pdoc" | cut -f2); pref=$(echo "$pdoc" | cut -f3)
    ppaths=$(echo "$pdoc" | cut -f5 | tr ',' ' ')
    pref=${DOCS_REF:-$pref}
    rc=0; sync_project_docs "$name" "$prepo" "$pref" "$ppaths" || rc=$?
    case $rc in 0) fresh=1 ;; 1) ;; *) echo "!! копія $name не вдалась (rc=$rc), зупинка" >&2; exit 1 ;; esac
  fi
  case "$have" in
    completed:0|"") ;;                                 # порожньо або немає — індексувати
    completed:*) if [ "$FORCE" != 1 ] && [ "$fresh" = 0 ]; then
                   echo "== $name $version: уже проіндексовано (${have#completed:} док.), пропускаю"; continue
                 fi ;;
  esac
  echo "== $name $version: індексую $url ($(date -u +%FT%TZ))"
  docker exec -e LOG_LEVEL=INFO "$C" sh -c "$CLI scrape '$name' '$url' $vflag $opts --replace 2>&1" \
    | grep -vE 'onnxruntime|^[[:space:]]*$' | tail -3
  if [ -n "$pdoc" ]; then mark_project_docs "$name"; fi
done

# Прибирання: версії/бібліотеки, яких немає ні в libraries.txt, ні серед <project>-docs (лише при повному прогоні).
if [ $# -eq 0 ]; then
  WANT=$(printf '%s\n' "$LIBS" | awk '{print tolower($1) "\t" $2}')
  state | while IFS="$TAB" read -r n v s d u; do
    [ -n "$n" ] || continue
    if ! printf '%s\n' "$WANT" | grep -qxF "$(printf '%s\t%s' "$n" "$v")"; then
      echo "== видаляю застаріле: $n $v"
      if [ "$v" = "-" ]; then docker exec "$C" sh -c "$CLI remove '$n'"
      else docker exec "$C" sh -c "$CLI remove '$n' --version '$v'"; fi
    fi
  done
fi

echo "== стан індексу ($(date -u +%FT%TZ)):"
FINAL=$(state)
printf '%s\n' "$FINAL" | awk -F"$TAB" '{printf "  %-22s %-10s %-10s %6s док. %5s URL\n", $1, $2, $3, $4, $5}'
BAD=$(printf '%s\n' "$FINAL" | awk -F"$TAB" '$3!="completed" || $4==0 {print $1 " " $2}')
if [ -n "$BAD" ]; then echo "!! не завершено або порожньо: $BAD" >&2; exit 1; fi
