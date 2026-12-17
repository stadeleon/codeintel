/* Findings of one project: tabs, filters, groups by rule. Grouping is exactly the one of the server counters. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;
  var RANK = { critical: 2, warning: 1, note: 0 };

  function tabOf(f) {
    if (f.outside_profile) return "outside";
    if (f.rule_id === null || f.rule_id === undefined) return f.raw_rule === "mapping.stale" ? (f.severity === "critical" ? "critical" : "warning") : "unmapped";
    return f.severity === "critical" ? "critical" : "warning";
  }

  function tabCounts(findings, humanCount) {
    var out = { critical: 0, warning: 0, outside: 0, unmapped: 0, human: humanCount };
    findings.forEach(function (f) { out[tabOf(f)] += 1; });
    return out;
  }

  function filterFindings(findings, filters) {
    var f = filters || {};
    var fresh = f.onlyNew ? new Set(f.newFingerprints || []) : null;
    return findings.filter(function (x) {
      if (f.pathPrefix && !(x.path || "").startsWith(f.pathPrefix)) return false;
      if (f.area && !(x.rule_id && x.rule_id.startsWith(f.area + "-"))) return false;
      if (f.suite && x.suite !== f.suite) return false;
      if (fresh && !fresh.has(x.fingerprint)) return false;
      return true;
    });
  }

  function locationOf(f) {
    if (!f.path) return "—";
    return f.line ? f.path + ":" + f.line : f.path;
  }

  function compareItems(a, b) {
    var pa = a.path || "", pb = b.path || "";
    if (pa !== pb) return pa < pb ? -1 : 1;
    return (a.line || 0) - (b.line || 0) || a.id - b.id;
  }

  function groupByRule(findings, opts) {
    var titles = opts.titles || {};
    var fresh = new Set(opts.newFingerprints || []);
    var groups = {};
    var order = [];
    findings.forEach(function (f) {
      var key = f.rule_id || f.raw_rule;
      if (!groups[key]) {
        groups[key] = { key: key, ruleId: f.rule_id || null, rawRule: f.raw_rule, title: f.rule_id ? (titles[f.rule_id] || f.rule_id) : f.raw_rule,
          count: 0, severity: f.severity, severitySource: f.severity_source, suites: [], items: [], rows: [] };
        order.push(key);
      }
      var g = groups[key];
      g.count += 1;
      if (RANK[f.severity] > RANK[g.severity]) { g.severity = f.severity; g.severitySource = f.severity_source; }
      if (f.suite && g.suites.indexOf(f.suite) < 0) g.suites.push(f.suite);
      g.rows.push(f);
    });
    return order.map(function (key) {
      var g = groups[key];
      g.suites.sort();
      g.items = g.rows.slice().sort(compareItems).map(function (f) {
        return { id: f.id, location: locationOf(f), message: f.message, runId: f.run_id,
          runHref: "/p/" + opts.project + "/runs/" + f.run_id, rawHref: "/api/projects/" + opts.project + "/runs/" + f.run_id + "/raw",
          fingerprint: f.fingerprint, isNew: fresh.has(f.fingerprint), testId: f.test_id, suite: f.suite };
      });
      delete g.rows;
      return g;
    }).sort(function (a, b) {
      return (b.severity === "critical") - (a.severity === "critical") || b.count - a.count || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0);
    });
  }

  function visibleGroups(findings, tab, filters, opts) {
    var rows = findings.filter(function (f) { return tabOf(f) === tab; });
    var merged = Object.assign({ newFingerprints: opts.newFingerprints }, filters || {});
    var groups = groupByRule(filterFindings(rows, merged), opts);
    return { groups: groups, empty: groups.length === 0 };
  }

  function humanRules(coverage, titles) {
    return ((coverage && coverage.rules) || []).filter(function (r) { return r.state === "human"; })
      .map(function (r) { return { ruleId: r.rule_id, title: (titles || {})[r.rule_id] || r.rule_id }; });
  }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var SOURCE = { catalogue: "з каталогу", override: "виняток проєкту", tool: "інструмент", mapping: "файл відповідностей" };
  var TABS = [["critical", "Критичні"], ["warning", "Зауваження"], ["outside", "Поза профілем"],
    ["unmapped", "Не зіставлено"], ["human", "Перевіряється людиною"]];
  var HINTS = {
    critical: "Критичність — за рівнем проєкту з каталогу або за винятком проєкту. Знахідки виміряні: тест, лінтер, скрипт.",
    warning: "Попередження й примітки за рівнем проєкту. Виміряні, як і критичні.",
    outside: "Порушення правил, що не чинні за поточним профілем чи рівнем. Зберігаються, але в підсумки не йдуть.",
    unmapped: "Знахідки інструментів без відповідності правилу каталогу. Критичність — з інструмента; відповідність дописується у файл відповідностей проєкту.",
    human: "Правила, які перевіряє лише рев'ю чи ручна позначка. Тут твердження, а не заміри: вони старіють з новими комітами.",
  };

  function start(app) {
    var h = ui.el;
    var project = app.getAttribute("data-project");
    var state = { tab: "critical", filters: { pathPrefix: "", area: "", suite: "", onlyNew: false }, findings: [], fresh: [],
      titles: {}, coverage: null, areas: [], refocus: null };
    var view = h("div", { class: "stack" });
    var branch = new URLSearchParams(location.search).get("branch");
    var q = branch ? "?branch=" + encodeURIComponent(branch) : "";

    Promise.all([ui.fetchJson("/api/projects/" + project + "/findings" + q),
      ui.fetchJson("/api/projects/" + project + "/findings" + (q ? q + "&" : "?") + "new_only=true"),
      ui.fetchJson("/api/projects/" + project + "/summary" + q), ui.fetchJson("/api/catalogue")])
      .then(function (res) {
        state.findings = res[0].findings;
        state.fresh = res[1].findings.map(function (f) { return f.fingerprint; });
        state.coverage = res[2].coverage;
        res[3].rules.forEach(function (r) { state.titles[r.id] = r.title; if (state.areas.indexOf(r.area) < 0) state.areas.push(r.area); });
        state.areas.sort();
        ui.clear(app);
        app.appendChild(view);
        render();
      }).catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });

    function field(label, control) {
      return h("label", { class: "field" }, h("span", { class: "muted small" }, label), control);
    }

    function render() {
      ui.clear(view);
      var human = humanRules(state.coverage, state.titles);
      var counts = tabCounts(state.findings, human.length);
      var tabs = h("div", { class: "tablist", role: "tablist", "aria-label": "Групи знахідок" }, TABS.map(function (t) {
        var btn = h("button", { type: "button", role: "tab", class: "tabbtn", "aria-selected": state.tab === t[0] ? "true" : "false" },
          t[1], h("span", { class: "count" }, String(counts[t[0]])));
        btn.addEventListener("click", function () { state.tab = t[0]; render(); });
        return btn;
      }));
      view.appendChild(tabs);
      view.appendChild(h("p", { class: "muted small" }, HINTS[state.tab]));
      var suites = []; state.findings.forEach(function (f) { if (suites.indexOf(f.suite) < 0) suites.push(f.suite); });
      var path = h("input", { type: "text", "aria-label": "Шлях починається з", placeholder: "напр. web/src/contexts/", value: state.filters.pathPrefix });
      var area = h("select", null, [h("option", { value: "" }, "Усі області")].concat(state.areas.map(function (a) {
        return h("option", { value: a, selected: a === state.filters.area }, a); })));
      var suite = h("select", null, [h("option", { value: "" }, "Усі набори")].concat(suites.sort().map(function (s) {
        return h("option", { value: s, selected: s === state.filters.suite }, s); })));
      var onlyNew = h("input", { type: "checkbox", checked: state.filters.onlyNew });
      path.addEventListener("input", function () { state.filters.pathPrefix = path.value; state.refocus = path.selectionStart; render(); });
      area.addEventListener("change", function () { state.filters.area = area.value; render(); });
      suite.addEventListener("change", function () { state.filters.suite = suite.value; render(); });
      onlyNew.addEventListener("change", function () { state.filters.onlyNew = onlyNew.checked; render(); });
      var filters = h("aside", { class: "card stack side-narrow", "aria-label": "Фільтри" }, field("Шлях починається з", path),
        field("Область", area), field("Набір", suite), h("label", { class: "check" }, onlyNew, " Лише нові відносно попереднього прогону"));
      var list = h("section", { class: "stack", "aria-label": "Знахідки за правилами" });
      if (state.tab === "human") {
        list.appendChild(h("article", { class: "card stack" }, h("h2", null, "Перевіряється людиною — " + human.length + " " + ui.plural(human.length, "правило", "правила", "правил")),
          h("ul", { class: "plain" }, human.map(function (r) {
            return h("li", null, h("a", { class: "mono", href: "/catalogue/rules/" + r.ruleId }, r.ruleId), " " + r.title); }))));
      } else {
        var v = visibleGroups(state.findings, state.tab, state.filters, { titles: state.titles, project: project, newFingerprints: state.fresh });
        if (v.empty) list.appendChild(h("div", { class: "empty" }, "Знахідок немає."));
        v.groups.forEach(function (g) { list.appendChild(groupCard(g)); });
      }
      view.appendChild(h("div", { class: "cols" }, filters, h("div", { class: "main" }, list)));
      if (state.refocus !== null) {  // the list was rebuilt while typing: put the caret back where it was
        path.focus();
        path.setSelectionRange(state.refocus, state.refocus);
        state.refocus = null;
      }
    }

    function groupCard(g) {
      var sev = g.severity === "critical" ? ["badge-cr", "критична"] : g.severity === "warning" ? ["badge-wa", "попередження"] : ["badge-no", "примітка"];
      return h("article", { class: "card group" },
        h("header", { class: "group-head stack-sm" },
          h("div", { class: "row-wrap" }, h("span", { class: "badge " + sev[0] }, sev[1]),
            g.ruleId ? h("a", { class: "mono", href: "/catalogue/rules/" + g.ruleId }, g.ruleId) : h("span", { class: "mono muted" }, "без правила"),
            h("h2", { class: "grow" }, g.title), h("span", { class: "muted small" }, g.count + " " + ui.plural(g.count, "місце", "місця", "місць"))),
          h("div", { class: "row-wrap muted small" }, h("span", null, "критичність: " + (SOURCE[g.severitySource] || g.severitySource)), h("span", null, ui.plural(g.suites.length, "набір", "набори", "наборів") + ": " + g.suites.join(", ")))),
        h("ul", { class: "plain items" }, g.items.map(function (i) {
          return h("li", { class: "item stack-sm" },
            h("div", { class: "row-wrap" }, h("span", { class: "mono break" }, i.location), i.suite ? h("span", { class: "muted small" }, "набір " + i.suite) : null, i.testId ? h("span", { class: "muted small mono break" }, "тест " + i.testId) : null,
              i.isNew ? h("span", { class: "badge badge-ac" }, "нова") : null),
            h("span", null, i.message),
            h("div", { class: "row-wrap small" }, h("a", { href: i.runHref }, "прогін #" + i.runId), h("a", { href: i.rawHref }, "сирий звіт")));
        })));
    }
  }

  var api = { tabOf: tabOf, tabCounts: tabCounts, filterFindings: filterFindings, groupByRule: groupByRule,
    visibleGroups: visibleGroups, humanRules: humanRules, locationOf: locationOf };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "findings") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
