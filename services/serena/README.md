# codeintel-serena

Serena 2.1.0 with pyright, gopls and typescript-language-server, read-only, behind a small Caddy that
filters Host/Origin. Serena never sees project directories directly: `codeintel-serena-sync` rsyncs each
registry project (checkout + work trees, without `.git`, secrets, dumps, dependencies) into one volume per
parent directory, mounted read-only under the same absolute path. Roots, volumes, languages and
`project.yml` seeds are generated from the registry (`projects.py serena-override`, `serena-seed`).
`up.sh` (re)creates the stack and seeds; `down.sh [--volumes]`.
