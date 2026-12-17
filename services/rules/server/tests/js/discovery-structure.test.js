"use strict";
/* pages/discovery.js and pages/settings.js, the blocks of phase 2B (PLAN Task B10, DESIGN 15.8), on fixtures that are REAL answers of
   the service (gen_structure_fixtures.py): the pure models and the text the pages show on a fake DOM.
   sample: planted violations, a graph that describes another commit, uses far above imports, a stack with two decisions, a host part.
   demo: the real mapping and guard reports, the graph does not answer, one baseline entry excepts one finding. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fixture, clone, page, STATIC } = require("./helpers.js");
const { renderPage, textOf, findAll, cleanup } = require("./render-harness.js");

const dp = page("discovery");
const ava = (name) => fixture("structure/sample-" + name);
const clk = (name) => fixture("structure/demo-" + name);

test.afterEach(() => { cleanup(); delete globalThis.window; });

// ---- the matrix -------------------------------------------------------------------------------------------------
test("matrixModel: a root is a square of directories with two numbers per cell and an empty cell where there is no edge", () => {
  const m = dp.matrixModel(ava("detail").structure.matrix, "server");
  assert.deepEqual(m.dirs, ["server/contexts/emotion", "server/contexts/live"]);
  const cell = (from, to) => m.rows.find((r) => r.name === from).cells.find((c) => c.to === to);
  assert.deepEqual([cell("server/contexts/emotion", "server/contexts/live").imports, cell("server/contexts/emotion", "server/contexts/live").uses], [1, 150]);
  assert.equal(cell("server/contexts/emotion", "server/contexts/emotion").empty, true);
  assert.equal(m.rows.every((r) => r.cells.length === m.dirs.length), true);
});

test("matrixModel: the cells of another root are not in this root", () => {
  assert.deepEqual(dp.matrixModel(ava("detail").structure.matrix, "web").dirs, []);
});

function cellsOf(...cells) {
  return { depth: 3, roots: ["server"], has_uses: true, cells: cells.map((c) => ({ from: "server/a", to: "server/b", root: "server", imports: 1, uses: 5, via_surface: 1, against: false, ...c })) };
}
const oneCell = (c) => dp.matrixModel(cellsOf(c), "server").pairs[0];

test("matrixModel: 'through public' needs every import on a surface and a larger weight, and never stands on a cell against the direction", () => {
  assert.equal(oneCell({}).viaPublic, true);  // 1 import, on a surface, 5 uses
  assert.equal(oneCell({ via_surface: 0 }).viaPublic, false);  // the import goes to a file that is not a surface
  assert.equal(oneCell({ imports: 3, via_surface: 2, uses: 50 }).viaPublic, false);  // only some of the imports
  assert.equal(oneCell({ uses: 1 }).viaPublic, false);  // no extra weight
  assert.equal(oneCell({ imports: 0, via_surface: 0, uses: 7 }).viaPublic, false);  // weight alone is not a proof of anything
  assert.equal(oneCell({ against: true }).viaPublic, false);  // against the direction: never excused as a re-export
  assert.equal(oneCell({ against: true }).against, true);
});

test("matrixModel: the old 10x heuristic is gone: a huge weight on a non-surface import is no re-export", () => {
  assert.equal(oneCell({ via_surface: 0, uses: 5000 }).viaPublic, false);
  assert.equal(dp.matrixModel(cellsOf({ via_surface: 0, uses: 5000 }), "server").hasViaPublic, false);
});

test("matrixModel: an import excepted by a guard of the project is counted on the cell and announced", () => {
  const m = dp.matrixModel(cellsOf({ excepted: 2, imports: 2, via_surface: 0 }), "server");
  assert.equal(m.pairs[0].excepted, 2);
  assert.equal(m.hasExcepted, true);
  assert.equal(dp.matrixModel(cellsOf({}), "server").hasExcepted, false);
});

test("matrixModel: a cell against the direction of the layers is in the list of the edges against, with both numbers", () => {
  const matrix = clone(ava("detail").structure.matrix);
  matrix.cells.forEach((c) => { c.against = false; });
  matrix.cells[0].against = true;
  const m = dp.matrixModel(matrix, "server");
  assert.equal(m.against.length, 1);
  assert.equal(m.against[0].imports, matrix.cells[0].imports);
  assert.equal(m.against[0].uses, matrix.cells[0].uses);
  const flagged = m.rows.flatMap((r) => r.cells).filter((c) => c.against);
  assert.equal(flagged.length, 1);  // the square marks the cell itself too, not only the list
  assert.deepEqual(dp.rootTabs(matrix).find((t) => t.name === "server"), { name: "server", against: 1 });
});

test("matrixModel and rootTabs: no cells and no matrix do not throw", () => {
  assert.deepEqual(dp.matrixModel({ cells: [] }, "x").dirs, []);
  assert.deepEqual(dp.matrixModel(null, "x").pairs, []);
  assert.deepEqual(dp.rootTabs(null), []);
});

test("rootTabs: a tab per root of the matrix, in the order of the service", () => {
  assert.deepEqual(dp.rootTabs(ava("detail").structure.matrix).map((t) => t.name), ["server", "web"]);
  assert.deepEqual(dp.rootTabs(clk("detail").structure.matrix).map((t) => t.name), ["api", "frontend", "gateway"]);
});

// ---- the graph describes another commit --------------------------------------------------------------------------
test("graphWarning: a graph of another commit says both short SHAs and that only uses are affected", () => {
  const d = ava("detail");
  const w = dp.graphWarning(d.structure, d.commit);
  assert.equal(w.title, "Граф описує інший коміт");
  assert.match(w.text, /aaaaaaa/);
  assert.ok(w.text.includes(d.commit.slice(0, 7)), w.text);
  assert.match(w.text, /лише uses/);
});

test("graphWarning: unavailable, truncated and a clean graph", () => {
  const d = clone(ava("detail"));
  d.structure.graph_status = "unavailable";
  assert.equal(dp.graphWarning(d.structure, d.commit).title, "Граф недоступний");
  d.structure.graph_status = "truncated";
  assert.match(dp.graphWarning(d.structure, d.commit).title, /обрізано/);
  d.structure.graph_status = "ok";
  d.structure.mismatch = false;
  assert.equal(dp.graphWarning(d.structure, d.commit), null);
  assert.equal(dp.graphWarning(null, d.commit), null);
});

test("graphWarning: weights kept from an earlier count are called stale with the commit they describe and the reason", () => {
  const d = clone(ava("detail"));
  d.structure.graph_status = "unavailable";
  d.structure.graph_kept = true;
  d.structure.graph_reason = "unreachable: cannot connect";
  const w = dp.graphWarning(d.structure, d.commit);
  assert.match(w.title, /uses застарілі/);
  assert.match(w.text, /aaaaaaa/);
  assert.match(w.text, /unreachable: cannot connect/);
  d.structure.graph_kept = false;
  assert.equal(dp.graphWarning(d.structure, d.commit).title, "Граф недоступний");
  assert.match(dp.graphWarning(d.structure, d.commit).text, /Причина: unreachable/);
});

test("page: a graph that failed shows the classified reason of its failure, with or without weights kept", async () => {
  for (const kept of [false, true]) {
    const d = clone(ava("detail"));
    d.structure.graph_status = "unavailable";
    d.structure.graph_kept = kept;
    d.structure.graph_reason = "timeout: the graph did not answer within 60 s";
    const text = textOf(await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { detail: d }) }));
    assert.match(text, /timeout: the graph did not answer within 60 s/, `kept=`);
    assert.match(text, kept ? /uses застарілі/ : /Граф недоступний/);
  }
});

test("page sample: the notes that name a cut of findings are shown under the matrix", async () => {
  const d = clone(ava("detail"));
  d.structure.detail.notes = ["ARCH-003: 310 findings, only the first 300 went into the run"];
  const text = textOf(await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { detail: d }) }));
  assert.match(text, /Обрізано: ARCH-003: 310 findings, only the first 300/);
});

test("structurePills: a mismatch is a warning, an unavailable graph too; no structure yet says so", () => {
  const d = clone(ava("detail"));
  assert.equal(dp.structurePills(d.structure).graph.cls, "badge-wa");
  d.structure.mismatch = false;
  assert.equal(dp.structurePills(d.structure).graph.cls, "badge-ok");
  assert.match(dp.structurePills(null).graph.text, /ще не пораховано/);
  assert.equal(dp.structurePills(clk("detail").structure).graph.text, "граф недоступний");
});

// ---- not evaluated -----------------------------------------------------------------------------------------------
test("notEvaluatedModel: the unchecked rules of the machine kind are listed (at most 20) and the rest is counted", () => {
  const d = ava("detail");
  const m = dp.notEvaluatedModel(d.structure, ava("summary").coverage);
  assert.ok(m.n > 0);
  assert.equal(m.rows.length, Math.min(20, m.n));
  assert.equal(m.shown, m.rows.length);
  assert.ok(m.rows.every((r) => /^[A-Z]+-\d+$/.test(r.id)));
});

test("notEvaluatedModel: an evaluated rule, a human-only rule and a rule another suite checks are never in the list", () => {
  const d = ava("detail");
  const m = dp.notEvaluatedModel(d.structure, ava("summary").coverage);
  const ids = m.rows.map((r) => r.id);
  assert.ok(!ids.includes("ARCH-003"));
  const human = d.structure.not_evaluated.filter((r) => r.human_only).map((r) => r.rule_id);
  assert.ok(human.length > 0);
  assert.ok(ids.every((id) => !human.includes(id)));
  assert.equal(m.human, human.length);
  const checked = clone(ava("summary").coverage);
  checked.rules.push({ rule_id: m.rows[0].id, state: "passed", checked_by: ["unit"] });
  assert.ok(!dp.notEvaluatedModel(d.structure, checked).rows.map((r) => r.id).includes(m.rows[0].id));
});

test("notEvaluatedModel: a rule evaluated partially is listed apart with what was done and what was not", () => {
  const m = dp.notEvaluatedModel(ava("detail").structure, ava("summary").coverage);
  assert.equal(m.partial.length, 1);
  assert.equal(m.partial[0].id, "ARCH-009");
  assert.match(m.partial[0].done, /public/);
  assert.match(m.partial[0].left, /карта стрілок/);
});

test("notEvaluatedModel: a not-applicable rule has its reason and is never counted as done", () => {
  const m = dp.notEvaluatedModel(clk("detail").structure, clk("summary").coverage);
  assert.deepEqual(m.notApplicable.map((r) => r.id), ["ARCH-009", "ARCH-010"]);
  assert.ok(m.notApplicable.every((r) => /contexts/.test(r.why)));
});

test("notEvaluatedModel: no structure gives an empty model", () => {
  const m = dp.notEvaluatedModel(null, null);
  assert.deepEqual([m.n, m.rows, m.partial, m.notApplicable], [0, [], [], []]);
});

// ---- what is already used ----------------------------------------------------------------------------------------
test("coverageModel: PLAN numbers for Demo are 4 contracts, 3 depguard lists, 2 packages and 12 Semgrep rules, counted from the guard files", () => {
  const m = dp.coverageModel(clk("summary"), clk("detail").structure);
  const by = Object.fromEntries(m.guards.map((g) => [g.tool, g]));
  assert.deepEqual([by["import-linter"].n, by["import-linter"].unit], ["4", "контракти"]);
  assert.deepEqual([by["golangci-lint"].n, by["golangci-lint"].unit], ["3", "списки deny"]);
  assert.deepEqual([by["dependency-cruiser"].n, by["dependency-cruiser"].unit], ["2", "пакети"]);
  assert.deepEqual([by.semgrep.n, by.semgrep.unit], ["12", "правила"]);
  assert.match(by.semgrep.detail, /10 ERROR/);
  assert.equal(m.tiles[0].n, 4);
});

test("coverageModel: a number the guard files do not give is a dash with the reason, never a zero", () => {
  const d = clone(clk("detail").structure);
  d.guards.find((g) => g.tool === "golangci-lint").n = null;
  const g = dp.coverageModel(clk("summary"), d).guards.find((x) => x.tool === "golangci-lint");
  assert.equal(g.n, "—");
  assert.ok(g.reason);
});

test("coverageModel: without structure.guards the numbers fall back to the reports, and a SARIF suite shows a dash", () => {
  const m = dp.coverageModel(clk("summary"), { evaluators: [] });
  const by = Object.fromEntries(m.guards.map((g) => [g.suite, g.n]));
  assert.equal(by["py-architecture"], "4");
  assert.equal(by["go-architecture"], "—");
});

test("coverageModel: the evaluators of discovery count the evaluated and the partial ones; a host rule is not counted as evaluated", () => {
  const m = dp.coverageModel(ava("summary"), ava("detail").structure);
  const tile = m.tiles.find((t) => t.k === "Оцінювачі discovery");
  const states = ava("detail").structure.evaluators.filter((e) => e.state === "evaluated" || e.state === "partial").length;
  assert.equal(tile.n, states);
  const row = m.rows.find((r) => r.id === "ARCH-004");
  assert.match(row.ev, /на хості/);
  assert.doesNotMatch(row.ev, /оцінено$/);
});

test("coverageModel: the table says by what each architecture rule is checked and a dash where nothing but discovery does", () => {
  const m = dp.coverageModel(clk("summary"), clk("detail").structure);
  const arch3 = m.rows.find((r) => r.id === "ARCH-003");
  assert.match(arch3.by, /py-architecture/);
  assert.match(arch3.ev, /напрям шарів · оцінено/);
  assert.equal(m.rows.find((r) => r.id === "ARCH-002").by, "—");
});

test("coverageModel: the tile 'nothing' is the number of rules with no machine check, from the coverage of the service", () => {
  const s = clk("summary");
  assert.equal(dp.coverageModel(s, clk("detail").structure).tiles[3].n, s.coverage.totals.not_checked);
});

// ---- problems and recommendations -------------------------------------------------------------------------------
test("problemsModel: the findings of the evaluators by rule with place and line, and the recommendations in words", () => {
  const m = dp.problemsModel(ava("detail").structure, [ava("run-structure"), ava("run-semgrep")]);
  const arch3 = m.rules.find((r) => r.id === "ARCH-003");
  assert.equal(arch3.total, 2);
  assert.ok(arch3.shown.some((f) => f.where === "server/contexts/live/domain/a.py:1"));
  assert.match(arch3.evaluator, /напрям шарів/);
  assert.ok(m.recs.length > 0);
  assert.ok(m.recs.every((r) => ["виправити", "додати перевірку", "відповідності", "підтвердити стек"].includes(r.kind)));
  assert.equal(m.recs[0].kind, "виправити");
});

test("problemsModel: only the first 20 places of a rule are shown and the rest is counted", () => {
  const run = { findings: Array.from({ length: 25 }, (_, i) => ({ rule_id: "ARCH-003", path: "a/f" + i + ".py", line: i + 1, message: "m", severity: "critical" })) };
  const m = dp.problemsModel(ava("detail").structure, [run]);
  assert.deepEqual([m.rules[0].total, m.rules[0].shown.length, m.rules[0].more], [25, 20, 5]);
});

test("problemsModel: an excepted finding and a finding outside the profile are not a problem", () => {
  const run = { findings: [{ rule_id: "ARCH-003", path: "a.py", message: "m", excepted_source: "guards/x.json" }, { rule_id: "ARCH-003", path: "b.py", message: "m", outside_profile: true }] };
  assert.equal(dp.problemsModel(ava("detail").structure, [run]).total, 0);
});

test("problemsModel: the page offers no accept or reject (that is phase 3)", () => {
  assert.doesNotMatch(JSON.stringify(dp.problemsModel(ava("detail").structure, [ava("run-structure")])), /прийн|відхил|accept|reject/i);
});

// ---- the host part -----------------------------------------------------------------------------------------------
test("hostModel: no host part says what runs there and gives the command with the project", () => {
  const m = dp.hostModel(clk("detail").structure, "demo");
  assert.equal(m.state, "none");
  assert.equal(m.cmd, "services/rules/discover.sh --project demo");
  assert.match(m.text, /ARCH-004 і ARCH-006/);
  assert.equal(m.pill.cls, "badge-no");
});

test("hostModel: a done host part brings the number of runs, the tools and the duration", () => {
  const m = dp.hostModel(ava("detail").structure, "sample");
  assert.equal(m.state, "done");
  const rows = Object.fromEntries(m.rows.map((r) => [r.k, r.v]));
  assert.deepEqual([rows["прогонів"], rows["інструменти"], rows["тривалість"]], ["2", "semgrep 1.183.0", "4321 мс"]);
});

test("hostModel: a host part that is not ok is partial and says what to do", () => {
  const d = clone(ava("detail"));
  d.structure.host.status = "partial";
  const m = dp.hostModel(d.structure, "sample");
  assert.equal(m.state, "partial");
  assert.match(m.text, /перезапустіть/);
});

// ---- the stack decisions -----------------------------------------------------------------------------------------
test("stackComponents: every component has the state of the owner's decision, the reason and the key root:ecosystem:name", () => {
  const d = ava("detail");
  const comps = dp.stackComponents(d.stack, d.stack_decisions);
  const by = Object.fromEntries(comps.map((c) => [c.key, c]));
  assert.equal(by["web:npm:react"].state, "confirmed");
  assert.equal(by["web:npm:vite"].state, "rejected");
  assert.equal(by["web:npm:vite"].reason, "a dev tool, not a framework of the product");
  assert.equal(by["server:pypi:fastapi"].state, "open");
  assert.deepEqual(dp.stackSummary(comps), { ok: 1, bad: 1, open: 1 });
});

test("decisionRequest: the key travels with its colons, a reason only when there is one", () => {
  assert.deepEqual(dp.decisionRequest("sample", "web:npm:react", "confirmed"),
    { url: "/api/projects/sample/stack/web:npm:react/decision", method: "POST", body: { status: "confirmed" } });
  assert.deepEqual(dp.decisionRequest("sample", "web:npm:vite", "rejected", "why").body, { status: "rejected", reason: "why" });
  assert.equal(dp.decisionRequest("sample", "web:npm:@types/react", "confirmed").url, "/api/projects/sample/stack/web:npm:%40types/react/decision");  // the server decodes the path
});

// ---- the page on a fake DOM --------------------------------------------------------------------------------------
function routes(who, { owner = false, detail } = {}) {
  const d = detail || fixture(`structure/${who}-detail`);
  const project = who === "sample" ? "sample" : "demo";
  const runId = d.structure ? d.structure.run_id : 0;
  const runs = who === "sample" ? { [runId]: ava("run-structure"), 2: ava("run-semgrep") } : { [runId]: clk("run-structure") };
  const out = {
    [`GET /api/projects/${project}/discoveries`]: fixture(`structure/${who}-history`),
    [`GET /api/projects/${project}/discoveries/${d.id}`]: d,
    [`GET /api/projects/${project}/summary`]: fixture(`structure/${who}-summary`),
    "GET /api/session": { owner },
  };
  Object.entries(runs).forEach(([id, run]) => { out[`GET /api/projects/${project}/runs/${id}`] = run; });
  return out;
}

const buttons = (app) => findAll(app, (n) => n.name === "button");
const buttonByText = (app, text) => buttons(app).filter((b) => textOf(b) === text);

test("page sample: the structure block, the matrix, the warning, the coverage and the host part are on the page", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample") });
  const text = textOf(app);
  assert.match(text, /Структура — тека → тека/);
  assert.match(text, /Граф описує інший коміт/);
  assert.match(text, /Що вже використано/);
  assert.match(text, /Не оцінено · \d+/);
  assert.match(text, /Оцінено частково · 1/);
  assert.match(text, /хост-частина є/i);
  assert.match(text, /Стек — підтвердження/);
  assert.doesNotMatch(text, /з'явиться у фазі 2B/);
});

test("page sample: a cell of the matrix names both numbers in its label, and a narrow list of edges stands next to it", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample") });
  const labels = findAll(app, (n) => n.name === "td").map((n) => n.getAttribute("aria-label")).filter(Boolean);
  assert.ok(labels.includes("server/contexts/emotion → server/contexts/live: imports 1, uses 150"), labels.join("\n"));
  assert.ok(labels.some((l) => /немає ребер/.test(l)));
  assert.match(textOf(app), /Ребра проти напряму · server · 1/);  // the planted domain -> driven import: the diagonal cell of the context
  assert.match(textOf(app), /server\/contexts\/live → server\/contexts\/live imports 2/);
  assert.match(textOf(app), /Усі пари тек · 3/);
});

test("page sample: a cell against the direction of the layers is marked in the square and named in its label", async () => {
  const d = clone(ava("detail"));
  d.structure.matrix.cells.forEach((c) => { c.against = false; });
  d.structure.matrix.cells[0].against = true;
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { detail: d }) });
  const marked = findAll(app, (n) => n.name === "td" && /mx-against/.test(n.getAttribute("class") || ""));
  assert.equal(marked.length, 1);
  assert.match(marked[0].getAttribute("aria-label"), /проти напряму шарів/);
  assert.match(textOf(app), /Ребра проти напряму · server · 1/);
  assert.match(textOf(app), /1 проти напряму/);  // the tab
});

test("page sample: the marks п (through public) and в (guard exception) are on the cells and explained, and п is never on a cell against", async () => {
  const d = clone(ava("detail"));
  const m = d.structure.matrix;
  m.cells = [
    { from: "server/contexts/a", to: "server/contexts/b", root: "server", imports: 1, uses: 9, via_surface: 1, against: false },
    { from: "server/contexts/b", to: "server/contexts/a", root: "server", imports: 1, uses: 9, via_surface: 1, against: true },
    { from: "server/contexts/a", to: "server/contexts/a", root: "server", imports: 2, uses: 0, via_surface: 0, against: false, excepted: 2 },
  ];
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { detail: d }) });
  const cells = findAll(app, (n) => n.name === "td" && /mx-cell/.test(n.getAttribute("class") || "") && !/mx-empty/.test(n.getAttribute("class") || ""));
  const byLabel = Object.fromEntries(cells.map((c) => [c.getAttribute("aria-label"), textOf(c)]));
  assert.match(byLabel["server/contexts/a → server/contexts/b: imports 1, uses 9"], / п/);
  const against = Object.entries(byLabel).find(([l]) => /проти напряму шарів/.test(l));
  assert.ok(against);
  assert.doesNotMatch(against[1], / п/);
  assert.match(Object.values(byLabel).join("|"), / в/);
  const text = textOf(app);
  assert.match(text, /п — через public, не порушення/);
  assert.match(text, /в — виняток сторожа проєкту/);
});

test("page sample: the problems show the first places and no accept or reject", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample") });
  const text = textOf(app);
  assert.match(text, /server\/contexts\/live\/domain\/a\.py:1/);
  assert.doesNotMatch(text, /Прийняти|Відхилити/);
});

test("page sample: an agent (no owner session) cannot confirm or reject a component", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { owner: false }) });
  assert.equal(buttonByText(app, "Підтвердити").length, 0);
  assert.equal(buttons(app).filter((b) => /Позначити хибним/.test(textOf(b))).length, 0);
  assert.match(textOf(app), /Підтверджує й позначає хибним лише власник/);
});

test("page sample: the owner sees the buttons only for the component without a decision", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: routes("sample", { owner: true }) });
  assert.equal(buttonByText(app, "Підтвердити").length, 1);  // fastapi; react is confirmed, vite is rejected
  assert.equal(buttons(app).filter((b) => /^Позначити хибним…$/.test(textOf(b))).length, 1);
  assert.match(textOf(app), /підтверджено 1.*хибні 1.*без рішення 1/);
});

test("page sample: confirming sends one POST with the key of the component", async () => {
  const sent = [];
  const r = routes("sample", { owner: true });
  r["POST /api/projects/sample/stack/server:pypi:fastapi/decision"] = (url, init) => { sent.push([url, JSON.parse(init.body)]); return { ok: true }; };
  globalThis.window = { location: { reload() {} } };
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: r });
  buttonByText(app, "Підтвердити")[0].click();
  for (let i = 0; i < 20; i += 1) await new Promise((res) => setImmediate(res));
  assert.deepEqual(sent, [["/api/projects/sample/stack/server:pypi:fastapi/decision", { status: "confirmed" }]]);
});

test("page sample: marking a component wrong without a reason sends nothing and asks for the reason", async () => {
  const sent = [];
  const r = routes("sample", { owner: true });
  r["POST /api/projects/sample/stack/server:pypi:fastapi/decision"] = (url, init) => { sent.push(init.body); return { ok: true }; };
  globalThis.window = { location: { reload() {} } };
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: r });
  buttons(app).find((b) => /^Позначити хибним…$/.test(textOf(b))).click();
  const submit = buttons(app).find((b) => textOf(b) === "Позначити хибним");
  assert.ok(submit, "the reason form opens");
  findAll(app, (n) => n.name === "textarea")[0].value = "";  // a browser textarea is empty, the fake one has no value yet
  submit.click();
  for (let i = 0; i < 20; i += 1) await new Promise((res) => setImmediate(res));
  assert.deepEqual(sent, []);
  assert.match(textOf(app), /Вкажіть причину/);
  const why = findAll(app, (n) => n.name === "textarea")[0];
  assert.equal(why.getAttribute("aria-required"), "true");
  assert.equal(why.getAttribute("aria-invalid"), "true");
});

test("page sample: a reason is sent with the rejection", async () => {
  const sent = [];
  const r = routes("sample", { owner: true });
  r["POST /api/projects/sample/stack/server:pypi:fastapi/decision"] = (url, init) => { sent.push(JSON.parse(init.body)); return { ok: true }; };
  globalThis.window = { location: { reload() {} } };
  const app = await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: r });
  buttons(app).find((b) => /^Позначити хибним…$/.test(textOf(b))).click();
  const why = findAll(app, (n) => n.name === "textarea")[0];
  why.value = "  not a framework  ";
  buttons(app).find((b) => textOf(b) === "Позначити хибним").click();
  for (let i = 0; i < 20; i += 1) await new Promise((res) => setImmediate(res));
  assert.deepEqual(sent, [{ status: "rejected", reason: "not a framework" }]);
});

test("page demo: no graph says so, the matrix has the roots as tabs, the excepted finding is a line of its own", async () => {
  const app = await renderPage("discovery", { attrs: { "data-project": "demo" }, routes: routes("demo") });
  const text = textOf(app);
  assert.match(text, /Граф недоступний/);
  assert.match(text, /Матриця лише з імпортів коміту/);
  assert.match(text, /Винятки інструментів: 1/);
  assert.match(text, /хост-частин(а|и) немає|Результату для цього коміту ще немає/);
  assert.match(text, /services\/rules\/discover\.sh --project demo/);
  const tabs = findAll(app, (n) => n.name === "button" && n.getAttribute("role") === "tab").map((n) => textOf(n));
  assert.deepEqual(tabs, ["api", "frontend", "gateway"]);
});

test("page demo: the guards of the overlay and their numbers are on the page", async () => {
  const text = textOf(await renderPage("discovery", { attrs: { "data-project": "demo" }, routes: routes("demo") }));
  assert.match(text, /import-linter.*4 контракти/);
  assert.match(text, /golangci-lint.*3 списки deny/);
  assert.match(text, /dependency-cruiser.*2 пакети/);
  assert.match(text, /semgrep.*12 правила/);
});

test("page demo: a rule that is not applicable is listed with its reason, not hidden and not counted done", async () => {
  const text = textOf(await renderPage("discovery", { attrs: { "data-project": "demo" }, routes: routes("demo") }));
  assert.match(text, /ARCH-010/);
  assert.match(text, /не застосовне/i);
});

test("page: a discovery without a structure shows the old page without a hint of phase 2B", async () => {
  const d = clone(ava("detail"));
  d.structure = null;
  const r = routes("sample", { detail: d });
  const text = textOf(await renderPage("discovery", { attrs: { "data-project": "sample" }, routes: r }));
  assert.doesNotMatch(text, /з'явиться у фазі 2B/);
  assert.doesNotMatch(text, /Структура — тека/);
});

test("the page script never says 'will appear in phase 2B'", () => {
  for (const f of ["discovery.js", "settings.js", "overview.js"]) {
    assert.doesNotMatch(fs.readFileSync(path.join(STATIC, "pages", f), "utf8"), /з'явиться у фазі 2B/, f);
  }
});

// ---- Settings: the tool exceptions -------------------------------------------------------------------------------
const settingsRoutes = (project, projectInfo) => {
  const s = clone(fixture("settings"));
  return {
    [`GET /api/projects/${project}/settings`]: s, "GET /api/catalogue": fixture("catalogue"), "GET /api/session": { owner: true },
    [`GET /api/projects/${project}`]: projectInfo,
  };
};

test("toolExceptionSets: a set with its file, reason and lines; the rest is counted", () => {
  const sets = dp && require(path.join(STATIC, "pages", "settings.js")).toolExceptionSets(clk("project").tool_exceptions);
  const by = Object.fromEntries(sets.map((s) => [s.set, s]));
  assert.equal(by["ts-frontend"].count, 1);
  assert.equal(by["ts-worker"].empty, true);
  assert.equal(by["py-architecture"].count, 8);
  assert.equal(by["py-architecture"].more, 0);
  assert.equal(by["py-architecture"].reason, "відомий виняток 12.11.2026");
  assert.deepEqual(require(path.join(STATIC, "pages", "settings.js")).toolExceptionSets(null), []);
});

test("Settings demo: the group 'tool exceptions' is read only and shows the files, the reason and the count", async () => {
  const app = await renderPage("settings", { attrs: { "data-project": "demo" }, routes: settingsRoutes("demo", clk("project")) });
  const text = textOf(app);
  assert.match(text, /Винятки інструментів · 9/);
  assert.match(text, /лише читання/);
  assert.match(text, /guards\/ts\/known-violations-frontend\.json/);
  assert.match(text, /причина: «відомий виняток 12\.11\.2026»/);
  assert.match(text, /Список порожній: виключати нічого/);
  assert.match(text, /Це не винятки власника/);
  const sets = findAll(app, (n) => n.name === "article" && /Набір/.test(n.getAttribute("aria-label") || ""));
  assert.equal(sets.length, 3);
  for (const s of sets) assert.equal(findAll(s, (n) => ["button", "input", "textarea", "select"].includes(n.name)).length, 0, "no control inside a set");
});

test("Settings demo: a file of exceptions that cannot be read is shown as an error of that set", async () => {
  const info = clone(clk("project"));
  info.tool_exceptions[1].error = "guards/ts/known-violations-frontend.json: cannot be read (FileNotFoundError)";
  info.tool_exceptions[1].entries = [];
  const text = textOf(await renderPage("settings", { attrs: { "data-project": "demo" }, routes: settingsRoutes("demo", info) }));
  assert.match(text, /Файл винятків недоступний/);
});

test("Settings sample: a mapping with no exceptions says there are none", async () => {
  const info = clone(clk("project"));
  info.tool_exceptions = [];
  const text = textOf(await renderPage("settings", { attrs: { "data-project": "sample" }, routes: settingsRoutes("sample", info) }));
  assert.match(text, /Винятки інструментів · 0/);
  assert.match(text, /жоден набір не має поля exceptions/);
});

test("Settings: the page still opens when the project answer fails (the exceptions are an addition, not a condition)", async () => {
  const r = settingsRoutes("sample", {});
  delete r["GET /api/projects/sample"];
  const text = textOf(await renderPage("settings", { attrs: { "data-project": "sample" }, routes: r }));
  assert.match(text, /Винятки інструментів · 0/);
});
