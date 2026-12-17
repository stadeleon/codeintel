"""What the overlay's guards hold, counted from their FILES (not from runs): import-linter contracts, depguard lists, the packages
dependency-cruiser is run on, the rules of Semgrep with their severities. A number that cannot be derived is ``None`` with the
reason: the page shows a dash with that reason, never a guess."""
from __future__ import annotations

import configparser
import glob
import os
from typing import Any

import yaml


class GuardFilesInventory:
    def __init__(self, guards_dir: str, semgrep_dir: str):
        self._guards, self._semgrep = guards_dir, semgrep_dir

    def inventory(self) -> dict[str, dict[str, Any]]:
        """tool -> {n, unit, file, detail, reason}; ``n`` is None when the files are not readable."""
        return {"import-linter": self._import_linter(), "golangci-lint": self._depguard(),
                "dependency-cruiser": self._depcruise(), "semgrep": self._semgrep_rules()}

    @staticmethod
    def _entry(n: int | None, unit: str, file: str, detail: str | None = None, reason: str | None = None) -> dict[str, Any]:
        return {"n": n, "unit": unit, "file": file, "detail": detail, "reason": reason}

    def _import_linter(self) -> dict[str, Any]:
        file = "guards/py/importlinter.ini"
        parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#", ";"))
        try:
            parser.read(os.path.join(self._guards, "py", "importlinter.ini"), encoding="utf-8")
        except (OSError, configparser.Error):
            return self._entry(None, "контракти", file, reason="файл не прочитано")
        n = sum(1 for s in parser.sections() if s.startswith("importlinter:contract:"))
        return self._entry(n or None, "контракти", file, reason=None if n else "у файлі немає контрактів")

    def _depguard(self) -> dict[str, Any]:
        file = "guards/go/golangci.yml"
        try:
            with open(os.path.join(self._guards, "go", "golangci.yml"), encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            rules = doc["linters"]["settings"]["depguard"]["rules"]
            return self._entry(len(rules), "списки deny", file, detail=", ".join(sorted(rules)))
        except (OSError, KeyError, TypeError, yaml.YAMLError):
            return self._entry(None, "списки deny", file, reason="у файлі немає linters.settings.depguard.rules")

    def _depcruise(self) -> dict[str, Any]:
        files = sorted(glob.glob(os.path.join(self._guards, "ts", "known-violations-*.json")))
        names = [os.path.basename(f)[len("known-violations-"):-len(".json")] for f in files]
        if not names:
            return self._entry(None, "пакети", "guards/ts/", reason="пакети беруться з цілі codeintel-arch-ts; файлів базових ліній немає")
        return self._entry(len(names), "пакети", "guards/ts/known-violations-*.json", detail=", ".join(names))

    def _semgrep_rules(self) -> dict[str, Any]:
        files = sorted(glob.glob(os.path.join(self._semgrep, "*.yml")))
        if not files:
            return self._entry(None, "правила", "semgrep/", reason="каталог правил Semgrep недоступний сервісу")
        sev: dict[str, int] = {}
        total = 0
        for path in files:
            try:
                with open(path, encoding="utf-8") as fh:
                    rules = (yaml.safe_load(fh) or {}).get("rules", [])
            except (OSError, yaml.YAMLError, AttributeError):
                return self._entry(None, "правила", "semgrep/", reason=f"{os.path.basename(path)} не прочитано")
            for r in rules:
                total += 1
                sev[str(r.get("severity", "?"))] = sev.get(str(r.get("severity", "?")), 0) + 1
        return self._entry(total, "правила", "semgrep/*.yml", detail=", ".join(f"{n} {k}" for k, n in sorted(sev.items(), reverse=True)))
