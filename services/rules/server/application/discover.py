"""Discovery of the settings of a project from the commit of its registry branch (DESIGN 13).

``Discover.run`` reads the head of the branch (git objects only), collects the facts the catalogue's markers ask for,
asks the pure domain for a proposal with evidence, and stores the record; in the same transaction the writing rule
(``application.discovery_rule``) decides what happens to the settings. The service, not the caller, writes: neither the
MCP tool nor the page can make discovery overwrite what the owner set.
"""
from __future__ import annotations

import dataclasses
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from application.catalogues import CatalogueCache
from application.discovery_rule import decide
from application.settings import SettingsService
from application.structure_step import StructureStep
from domain.catalogue import Catalogue
from domain.discovery.evidence import digest
from domain.discovery.facts import GrepResult, PkgDep, StackConfig, TreeFacts
from domain.discovery.propose import dep_packages, plan, propose
from domain.discovery.stack import norm_name
from domain.discovery.tree import under
from ports.catalogue import Clock
from ports.discovery import CommitTree, DiscoveryRecord, DiscoveryStore, ManifestParser, OverlayFacts, StackSource
from ports.projects import ProjectRef, UnknownProject

log = logging.getLogger("rules")
ENGINE_VERSION = "1"  # part of the input key: a change of the algorithm recounts every project
TRIGGERS = ("start", "poll", "ingest", "catalogue", "mcp", "page")


@dataclass(frozen=True)
class DiscoveryOptions:
    enabled: bool = True
    poll_s: int = 300
    keep: int = 200
    author_commits: int = 200  # the most commits one author count looks at, whatever a marker asks
    max_failed_attempts: int = 3  # a commit that keeps failing is tried at most this many times by the poller and ingests


def _priority(fmt: str, path: str) -> int:
    """0 for a lock file (it says what is installed), 1 for a manifest (it says what is wanted)."""
    name = path.rsplit("/", 1)[-1]
    return 0 if fmt in ("uv-lock", "npm-lock", "go-mod") or (fmt == "requirements" and "lock" in name) else 1


def _result(record_id: int | None, status: str, commit: str | None, deduped: bool, effect: str,
            reason: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"discovery_id": record_id, "status": status, "commit": commit, "deduped": deduped,
                           "settings_effect": effect}
    if reason:
        out["reason"] = reason
    return out


class Discover:
    def __init__(self, *, projects: Callable[[], dict[str, ProjectRef]], store: DiscoveryStore,
                 tree_for: Callable[[str], CommitTree], overlay: OverlayFacts, stack: StackSource,
                 parse_manifest: ManifestParser, catalogues: CatalogueCache, settings: SettingsService, clock: Clock,
                 options: DiscoveryOptions):
        self._projects, self._store, self._tree_for, self._overlay = projects, store, tree_for, overlay
        self._stack, self._parse, self._catalogues, self._settings = stack, parse_manifest, catalogues, settings
        self._clock, self.options = clock, options
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="discovery")
        self._queued: dict[str, Future[None]] = {}
        self.poller = Poller(self)
        self.structure: StructureStep | None = None  # set by `configure_structure` once the run ingest exists (it needs this object)

    def tree(self, project: str) -> CommitTree:
        return self._tree_for(project)

    def stack_config(self) -> StackConfig:
        return self._stack.load()[0]

    def configure_structure(self, step: StructureStep | None) -> None:
        """The structure step runs after every successful discovery (new or deduplicated). Optional: without it nothing changes."""
        self.structure = step

    # ---- running ------------------------------------------------------------------------------------
    def _lock(self, project: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(project, threading.Lock())

    def run(self, project: str, trigger: str) -> dict[str, Any]:
        """Discovery of the head of the registry branch. ``deduped`` when the same input was already counted."""
        projects = self._projects()
        if project not in projects:
            raise UnknownProject(project, list(projects))
        if not self.options.enabled:
            return _result(None, "disabled", None, False, "none")
        with self._lock(project):  # one run per project; a second caller gets the record of the first (deduped)
            return self._run_locked(project, projects[project], trigger)

    def _run_locked(self, project: str, ref: ProjectRef, trigger: str) -> dict[str, Any]:
        version_id = self._catalogues.latest_id()
        if version_id is None:
            return _result(None, "skipped", None, False, "none", "no catalogue version is imported yet")
        started = self._clock.now().isoformat()
        t0 = time.monotonic()
        tree = self._tree_for(project)
        commit: str | None = None
        try:
            commit = tree.head(ref.branch)  # first: an error record then names the commit, so the retry cap can count it
            if commit is None:
                raise LookupError(f"branch {ref.branch!r} does not exist in the repository of project {project!r}")
            catalogue = self._catalogues.get(version_id)
            stack, stack_digest = self._stack.load()
            registry, overlay = self._overlay.registry_blocks(project), self._overlay.overlay_services(project)
            key = digest({"commit": commit, "catalogue": version_id, "engine": ENGINE_VERSION, "stack": stack_digest,
                          "registry": sorted(registry), "overlay": sorted(overlay)})
            known = self._store.discovery_by_key(project, key)
            if known is not None:
                return self._deduped(project, known)
            facts = self._collect(tree, commit, ref.branch, catalogue, stack, registry, overlay)
            found = propose(facts, catalogue)
            record = DiscoveryRecord(
                commit=commit, branch=ref.branch, catalogue_version=version_id, engine_version=ENGINE_VERSION,
                input_key=key, trigger=trigger, status="ok", proposal=found.proposal, proposal_hash=found.proposal_hash,
                evidence=found.evidence, stack=found.stack_summary, error=None,
                duration_ms=int((time.monotonic() - t0) * 1000), started_at=started,
                finished_at=self._clock.now().isoformat())
        except Exception as exc:  # a failed run is a record, never a dead service or poller; settings stay as they are
            log.warning("discovery of project %s failed: %s: %s", project, type(exc).__name__, str(exc)[:300])
            record = DiscoveryRecord(
                commit=commit, branch=ref.branch, catalogue_version=version_id, engine_version=ENGINE_VERSION,
                input_key=None, trigger=trigger, status="error", proposal=None, proposal_hash=None, evidence=None,
                stack=None, error=f"{type(exc).__name__}: {str(exc)[:300]}",
                duration_ms=int((time.monotonic() - t0) * 1000), started_at=started,
                finished_at=self._clock.now().isoformat())
        try:
            new_id, decision = self._store.record_discovery(project, record, decide, self.options.keep)
        except LookupError:  # the same input was recorded meanwhile (another process of the same data)
            known = self._store.discovery_by_key(project, record.input_key or "")
            if known is None:
                raise
            return self._deduped(project, known)
        if record.status == "ok" and self.structure is not None:
            self.structure.run(project, dataclasses.replace(record, id=new_id))
        return _result(new_id, record.status, record.commit, False, decision.effect, record.error)

    def _deduped(self, project: str, known: DiscoveryRecord) -> dict[str, Any]:
        """The same input was counted already, but the settings may not follow that record (the head went A -> B -> A):
        the writing rule runs for it, in one transaction with the read of the row."""
        decision = self._store.reapply_discovery(project, int(known.id or 0), decide, self._clock.now().isoformat())
        if known.status == "ok" and self.structure is not None:
            self.structure.run(project, known)
        return _result(known.id, known.status, known.commit, True, decision.effect)

    # ---- the facts of a commit ----------------------------------------------------------------------
    def _collect(self, tree: CommitTree, sha: str, branch: str, catalogue: Catalogue, stack: Any,
                 registry: frozenset[str], overlay: frozenset[str]) -> TreeFacts:
        paths = tree.paths(sha)
        wanted = dep_packages(catalogue, stack)
        todo = plan(paths, catalogue, stack)
        rules = catalogue.discovery
        notes: list[str] = []
        deps: list[PkgDep] = []
        best: dict[tuple[str, str, str], int] = {}  # (root, ecosystem, package) -> priority of the source taken
        for path, fmt in sorted(todo.manifests, key=lambda pf: (_priority(pf[1], pf[0]), pf[0])):
            data = tree.read(sha, path)
            if data is None:
                continue
            parsed, note = self._parse(fmt, path, data)
            if note:
                notes.append(note)
            root = next((r.path for r in todo.roots if under(r.path, path)), ".")
            for d in parsed:
                key = (root, d.ecosystem, norm_name(d.ecosystem, d.name))
                if key[2] in wanted.get(d.ecosystem, frozenset()) and best.setdefault(key, _priority(fmt, path)) == _priority(fmt, path):
                    deps.append(dataclasses.replace(d, root=root))
        exclude = (rules.ignore + rules.content_ignore) if rules else ()
        grep = tuple(GrepResult(regex=regex, globs=globs, files=tree.grep_files(sha, regex, globs, exclude))
                     for regex, globs in todo.content)
        closed: dict[str, int] = {}
        for _check, regex, path in todo.closed_world:
            body = tree.read(sha, path)
            if body is not None:
                pattern = re.compile(regex)
                closed[path] = max(closed.get(path, 0), sum(
                    1 for line in body.decode("utf-8", "replace").splitlines() if pattern.search(line)))
        authors = tuple((n, tree.author_count(sha, min(n, self.options.author_commits)))
                        for n in todo.authors_commits)
        return TreeFacts(paths=paths, commit=sha, branch=branch, deps=tuple(deps), frameworks=dict(stack.frameworks),
                         ext_languages=dict(stack.languages), grep=grep, closed_world=tuple(sorted(closed.items())),
                         authors=authors, registry=registry, overlay=overlay, notes=tuple(notes))

    # ---- background runs and triggers ---------------------------------------------------------------
    def needs_run(self, project: str, head: str | None) -> bool:
        """Should the poller or an ingest count this head? Not when it was counted successfully already (unless discovery-owned settings still follow another record); a commit whose
        runs failed is retried until ``max_failed_attempts`` failures are on record (history keeps every failure)."""
        if head is None:
            return False
        ok = self._store.ok_discovery_for_commit(project, head)  # not the latest ok record: the head may have gone back
        if ok is not None:
            stored = self._store.read_settings(project)  # a dedup run is still due while discovery-owned settings follow another record
            return stored is not None and stored.set_by == "discovery" and stored.discovery_id != ok.id
        failures = 0
        for rec in self._store.list_discoveries(project, self.options.max_failed_attempts + 1):
            if rec.status == "ok":
                break
            if rec.commit == head:
                failures += 1
        return failures < self.options.max_failed_attempts

    def enqueue(self, project: str, trigger: str) -> None:
        """Run in the background (the caller does not wait). A project already queued is not queued twice."""
        if not self.options.enabled:
            return
        with self._guard:
            if project in self._queued:
                return
            self._queued[project] = self._pool.submit(self._background, project, trigger)

    def _background(self, project: str, trigger: str) -> None:
        with self._guard:
            self._queued.pop(project, None)
        try:
            self.run(project, trigger)
        except Exception:  # never kill the worker: the next trigger tries again
            log.exception("discovery of project %s crashed", project)

    def enqueue_all(self, trigger: str) -> None:
        for project in sorted(self._projects()):
            self.enqueue(project, trigger)

    def start(self) -> None:
        """At start: every project of the registry is counted once (a repeat is ``deduped``)."""
        self.enqueue_all("start")

    def on_catalogue_imported(self) -> None:
        self.enqueue_all("catalogue")

    def on_run_ingested(self, project: str) -> None:
        """A run was accepted: when the branch head moved since the last record, recount in the background."""
        if not self.options.enabled or project not in self._projects():
            return
        try:
            head = self._tree_for(project).head(self._projects()[project].branch)
        except Exception:  # the ingest never waits for or fails because of discovery
            log.warning("could not read the head of project %s after an ingest", project)
            return
        if self.needs_run(project, head):
            self.enqueue(project, "ingest")

    def join(self) -> None:
        """Wait for every queued run (tests and shutdown)."""
        while True:
            with self._guard:
                pending = list(self._queued.values())
            if not pending:
                break
            for fut in pending:
                fut.result()
        self._pool.submit(lambda: None).result()  # the run that is executing right now has left the queue already

    def close(self) -> None:
        self._pool.shutdown(wait=True)


class Poller:
    """The poll of the registry branches. ``step`` does one cycle when ``poll_s`` of the clock has passed since the last
    one (a thread calls it every few seconds; a test calls it with a fake clock)."""

    def __init__(self, discover: Discover):
        self._d = discover
        self._last: float | None = None

    def step(self) -> list[dict[str, Any]]:
        d = self._d
        if not d.options.enabled or d.options.poll_s <= 0:
            return []
        now = d._clock.now().timestamp()
        if self._last is not None and now - self._last < d.options.poll_s:
            return []
        self._last = now
        out: list[dict[str, Any]] = []
        for project, ref in sorted(d._projects().items()):
            try:
                head = d._tree_for(project).head(ref.branch)
            except Exception:
                log.warning("poll: could not read the head of project %s", project)
                continue
            if d.needs_run(project, head):
                out.append(d.run(project, "poll"))
        return out
