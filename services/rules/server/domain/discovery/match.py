"""Evaluation of a marker against the facts of a tree (DESIGN 13.3): fired or not, how many, examples."""
from __future__ import annotations

import typing as t
from dataclasses import dataclass

from domain.discovery import markers as m
from domain.discovery.evidence import first_examples
from domain.discovery.facts import TreeFacts, lookup
from domain.discovery.rules import DiscoveryRules
from domain.discovery.stack import language_shares, norm_name
from domain.discovery.tree import dir_prefixes, is_content_ignored, is_ignored, visible_paths
from domain.globs import glob_match


@dataclass(frozen=True)
class Hit:
    hit: bool
    count: int
    examples: tuple[str, ...] = ()
    children: tuple[tuple[m.Marker, Hit], ...] = ()


class View:
    """A tree prepared for matching: visible paths, directory matches cached."""

    def __init__(self, facts: TreeFacts, rules: DiscoveryRules | None, *, honour_ignore: bool = True):
        """``honour_ignore=False`` is the view of the process markers: they look for meta files (agent definitions,
        ``CLAUDE.md``, specs), which the ``ignore`` globs hide from the structural markers on purpose (``**/*.md``)."""
        self.facts = facts
        self.rules = rules
        self.paths = visible_paths(facts.paths, rules if honour_ignore else None)
        self._dirs: dict[str, bool] = {}
        self._prefixes = {p: dir_prefixes(p) for p in self.paths}
        share_min = rules.language_share_min if rules else 0.05
        self.languages = language_shares(self.paths, facts.stack, share_min)
        self._grep = {(g.regex, g.globs): g.files for g in facts.grep}

    def dir_matches(self, glob: str, d: str) -> bool:
        key = glob + "\0" + d
        if key not in self._dirs:
            self._dirs[key] = glob_match(glob, d)
        return self._dirs[key]

    def grep_files(self, regex: str, globs: tuple[str, ...]) -> tuple[str, ...]:
        found = self._grep.get((regex, globs), ())
        return tuple(sorted({f for f in found if not is_ignored(self.rules, f)
                             and not is_content_ignored(self.rules, f) and any(glob_match(g, f) for g in globs)}))


def is_dir_glob(glob: str) -> bool:
    return glob.endswith("/")


def path_matches(view: View, glob: str) -> tuple[list[str], list[str]]:
    """``(matching files, matching directories)``. A directory glob (trailing ``/``) matches a file that has a
    directory prefix matching it; a plain glob matches a file path."""
    if is_dir_glob(glob):
        pattern = glob[:-1]
        files: list[str] = []
        dirs: set[str] = set()
        for p in view.paths:
            hit = [d for d in view._prefixes[p] if view.dir_matches(pattern, d)]
            if hit:
                files.append(p)
                dirs.update(hit)
        return files, sorted(dirs)
    return [p for p in view.paths if glob_match(glob, p)], []


def evaluate(marker: m.Marker, view: View) -> Hit:
    if isinstance(marker, m.Glob):
        files, dirs = path_matches(view, marker.pattern)
        return Hit(bool(files), len(files), first_examples(dirs if is_dir_glob(marker.pattern) else files))
    if isinstance(marker, m.PathMin):
        files, dirs = path_matches(view, marker.path)
        return Hit(len(files) >= marker.min, len(files), first_examples(dirs if is_dir_glob(marker.path) else files))
    if isinstance(marker, m.PathDistinct):
        files, dirs = path_matches(view, marker.path)
        if not is_dir_glob(marker.path):
            dirs = sorted({p.rsplit("/", 1)[0] if "/" in p else "." for p in files})
        return Hit(len(dirs) >= marker.min_distinct, len(dirs), first_examples(d + "/" for d in dirs))
    if isinstance(marker, m.Dep):
        wanted = {norm_name(marker.ecosystem, n) for n in marker.names}
        found = {f"{d.name} {d.version} ({d.root}: {d.source})" for d in view.facts.deps
                 if d.ecosystem == marker.ecosystem and norm_name(d.ecosystem, d.name) in wanted}
        return Hit(bool(found), len(found), first_examples(found))
    if isinstance(marker, m.Content):
        files = view.grep_files(marker.regex, marker.globs)
        return Hit(len(files) >= marker.min_files, len(files), first_examples(files))
    if isinstance(marker, m.LanguagesMin):
        langs = [str(r["language"]) for r in view.languages]
        return Hit(len(langs) >= marker.min, len(langs), first_examples(langs))
    if isinstance(marker, m.AuthorsMin):
        n = lookup(view.facts.authors, marker.commits)
        return Hit(n >= marker.min, n)
    if isinstance(marker, m.Registry):
        ok = marker.name in view.facts.registry
        return Hit(ok, int(ok), (marker.name,) if ok else ())
    if isinstance(marker, m.Overlay):
        ok = marker.name in view.facts.overlay
        return Hit(ok, int(ok), (marker.name,) if ok else ())
    if isinstance(marker, (m.Any, m.All)):
        kids = tuple((c, evaluate(c, view)) for c in marker.items)
        fired = [h for _, h in kids if h.hit]
        ok = bool(fired) if isinstance(marker, m.Any) else len(fired) == len(kids)
        return Hit(ok, len(fired), first_examples(e for h in fired for e in h.examples), kids)
    return Hit(False, 0)


def hit_to_data(marker: m.Marker, hit: Hit) -> dict[str, t.Any]:
    """One marker line of the evidence (DESIGN 13.5)."""
    out: dict[str, t.Any] = {"marker": m.describe(marker), "hit": hit.hit, "count": hit.count}
    if hit.examples:
        out["examples"] = list(hit.examples)
    if hit.children:
        out["children"] = [hit_to_data(c, h) for c, h in hit.children]
    return out
