"""Build a throw-away git repository with dulwich (no git CLI): explicit author/commit times and zones."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from dulwich.objects import Blob, Commit, Tag, Tree
from dulwich.repo import Repo


def ts(s: str, offset_min: int = 0) -> tuple[int, int]:
    """'2026-11-28T23:30' written in a zone with the given offset (minutes east) -> (epoch, dulwich tz seconds)."""
    dt = datetime.fromisoformat(s).replace(tzinfo=timezone(timedelta(minutes=offset_min)))
    return int(dt.timestamp()), offset_min * 60


class FixtureRepo:
    def __init__(self, path: str):
        os.makedirs(path, exist_ok=True)
        self.path = path
        self.repo = Repo.init(path)

    def tree(self, files: dict[str, str]) -> bytes:
        root = Tree()
        sub: dict[str, Tree] = {}
        for p, text in files.items():
            blob = Blob.from_string(text.encode())
            self.repo.object_store.add_object(blob)
            d, _, name = p.rpartition("/")
            tree = sub.setdefault(d, Tree()) if d else root
            tree.add(name.encode(), 0o100644, blob.id)
        for d, t in sub.items():
            self.repo.object_store.add_object(t)
            root.add(d.split("/")[0].encode(), 0o40000, t.id)
        self.repo.object_store.add_object(root)
        return root.id

    def commit(self, message: str, author: tuple[int, int], parents: list[bytes] | None = None,
               committer: tuple[int, int] | None = None, files: dict[str, str] | None = None,
               ref: str | None = "refs/heads/main") -> bytes:
        c = Commit()
        c.parents = parents if parents is not None else ([self.repo.refs[ref.encode()]] if ref and ref.encode() in self.repo.refs else [])
        # no files given: inherit the parent tree (so a backlog file stays on the branch), else a one-file tree
        c.tree = self.tree(files) if files else (self.repo.object_store[c.parents[0]].tree if c.parents else self.tree({"f.txt": message}))
        c.author = c.committer = b"T <t@example.test>"
        c.author_time, c.author_timezone = author
        c.commit_time, c.commit_timezone = committer or author
        c.encoding = b"UTF-8"
        c.message = message.encode()
        self.repo.object_store.add_object(c)
        if ref:
            self.repo.refs[ref.encode()] = c.id
        return c.id

    def set_ref(self, ref: str, sha: bytes) -> None:
        self.repo.refs[ref.encode()] = sha

    def annotated_tag(self, name: str, sha: bytes) -> None:
        t = Tag()
        t.name, t.object, t.tag_time, t.tag_timezone = name.encode(), (Commit, sha), 1, 0
        t.tagger, t.message = b"T <t@example.test>", b"tag"
        self.repo.object_store.add_object(t)
        self.repo.refs[f"refs/tags/{name}".encode()] = t.id

    def close(self):
        self.repo.close()
