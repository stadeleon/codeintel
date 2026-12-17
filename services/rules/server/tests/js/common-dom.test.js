"use strict";
/* common.js DOM helpers (`el`, `svg`) on a tiny fake DOM.  The pages build every list with `h("ul", null, items.map(...))`,
   so an ARRAY child must be flattened; a real browser throws on `appendChild([...])`, which blanked six pages
   (found by the screenshot run, PLAN Task 20).  The fake `appendChild` throws exactly like the browser does. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { common } = require("./helpers.js");

class FakeNode {
  constructor(name) { this.name = name; this.children = []; this.attrs = {}; }
  setAttribute(k, v) { this.attrs[k] = v; }
  appendChild(c) {
    if (!(c instanceof FakeNode)) throw new TypeError("Failed to execute 'appendChild' on 'Node': parameter 1 is not of type 'Node'.");
    this.children.push(c);
    return c;
  }
  get text() { return this.children.map((c) => (c.isText ? c.value : c.text)).join(""); }
}
const fakeDocument = {
  createElement: (t) => new FakeNode(t),
  createElementNS: (_ns, t) => new FakeNode(t),
  createTextNode: (v) => Object.assign(new FakeNode("#text"), { isText: true, value: v }),
};

test.before(() => { globalThis.document = fakeDocument; });
test.after(() => { delete globalThis.document; });
const ui = common();

test("el: text and number children become text nodes, attributes are set, false/null are skipped", () => {
  const n = ui.el("p", { class: "a", hidden: true, off: false, none: null }, "x", 5, null, false, undefined);
  assert.deepEqual(n.attrs, { class: "a", hidden: "" });
  assert.equal(n.text, "x5");
});

test("el: a list of children (Array.map result) is flattened into the parent", () => {
  const li = (t) => ui.el("li", null, t);
  const n = ui.el("ul", null, ["a", "b", "c"].map(li));
  assert.deepEqual(n.children.map((c) => c.name), ["li", "li", "li"]);
  assert.equal(n.text, "abc");
});

test("el: nested arrays, empty arrays and arrays with holes are fine", () => {
  const n = ui.el("div", null, [[ui.el("b", null, "1")], [], [null, ui.el("i", null, "2"), false, "t"]], ui.el("u", null, "3"));
  assert.equal(n.text, "12t3");
  assert.deepEqual(n.children.map((c) => c.name), ["b", "i", "#text", "u"]);
});

test("svg: element children (also in a list) are appended, empty values are skipped", () => {
  const circle = ui.svg("circle", { r: 3 });
  const n = ui.svg("svg", { width: 10 }, circle, null);
  assert.deepEqual(n.children, [circle]);
  assert.equal(n.attrs.width, "10");
  assert.doesNotThrow(() => ui.svg("svg", null, [ui.svg("path"), ui.svg("path")]));
});

// ---- inlineMd: the catalogue texts (why / how / statement) as DOM nodes, never as HTML -----------------------------

const describe = (parts) => parts.map((p) => (typeof p === "string" ? p : { tag: p.name, text: p.text, kids: p.children.map((c) => c.isText) }));
const isHtmlFree = (parts) => parts.every((p) => typeof p === "string" || ["code", "strong"].includes(p.name));
const visible = (parts) => parts.map((p) => (typeof p === "string" ? p : p.text)).join("");

test("inlineMd: plain text stays one string", () => {
  assert.deepEqual(ui.inlineMd("just text"), ["just text"]);
});

test("inlineMd: `code` becomes a code element with the literal text", () => {
  assert.deepEqual(describe(ui.inlineMd("run `AGENTS.md` now")), ["run ", { tag: "code", text: "AGENTS.md", kids: [true] }, " now"]);
});

test("inlineMd: **bold** becomes a strong element", () => {
  assert.deepEqual(describe(ui.inlineMd("a **b** c")), ["a ", { tag: "strong", text: "b", kids: [true] }, " c"]);
});

test("inlineMd: several markers in a row keep their order", () => {
  const parts = ui.inlineMd("`a` and **b** and `c`");
  assert.deepEqual(parts.map((p) => (typeof p === "string" ? p : p.name)), ["code", " and ", "strong", " and ", "code"]);
});

test("inlineMd: nothing and non-strings are safe", () => {
  assert.deepEqual(ui.inlineMd(null), []);
  assert.deepEqual(ui.inlineMd(undefined), []);
  assert.deepEqual(ui.inlineMd(""), []);
  assert.deepEqual(ui.inlineMd(42), ["42"]);
});

const XSS = [
  "<img src=x onerror=alert(1)>",
  "<script>alert(1)</script>",
  "[click](javascript:alert(1))",
  "![x](javascript:alert(1))",
  "<a href=\"javascript:alert(1)\">x</a>",
  "<iframe src=//evil></iframe>",
  "&lt;b&gt; &amp; <b>bold?</b>",
  "# heading\n- list\n> quote",
];

test("inlineMd XSS: HTML, script and links are text, never elements", () => {
  for (const input of XSS) {
    const parts = ui.inlineMd(input);
    assert.deepEqual(parts, [input], input);
    assert.ok(parts.every((p) => typeof p === "string"), input);
  }
});

test("inlineMd XSS: the same payloads inside `code` and **bold** stay literal text of that element", () => {
  for (const input of XSS.filter((x) => !x.includes("`") && !x.includes("*"))) {
    for (const [wrap, tag] of [["`", "code"], ["**", "strong"]]) {
      const parts = ui.inlineMd(`${wrap}${input}${wrap}`);
      assert.equal(parts.length, 1, input);
      assert.equal(parts[0].name, tag, input);
      assert.equal(parts[0].children.length, 1, "one text node, no element children");
      assert.equal(parts[0].children[0].isText, true, input);
      assert.equal(parts[0].text, input, input);
    }
  }
});

test("inlineMd: unbalanced and nested markers never produce markup beyond code/strong and never lose text", () => {
  const inputs = ["**open", "`open", "close**", "close`", "a ** b ** c", "**a `b** c`", "`a **b` c**", "****", "``", "` `", "**`x`**", "`**x**`",
    "a`b`c**d**e`f", "* not bold *", "**", "`", "x ** y `z"];
  for (const input of inputs) {
    const parts = ui.inlineMd(input);
    assert.ok(isHtmlFree(parts), input);
    for (const p of parts) if (typeof p !== "string") assert.ok(p.children.every((c) => c.isText), `${input}: only text inside ${p.name}`);
    const strip = (s) => s.replace(/\*\*|`/g, "");
    assert.equal(strip(visible(parts)), strip(input), `${input}: every character except the markers survives`);
  }
});

test("inlineMd: a marker pair is consumed only when it is a real pair (the lone ones stay visible)", () => {
  assert.deepEqual(ui.inlineMd("**open"), ["**open"]);
  assert.deepEqual(ui.inlineMd("`open"), ["`open"]);
  assert.equal(visible(ui.inlineMd("a ** b")), "a ** b");
});
