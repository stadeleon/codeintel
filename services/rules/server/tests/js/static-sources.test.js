"use strict";
/* The browser code runs under CSP `default-src 'self'` (no inline script or style, no CDN, no HTML strings).
   These tests read the sources, so they stay cheap and need no browser. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { browserSources, STATIC } = require("./helpers.js");

const sources = browserSources().map((f) => [path.relative(STATIC, f), fs.readFileSync(f, "utf8")]);
const noComments = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1");

test("the sources of the browser code exist", () => {
  assert.ok(sources.length >= 3);
});

for (const [name, text] of sources) {
  const code = noComments(text);
  test(`${name}: builds DOM without HTML strings`, () => {
    assert.doesNotMatch(code, /\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write/);
  });
  test(`${name}: never sets an inline style attribute (CSP style-src 'self')`, () => {
    assert.doesNotMatch(code, /setAttribute\(\s*["']style["']|\{\s*style\s*:|\bstyle\s*=\s*["']/);
  });
  test(`${name}: no eval, no string timers, no remote script or style`, () => {
    assert.doesNotMatch(code, /\beval\(|new Function\(|setTimeout\(\s*["'`]|setInterval\(\s*["'`]/);
    assert.doesNotMatch(code, /["'`]https?:\/\/(?!rules\.codeintel\.localhost)/);
  });
  test(`${name}: no real waiting (sleep / timers belong to ports with a fake clock)`, () => {
    assert.doesNotMatch(code, /\bsetTimeout\(|\bsetInterval\(/);
  });
}

test("pages never read the wall clock directly: `now` is an argument", () => {
  for (const [name, text] of sources.filter(([n]) => n.startsWith("pages"))) {
    assert.doesNotMatch(noComments(text), /\bDate\.now\(\)|new Date\(\s*\)/, name);
  }
});

test("every page script loads in Node without a DOM", () => {
  const dir = path.join(STATIC, "pages");
  if (!fs.existsSync(dir)) assert.fail("static/pages is missing");
  globalThis.RulesUI = require(path.join(STATIC, "common.js"));
  for (const f of fs.readdirSync(dir).filter((x) => x.endsWith(".js"))) {
    assert.doesNotThrow(() => require(path.join(dir, f)), f);
  }
});

test("the page scripts of the planned screens exist", () => {
  for (const p of ["main", "overview", "findings", "settings", "catalogue", "rule", "run"]) {
    assert.ok(fs.existsSync(path.join(STATIC, "pages", `${p}.js`)), `pages/${p}.js`);
  }
});
