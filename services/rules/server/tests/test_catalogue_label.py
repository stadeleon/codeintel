"""The pinned catalogue is named by its SHA and import date, not by the internal version number (DESIGN 14.1).

Agents read ``project_show`` (MCP) and ``GET /api/projects/{p}/settings``; both used to carry only ``catalogue_version``
(an auto-increment id of the local ``catalogue.db``).  They now also carry ``catalogue: {version, sha, imported_at}``.
The old field stays.  Everything runs on a real app and a real imported catalogue (``world.World``).
"""
import re
import unittest

from support import mcp_call
from world import World, import_modified_catalogue

LABEL_KEYS = {"version", "sha", "imported_at"}


class CatalogueLabelCase(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def stored(self, version_id):
        versions = self.w.client.get("/api/catalogue", headers=self.w.H).json()["versions"]
        return next(v for v in versions if v["id"] == version_id)

    def expected(self, version_id):
        v = self.stored(version_id)
        return {"version": version_id, "sha": v["sha"], "imported_at": v["imported_at"]}

    def get(self, path):
        r = self.w.client.get(path, headers=self.w.H)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class SettingsRouteTest(CatalogueLabelCase):
    def test_settings_carry_the_catalogue_label(self):
        got = self.get("/api/projects/sample/settings")
        self.assertEqual(got["catalogue"], self.expected(self.w.version))

    def test_the_label_has_exactly_the_three_keys(self):
        self.assertEqual(set(self.get("/api/projects/sample/settings")["catalogue"]), LABEL_KEYS)

    def test_the_sha_is_the_catalogue_commit_not_a_number(self):
        sha = self.get("/api/projects/sample/settings")["catalogue"]["sha"]
        self.assertRegex(sha, re.compile(r"^[0-9a-f]{7,40}$"))
        self.assertEqual(sha, self.stored(self.w.version)["sha"])

    def test_imported_at_is_the_import_timestamp(self):
        self.assertEqual(self.get("/api/projects/sample/settings")["catalogue"]["imported_at"],
                         self.stored(self.w.version)["imported_at"])

    def test_the_old_number_field_stays(self):
        got = self.get("/api/projects/sample/settings")
        self.assertEqual(got["catalogue_version"], self.w.version)
        self.assertEqual(got["catalogue"]["version"], got["catalogue_version"])

    def test_the_label_follows_an_upgrade_and_only_for_that_project(self):
        second = import_modified_catalogue(self.w, lambda d: d["rules"][3].update(title="x"))["version_id"]
        self.assertNotEqual(self.stored(second)["sha"], self.stored(self.w.version)["sha"])
        r = self.w.client.post("/api/projects/sample/catalogue-upgrade", headers=self.w.HO, json={"version": second})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.get("/api/projects/sample/settings")["catalogue"], self.expected(second))
        self.assertEqual(self.get("/api/projects/demo/settings")["catalogue"], self.expected(self.w.version))

    def test_the_saved_settings_returned_by_put_carry_it_too(self):
        body = {k: v for k, v in self.get("/api/projects/sample/settings").items()
                if k in ("profile", "approaches", "facets", "dims", "level")}
        r = self.w.client.put("/api/projects/sample/settings", headers=self.w.HO, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["catalogue"], self.expected(self.w.version))


class OtherReadersTest(CatalogueLabelCase):
    def test_project_show_settings_carry_the_label(self):
        out = mcp_call(self.w.client, "project_show", {"project": "sample"})
        self.assertEqual(out["settings"]["catalogue"], self.expected(self.w.version))
        self.assertEqual(out["settings"]["catalogue_version"], self.w.version)

    def test_project_show_label_is_the_same_as_the_settings_route(self):
        out = mcp_call(self.w.client, "project_show", {"project": "demo"})
        self.assertEqual(out["settings"]["catalogue"], self.get("/api/projects/demo/settings")["catalogue"])

    def test_project_list_cards_carry_the_label(self):
        cards = {p["key"]: p for p in mcp_call(self.w.client, "project_list", {})["projects"]}
        for key in ("sample", "demo"):
            self.assertEqual(cards[key]["catalogue"], self.expected(self.w.version), key)
            self.assertEqual(cards[key]["catalogue_version"], self.w.version, key)

    def test_http_project_list_carries_the_label(self):
        cards = {p["key"]: p for p in self.get("/api/projects")["projects"]}
        self.assertEqual(cards["sample"]["catalogue"], self.expected(self.w.version))

    def test_summary_carries_the_label(self):
        self.assertEqual(self.get("/api/projects/sample/summary?branch=dev")["catalogue"], self.expected(self.w.version))


class UnpinnedTest(unittest.TestCase):
    def test_a_project_that_never_saved_settings_has_no_label_instead_of_a_wrong_one(self):
        w = World(settings=False)
        self.addCleanup(w.close)
        got = w.client.get("/api/projects/sample/settings", headers=w.H).json()
        self.assertIsNone(got["catalogue_version"])
        self.assertIsNone(got["catalogue"])


if __name__ == "__main__":
    unittest.main()
