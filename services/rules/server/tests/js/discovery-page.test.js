"use strict";
/* pages/discovery.js (PLAN Task D9): the pure model of the Discovery page, on fixtures that are REAL answers of the service
   (gen_discovery_fixtures.py).  Texts are Ukrainian; the evidence (markers, paths) comes from the catalogue and the commit.
   Exports: markerLabel, evidenceRows, foundRows, levelModel, stackModel, changeSummary, historyRows, statusModel, effectText,
   triggerText, recountRequest / listRequest / detailRequest -> {url, method?, body?}. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const dp = page("discovery");
const detail = () => fixture("discovery/detail");
const history = () => fixture("discovery/history");

test("foundRows: five rows in the order type, approaches, process, facets, level", () => {
  const d = detail();
  const rows = dp.foundRows(d.proposal, d.evidence);
  assert.deepEqual(rows.map((r) => r.key), ["profile", "approaches", "process", "facets", "level"]);
  assert.deepEqual(rows[0].values, ["modular-monolith"]);
  assert.deepEqual(rows[1].values, ["ddd", "hexagonal"]);
  assert.deepEqual(rows[4].values, ["strict"]);
});

test("foundRows: the type row says how many markers held and lists the rivals with their score", () => {
  const d = detail();
  const row = dp.foundRows(d.proposal, d.evidence)[0];
  assert.match(row.why, /3\/3/);
  assert.ok(row.evidence.length >= 3, "one evidence row per marker");
  assert.ok(row.evidence.every((e) => typeof e.hit === "boolean" && typeof e.count === "number"));
  const rival = row.alternatives.find((a) => a.id === "microservices-ready");
  assert.ok(rival, "a profile with some markers met is shown as an alternative");
  assert.match(rival.score, /^\d+\/\d+$/);
});

test("foundRows: a fallback type says that nothing confirmed it", () => {
  const d = clone(detail());
  d.evidence.profile.fallback = true;
  assert.match(dp.foundRows(d.proposal, d.evidence)[0].why, /запасний/);
});

test("foundRows: facets show proposed and not proposed values, proposed first, with examples", () => {
  const d = detail();
  const facets = dp.foundRows(d.proposal, d.evidence).find((r) => r.key === "facets");
  assert.equal(facets.values.length, d.proposal.facets.length);
  const heads = facets.evidence.filter((e) => e.head);
  assert.equal(heads.length, d.evidence.entries.filter((e) => e.dimension === "facets").length);
  const firstNo = heads.findIndex((h) => /· ні/.test(h.marker));
  const lastYes = heads.map((h) => /запропоновано/.test(h.marker)).lastIndexOf(true);
  assert.ok(firstNo === -1 || lastYes < firstNo, "proposed values come before the others");
});

test("markerLabel: every kind of marker of the catalogue has words, a string is shown as it is", () => {
  assert.equal(dp.markerLabel("**/domain/"), "**/domain/");
  assert.match(dp.markerLabel({ path: "**/locales/*/", min_distinct: 2 }), /різних каталогів ≥ 2/);
  assert.match(dp.markerLabel({ path: ".claude/agents/*.md", min: 2 }), /файлів ≥ 2/);
  assert.equal(dp.markerLabel({ path: "x/y", min: 1 }), "x/y");
  assert.match(dp.markerLabel({ dep: ["react", "vue"], ecosystem: "npm" }), /react, vue \(npm\)/);
  assert.match(dp.markerLabel({ content: "getUserMedia", in: ["**/*.ts"], min_files: 2 }), /getUserMedia.*файлів ≥ 2/);
  assert.match(dp.markerLabel({ languages_min: 2 }), /мов у проєкті ≥ 2/);
  assert.match(dp.markerLabel({ authors_min: 3, commits: 200 }), /авторів ≥ 3.*200/);
  assert.match(dp.markerLabel({ registry: "graph" }), /graph/);
  assert.match(dp.markerLabel({ overlay: "worklog" }), /worklog/);
  assert.match(dp.markerLabel({ any: [1, 2, 3] }), /3/);
  assert.match(dp.markerLabel({ all: [1, 2] }), /2/);
});

test("evidenceRows: nested markers are indented one level and carry count, hit and examples", () => {
  const rows = dp.evidenceRows([{ marker: { any: ["a", "b"] }, hit: true, count: 2, examples: ["x", "y"],
    children: [{ marker: "a", hit: true, count: 1, examples: ["x"] }] }]);
  assert.deepEqual(rows.map((r) => r.depth), [0, 1]);
  assert.equal(rows[0].examples, "x, y");
  assert.equal(rows[1].marker, "a");
});

test("levelModel: the ladder lists the rules top to bottom and marks the one that held", () => {
  const m = dp.levelModel(detail().evidence.level);
  assert.equal(m.level, "strict");
  assert.equal(m.ladder[0].name, "strict");
  assert.equal(m.ladder[0].held, true);
  assert.equal(m.ladder[0].state, "виконується");
});

test("levelModel: the check x root table has one row per code root with the file and the closed-world result", () => {
  const m = dp.levelModel(detail().evidence.level);
  const arch = m.perRoot.find((c) => c.id === "arch-test");
  assert.ok(arch, "arch-test is per root");
  assert.ok(arch.rows.length >= 1);
  assert.ok(arch.rows.every((r) => typeof r.root === "string" && typeof r.file === "string" && typeof r.ok === "boolean"));
});

test("levelModel: a rule that did not hold carries the reason; a root without a check says so", () => {
  const level = clone(detail().evidence.level);
  level.rules = [{ level: "strict", held: false, all: [{ message: "arch-test: closed-world proof in 0 of 4 roots" }], any: [],
    failed: ["arch-test: closed-world proof in 0 of 4 roots"] }, { level: "baseline", held: true, all: [], any: [], failed: [] }];
  level.table = [{ check: "arch-test", kind: "arch-test", scope: "per-root", rows: [{ root: "api", files: [], file_count: 0, closed_world_lines: 0, closed_world: false }] }];
  const m = dp.levelModel(level);
  assert.equal(m.ladder[0].state, "не виконується");
  assert.match(m.ladder[0].why, /0 of 4 roots/);
  assert.equal(m.ladder[1].rule, "умов немає — рівень за замовчуванням");
  assert.equal(m.perRoot[0].rows[0].result, "перевірки немає");
  assert.equal(m.perRoot[0].rows[0].file, "—");
});

test("stackModel: languages with percent and roots with frameworks, versions and the lock-file line", () => {
  const m = dp.stackModel(detail().stack);
  assert.ok(m.langs.length >= 1);
  assert.match(m.langs[0].pct, /^\d+(\.\d)? %$/);
  assert.ok(m.roots.every((r) => Array.isArray(r.frameworks) && Array.isArray(r.sources)));
  assert.ok(m.langs[0].files >= m.langs[m.langs.length - 1].files, "biggest first");
});

test("stackModel: a framework without a lock file marks the root noLock", () => {
  const m = dp.stackModel({ languages: [], roots: [{ path: "f", languages: [{ language: "typescript", files: 3, share: 1 }],
    frameworks: [{ name: "next", version: "16.4.*", exact: false, source: "f/package.json (діапазон, без lock-файла)" }], manifests: [] }] });
  assert.equal(m.roots[0].noLock, true);
  assert.deepEqual(m.roots[0].frameworks, ["next 16.4.*"]);
  assert.equal(m.roots[0].files, 3);
});

test("changeSummary: the first proposal, no change, and each kind of change in words", () => {
  const a = { profile: "monolith", level: "standard", approaches: [], facets: ["ui"], dims: { process: ["spec-driven"] } };
  assert.match(dp.changeSummary(null, a), /^перша пропозиція: monolith · 1 фасет · standard$/);
  assert.equal(dp.changeSummary(a, clone(a)), "пропозиція та сама");
  const b = { profile: "modular-monolith", level: "strict", approaches: ["ddd"], facets: ["i18n"], dims: { process: ["agent-team"] } };
  const s = dp.changeSummary(a, b);
  assert.match(s, /тип monolith → modular-monolith/);
  assert.match(s, /суворість standard → strict/);
  assert.match(s, /підходи: \+ddd/);
  assert.match(s, /фасети: \+i18n −ui/);
  assert.match(s, /процес: agent-team/);
  assert.equal(dp.changeSummary(a, null), "—");
});

test("historyRows: newest first as given, each row says what changed against the previous OK record and what happened to the settings", () => {
  const rows = dp.historyRows(history().discoveries);
  assert.equal(rows.length, 2);
  assert.match(rows[1].what, /^перша пропозиція/);
  assert.equal(rows[1].effect, "записано як налаштування");
  assert.equal(rows[0].effect, "чекає власника");
  assert.match(rows[0].what, /фасети: \+i18n/);
  assert.equal(rows[0].trigger, "агент (MCP)");
  assert.match(rows[0].commit, /^[0-9a-f]{7,}$/);
});

test("historyRows: a failed record shows its error and skips records without a proposal when comparing", () => {
  const list = [
    { id: 3, status: "ok", commit: "c".repeat(40), finished_at: "t", trigger: "poll", effect: "applied", proposal: { profile: "p", level: "l", approaches: [], facets: ["a"], dims: {} } },
    { id: 2, status: "error", commit: null, finished_at: "t", trigger: "poll", effect: "failed", error: "git: branch missing", proposal: null },
    { id: 1, status: "ok", commit: "d".repeat(40), finished_at: "t", trigger: "start", effect: "written", proposal: { profile: "p", level: "l", approaches: [], facets: [], dims: {} } }];
  const rows = dp.historyRows(list);
  assert.equal(rows[1].what, "git: branch missing");
  assert.equal(rows[1].commit, "—");
  assert.equal(rows[1].effect, "помилка");
  assert.match(rows[0].what, /фасети: \+a/, "compared with record 1, not with the failed one");
});

test("effectText and triggerText: every value the service sends has words, an unknown one is shown as it is", () => {
  for (const e of ["written", "applied", "waits for the owner", "unchanged", "failed", "taken by the owner", "reset by the owner"]) {
    assert.notEqual(dp.effectText(e), e, e);
  }
  for (const t of ["start", "poll", "ingest", "catalogue", "mcp", "page"]) assert.notEqual(dp.triggerText(t), t, t);
  assert.equal(dp.effectText("something-new"), "something-new");
  assert.equal(dp.effectText(null), "—");
  assert.equal(dp.triggerText(undefined), "—");
});

test("statusModel: title, commit, trigger and effect of a record; an error is not 'completed'", () => {
  const d = detail();
  const ok = dp.statusModel(d);
  assert.match(ok.title, /^Discovery #\d+ · завершено$/);
  assert.equal(ok.ok, true);
  const bad = dp.statusModel({ ...clone(d), status: "error", error: "x" });
  assert.match(bad.title, /помилка/);
  assert.equal(bad.ok, false);
});

test("requests: recount is POST with an empty body, the list asks for 30, a record is by id", () => {
  assert.deepEqual(dp.recountRequest("sample"), { url: "/api/projects/sample/discoveries", method: "POST", body: {} });
  assert.equal(dp.listRequest("sample").url, "/api/projects/sample/discoveries?limit=30");
  assert.equal(dp.detailRequest("sample", 7).url, "/api/projects/sample/discoveries/7");
});

test("the page script has no way to write settings: it never builds an apply or reset request", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const src = fs.readFileSync(path.join(__dirname, "../../adapters/driving/static/pages/discovery.js"), "utf8");
  assert.doesNotMatch(src, /apply-discovery|reset-to-discovery|method: "PUT"|method: "DELETE"/);
});

// ---- Ukrainian text of notes and level conditions (a2e2ae7) -----------------------------------------------------------------
test("noteText: the known notes and patterns are Ukrainian, unknown technical text stays as it is", () => {
  assert.match(dp.noteText("no discovery data in catalogue: process and facets are not proposed, the level is the default"), /каталог не має даних discovery/);
  assert.equal(dp.noteText("blocked by unless: agent-team"), "заблоковано: agent-team");
  assert.equal(dp.noteText("no markers"), "у каталозі немає маркерів");
  assert.equal(dp.noteText("web/package.json: could not be parsed (ValueError)"), "web/package.json: файл не вдалося розібрати");
  assert.equal(dp.noteText("x/Cargo.lock: unknown manifest format 'cargo-lock'"), "x/Cargo.lock: невідомий формат маніфесту");
  assert.equal(dp.noteText("something technical"), "something technical");
  assert.equal(dp.noteText(null), "");
  assert.equal(dp.noteText(""), "");
});

test("noteText: every note of the real evidence has no English left over from the patterns above", () => {
  const entries = detail().evidence.entries;
  for (const e of entries) {
    const t = dp.noteText(e.note);
    assert.doesNotMatch(t, /^(blocked by unless|no markers)/);
  }
});

test("conditionText on the structured conditions of a REAL record: Ukrainian, built from fields, not from the English message", () => {
  const rules = detail().evidence.level.rules;
  const conds = rules.flatMap((r) => [...r.all, ...r.any]);
  assert.ok(conds.length > 0);
  for (const c of conds) {
    assert.ok(c.ok !== undefined, "the fixture really has the structured form");
    const text = dp.conditionText(c);
    assert.ok(text.startsWith(c.check + ": "), text);
    assert.doesNotMatch(text, /proof in|no files|not required|found$/, "the English message of the service is not used: " + text);
  }
  const archTest = conds.find((c) => c.check === "arch-test" && c.roots_every);
  assert.equal(dp.conditionText(archTest), `arch-test: замкнений світ у ${archTest.roots_with} з ${archTest.roots_total} коренів`);
});

test("conditionText: each shape of condition", () => {
  const base = { check: "arch-test", ok: true, skipped: false, closed_world: false, roots_every: false, when_facet: null, roots_total: 1, roots_with: 1 };
  assert.equal(dp.conditionText({ ...base, skipped: true, when_facet: "web-bundle", check: "build-graph" }), "build-graph: не потрібна, фасет web-bundle не запропоновано");
  assert.equal(dp.conditionText({ ...base, closed_world: true, roots_every: true, roots_total: 4, roots_with: 3, ok: false }), "arch-test: замкнений світ у 3 з 4 коренів");
  assert.equal(dp.conditionText({ ...base, roots_every: true, roots_total: 2, roots_with: 2 }), "arch-test: файли у 2 з 2 коренів");
  assert.equal(dp.conditionText({ ...base, closed_world: true, ok: true }), "arch-test: замкнений світ підтверджено");
  assert.equal(dp.conditionText({ ...base, closed_world: true, ok: false }), "arch-test: ознак замкненого світу немає");
  assert.equal(dp.conditionText({ ...base, roots_total: 3, roots_with: 1, ok: true }), "arch-test: файли у 1 з 3 коренів");
  assert.equal(dp.conditionText({ ...base, check: "gate-hooks", ok: true }), "gate-hooks: знайдено");
  assert.equal(dp.conditionText({ ...base, check: "gate-hooks", ok: false }), "gate-hooks: не знайдено");
});

test("conditionText: an older record without structure keeps the text it has", () => {
  assert.equal(dp.conditionText({ check: "arch-test", message: "arch-test: closed-world proof in 0 of 4 roots" }), "arch-test: closed-world proof in 0 of 4 roots");
});

test("levelModel: the ladder and the reasons are built from the structured conditions in Ukrainian", () => {
  const level = clone(detail().evidence.level);
  level.rules = [
    { level: "strict", held: false, all: [{ check: "arch-test", ok: false, skipped: false, closed_world: true, roots_every: true, roots_total: 4, roots_with: 0, when_facet: null },
      { check: "gate-hook-tests", ok: false, skipped: false, closed_world: false, roots_every: false, roots_total: 1, roots_with: 0, when_facet: null }], any: [], failed: [] },
    { level: "standard", held: true, all: [], any: [{ check: "gate-hooks", ok: true, skipped: false, closed_world: false, roots_every: false, roots_total: 1, roots_with: 1, when_facet: null }], failed: [] }];
  const m = dp.levelModel(level);
  assert.match(m.ladder[0].why, /arch-test: замкнений світ у 0 з 4 коренів/);
  assert.match(m.ladder[0].why, /gate-hook-tests: не знайдено/);
  assert.doesNotMatch(m.ladder[0].why, /closed-world|no files/);
  assert.match(m.ladder[1].rule, /gate-hooks: знайдено/);
});
