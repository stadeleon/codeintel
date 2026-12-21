# CLAUDE.md — developing codeintel

Instructions for any developer or agent working **on codeintel itself** (`AGENTS.md` is a symlink to this
file). If `CLAUDE.local.md` exists in the root (a git-ignored symlink into the private overlay), it adds the
installation's specifics and wins where both speak about the same thing.

`AGENTS.local.md` in the root is **not** for you: it is the agent layer that `install.sh links` ships into
consumer repositories. Edit it only when you mean to change what agents in those projects are told.

## What codeintel is

A self-hosted overlay that gives coding agents checkable facts about code, over MCP (streamable HTTP),
through a local Caddy reverse proxy (`dev-proxy`, a separate compose project) that requires the header
`X-Codeintel-Token`:

| service | container:port | MCP endpoint | what |
|---|---|---|---|
| graph | `codeintel-graph:8811` | `http://graph.codeintel.localhost/mcp` | SCIP → Kuzu graph of one commit per project; `tests_for_change`, freshness |
| serena | `codeintel-serena:9121` (+ `-caddy`, `-sync`) | `http://serena.codeintel.localhost/mcp` | language servers over a sanitised read-only mirror |
| docs | `codeintel-docs:6280` | `http://docs.codeintel.localhost/mcp` | Grounded Docs: library docs at the exact pinned versions |
| rules | `codeintel-rules:8814` | `http://rules.codeintel.localhost/mcp` | architecture rules catalogue, settings, check results (+ owner page) |
| worklog | `codeintel-worklog:8813` | `http://worklog.codeintel.localhost/mcp` | work intervals per ticket, optional Jira sync (+ page) |
| portal | `codeintel-portal:8815` | — (page `https://codeintel.localhost`) | home page with status cards; single sign-in check (Caddy `forward_auth`) for the worklog and rules pages |

No service publishes a host port. Networks: `codeintel-net` (external, internal traffic) and
`dev-proxy_default` (the proxy). A launchd watcher (`bin/reindex-if-changed.sh`, every 5 min) reindexes a
project's graph when its branch moves.

**Core and private overlay.** This repository (the core) holds no project names, paths, people, hosts or
data. Everything installation-specific lives in the private overlay (`$CODEINTEL_PRIVATE_DIR`; `private/`
inside the core, or the sibling `../codeintel-private` on older installations): the project registry
`codeintel-projects.yaml`, agent layers `projects/<p>/AGENTS.local.md`, guards and Semgrep rules, worklog and
rules configuration, runners, real-data tests, notes, and `publish-denylist.txt`. `examples/private/` is the
neutral template. Every MCP tool is project-scoped: callers pass `project="<registry key>"` explicitly.

## Layout

```
bin/            shared shell library (lib.sh), registry reader (projects.sh), mcp-call.sh, status.sh,
                watcher, publish-public.sh (+ git-hooks/pre-push), project export/import, scanners
services/<s>/   compose.yaml, up.sh, down.sh, server/ (code + tests), README.md — one directory per service
guards/         images of the guards (import-linter, dependency-cruiser)
codeintel.mk    make targets a consumer project includes (`-include $(CODEINTEL_DIR)/codeintel.mk`)
examples/       private/ (overlay template), dev-proxy/ (a proxy if you have none)
setup.sh        one command for a new machine (prerequisites → services → first data → self-check), --dry-run
up.sh           all services as one compose project `codeintel` (compose.yaml + compose/<s>.volumes.yaml)
install.sh      images services proxy mcp links agents watcher — idempotent steps
uninstall.sh    DANGEROUS, see "Data safety"
.cache/         generated: compose overrides, agent files, graph status, watcher log (git-ignored)
secrets.env     tokens (mode 600, git-ignored)
```

## Running and testing

- State: `bin/status.sh` (containers, MCP initialize through the proxy, graph freshness).
- One call: `bin/mcp-call.sh <graph|serena|docs|rules|worklog> tools/call '{"name":"…","arguments":{…}}'`
  (the token goes through a mode-600 header file, never argv).
- Start or update: `./up.sh [service…]` — all services as one compose project `codeintel` (README, "One compose
  project"). Until an installation has switched over, its services still run as per-service projects started by
  `services/<s>/up.sh`; the scripts refuse to mix the two layouts. Never stop or remove containers to "switch" on your
  own: that is the owner's runbook.
- Tests run in containers only:
  `services/rules/run-tests.sh` (unit + JS page logic + script tests, the widest suite; `--from-archive <ref>`
  runs it on a clean `git archive`), `services/worklog/run-tests.sh`, `services/portal/run-tests.sh` (unit tests + single
  sign-in on a real Caddy), `services/serena/run-tests.sh` (the mirror sync: detector, events, full passes, the sync gate; the gate
  on a real Caddy, fail-open), graph:
  `docker run --rm --network none -e PYTHONPATH=/opt/graph -v "$PWD/services/graph/server:/srv:ro"
  --entrypoint python codeintel-graph:scip2kuzu-3 -m unittest discover -s /srv/tests`. Real-data tests live in the overlay
  (`$CODEINTEL_PRIVATE_DIR/tests/run-all.sh`).
- A change to running code is not live until the image is rebuilt and the container recreated
  (`up.sh`). The code on disk and the code that runs are two different claims.

## Mandatory rules

### Honest advisor
Do not be agreeable. Challenge the owner's ideas and assumptions, name weak reasoning and wasted time, and
say what it costs. The truth, not comfort.

### Git: forward only, nothing leaves the machine without the owner's word
- **Never push** without the owner's explicit word for that push. `origin` is public; `main` is the public line
  and is developed normally (branches, commits, merges into `main`). The only push is `public` → `main`; the
  pre-push hook (`bin/git-hooks/pre-push`) refuses anything else and scans every commit the remote does not have yet
  (tree, author, committer, message) with `bin/publish-public.sh --check`.
- **Commit identity: the repository's local one, always.** `.git/config` of the core sets the public identity
  (`PUBLISH_AUTHOR` of `bin/publish-public.sh`: a noreply address); every commit and merge, in the main checkout and
  in every work tree, uses it. Never `-c user.name=…`/`-c user.email=…` and never a work or personal address here:
  such a commit on `main` fails the hook's scan, and since history is never rewritten it would block publishing
  until the fallback below. A new clone sets it once: `git config user.name … && git config user.email …`.
- **Publishing** (on the owner's word), three steps:
  ```
  git fetch . main:public            # fast-forward only (never -f); `git push .` would be refused by the hook
  bin/publish-public.sh --check public --since origin/main     # the scan the hook runs; prints counts only
  git push origin public:main        # no --force, no tags; the hook scans again
  ```
  The hook needs bash and docker: when git runs in a container, that container needs both and the docker socket
  (`-v /var/run/docker.sock:/var/run/docker.sock`); `alpine/git` alone has neither.
- **Fallback, only if a commit with a work identity ever lands on `main`:** publish a snapshot of the tree instead
  of the history — `git commit-tree 'main^{tree}' -p public -F <notes>` (local identity), `git fetch . <commit>:public`,
  then the two last steps above. Fix the cause first (the commit's identity), and say in the notes why.
- **Never** `commit --amend`, `rebase`, `reset --hard`, `revert`, `push --force`, branch switching in a shared
  checkout, or `git worktree prune` — not even on your own unpushed commits. A refused gate means a new
  commit. Remove only your own work trees, by path (`git worktree remove <path>`); "prunable" depends on the
  mount layout of whoever looks, not on the tree.
- Local commits are encouraged: small, atomic, conventional (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`,
  `chore:`), committed early. No AI attribution or `Co-Authored-By` lines.
- git runs in a container, mounting the parent directory under its own path:
  `docker run --rm -v "$HOME/Projects:$HOME/Projects" -w "$PWD" --entrypoint sh alpine/git:v2.47.2 -c
  "git config --global --add safe.directory '*'; git …"` (adjust the mount to where your checkouts live).

### No bare host runtimes
Never run python, pip, node, npm, bun, go or git on the host. Use a temporary container with the code
mounted (`--network none` when it needs no network). The host tools the scripts themselves rely on
(`bash`, `curl`, `openssl`, `rsync`, `make`, `jq`, `docker`) are part of the product, not a loophole for
running your own code. Never mount anything inside a bind-mounted source directory: Docker creates the
mount point on the host as an empty file or directory.

### Read before you change
Read the actual code and trace every caller before modifying anything: scripts call each other by path,
compose files interpolate variables set by `up.sh`, and tests in `services/rules/server/tests/scripts/`
exercise shell scripts. Grep for the path, the variable and the function name. Unsure whether code is live —
ask. Complete, production-quality solutions only; no "try this".

### Tests before code
Write or extend the failing test first, see it red, then make it green; run the whole suite of the service
you touched, and `services/rules/run-tests.sh` when you touched `bin/`, `install.sh` or a shared script.
A flaky test is fixed at its cause (wait for a state, not a time), never retried, skipped or given a longer
timeout.

### Pinned versions, no floating tags
Images by exact tag **and** digest, Python from lock files installed with `--no-deps`, npm with a committed
lock file and `--frozen-lockfile`/`npm ci`. Never `latest`, `next`, a bare name or a major-only tag; no
pre-release builds. An upgrade is a deliberate change with its own commit, diff and test run.

**«Latest» and «current version» are measured, never remembered.** Before any statement about the latest or
current version of a dependency, an image or the MCP specification, run `bin/check-updates.sh` (in a project
`make codeintel-check-updates`) or ask the registry itself; knowledge from training or an earlier session is
stale by construction. The tool collects every pin of the tree (requirements.in, Serena's lock, npm and
`go install` pins in Dockerfiles, image references in Dockerfiles, compose files, scripts and `codeintel.mk`)
and prints «pinned / latest / behind / age» plus the newest MCP spec revision; it only reads, never upgrades.
New releases are held 14 days before pinning (lock `--exclude-newer` = date − 14 days); a younger one is an
exception with its reason written next to the pin (e.g. mcp 2.4.0 and Grounded Docs 3.7.0, owner's decision
21.12.2026); by default the update waits until the hold is over.

### Data safety
- All state lives in **named volumes**: `codeintel-graph-{db,scip,src,cache}`, `codeintel-gomod`,
  `codeintel-serena-data`, `codeintel-serena-src*` (mirrors), `codeintel-docs-{data,config,src}`,
  `codeintel-rules-data`, `codeintel-worklog-data`. `codeintel-serena-gate` holds only the sync gate's socket.
- **Never run** `uninstall.sh`, any `services/*/down.sh`, `docker compose down -v`/`--volumes`,
  `docker volume rm` or `docker volume prune`. Several of them delete volumes; none of them is needed for
  development. Restart a service with its `up.sh`.
- Before any change that touches a volume, a compose project name, container names or the data schema:
  back up every affected volume to a dated directory
  (`docker run --rm -v <vol>:/v:ro -v <dir>:/out --entrypoint tar alpine/git:v2.47.2 -C /v -czf /out/<vol>.tgz .`), record size
  and checksum, and measure the data (row counts, `graph_info`, `catalogue_info`) before and after.
- A database dump or seed may contain rows the service will *execute* (queued work). Ask what the loaded
  values will cause, not only whether the syntax is destructive.

### Secrets
Tokens live only in `secrets.env` (600) and `services/worklog/secrets/` (700), both git-ignored. Never print,
log, echo or commit a token, a header file or a secret value; never put one in argv. Do not read
`secrets.env` unless the task is about secrets. Report counts of hits, never values.

### Public / private split
- Anything that names a real project, person, company, host, IP, ticket key or personal path goes to the
  private overlay, never into the core — code, comments, tests, fixtures and commit messages included.
- Before every commit to the core, scan the changed files with the overlay's denylist
  (`grep -iEf "$CODEINTEL_PRIVATE_DIR/publish-denylist.txt"` on the files, ignoring `#` lines) — expected 0.
  Before any publication: `bin/publish-public.sh --check <ref>`; it fails on any hit, prints counts only.

## Verification rules

Each one cost a false claim somewhere before it was written down.

1. **Name the branch and the moment.** A claim about a repository names the branch and is checked against
   `origin` when it is about what was published; a measurement is true at its timestamp — report it with one.
   "Not done at 09:29" is a measurement; "not done" is a guess.
2. **A grep measures spelling, not the property.** Before reporting a count, check how many spellings the
   property has. A suspiciously small result means the rest is hiding somewhere else (packed refs, dotfiles,
   a second config file) — look for the second place before reporting.
3. **The absence of a name in code is not the absence of a field in the output.** Call the endpoint.
4. **A list of things to check is not a check.** Measure them.
5. **An exit code or HTTP status is not a result** — read the content. A service can answer 200 with an error
   in the body; a tool can fail loudly where someone claimed it succeeds.
6. **Attribution is a claim and needs evidence.** Who changed a file, why a container stopped, which agent
   ran a command — prove it from a trace, or call the author unknown.
7. **Measure in the units you report** (bytes vs characters, GB vs GiB).
8. **A validator checks what it is pointed at, not itself.** A green `compose config` says nothing about the
   files it did not include; a green YAML lint says nothing about whether the tool reads the key. Check delivery
   in the generated output.
9. **An aggregate does not answer a question about a row.** Use a predicate per row.
10. **The source on disk is not what runs** — built images, cached bytecode, an old container. After a
    mutation loop, end with a green run on the restored code.
11. **An estimate next to measurements gets retold as a measurement.** A number a conclusion depends on is
    measured or not named.
12. **A clean merge of prose is not consistency.** Read every auto-merged document both sides touched.
13. **A rule that lives only in a conversation does not exist.** Write it into the file agents read, the
    same day, in its own commit.
