"""``go test -json``: one JSON event per line; non-JSON lines (build chatter) are skipped."""
from __future__ import annotations

import json

from ports.parsers import ParseResult, RawFinding, invalid

_FINAL = ("pass", "fail", "skip")


class GoTestJsonParser:
    def parse(self, raw: bytes) -> ParseResult:
        events: list[dict[str, object]] = []
        for line in raw.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get("Action"), str):
                events.append(event)
        if not any(e["Action"] == "run" and e.get("Test") for e in events):
            return invalid("no test was run (no `run` events)")
        finished: set[tuple[str, str]] = set()
        skipped: set[tuple[str, str]] = set()
        failed: dict[tuple[str, str], None] = {}
        output: dict[tuple[str, str], list[str]] = {}
        package_failed: dict[str, bool] = {}
        for e in events:
            pkg, test, action = str(e.get("Package", "")), e.get("Test"), e["Action"]
            if test:
                key = (pkg, str(test))
                if action == "output":
                    output.setdefault(key, []).append(str(e.get("Output", "")))
                elif action in _FINAL:
                    finished.add(key)
                    if action == "skip":
                        skipped.add(key)
                    if action == "fail":
                        failed[key] = None
            elif action == "fail":
                package_failed[pkg] = True
        findings: list[RawFinding] = []
        for (pkg, test) in failed:
            if any(p == pkg and t.startswith(test + "/") for (p, t) in failed):
                continue  # the parent of a failed subtest only repeats it
            text = "".join(output.get((pkg, test), [])).strip()
            findings.append(RawFinding(raw_rule=test, test_id=test, path=pkg, tool_level="error",
                                       message=text[-2000:]))
        failing_packages = {pkg for (pkg, _t) in failed}
        for pkg in package_failed:
            if pkg not in failing_packages:  # the package failed without a failing test: build error, panic, timeout
                findings.append(RawFinding(raw_rule="(package)", test_id="(package)", path=pkg, tool_level="error",
                                           message="package failed without a failing test (build error or panic)"))
        ran = finished - skipped
        if not ran:
            return invalid(f"all {len(finished)} tests of the report were skipped: nothing was checked")
        return ParseResult(status="ok", tests_total=len(ran), tests_skipped=len(skipped), findings=findings, tool="go test",
                           seen_names=sorted({t for (_p, t) in finished}), ran_names=sorted({t for (_p, t) in ran}))
