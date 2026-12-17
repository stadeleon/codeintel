"""Ports of run ingest: stored runs and findings, raw reports, the git history of a project."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from domain.tool_exceptions import ToolExceptionSet


@dataclass(frozen=True)
class NewFinding:
    rule_id: str | None
    raw_rule: str | None
    severity: str
    severity_source: str  # catalogue | override | tool | mapping
    path: str | None
    line: int | None
    symbol: str | None
    message: str
    fingerprint: str
    test_id: str | None
    outside_profile: bool
    value: float | None = None
    threshold: float | None = None
    unit: str | None = None
    excepted_source: str | None = None  # the exception file that lists this finding (DESIGN 15.5)
    excepted_reason: str | None = None


@dataclass(frozen=True)
class NewRun:
    suite: str
    tool: str
    format: str
    branch: str
    commit: str
    dirty: bool
    trigger: str
    tool_version: str | None
    started_at: str | None
    received_at: str
    status: str
    status_reason: str | None
    catalogue_version: int | None
    settings_hash: str | None
    mapping_hash: str | None
    counts: dict[str, int]
    tests_total: int | None = None
    tests_skipped: int = 0
    findings: list[NewFinding] = field(default_factory=list)
    coverage: list[tuple[str, str]] = field(default_factory=list)  # (rule id, passed|failed)
    recommendations: list[dict[str, Any]] = field(default_factory=list)  # {kind, text, fingerprint, rule_id?}


class RunStore(Protocol):
    def add_run(self, project: str, run: NewRun) -> int:
        """Store the run with its findings, coverage and recommendations in one transaction; returns the run id."""
        ...

    def set_raw_ref(self, project: str, run_id: int, ref: str) -> None: ...

    def prune_runs(self, project: str, keep: int, main_branch: str | None = None) -> list[str]:
        """Delete runs beyond the newest ``keep`` of every (branch, suite), never the runs that make a branch state (and
        the run before each, which ``new_only`` compares with); returns the raw references of the deleted runs."""
        ...

    def state_runs(self, project: str, branch: str) -> list[dict[str, Any]]:
        """The runs that make up the state of ``branch``: the last run of every suite (an ``invalid`` run does not
        replace the previous valid one; an ``error`` run does and contributes nothing)."""
        ...

    def runs(self, project: str, branch: str | None = None, suite: str | None = None) -> list[dict[str, Any]]: ...

    def run(self, project: str, run_id: int) -> dict[str, Any] | None: ...

    def recommendations(self, project: str, kind: str | None = None) -> list[dict[str, Any]]: ...

    def findings_of(self, project: str, run_ids: list[int]) -> list[dict[str, Any]]: ...

    def coverage_of(self, project: str, run_ids: list[int]) -> list[dict[str, Any]]: ...


class RawStore(Protocol):
    def remove(self, project: str, ref: str) -> None:
        """Delete a stored raw report (a missing one is not an error)."""
        ...

    def put(self, project: str, run_id: int, ext: str, data: bytes) -> str:
        """Keep a raw report (compressed); returns its reference, relative to the data volume."""
        ...

    def get(self, project: str, ref: str) -> bytes | None:
        """The raw report behind a stored reference (decompressed), or None."""
        ...

    def remove_project(self, project: str) -> None: ...


class GitRepo(Protocol):
    def has_commit(self, project: str, sha: str) -> bool: ...

    def branch_head(self, project: str, branch: str) -> str | None:
        """Live head of the branch in the project's ``.git``, or None when the branch does not exist."""
        ...


class ToolExceptionsUnavailable(Exception):
    """An exception file named by the mapping is missing or broken: reported as a finding about the mapping."""


class ToolExceptionSource(Protocol):
    def load(self, source: str, fmt: str) -> ToolExceptionSet:
        """The exceptions of ``guards/<path>`` read as ``fmt``. Raises ``ToolExceptionsUnavailable``."""
        ...


class GuardInventory(Protocol):
    def inventory(self) -> dict[str, dict[str, Any]]:
        """What the guards of the overlay hold, counted from their files: tool -> {n, unit, file, detail, reason}."""
        ...
