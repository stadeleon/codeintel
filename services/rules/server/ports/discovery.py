"""Ports of discovery: the commit of a project, the overlay facts, the stack dictionary, manifest parsers and the
stored proposals (DESIGN 13.12)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from domain.applicability import Selection
from domain.discovery.facts import PkgDep, StackConfig
from domain.discovery.structure import ImportEdge


class CommitTree(Protocol):
    """One project's git objects, read only. Nothing is checked out; secret files are named but never read."""

    def head(self, branch: str) -> str | None:
        """The commit ``refs/heads/<branch>`` points at, or None when the branch does not exist."""
        ...

    def paths(self, sha: str) -> tuple[str, ...]:
        """Sorted names of every file of the commit (names only)."""
        ...

    def read(self, sha: str, path: str) -> bytes | None:
        """The content of a file, or None when it is a secret, lies under ``.claude/`` or is too large."""
        ...

    def grep_files(self, sha: str, regex: str, include_globs: tuple[str, ...],
                   exclude_globs: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Names (never lines) of the files that hold ``regex``; secrets are excluded by the search itself."""
        ...

    def author_count(self, sha: str, commits: int) -> int:
        """How many different authors (after ``.mailmap``) wrote the last ``commits`` commits; the number only."""
        ...

    def read_many(self, sha: str, paths: Sequence[str]) -> dict[str, bytes]:
        """Contents of many files in one pass; a secret, a file under `.claude/`, an oversized or a missing file is left out."""
        ...


class OverlayFacts(Protocol):
    def registry_blocks(self, project: str) -> frozenset[str]:
        """Blocks of the overlay registry the project has: ``graph``, ``docs``, ``serena``."""
        ...

    def overlay_services(self, project: str) -> frozenset[str]:
        """Overlay services that know the project: ``worklog``."""
        ...


class StackSource(Protocol):
    def load(self) -> tuple[StackConfig, str]:
        """The stack dictionary and the SHA-256 of its file (part of the input key of a discovery)."""
        ...


# (format, path, data) -> (packages without a root, a note when the file is broken). Never raises.
ManifestParser = Callable[[str, str, bytes], tuple[list[PkgDep], str | None]]


@dataclass(frozen=True)
class DiscoveryRecord:
    """One row of the ``discovery`` table; rows are only ever added."""

    commit: str | None
    branch: str | None
    catalogue_version: int | None
    engine_version: str
    input_key: str | None  # None for an error row: a failed run may be tried again
    trigger: str
    status: str  # ok | error
    proposal: dict[str, Any] | None
    proposal_hash: str | None
    evidence: dict[str, Any] | None
    stack: dict[str, Any] | None
    error: str | None
    duration_ms: int
    started_at: str
    finished_at: str
    id: int | None = None


@dataclass(frozen=True)
class SettingsRow:
    """The settings row as the writing rule sees it, with the proposal it took its values from (the base ``B``)."""

    selection: Selection
    catalogue_version: int
    set_by: str  # owner | discovery
    discovery_id: int | None
    base: dict[str, Any] | None


@dataclass(frozen=True)
class SettingsWrite:
    """What the writing rule decided to do with the settings row."""

    effect: str  # initial | auto | none | pending
    selection: Selection | None = None  # set: replace the values (and the catalogue version)
    catalogue_version: int | None = None
    set_base: bool = False  # set: only move ``discovery_id`` to the new record
    kind: str | None = None  # history kind of a replacement: discovery-initial | discovery-auto


# (the settings row or None, the record just stored or re-met) -> what to do with the row
WritingRule = Callable[[SettingsRow | None, DiscoveryRecord], SettingsWrite]


@dataclass(frozen=True)
class SettingsMutation:
    """What an owner's action on discovery writes: the new values, who owns the row, the base and the history row."""

    selection: Selection
    catalogue_version: int
    set_by: str
    discovery_id: int | None
    history: dict[str, Any]  # kind, by, commit, discovery_id, before, after


# (row or None, latest successful record or None) -> mutation; raises LookupError when there is nothing to do (HTTP 409)
SettingsChange = Callable[[SettingsRow | None, DiscoveryRecord | None], SettingsMutation]


class DiscoveryStore(Protocol):
    def discovery_by_key(self, project: str, input_key: str) -> DiscoveryRecord | None: ...

    def latest_discovery(self, project: str, status: str | None = "ok") -> DiscoveryRecord | None: ...

    def list_discoveries(self, project: str, limit: int) -> list[DiscoveryRecord]:
        """Newest first; ``evidence`` and ``stack`` are left out."""
        ...

    def get_discovery(self, project: str, discovery_id: int) -> DiscoveryRecord | None: ...

    def ok_discovery_for_commit(self, project: str, commit: str) -> DiscoveryRecord | None:
        """The newest successful record of this commit (any other record may be newer), or None."""
        ...

    def reapply_discovery(self, project: str, discovery_id: int, rule: WritingRule, at: str) -> SettingsWrite:
        """Run the writing rule for an existing record (a dedup hit) in one transaction."""
        ...

    def mutate_settings(self, project: str, change: SettingsChange, at: str) -> None:
        """Apply an owner's change computed from the row and the latest successful record read inside the transaction."""
        ...

    def add_discovery(self, project: str, record: DiscoveryRecord) -> int:
        """Append a record. A repeated ``input_key`` raises ``LookupError`` naming the existing id."""
        ...

    def record_discovery(self, project: str, record: DiscoveryRecord, rule: WritingRule,
                         keep: int) -> tuple[int, SettingsWrite]:
        """In ONE transaction: append the record, read the settings row, run ``rule`` and write what it decides
        (with a history row), then trim old records (never one that settings or history point at)."""
        ...


# ---------------------------------------------------------------------------------------------- structure (DESIGN 15)

@dataclass(frozen=True)
class ScanResult:
    """The import edges read from the files of a commit (never from the working tree) and what could not be read."""

    edges: tuple[ImportEdge, ...]
    unresolved: int  # relative imports that did not resolve to a file of the commit
    notes: tuple[str, ...] = ()  # a few examples and files that could not be parsed


class ImportGraph(Protocol):
    def scan(self, tree: CommitTree, sha: str, source_paths: tuple[str, ...], roots: tuple[str, ...]) -> ScanResult:
        """Import edges (file -> file of the same commit) of ``source_paths``. External packages are not edges."""
        ...


@dataclass(frozen=True)
class GraphInfo:
    sha: str | None
    stale: bool
    failure: str | None = None  # set when the graph did not answer: the classified reason (unreachable, timeout, auth, ...)


@dataclass(frozen=True)
class GraphUses:
    """Usage weights from the code graph: ``(from directory, to directory) -> references`` folded to ``depth`` directories."""

    pairs: dict[tuple[str, str], int]
    status: str  # ok | truncated | unavailable
    sha: str | None = None
    stale: bool = False
    reason: str | None = None


class GraphPort(Protocol):
    def info(self, project: str) -> GraphInfo | None:
        """Which commit the graph of ``project`` describes; a ``GraphInfo`` with ``failure`` set (the classified reason) when the graph does not answer."""
        ...

    def uses(self, project: str, fold_depth: int, limit: int, exclude: str = "") -> GraphUses:
        """Folded references of ``project`` (every call names the project). Files matching the regular expression
        ``exclude`` (tests) are left out on both ends. ``unavailable`` when the graph does not answer
        or does not know the project; ``truncated`` when the answer has exactly ``limit`` rows (so it may be cut)."""
        ...


@dataclass(frozen=True)
class StructureRecord:
    """The structure of one discovery: the matrix, what each evaluator said, and the host part (DESIGN 15.4)."""

    discovery_id: int
    engine: str
    bindings_sha: str
    graph_sha: str | None
    graph_status: str  # ok | truncated | unavailable
    matrix: dict[str, Any]
    evaluators: list[dict[str, Any]]
    detail: dict[str, Any]
    run_id: int | None
    host: dict[str, Any] | None
    duration_ms: int
    computed_at: str


@dataclass(frozen=True)
class StackDecision:
    component_key: str  # root:ecosystem:name
    status: str  # confirmed | rejected
    reason: str | None
    at: str
    by: str


class StructureStore(Protocol):
    def get_structure(self, project: str, discovery_id: int) -> StructureRecord | None: ...

    def save_structure(self, project: str, record: StructureRecord) -> None:
        """Insert or replace the structure of a discovery (its ``host`` part is kept when the row exists)."""
        ...

    def set_structure_host(self, project: str, discovery_id: int, host: dict[str, Any]) -> None:
        """Store the host part. ``LookupError`` when the discovery has no structure row yet."""
        ...

    def stack_decisions(self, project: str) -> list[StackDecision]: ...

    def set_stack_decision(self, project: str, decision: StackDecision) -> None: ...
