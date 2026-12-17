"use strict";
/* pages/main.js (PLAN Task 14): the project cards of `Main`.
   Exports: catalogueState(listing) -> "missing" | "ready";
            cardModel(project, summary, latestVersionId) -> card view model;
            trendModel(trend) -> null | {dates, critical, remarks, description};
            sparkPath(values, width, height, max) -> SVG path "M x,y L x,y ..." (numbers rounded to 1 decimal). */
const test = require("node:test");
const assert = require("node:assert/strict");
const { fixture, clone, page } = require("./helpers.js");

const main = page("main");
const projects = () => fixture("projects").projects;
const summary = () => fixture("summary");

test("catalogueState: no imported version is the empty screen of the whole page", () => {
  assert.equal(main.catalogueState({ versions: [], version: null, rules: [] }), "missing");
  assert.equal(main.catalogueState(null), "missing");
  assert.equal(main.catalogueState(fixture("catalogue")), "ready");
});

test("cardModel: identity, link and counters of a confirmed project", () => {
  const card = main.cardModel(projects()[0], summary(), 1);
  assert.equal(card.key, "sample");
  assert.equal(card.title, "Sample");
  assert.equal(card.href, "/p/sample");
  assert.equal(card.unconfirmed, false);
  assert.equal(card.levelLabel, "strict");
  assert.equal(card.branch, "dev");
});

test("cardModel: a project with no settings at all shows the plain level, never «(типово)»", () => {
  const p = clone(projects()[0]);
  p.confirmed = false;
  p.set_by = "none";
  p.level = "standard";
  const card = main.cardModel(p, summary(), 1);
  assert.equal(card.levelLabel, "standard");
  assert.equal(card.pending, false);
});

test("cardModel: the badge «discovery sees changes» is only for a pending state, and set_by is carried", () => {
  const p = clone(projects()[0]);
  p.set_by = "owner";
  p.pending = { discovery_id: 4 };
  const card = main.cardModel(p, summary(), 1);
  assert.equal(card.pending, true);
  assert.equal(card.setBy, "owner");
  p.pending = null;
  assert.equal(main.cardModel(p, summary(), 1).pending, false);
  p.set_by = "discovery";
  assert.equal(main.cardModel(p, summary(), 1).setBy, "discovery");
});

test("cardModel: critical and remarks (warnings plus notes) come from the project counters", () => {
  const p = clone(projects()[0]);
  p.summary = { critical: 2, warning: 3, note: 4, unmapped: 9, outside_profile: 9 };
  const card = main.cardModel(p, summary(), 1);
  assert.equal(card.critical, 2);
  assert.equal(card.remarks, 7);
});

test("cardModel: a newer catalogue version is flagged only when one exists", () => {
  const flags = (latest) => { const c = main.cardModel(projects()[0], summary(), latest).catalogue; return { version: c.version, newer: c.newer }; };
  assert.deepEqual(flags(1), { version: 1, newer: false });
  assert.deepEqual(flags(2), { version: 1, newer: true });
});

test("cardModel: stale suites are counted and noted", () => {
  const card = main.cardModel(projects()[0], summary(), 1);
  assert.equal(card.staleSuites, 1);
  assert.ok(card.notes.some((n) => n.kind === "stale" && n.count === 1));
});

test("cardModel: the rules only a person checks are noted with their number", () => {
  const card = main.cardModel(projects()[0], summary(), 1);
  assert.ok(card.notes.some((n) => n.kind === "human" && n.count === 35));
});

test("cardModel: the last run is the newest received_at of the suites", () => {
  const s = clone(summary());
  s.suites[0].received_at = "2026-11-29T10:00:00+00:00";
  s.suites[1].received_at = "2026-11-29T15:00:00+00:00";
  s.suites[2].received_at = "2026-11-28T09:00:00+00:00";
  assert.equal(main.cardModel(projects()[0], s, 1).lastRunAt, "2026-11-29T15:00:00+00:00");
});

test("cardModel: no suites is the 'no runs yet' empty state with no last run", () => {
  const s = clone(summary());
  s.suites = [];
  const card = main.cardModel(projects()[1], s, 1);
  assert.equal(card.empty, true);
  assert.equal(card.lastRunAt, null);
  assert.equal(card.staleSuites, 0);
});

test("cardModel: a summary that has not loaded yet is not 'no runs'", () => {
  const card = main.cardModel(projects()[0], null, 1);
  assert.equal(card.empty, false);
  assert.equal(card.lastRunAt, null);
});

test("trendModel: nothing to draw without days", () => {
  assert.equal(main.trendModel([]), null);
  assert.equal(main.trendModel(undefined), null);
});

test("trendModel: series follow the days and the text description names the last day", () => {
  const model = main.trendModel([{ date: "2026-11-27", critical: 4, warning: 9 }, { date: "2026-11-28", critical: 2, warning: 7 }]);
  assert.deepEqual(model.dates, ["2026-11-27", "2026-11-28"]);
  assert.deepEqual(model.critical, [4, 2]);
  assert.deepEqual(model.remarks, [9, 7]);
  assert.match(model.description, /2/);
  assert.ok(model.description.length > 10);
});

test("sparkPath: scales values into the box, 0 at the bottom", () => {
  assert.equal(main.sparkPath([0, 2, 4], 100, 20, 4), "M0,20 L50,10 L100,0");
});

test("sparkPath: one point is a flat line across the box", () => {
  assert.equal(main.sparkPath([2], 100, 20, 4), "M0,10 L100,10");
});

test("sparkPath: an all-zero series stays on the baseline and never divides by zero", () => {
  assert.equal(main.sparkPath([0, 0], 100, 20, 0), "M0,20 L100,20");
});

test("sparkPath: nothing to draw is an empty path", () => {
  assert.equal(main.sparkPath([], 100, 20, 4), "");
});

test("cardModel: the pinned catalogue version and the newest one are ids the page maps to SHAs", () => {
  const card = main.cardModel(projects()[0], summary(), 2);
  assert.equal(card.catalogue.version, 1);
  assert.equal(card.catalogue.newer, true);
});
