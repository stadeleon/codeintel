"""Fingerprint of a finding (DESIGN 3.3): what stays the same when the code around it moves.

``new / fixed / unchanged`` between two runs is decided by comparing fingerprints, so a finding that only moved to
another line must keep its fingerprint: line numbers are stripped from the message before hashing.
"""
from __future__ import annotations

import hashlib
import re

_LINE_WORDS = re.compile(r"\b(line|lines|ln|l)\s*\d+(\s*[-–]\s*\d+)?", re.IGNORECASE)
_PATH_POSITION = re.compile(r":\d+(?::\d+)?(?=[:\s]|$)")
_SPACES = re.compile(r"\s+")


def normalize_message(message: str) -> str:
    """The message without line numbers (``at line 10``, ``a.ts:10:5``) and with squeezed whitespace."""
    text = _LINE_WORDS.sub(lambda m: m.group(1).lower(), message)
    text = _PATH_POSITION.sub("", text)
    return _SPACES.sub(" ", text).strip()


def fingerprint(*, rule: str, path: str | None, symbol: str | None, message: str, test_id: str | None = None,
                partial: str | None = None) -> str:
    """SHA-256 hex.

    * the tool's own ``partial`` fingerprint, when it gives one: rule + partial;
    * a finding with a place: rule, path and the symbol (or, without one, the message with line numbers removed);
    * a finding without a place (a test): rule and test id.
    """
    if partial:
        parts = ["partial", rule, partial]
    elif path is None and symbol is None:
        parts = ["test", rule, test_id or normalize_message(message)]
    else:
        parts = ["place", rule, path or "", symbol if symbol else normalize_message(message)]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
