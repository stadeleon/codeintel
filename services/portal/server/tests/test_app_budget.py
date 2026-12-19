"""The page budget at the app level: the home page and /api/status render within the budget even when the status
collector or the rules owner state does not answer; what did not answer shows as unknown/timeout."""
import asyncio
import time
import unittest

from starlette.testclient import TestClient

import app as appmod
from test_app import DOMAIN, PASSWORD, PORTAL, TOKEN, Clock, FakeStatus

BUDGET = 0.5


class HangingStatus(FakeStatus):
    async def status(self, project):
        self.calls.append(project)
        await asyncio.sleep(3600)


class HangingOwner:
    async def sessions(self):
        await asyncio.sleep(3600)


def make(status, owner=None):
    cfg = appmod.Config(token=TOKEN, password=PASSWORD, domain=DOMAIN, owner_token="owner-key-for-budget-tests",
                        page_budget=BUDGET)
    return TestClient(appmod.create_app(cfg, status=status, clock=Clock(), owner=owner), base_url=PORTAL)


class PageBudget(unittest.TestCase):
    def timed_get(self, c, path):
        t = time.monotonic()
        r = c.get(path, headers={"X-Codeintel-Token": TOKEN})
        return r, time.monotonic() - t

    def test_a_hung_collector_still_renders_the_home_page(self):
        c = make(HangingStatus())
        r, took = self.timed_get(c, "/")
        self.assertEqual(r.status_code, 200)
        self.assertLess(took, BUDGET + 1.0)
        for title in ("Graph", "Rules", "Worklog", "Docs", "Serena"):
            self.assertIn(title, r.text)
        self.assertIn("timeout", r.text)

    def test_a_hung_owner_state_is_unknown_and_the_cards_stay(self):
        c = make(FakeStatus(), HangingOwner())
        r, took = self.timed_get(c, "/")
        self.assertEqual(r.status_code, 200)
        self.assertLess(took, BUDGET + 1.0)
        self.assertIn("Rules owner: unknown", r.text)
        self.assertIn("abc123", r.text, "the cards of the collector are there")

    def test_status_api_within_the_budget(self):
        c = make(HangingStatus(), HangingOwner())
        r, took = self.timed_get(c, "/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertLess(took, BUDGET + 1.0)
        body = r.json()
        self.assertEqual(body["owner"], "unknown")
        self.assertTrue(all(card.get("timeout") for card in body["cards"].values()), body["cards"])

    def test_the_owner_state_and_the_cards_are_asked_at_the_same_time(self):
        class SlowStatus(FakeStatus):
            async def status(self, project):
                await asyncio.sleep(0.3)
                return await super().status(project)

        class SlowOwner:
            async def sessions(self):
                await asyncio.sleep(0.3)
                return 1
        cfg = appmod.Config(token=TOKEN, password=PASSWORD, domain=DOMAIN, owner_token="k" * 20, page_budget=3)
        c = TestClient(appmod.create_app(cfg, status=SlowStatus(), clock=Clock(), owner=SlowOwner()), base_url=PORTAL)
        r, took = self.timed_get(c, "/")
        self.assertIn("Rules owner: on (1 session)", r.text)
        self.assertLess(took, 0.55, "0.3 s each, together: not 0.6 s in a row")

    def test_the_default_page_budget_is_ten_seconds(self):
        self.assertEqual(appmod.Config(token=TOKEN, password=PASSWORD).page_budget, 10)


if __name__ == "__main__":
    unittest.main()
