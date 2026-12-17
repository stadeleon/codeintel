/* Rule card: severity per level, where the rule applies, history between catalogue versions. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;
  var LEVELS = ["baseline", "standard", "strict"];

  function levelRows(rule) {
    var own = LEVELS.indexOf(rule.level);
    return LEVELS.map(function (level, i) {
      if (i < own) return { level: level, severity: null };
      for (var j = i; j >= 0; j--) if (rule.severity[LEVELS[j]]) return { level: level, severity: rule.severity[LEVELS[j]] };
      return { level: level, severity: null };
    });
  }

  function usageRows(appliesIn) {
    return appliesIn.map(function (x) {
      return { project: x.project, applicable: x.applicable, findings: x.findings, href: "/p/" + x.project + "/findings" };
    });
  }

  function historyRows(history) {
    return history.map(function (h, i) {
      return { version: h.version, sha: ui.shortSha(h.sha), hash: h.hash, changed: i > 0 && h.hash !== history[i - 1].hash };
    });
  }

  function docRef(doc) {
    if (!doc) return null;
    var parts = doc.split("#");
    return { file: parts[0], anchor: parts.length > 1 ? parts[1] : null };
  }

  function titleLine(rule) { return rule.id + " · " + rule.area; }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var SEV = { critical: ["badge-cr", "критична"], warning: ["badge-wa", "попередження"], note: ["badge-no", "примітка"] };

  function start(app) {
    var h = ui.el;
    var id = app.getAttribute("data-rule");
    ui.fetchJson("/api/catalogue/rules/" + id).then(function (rule) {
      ui.clear(app);
      var doc = docRef(rule.doc);
      app.appendChild(h("nav", { class: "crumbs", "aria-label": "Шлях" }, h("a", { href: "/catalogue" }, "Каталог правил"),
        h("span", { "aria-hidden": "true" }, "/"), h("span", { class: "here" }, rule.id)));
      app.appendChild(h("div", { class: "stack-sm" }, h("span", { class: "mono muted" }, titleLine(rule)), h("h1", { class: "page-h1" }, rule.title),
        h("div", { class: "row-wrap" }, rule.check_kinds.map(function (k) { return h("span", { class: "badge badge-no" }, k); }),
          rule.optional ? h("span", { class: "badge badge-wa" }, "опційне") : null)));
      app.appendChild(h("div", { class: "cols" },
        h("div", { class: "main" },
          h("section", { class: "card stack" }, h("h2", null, "Правило"), h("p", null, ui.inlineMd(rule.statement || "—")),
            doc ? h("p", { class: "muted small" }, "Джерело: ", h("span", { class: "mono" }, doc.file + (doc.anchor ? "#" + doc.anchor : "")), " у dev-rules") : null),
          rule.why ? h("section", { class: "card stack" }, h("h2", null, "Чому"), h("p", null, ui.inlineMd(rule.why))) : null,
          rule.how ? h("section", { class: "card stack" }, h("h2", null, "Як перевірити"), h("p", null, ui.inlineMd(rule.how))) : null,
          h("section", { class: "card stack" }, h("h2", null, "Історія між версіями"), h("ul", { class: "plain stack-sm" },
            historyRows(rule.history).map(function (r, i) {
              return h("li", null, h("span", { class: "mono" }, r.sha), " · v" + r.version + " — " + (i === 0 ? "уперше в каталозі" : r.changed ? "змінено" : "без змін"));
            })))),
        h("aside", { class: "side" },
          h("section", { class: "card stack" }, h("h2", null, "Критичність за рівнями"), h("ul", { class: "plain stack-sm" }, levelRows(rule).map(function (r) {
            return h("li", { class: "row-between" }, h("span", { class: "mono" }, r.level),
              r.severity ? h("span", { class: "badge " + SEV[r.severity][0] }, SEV[r.severity][1]) : h("span", { class: "muted" }, "не діє"));
          }))),
          h("section", { class: "card stack" }, h("h2", null, "У проєктах"), h("ul", { class: "plain stack-sm" }, usageRows(rule.applies_in).map(function (r) {
            return h("li", { class: "row-between" }, h("a", { href: r.href }, r.project),
              h("span", { class: "muted small" }, r.applicable ? "чинне · знахідок: " + r.findings : "не чинне"));
          }))))));
    }).catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });
  }

  var api = { levelRows: levelRows, usageRows: usageRows, historyRows: historyRows, docRef: docRef, titleLine: titleLine };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "rule") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
