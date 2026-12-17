"""Three-way merge of the owner's settings with a new discovery (PLAN Task D7, DESIGN 13.8).

``merge(base, proposal, current)`` lays only the changes ``base -> proposal`` over what the owner holds now; ``difference``
is what the plan shows on the «discovery sees changes» banner.  A proposal is ``{profile, approaches, dims, facets, level}``.
Pure functions: no I/O, no clock.
"""
import copy
import unittest

from domain.discovery.merge import difference, merge


def doc(profile="modular-monolith", approaches=("ddd",), process=("spec-driven",), facets=("ui",), level="strict"):
    return {"profile": profile, "approaches": sorted(approaches), "dims": {"process": sorted(process)},
            "facets": sorted(facets), "level": level}


class MergeTest(unittest.TestCase):
    def test_owner_lowered_the_level_and_discovery_added_a_facet_the_facet_is_added_and_the_level_stays(self):
        base = doc(facets=("ui",))
        found = doc(facets=("ui", "i18n"))
        mine = doc(facets=("ui",), level="standard")
        out = merge(base, found, mine)
        self.assertEqual(out["facets"], ["i18n", "ui"])
        self.assertEqual(out["level"], "standard")

    def test_discovery_removed_an_approach_the_owner_did_not_touch_it_is_removed(self):
        base = doc(approaches=("ddd", "hexagonal"))
        found = doc(approaches=("ddd",))
        self.assertEqual(merge(base, found, copy.deepcopy(base))["approaches"], ["ddd"])

    def test_an_approach_the_owner_added_survives_a_discovery_that_does_not_know_it(self):
        base = doc(approaches=("ddd",))
        found = doc(approaches=("ddd",))
        mine = doc(approaches=("ddd", "layered"))
        self.assertEqual(merge(base, found, mine)["approaches"], ["ddd", "layered"])

    def test_a_facet_the_owner_removed_stays_removed_when_discovery_still_finds_it(self):
        base = doc(facets=("ui", "i18n"))
        found = doc(facets=("ui", "i18n"))
        mine = doc(facets=("ui",))
        self.assertEqual(merge(base, found, mine)["facets"], ["ui"])

    def test_a_profile_changed_in_discovery_replaces_the_owners_profile(self):
        base = doc(profile="modular-monolith")
        found = doc(profile="microservices-ready")
        mine = doc(profile="monolith")
        self.assertEqual(merge(base, found, mine)["profile"], "microservices-ready")

    def test_an_unchanged_profile_keeps_the_owners_value(self):
        base = doc(profile="modular-monolith")
        mine = doc(profile="monolith")
        self.assertEqual(merge(base, copy.deepcopy(base), mine)["profile"], "monolith")

    def test_a_level_changed_in_discovery_replaces_the_owners_level(self):
        base = doc(level="standard")
        self.assertEqual(merge(base, doc(level="strict"), doc(level="baseline"))["level"], "strict")

    def test_process_values_merge_like_the_other_sets(self):
        base = doc(process=("spec-driven",))
        found = doc(process=("spec-driven", "agent-team"))
        mine = doc(process=("spec-driven", "human-team"))
        self.assertEqual(merge(base, found, mine)["dims"]["process"], ["agent-team", "human-team", "spec-driven"])

    def test_a_dimension_only_the_owner_has_is_kept(self):
        mine = doc()
        mine["dims"]["team"] = ["a"]
        self.assertEqual(merge(doc(), doc(), mine)["dims"]["team"], ["a"])

    def test_a_missing_base_counts_as_empty_so_every_proposed_value_is_a_change(self):
        found = doc(profile="modular-monolith", approaches=("ddd",), facets=("ui",), level="strict")
        mine = doc(profile="none", approaches=(), process=(), facets=(), level="baseline")
        out = merge(None, found, mine)
        self.assertEqual((out["profile"], out["approaches"], out["facets"], out["level"]),
                         ("modular-monolith", ["ddd"], ["ui"], "strict"))

    def test_merge_does_not_mutate_its_inputs(self):
        base, found, mine = doc(facets=("ui",)), doc(facets=("ui", "i18n")), doc(level="standard")
        before = copy.deepcopy((base, found, mine))
        merge(base, found, mine)
        self.assertEqual((base, found, mine), before)

    def test_merging_the_same_proposal_twice_is_stable(self):
        base, found, mine = doc(facets=("ui",)), doc(facets=("ui", "i18n")), doc(level="standard")
        once = merge(base, found, mine)
        self.assertEqual(merge(found, found, once), once)


class DifferenceTest(unittest.TestCase):
    def test_identical_proposals_have_no_difference(self):
        self.assertIsNone(difference(doc(), doc()))

    def test_scalars_show_from_and_to(self):
        d = difference(doc(level="standard"), doc(level="strict"))
        self.assertEqual(d, {"level": {"from": "standard", "to": "strict"}})

    def test_sets_show_added_and_removed_sorted(self):
        d = difference(doc(facets=("ui", "i18n")), doc(facets=("ui", "worklog", "containers")))
        self.assertEqual(d["facets"], {"added": ["containers", "worklog"], "removed": ["i18n"]})

    def test_process_differences_are_under_dims(self):
        d = difference(doc(process=("spec-driven",)), doc(process=("spec-driven", "agent-team")))
        self.assertEqual(d["dims"], {"process": {"added": ["agent-team"], "removed": []}})

    def test_a_missing_base_shows_the_whole_proposal_as_added(self):
        d = difference(None, doc(approaches=("ddd",)))
        self.assertEqual(d["approaches"]["added"], ["ddd"])
        self.assertEqual(d["profile"], {"from": None, "to": "modular-monolith"})


if __name__ == "__main__":
    unittest.main()
