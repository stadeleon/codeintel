"use strict";
/* pages/rule.js (PLAN Task 18): the rule card.
   Exports: levelRows(rule) -> [{level, severity|null}] for baseline, standard, strict;
            usageRows(appliesIn) -> [{project, applicable, findings, href}];
            historyRows(history) -> [{version, sha, hash, changed}]  (the first entry is "added", never "changed");
            docRef(doc) -> {file, anchor} | null;
            titleLine(rule) -> "ID · AREA". */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const rp = page("rule");
const rule = () => fixture("rule");

test("levelRows: severity at each of the three levels, a dash (null) below the rule's own level", () => {
  assert.deepEqual(rp.levelRows(rule()), [{ level: "baseline", severity: null }, { level: "standard", severity: "warning" },
    { level: "strict", severity: "critical" }]);
});

test("levelRows: a baseline rule applies on all levels", () => {
  const r = clone(rule());
  r.level = "baseline";
  r.severity = { baseline: "warning", standard: "warning", strict: "critical" };
  assert.deepEqual(rp.levelRows(r).map((x) => x.severity), ["warning", "warning", "critical"]);
});

test("usageRows: each project separately with its own number of findings", () => {
  const rows = rp.usageRows(rule().applies_in);
  assert.deepEqual(rows.map((r) => [r.project, r.applicable, r.findings]), [["sample", true, 2], ["demo", true, 0]]);
});

test("usageRows: a project link points at that project's findings", () => {
  assert.equal(rp.usageRows(rule().applies_in)[0].href, "/p/sample/findings");
});

test("usageRows: a project where the rule does not apply says so", () => {
  const rows = rp.usageRows([{ project: "demo", applicable: false, findings: 0 }]);
  assert.equal(rows[0].applicable, false);
});

test("usageRows: no projects, no rows", () => {
  assert.deepEqual(rp.usageRows([]), []);
});

test("historyRows: the first version is 'added'; an unchanged hash is not a change, a different one is", () => {
  const rows = rp.historyRows([{ version: 1, sha: "a".repeat(40), hash: "h1" }, { version: 2, sha: "b".repeat(40), hash: "h1" },
    { version: 3, sha: "c".repeat(40), hash: "h2" }]);
  assert.deepEqual(rows.map((r) => r.changed), [false, false, true]);
  assert.deepEqual(rows.map((r) => r.version), [1, 2, 3]);
  assert.equal(rows[0].sha.length, 7);
});

test("historyRows: works on the real card", () => {
  assert.equal(rp.historyRows(rule().history).length, rule().history.length);
});

test("docRef: the file and the anchor of the `doc` field", () => {
  assert.deepEqual(rp.docRef("rules/06-TEST.md#TEST-004"), { file: "rules/06-TEST.md", anchor: "TEST-004" });
  assert.deepEqual(rp.docRef("rules/06-TEST.md"), { file: "rules/06-TEST.md", anchor: null });
  assert.equal(rp.docRef(null), null);
});

test("titleLine: the id and the area", () => {
  assert.equal(rp.titleLine(rule()), "TEST-004 · TEST");
});
