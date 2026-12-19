"""serena-override: the compose file of the Serena mirror roots. With --external every mirror volume is declared
`external: true`, so a compose project other than the one that created it (the single `codeintel` project) reuses the
existing volume instead of re-checking or re-creating it; without the flag the output is unchanged."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, SERVER)

import projects  # noqa: E402
from _reg import registry  # noqa: E402


def doc(text: str) -> dict:
    return json.loads(text.split("\n", 1)[1])


class SerenaOverride(unittest.TestCase):
    def test_default_volumes_are_named_not_external(self):
        reg, _ = registry(two=True)
        vols = doc(projects.serena_override(reg))["volumes"]
        self.assertTrue(vols)
        for name, spec in vols.items():
            self.assertEqual(spec, {"name": name})

    def test_external_marks_every_mirror_volume(self):
        reg, _ = registry(two=True)
        plain, ext = doc(projects.serena_override(reg)), doc(projects.serena_override(reg, external=True))
        self.assertEqual(set(ext["volumes"]), set(plain["volumes"]))
        for name, spec in ext["volumes"].items():
            self.assertEqual(spec, {"name": name, "external": True})
        self.assertEqual(ext["services"], plain["services"])   # mounts and sync roots do not change

    def test_cli_flag(self):
        import yaml
        with tempfile.TemporaryDirectory() as t:
            reg = os.path.join(t, "r.yaml")
            from _reg import data
            with open(reg, "w") as f:
                yaml.safe_dump(data(two=True), f)
            run = lambda *a: subprocess.run([sys.executable, os.path.join(SERVER, "projects.py"), reg, *a],
                                            capture_output=True, text=True, timeout=60)
            ok = run("serena-override", "--external")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(all(v.get("external") is True for v in doc(ok.stdout)["volumes"].values()))
            bad = run("serena-override", "--bogus")
            self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
