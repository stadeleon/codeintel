"""Read-only access to a git repository through the ``git`` binary (the catalogue tree, project ``.git`` dirs)."""
from __future__ import annotations

import subprocess

from ports.catalogue import SourceError

_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
_TIMEOUT_S = 30


class GitTree:
    """A working tree (``path``) read with git; nothing is ever written to it."""

    def __init__(self, path: str):
        self.path = path

    def _run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        try:
            proc = subprocess.run(["git", "-C", self.path, *args], capture_output=True, timeout=_TIMEOUT_S,
                                  env={"PATH": "/usr/local/bin:/usr/bin:/bin", **_ENV}, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceError(f"git failed in {self.path}: {exc}") from exc
        if check and proc.returncode != 0:
            raise SourceError(f"git {args[0]} failed in {self.path}: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return proc

    def head(self) -> str:
        return self._run("rev-parse", "HEAD").stdout.decode().strip()

    def is_clean(self) -> bool:
        return self._run("status", "--porcelain").stdout.strip() == b""

    def show(self, path: str, rev: str = "HEAD") -> bytes:
        """Content of ``path`` at ``rev`` (a commit SHA: what was checked, not whatever HEAD became since)."""
        return self._run("show", f"{rev}:{path}").stdout

    def exists(self, path: str, rev: str = "HEAD") -> bool:
        return self._run("cat-file", "-e", f"{rev}:{path}", check=False).returncode == 0
