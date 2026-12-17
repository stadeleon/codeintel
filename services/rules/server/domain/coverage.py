"""Coverage of the effective rules: what a run really checked, and what only a person can check."""
from __future__ import annotations

HUMAN_KINDS = frozenset({"review", "manual"})


def is_human_only(check_kinds: tuple[str, ...]) -> bool:
    """A rule checked only by review or by hand (or by nothing machine-readable): a person's claim."""
    return set(check_kinds) <= HUMAN_KINDS


def rule_state(check_kinds: tuple[str, ...], checks: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """``checks``: ``(suite, passed|failed)`` for the rule from the last runs of the branch.

    Returns ``(state, checked_by)`` with state ``human``, ``failed``, ``passed`` or ``not_checked``. A rule that only
    people check is never ``passed`` — even when some test is mapped to it.
    """
    if is_human_only(check_kinds):
        return "human", []
    suites = sorted({suite for suite, _ in checks})
    if not suites:
        return "not_checked", []
    return ("failed" if any(state == "failed" for _, state in checks) else "passed"), suites
