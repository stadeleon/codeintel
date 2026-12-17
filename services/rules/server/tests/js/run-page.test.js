"use strict";
/* pages/run.js (PLAN Task 19): the run details.
   Exports: statusModel(run) -> {key, reason}; metadataRows(run) -> [{key, value}] in a fixed order;
            rawReport(run, project) -> {available, href};
            otherRuns(runs, current) -> [{id, href, status, reason}]  (same suite, newest first, without the current one).
   An `invalid` or `error` run shows WHY; an `ok` or `failed` run shows no reason. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const rn = page("run");

test("statusModel: an invalid run shows the reason from the server", () => {
  const m = rn.statusModel(fixture("run-invalid"));
  assert.equal(m.key, "invalid");
  assert.equal(m.reason, "the report contains no tests (0 testcases)");
});

test("statusModel: an error run shows why the tool failed", () => {
  const m = rn.statusModel(fixture("run-error"));
  assert.equal(m.key, "error");
  assert.equal(m.reason, "the tool exited with code 2 and left no report");
});

test("statusModel: invalid without a stored reason still says something", () => {
  const r = clone(fixture("run-invalid"));
  r.reason = null;
  const m = rn.statusModel(r);
  assert.equal(m.key, "invalid");
  assert.ok(typeof m.reason === "string" && m.reason.length > 0);
});

test("statusModel: ok and failed runs carry no reason", () => {
  assert.deepEqual(rn.statusModel(fixture("run-ok")), { key: "ok", reason: null });
  const failed = clone(fixture("run-ok"));
  failed.status = "failed";
  assert.deepEqual(rn.statusModel(failed), { key: "failed", reason: null });
});

test("statusModel: findings alone leave a run 'ok' (only the tool's own failure is 'failed')", () => {
  const run = clone(fixture("run-ok"));
  run.counts.critical = 5;
  assert.equal(rn.statusModel(run).key, "ok");
});

test("metadataRows: the fixed order of the card", () => {
  assert.deepEqual(rn.metadataRows(fixture("run-ok")).map((r) => r.key),
    ["suite", "tool", "branch", "commit", "dirty", "trigger", "startedAt", "receivedAt", "catalogueVersion",
      "settingsHash", "mappingHash", "format"]);
});

test("metadataRows: tool with its version, short commit, short hashes", () => {
  const run = clone(fixture("run-ok"));
  run.tool_version = "3.2.1";
  const versions = [{ id: 1, sha: "363c36b9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3", imported_at: "2026-11-30T09:15:00+00:00" }];
  const rows = Object.fromEntries(rn.metadataRows(run, versions).map((r) => [r.key, r.value]));
  assert.equal(rows.tool, "vitest 3.2.1");
  assert.equal(rows.commit, run.commit.slice(0, 7));
  assert.equal(rows.settingsHash, run.settings_hash.slice(0, 12));
  assert.equal(rows.mappingHash, run.mapping_hash.slice(0, 12));
  assert.equal(rows.suite, "unit");
  assert.equal(rows.trigger, "agent");
  assert.equal(rows.catalogueVersion, "363c36b");  // the short SHA, never the internal number
});

test("metadataRows: a tool without a version is just its name; a missing start time is a dash", () => {
  const rows = Object.fromEntries(rn.metadataRows(fixture("run-ok")).map((r) => [r.key, r.value]));
  assert.equal(rows.tool, "vitest");
  assert.equal(rows.startedAt, "—");
});

test("metadataRows: uncommitted changes are a yes/no value, not a raw boolean", () => {
  const run = clone(fixture("run-ok"));
  run.dirty = true;
  const dirty = rn.metadataRows(run).find((r) => r.key === "dirty").value;
  const clean = rn.metadataRows(fixture("run-ok")).find((r) => r.key === "dirty").value;
  assert.notEqual(dirty, clean);
  assert.equal(typeof dirty, "string");
});

test("rawReport: a stored report is a download link; none stored is unavailable", () => {
  const ok = fixture("run-ok");
  assert.deepEqual(rn.rawReport(ok, "sample"), { available: true, href: `/api/projects/sample/runs/${ok.id}/raw` });
  assert.equal(rn.rawReport(fixture("run-error"), "sample").available, false);
});

test("otherRuns: the same suite, newest first, without the run being shown", () => {
  const runs = fixture("runs").runs;
  const current = runs.find((r) => r.suite === "unit" && r.branch === "dev" && r.id === 3);
  const rows = rn.otherRuns(runs, current);
  assert.deepEqual(rows.map((r) => r.id), [4, 2]);
  assert.equal(rows[0].href, "/p/sample/runs/4");
});

test("otherRuns: invalid and error runs show their reason as text, others do not", () => {
  const runs = fixture("runs").runs;
  const quiet = runs.find((r) => r.suite === "quiet");
  const semgrep = runs.find((r) => r.suite === "semgrep");
  const extra = { ...clone(quiet), id: 50 };
  assert.equal(rn.otherRuns([quiet, extra], quiet)[0].reason, quiet.reason);
  assert.ok(rn.otherRuns([semgrep, { ...semgrep, id: 51 }], semgrep)[0].reason.length > 0);
  const unit = runs.filter((r) => r.suite === "unit");
  assert.ok(rn.otherRuns(unit, unit[0]).every((r) => r.reason === null));
});

test("otherRuns: a suite with a single run has no others", () => {
  const runs = fixture("runs").runs;
  const stale = runs.find((r) => r.suite === "stale");
  assert.deepEqual(rn.otherRuns(runs, stale), []);
});
