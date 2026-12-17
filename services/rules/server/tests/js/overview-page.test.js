"use strict";
/* pages/overview.js (PLAN Task 15).
   Exports: counters(summary) -> {critical, remarks, unmapped, outsideProfile, href};
            suiteRows(summary, now) -> rows sorted by suite {suite, tool, commit, runId, href, pill, stale, age, dirty};
            pillOf(suite) -> "error"|"invalid"|"stale"|"failed"|"findings"|"remarks"|"passed";
            coverageModel(coverage) -> {applicable, measured, passed, failed, review, notChecked, human, segments[]};
            branchOptions(runs, mainBranch) -> [{branch, main, runs}];
            recommendationList(recs, limit = 5) -> {items, total, more}. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const ov = page("overview");
const NOW = "2026-11-29T15:00:00Z";

test("counters: critical and remarks come from the branch counters and link to Findings", () => {
  const c = ov.counters(fixture("summary"));
  assert.equal(c.critical, 3);
  assert.equal(c.remarks, 3);
  assert.equal(c.unmapped, 1);
  assert.equal(c.outsideProfile, 1);
  assert.equal(c.href, "/p/sample/findings");
});

test("counters: remarks add warnings and notes, unmapped and outside-profile stay out of both", () => {
  const s = clone(fixture("summary"));
  s.counts = { critical: 0, warning: 2, note: 3, unmapped: 7, outside_profile: 8 };
  const c = ov.counters(s);
  assert.equal(c.critical, 0);
  assert.equal(c.remarks, 5);
});

test("pillOf: an error or invalid run beats everything else", () => {
  assert.equal(ov.pillOf({ status: "error", stale: true, counts: { critical: 3 } }), "error");
  assert.equal(ov.pillOf({ status: "invalid", stale: false, counts: {} }), "invalid");
});

test("pillOf: stale beats findings", () => {
  assert.equal(ov.pillOf({ status: "ok", stale: true, counts: { critical: 3 } }), "stale");
});

test("pillOf: the tool's own failure is 'failed'", () => {
  assert.equal(ov.pillOf({ status: "failed", stale: false, counts: {} }), "failed");
});

test("pillOf: findings alone leave a run 'ok': critical -> findings, only warnings or notes -> remarks, none -> passed", () => {
  assert.equal(ov.pillOf({ status: "ok", stale: false, counts: { critical: 1, warning: 5 } }), "findings");
  assert.equal(ov.pillOf({ status: "ok", stale: false, counts: { critical: 0, warning: 1, note: 0 } }), "remarks");
  assert.equal(ov.pillOf({ status: "ok", stale: false, counts: { critical: 0, warning: 0, note: 2 } }), "remarks");
  assert.equal(ov.pillOf({ status: "ok", stale: false, counts: { critical: 0, warning: 0, note: 0 } }), "passed");
});

test("suiteRows: one row per suite, sorted by name, linking to the run", () => {
  const rows = ov.suiteRows(fixture("summary"), NOW);
  assert.deepEqual(rows.map((r) => r.suite), ["semgrep", "stale", "unit"]);
  const unit = rows[2];
  assert.equal(unit.tool, "vitest");
  assert.equal(unit.href, `/p/sample/runs/${unit.runId}`);
  assert.equal(unit.commit.length, 7);
  assert.equal(unit.pill, "findings");
  assert.equal(unit.stale, false);
});

test("suiteRows: pills of the real fixture follow the status and staleness", () => {
  const rows = ov.suiteRows(fixture("summary"), NOW);
  assert.deepEqual(rows.map((r) => r.pill), ["error", "stale", "findings"]);
});

test("suiteRows: the age is computed from the clock that is passed in", () => {
  const s = clone(fixture("summary"));
  s.suites.forEach((x) => { x.received_at = "2026-11-29T12:00:00+00:00"; });
  assert.ok(ov.suiteRows(s, NOW).every((r) => r.age === "3 год"));
});

test("suiteRows: no suites, no rows", () => {
  const s = clone(fixture("summary"));
  s.suites = [];
  assert.deepEqual(ov.suiteRows(s, NOW), []);
});

test("coverageModel: machine-checkable rules split into measured, review claims and not checked; people apart", () => {
  const c = ov.coverageModel(fixture("summary").coverage);
  // 59 rules in force (counted from the 5a0d2d7 index with the domain's applicable(): profile none, strict, SEC-008 enabled), 35 of them people-only
  assert.equal(c.applicable, 59);
  assert.equal(c.measured, 4);
  assert.equal(c.passed, 1);
  assert.equal(c.failed, 3);
  assert.equal(c.review, 0);
  assert.equal(c.notChecked, 20);
  assert.equal(c.human, 35);
});

test("coverageModel: review claims are 0 in phase 1", () => {
  assert.equal(ov.coverageModel({ totals: { passed: 5, failed: 0, not_checked: 5, human: 0 } }).review, 0);
});

test("coverageModel: segment shares are whole percents of the machine-checkable rules and add up to 100", () => {
  const c = ov.coverageModel(fixture("summary").coverage);
  assert.deepEqual(c.segments.map((s) => s.key), ["measured", "review", "notChecked"]);
  assert.deepEqual(c.segments.map((s) => s.percent), [17, 0, 83]);
  assert.equal(c.segments.reduce((a, s) => a + s.percent, 0), 100);
});

test("coverageModel: thirds still add up to 100", () => {
  const c = ov.coverageModel({ totals: { passed: 1, failed: 0, not_checked: 2, human: 0 } });
  assert.equal(c.segments.reduce((a, s) => a + s.percent, 0), 100);
});

test("coverageModel: nothing to measure gives zeros, not NaN", () => {
  const c = ov.coverageModel({ rules: [], totals: { passed: 0, failed: 0, not_checked: 0, human: 4 } });
  assert.equal(c.applicable, 4);
  assert.deepEqual(c.segments.map((s) => s.percent), [0, 0, 0]);
});

test("branchOptions: the main branch first (even without runs), the others by most recent run", () => {
  const runs = [
    { id: 3, branch: "feat/x", received_at: "2026-11-29T12:00:00+00:00" },
    { id: 2, branch: "dev", received_at: "2026-11-29T11:00:00+00:00" },
    { id: 1, branch: "old", received_at: "2026-11-20T11:00:00+00:00" },
    { id: 4, branch: "dev", received_at: "2026-11-29T10:00:00+00:00" },
  ];
  const opts = ov.branchOptions(runs, "dev");
  assert.deepEqual(opts.map((o) => o.branch), ["dev", "feat/x", "old"]);
  assert.deepEqual(opts.map((o) => o.main), [true, false, false]);
  assert.deepEqual(opts.map((o) => o.runs), [2, 1, 1]);
});

test("branchOptions: the main branch is listed even when it has no runs", () => {
  assert.deepEqual(ov.branchOptions([], "dev"), [{ branch: "dev", main: true, runs: 0 }]);
});

test("branchOptions: works on the real runs fixture", () => {
  const opts = ov.branchOptions(fixture("runs").runs, "dev");
  assert.deepEqual(opts.map((o) => o.branch), ["dev", "feat/x"]);
});

test("recommendationList: phase 1 carries only mapping recommendations", () => {
  const r = ov.recommendationList(fixture("summary").recommendations);
  assert.equal(r.total, 1);
  assert.equal(r.more, false);
  assert.equal(r.items[0].kind, "mapping");
  assert.match(r.items[0].text, /unknown thing/);
});

test("recommendationList: at most five are shown, the total says how many exist", () => {
  const recs = Array.from({ length: 8 }, (_, i) => ({ id: i + 1, kind: "mapping", priority: 0, rule_id: null, text: `t${i}` }));
  const r = ov.recommendationList(recs);
  assert.equal(r.items.length, 5);
  assert.equal(r.total, 8);
  assert.equal(r.more, true);
  assert.equal(ov.recommendationList(recs, 3).items.length, 3);
});

test("recommendationList: none is an empty list", () => {
  assert.deepEqual(ov.recommendationList([]), { items: [], total: 0, more: false });
});

test("suiteRows: the number of checks of the report is shown, null (a dash) when the report could not say", () => {
  const s = clone(fixture("summary"));
  s.suites.find((x) => x.suite === "unit").tests_total = 12;
  s.suites.find((x) => x.suite === "semgrep").tests_total = null;
  const rows = Object.fromEntries(ov.suiteRows(s, NOW).map((r) => [r.suite, r.testsTotal]));
  assert.equal(rows.unit, 12);
  assert.equal(rows.semgrep, null);
});

test("suiteRows: the skipped checks of the real answer reach the row; a suite without skips and an answer without the field read 0", () => {
  const s = clone(fixture("summary"));
  const by = (summary) => Object.fromEntries(ov.suiteRows(summary, NOW).map((r) => [r.suite, r.testsSkipped]));
  const real = by(s);
  assert.equal(real.unit, 2, "the fixture run skipped 2 checks");
  for (const [suite, n] of Object.entries(real)) if (suite !== "unit") assert.equal(n, 0, suite);
  for (const x of s.suites) delete x.tests_skipped;
  for (const n of Object.values(by(s))) assert.equal(n, 0, "an older answer without the field");
  s.suites.find((x) => x.suite === "unit").tests_skipped = null;
  assert.equal(by(s).unit, 0, "null reads as 0");
});

test("suiteRows: skipped checks are not part of the total", () => {
  const s = clone(fixture("summary"));
  const u = s.suites.find((x) => x.suite === "unit");
  const row = ov.suiteRows(s, NOW).find((r) => r.suite === "unit");
  assert.equal(row.testsTotal, u.tests_total);
  assert.equal(row.testsSkipped, u.tests_skipped);
});

test("coverageModel: the parts add up to the number of rules in force (measured + review + not checked + people = applicable)", () => {
  for (const cov of [fixture("summary").coverage, fixture("summary-branch").coverage,
    { totals: { passed: 7, failed: 2, not_checked: 11, human: 4 } }, { totals: { passed: 0, failed: 0, not_checked: 0, human: 0 } }]) {
    const c = ov.coverageModel(cov);
    assert.equal(c.measured + c.review + c.notChecked + c.human, c.applicable);
    assert.equal(c.passed + c.failed, c.measured);
  }
  const t = fixture("summary").coverage.totals;
  assert.equal(ov.coverageModel(fixture("summary").coverage).applicable, t.passed + t.failed + t.not_checked + t.human);
});
