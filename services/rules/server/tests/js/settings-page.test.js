"use strict";
/* pages/settings.js (PLAN Task 17): the settings form.  Settings change ONLY here (DESIGN 1.2); every request the page
   makes is built by one of the *Request functions, so the contract with the JSON API lives in one place.
   Exports: draftOf(settings), toggleValue(list, value), payloadOf(draft), changeLines(saved, draft), isDirty(saved, draft),
            previewModel(preview, savedLevel, draftLevel), validateException(input), optionalRules(rules, overrides),
            exceptionRows(overrides), historyRows(history), deleteResultsAllowed(typed, key), dangerActions(),
            upgradeTarget(versions, currentId),
            saveRequest / previewRequest / addExceptionRequest / deleteExceptionRequest / deleteResultsRequest /
            upgradeRequest -> {url, method, body?}. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const st = page("settings");
const saved = () => fixture("settings");

test("draftOf: the editable part of the saved settings, process taken from dims", () => {
  const s = { profile: "modular-monolith", approaches: ["ddd"], facets: ["ui"], dims: { process: ["spec-driven"] },
    level: "strict", confirmed: true, catalogue_version: 1, overrides: [], history: [] };
  assert.deepEqual(st.draftOf(s), { profile: "modular-monolith", approaches: ["ddd"], facets: ["ui"],
    process: ["spec-driven"], level: "strict" });
});

test("draftOf: dims without a process is an empty process list", () => {
  assert.deepEqual(st.draftOf(saved()).process, []);
});

test("draftOf: the draft is a copy; changing it never touches the saved settings", () => {
  const s = saved();
  const d = st.draftOf(s);
  d.approaches.push("ddd");
  assert.deepEqual(s.approaches, []);
});

test("toggleValue: adds a missing value, removes a present one, keeps the list sorted and unique", () => {
  assert.deepEqual(st.toggleValue(["ui"], "server"), ["server", "ui"]);
  assert.deepEqual(st.toggleValue(["server", "ui"], "ui"), ["server"]);
  assert.deepEqual(st.toggleValue([], "ui"), ["ui"]);
});

test("toggleValue: does not mutate its input", () => {
  const list = ["ui"];
  st.toggleValue(list, "server");
  assert.deepEqual(list, ["ui"]);
});

test("payloadOf: exactly the body PUT settings and settings/preview accept", () => {
  assert.deepEqual(st.payloadOf({ profile: "modular-monolith", approaches: ["hexagonal", "ddd"], facets: ["ui", "server"],
    process: ["spec-driven", "agent-team"], level: "strict" }),
  { profile: "modular-monolith", approaches: ["ddd", "hexagonal"], facets: ["server", "ui"],
    dims: { process: ["agent-team", "spec-driven"] }, level: "strict" });
});

test("payloadOf: an empty selection still carries every required key", () => {
  assert.deepEqual(st.payloadOf({ profile: "none", approaches: [], facets: [], process: [], level: "standard" }),
    { profile: "none", approaches: [], facets: [], dims: { process: [] }, level: "standard" });
});

test("changeLines: only what differs, sets compared regardless of order", () => {
  const s = { ...saved(), profile: "none", approaches: ["ddd", "hexagonal"], facets: [], dims: {}, level: "standard" };
  const d = { profile: "monolith", approaches: ["hexagonal", "ddd"], facets: ["ui"], process: [], level: "strict" };
  const lines = st.changeLines(s, d);
  assert.deepEqual(lines.map((l) => l.field).sort(), ["facets", "level", "profile"]);
  assert.deepEqual(lines.find((l) => l.field === "level"), { field: "level", before: "standard", after: "strict" });
});

test("changeLines: no change, no lines, not dirty", () => {
  const d = st.draftOf(saved());
  assert.deepEqual(st.changeLines(saved(), d), []);
  assert.equal(st.isDirty(saved(), d), false);
});

test("isDirty: any change makes the form dirty (the 'N unsaved changes' line counts changeLines)", () => {
  const d = st.draftOf(saved());
  d.level = "baseline";
  assert.equal(st.isDirty(saved(), d), true);
  assert.equal(st.changeLines(saved(), d).length, 1);
});

test("previewModel: counts of added and removed rules and the critical ones", () => {
  const m = st.previewModel({ count: 75, added: ["A-1", "A-2"], removed: ["B-1"], critical: 1,
    critical_by_level: { baseline: 0, standard: 0, strict: 1 } }, "standard", "strict");
  assert.equal(m.count, 75);
  assert.equal(m.added, 2);
  assert.equal(m.removed, 1);
  assert.equal(m.critical, 1);
});

test("previewModel: how many critical come only from raising the level", () => {
  const p = { count: 1, added: [], removed: [], critical: 3, critical_by_level: { baseline: 0, standard: 1, strict: 3 } };
  assert.equal(st.previewModel(p, "standard", "strict").raisedByLevel, 2);
  assert.equal(st.previewModel(p, "strict", "standard").raisedByLevel, 0);
  assert.equal(st.previewModel(p, "standard", "standard").raisedByLevel, 0);
});

test("previewModel: works on the real preview answer", () => {
  const m = st.previewModel(fixture("preview"), "strict", "strict");
  assert.equal(m.count, fixture("preview").count);
  assert.equal(m.added, fixture("preview").added.length);
});

test("validateException: the reason is required for every action, enable included", () => {
  for (const action of ["enable", "disable"]) {
    const r = st.validateException({ ruleId: "SEC-008", action, reason: "   ", severity: null });
    assert.equal(r.ok, false);
    assert.equal(r.errors.reason, "required");
  }
});

test("validateException: a reason makes disable and enable valid", () => {
  assert.deepEqual(st.validateException({ ruleId: "TEST-018", action: "disable", reason: "legacy", severity: null }), { ok: true, errors: {} });
  assert.equal(st.validateException({ ruleId: "SEC-008", action: "enable", reason: "pinned on purpose", severity: null }).ok, true);
});

test("validateException: a severity override needs a known severity", () => {
  assert.equal(st.validateException({ ruleId: "TEST-018", action: "severity", reason: "x", severity: null }).errors.severity, "required");
  assert.equal(st.validateException({ ruleId: "TEST-018", action: "severity", reason: "x", severity: "fatal" }).errors.severity, "invalid");
  assert.equal(st.validateException({ ruleId: "TEST-018", action: "severity", reason: "x", severity: "critical" }).ok, true);
});

test("validateException: the rule id and the action are checked", () => {
  assert.equal(st.validateException({ ruleId: "", action: "disable", reason: "x", severity: null }).errors.ruleId, "required");
  assert.equal(st.validateException({ ruleId: "not an id", action: "disable", reason: "x", severity: null }).errors.ruleId, "invalid");
  assert.equal(st.validateException({ ruleId: "TEST-018", action: "delete", reason: "x", severity: null }).errors.action, "invalid");
});

test("optionalRules: an optional rule is offered, enabled only after an `enable` exception", () => {
  const rules = fixture("catalogue").rules;
  const off = st.optionalRules(rules, []);
  assert.deepEqual(off.map((r) => [r.id, r.enabled]), [["SEC-008", false]]);
  const on = st.optionalRules(rules, [{ id: 2, rule_id: "SEC-008", action: "enable" }]);
  assert.deepEqual(on.map((r) => [r.id, r.enabled]), [["SEC-008", true]]);
});

test("optionalRules: a `disable` exception does not count as enabled", () => {
  assert.equal(st.optionalRules(fixture("catalogue").rules, [{ id: 2, rule_id: "SEC-008", action: "disable" }])[0].enabled, false);
});

test("addExceptionRequest: enabling an optional rule creates an `enable` exception with the reason", () => {
  assert.deepEqual(st.addExceptionRequest("sample", { ruleId: "SEC-008", action: "enable", reason: "pinned", severity: null, paths: [] }),
    { url: "/api/projects/sample/overrides", method: "POST",
      body: { rule_id: "SEC-008", action: "enable", reason: "pinned", paths: [] } });
});

test("addExceptionRequest: a severity exception carries the severity", () => {
  assert.deepEqual(st.addExceptionRequest("sample", { ruleId: "TEST-018", action: "severity", reason: "r", severity: "note", paths: ["server/**"] }).body,
    { rule_id: "TEST-018", action: "severity", severity: "note", reason: "r", paths: ["server/**"] });
});

test("exceptionRows: each exception shows its rule, action, paths and the reason", () => {
  const rows = st.exceptionRows(fixture("settings").overrides);
  assert.equal(rows.length, 2);
  const disable = rows.find((r) => r.ruleId === "TEST-018");
  assert.equal(disable.action, "disable");
  assert.equal(disable.reason, "legacy suite is being replaced");
  assert.deepEqual(disable.paths, ["server/**"]);
  assert.equal(disable.id, fixture("settings").overrides.find((o) => o.rule_id === "TEST-018").id);
});

test("exceptionRows: no paths means the whole project; no review date stays null", () => {
  const row = st.exceptionRows(fixture("settings").overrides).find((r) => r.ruleId === "SEC-008");
  assert.deepEqual(row.paths, []);
  assert.equal(row.reviewBy, null);
});

test("exceptionRows: none is an empty list", () => {
  assert.deepEqual(st.exceptionRows([]), []);
});

test("historyRows: a change lists only the fields that differ, with before and after", () => {
  const rows = st.historyRows([{ kind: "settings", by: "owner", at: "2026-11-29T12:00:00+00:00",
    before: { profile: "none", approaches: [], facets: [], dims: {}, level: "standard", catalogue_version: 1 },
    after: { profile: "none", approaches: ["ddd"], facets: [], dims: {}, level: "strict", catalogue_version: 1 } }]);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].by, "owner");
  assert.equal(rows[0].at, "2026-11-29T12:00:00+00:00");
  assert.deepEqual(rows[0].changes.map((c) => c.field).sort(), ["approaches", "level"]);
  assert.deepEqual(rows[0].changes.find((c) => c.field === "level"), { field: "level", before: "standard", after: "strict" });
});

test("historyRows: the first save (catalogue version null -> 1) is a change of the catalogue version", () => {
  const rows = st.historyRows(fixture("settings").history);
  assert.ok(rows[0].changes.some((c) => c.field === "catalogue_version" && c.before === null && c.after === 1));
});

test("historyRows: newest first", () => {
  const h = [{ kind: "settings", by: "owner", at: "2026-11-27T10:00:00+00:00", before: { level: "a" }, after: { level: "b" } },
    { kind: "settings", by: "owner", at: "2026-11-29T10:00:00+00:00", before: { level: "b" }, after: { level: "c" } }];
  assert.deepEqual(st.historyRows(h).map((r) => r.at), ["2026-11-29T10:00:00+00:00", "2026-11-27T10:00:00+00:00"]);
});

test("historyRows: no history is an empty list", () => {
  assert.deepEqual(st.historyRows([]), []);
});

test("deleteResultsAllowed: only the exact project key confirms", () => {
  assert.equal(st.deleteResultsAllowed("sample", "sample"), true);
  assert.equal(st.deleteResultsAllowed("sample ", "sample"), false);
  assert.equal(st.deleteResultsAllowed("Sample", "sample"), false);
  assert.equal(st.deleteResultsAllowed("", "sample"), false);
  assert.equal(st.deleteResultsAllowed("demo", "sample"), false);
});

test("deleteResultsRequest: DELETE results with the key in `confirm`", () => {
  assert.deepEqual(st.deleteResultsRequest("sample"), { url: "/api/projects/sample/results", method: "DELETE", body: { confirm: "sample" } });
});

test("dangerActions: delete is live, reset-to-discovery is inactive with a hint until phase 2", () => {
  const acts = st.dangerActions();
  assert.deepEqual(acts.map((a) => a.id), ["delete-results", "reset-discovery"]);
  assert.equal(acts[0].enabled, true);
  assert.equal(acts[1].enabled, false);
  assert.ok(acts[1].hint && acts[1].hint.length > 5);
});

test("upgradeTarget: the newest version when the project is behind, nothing when it is current", () => {
  const versions = [{ id: 1, sha: "a".repeat(40) }, { id: 2, sha: "b".repeat(40) }];
  assert.equal(st.upgradeTarget(versions, 1).id, 2);
  assert.equal(st.upgradeTarget(versions, 2), null);
  assert.equal(st.upgradeTarget([], 1), null);
});

test("upgradeRequest: an explicit POST with the version id", () => {
  assert.deepEqual(st.upgradeRequest("sample", 2), { url: "/api/projects/sample/catalogue-upgrade", method: "POST", body: { version: 2 } });
});

test("saveRequest and previewRequest: PUT settings / POST settings/preview with the same payload", () => {
  const d = { profile: "none", approaches: [], facets: [], process: [], level: "standard" };
  assert.deepEqual(st.saveRequest("sample", d), { url: "/api/projects/sample/settings", method: "PUT", body: st.payloadOf(d) });
  assert.deepEqual(st.previewRequest("sample", d), { url: "/api/projects/sample/settings/preview", method: "POST", body: st.payloadOf(d) });
});

test("deleteExceptionRequest: DELETE of that exception id", () => {
  assert.deepEqual(st.deleteExceptionRequest("sample", 7), { url: "/api/projects/sample/overrides/7", method: "DELETE" });
});

test("no request builder ever points at the MCP endpoint (settings change only through the page API)", () => {
  const d = { profile: "none", approaches: [], facets: [], process: [], level: "standard" };
  const reqs = [st.saveRequest("p", d), st.previewRequest("p", d), st.deleteResultsRequest("p"), st.upgradeRequest("p", 1),
    st.deleteExceptionRequest("p", 1), st.addExceptionRequest("p", { ruleId: "A-1", action: "disable", reason: "r", paths: [] })];
  for (const r of reqs) assert.match(r.url, /^\/api\/projects\/p\//);
});

// ---- discovery on the settings page (PLAN Task D9) -------------------------------------------------------------------------
const settingsAuto = () => fixture("discovery/settings-auto");
const settingsPending = () => fixture("discovery/settings-pending");

test("autoNote: the line «installed by discovery on SHA» only when discovery owns the row", () => {
  const note = st.autoNote(settingsAuto());
  assert.equal(note.discoveryId, 1);
  assert.match(note.commit, /^[0-9a-f]{7,}$/);
  assert.ok(note.at);
  assert.equal(st.autoNote(settingsPending()), null, "the owner's row has no such line");
  assert.equal(st.autoNote({ set_by: "none", discovery: null }), null);
  assert.equal(st.autoNote({ set_by: "discovery", discovery: null }), null);
});

test("pendingModel: nothing pending is null", () => {
  assert.equal(st.pendingModel(null, settingsPending()), null);
});

test("pendingModel: base -> found -> yours per changed field, with the id the apply request will carry", () => {
  const s = settingsPending();
  const m = st.pendingModel(s.pending, s);
  assert.equal(m.discoveryId, s.pending.discovery_id);
  assert.equal(m.baseId, s.pending.base_discovery_id);
  const facets = m.rows.find((r) => r.field === "facets");
  assert.deepEqual(facets.added, ["i18n"]);
  assert.deepEqual(facets.removed, []);
  assert.ok(facets.mine.includes("containers"), "the owner's own value is shown in the third column");
  assert.equal(m.rows.find((r) => r.field === "profile"), undefined, "an unchanged field is not a row");
});

test("pendingModel: a level the owner lowered is kept when discovery moved it; a level only the owner moved is not a row", () => {
  const pending = { discovery_id: 5, commit: "c".repeat(40), base: { profile: "p", level: "standard", approaches: [], facets: [], dims: {} },
    found: { profile: "p", level: "strict", approaches: [], facets: [], dims: {} },
    current: { profile: "p", level: "baseline", approaches: [], facets: [], dims: {} } };
  const row = st.pendingModel(pending, pending.current).rows.find((r) => r.field === "level");
  assert.deepEqual([row.base, row.found, row.mine, row.keeps], ["standard", "strict", "baseline", true]);
  const same = { ...pending, found: { ...pending.found, level: "standard" } };
  assert.equal(st.pendingModel(same, same.current).rows.find((r) => r.field === "level"), undefined);
});

test("pendingModel: with no base the whole proposal is new", () => {
  const pending = { discovery_id: 2, commit: "c".repeat(40), base: null, found: { profile: "p", level: "strict", approaches: ["ddd"], facets: ["ui"], dims: { process: ["spec-driven"] } },
    current: { profile: "none", level: "standard", approaches: [], facets: [], dims: {} } };
  const m = st.pendingModel(pending, pending.current);
  assert.deepEqual(m.rows.map((r) => r.field).sort(), ["approaches", "facets", "level", "process", "profile"]);
  assert.equal(m.baseCommit, null);
});

test("applyDiscoveryRequest sends exactly the discovery_id the owner saw; resetDiscoveryRequest sends nothing", () => {
  assert.deepEqual(st.applyDiscoveryRequest("sample", 7), { url: "/api/projects/sample/settings/apply-discovery", method: "POST", body: { discovery_id: 7 } });
  assert.deepEqual(st.resetDiscoveryRequest("sample"), { url: "/api/projects/sample/settings/reset-to-discovery", method: "POST", body: {} });
});

test("dangerActions(hasDiscovery): the reset is active only with a record of discovery and says why otherwise", () => {
  const off = st.dangerActions(false).find((a) => a.id === "reset-discovery");
  const on = st.dangerActions(true).find((a) => a.id === "reset-discovery");
  assert.equal(off.enabled, false);
  assert.match(off.hint, /discovery відпрацює/);
  assert.equal(on.enabled, true);
  assert.match(on.hint, /Винятки лишаються/);
  assert.equal(st.dangerActions(false).find((a) => a.id === "delete-results").enabled, true);
});

test("the settings page no longer calls anything «not confirmed» or «(типово)»", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const dir = path.join(__dirname, "../../adapters/driving/static/pages");
  for (const f of ["settings.js", "main.js", "overview.js"]) {
    const src = fs.readFileSync(path.join(dir, f), "utf8");
    assert.doesNotMatch(src, /\(типово\)/, f);
    assert.doesNotMatch(src, /discovery не підтверджено/, f);
  }
});

// ---- readable history, value marks, the result column (a2e2ae7) -----------------------------------------------------------
test("readableChanges: a list becomes sorted added and removed chips, an unchanged list disappears", () => {
  const out = st.readableChanges([{ field: "facets", before: ["ui", "i18n"], after: ["ui", "worklog", "containers"] },
    { field: "approaches", before: ["ddd"], after: ["ddd"] }]);
  assert.deepEqual(out, [{ field: "facets", list: true, added: ["containers", "worklog"], removed: ["i18n"] }]);
});

test("readableChanges: a scalar is from -> to, an absent side is null", () => {
  assert.deepEqual(st.readableChanges([{ field: "level", before: "standard", after: "strict" }, { field: "profile", before: undefined, after: "monolith" }]),
    [{ field: "level", list: false, from: "standard", to: "strict" }, { field: "profile", list: false, from: null, to: "monolith" }]);
});

test("readableChanges: dims is opened per dimension and only changed dimensions are shown", () => {
  const out = st.readableChanges([{ field: "dims", before: { process: ["spec-driven"], team: ["a"] }, after: { process: ["spec-driven", "agent-team"], team: ["a"] } }]);
  assert.deepEqual(out, [{ field: "process", list: true, added: ["agent-team"], removed: [] }]);
});

test("readableChanges: the catalogue version stays a plain scalar (the «v1» form is made where it is shown)", () => {
  assert.deepEqual(st.readableChanges([{ field: "catalogue_version", before: 1, after: 2 }]), [{ field: "catalogue_version", list: false, from: 1, to: 2 }]);
  assert.deepEqual(st.readableChanges([{ field: "catalogue_version", before: null, after: 1 }]), [{ field: "catalogue_version", list: false, from: null, to: 1 }]);
});

test("readableChanges: nothing changed gives no parts", () => {
  assert.deepEqual(st.readableChanges([]), []);
  assert.deepEqual(st.readableChanges([{ field: "facets", before: [], after: [] }]), []);
});

test("valueMarks: while discovery owns the row every current value is «discovery»", () => {
  const m = st.valueMarks(settingsAuto());
  const s = settingsAuto();
  assert.equal(m.profile[s.profile], "discovery");
  assert.equal(m.level[s.level], "discovery");
  for (const f of s.facets) assert.equal(m.facets[f], "discovery");
  for (const a of s.approaches) assert.equal(m.approaches[a], "discovery");
  assert.deepEqual(Object.keys(m.profile), [s.profile]);
});

test("valueMarks: an owner's row with nothing pending has no marks", () => {
  const s = clone(settingsPending());
  s.pending = null;
  const m = st.valueMarks(s);
  for (const k of Object.keys(m)) assert.deepEqual(m[k], {}, k);
});

test("valueMarks on the real pending fixture: «own» for what the owner changed since the base, «propose» for the new facet", () => {
  const s = settingsPending();
  const m = st.valueMarks(s);
  assert.equal(m.facets.i18n, "propose");
  const dropped = s.pending.base.facets.filter((f) => !s.facets.includes(f));
  assert.ok(dropped.length > 0, "the owner dropped some of the facets discovery set");
  for (const f of dropped) assert.equal(m.facets[f], "own", f);
  assert.equal(m.level.standard, "own", "the owner lowered the level");
});

test("valueMarks: a value both changed by the owner and found by discovery is marked once, as the owner's", () => {
  const pending = { discovery_id: 3, base: { profile: "p", level: "standard", approaches: [], facets: ["ui"], dims: {} },
    found: { profile: "p", level: "strict", approaches: [], facets: ["ui", "i18n"], dims: {} } };
  const s = { set_by: "owner", profile: "p", level: "standard", approaches: [], facets: ["ui", "i18n"], dims: {}, pending };
  const m = st.valueMarks(s);
  assert.equal(m.facets.i18n, "own");
  assert.equal(m.level.strict, "propose");
  assert.equal(m.level.standard, undefined, "an unchanged level has no mark");
});

test("valueMarks: with no base every found value is a proposal and the owner's differing values are not marked own", () => {
  const pending = { discovery_id: 2, base: null, found: { profile: "modular-monolith", level: "strict", approaches: ["ddd"], facets: ["ui"], dims: { process: ["spec-driven"] } } };
  const s = { set_by: "owner", profile: "none", level: "standard", approaches: [], facets: [], dims: {}, pending };
  const m = st.valueMarks(s);
  assert.equal(m.profile["modular-monolith"], "propose");
  assert.equal(m.level.strict, "propose");
  assert.equal(m.approaches.ddd, "propose");
  assert.equal(m.process["spec-driven"], "propose");
  assert.equal(m.profile.none, undefined);
});

test("pendingModel rows[].result: lists keep the owner's values, add the found ones and drop the removed ones", () => {
  const pending = { discovery_id: 4, commit: "c".repeat(40), base: { profile: "p", level: "standard", approaches: ["ddd", "layered"], facets: ["ui"], dims: {} },
    found: { profile: "p", level: "standard", approaches: ["ddd"], facets: ["ui", "i18n"], dims: {} },
    current: { profile: "p", level: "standard", approaches: ["ddd", "layered", "hexagonal"], facets: ["ui", "containers"], dims: {} } };
  const rows = Object.fromEntries(st.pendingModel(pending, pending.current).rows.map((r) => [r.field, r]));
  assert.deepEqual(rows.facets.result, ["containers", "i18n", "ui"]);
  assert.deepEqual(rows.approaches.result, ["ddd", "hexagonal"], "layered removed by discovery, the owner's hexagonal stays");
});

test("pendingModel rows[].result: a scalar takes the found value when discovery changed it, and keeps the owner's otherwise", () => {
  const pending = { discovery_id: 4, commit: "c".repeat(40), base: { profile: "p", level: "standard", approaches: [], facets: [], dims: {} },
    found: { profile: "q", level: "strict", approaches: [], facets: [], dims: {} }, current: { profile: "p", level: "baseline", approaches: [], facets: [], dims: {} } };
  const rows = Object.fromEntries(st.pendingModel(pending, pending.current).rows.map((r) => [r.field, r]));
  assert.equal(rows.profile.result, "q");
  assert.equal(rows.level.result, "strict", "discovery changed it from the base, so the found value replaces the owner's");
});

test("pendingModel result on the real fixture equals what applying gives: the owner's facets plus the found one", () => {
  const s = settingsPending();
  const row = st.pendingModel(s.pending, s).rows.find((r) => r.field === "facets");
  assert.deepEqual(row.result, [...new Set([...s.facets, "i18n"])].sort());
});
