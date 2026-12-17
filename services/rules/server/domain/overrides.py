"""Project exceptions to the catalogue: disable a rule, enable an optional one, change a severity."""
from __future__ import annotations

from dataclasses import dataclass

ACTIONS = ("disable", "enable", "severity")
SEVERITIES = ("note", "warning", "critical")


@dataclass(frozen=True)
class Override:
    rule_id: str
    action: str  # "disable" | "enable" | "severity"
    severity: str | None = None
    paths: tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class OverrideRow:
    """A stored override: the exception plus its identity and bookkeeping."""

    id: int
    rule_id: str
    action: str
    severity: str | None
    paths: tuple[str, ...]
    reason: str
    created_at: str
    review_by: str | None = None

    def as_override(self) -> Override:
        return Override(rule_id=self.rule_id, action=self.action, severity=self.severity, paths=self.paths,
                        reason=self.reason)


def validate_override(o: Override) -> None:
    """Every exception is measured and justified: a reason is mandatory. Raises ``ValueError``."""
    if not o.rule_id or not o.rule_id.strip():
        raise ValueError("override.rule_id: must not be empty")
    if o.action not in ACTIONS:
        raise ValueError(f"override.action: must be one of {', '.join(ACTIONS)}")
    if o.action == "severity" and o.severity not in SEVERITIES:
        raise ValueError(f"override.severity: must be one of {', '.join(SEVERITIES)} for action 'severity'")
    if not isinstance(o.reason, str) or not o.reason.strip():
        raise ValueError("override.reason: a reason is required")
