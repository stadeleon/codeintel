"""Raw reports on the data volume: ``<data>/raw/<project>/<run_id>.<ext>.gz``. Kept ``retention.raw_days`` so a run can
be parsed again after a parser fix; older files are deleted (at start and, at most once an hour, on a write)."""
from __future__ import annotations

import gzip
import os
import shutil
import time
from collections.abc import Callable

_PRUNE_EVERY_S = 3600


class FsRawStore:
    def __init__(self, data_dir: str, *, max_age_days: int | None = None, now: Callable[[], float] = time.time):
        self._root = os.path.join(data_dir, "raw")
        self._max_age_s = None if max_age_days is None else max_age_days * 86400
        self._now = now
        self._last_prune = 0.0
        self.prune()

    def prune(self) -> int:
        """Delete raw reports older than ``max_age_days``; returns how many went. A file that cannot be removed stays."""
        if self._max_age_s is None or not os.path.isdir(self._root):
            return 0
        now = self._now()
        self._last_prune = now
        removed = 0
        for project in os.listdir(self._root):
            folder = os.path.join(self._root, project)
            if not os.path.isdir(folder):
                continue
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                try:
                    if now - os.path.getmtime(path) > self._max_age_s:
                        os.remove(path)
                        removed += 1
                except OSError:
                    continue
        return removed

    def put(self, project: str, run_id: int, ext: str, data: bytes) -> str:
        folder = os.path.join(self._root, project)
        os.makedirs(folder, exist_ok=True)
        name = f"{run_id}.{ext}.gz"
        tmp = os.path.join(folder, f".{name}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(gzip.compress(data))
        os.replace(tmp, os.path.join(folder, name))
        if self._max_age_s is not None and self._now() - self._last_prune > _PRUNE_EVERY_S:
            self.prune()
        return f"raw/{project}/{name}"

    def remove_project(self, project: str) -> None:
        shutil.rmtree(os.path.join(self._root, project), ignore_errors=True)

    def remove(self, project: str, ref: str) -> None:
        prefix = f"raw/{project}/"
        name = ref[len(prefix):] if ref.startswith(prefix) else ""
        if name and "/" not in name and not name.startswith("."):
            try:
                os.remove(os.path.join(self._root, project, name))
            except OSError:
                pass

    def exists(self, project: str, ref: str) -> bool:
        prefix = f"raw/{project}/"
        name = ref[len(prefix):] if ref.startswith(prefix) else ""
        return bool(name) and "/" not in name and not name.startswith(".") and os.path.isfile(
            os.path.join(self._root, project, name))

    def get(self, project: str, ref: str) -> bytes | None:
        # the reference must stay inside this project's folder, whatever the database says
        prefix = f"raw/{project}/"
        name = ref[len(prefix):] if ref.startswith(prefix) else ""
        if not name or "/" in name or name.startswith("."):
            return None
        try:
            with open(os.path.join(self._root, project, name), "rb") as fh:
                return gzip.decompress(fh.read())
        except OSError:
            return None
