"use strict";
/* pages/findings.js (PLAN Task 16).
   Exports: tabOf(finding) -> "critical"|"warning"|"outside"|"unmapped"   (the SAME grouping as the server counters);
            tabCounts(findings, humanCount) -> {critical, warning, outside, unmapped, human};
            filterFindings(findings, {pathPrefix, area, suite, onlyNew, newFingerprints}) -> findings;
            groupByRule(findings, {titles, project, newFingerprints}) -> groups;
            visibleGroups(findings, tab, filters, opts) -> {groups, empty};
            humanRules(coverage, titles) -> [{ruleId, title}];
            locationOf(finding) -> "path[:line]" | "—".
   A group: {key, ruleId, rawRule, title, count, severity, severitySource, suites[], items[]};
   an item: {id, location, message, runId, runHref, rawHref, fingerprint, isNew}. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const fp = page("findings");
const all = () => fixture("findings").findings;
const finding = (over) => ({ id: 1, run_id: 7, rule_id: "TEST-004", raw_rule: "probe A", severity: "critical",
  severity_source: "catalogue", path: "web/src/a.ts", line: null, message: "boom", fingerprint: "f1", suite: "unit",
  branch: "dev", outside_profile: false, ...over });

test("tabOf: outside the profile wins over severity", () => {
  assert.equal(fp.tabOf(finding({ outside_profile: true })), "outside");
});

test("tabOf: no rule is 'not mapped'", () => {
  assert.equal(fp.tabOf(finding({ rule_id: null, raw_rule: "unknown thing" })), "unmapped");
});

test("tabOf: the stale-mapping meta finding is a remark on the mapping, counted by its own severity", () => {
  assert.equal(fp.tabOf(finding({ rule_id: null, raw_rule: "mapping.stale", severity: "warning" })), "warning");
});

test("tabOf: critical goes to critical; warning and note go to remarks", () => {
  assert.equal(fp.tabOf(finding({ severity: "critical" })), "critical");
  assert.equal(fp.tabOf(finding({ severity: "warning" })), "warning");
  assert.equal(fp.tabOf(finding({ severity: "note" })), "warning");
});

test("tabCounts: the tabs add up to what the summary counters say (one grouping on both sides)", () => {
  const counts = fp.tabCounts(all(), 35);
  const server = fixture("summary").counts;
  assert.equal(counts.critical, server.critical);
  assert.equal(counts.warning, server.warning + server.note);
  assert.equal(counts.outside, server.outside_profile);
  assert.equal(counts.unmapped, server.unmapped);
  assert.equal(counts.human, 35);
});

test("tabCounts: nothing gives zeros", () => {
  assert.deepEqual(fp.tabCounts([], 0), { critical: 0, warning: 0, outside: 0, unmapped: 0, human: 0 });
});

test("filterFindings: path prefix, case-sensitive, from the start", () => {
  const rows = fp.filterFindings(all(), { pathPrefix: "web/" });
  assert.deepEqual(rows.map((f) => f.raw_rule), ["probe B"]);
  assert.equal(fp.filterFindings(all(), { pathPrefix: "src/" }).length, 0);
});

test("filterFindings: area is the rule id prefix; findings without a rule never match an area", () => {
  const rows = fp.filterFindings(all(), { area: "TEST" });
  assert.ok(rows.length > 0 && rows.every((f) => f.rule_id.startsWith("TEST-")));
  assert.ok(!fp.filterFindings(all(), { area: "TEST" }).some((f) => f.rule_id === null));
});

test("filterFindings: suite", () => {
  const rows = clone(all());
  rows[0].suite = "go";
  assert.deepEqual(fp.filterFindings(rows, { suite: "go" }).map((f) => f.id), [rows[0].id]);
});

test("filterFindings: 'only new' keeps the fingerprints the server named (parity with ?new_only=true)", () => {
  const fresh = fixture("findings-new").findings;
  const rows = fp.filterFindings(all(), { onlyNew: true, newFingerprints: fresh.map((f) => f.fingerprint) });
  assert.deepEqual(rows.map((f) => f.id), fresh.map((f) => f.id));
  assert.ok(rows.length < all().length);
});

test("filterFindings: without 'only new' the new-fingerprint list is ignored", () => {
  assert.equal(fp.filterFindings(all(), { onlyNew: false, newFingerprints: [] }).length, all().length);
});

test("filterFindings: filters combine with AND, no filters keep everything", () => {
  assert.equal(fp.filterFindings(all(), {}).length, all().length);
  assert.equal(fp.filterFindings(all(), { area: "TEST", pathPrefix: "web/" }).length, 1);
  assert.equal(fp.filterFindings(all(), { area: "SEC", pathPrefix: "web/" }).length, 0);
});

test("locationOf: path with and without a line, dash without a path", () => {
  assert.equal(fp.locationOf(finding({ path: "m", line: null })), "m");
  assert.equal(fp.locationOf(finding({ path: "m", line: 12 })), "m:12");
  assert.equal(fp.locationOf(finding({ path: null, line: null })), "—");
});

test("groupByRule: one group per rule with the number of places", () => {
  const groups = fp.groupByRule(all().filter((f) => fp.tabOf(f) === "critical"), { titles: {}, project: "sample" });
  const t4 = groups.find((g) => g.ruleId === "TEST-004");
  assert.equal(t4.count, 2);
  assert.equal(t4.items.length, 2);
  assert.equal(t4.severity, "critical");
  assert.equal(t4.severitySource, "catalogue");
});

test("groupByRule: the title comes from the catalogue titles, the id is the fallback", () => {
  const rows = [finding({})];
  assert.equal(fp.groupByRule(rows, { titles: { "TEST-004": "Test hooks only in dev" }, project: "p" })[0].title, "Test hooks only in dev");
  assert.equal(fp.groupByRule(rows, { titles: {}, project: "p" })[0].title, "TEST-004");
});

test("groupByRule: unmapped findings group by the raw name the tool used", () => {
  const rows = [finding({ id: 1, rule_id: null, raw_rule: "x.y" }), finding({ id: 2, rule_id: null, raw_rule: "x.y" }),
    finding({ id: 3, rule_id: null, raw_rule: "z" })];
  const groups = fp.groupByRule(rows, { titles: {}, project: "p" });
  assert.deepEqual(groups.map((g) => [g.ruleId, g.rawRule, g.count]).sort(), [[null, "x.y", 2], [null, "z", 1]]);
});

test("groupByRule: critical groups first, then more places first, then by key", () => {
  const rows = [
    finding({ id: 1, rule_id: "A-1", raw_rule: "a", severity: "warning" }),
    finding({ id: 2, rule_id: "B-1", raw_rule: "b", severity: "critical" }),
    finding({ id: 3, rule_id: "C-1", raw_rule: "c", severity: "warning" }),
    finding({ id: 4, rule_id: "C-1", raw_rule: "c2", severity: "warning" }),
  ];
  assert.deepEqual(fp.groupByRule(rows, { titles: {}, project: "p" }).map((g) => g.key), ["B-1", "C-1", "A-1"]);
});

test("groupByRule: suites of a group are unique and sorted", () => {
  const rows = [finding({ id: 1, suite: "unit" }), finding({ id: 2, suite: "go" }), finding({ id: 3, suite: "unit" })];
  assert.deepEqual(fp.groupByRule(rows, { titles: {}, project: "p" })[0].suites, ["go", "unit"]);
});

test("groupByRule: items sort by path then line and carry the run and raw-report links", () => {
  const rows = [finding({ id: 1, path: "b", line: 2 }), finding({ id: 2, path: "a", line: 9, run_id: 3 }),
    finding({ id: 3, path: "a", line: 1, run_id: 3 })];
  const items = fp.groupByRule(rows, { titles: {}, project: "sample" })[0].items;
  assert.deepEqual(items.map((i) => i.location), ["a:1", "a:9", "b:2"]);
  assert.equal(items[0].runId, 3);
  assert.equal(items[0].runHref, "/p/sample/runs/3");
  assert.equal(items[0].rawHref, "/api/projects/sample/runs/3/raw");
});

test("groupByRule: the 'new' mark comes from the fingerprints the server named", () => {
  const rows = [finding({ id: 1, fingerprint: "n" }), finding({ id: 2, fingerprint: "o" })];
  const items = fp.groupByRule(rows, { titles: {}, project: "p", newFingerprints: ["n"] })[0].items;
  assert.deepEqual(items.map((i) => i.isNew), [true, false]);
});

test("groupByRule: no findings, no groups", () => {
  assert.deepEqual(fp.groupByRule([], { titles: {}, project: "p" }), []);
});

test("visibleGroups: a tab shows only its findings", () => {
  const view = fp.visibleGroups(all(), "unmapped", {}, { titles: {}, project: "sample" });
  assert.equal(view.groups.length, 1);
  assert.equal(view.groups[0].rawRule, "unknown thing");
  assert.equal(view.empty, false);
});

test("visibleGroups: filters apply inside the tab; nothing left is the empty state", () => {
  const view = fp.visibleGroups(all(), "critical", { pathPrefix: "nowhere/" }, { titles: {}, project: "sample" });
  assert.deepEqual(view.groups, []);
  assert.equal(view.empty, true);
});

test("humanRules: the rules only a person checks come from the coverage, not from findings", () => {
  const rules = fp.humanRules(fixture("summary").coverage, { "DOC-001": "Each source of truth has a role" });
  assert.equal(rules.length, 35);
  assert.deepEqual(rules.find((r) => r.ruleId === "DOC-001"), { ruleId: "DOC-001", title: "Each source of truth has a role" });
  assert.equal(rules.find((r) => r.ruleId === "DOC-002").title, "DOC-002");
});

test("groupByRule: every item carries the suite and the test id the page prints as its origin («набір X», «тест …»)", () => {
  const groups = fp.groupByRule(all().filter((f) => fp.tabOf(f) === "critical"), { titles: {}, project: "sample" });
  const probeA = groups.find((g) => g.ruleId === "TEST-004").items.find((i) => i.testId === "probe A");
  assert.equal(probeA.suite, "unit");
  assert.equal(probeA.testId, "probe A");
});

test("groupByRule: a finding that is not a test (a tool finding) has no test id, only its suite", () => {
  const item = fp.groupByRule([finding({ test_id: null, suite: "semgrep" })], { titles: {}, project: "p" })[0].items[0];
  assert.equal(item.suite, "semgrep");
  assert.equal(item.testId, null);
});

test("filterFindings: typing a path prefix narrows on every keystroke state (a prefix is re-applied from scratch)", () => {
  const stages = ["", "w", "we", "web", "web/", "web/s", "web/src/a.ts", "web/src/a.tsx"];
  const counts = stages.map((p) => fp.filterFindings(all(), { pathPrefix: p }).length);
  assert.deepEqual(counts, [8, 1, 1, 1, 1, 1, 1, 0]);
  const back = fp.filterFindings(all(), { pathPrefix: "" }).length;
  assert.equal(back, all().length, "erasing the prefix brings everything back");
});
