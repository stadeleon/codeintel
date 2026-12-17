"""Effective rules and severity by level (PLAN Task 6, DESIGN 3.3, 12 A1/A4).

Interfaces (pure domain, no I/O, no time):
    domain.applicability.Selection(profile, approaches: frozenset, facets: frozenset, dims: dict[str, frozenset],
                                   level)                                                   (keyword arguments)
    domain.applicability.Override(rule_id, action: "disable"|"enable"|"severity", severity, paths, reason)
    domain.applicability.applicable(catalogue, selection, overrides) -> list[RuleView]  (has ``.id``; catalogue order)
    domain.applicability.UNCONFIRMED   Selection(profile="none", approaches=∅, facets=∅, dims={}, level="standard")
    domain.applicability.preview(catalogue, old_sel, new_sel, overrides, last_state) -> dict
        ``last_state``: set of rule ids that currently FAIL on the branch (one entry per rule, not per finding).
        count = len(applicable(new)); added / removed = ids gained / lost against ``old_sel``;
        critical = failing rules inside the new set that are critical at the new level;
        critical_by_level = {baseline, standard, strict -> failing rules inside the new set critical at THAT level}
        (so the screen can say "of them N because of a raised level": critical_by_level[new] - critical_by_level[old]).
    domain.severity.severity_for(rule, level, overrides, path=None) -> (severity, source "override"|"catalogue")

All numbers below are counted from the real index (dev-rules 1bf2b6f) with an independent script, not by the code
under test.
"""
import unittest

import yaml

from domain.applicability import UNCONFIRMED, Override, Selection, applicable, preview
from domain.catalogue import parse_catalogue
from domain.severity import severity_for
from support import CATALOGUE_FIXTURE

LEVELS = ("baseline", "standard", "strict")
ALL_APPROACHES = frozenset({"ddd", "hexagonal", "layered", "event-driven"})
ALL_PROCESS = frozenset({"spec-driven", "agent-team", "human-team", "solo-agent"})
ALL_FACETS = frozenset({"ui", "i18n", "server", "http-api", "multi-tenant", "sensitive-data", "ml-models",
                        "containers", "admin-surface", "polyglot", "persistent-data", "code-intel", "worklog",
                        "web-bundle"})


def _load():
    data = yaml.safe_load((CATALOGUE_FIXTURE / "rules" / "index.yaml").read_text(encoding="utf-8"))
    cat, _ = parse_catalogue(data, lambda ref: (CATALOGUE_FIXTURE / ref.split("#")[0]).is_file())
    return data, cat


DATA, CAT = _load()


def catalogue_with(rule_id, **changes):
    """The real catalogue with one rule's raw fields replaced (re-parsed through the real validator)."""
    import copy

    d = copy.deepcopy(DATA)
    for r in d["rules"]:
        if r["id"] == rule_id:
            for k, v in changes.items():
                if k == "ext":
                    r["ext"].update(v)
                else:
                    r[k] = v
    cat, _ = parse_catalogue(d, lambda ref: True)
    return cat


def rule(cat, rule_id):
    rules = cat.rules.values() if isinstance(cat.rules, dict) else cat.rules
    return next(r for r in rules if r.id == rule_id)


def sel(profile="none", approaches=(), facets=(), process=(), level="standard"):
    return Selection(profile=profile, approaches=frozenset(approaches), facets=frozenset(facets),
                     dims={"process": frozenset(process)} if process else {}, level=level)


def ov(rule_id, action, severity=None, paths=(), reason="because"):
    return Override(rule_id=rule_id, action=action, severity=severity, paths=tuple(paths), reason=reason)


def ids(selection, overrides=(), cat=CAT):
    return [v.id for v in applicable(cat, selection, list(overrides))]


class ApplicabilityTest(unittest.TestCase):
    # ---- profile -------------------------------------------------------------
    def test_none_profile_gives_only_rules_with_no_profile_restriction(self):
        got = ids(sel("none", level="strict"))
        self.assertEqual(len(got), 58)
        for rid in got:
            self.assertEqual(list(rule(CAT, rid).profiles), [], rid)

    def test_monolith_adds_nothing_over_none(self):
        self.assertEqual(ids(sel("monolith", level="strict")), ids(sel("none", level="strict")))

    def test_modular_monolith_adds_exactly_its_rules(self):
        added = set(ids(sel("modular-monolith", level="strict"))) - set(ids(sel("none", level="strict")))
        self.assertEqual(added, {"ARCH-008", "ARCH-009", "ARCH-010", "ARCH-011", "ARCH-012", "ARCH-013", "ARCH-015",
                                 "ARCH-023", "ARCH-025"})

    def test_microservices_ready_extends_modular_monolith(self):
        mm = set(ids(sel("modular-monolith", level="strict")))
        msr = set(ids(sel("microservices-ready", level="strict")))
        self.assertTrue(mm < msr)
        self.assertEqual(msr - mm, {"ARCH-024"})

    def test_extends_is_one_way(self):
        # a rule written for microservices-ready never reaches modular-monolith
        self.assertNotIn("ARCH-024", ids(sel("modular-monolith", level="strict")))

    # ---- approaches: any-of --------------------------------------------------
    def test_approaches_are_any_of(self):
        # no approach selected: rules that name approaches do not apply (the last assertion)
        self.assertEqual(len(ids(sel("modular-monolith", ["ddd"], ALL_FACETS, ALL_PROCESS, "strict"))), 141)
        self.assertEqual(len(ids(sel("modular-monolith", ["hexagonal"], ALL_FACETS, ALL_PROCESS, "strict"))), 146)
        self.assertEqual(len(ids(sel("modular-monolith", ["layered"], ALL_FACETS, ALL_PROCESS, "strict"))), 141)
        self.assertEqual(len(ids(sel("modular-monolith", ["event-driven"], ALL_FACETS, ALL_PROCESS, "strict"))), 133)
        self.assertEqual(len(ids(sel("modular-monolith", [], ALL_FACETS, ALL_PROCESS, "strict"))), 133)

    def test_two_approaches_give_the_union_not_the_intersection(self):
        d = set(ids(sel("modular-monolith", ["ddd"], ALL_FACETS, ALL_PROCESS, "strict")))
        h = set(ids(sel("modular-monolith", ["hexagonal"], ALL_FACETS, ALL_PROCESS, "strict")))
        both = set(ids(sel("modular-monolith", ["ddd", "hexagonal"], ALL_FACETS, ALL_PROCESS, "strict")))
        self.assertEqual(both, d | h)
        self.assertEqual(len(both), 147)
        self.assertIn("ARCH-026", both - h)  # ddd-only rule
        self.assertIn("ARCH-005", both - d)  # hexagonal-only rule

    # ---- facets: all-of ------------------------------------------------------
    def test_facets_are_all_of(self):
        none = set(ids(sel("none", level="strict")))
        self.assertEqual(set(ids(sel(facets=["ui"], level="strict"))) - none,
                         {"ARCH-027", "TEST-007", "UI-001", "UI-002", "UI-003", "UI-004", "UI-005"})
        # LANG-002 needs BOTH ui and i18n
        self.assertNotIn("LANG-002", ids(sel(facets=["ui"], level="strict")))
        self.assertNotIn("LANG-002", ids(sel(facets=["i18n"], level="strict")))
        self.assertIn("LANG-002", ids(sel(facets=["ui", "i18n"], level="strict")))
        self.assertEqual(len(ids(sel(facets=["ui", "i18n"], level="strict"))), 67)

    def test_rule_with_two_facets_does_not_apply_for_one_of_them(self):
        self.assertNotIn("LANG-004", ids(sel(facets=["ui"], level="strict")))
        self.assertNotIn("LANG-004", ids(sel(facets=["http-api"], level="strict")))
        self.assertIn("LANG-004", ids(sel(facets=["ui", "http-api"], level="strict")))

    def test_unrelated_facets_add_nothing(self):
        self.assertEqual(ids(sel(facets=["worklog-typo-not-a-facet"], level="strict")),
                         ids(sel(level="strict")))

    # ---- dimension process: any-of ------------------------------------------
    def test_process_is_any_of(self):
        self.assertEqual(len(ids(sel(process=["spec-driven"], level="strict"))), 67)
        self.assertEqual(len(ids(sel(process=["agent-team"], level="strict"))), 83)
        self.assertEqual(len(ids(sel(process=["human-team"], level="strict"))), 70)
        self.assertEqual(len(ids(sel(process=["solo-agent"], level="strict"))), 64)
        self.assertEqual(len(ids(sel(process=["human-team", "solo-agent"], level="strict"))), 76)

    def test_process_rules_need_at_least_one_selected_value(self):
        none = set(ids(sel(level="strict")))
        self.assertEqual(set(ids(sel(process=["spec-driven"], level="strict"))) - none,
                         {"DOC-003", "DOC-005", "DOC-006", "PROC-001", "PROC-003", "PROC-004", "PROC-005",
                          "PROC-006", "PROC-022"})
        # ROLE-001 names agent-team and human-team
        self.assertIn("ROLE-001", ids(sel(process=["human-team"], level="strict")))
        self.assertNotIn("ROLE-001", ids(sel(process=["solo-agent"], level="strict")))
        self.assertNotIn("ROLE-001", ids(sel(process=["spec-driven"], level="strict")))

    # ---- levels are cumulative ----------------------------------------------
    def test_levels_are_cumulative(self):
        b = set(ids(sel(level="baseline")))
        s = set(ids(sel(level="standard")))
        t = set(ids(sel(level="strict")))
        self.assertTrue(b < s < t)
        self.assertEqual((len(b), len(s), len(t)), (36, 55, 58))

    def test_full_selection_on_strict_gives_148_without_the_optional_rule(self):
        full = sel("microservices-ready", ALL_APPROACHES, ALL_FACETS, ALL_PROCESS, "strict")
        got = ids(full)
        self.assertEqual(len(got), 148)
        self.assertNotIn("SEC-008", got)
        self.assertEqual(len(ids(full, [ov("SEC-008", "enable")])), 149)

    def test_profile_and_level_matrix_with_everything_else_selected(self):
        def n(profile):
            return len(ids(sel(profile, ALL_APPROACHES, ALL_FACETS, ALL_PROCESS, "standard")))

        self.assertEqual((n("monolith"), n("modular-monolith"), n("microservices-ready")), (117, 125, 126))

    def test_result_follows_catalogue_order_and_has_no_duplicates(self):
        got = ids(sel("microservices-ready", ALL_APPROACHES, ALL_FACETS, ALL_PROCESS, "strict"))
        order = [r.id for r in (CAT.rules.values() if isinstance(CAT.rules, dict) else CAT.rules)]
        self.assertEqual(got, [i for i in order if i in set(got)])
        self.assertEqual(len(got), len(set(got)))

    # ---- optional rules: opt-in ---------------------------------------------
    def test_optional_rule_does_not_apply_without_enable(self):
        s = sel(facets=["ml-models"], level="standard")
        self.assertNotIn("SEC-008", ids(s))
        self.assertEqual(len(ids(s)), 57)

    def test_optional_rule_applies_with_an_enable_override(self):
        s = sel(facets=["ml-models"], level="standard")
        got = ids(s, [ov("SEC-008", "enable", reason="we ship models")])
        self.assertIn("SEC-008", got)
        self.assertEqual(len(got), 58)

    def test_enable_override_of_another_rule_does_not_enable_the_optional_one(self):
        s = sel(facets=["ml-models"], level="standard")
        self.assertNotIn("SEC-008", ids(s, [ov("DOC-001", "enable")]))

    # ---- overrides: disable --------------------------------------------------
    def test_disable_removes_the_rule(self):
        base = ids(sel(level="standard"))
        got = ids(sel(level="standard"), [ov("DOC-001", "disable")])
        self.assertEqual(set(base) - set(got), {"DOC-001"})
        self.assertEqual(len(got), 54)

    def test_disable_of_a_rule_that_does_not_apply_changes_nothing(self):
        base = ids(sel(level="standard"))
        self.assertEqual(ids(sel(level="standard"), [ov("ARCH-024", "disable")]), base)

    def test_enable_of_an_already_applicable_rule_changes_nothing(self):
        base = ids(sel(level="standard"))
        self.assertEqual(ids(sel(level="standard"), [ov("DOC-001", "enable")]), base)

    def test_severity_override_does_not_change_the_set(self):
        base = ids(sel(level="standard"))
        self.assertEqual(ids(sel(level="standard"), [ov("DOC-001", "severity", severity="critical")]), base)

    # ---- UNCONFIRMED (A4) ----------------------------------------------------
    def test_unconfirmed_selection(self):
        self.assertEqual(UNCONFIRMED.profile, "none")
        self.assertEqual(set(UNCONFIRMED.approaches), set())
        self.assertEqual(set(UNCONFIRMED.facets), set())
        self.assertEqual({k: set(v) for k, v in UNCONFIRMED.dims.items() if v}, {})
        self.assertEqual(UNCONFIRMED.level, "standard")

    def test_unconfirmed_applies_55_rules_all_without_restrictions(self):
        got = ids(UNCONFIRMED)
        self.assertEqual(len(got), 55)
        for rid in got:
            r = rule(CAT, rid)
            self.assertEqual((list(r.profiles), list(r.approaches), list(r.facets)), ([], [], []), rid)
            self.assertEqual(list(r.dims.get("process", ())), [], rid)
            self.assertNotEqual(r.level, "strict", rid)


class SeverityTest(unittest.TestCase):
    def test_per_level_severity(self):
        cat = catalogue_with("TEST-012", severity={"standard": "warning", "strict": "critical"})
        r = rule(cat, "TEST-012")
        self.assertEqual(severity_for(r, "standard", []), ("warning", "catalogue"))
        self.assertEqual(severity_for(r, "strict", []), ("critical", "catalogue"))

    def test_the_same_rule_flips_from_warning_to_critical_with_the_level(self):
        r = rule(CAT, "PROC-001")  # {baseline: warning, standard: warning, strict: critical}
        self.assertEqual([severity_for(r, lv, [])[0] for lv in LEVELS], ["warning", "warning", "critical"])

    def test_a_level_above_the_highest_key_takes_the_nearest_lower_key(self):
        cat = catalogue_with("DOC-001", severity={"baseline": "note", "standard": "warning"})
        r = rule(cat, "DOC-001")
        self.assertEqual(severity_for(r, "strict", [])[0], "warning")
        self.assertEqual(severity_for(r, "baseline", [])[0], "note")

    def test_a_level_between_keys_takes_the_nearest_lower_key(self):
        cat = catalogue_with("DOC-001", severity={"baseline": "note", "strict": "critical"})
        r = rule(cat, "DOC-001")
        self.assertEqual(severity_for(r, "standard", [])[0], "note")

    def test_scalar_old_form_is_the_same_on_every_level(self):
        cat = catalogue_with("DOC-001", severity="critical")
        r = rule(cat, "DOC-001")
        self.assertEqual({severity_for(r, lv, [])[0] for lv in LEVELS}, {"critical"})

    def test_rule_with_only_a_strict_key_does_not_apply_on_standard(self):
        cat = catalogue_with("DOC-001", level="strict", severity={"strict": "critical"})
        self.assertNotIn("DOC-001", ids(sel(level="standard"), cat=cat))
        self.assertIn("DOC-001", ids(sel(level="strict"), cat=cat))

    def test_every_real_rule_reports_its_catalogue_severity_on_levels_from_its_own(self):
        rules = CAT.rules.values() if isinstance(CAT.rules, dict) else CAT.rules
        for r in rules:
            for lv in LEVELS[LEVELS.index(r.level):]:
                self.assertEqual(severity_for(r, lv, []), (r.severity[lv], "catalogue"), f"{r.id}@{lv}")

    def test_override_severity_wins_over_the_catalogue(self):
        r = rule(CAT, "DOC-001")
        self.assertEqual(severity_for(r, "standard", [ov("DOC-001", "severity", severity="critical")]),
                         ("critical", "override"))

    def test_override_of_another_rule_is_ignored(self):
        r = rule(CAT, "DOC-001")
        self.assertEqual(severity_for(r, "standard", [ov("DOC-002", "severity", severity="critical")]),
                         ("warning", "catalogue"))

    def test_disable_and_enable_overrides_do_not_touch_severity(self):
        r = rule(CAT, "DOC-001")
        for action in ("disable", "enable"):
            self.assertEqual(severity_for(r, "standard", [ov("DOC-001", action)]), ("warning", "catalogue"))

    def test_override_with_paths_applies_only_to_matching_paths(self):
        r = rule(CAT, "DOC-001")
        o = [ov("DOC-001", "severity", severity="critical", paths=["web/**"])]
        self.assertEqual(severity_for(r, "standard", o, path="web/src/a.ts"), ("critical", "override"))
        self.assertEqual(severity_for(r, "standard", o, path="server/x.py"), ("warning", "catalogue"))
        self.assertEqual(severity_for(r, "standard", o), ("warning", "catalogue"))

    def test_override_without_paths_applies_everywhere_including_unknown_path(self):
        r = rule(CAT, "DOC-001")
        o = [ov("DOC-001", "severity", severity="note")]
        self.assertEqual(severity_for(r, "standard", o, path="any/file.py"), ("note", "override"))
        self.assertEqual(severity_for(r, "standard", o), ("note", "override"))


class PreviewTest(unittest.TestCase):
    def test_nothing_changes_when_the_selection_is_the_same(self):
        out = preview(CAT, UNCONFIRMED, UNCONFIRMED, [], set())
        self.assertEqual(out["count"], 55)
        self.assertEqual(set(out["added"]), set())
        self.assertEqual(set(out["removed"]), set())
        self.assertEqual(out["critical"], 0)

    def test_added_and_removed_are_computed_against_the_old_selection(self):
        out = preview(CAT, sel(level="strict"), sel("modular-monolith", level="strict"), [], set())
        self.assertEqual(out["count"], 67)
        self.assertEqual(set(out["added"]), {"ARCH-008", "ARCH-009", "ARCH-010", "ARCH-011", "ARCH-012", "ARCH-013",
                                             "ARCH-015", "ARCH-023", "ARCH-025"})
        self.assertEqual(set(out["removed"]), set())
        back = preview(CAT, sel("modular-monolith", level="strict"), sel(level="strict"), [], set())
        self.assertEqual(set(back["removed"]), set(out["added"]))
        self.assertEqual(set(back["added"]), set())

    def test_critical_counts_only_failing_rules_in_the_new_set(self):
        failing = {"PROC-001", "TEST-012", "ARCH-024", "DOC-001"}  # ARCH-024 is not in the set below
        new = sel(process=["spec-driven"], level="strict")
        out = preview(CAT, sel(process=["spec-driven"], level="standard"), new, [], failing)
        # strict: PROC-001 critical, TEST-012 critical, DOC-001 warning, ARCH-024 outside
        self.assertEqual(out["critical"], 2)

    def test_critical_by_level_shows_what_a_raised_level_costs(self):
        failing = {"PROC-001", "TEST-012", "DOC-001"}
        new = sel(process=["spec-driven"], level="strict")
        out = preview(CAT, sel(process=["spec-driven"], level="standard"), new, [], failing)
        by = out["critical_by_level"]
        self.assertEqual(set(by), {"baseline", "standard", "strict"})
        self.assertEqual((by["standard"], by["strict"]), (0, 2))

    def test_override_severity_is_respected_by_the_preview(self):
        failing = {"DOC-001"}
        out = preview(CAT, UNCONFIRMED, UNCONFIRMED, [ov("DOC-001", "severity", severity="critical")], failing)
        self.assertEqual(out["critical"], 1)

    def test_preview_is_pure(self):
        o = [ov("DOC-001", "disable")]
        preview(CAT, UNCONFIRMED, sel(level="strict"), o, {"DOC-001"})
        self.assertEqual(len(o), 1)
        self.assertEqual(len(ids(UNCONFIRMED)), 55)


if __name__ == "__main__":
    unittest.main()
