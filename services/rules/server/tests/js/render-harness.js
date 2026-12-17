"use strict";
/* Renders a page script on a tiny fake DOM with a routed fake `fetch`, so the TEXT a page shows can be asserted.
   Not a test file (the runner globs *.test.js only).  Offline on purpose: the Node image has no jsdom.

     const { renderPage, textOf, findAll } = require("./render-harness.js");
     const app = await renderPage("settings", { attrs: { "data-project": "sample" }, routes: { "GET /api/catalogue": {...} } });

   A route value is JSON (200) or a function (url, init) -> JSON.  A route key is "<METHOD> <path without the query>";
   an unrouted request answers 404, so a page that asks for something the test did not expect shows its error instead. */
const path = require("node:path");
const { common, STATIC } = require("./helpers.js");

class FakeText {
  constructor(value) { this.isText = true; this.value = String(value); this.parent = null; }
  get text() { return this.value; }
}

class FakeElement {
  constructor(name) { this.name = name; this.attrs = {}; this.children = []; this.parent = null; this.listeners = {}; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) {
    if (!(c instanceof FakeElement || c instanceof FakeText)) throw new TypeError("appendChild: parameter 1 is not of type 'Node'.");
    if (c.parent) c.parent.removeChild(c);
    c.parent = this;
    this.children.push(c);
    return c;
  }
  removeChild(c) {
    const i = this.children.indexOf(c);
    if (i < 0) throw new Error("removeChild: not a child");
    this.children.splice(i, 1);
    c.parent = null;
    return c;
  }
  insertBefore(c, ref) {
    if (!ref) return this.appendChild(c);
    if (c.parent) c.parent.removeChild(c);
    this.children.splice(this.children.indexOf(ref), 0, c);
    c.parent = this;
    return c;
  }
  replaceWith(n) {
    const p = this.parent;
    p.children.splice(p.children.indexOf(this), 1, n);
    n.parent = p;
    this.parent = null;
  }
  get firstChild() { return this.children[0] || null; }
  get text() { return this.children.map((c) => c.text).join(""); }
  get textContent() { return this.text; }
  set textContent(v) { this.children.forEach((c) => { c.parent = null; }); this.children = []; if (v) this.appendChild(new FakeText(v)); }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  click() { (this.listeners.click || []).forEach((fn) => fn({ preventDefault() {}, target: this })); }
  querySelectorAll(selector) {
    const wanted = selector.split(",").map((s) => s.trim());
    return findAll(this, (n) => wanted.some((s) => n.name === s || (s[0] === "." && (n.attrs.class || "").split(/\s+/).includes(s.slice(1)))));
  }
  focus() {}
}

function findAll(root, pred) {
  const out = [];
  (function walk(n) {
    for (const c of n.children || []) {
      if (c instanceof FakeElement) { if (pred(c)) out.push(c); walk(c); }
    }
  })(root);
  return out;
}

const textOf = (node) => node.text.replace(/\s+/g, " ").trim();

async function renderPage(name, { attrs = {}, routes = {}, search = "" } = {}) {
  const app = new FakeElement("div");
  app.setAttribute("id", "app");
  app.setAttribute("data-page", name);
  Object.entries(attrs).forEach(([k, v]) => app.setAttribute(k, v));
  let inflight = 0;
  const seen = [];
  globalThis.document = {
    createElement: (t) => new FakeElement(t), createElementNS: (_ns, t) => new FakeElement(t),
    createTextNode: (v) => new FakeText(v), getElementById: (id) => (id === "app" ? app : null),
  };
  globalThis.location = { search };
  globalThis.fetch = async (url, init) => {
    inflight += 1;
    try {
      await null;
      const method = (init && init.method) || "GET";
      seen.push(`${method} ${url}`);
      const key = `${method} ${String(url).split("?")[0]}`;
      const hit = Object.prototype.hasOwnProperty.call(routes, key) ? routes[key] : undefined;
      if (hit === undefined) return { ok: false, status: 404, text: async () => JSON.stringify({ error: `no route ${key}` }) };
      const body = typeof hit === "function" ? hit(url, init) : hit;
      return { ok: true, status: 200, text: async () => JSON.stringify(body) };
    } finally { inflight -= 1; }
  };
  common();
  const file = path.join(STATIC, "pages", name + ".js");
  delete require.cache[require.resolve(file)];
  require(file);
  for (let quiet = 0, i = 0; quiet < 4 && i < 400; i += 1) {  // settle: every request answered and the microtasks drained
    await new Promise((r) => setImmediate(r));
    quiet = inflight === 0 ? quiet + 1 : 0;
  }
  app.requests = seen;
  return app;
}

function cleanup() { delete globalThis.document; delete globalThis.fetch; delete globalThis.location; }

module.exports = { renderPage, textOf, findAll, cleanup, FakeElement };
