"use strict";
/* Shared loader of the page-logic tests.  Not a test file (the runner globs *.test.js only).

   CONTRACT for the page scripts under adapters/driving/static/pages/<page>.js (the developer follows it):
   - a UMD like common.js: `module.exports = {...}` in Node, `window.RulesPage_<page>` in the browser is NOT needed:
     the file only has to export its pure functions when `module` exists and must not touch `document` / `window`
     at load time unless the page container (`#app[data-page=<page>]`) is there;
   - it reads shared helpers from the global `RulesUI` (browser: window.RulesUI from common.js; these tests set
     globalThis.RulesUI before requiring a page);
   - the exported functions are PURE (data in, plain data out, no DOM, no clock: "now" is an argument);
   - user-visible Ukrainian text is produced by the DOM layer; the pure layer returns keys / numbers / ids. */
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.resolve(__dirname, "../../adapters/driving/static");
const FIXTURES = path.join(__dirname, "fixtures");

function fixture(name) {
  return JSON.parse(fs.readFileSync(path.join(FIXTURES, name + ".json"), "utf8"));
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function common() {
  const ui = require(path.join(STATIC, "common.js"));
  globalThis.RulesUI = ui;
  return ui;
}

function page(name) {
  common();
  return require(path.join(STATIC, "pages", name + ".js"));
}

/** Sources of the browser code: common.js, shell.js, theme.js and every pages/*.js. */
function browserSources() {
  const out = ["common.js", "shell.js", "theme.js"].map((f) => path.join(STATIC, f));
  const dir = path.join(STATIC, "pages");
  if (fs.existsSync(dir)) fs.readdirSync(dir).filter((f) => f.endsWith(".js")).forEach((f) => out.push(path.join(dir, f)));
  return out;
}

module.exports = { fixture, clone, common, page, browserSources, STATIC };
