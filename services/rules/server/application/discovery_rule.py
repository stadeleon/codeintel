"""The writing rule of discovery (DESIGN 13.8): what a successful discovery does to the settings row.

Pure: it gets the row (or None) and the new record and returns a decision; the store executes it in the same
transaction that appended the record. The trigger of the run (start, poll, mcp, ...) is not an input: a manual run by an
agent and the poller have the same rights, and neither can overwrite a row the owner wrote.
"""
from __future__ import annotations

from typing import Any

from domain.applicability import Selection
from domain.discovery.merge import Doc, difference, merge
from ports.discovery import DiscoveryRecord, SettingsRow, SettingsWrite


def selection_from_proposal(proposal: Doc) -> Selection:
    return Selection(profile=proposal["profile"], approaches=frozenset(proposal.get("approaches", [])),
                     facets=frozenset(proposal.get("facets", [])),
                     dims={k: frozenset(v) for k, v in proposal.get("dims", {}).items()}, level=proposal["level"])


def selection_doc(selection: Selection) -> Doc:
    """The selection in the shape of a proposal (what ``merge`` and ``difference`` work with)."""
    return {"profile": selection.profile, "approaches": sorted(selection.approaches),
            "facets": sorted(selection.facets), "dims": {k: sorted(v) for k, v in sorted(selection.dims.items())},
            "level": selection.level}


def pending_change(row_base: Doc | None, proposal: Doc, current: Selection) -> dict[str, Any] | None:
    """What ``apply-discovery`` would change for an owner's row: the difference ``B -> P`` that is not already in the
    owner's values. None when nothing would change."""
    diff = difference(row_base, proposal)
    if diff is None:
        return None
    current_doc = selection_doc(current)
    if _normal(merge(row_base, proposal, current_doc)) == _normal(current_doc):
        return None
    return diff


def _normal(doc: Doc) -> Doc:
    return {"profile": doc["profile"], "level": doc["level"], "approaches": sorted(doc.get("approaches", [])),
            "facets": sorted(doc.get("facets", [])),
            "dims": {k: sorted(v) for k, v in sorted(doc.get("dims", {}).items()) if v}}


def decide(row: SettingsRow | None, record: DiscoveryRecord) -> SettingsWrite:
    """The table of DESIGN 13.8. A failed run (``status: error``) changes nothing."""
    if record.status != "ok" or record.proposal is None:
        return SettingsWrite(effect="none")
    proposal = record.proposal
    if row is None:  # the first successful discovery sets the settings
        return SettingsWrite(effect="initial", selection=selection_from_proposal(proposal),
                             catalogue_version=record.catalogue_version, kind="discovery-initial")
    if row.set_by == "discovery":
        if row.base == proposal:
            return SettingsWrite(effect="none", set_base=True)
        return SettingsWrite(effect="auto", selection=selection_from_proposal(proposal),
                             catalogue_version=record.catalogue_version, kind="discovery-auto")
    # the owner wrote the row: it is never changed here; only the state "pending" is reported
    if pending_change(row.base, proposal, row.selection) is None:
        return SettingsWrite(effect="none")
    return SettingsWrite(effect="pending")
