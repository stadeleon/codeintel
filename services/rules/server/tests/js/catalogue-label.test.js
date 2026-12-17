"use strict";
/* The pinned catalogue version is named by its short SHA and import day on EVERY page (DESIGN 14.1); the internal
   auto-increment number is only a tooltip.  `ui.catalogueLabel(versions, id)` is the one function behind it, and the
   Settings, Main, Overview and Run pages are rendered on a fake DOM (render-harness.js) to see the text they show. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, common } = require("./helpers.js");
const { renderPage, textOf, findAll, cleanup } = require("./render-harness.js");

const SHA1 = "363c36b9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3";
const SHA2 = "9a8b7c6d5e4f30211203f4e5d6c7b8a9908f7e6d";
const VERSIONS = [
  { id: 1, sha: SHA1, imported_at: "2026-11-30T09:15:00+00:00", rule_count: 149, levels: {}, removed: [], warnings: [] },
  { id: 2, sha: SHA2, imported_at: "2026-12-02T08:00:00+00:00", rule_count: 151, levels: {}, removed: [], warnings: [] },
];
const BARE_NUMBER = /\bv\d+\b/;  // the old «v1» form

test.afterEach(cleanup);

test("catalogueLabel: a known id gives the short SHA, the import day and the number only in the title", () => {
  const l = common().catalogueLabel(VERSIONS, 1);
  assert.equal(l.sha, SHA1);
  assert.equal(l.short, "363c36b");
  assert.equal(l.importedAt, "30.11.2026");
  assert.match(l.title, /\b1\b/);
});

test("catalogueLabel: the import day is the Warsaw day, not the UTC day", () => {
  const late = [{ id: 3, sha: SHA1, imported_at: "2026-11-30T23:30:00+00:00" }];
  assert.equal(common().catalogueLabel(late, 3).importedAt, "01.12.2026");
});

test("catalogueLabel: an id missing from the listing is #<id>, never a silent «v<id>»", () => {
  const l = common().catalogueLabel(VERSIONS, 7);
  assert.equal(l.short, "#7");
  assert.equal(l.sha, null);
  assert.equal(l.importedAt, null);
  assert.match(l.title, /невідома версія/);
  assert.doesNotMatch(l.short, BARE_NUMBER);
});

test("catalogueLabel: no id at all is a dash", () => {
  assert.equal(common().catalogueLabel(VERSIONS, null).short, "—");
  assert.equal(common().catalogueLabel(VERSIONS, undefined).short, "—");
});

test("catalogueLabel: an empty or missing listing does not throw", () => {
  assert.equal(common().catalogueLabel([], 1).short, "#1");
  assert.equal(common().catalogueLabel(undefined, 1).short, "#1");
});

// ---- the pages ---------------------------------------------------------------------------------------------------

function catalogueRoute(versions = VERSIONS) {
  const c = clone(fixture("catalogue"));
  c.versions = clone(versions);
  c.version = clone(versions[versions.length - 1]);
  return c;
}

function settingsRoutes({ pinned = 1, versions = VERSIONS, history } = {}) {
  const s = clone(fixture("settings"));
  s.catalogue_version = pinned;
  s.history = history || [];
  return {
    "GET /api/projects/sample/settings": s, "GET /api/catalogue": catalogueRoute(versions), "GET /api/session": { owner: true },
    "POST /api/projects/sample/settings/preview": fixture("preview"),
  };
}

function settingsPage(opts) {
  return renderPage("settings", { attrs: { "data-project": "sample" }, routes: settingsRoutes(opts) });
}

function overviewPage() {
  const info = clone(fixture("project"));
  info.settings.catalogue_version = 1;
  return renderPage("overview", { attrs: { "data-project": "sample" }, routes: {
    "GET /api/projects/sample": info, "GET /api/projects/sample/runs": { runs: [] },
    "GET /api/projects/sample/summary": fixture("summary"), "GET /api/catalogue": catalogueRoute(),
    "GET /api/projects/sample/discoveries": { discoveries: [] } } });
}

const cardOf = (app, heading) => findAll(app, (n) => n.name === "section" && n.children[0] && n.children[0].name === "h2" &&
  textOf(n.children[0]) === heading)[0];

test("Settings: the «Каталог» card says «Закріплено каталог 363c36b · імпортовано 30.11.2026»", async () => {
  const app = await settingsPage();
  const card = cardOf(app, "Каталог");
  assert.ok(card, textOf(app));
  assert.match(textOf(card), /Закріплено каталог 363c36b · імпортовано 30\.11\.2026/);
  assert.doesNotMatch(textOf(card), BARE_NUMBER);
});

test("Settings: the internal number is only in a tooltip of the card", async () => {
  const app = await settingsPage();
  const card = cardOf(app, "Каталог");
  const titled = findAll(card, (n) => n.getAttribute("title") && /\b1\b/.test(n.getAttribute("title")));
  assert.ok(titled.length >= 1, "a title with the internal number is expected");
});

test("Settings: the update button is «Перейти на <sha>» of the newest version", async () => {
  const app = await settingsPage();
  const card = cardOf(app, "Каталог");
  const buttons = findAll(card, (n) => n.name === "button");
  assert.equal(buttons.length, 1);
  assert.equal(textOf(buttons[0]), "Перейти на 9a8b7c6");
  assert.doesNotMatch(textOf(card), BARE_NUMBER);
});

test("Settings: a pinned version that the listing does not know is #<id> marked as unknown", async () => {
  const app = await settingsPage({ pinned: 9, versions: VERSIONS });
  const text = textOf(cardOf(app, "Каталог"));
  assert.match(text, /#9/);
  assert.match(text, /невідома версія/);
  assert.doesNotMatch(text, BARE_NUMBER);
});

test("Settings: a history row of a catalogue change shows <sha> → <sha>", async () => {
  const before = { profile: "none", approaches: [], facets: [], dims: {}, level: "strict", catalogue_version: 1 };
  const history = [{ kind: "catalogue_upgrade", at: "2026-12-02T09:00:00+00:00", by: "owner", commit: null, discovery_id: null,
    before, after: { ...before, catalogue_version: 2 } }];
  const app = await settingsPage({ pinned: 2, history });
  const card = cardOf(app, "Історія змін");
  assert.match(textOf(card), /363c36b → 9a8b7c6/);
  assert.doesNotMatch(textOf(card), BARE_NUMBER);
});

test("Run: the «Каталог» field of the metadata is the short SHA", async () => {
  const run = clone(fixture("run-ok"));
  run.catalogue_version = 1;
  const app = await renderPage("run", { attrs: { "data-project": "sample", "data-run": String(run.id) }, routes: {
    [`GET /api/projects/sample/runs/${run.id}`]: run, "GET /api/projects/sample/runs": { runs: [] }, "GET /api/catalogue": catalogueRoute() } });
  const item = findAll(app, (n) => n.getAttribute("class") === "meta-item" && textOf(n.children[0]) === "Каталог")[0];
  assert.ok(item, textOf(app));
  assert.equal(textOf(item.children[1]), "363c36b");
});

test("Main: a project card shows the same short SHA as Settings, with a newer-version badge", async () => {
  const projects = clone(fixture("projects"));
  projects.projects.forEach((p) => { p.catalogue_version = 1; });
  const summary = clone(fixture("summary"));
  const app = await renderPage("main", { routes: {
    "GET /api/catalogue": catalogueRoute(), "GET /api/projects": projects,
    "GET /api/projects/sample/summary": summary, "GET /api/projects/demo/summary": summary } });
  const text = textOf(app);
  assert.match(text, /каталог 363c36b/);
  assert.match(text, /є новіша 9a8b7c6/);
  assert.doesNotMatch(text, BARE_NUMBER);
});

test("Overview: the line under the title names the pinned catalogue by SHA", async () => {
  const text = textOf(await overviewPage());
  assert.match(text, /каталог 363c36b/);
  assert.doesNotMatch(text, BARE_NUMBER);
});

test("Settings and Overview name the same version with the same short SHA", async () => {
  const settings = textOf(cardOf(await settingsPage(), "Каталог"));
  cleanup();
  const overview = textOf(await overviewPage());
  for (const text of [settings, overview]) assert.match(text, /363c36b/);
});

test("Main: a pinned version missing from the listing is shown as #<id>, not «v<id>»", async () => {
  const projects = clone(fixture("projects"));
  projects.projects.forEach((p) => { p.catalogue_version = 9; });
  const summary = clone(fixture("summary"));
  const app = await renderPage("main", { routes: {
    "GET /api/catalogue": catalogueRoute(), "GET /api/projects": projects,
    "GET /api/projects/sample/summary": summary, "GET /api/projects/demo/summary": summary } });
  const text = textOf(app);
  assert.match(text, /каталог #9/);
  assert.doesNotMatch(text, BARE_NUMBER);
});
