"""A ready-made world for the ingest / query / MCP / HTTP tests: real app, real git repos, imported catalogue,
saved settings, a mapping file.  Everything goes through the public seams of ``support``.

Catalogue facts used (dev-rules 1bf2b6f, all unrestricted by profile/approach/facet/process, so they apply to the
default selection profile=none, level=standard):

    TEST-004  [test, build-graph]  {standard: warning, strict: critical}
    TEST-018  [test]               {standard: warning, strict: warning}
    SEC-002   [review, script]     critical on every level
    TEST-011  [measurement]        {standard: warning, strict: warning}
    TEST-017  [test, review]       warning
    TEST-013  [lint, review]       {standard: warning, strict: critical}
    DOC-001   [review]             human only
    ARCH-005  [review, arch-test]  needs approach ``hexagonal`` -> OUTSIDE the default selection
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import yaml

from domain.applicability import Override, Selection
from support import Env, make_settings

MAPPING = {
    "project": "sample",
    "suites": {
        "unit": {
            "tool": "vitest", "format": "junit", "unmapped": "note",
            "map": {
                "probe *": ["TEST-004"],
                "stable *": ["TEST-018"],
                "double *": ["TEST-018", "SEC-002"],
                "outside *": ["ARCH-005"],
                "human *": ["DOC-001"],
            },
        },
        "stale": {
            "tool": "vitest", "format": "junit", "unmapped": "note",
            "map": {"ghost *": ["TEST-017"]},
        },
        "quiet": {
            "tool": "pytest", "format": "junit", "unmapped": "ignore",
            "map": {"stable *": ["TEST-018"]},
        },
        "semgrep": {
            "tool": "semgrep", "format": "sarif", "unmapped": "note",
            "map": {"rules.no-print-debug": ["TEST-013"]},
        },
        "go": {"tool": "go-test", "format": "go-test-json", "unmapped": "note",
               "map": {"TestBackoffGrowsAndCaps": ["TEST-018"]}},
    },
    "applies_to": {
        "TEST-004": ["web/src/**"],
        "TEST-018": ["server/**", "web/**"],
    },
}

# passing tests that match EVERY pattern of suite "unit": a report that carries them leaves no stale pattern behind
BASE_CASES = [("m", "probe base", "pass"), ("m", "stable base", "pass"), ("m", "double base", "pass"),
              ("m", "outside base", "pass"), ("m", "human base", "pass")]

DEFAULT_SELECTION = Selection(profile="none", approaches=frozenset(), facets=frozenset(), dims={}, level="standard")


def selection(level="standard", profile="none", approaches=(), facets=(), process=()):
    return Selection(profile=profile, approaches=frozenset(approaches), facets=frozenset(facets),
                     dims={"process": frozenset(process)} if process else {}, level=level)


def junit(cases) -> bytes:
    """cases: iterable of (classname, name, state) with state pass | fail | error | skip."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<testsuites name="t">', '<testsuite name="s">']
    n = 0
    for classname, name, state in cases:
        n += 1
        esc = name.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
        body = {"pass": "", "fail": '<failure message="boom" type="AssertionError">boom</failure>',
                "error": '<error message="crash"/>', "skip": "<skipped/>"}[state]
        out.append(f'<testcase classname="{classname}" name="{esc}">{body}</testcase>')
    out[2] = f'<testsuite name="s" tests="{n}">'
    out += ["</testsuite>", "</testsuites>"]
    return "\n".join(out).encode()


def canonical(findings, tests_total=1, tool="timing") -> bytes:
    return json.dumps({"tool": tool, "tool_version": "1", "tests_total": tests_total, "findings": findings}).encode()


class World:
    def __init__(self, *, config=None, with_catalogue=True, level="standard", mapping=MAPPING, settings=True,
                 extra_mappings=None):
        self.env = Env(config=config)
        if mapping is not None:
            (self.env.mappings_dir / "sample.yaml").write_text(yaml.safe_dump(mapping), encoding="utf-8")
        for key, data in (extra_mappings or {}).items():
            (self.env.mappings_dir / f"{key}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        self.repo = self.env.project_repo("sample")
        self.main_commit = self.repo.commit({"README.md": "one\n", "web/src/a.ts": "1\n"}, "c1")
        self.other = self.env.project_repo("demo")
        self.other_commit = self.other.commit({"README.md": "demo\n"}, "k1")
        self.client = self.env.start()
        self.H = Env.H
        self.HO = self.env.HO  # the owner session: needed by every change of settings, exceptions, pin and results
        self.version = self.env.import_catalogue()["version_id"] if with_catalogue else None
        self.store, self.settings = make_settings(self.env)
        if settings and with_catalogue:
            self.settings.save("sample", selection(level), self.version)
            self.settings.save("demo", selection(level), self.version)

    def close(self):
        self.store.close()
        self.env.close()

    # ---- writes -----------------------------------------------------------
    def set_level(self, level, project="sample"):
        self.settings.save(project, selection(level), self.version)

    def override(self, rule_id, action, severity=None, reason="because", paths=(), project="sample"):
        return self.settings.add_override(project, Override(rule_id=rule_id, action=action, severity=severity,
                                                            paths=tuple(paths), reason=reason))

    def post_run(self, report=b"", *, project="sample", suite="unit", format="junit", branch="dev", commit=None,
                 dirty=False, trigger="agent", tool="vitest", tool_error=None, tool_version=None, meta_extra=None,
                 filename="report.xml", with_report=True):
        meta = {"suite": suite, "tool": tool, "format": format, "branch": branch,
                "commit": self.repo.head() if commit is None else commit, "dirty": dirty, "trigger": trigger}
        if tool_error is not None:
            meta["tool_error"] = tool_error
        if tool_version:
            meta["tool_version"] = tool_version
        meta.update(meta_extra or {})
        files = {"report": (filename, report, "application/octet-stream")} if with_report else None
        return self.client.post(f"/api/projects/{project}/runs", headers=self.H, data={"meta": json.dumps(meta)},
                                files=files)

    # ---- reads ------------------------------------------------------------
    def q(self, project, sql, *args):
        con = sqlite3.connect(f"file:{self.env.project_db(project)}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()

    def runs(self, project="sample"):
        return self.q(project, 'SELECT * FROM run ORDER BY id')

    def findings(self, project="sample", run_id=None):
        if run_id is None:
            return self.q(project, "SELECT * FROM finding ORDER BY id")
        return self.q(project, "SELECT * FROM finding WHERE run_id = ? ORDER BY id", run_id)

    def commit_on(self, branch, files=None, message="c"):
        """Commit on ``branch`` (created from the current head when new) and return the SHA."""
        from support import git

        existing = git(self.repo.path, "branch", "--list", branch)
        if existing:
            self.repo.checkout(branch)
        else:
            self.repo.checkout_new_branch(branch)
        return self.repo.commit(files or {f"f-{message}.txt": message + "\n"}, message)


def import_modified_catalogue(world: "World", mutate) -> dict:
    """Commit a modified copy of the dev-rules index to the catalogue repo and import it; returns the import JSON."""
    path = world.env.catalogue_repo.path / "rules" / "index.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(data)
    data["rule_count"] = len(data["rules"])
    sha = world.env.catalogue_repo.commit({"rules/index.yaml": yaml.safe_dump(data, allow_unicode=True,
                                                                            sort_keys=False)}, "edit")
    r = world.client.post("/api/catalogue/import", headers=world.H, json={"sha": sha, "dirty": False})
    assert r.status_code == 200, r.text
    return r.json()
