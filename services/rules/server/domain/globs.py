"""Path globs: ``*`` stays inside one path segment, ``**`` crosses segments, ``?`` is one character."""
from __future__ import annotations

import re
from functools import lru_cache


def _body(pattern: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                i += 2
                if pattern[i:i + 1] == "/":  # "**/" also matches zero segments
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(_body(pattern) + r"\Z")


def glob_match(pattern: str, path: str) -> bool:
    return _compile(pattern).match(path) is not None


def glob_regex(pattern: str) -> str:
    """The same glob as an anchored regular expression that a graph database can evaluate (RE2 subset). A trailing `/` names a
    directory: the pattern then matches every path below it, as ``glob_hit`` does."""
    if pattern.endswith("/"):
        return "^" + _body(pattern[:-1]) + "/.*$"
    return "^" + _body(pattern) + "$"
