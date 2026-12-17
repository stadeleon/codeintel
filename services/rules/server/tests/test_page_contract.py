"""What the page scripts rely on, checked on the REAL service (PLAN Tasks 13-19; lead decisions of 30.11.2026).

Two groups:
* the HTML contract of the shell: which script a page loads, the inactive tabs of phases 2-3 (O2), the key-less Login;
* the API shapes the page logic reads (tests/js/*.test.js run on fixtures of exactly these shapes).

No sleeps; time is not involved.
"""
import html as htmllib
import re
import unittest

from support import Env, TOKEN
from world import BASE_CASES, World, junit

ACTIVE_PAGES = {"/": "main", "/catalogue": "catalogue", "/catalogue/rules/TEST-004": "rule", "/p/sample": "overview",
                "/p/sample/findings": "findings", "/p/sample/settings": "settings", "/p/sample/discovery": "discovery"}
INACTIVE = {"/p/sample/trends": 3, "/p/sample/recommendations": 3}  # Discovery is active since phase 2A (D9)
HINTS = {2: "З'явиться у другій фазі", 3: "З'явиться у третій фазі"}


def html_escape(text):
    return htmllib.escape(text, quote=True)


class PagesCase(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        self.run_id = self.w.post_run(junit([("m", "probe A", "fail")] + BASE_CASES)).json()["run_id"]

    def page(self, path):
        r = self.w.client.get(path, headers=self.w.H)
        self.assertEqual(r.status_code, 200, f"{path}: {r.status_code}")
        return r


class PageScriptWiringTest(PagesCase):
    def test_every_active_page_loads_its_own_script(self):
        pages = dict(ACTIVE_PAGES)
        pages[f"/p/sample/runs/{self.run_id}"] = "run"
        for path, name in pages.items():
            with self.subTest(path=path):
                html = self.page(path).text
                self.assertIn(f'<script src="/static/pages/{name}.js"></script>', html)
                self.assertEqual(html.count("/static/pages/"), 1, "exactly one page script")

    def test_the_page_scripts_are_served_as_javascript_without_a_token(self):
        for name in set(ACTIVE_PAGES.values()) | {"run"}:
            with self.subTest(page=name):
                r = self.w.client.get(f"/static/pages/{name}.js")
                self.assertEqual(r.status_code, 200)
                self.assertIn("javascript", r.headers["content-type"])

    def test_pages_have_no_inline_script_or_style(self):
        for path in list(ACTIVE_PAGES) + list(INACTIVE):
            with self.subTest(path=path):
                html = self.page(path).text
                self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html), [])
                self.assertNotIn("<style", html)
                self.assertIsNone(re.search(r'\sstyle="', html))
                self.assertIn("default-src 'self'", self.w.client.get(path, headers=self.w.H).headers["content-security-policy"])

    def test_the_page_container_carries_the_ids_the_scripts_read(self):
        html = self.page(f"/p/sample/runs/{self.run_id}").text
        self.assertIn('data-page="run"', html)
        self.assertIn('data-project="sample"', html)
        self.assertIn(f'data-run="{self.run_id}"', html)
        self.assertIn('data-rule="TEST-004"', self.page("/catalogue/rules/TEST-004").text)

    def test_unknown_project_run_and_rule_are_404(self):
        for path in ("/p/nope", "/p/nope/findings", "/p/nope/runs/1", "/catalogue/rules/not-an-id"):
            with self.subTest(path=path):
                self.assertEqual(self.w.client.get(path, headers=self.w.H).status_code, 404)


class InactiveTabsTest(PagesCase):
    """O2: Trends, Recommendations and Discovery are inactive in phase 1 and say when they come."""

    def test_the_tabs_are_not_links_and_carry_the_hint(self):
        html = self.page("/p/sample").text
        for suffix, phase in INACTIVE.items():
            with self.subTest(tab=suffix):
                tab = re.search(r'<a class="tab"[^>]*aria-disabled="true"[^>]*title="' + re.escape(html_escape(HINTS[phase])) + r'"[^>]*>', html)
                self.assertIsNotNone(tab, f"an inactive tab with the hint for phase {phase}")
                self.assertNotIn("href=", tab.group(0))
                self.assertNotIn(f'href="{suffix}"', html)

    def test_the_active_tabs_are_links_and_the_current_one_is_marked(self):
        html = self.page("/p/sample/findings").text
        self.assertIn('href="/p/sample"', html)
        self.assertIn('href="/p/sample/settings"', html)
        self.assertRegex(html, r'<a class="tab" href="/p/sample/findings" aria-current="page">')

    def test_opening_an_inactive_screen_by_address_shows_the_hint_not_a_forever_spinner(self):
        for path, phase in INACTIVE.items():
            with self.subTest(path=path):
                main = re.search(r'<main class="page".*?</main>', self.page(path).text, re.S).group(0)
                self.assertIn(HINTS[phase], htmllib.unescape(main))
                self.assertNotIn("Завантаження", main)

    def test_run_page_highlights_the_overview_tab(self):
        html = self.page(f"/p/sample/runs/{self.run_id}").text
        self.assertRegex(html, r'<a class="tab" href="/p/sample" aria-current="page">')


class LoginTest(unittest.TestCase):
    """Login follows the canvas: an explanation of the link with the key, no token form (lead decision)."""

    def setUp(self):
        self.env = Env()
        self.c = self.env.start(raise_server_exceptions=False)
        self.addCleanup(self.env.close)

    def test_the_login_page_explains_the_link_and_has_no_form(self):
        r = self.c.get("/login", follow_redirects=False)
        self.assertEqual(r.status_code, 403)
        self.assertIn("Потрібен ключ доступу", r.text)
        self.assertIn("/login?token=", r.text)
        self.assertIsNone(re.search(r"<form|<input|<textarea|<select|<button", r.text, re.I))

    def test_the_login_page_never_contains_the_key_and_loads_no_script_of_its_own(self):
        r = self.c.get(f"/login?token=wrong-{TOKEN}")
        self.assertNotIn(TOKEN, r.text)
        self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", r.text), [])


class ApiShapesForPagesTest(PagesCase):
    """Additions the screens need beyond what the first API cut answered (red until the developer adds them)."""

    def test_the_catalogue_listing_carries_the_taxonomy_the_filters_and_the_form_need(self):
        t = self.page("/api/catalogue").json()["taxonomy"]
        self.assertEqual(t["levels"], ["baseline", "standard", "strict"])
        self.assertEqual([(p["id"], p["extends"]) for p in t["profiles"]],
                         [("none", None), ("monolith", None), ("modular-monolith", None),
                          ("microservices-ready", "modular-monolith")])
        self.assertEqual([a["id"] for a in t["approaches"]], ["ddd", "hexagonal", "layered", "event-driven"])
        self.assertEqual((t["approach_semantics"], t["facet_semantics"]), ("any-of", "all-of"))
        self.assertEqual(len(t["facets"]), 14)
        process = next(d for d in t["dimensions"] if d["id"] == "process")
        self.assertEqual(process["semantics"], "any-of")
        self.assertEqual(len(process["values"]), 4)

    def test_every_suite_of_the_summary_carries_its_own_counts(self):
        s = self.page("/api/projects/sample/summary").json()
        self.assertTrue(s["suites"])
        for suite in s["suites"]:
            self.assertEqual(set(suite["counts"]), {"critical", "warning", "note", "unmapped", "outside_profile"})
        unit = next(x for x in s["suites"] if x["suite"] == "unit")
        self.assertEqual(unit["counts"]["warning"] + unit["counts"]["critical"], 1)

    def test_the_runs_list_says_why_an_invalid_or_error_run_is_such(self):
        bad = self.w.post_run(junit([]), suite="quiet").json()
        err = self.w.post_run(with_report=False, tool_error=2, suite="semgrep", format="sarif", tool="semgrep").json()
        runs = {r["id"]: r for r in self.page("/api/projects/sample/runs").json()["runs"]}
        self.assertIn("no tests", runs[bad["run_id"]]["reason"])
        self.assertIn("code 2", runs[err["run_id"]]["reason"])
        self.assertIsNone(runs[self.run_id]["reason"])


class PagePayloadsAcceptedTest(PagesCase):
    """The exact bodies the settings page builds (settings-page.test.js `payloadOf` / `addExceptionRequest`)."""

    FULL = {"profile": "modular-monolith", "approaches": ["ddd", "hexagonal"], "facets": ["server", "ui"],
            "dims": {"process": ["agent-team", "spec-driven"]}, "level": "strict"}
    EMPTY = {"profile": "none", "approaches": [], "facets": [], "dims": {"process": []}, "level": "standard"}

    def test_preview_and_save_accept_the_page_payload_including_an_empty_selection(self):
        for body in (self.FULL, self.EMPTY):
            with self.subTest(level=body["level"]):
                self.assertEqual(self.w.client.post("/api/projects/sample/settings/preview", headers=self.w.HO, json=body).status_code, 200)
                r = self.w.client.put("/api/projects/sample/settings", headers=self.w.HO, json=body)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["level"], body["level"])
                self.assertEqual(r.json()["dims"].get("process", []), body["dims"]["process"])

    def test_enable_exception_needs_a_reason_and_names_the_field_when_it_is_missing(self):
        url = "/api/projects/sample/overrides"
        ok = self.w.client.post(url, headers=self.w.HO, json={"rule_id": "SEC-008", "action": "enable", "reason": "pinned", "paths": []})
        self.assertEqual(ok.status_code, 200, ok.text)
        no_reason = self.w.client.post(url, headers=self.w.HO, json={"rule_id": "SEC-008", "action": "enable", "reason": "", "paths": []})
        self.assertEqual(no_reason.status_code, 422)
        self.assertEqual(no_reason.json()["field"], "reason")

    def test_severity_exception_body_of_the_page(self):
        r = self.w.client.post("/api/projects/sample/overrides", headers=self.w.HO,
                               json={"rule_id": "TEST-018", "action": "severity", "severity": "note", "reason": "r", "paths": ["server/**"]})
        self.assertEqual(r.status_code, 200, r.text)

    def test_delete_results_request_of_the_page_clears_runs_and_keeps_settings(self):
        r = self.w.client.request("DELETE", "/api/projects/sample/results", headers=self.w.HO, json={"confirm": "sample"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.page("/api/projects/sample/runs").json()["runs"], [])
        self.assertTrue(self.page("/api/projects/sample/settings").json()["confirmed"])


if __name__ == "__main__":
    unittest.main()
