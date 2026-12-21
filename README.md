# codeintel — local code intelligence for AI coding agents

codeintel is a self-hosted overlay that gives AI coding agents (Claude Code, Codex, Gemini CLI, Cursor, …)
facts about your code instead of guesses: a code graph built from SCIP indexes, "which tests does this
change affect", live language-server navigation, documentation of the exact library versions you use,
architecture rules with their check results, and a work log. Everything runs locally in Docker and is
reached over MCP (streamable HTTP) through a local reverse proxy with a token header. Every server speaks
MCP specification 2026-07-28 (stateless: the version in the `MCP-Protocol-Version` header, no handshake) and
still serves clients of the handshake era (`initialize`, up to 2025-11-25) on the same endpoint.

It is an **overlay**: it lives outside your repositories, adds nothing to them except two git-ignored
symlinks (optional agent instructions) and an optional `-include` line in a Makefile. A developer without
the overlay sees no difference.

## Why

Agents navigate code by grep and memory. That fails in predictable ways: a renamed symbol is missed, a
test that reads a file as text is not selected, an API of a library version you do not use is quoted,
an architecture rule is "remembered" differently every session. codeintel turns those into tools with
answers that can be checked:

- `who_calls`, `callees`, `find_symbol`, `file_outline`, `cypher` over a graph of one commit;
- `tests_for_change(files)` — the test files a diff can break: symbol references at file level, tests that
  read files or directories as text, tests that call HTTP routes declared by a changed router, tests that
  reach code opening its own database connection (from a cleanup registry), helpers expanded;
- freshness: every graph answer says whether the graph is behind the branch it describes;
- live symbol navigation of the working tree (Serena + language servers), read-only;
- library documentation pinned to the versions in your lock files (Grounded Docs), no cloud;
- an architecture rules catalogue, per-project settings and check results (`rules_for`, `findings`,
  `run_compare`), fed by your own guards;
- guards: import-linter, depguard (golangci-lint), dependency-cruiser and Semgrep with self-tested rules;
- a work log with real intervals per ticket and optional Jira worklog sync (writes off by default).

## Architecture

```
 agent (MCP client)
   │  http://<service>.codeintel.localhost/mcp   + header X-Codeintel-Token
   ▼
 dev-proxy (Caddy, :80/:443, network dev-proxy_default) ── 403 without the token
   │
   ├── codeintel-graph   :8811  SCIP -> Kuzu graph, tests_for_change         (read-only volumes)
   ├── codeintel-serena  :9121  Serena + pyright/gopls/tsserver on a mirror   (read-only)
   ├── codeintel-docs    :6280  Grounded Docs, full-text, --read-only MCP
   ├── codeintel-rules   :8814  rules catalogue, settings, check results (+ browser page)
   ├── codeintel-worklog :8813  work intervals, Jira sync (+ browser page)
   └── codeintel-portal  :8815  home page https://codeintel.localhost, single sign-in for the browser pages

 launchd/cron watcher ── bin/reindex-if-changed.sh every 5 min: reindex a project when its branch moves
 guards (make codeintel-guards) ── temporary containers on a sanitised copy of the tree
```

| service | what it reads | writes |
|---|---|---|
| graph | `.git` of each project (refs only, `:ro`), a `git archive` export of the indexed commit | its own volumes |
| serena | a sanitised rsync mirror of each project (no `.git`, no `.env*`, keys, dumps) | its own volume |
| docs | library docs from pinned upstream tags; project docs from `git archive` of named paths | its own volumes |
| rules | `.git` of projects (`:ro`), the rules catalogue directory (`:ro`), reports agents send | its own volume |
| worklog | Jira (only with credentials), `.git` of projects with day closing (`:ro`) | its own volume; Jira only when `writes_enabled: true` |
| portal | the registry (`:ro`); the other services over MCP with the agent key, reading tools only | nothing (sessions are signed cookies) |

No service publishes a host port. Containers join `codeintel-net` (internal) and `dev-proxy_default`
(the proxy). `*.localhost` resolves to 127.0.0.1 on macOS and on most Linux resolvers.

### Core and private overlay

The **core** (this repository) contains no project names, paths or data. Everything about *your*
projects lives in a **private overlay** directory that is never published:

```
$CODEINTEL_PRIVATE_DIR            default: <core>/private (git-ignored), else <core>/../codeintel-private
├── codeintel-projects.yaml       project registry (graph, docs, serena, rules)
├── codeintel.mk                  which directories the guards check
├── AGENTS.local.md               (optional) common agent layer of this installation
├── projects/<p>/AGENTS.local.md  project agent layer
├── guards/{py,go,ts}/…           import-linter / golangci-lint / dependency-cruiser configs
├── semgrep/, semgrep.ignore, semgrep-tests/tree/   Semgrep rules and their annotated fixtures
├── graph/runtime-readers.json    (optional) declarative runtime readers
├── docs/libraries.txt            shared library documentation catalogue
├── worklog/projects.yaml, worklog/seed/
└── rules/rules.yaml, rules/mappings/<p>.yaml, rules/runners/<p>.sh
```

`examples/private/` is a complete, neutral starting point. Secrets are never in either directory's
tracked files: `secrets.env` and `services/worklog/secrets/` are git-ignored in the core.

## Requirements

- macOS 14+ or Linux (x86_64 or arm64). The watcher installer uses launchd (macOS); on Linux run
  `bin/reindex-if-changed.sh` from cron or a systemd timer every 5 minutes.
- Docker Engine with Compose v2 (Docker Desktop, OrbStack or native). Measured on Docker 29.8 /
  Compose 5.5; any recent Compose v2 should work. Every runtime (Python, Node, Go, git for indexing)
  runs in containers — the host needs only `bash`, `curl`, `openssl`, `rsync`, `make` (for guards) and
  `jq` (for the rules runners).
- A Caddy reverse proxy container named `dev-proxy` on the network `dev-proxy_default`, importing
  `sites/*.caddy`. If you have none, start the one in `examples/dev-proxy/`. Its global options carry a log filter
  that drops the `X-Codeintel-Token` request header from every log entry; add the same `log default` block to a proxy
  you already run (step 5).
- Claude Code CLI (`claude`) if you want `install.sh mcp` to register the servers; other clients are
  configured by hand (same URL and header).

Resources, measured on one installation with two projects (a ~2,800-file four-service repository and a
smaller three-service one):

| | measured |
|---|---|
| images | ≈4 GB in total (Serena 0.96 GB, indexers 0.68 + 0.46 GB, others 0.2–0.3 GB each) |
| volumes | graph ≈3.5 GB (db 0.44, scip 0.61, export 0.29, dependency cache 2.2), Serena mirrors 5.1 GB, docs 0.08 GB |
| memory at rest | graph 0.2 GB, Serena 0.35 GB, docs 0.22 GB, rules and worklog 0.05 GB each |
| memory limits | graph, Serena, docs 3 GB each; worklog, rules 0.5 GB; indexing 3–6 GB per service (registry `memory`) |

The Serena mirror is roughly the size of your checkouts and work trees without `node_modules`/`.venv`;
graph cache grows with dependency sets. These figures are for that installation — treat them as an
order of magnitude for yours, not a guarantee.

## Quick start: one command

```sh
git clone <this repository> ~/codeintel && cd ~/codeintel
./setup.sh --dry-run                                   # what it would do; changes nothing
./setup.sh --private-repo <your overlay repository>    # or put/copy an overlay into ./private first
./setup.sh --links --watcher --git-hook                # later, opt-in: touches other repositories / launchd / .git/hooks
MCP_PROJECTS="$HOME/src/app" ./setup.sh --mcp          # Claude Code MCP registration for the named repositories only
```

`setup.sh` is idempotent and prints a summary of what it did, skipped or could not do. It never stops a service,
removes a container or a volume, or prints a token. Without a private overlay it runs in public-only mode (checks,
secrets, network, proxy) and tells you how to create one. The manual steps below are what it automates:

| manual step (Deployment below) | `setup.sh` |
|---|---|
| 1. export `CODEINTEL_DIR` | checks the shell; prints the line, appends it only with `--write-shell-env` (once) |
| 2. create the private overlay | present: used; `--private-repo <git URL or path>`: cloned into `./private` (git in a container); absent: public-only mode with the `cp -R examples/private private` hint; registry validated (`bin/projects.sh check`) |
| 3. secrets | `secrets.env` (600) with generated proxy token and owner key, and the portal password `CODEINTEL_PORTAL_PASSWORD` (generated when absent; setup names the file, never the value); names the optional `CONTEXT7_API_KEY` and missing Jira files of the work log — never asks for or prints values |
| 4. register a project | yours to write (the registry is your data); validated |
| 5. proxy | network `codeintel-net`; dev-proxy running → kept; its directory exists → started; `--create-dev-proxy` → copied from `examples/dev-proxy` and started |
| 6. `./install.sh` images, services, proxy | `install.sh images`, `./up.sh` (one compose project; refused next to the old per-service projects), health wait, `install.sh proxy` (validate + reload, no restart) |
| 6. graph reindex, `services/docs/index.sh`, rules catalogue import, Serena seed | only where the data is absent, judged from each service's own answer through the proxy; a service that does not answer is not seeded |
| 6. `install.sh links`, `watcher`, `mcp`; pre-push hook | opt-in: `--links`, `--watcher` (macOS), `--mcp` (requires `MCP_PROJECTS`), `--git-hook` |
| 8. verify | every MCP endpoint: 200 with the token, 403 without; the portal: `/healthz` 200 and a browser without login sent to the login (302) |

## Deployment

1. **Clone the core** anywhere, e.g. `~/codeintel`, and export its location (scripts also find it from
   their own path):

   ```sh
   git clone <this repository> ~/codeintel
   echo 'export CODEINTEL_DIR=$HOME/codeintel' >> ~/.zshenv      # or ~/.bashrc
   ```

2. **Create the private overlay** from the examples (keep it out of any public repository; a local
   git repository is a good idea):

   ```sh
   cp -R ~/codeintel/examples/private ~/codeintel/private        # the default location: inside the core (git-ignored)
   # elsewhere: export CODEINTEL_PRIVATE_DIR=/path/to/it
   ```

3. **Secrets.** Create `~/codeintel/secrets.env` (mode 600). Only variable names are shown here; the
   proxy token and the owner key are generated by `install.sh` when absent:

   ```sh
   CONTEXT7_API_KEY=            # optional: cloud documentation fallback
   CODEINTEL_PROXY_TOKEN=       # agent key: generated by ./install.sh proxy
   CODEINTEL_OWNER_TOKEN=       # owner key of the rules page: generated by services/rules/up.sh
   CODEINTEL_PORTAL_PASSWORD=   # password of the portal login (https://codeintel.localhost): generated by ./up.sh or ./setup.sh
   ```

   Jira credentials for the work log, if you use it: `services/worklog/secrets/<file>` with
   `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` (or `jira.repo_env` pointing at such a file inside the
   project's repository).

4. **Register a project** in `private/codeintel-projects.yaml` (see the reference below) and
   check it:

   ```sh
   ~/codeintel/bin/projects.sh check
   ```

   `check` validates the registry and requires every `repo_path` to be a git checkout on this host; the example
   project `demo` of `examples/private` (repo `/home/dev/src/demo-app`) fails it until you replace or remove it.

5. **Proxy**: make sure `dev-proxy` runs (`docker ps`), or `cp -R examples/dev-proxy ~/Projects/dev-proxy`
   and `docker compose up -d` there. Set `CODEINTEL_DEV_PROXY_DIR` if its directory is not
   `~/Projects/dev-proxy`. On a proxy you already run, copy the global `log default { … }` block of
   `examples/dev-proxy/Caddyfile` into its Caddyfile (global options come first), then `caddy validate` and
   `caddy reload` inside the container. Without it Caddy writes the request headers, the agent key included, into
   its error entries whenever an upstream is down or an answer is cut short. If the Caddyfile is bind-mounted as a
   single file, write it in place (`cat new > Caddyfile`): an editor that replaces the file leaves the container on
   the old one.

6. **Install** (idempotent; every step can be run alone):

   ```sh
   cd ~/codeintel
   ./install.sh                       # images services proxy mcp links watcher
   ./install.sh services              # docs, serena, graph, worklog, rules + first graph of every project
   ./install.sh proxy                 # writes sites/codeintel.caddy, validates, reloads Caddy (no restart)
   MCP_PROJECTS="/path/to/repo" ./install.sh mcp   # MCP servers in Claude Code's local scope of that repo
   ./install.sh links                 # AGENTS.local.md / CLAUDE.local.md symlinks (needs both in the repo's .gitignore)
   ./install.sh watcher               # launchd agent: reindex a project when its branch moves
   services/docs/index.sh             # index library and project documentation
   ```

   The default order runs `services` before `proxy`: the `services` step itself creates `secrets.env` (mode 600) if
   it is missing and generates the proxy token and the owner key when absent, so worklog and rules start on a fresh
   install. Run alone, `services/<name>/up.sh` still requires the token (`./install.sh proxy` or `services` first).

   launchd runs the watcher with only the PATH written into its plist. `./install.sh watcher` puts there the directory
   where your shell finds `docker` (e.g. `~/.orbstack/bin`), the target directory of a symlinked `docker`, and those
   of `bash`, `git`, `curl`, `jq`, `rsync`, then the system directories; it refuses to install without `docker` on
   PATH. After loading it waits (up to `CODEINTEL_WATCHER_WAIT`, 90 s) for the first run and prints
   `watcher_alive` and the first error of `.cache/reindex.log` (e.g. `docker not found in PATH=…` or
   `docker not running`). If you move Docker later, run `./install.sh watcher` again.

   **Keep the core and your checkouts out of `~/Desktop`, `~/Documents`, `~/Downloads` and iCloud Drive
   (`~/Library/Mobile Documents`).** macOS privacy protection (TCC) does not let a background launchd job read
   them: the watcher dies at once with `Operation not permitted` (launchd exit code 126) and `graph_info` reports
   `watcher_alive: false`. `./install.sh watcher` refuses to install over such paths and names them. Move them (e.g. to
   `~/Projects` or `~/src`) and update `repo_path` — recommended; or grant Full Disk Access to `/bin/bash` (System
   Settings → Privacy & Security) and run `CODEINTEL_WATCHER_ALLOW_PROTECTED=1 ./install.sh watcher` — weaker, since
   every bash script then reads all your files. `bin/status.sh` prints `watcher_alive` and, when it is false,
   launchd's last exit code and the last line of `.cache/reindex.log`.

7. **Other MCP clients**: URL `http://<service>.codeintel.localhost/mcp`, header
   `X-Codeintel-Token: <CODEINTEL_PROXY_TOKEN>`, transport streamable HTTP — e.g. Codex
   `~/.codex/config.toml`, Gemini CLI `~/.gemini/settings.json`, Cursor `~/.cursor/mcp.json`.

8. **Verify**:

   ```sh
   bin/status.sh                                                     # containers, initialize through the proxy, graph freshness
   bin/mcp-call.sh graph tools/call '{"name":"project_list","arguments":{}}'
   bin/mcp-call.sh graph tools/call '{"name":"graph_info","arguments":{"project":"demo"}}'   # stale: false
   bin/mcp-call.sh docs tools/call '{"name":"list_libraries","arguments":{}}'
   ```

   `bin/mcp-call.sh` keeps the token in a mode-600 header file, never in argv or output. Several
   `<method> <params>` pairs run in one MCP session (e.g. Serena's `activate_project`, then `find_symbol`). For a
   Serena tool whose schema has `session` (2.x: `activate_project`) and a call that does not pass one, the script
   asks Serena for its session id (`initial_instructions`, same MCP session) and adds it to `arguments`; an empty
   answer to that lookup fails the run with a message instead of sending the call.

### Using it from a project

- Agents: pass `project="<key>"` to every graph, rules and worklog call (there is no default project;
  one server serves all agents at once). Serena: `activate_project(<checkout or work tree path>)`.
- Guards: add `-include $(CODEINTEL_DIR)/codeintel.mk` to the project's Makefile, set the checked
  directories in `private/codeintel.mk`, then `make codeintel-guards` (`codeintel-semgrep`,
  `codeintel-semgrep-all`, `codeintel-arch-py|go|ts`, `codeintel-reindex`, `codeintel-status`).
  `codeintel.mk` also appends `codeintel-guards` to `SHIP_EXTRA_GATES`, which a delivery pipeline may run.
- Browser: open https://codeintel.localhost and sign in with `CODEINTEL_PORTAL_PASSWORD` (secrets.env); the session
  (7 days) opens the worklog and rules pages too. The home page shows the state of every service per project
  (services/portal/README.md). The older ways still work: - Browser pages (worklog, rules): `bin/open-page.sh worklog|rules [--owner] [--profile <Chrome profile>]`.

## Configuration reference

### Registry (`codeintel-projects.yaml`)

| field | meaning |
|---|---|
| `repo_path` | absolute path of the main checkout (with a `.git` directory); mounted read-only |
| `branch` | the branch the graph indexes and the watcher follows |
| `graph.services[]` | `name` (top-level directory), `indexer` (`scip-python`, `scip-go`, `scip-typescript`), `memory` (default `3g`), `requirements` (scip-python lock: pinned `requirements-lock.txt` or `uv.lock`), `python` (`3.11` when the lock needs it) |
| `graph.test_layout.test_side` | regexes of test-side files (tests and their helpers). Default by convention: python `<svc>/tests/**.py`, typescript `<svc>/tests/**.ts(x)` and `<svc>/**.test.ts(x)`, go `<svc>/**_test.go`, extra suites any `.py`/`.ts(x)`; `[]` = no test layer |
| `graph.extra_suites` | test directories that are not indexed services (e.g. `e2e`) |
| `graph.runtime_readers` | declarative runtime readers, path relative to the registry directory |
| `graph.cleanup_registry` | test cleanup registry inside the repository (connection-owning code → tests) |
| `docs.paths`, `docs.options`, `docs.libraries` | project documents indexed as `<project>-docs`; shared libraries `name@version` from `docs/libraries.txt` |
| `serena.worktrees` | glob of sibling work trees (also used by `projects.sh which`) |
| `serena.mirror`, `languages`, `ignored_paths`, `mirror_excludes`, `volume` | what the Serena mirror copies (default: checkout + worktrees), language servers (default: from the indexers), `project.yml` ignored paths, extra rsync excludes, mirror volume of the parent directory |

After changing `test_layout` or `runtime_readers` the next reindex rebuilds the graph step from the kept
`.scip` files. After adding a project: `services/graph/up.sh`, `services/graph/reindex.sh --project <p>`,
`services/serena/up.sh`, `services/docs/index.sh` if it has `docs`.

### Work log (`worklog/projects.yaml`)

Per project: `timezone`, `workday`, `norm_hours`, `workdays`, `since`, `seed`, `writes_enabled`,
`language` (`en`/`uk`), `time_precision`, `day_close`, and either `jira: {keys, secrets, repo_env,
property_key}` or top-level `keys` (+ `ticket_digits`) for a project without Jira. `property_key` is the
Jira entity property that marks worklogs written by the service (default `codeintel-worklog`; keep your
old key if worklogs were already written). Top-level `mcp_instructions` replaces the default MCP
instructions for agents. Jira writes stay off until `writes_enabled: true` and `services/worklog/up.sh`.

### Rules (`rules/`)

`rules.yaml`: `catalogue.path` (host directory of the rules catalogue), retention, ingest limits,
discovery (`stack_file` may point at `/private-rules/<file>`). `mappings/<p>.yaml`: which guard checks map
to which catalogue rules. `runners/<p>.sh`: runs the checks and sends reports
(`services/rules/runner.sh <p>`). The owner key changes settings and exceptions; the agent key reads and
submits runs only.

### Environment variables

| variable | default | meaning |
|---|---|---|
| `CODEINTEL_DIR` | the core (from script location) | the core directory |
| `CODEINTEL_PRIVATE_DIR` | `$CODEINTEL_DIR/private` if it exists, else `$CODEINTEL_DIR/../codeintel-private` | the private overlay |
| `CODEINTEL_PROJECTS` | `$CODEINTEL_PRIVATE_DIR/codeintel-projects.yaml` | registry file |
| `CODEINTEL_DEV_PROXY_DIR` | `~/Projects/dev-proxy` | where `sites/codeintel.caddy` is written |
| `MCP_PROJECTS`, `MCP_HOSTS`, `MCP_CONTEXT7` | all registry repos / all services / 1 | `install.sh mcp` scope |
| `CODEINTEL_*` in `bin/reindex-if-changed.sh` | | watcher thresholds and test hooks |

## Moving a project to another installation

`bin/project-export.sh <project>` packs one project of the private overlay so a colleague can bring it up without
rebuilding the configuration by hand; `bin/project-import.sh` merges it into theirs.

```sh
# exporting machine (reads the overlay; GET requests to the rules service, agent key only)
bin/project-export.sh demo --out /tmp/demo.tgz [--no-rules] [--with-results] [--with-catalogue]

# importing machine: look first, then import
bin/project-import.sh demo.tgz --repo-path ~/src/demo --dry-run
bin/project-import.sh demo.tgz --repo-path ~/src/demo [--take-shared] [--drop-example] [--catalogue-path ~/src/dev-rules]
# then the commands it prints: services up, reindex, docs, rules, services/rules/import-catalogue.sh, links, mcp; and,
# once the rules service knows the project and has the catalogue commit named in the archive:
bin/project-import.sh demo.tgz --rules-only [--settings]
```

On a fresh install the import normally runs before `./install.sh proxy`: without a proxy token (or without
`secrets.env`) the overlay and catalogue are imported, the rules step is reported as `DEFERRED` and the exit code is 0;
`--rules-only` then needs the token and fails without it.

An overlay copied from `examples/private` still holds the example project: `--drop-example` removes every example
project whose registry entry is still exactly the example's (entry, `default:`, its unchanged work log entry) and
every file still byte-identical to `examples/private` — its layer and mapping, `semgrep/demo.yml` and its
`semgrep-tests` fixtures, `guards/ts/known-violations-web.json`, `codeintel.mk`, and `graph/runtime-readers.json`
when no remaining project references it (the imported project's own file then takes that path) — plus the example
lines of `docs/libraries.txt` that no remaining project lists. Never removed: the registry, `rules/rules.yaml`,
`rules/runners/README.md`, files the import writes, and anything you changed. Without the flag the plan names the
example project, and `--take-shared` warns about example Semgrep rules that would run next to the imported ones
(an example rule left in `semgrep/` makes `make codeintel-semgrep` report its findings on your project).

| in the archive | how it is imported |
|---|---|
| the registry entry (comments kept), host paths as `__CODEINTEL_<NAME>__` | merged into `codeintel-projects.yaml` and validated; an existing key is refused unless `--force` |
| the project's own files: `projects/<p>/`, `rules/mappings/<p>.yaml`, `rules/runners/<p>.sh`, its runtime readers | added; a runtime-readers file of another project is kept and the new one is installed as `<name>-<p>.json` |
| installation-wide files it relies on: guards, Semgrep rules and fixtures, `codeintel.mk`, `rules/rules.yaml` (+ files it names), the common agent layer | added when absent; when yours differ they are **kept** unless `--take-shared` |
| its lines of `docs/libraries.txt` | missing `name version` lines appended |
| rules settings, exceptions, stack decisions (`--with-results`: latest findings, for reference) | sent with the owner session: the owner key only in a mode-600 header file; equal ones are skipped; settings that discovery set are skipped unless `--settings` |
| `--with-catalogue`: a `git bundle` of the rules catalogue (`rules.yaml` `catalogue.path`), its branch at the commit the settings are pinned to (without rules data: its HEAD); every blob, commit and path of that history is scanned | with `--catalogue-path <dir>` (absent or empty) cloned there, no remote; a checkout that already has the commit is left alone |
| `manifest.json`: format, core and overlay commits, catalogue commit, checksums, what is excluded and why | checked on import (format, checksums, no unsafe paths) |

Never exported: the worklog (a personal time log), secrets (`secrets.env`, `services/*/secrets/`, `.env` values), graph,
Serena and docs volumes (rebuilt from the repository), run history (re-measured by the project's runner), other projects,
`notes/`, `tests/`, the publish denylist. Before the archive is written its contents are scanned with the same token
shapes and secret values as `bin/publish-public.sh` (`bin/scan-lib.sh`), plus the values of secret-named variables in the
project's `.env*` files; any hit refuses the export, and only counts are printed. Neither script stops or restarts a
service. Tests: `services/rules/server/tests/scripts/test_project_transfer.py` (run by `services/rules/run-tests.sh`).

## One compose project

All services form one compose project, `codeintel` (`compose.yaml` in the root): `./up.sh` (or, once it has run,
`docker compose up -d`) starts everything; `./up.sh rules worklog` recreates only those. Each service keeps its own
`services/<s>/compose.yaml`; the root file `include`s it with the override generated from the private overlay and with
`compose/<s>.volumes.yaml`, which declares the service's named volumes `external: true`. Compose therefore reuses the
volumes as they are — whichever project created them — and never re-creates or removes them, `down -v` included.
`./up.sh` creates the missing volumes and networks itself; `./up.sh --generate-only` writes the generated files
(`.cache/compose.env` with overlay paths, the overrides) and starts nothing, so `docker compose config` can be checked.

Installations from before this layout run one compose project per service (`codeintel-docs`, `codeintel-graph`, …).
Both cannot run at once — the container names are the same — so the scripts refuse to mix them: `./up.sh` refuses while
containers of the old projects exist, a `services/<s>/up.sh` refuses while the single project has containers, and
`./install.sh services` picks the layout that is running. To switch over: back up every volume, remove the old
projects' **containers only** (`docker compose -p codeintel-<s> stop` and `rm -f`, or `down` without `-v`; named volumes
stay), then `./up.sh`.

## Uninstall

```sh
./uninstall.sh            # watcher, symlinks, MCP registrations, proxy snippet; stops services, keeps volumes
./uninstall.sh --purge    # also removes volumes and images (worklog and rules databases are copied to .cache first)
```

A project without the overlay keeps working: the Makefile `-include` is optional and the agent files
are git-ignored symlinks.

## Security notes

- **Token on every request.** The proxy answers 403 without `X-Codeintel-Token`. Worklog and rules also accept a
  cookie set by their own `/login`, and a portal session: a browser request or one with the `codeintel_session` cookie
  is checked by the portal (Caddy `forward_auth`), which redirects a browser without a session to its login. The session
  cookie is signed (HMAC with a key derived from the agent key and the portal password) and never holds either; graph,
  docs and serena accept the header only. The proxy may listen on all interfaces, and Serena reads whole
  projects — the token is what keeps the LAN out. Tokens live only in `secrets.env` (600) and in the
  generated proxy snippet; scripts pass them through mode-600 header files, never argv. The proxy's log filter
  (`examples/dev-proxy/Caddyfile`) keeps the header out of Caddy's error, proxy and access entries, and every
  `reverse_proxy` buffers request bodies (`request_buffers`), so a POST is not cut short mid-flight.
- **Read-only by construction.** Repositories are mounted `:ro`; Serena runs in planning mode with
  read-only projects over a sanitised mirror (no `.git`, `.env*`, keys, `deploy/`, dumps); guards run on
  a sanitised copy; docs index only `git archive` of named paths with secret patterns excluded and checked.
- **Owner key.** Rules settings, exceptions and deletions need the owner key, exchanged for a one-time
  60-second ticket by `bin/open-page.sh rules --owner` or by the portal's owner step (login checkbox «also sign in as
  rules owner», or «Become rules owner» on the home page; both need the portal password, never the agent key); the
  session cookie holds a random id, not the key, and lives 7 days. The portal holds the owner key too (it asks for the
  ticket inside `codeintel-net`); logging out of the portal ends every owner session.
  An agent that deliberately reads `secrets.env` is not stopped by the service — use your agent's deny
  rules for that file.
- **Jira writes** are disabled per project until explicitly enabled; logging to Jira (`log_commit`) is a
  separate, explicit call.
- **Publishing.** `bin/publish-public.sh <dir>` builds a publishable tree from tracked core files and
  fails on any denylist hit (names you configure, secret values from `secrets.env` and
  `services/*/secrets/*`, private keys, token prefixes); hit counts only, never values. `main` is developed normally
  and published as it is: commit or merge into `main`, `git fetch . main:public` (fast-forward), `git push origin
  public:main`. The pre-push hook (`bin/git-hooks/pre-push`, install with
  `ln -sf ../../bin/git-hooks/pre-push .git/hooks/pre-push`) allows only that push and runs `publish-public.sh
  --check` on every commit the remote does not have — tree, author, committer and message. So every commit uses the
  repository's local identity, a public noreply address (`git config user.name/user.email`, once per clone); a
  commit made with a work or personal address would fail the scan, and history is never rewritten. If that ever
  happens, the fallback is one snapshot commit of the tree on top of `public` (`git commit-tree 'main^{tree}' -p
  public`) — see CLAUDE.md, «Git».

## Limitations

- The graph describes the last indexed commit of the project branch; for uncommitted code use Serena.
- SCIP has no "call" role: a reference is a call or any other use. HTTP calls between services are not
  in SCIP; only test → route calls of a FastAPI app are added (static route table).
- `tests_for_change` follows the test layout conventions; tests that discover targets at run time need
  a `runtime_readers` rule.
- Kuzu (graph store) is archived upstream at 0.11.3; the `.scip` files remain the source of truth.
- Some documentation constructs (e.g. FastAPI `{* docs_src *}` includes, autodoc pages) are not expanded.
- The watcher installer is macOS launchd only; notifications use `osascript`.

## License

MIT — see [LICENSE](LICENSE).
