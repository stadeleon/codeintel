# codeintel-serena

Serena 2.1.0 with pyright, gopls and typescript-language-server, read-only, behind a small Caddy that
filters Host/Origin. Serena never sees project directories directly: `codeintel-serena-sync` rsyncs each
registry project (checkout + work trees, without `.git`, secrets, dumps, dependencies) into one volume per
parent directory, mounted read-only under the same absolute path. Roots, volumes, languages and
`project.yml` seeds are generated from the registry (`projects.py serena-override`, `serena-seed`).
`up.sh` (re)creates the stack and seeds; `down.sh [--volumes]`.

## When the mirror is refreshed (`sync/sync.sh`)

**Correctness never depends on file events.** Whether a host edit produces an inotify event inside a bind mount is
up to the container runtime, so the sync works without them and uses them only after it has seen them work.

- **Change detector — the baseline, on every runtime.** Every `SYNC_SCAN_INTERVAL` seconds (30), per kept tree: the
  mtimes of its *directories* (not of its files; pruning `.git`, `node_modules`, `.next`, `.venv` and the other
  excluded directories) and of its git `index` and `HEAD`, against the tree's own stamp. A create, delete or rename
  changes a directory, and so does an atomic save (temp file + rename — IDEs, and the edit tool of Claude Code,
  measured); `git status/add/commit/checkout` touch the index. Only a changed, new or removed tree is rsynced.
  A work tree's index is found under the checkout's `.git/worktrees/<name>` even though its `.git` file names a host
  path. Blind spot by construction: an in-place write (same inode, e.g. `echo >> f`) — the next two cover it.
- **Full pass**: at start, every `SYNC_INTERVAL` seconds (600), and on demand — `make codeintel-serena-sync` in a
  project (`bin/serena-sync-now.sh`: triggers it and waits for it), or `docker exec codeintel-serena-sync touch
  /tmp/sync-now`.
- **File events — an optional accelerator.** With `SYNC_EVENTS=1` (default) and `inotifywait` in the image the kept
  trees are watched from the start, but events are *used* only once confirmed: an event reported for a tree that the
  detector (or a full pass) also found changed. From then on an edit — in-place ones included — marks its tree, and
  after `SYNC_DEBOUNCE` quiet seconds (10; at most `SYNC_MAX_WAIT`, 60) only marked trees are rsynced. The detector
  keeps running; a watcher that dies drops back to the detector (a full pass covers the gap) until events are
  confirmed again. `SYNC_EVENTS=0`: detector, full passes and the trigger only.

| runtime | file events of host edits in a bind mount |
|---|---|
| OrbStack (macOS, virtiofs) | measured 20.12.2026: delivered within a second; one directory creation of two runs was never reported — hence «accelerator» |
| Docker Engine on Linux (plain bind mount) | expected: the container sees the host kernel's inotify — not measured here |
| Docker Desktop (macOS/Windows), Colima, Rancher Desktop, Podman machine | depend on the file-sharing backend and its version; not measured here — assume none, the detector covers it |

The log says which mode is active: once at start — `sync: mode detector (scan every 30s); full pass every 600s and
on /tmp/sync-now; events: watching N trees, used once confirmed` (or `events off …`, `events unavailable …`) — and
again on every change: `sync: mode detector+events (events confirmed on <i/name>)`, `sync: mode detector (events
lost: watcher stopped)`. Every pass logs one line: `sync: full (<start|interval|trigger|overflow|watcher>) trees=N
files=X in Ns`, `sync: changed trees=<i/name,…> files=X in Ns (detector)` or `sync: events trees=… files=X in Ns`
(`files` = what rsync examined). Restart the sync alone: `<core>/up.sh serena-sync`. Tests (both modes):
`services/serena/run-tests.sh`.

Until 20.12.2026 every tree was rsynced every 15 seconds: each pass stat'ed every mirrored file through virtiofs
(317 thousand with many work trees) and kept the OrbStack helper at 54–68 % CPU.
