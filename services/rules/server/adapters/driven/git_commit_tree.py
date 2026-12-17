"""The commit of a project read with ``git --git-dir`` (DESIGN 13.2): names of files, a few manifests, names of files
that hold a marker, the number of authors. Read only; nothing is checked out.

What is never read: a file under ``secret-excludes.txt`` (it is named in the tree, but its content is not read and the
searches exclude it), anything under ``.claude/`` (only the names count), a file larger than ``max_file_bytes``. Lines of
code and author addresses are never returned: ``grep_files`` gives file names, ``author_count`` a number.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from collections.abc import Sequence

from ports.catalogue import SourceError

_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_TIMEOUT_S = 30


def load_secret_patterns(path: str) -> tuple[str, ...]:
    """Patterns of ``secret-excludes.txt`` (rsync syntax). ``+`` lines (exceptions) are ignored: stricter is safe."""
    patterns: list[str] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith(("#", "+")):
                patterns.append(line)
    return tuple(patterns)


class SecretPaths:
    """Which paths of a commit are secrets or must not be read: the patterns of ``secret-excludes.txt`` and ``.claude/``."""

    def __init__(self, patterns: Sequence[str]):
        self._patterns = tuple(patterns) + (".claude/",)

    def matches(self, path: str) -> bool:
        parts = path.split("/")
        for pattern in self._patterns:
            if pattern.endswith("/"):
                if any(fnmatch.fnmatchcase(seg, pattern[:-1]) for seg in parts[:-1]):
                    return True
            elif "/" in pattern:
                if fnmatch.fnmatchcase(path, pattern.lstrip("/")):
                    return True
            elif any(fnmatch.fnmatchcase(seg, pattern) for seg in parts):
                return True
        return False

    def pathspecs(self) -> list[str]:
        """``git`` exclusions that keep a search out of the same paths."""
        out = []
        for pattern in self._patterns:
            if pattern.endswith("/"):
                out.append(f":(exclude,glob)**/{pattern[:-1]}/**")
            elif "/" in pattern:
                out += [f":(exclude,glob){pattern.lstrip('/')}", f":(exclude,glob){pattern.lstrip('/')}/**"]
            else:
                out += [f":(exclude,glob)**/{pattern}", f":(exclude,glob)**/{pattern}/**"]
        return out


class GitCommitTree:
    def __init__(self, git_dir: str, *, secrets: SecretPaths, max_file_bytes: int, max_grep_files: int):
        self._git_dir = git_dir
        self._secrets = secrets
        self._max_file_bytes = max_file_bytes
        self._max_grep_files = max_grep_files

    def _run(self, *args: str, ok: tuple[int, ...] = (0,), config: Sequence[str] = ()) -> subprocess.CompletedProcess[bytes]:
        cmd = ["git", "-c", "safe.directory=*", *[x for c in config for x in ("-c", c)], f"--git-dir={self._git_dir}", *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, env=_ENV, timeout=_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceError(f"git {args[0]} failed on {self._git_dir}: {type(exc).__name__}") from exc
        if proc.returncode not in ok:
            reason = proc.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
            raise SourceError(f"git {args[0]} failed on {self._git_dir}: {reason[0][:200] if reason else proc.returncode}")
        return proc

    @staticmethod
    def _sha(sha: str) -> str:
        if not _SHA.match(sha):
            raise SourceError("not a 40-character lowercase commit SHA")
        return sha

    def head(self, branch: str) -> str | None:
        if not _BRANCH.match(branch) or ".." in branch:
            return None
        proc = self._run("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}", ok=(0, 1))
        return proc.stdout.decode().strip() or None if proc.returncode == 0 else None

    def paths(self, sha: str) -> tuple[str, ...]:
        out = self._run("ls-tree", "-r", "-z", "--name-only", f"{self._sha(sha)}^{{tree}}").stdout
        return tuple(sorted(p for p in out.decode("utf-8", "replace").split("\0") if p))

    def read(self, sha: str, path: str) -> bytes | None:
        self._sha(sha)
        if self._secrets.matches(path):
            return None
        size = self._run("cat-file", "-s", f"{sha}:{path}", ok=(0, 128)).stdout.strip()
        if not size.isdigit() or int(size) > self._max_file_bytes:
            return None
        return self._run("cat-file", "blob", f"{sha}:{path}").stdout

    def grep_files(self, sha: str, regex: str, include_globs: tuple[str, ...],
                   exclude_globs: tuple[str, ...] = ()) -> tuple[str, ...]:
        self._sha(sha)
        spec = [f":(glob){g}" for g in include_globs] + [f":(exclude,glob){g}" for g in exclude_globs] \
            + self._secrets.pathspecs()
        for engine in ("-P", "-E"):  # PCRE is closest to the regular expressions of the catalogue; ERE is the fallback
            proc = self._run("grep", "-l", "-z", engine, "-I", "-e", regex, sha, "--", *spec, ok=(0, 1, 2))
            if proc.returncode == 2 and b"-P" in proc.stderr and engine == "-P":
                continue
            if proc.returncode == 2:
                raise SourceError(f"git grep failed on {self._git_dir}: {proc.stderr.decode('utf-8', 'replace')[:200]}")
            break
        prefix = f"{sha}:"
        names = sorted({p[len(prefix):] for p in proc.stdout.decode("utf-8", "replace").split("\0") if p.startswith(prefix)})
        return tuple(names[: self._max_grep_files])

    def author_count(self, sha: str, commits: int) -> int:
        self._sha(sha)
        if commits < 1:
            raise SourceError("the number of commits to count authors in must be at least 1")
        config: list[str] = []
        if self._run("cat-file", "-e", f"{sha}:.mailmap", ok=(0, 1, 128)).returncode == 0:
            config.append(f"mailmap.blob={sha}:.mailmap")
        out = self._run("log", "--use-mailmap", "-n", str(int(commits)), "--format=%aE", sha, config=config).stdout
        return len({line.strip().lower() for line in out.decode("utf-8", "replace").splitlines() if line.strip()})

    def read_many(self, sha: str, paths: Sequence[str]) -> dict[str, bytes]:
        """Many files with ONE ``git cat-file --batch`` (a file per process would take minutes on a big tree). The same
        rules as ``read``: secrets, ``.claude/``, files over ``max_file_bytes`` and missing files are left out."""
        self._sha(sha)
        wanted = [p for p in dict.fromkeys(paths) if not self._secrets.matches(p) and "\n" not in p]
        if not wanted:
            return {}
        cmd = ["git", "-c", "safe.directory=*", f"--git-dir={self._git_dir}", "cat-file", "--batch"]
        stdin = "".join(f"{sha}:{p}\n" for p in wanted).encode("utf-8")
        try:
            proc = subprocess.run(cmd, input=stdin, capture_output=True, env=_ENV, timeout=_TIMEOUT_S * 10, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SourceError(f"git cat-file failed on {self._git_dir}: {type(exc).__name__}") from exc
        if proc.returncode != 0:
            raise SourceError(f"git cat-file failed on {self._git_dir}: {proc.returncode}")
        out: dict[str, bytes] = {}
        data, pos = proc.stdout, 0
        for path in wanted:
            end = data.index(b"\n", pos)
            header = data[pos:end].decode("utf-8", "replace").split()
            pos = end + 1
            if len(header) == 3 and header[1] == "blob":
                size = int(header[2])
                if size <= self._max_file_bytes:
                    out[path] = data[pos:pos + size]
                pos += size + 1  # the content and the newline that follows it
        return out
