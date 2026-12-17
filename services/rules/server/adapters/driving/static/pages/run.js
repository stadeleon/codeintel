/* Run details: metadata, findings, the stored raw report, other runs of the suite. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;

  function statusModel(run) {
    if (run.status === "invalid") return { key: "invalid", reason: run.reason || "Звіт непридатний: сервіс не зберіг причину." };
    if (run.status === "error") return { key: "error", reason: run.reason || "Інструмент завершився з помилкою без звіту." };
    return { key: run.status, reason: null };
  }

  function metadataRows(run, versions) {
    return [
      { key: "suite", value: run.suite },
      { key: "tool", value: run.tool_version ? run.tool + " " + run.tool_version : run.tool },
      { key: "branch", value: run.branch },
      { key: "commit", value: ui.shortSha(run.commit) },
      { key: "dirty", value: run.dirty ? "так" : "ні" },
      { key: "trigger", value: run.trigger },
      { key: "startedAt", value: ui.formatDate(run.started_at) },
      { key: "receivedAt", value: ui.formatDate(run.received_at) },
      { key: "catalogueVersion", value: ui.catalogueLabel(versions, run.catalogue_version === undefined ? null : run.catalogue_version).short },
      { key: "settingsHash", value: run.settings_hash ? run.settings_hash.slice(0, 12) : "—" },
      { key: "mappingHash", value: run.mapping_hash ? run.mapping_hash.slice(0, 12) : "—" },
      { key: "format", value: run.format },
    ];
  }

  function rawReport(run, project) {
    return { available: !!run.has_raw, href: "/api/projects/" + project + "/runs/" + run.id + "/raw" };
  }

  function otherRuns(runs, current, project) {
    var key = project || current.project;
    return runs.filter(function (r) { return r.suite === current.suite && r.id !== current.id; })
      .sort(function (a, b) { return b.id - a.id; })
      .map(function (r) {
        return { id: r.id, href: "/p/" + key + "/runs/" + r.id, status: r.status,
          reason: r.status === "invalid" || r.status === "error" ? (r.reason || statusModel(r).reason) : null };
      });
  }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var LABEL = { suite: "Набір", tool: "Інструмент", branch: "Гілка", commit: "Коміт", dirty: "Незакомічені зміни", trigger: "Запуск",
    startedAt: "Почато", receivedAt: "Отримано", catalogueVersion: "Каталог", settingsHash: "Хеш налаштувань",
    mappingHash: "Хеш відповідностей", format: "Формат" };
  var MONO = { branch: 1, commit: 1, settingsHash: 1, mappingHash: 1, format: 1 };
  var STATUS = { ok: ["badge-ok", "виконано"], failed: ["badge-cr", "інструмент не завершив"], invalid: ["badge-wa", "непридатний звіт"],
    error: ["badge-no", "помилка інструмента"] };

  function start(app) {
    var h = ui.el;
    var project = app.getAttribute("data-project");
    var id = app.getAttribute("data-run");
    Promise.all([ui.fetchJson("/api/projects/" + project + "/runs/" + id), ui.fetchJson("/api/projects/" + project + "/runs"), ui.fetchJson("/api/catalogue")])
      .then(function (res) {
        var run = res[0];
        var st = statusModel(run);
        var raw = rawReport(run, project);
        var t = ui.totals(run.counts);
        ui.clear(app);
        app.appendChild(h("a", { href: "/p/" + project, class: "small" }, "← Набори"));
        app.appendChild(h("div", { class: "row-wrap" }, h("h1", { class: "page-h1" }, "Прогін #" + run.id + " · " + run.suite),
          h("span", { class: "badge " + STATUS[st.key][0] }, STATUS[st.key][1] + (t.critical ? " · критичних: " + t.critical : ""))));
        if (st.reason) app.appendChild(h("p", { class: "hint-box" }, st.reason));
        app.appendChild(h("section", { class: "card stack", "aria-labelledby": "md-h" }, h("h2", { id: "md-h" }, "Метадані"),
          h("dl", { class: "meta" }, metadataRows(run, res[2].versions).map(function (r) {
            return h("div", { class: "meta-item" }, h("dt", { class: "muted small" }, LABEL[r.key]),
              h("dd", { class: MONO[r.key] ? "mono" : "" }, String(r.value === null || r.value === undefined ? "—" : r.value)));
          }))));
        app.appendChild(h("section", { class: "card stack", "aria-labelledby": "fd-h" }, h("h2", { id: "fd-h" }, "Знахідки · " + run.findings.length),
          run.tests_total != null ? h("p", { class: "muted small" }, "тестів у звіті: " + run.tests_total + (run.tests_skipped ? " · пропущено " + run.tests_skipped : "")) : null,
          run.findings.length ? h("ul", { class: "plain stack" }, run.findings.map(function (f) {
            return h("li", { class: "stack-sm" }, h("div", { class: "row-wrap" }, h("span", { class: "badge " + (f.severity === "critical" ? "badge-cr" : "badge-wa") }, f.severity),
              f.rule_id ? h("a", { class: "mono", href: "/catalogue/rules/" + f.rule_id }, f.rule_id) : h("span", { class: "muted mono" }, f.raw_rule),
              f.outside_profile ? h("span", { class: "badge badge-no" }, "поза профілем") : null),
            h("span", { class: "mono small break" }, f.test_id || f.path || "—"), h("span", null, f.message),
            h("span", { class: "muted small" }, "критичність: " + f.severity_source));
          })) : h("p", { class: "muted small" }, "Знахідок немає.")));
        app.appendChild(h("section", { class: "card stack", "aria-labelledby": "rw-h" }, h("h2", { id: "rw-h" }, "Сирий звіт"),
          raw.available ? h("a", { class: "btn", href: raw.href }, "Завантажити") : h("p", { class: "muted small" }, "Сирого звіту немає: його не було або мине термін зберігання.")));
        var others = otherRuns(res[1].runs, run, project);
        app.appendChild(h("section", { class: "card stack", "aria-labelledby": "ot-h" }, h("h2", { id: "ot-h" }, "Інші прогони набору"),
          others.length ? h("ul", { class: "plain stack-sm" }, others.map(function (o) {
            return h("li", { class: "stack-sm" }, h("a", { href: o.href }, "#" + o.id), " ", h("span", { class: "badge " + STATUS[o.status][0] }, STATUS[o.status][1]),
              o.reason ? h("span", { class: "muted small" }, o.reason) : null);
          })) : h("p", { class: "muted small" }, "Інших прогонів цього набору немає.")));
      }).catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });
  }

  var api = { statusModel: statusModel, metadataRows: metadataRows, rawReport: rawReport, otherRuns: otherRuns };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "run") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
