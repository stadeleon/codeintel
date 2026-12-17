#!/usr/bin/env python3
"""Read a project's test cleanup registry (graph.cleanup_registry, e.g. `api/tests/cleanup_registry.json`).

The registry is maintained in the repo together with the tests; this module only reads it.
Format version 1 (2026-11-13):

    {
      "version": 1,
      "default_mode": "delete_touched",
      "modes":  {"<mode>": "<description>"},        # delete_touched | truncate_table | truncate_all | transaction
      "tables": {"<table>": {"mode": "truncate_table", "reason": "delete_trigger", "triggers": [...]}},
                                                     # only tables NOT in the default mode
      "own_connection_sites": [                      # app code that opens its OWN DB connection
        {"module": "app.services.click_scheduler",
         "symbol": "app.services.click_scheduler.ClickScheduler._process",   # full qualname
         "opens":  "app.database.SessionLocal"}],
      "tests": [                                     # tests NOT in the default mode
        {"nodeid": "tests/test_x.py[::Class[::test]]", "mode": "truncate_all",
         "reason": {"module": "...", "symbol": "..."}, "tables": ["..."]}]
    }

No line numbers on purpose: symbols are resolved against the graph by qualname.
The graph importer turns this into
    CleanupMode(name, description)  CleanupTable(name, mode, reason, triggers)
    ConnSite(qualname, module, opens) -[SITE_IS]-> Symbol
    TEST_CLEANUP(File -> CleanupMode)                         one per `tests` entry
    TEST_DEPENDS_ON_CONNECTION(File -> Symbol, depth, ...)    a test reaching a site symbol,
                                                              directly or through non-test code
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

SERVICE = "api"


@dataclass
class Site:
    module: str
    symbol: str
    opens: str


@dataclass
class Entry:
    test: str          # nodeid as written
    test_file: str     # repo path: api/tests/...
    mode: str
    reason_module: str = ""
    reason_symbol: str = ""
    tables: list = field(default_factory=list)


@dataclass
class Registry:
    version: int
    default_mode: str
    modes: dict
    tables: dict
    sites: list
    tests: list


def repo_test_path(nodeid: str) -> str:
    f = nodeid.split("::", 1)[0].strip()
    for pre in ("./", "/repo/"):
        if f.startswith(pre):
            f = f[len(pre):]
    if f.startswith("/app/"):
        f = f[len("/app/"):]
    if f.split("/", 1)[0] not in ("api", "e2e"):
        f = f"{SERVICE}/{f}"
    return f


def _reason(r) -> tuple[str, str]:
    if isinstance(r, dict):
        return str(r.get("module") or ""), str(r.get("symbol") or "")
    return "", str(r or "")


def load(path: str) -> Registry:
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top level must be an object")
    version = int(raw.get("version", 0))
    if version != 1:
        raise ValueError(f"{path}: registry version {version} is not supported (expected 1)")
    # One function may open several connections (health_rules.evaluate: InternalSessionLocal and
    # internal_engine): the registry then lists it once per `opens`. A site is one symbol, so the
    # entries are merged and `opens` keeps every value, in registry order.
    sites: dict[str, Site] = {}
    for s in raw.get("own_connection_sites") or []:
        if not isinstance(s, dict) or not s.get("symbol"):
            continue
        sym, opens = str(s["symbol"]), str(s.get("opens") or "")
        if sym in sites:
            known = sites[sym].opens.split(", ") if sites[sym].opens else []
            if opens and opens not in known:
                sites[sym].opens = ", ".join(known + [opens])
        else:
            sites[sym] = Site(str(s.get("module") or ""), sym, opens)
    tests = []
    for t in raw.get("tests") or []:
        if not isinstance(t, dict) or not t.get("nodeid"):
            continue
        rm, rs = _reason(t.get("reason"))
        tests.append(Entry(str(t["nodeid"]), repo_test_path(str(t["nodeid"])),
                           str(t.get("mode") or raw.get("default_mode") or "unknown"),
                           rm, rs, [str(x) for x in t.get("tables") or []]))
    tables = {str(k): v for k, v in (raw.get("tables") or {}).items() if isinstance(v, dict)}
    return Registry(version, str(raw.get("default_mode") or ""), dict(raw.get("modes") or {}), tables,
                    list(sites.values()), tests)


def module_files(module: str) -> list[str]:
    base = f"{SERVICE}/" + module.replace(".", "/")
    return [base + ".py", base + "/__init__.py"]


def symbol_candidates(qualname: str, module: str = "") -> list[tuple[str, list[str]]]:
    """-> [(file, name parts inside the module)], most specific first.

    With `module` given the split is known; otherwise every module/attribute split is tried."""
    if module and qualname.startswith(module + "."):
        rest = qualname[len(module) + 1:].split(".")
        return [(f, rest) for f in module_files(module)]
    parts = qualname.split(".")
    out = []
    for i in range(len(parts) - 1, 0, -1):
        for f in module_files(".".join(parts[:i])):
            out.append((f, parts[i:]))
    return out


if __name__ == "__main__":
    import sys
    r = load(sys.argv[1])
    print(f"version={r.version} default={r.default_mode} modes={list(r.modes)} tables={len(r.tables)} "
          f"sites={len(r.sites)} tests={len(r.tests)}")
