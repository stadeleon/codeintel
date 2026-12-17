"use strict";
/* pages/catalogue.js (PLAN Task 18): the rule list with filters.
   Exports: filterRules(rules, filters, taxonomy) -> rules; searchRules(rules, query) -> rules;
            severityAt(rule, level) -> "critical"|"warning"|"note"|null (null = does not apply at that level);
            kindTone(kind) -> "human" for review/manual, "machine" otherwise;
            summaryLine(rules) -> {total, machine, humanOnly};
            facetOptions(rules, taxonomy) -> option lists of the sidebar.
   filters: {query, level, profile, approaches, facets, process, kind, severity, area}. A key that is null/undefined is OFF.
   level/profile/approaches/facets/process use the DOMAIN's applicability semantics (DESIGN 3.3): level <= selected,
   profile with its `extends` ancestors, approaches/process any-of, facets all-of; an empty list is an empty SELECTION
   (only rules without that restriction).  The taxonomy is {levels, profiles[{id,extends}], approaches, approach_semantics,
   facets, facet_semantics, dimensions[{id, semantics, values}]} and is part of GET /api/catalogue (see test_page_fixtures.py). */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const cat = page("catalogue");
const parity = fixture("filter-parity");
const rules = parity.rules;
const tax = parity.taxonomy;
const ids = (rs) => rs.map((r) => r.id);
const sel = (f) => ({ level: f.level, profile: f.profile, approaches: f.approaches, facets: f.facets, process: f.process });

test("filter parity: the page filter equals the domain's applicable rules on the same data", () => {
  assert.ok(parity.cases.length >= 5);
  for (const c of parity.cases) {
    const shown = ids(cat.filterRules(rules, sel(c.filters), tax)).filter((id) => !rules.find((r) => r.id === id).optional);
    assert.deepEqual(shown.sort(), c.expected_ids.slice().sort(), JSON.stringify(c.filters));
  }
});

test("filterRules: no filters keep every rule", () => {
  assert.equal(cat.filterRules(rules, {}, tax).length, 149);
});

test("filterRules: level keeps rules whose own level is not above the selected one", () => {
  const baseline = cat.filterRules(rules, { level: "baseline" }, tax);
  assert.ok(baseline.length > 0 && baseline.every((r) => r.level === "baseline"));
  const strict = cat.filterRules(rules, { level: "strict" }, tax);
  assert.equal(strict.length, 149);
});

test("filterRules: a profile keeps the rules of its ancestors too (extends)", () => {
  const mono = cat.filterRules(rules, { profile: "modular-monolith" }, tax);
  const ready = cat.filterRules(rules, { profile: "microservices-ready" }, tax);
  assert.ok(ids(mono).every((id) => ids(ready).includes(id)), "microservices-ready extends modular-monolith");
  assert.ok(ready.length > mono.length);
});

test("filterRules: approaches are any-of, an empty selection leaves only unrestricted rules", () => {
  const none = cat.filterRules(rules, { approaches: [] }, tax);
  assert.ok(none.every((r) => r.approaches.length === 0));
  const ddd = cat.filterRules(rules, { approaches: ["ddd"] }, tax);
  assert.ok(ddd.some((r) => r.approaches.includes("ddd")));
  assert.ok(ddd.every((r) => r.approaches.length === 0 || r.approaches.includes("ddd")));
});

test("filterRules: facets are all-of (a rule needs every facet it names)", () => {
  const rule = rules.find((r) => r.facets.length >= 2);
  assert.ok(rule);
  const partial = cat.filterRules(rules, { facets: [rule.facets[0]] }, tax);
  assert.ok(!ids(partial).includes(rule.id));
  assert.ok(ids(cat.filterRules(rules, { facets: rule.facets }, tax)).includes(rule.id));
});

test("filterRules: process is any-of", () => {
  const withProc = rules.find((r) => r.process.length > 0);
  assert.ok(withProc);
  assert.ok(ids(cat.filterRules(rules, { process: [withProc.process[0]] }, tax)).includes(withProc.id));
  assert.ok(!ids(cat.filterRules(rules, { process: [] }, tax)).includes(withProc.id));
});

test("filterRules: kind, severity (at the selected level) and area are plain matches", () => {
  const byKind = cat.filterRules(rules, { kind: "arch-test" }, tax);
  assert.ok(byKind.length > 0 && byKind.every((r) => r.check_kinds.includes("arch-test")));
  const byArea = cat.filterRules(rules, { area: "SEC" }, tax);
  assert.ok(byArea.length > 0 && byArea.every((r) => r.area === "SEC"));
  const crit = cat.filterRules(rules, { severity: "critical", level: "strict" }, tax);
  assert.ok(crit.length > 0 && crit.every((r) => cat.severityAt(r, "strict") === "critical"));
});

test("filterRules: a severity filter without a level matches the rule at any of its levels", () => {
  const any = cat.filterRules(rules, { severity: "critical" }, tax);
  assert.ok(any.length > 0 && any.every((r) => Object.values(r.severity).includes("critical")));
});

test("filterRules: filters combine with AND and never mutate the input", () => {
  const before = rules.length;
  const some = cat.filterRules(rules, { area: "TEST", kind: "test" }, tax);
  assert.ok(some.every((r) => r.area === "TEST" && r.check_kinds.includes("test")));
  assert.equal(rules.length, before);
});

test("searchRules: matches the id or the title, case-insensitive, trimmed", () => {
  assert.deepEqual(ids(cat.searchRules(rules, " test-004 ")), ["TEST-004"]);
  const byTitle = cat.searchRules(rules, "ТЕСТОВІ ХУКИ");
  assert.ok(ids(byTitle).includes("TEST-004"));
});

test("searchRules: an empty query keeps everything, no match gives nothing", () => {
  assert.equal(cat.searchRules(rules, "").length, 149);
  assert.deepEqual(cat.searchRules(rules, "zzzzzz-no-such-rule"), []);
});

test("severityAt: a level below the rule's own level does not apply", () => {
  const t4 = rules.find((r) => r.id === "TEST-004");
  assert.equal(cat.severityAt(t4, "baseline"), null);
  assert.equal(cat.severityAt(t4, "standard"), "warning");
  assert.equal(cat.severityAt(t4, "strict"), "critical");
});

test("kindTone: review and manual are the 'people' colour", () => {
  assert.equal(cat.kindTone("review"), "human");
  assert.equal(cat.kindTone("manual"), "human");
  assert.equal(cat.kindTone("arch-test"), "machine");
});

test("summaryLine: rules with a machine check versus people-only rules", () => {
  const s = cat.summaryLine(rules);
  assert.equal(s.total, 149);
  assert.equal(s.machine + s.humanOnly, 149);
  const humanOnly = rules.filter((r) => r.check_kinds.every((k) => k === "review" || k === "manual")).length;
  assert.equal(s.humanOnly, humanOnly);
});

test("summaryLine: nothing gives zeros", () => {
  assert.deepEqual(cat.summaryLine([]), { total: 0, machine: 0, humanOnly: 0 });
});

test("facetOptions: the sidebar lists come from the taxonomy and the rules", () => {
  const o = cat.facetOptions(rules, tax);
  assert.deepEqual(o.levels, ["baseline", "standard", "strict"]);
  assert.deepEqual(o.profiles, tax.profiles.map((p) => p.id));
  assert.ok(o.areas.includes("TEST") && o.areas.includes("SEC"));
  assert.ok(o.kinds.includes("review") && o.kinds.includes("arch-test"));
  assert.deepEqual(o.areas, o.areas.slice().sort());
});

// ---- group tabs (dev-rules 5a0d2d7: 4 groups of 13 areas; every rule carries `group`) -------------------------------
// Numbers below were counted independently with grep on testdata/catalogue/5a0d2d7/rules/index.yaml:
//   areas  DOC 7 · PROC 22 · ROLE 11 · COMM 6 | GATE 7 · VER 8 · TEST 19 | ARCH 29 · CONF 9 · LANG 5 · UI 5 | SEC 9 · TOOL 12
//   groups process 46 · quality 34 · architecture 48 · security-tools 21   (46 + 34 + 48 + 21 = 149)
const listing = fixture("catalogue");
const groups = listing.groups;
const areas = listing.areas;
const all = listing.rules;

test("the catalogue listing the page reads carries groups, areas and the rule group", () => {
  assert.deepEqual(groups.map((g) => g.id), ["process", "quality", "architecture", "security-tools"]);
  assert.equal(areas.length, 13);
  assert.ok(all.every((r) => typeof r.group === "string"));
});

test("groupTabs: «Усі» first, then one tab per group, with the number of rules in each", () => {
  const tabs = cat.groupTabs(all, groups);
  assert.deepEqual(tabs.map((t) => t.id), ["all", "process", "quality", "architecture", "security-tools"]);
  assert.deepEqual(tabs.map((t) => t.count), [149, 46, 34, 48, 21]);
  assert.equal(tabs[0].title, "Усі");
  assert.equal(tabs.slice(1).reduce((n, t) => n + t.count, 0), tabs[0].count, "the groups add up to «Усі»");
  assert.ok(tabs.every((t) => t.short && t.short.length > 0));
});

test("groupTabs: the counters follow the filters (the shown rules), the tabs stay", () => {
  const baseline = cat.filterRules(all, { level: "baseline" }, parity.taxonomy);
  const tabs = cat.groupTabs(baseline, groups);
  assert.equal(tabs.length, 5);
  assert.equal(tabs[0].count, baseline.length);
  for (const g of groups) assert.equal(tabs.find((t) => t.id === g.id).count, baseline.filter((r) => r.group === g.id).length, g.id);
  assert.equal(tabs.slice(1).reduce((n, t) => n + t.count, 0), baseline.length);
});

test("groupTabs: a search that finds nothing in a group shows 0 on its tab, not a missing tab", () => {
  const found = cat.searchRules(all, "TEST-004");
  const tabs = cat.groupTabs(found, groups);
  assert.deepEqual(tabs.map((t) => t.count), [1, 0, 1, 0, 0]);
});

test("groupTabs: a catalogue without groups has a single tab", () => {
  const tabs = cat.groupTabs(all, []);
  assert.deepEqual(tabs.map((t) => t.id), ["all"]);
  assert.equal(tabs[0].count, 149);
});

test("groupOf: the rule's own group, else the group that lists its area, else none", () => {
  assert.equal(cat.groupOf({ id: "X-1", group: "quality", area: "ARCH" }, groups), "quality");
  assert.equal(cat.groupOf({ id: "X-1", group: null, area: "ARCH" }, groups), "architecture");
  assert.equal(cat.groupOf({ id: "X-1", area: "TOOL" }, groups), "security-tools");
  assert.equal(cat.groupOf({ id: "X-1", area: "ZZZ" }, groups), null);
  assert.equal(cat.groupOf({ id: "X-1", area: "ARCH" }, []), null);
});

test("cardsOf: a group tab shows the areas of that group, in the order of the areas list", () => {
  const cards = cat.cardsOf(all, all, areas, groups, "process");
  assert.deepEqual(cards.map((c) => c.id).sort(), ["COMM", "DOC", "PROC", "ROLE"]);
  assert.deepEqual(Object.fromEntries(cards.map((c) => [c.id, c.total])), { DOC: 7, PROC: 22, ROLE: 11, COMM: 6 });
  assert.ok(cards.every((c) => c.shown.length === c.total && c.group === "process"));
  assert.deepEqual(cards.map((c) => c.id), areas.filter((a) => a.group === "process").map((a) => a.id));
});

test("cardsOf: «Усі» shows all 13 areas and their totals add up to 149", () => {
  const cards = cat.cardsOf(all, all, areas, groups, "all");
  assert.equal(cards.length, 13);
  assert.equal(cards.reduce((n, c) => n + c.total, 0), 149);
  const expected = { DOC: 7, PROC: 22, ROLE: 11, COMM: 6, GATE: 7, VER: 8, TEST: 19, ARCH: 29, CONF: 9, LANG: 5, UI: 5, SEC: 9, TOOL: 12 };
  assert.deepEqual(Object.fromEntries(cards.map((c) => [c.id, c.total])), expected);
});

test("cardsOf: a card knows which rules pass the filters and keeps the total of its area", () => {
  const shown = cat.filterRules(all, { level: "baseline" }, parity.taxonomy);
  const arch = cat.cardsOf(all, shown, areas, groups, "architecture").find((c) => c.id === "ARCH");
  assert.equal(arch.total, 29);
  assert.equal(arch.shown.length, shown.filter((r) => r.area === "ARCH").length);
  assert.ok(arch.shown.length < arch.total);
});

test("cardsOf: a search over all groups finds the rule in its own area card, with that area's group named", () => {
  const found = cat.searchRules(all, "TEST-004");
  const cards = cat.cardsOf(all, found, areas, groups, "all");
  assert.deepEqual(cards.filter((c) => c.shown.length).map((c) => c.id), ["TEST"]);
  const test_ = cards.find((c) => c.id === "TEST");
  assert.equal(test_.group, "quality");
  assert.ok(test_.groupTitle.length > 0);
});

test("countLabel: «N правил» with the Ukrainian plural, «k з N» while something filters", () => {
  const card = (total, k) => ({ total, shown: new Array(k).fill({}) });
  assert.equal(cat.countLabel(card(1, 1), false), "1 правило");
  assert.equal(cat.countLabel(card(22, 22), false), "22 правила");
  assert.equal(cat.countLabel(card(7, 7), false), "7 правил");
  assert.equal(cat.countLabel(card(22, 3), true), "3 з 22");
  assert.equal(cat.countLabel(card(7, 0), true), "0 з 7");
});

test("emptyAreas: the areas of the view with no match (the «Без збігів» line)", () => {
  const found = cat.searchRules(all, "TEST-004");
  const cards = cat.cardsOf(all, found, areas, groups, "all");
  const empty = cat.emptyAreas(cards);
  assert.equal(empty.length, 12);
  assert.ok(!empty.includes("TEST"));
  assert.deepEqual(cat.emptyAreas(cat.cardsOf(all, all, areas, groups, "all")), []);
});

test("groupFromHash: a known group id restores the tab; anything else is «all»", () => {
  assert.equal(cat.groupFromHash("#group=quality", groups), "quality");
  assert.equal(cat.groupFromHash("#group=security-tools", groups), "security-tools");
  assert.equal(cat.groupFromHash("#x=1&group=process", groups), "process");
  assert.equal(cat.groupFromHash("#group=all", groups), "all");
  assert.equal(cat.groupFromHash("#group=nope", groups), "all");
  assert.equal(cat.groupFromHash("#group=", groups), "all");
  assert.equal(cat.groupFromHash("", groups), "all");
  assert.equal(cat.groupFromHash(null, groups), "all");
  assert.equal(cat.groupFromHash("#group=<script>", groups), "all");
  assert.equal(cat.groupFromHash("#group=quality", []), "all", "without groups every hash falls back to «all»");
});

test("hashFor: «all» has no hash, a group has #group=<id>, and the two functions round-trip", () => {
  assert.equal(cat.hashFor("all"), "");
  assert.equal(cat.hashFor("quality"), "#group=quality");
  for (const t of ["all", ...groups.map((g) => g.id)]) assert.equal(cat.groupFromHash(cat.hashFor(t), groups), t);
});

test("activeFilters: the number on «Фільтри · N» counts the filters that are set", () => {
  const none = { query: "", level: "", profile: "", approaches: null, facets: null, process: null, kind: "", severity: "" };
  assert.equal(cat.activeFilters(none), 0);
  assert.equal(cat.activeFilters({ ...none, level: "strict" }), 1);
  assert.equal(cat.activeFilters({ ...none, level: "strict", profile: "monolith", kind: "lint", severity: "critical" }), 4);
  assert.equal(cat.activeFilters({ ...none, approaches: ["ddd"], facets: ["ui"], process: ["spec-driven"] }), 3);
  assert.equal(cat.activeFilters({ ...none, approaches: ["ddd", "hexagonal"] }), 1, "a multi-choice counts once");
  assert.equal(cat.activeFilters({ ...none, query: "TEST" }), 0, "the search box is not a sidebar filter");
});
