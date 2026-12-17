"use strict";
/* common.js: theme choice, formatting, API errors, fetchJson (PLAN Task 13).  Time is always an argument. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { common } = require("./helpers.js");

const ui = common();
const plain = (s) => s.replace(/[  ]/g, " ");

test("pickTheme: an explicit stored choice beats the system preference", () => {
  assert.equal(ui.pickTheme("light", true), "light");
  assert.equal(ui.pickTheme("dark", false), "dark");
});

test("pickTheme: no or unknown stored value follows the system", () => {
  assert.equal(ui.pickTheme(null, true), "dark");
  assert.equal(ui.pickTheme(null, false), "light");
  assert.equal(ui.pickTheme("sepia", true), "dark");
});

test("nextThemeChoice: system -> light -> dark -> system", () => {
  assert.equal(ui.nextThemeChoice(null), "light");
  assert.equal(ui.nextThemeChoice("light"), "dark");
  assert.equal(ui.nextThemeChoice("dark"), "system");
  assert.equal(ui.nextThemeChoice("garbage"), "light");
});

test("themeLabel: Ukrainian names, unknown means system", () => {
  assert.deepEqual([ui.themeLabel("light"), ui.themeLabel("dark"), ui.themeLabel(null), ui.themeLabel("x")],
    ["світла", "темна", "системна", "системна"]);
});

test("formatDate: Europe/Warsaw winter time, no year in the current year", () => {
  assert.equal(ui.formatDate("2026-11-29T17:40:00Z", "2026-11-30T00:00:00Z"), "29.11, 18:40");
});

test("formatDate: Europe/Warsaw summer time (UTC+2)", () => {
  assert.equal(ui.formatDate("2026-07-01T10:00:00Z", "2026-11-30T00:00:00Z"), "01.07, 12:00");
});

test("formatDate: another year shows the year", () => {
  assert.equal(ui.formatDate("2026-11-29T17:40:00Z", "2027-01-05T00:00:00Z"), "29.11.2026, 18:40");
});

test("formatDate: the local day can differ from the UTC day", () => {
  assert.equal(ui.formatDate("2026-11-29T23:30:00Z", "2026-11-30T00:00:00Z"), "30.11, 00:30");
});

test("formatDate: empty or invalid input is a dash", () => {
  assert.equal(ui.formatDate(null), "—");
  assert.equal(ui.formatDate(""), "—");
  assert.equal(ui.formatDate("not a date"), "—");
});

test("formatCount: groups thousands, dash for no value", () => {
  assert.equal(plain(ui.formatCount(1234)), "1 234");
  assert.equal(ui.formatCount(0), "0");
  assert.equal(ui.formatCount(null), "—");
  assert.equal(ui.formatCount(undefined), "—");
  assert.equal(ui.formatCount("abc"), "—");
});

test("shortSha: first seven characters, dash for nothing", () => {
  assert.equal(ui.shortSha("2e4b016824aae93ebb0a38d6819501c1299c68c6"), "2e4b016");
  assert.equal(ui.shortSha(""), "—");
  assert.equal(ui.shortSha(null), "—");
  assert.equal(ui.shortSha(12345), "—");
});

test("describeApiError: no connection", () => {
  assert.match(ui.describeApiError(0), /недоступний/);
});

test("describeApiError: 403 points to the link with the key", () => {
  assert.match(ui.describeApiError(403, null), /\/login\?token=/);
});

test("describeApiError: 404 carries the server reason when there is one", () => {
  assert.match(ui.describeApiError(404, { error: "unknown project 'x'" }), /unknown project 'x'/);
  assert.equal(ui.describeApiError(404, null), "Не знайдено.");
});

test("describeApiError: 422 names at most three catalogue errors", () => {
  const errors = [1, 2, 3, 4].map((n) => ({ path: `rules[${n}]`, message: `bad ${n}` }));
  const text = ui.describeApiError(422, { errors });
  assert.match(text, /rules\[1\] — bad 1/);
  assert.match(text, /rules\[3\] — bad 3/);
  assert.doesNotMatch(text, /rules\[4\]/);
});

test("describeApiError: 422 names the field", () => {
  const text = ui.describeApiError(422, { field: "reason", error: "a reason is required" });
  assert.match(text, /reason/);
  assert.match(text, /a reason is required/);
});

test("describeApiError: 409, 400, 5xx and others keep the server text", () => {
  assert.match(ui.describeApiError(409, { error: "dirty tree" }), /dirty tree/);
  assert.match(ui.describeApiError(400, { error: "type the key" }), /type the key/);
  assert.match(ui.describeApiError(503, { error: "git is down" }), /503.*git is down/);
  assert.match(ui.describeApiError(418, null), /418/);
});

test("describeApiError: a non-object body never throws", () => {
  for (const body of [undefined, null, "text", 5, []]) assert.doesNotThrow(() => ui.describeApiError(500, body));
});

function fakeFetch(status, text, seen) {
  return async (url, init) => {
    if (seen) seen.push({ url, init });
    return { ok: status >= 200 && status < 300, status, text: async () => text };
  };
}

test("fetchJson: returns the parsed body and sends same-origin credentials", async () => {
  const seen = [];
  const body = await ui.fetchJson("/api/catalogue", { fetch: fakeFetch(200, '{"a":1}', seen) });
  assert.deepEqual(body, { a: 1 });
  assert.equal(seen[0].init.method, "GET");
  assert.equal(seen[0].init.credentials, "same-origin");
  assert.equal(seen[0].init.body, undefined);
});

test("fetchJson: a body is sent as JSON with the content type", async () => {
  const seen = [];
  await ui.fetchJson("/x", { method: "PUT", body: { level: "strict" }, fetch: fakeFetch(200, "{}", seen) });
  assert.equal(seen[0].init.method, "PUT");
  assert.equal(seen[0].init.body, '{"level":"strict"}');
  assert.equal(seen[0].init.headers["Content-Type"], "application/json");
});

test("fetchJson: an empty answer is null", async () => {
  assert.equal(await ui.fetchJson("/x", { fetch: fakeFetch(200, "") }), null);
});

test("fetchJson: an API error becomes an ApiError with status, body and a ready message", async () => {
  await assert.rejects(ui.fetchJson("/x", { fetch: fakeFetch(422, '{"field":"reason","error":"required"}') }), (e) => {
    assert.equal(e.name, "ApiError");
    assert.equal(e.status, 422);
    assert.deepEqual(e.body, { field: "reason", error: "required" });
    assert.match(e.message, /reason/);
    return true;
  });
});

test("fetchJson: an error with a non-JSON body still reports its status", async () => {
  await assert.rejects(ui.fetchJson("/x", { fetch: fakeFetch(502, "<html>bad gateway</html>") }), (e) => {
    assert.equal(e.status, 502);
    assert.equal(e.body, null);
    return true;
  });
});

test("fetchJson: a network failure is status 0 with the service-down message", async () => {
  const boom = async () => { throw new TypeError("network"); };
  await assert.rejects(ui.fetchJson("/x", { fetch: boom }), (e) => {
    assert.equal(e.status, 0);
    assert.match(e.message, /недоступний/);
    return true;
  });
});

// ---- helpers the pages need from common.js (red until the developer adds them) -----------------------------------

test("totals: remarks are warnings plus notes, missing keys are zero", () => {
  assert.deepEqual(ui.totals({ critical: 3, warning: 2, note: 4, unmapped: 1, outside_profile: 5 }),
    { critical: 3, warning: 2, note: 4, remarks: 6, unmapped: 1, outsideProfile: 5 });
  assert.deepEqual(ui.totals({}), { critical: 0, warning: 0, note: 0, remarks: 0, unmapped: 0, outsideProfile: 0 });
  assert.deepEqual(ui.totals(null), { critical: 0, warning: 0, note: 0, remarks: 0, unmapped: 0, outsideProfile: 0 });
});

test("formatAge: just now, minutes, hours, days (the clock is an argument)", () => {
  const now = "2026-11-30T12:00:00Z";
  assert.equal(ui.formatAge("2026-11-30T11:59:40Z", now), "щойно");
  assert.equal(ui.formatAge("2026-11-30T11:55:00Z", now), "5 хв");
  assert.equal(ui.formatAge("2026-11-30T09:00:00Z", now), "3 год");
  assert.equal(ui.formatAge("2026-11-28T12:00:00Z", now), "2 дн");
});

test("formatAge: nothing, garbage and the future are a dash", () => {
  const now = "2026-11-30T12:00:00Z";
  assert.equal(ui.formatAge(null, now), "—");
  assert.equal(ui.formatAge("x", now), "—");
  assert.equal(ui.formatAge("2026-12-01T00:00:00Z", now), "—");
});

// ---- plural: Ukrainian noun forms ---------------------------------------------------------------------------------

test("plural: one / few / many by the Ukrainian rule", () => {
  const form = (n) => ui.plural(n, "one", "few", "many");
  const expected = { 0: "many", 1: "one", 2: "few", 3: "few", 4: "few", 5: "many", 9: "many", 10: "many", 20: "many", 21: "one",
    22: "few", 24: "few", 25: "many", 31: "one", 101: "one", 102: "few", 105: "many", 121: "one", 1001: "one" };
  for (const [n, want] of Object.entries(expected)) assert.equal(form(Number(n)), want, `n=${n}`);
});

test("plural: 11 to 14 are 'many' in every hundred (the teens are not 'one' or 'few')", () => {
  for (const n of [11, 12, 13, 14, 111, 112, 113, 114, 211, 1011, 1014]) assert.equal(ui.plural(n, "one", "few", "many"), "many", `n=${n}`);
});

test("plural: a number that is not a count (negative, fraction, text, empty) never throws and gives a sensible form", () => {
  assert.equal(ui.plural(-1, "one", "few", "many"), "one");
  assert.equal(ui.plural(-12, "one", "few", "many"), "many");
  assert.equal(ui.plural("5", "one", "few", "many"), "many");
  assert.equal(ui.plural(2.9, "one", "few", "many"), "few");
  for (const bad of [null, undefined, NaN, "x"]) assert.equal(ui.plural(bad, "one", "few", "many"), "many");
});

test("plural: the real nouns of the pages", () => {
  const places = (n) => `${n} ${ui.plural(n, "місце", "місця", "місць")}`;
  assert.deepEqual([1, 2, 5, 11, 21, 22].map(places), ["1 місце", "2 місця", "5 місць", "11 місць", "21 місце", "22 місця"]);
  const rules = (n) => ui.plural(n, "правило", "правила", "правил");
  assert.deepEqual([0, 1, 2, 149, 35].map(rules), ["правил", "правило", "правила", "правил", "правил"]);
});
