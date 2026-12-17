#!/bin/sh
# Idempotent: puts a project.yml into the volume codeintel-serena-data for every mirrored directory of the
# registry projects (the checkout and its work trees, serena.mirror) and for each mirror root itself.
# Why: without it Serena creates project.yml on the first activation and, non-interactively, enables ONLY
# one language — the most frequent one; the others then do not work. Languages per project: serena.languages
# or the graph indexers (codeintel-projects.yaml); ignored_paths: serena.ignored_paths.
# Existing project.yml files are kept; --force rewrites all. Writes only to /data (the volume). The mirror has
# no .git, so the criterion is the directory itself.
set -eu
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1
O="${CODEINTEL_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
SPEC="$("$O/bin/projects.sh" serena-seed)"   # root<TAB>pattern<TAB>languages(,)<TAB>ignored(,); empty pattern = the root
docker exec -e FORCE="$FORCE" -e SPEC="$SPEC" codeintel-serena sh -eu -c '
TAB=$(printf "\t")
quote_list() { # a,b -> "a", "b"
  out=""; old=$IFS; IFS=,
  for x in $1; do out="$out${out:+, }\"$x\""; done
  IFS=$old; printf "%s" "$out"
}
printf "%s\n" "$SPEC" | while IFS="$TAB" read -r root pat langs ignored; do
  [ -n "$root" ] || continue
  if [ -z "$pat" ]; then
    # the root itself: no language servers (Serena would otherwise start them over the whole mirror)
    name=$(basename "$root"); meta="/data/projects/$name/.serena"
    if [ ! -f "$meta/project.yml" ] || [ "$FORCE" = 1 ]; then
      mkdir -p "$meta"
      printf "project_name: \"%s\"\nlanguage_servers: []\nread_only: true\n" "$name" > "$meta/project.yml"
      echo "seed  $name (no language servers)"
    fi
    continue
  fi
  for d in "$root"/$pat; do
    [ -d "$d" ] || continue
    name=$(basename "$d")
    meta="/data/projects/$name/.serena"
    if [ -f "$meta/project.yml" ] && [ "$FORCE" != 1 ]; then
      echo "keep  $name"; continue
    fi
    mkdir -p "$meta"
    cat > "$meta/project.yml" <<YML
# Згенеровано seed-projects.sh (codeintel overlay). Лише читання.
project_name: "$name"
language_servers: [$(quote_list "$langs")]
encoding: "utf-8"
ignore_all_files_in_gitignore: true
ignored_paths: [$(quote_list "$ignored")]
read_only: true
YML
    echo "seed  $name"
  done
done
'
