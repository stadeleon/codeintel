"""The git history of each registry project, read from its mounted ``.git`` (``<repos_dir>/<key>/git``, read-only)."""
from __future__ import annotations

import os
import re
import subprocess

_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_TIMEOUT_S = 30


class GitHistory:
    def __init__(self, repos_dir: str):
        self._repos = repos_dir

    def _git(self, project: str, *args: str) -> subprocess.CompletedProcess[bytes] | None:
        git_dir = os.path.join(self._repos, project, "git")
        if not os.path.isdir(git_dir):
            return None
        try:
            return subprocess.run(["git", f"--git-dir={git_dir}", *args], capture_output=True, env=_ENV,
                                  timeout=_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None

    def has_commit(self, project: str, sha: str) -> bool:
        if not _SHA.match(sha):
            return False
        proc = self._git(project, "cat-file", "-e", f"{sha}^{{commit}}")
        return proc is not None and proc.returncode == 0

    def branch_head(self, project: str, branch: str) -> str | None:
        if not _BRANCH.match(branch) or ".." in branch:
            return None
        proc = self._git(project, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        if proc is None or proc.returncode != 0:
            return None
        return proc.stdout.decode().strip() or None
