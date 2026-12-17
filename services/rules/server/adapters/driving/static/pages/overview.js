/* Overview of one project: counters, coverage, suites of the branch, first recommendations. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;

  function counters(summary) {
    var t = ui.totals(summary.counts);
    return { critical: t.critical, remarks: t.remarks, unmapped: t.unmapped, outsideProfile: t.outsideProfile,
      href: "/p/" + summary.project + "/findings" };
  }

  /** The status of a suite for the table: the tool's trouble first, then staleness, then what the run found. */
  function pillOf(suite) {
    if (suite.status === "error") return "error";
    if (suite.status === "invalid") return "invalid";
    if (suite.stale) return "stale";
    if (suite.status === "failed") return "failed";
    var t = ui.totals(suite.counts);
    if (t.critical > 0) return "findings";
    if (t.remarks > 0) return "remarks";
    return "passed";
  }

  function suiteRows(summary, now) {
    return summary.suites.slice().sort(function (a, b) { return a.suite < b.suite ? -1 : a.suite > b.suite ? 1 : 0; })
      .map(function (s) {
        return { suite: s.suite, tool: s.tool, commit: ui.shortSha(s.commit), runId: s.run_id,
          href: "/p/" + summary.project + "/runs/" + s.run_id, pill: pillOf(s), stale: !!s.stale,
          age: ui.formatAge(s.received_at, now), dirty: !!s.dirty, testsTotal: s.tests_total == null ? null : s.tests_total, testsSkipped: s.tests_skipped || 0,
          branchHead: ui.shortSha(s.branch_head) };
      });
  }

  /** Whole percents that add up to 100 (largest remainder), 0 everywhere when there is nothing to split. */
  function percents(counts) {
    var total = counts.reduce(function (a, b) { return a + b; }, 0);
    if (total === 0) return counts.map(function () { return 0; });
    var raw = counts.map(function (c) { return (c * 100) / total; });
    var floor = raw.map(Math.floor);
    var left = 100 - floor.reduce(function (a, b) { return a + b; }, 0);
    raw.map(function (r, i) { return { i: i, frac: r - floor[i] }; })
      .sort(function (a, b) { return b.frac - a.frac || a.i - b.i; })
      .slice(0, left).forEach(function (x) { floor[x.i] += 1; });
    return floor;
  }

  function coverageModel(coverage) {
    var t = (coverage && coverage.totals) || {};
    var passed = Number(t.passed) || 0, failed = Number(t.failed) || 0;
    var notChecked = Number(t.not_checked) || 0, human = Number(t.human) || 0;
    var measured = passed + failed, review = 0;  // review claims arrive with the third phase
    var shares = percents([measured, review, notChecked]);
    return { applicable: measured + review + notChecked + human, measured: measured, passed: passed, failed: failed,
      review: review, notChecked: notChecked, human: human,
      segments: [{ key: "measured", count: measured, percent: shares[0] }, { key: "review", count: review, percent: shares[1] },
        { key: "notChecked", count: notChecked, percent: shares[2] }] };
  }

  function branchOptions(runs, mainBranch) {
    var by = {};
    runs.forEach(function (r) {
      var e = by[r.branch] || (by[r.branch] = { runs: 0, at: 0 });
      e.runs += 1;
      e.at = Math.max(e.at, new Date(r.received_at).getTime());
    });
    var others = Object.keys(by).filter(function (b) { return b !== mainBranch; })
      .sort(function (a, b) { return by[b].at - by[a].at || (a < b ? -1 : 1); });
    return [mainBranch].concat(others).map(function (b) {
      return { branch: b, main: b === mainBranch, runs: by[b] ? by[b].runs : 0 };
    });
  }

  /** Rows of the stack card: a language line and the frameworks per code root. */
  function stackRows(stack) {
    if (!stack) return { languages: [], roots: [] };
    return { languages: (stack.languages || []).map(function (l) { return l.language + " " + Math.round(l.share * 100) + " %"; }),
      roots: (stack.roots || []).map(function (r) {
        return { path: r.path, frameworks: (r.frameworks || []).map(function (f) { return f.name + " " + f.version; }) };
      }) };
  }

  function recommendationList(recs, limit) {
    var n = limit === undefined ? 5 : limit;
    return { items: recs.slice(0, n), total: recs.length, more: recs.length > n };
  }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var PILLS = { error: ["badge-no", "помилка"], invalid: ["badge-wa", "непридатний звіт"], stale: ["badge-no", "застарілий"],
    failed: ["badge-cr", "інструмент не завершив"], findings: ["badge-cr", "є знахідки"], remarks: ["badge-wa", "є зауваження"],
    passed: ["badge-ok", "пройшов"] };

  function start(app) {
    var h = ui.el;
    var project = app.getAttribute("data-project");
    var branch = new URLSearchParams(location.search).get("branch");
    var now = ui.nowIso();
    var stack = null;
    /** The stack comes from the latest successful discovery; without one the card says so (never an error of the page). */
    function latestStack(key) {
      return ui.fetchJson("/api/projects/" + key + "/discoveries?limit=30").then(function (hist) {
        var ok = hist.discoveries.filter(function (d) { return d.status === "ok"; })[0];
        return ok ? ui.fetchJson("/api/projects/" + key + "/discoveries/" + ok.id) : null;
      }).then(function (d) { return d ? { stack: stackRows(d.stack), id: d.id, commit: d.commit } : null; }, function () { return null; });
    }
    Promise.all([ui.fetchJson("/api/projects/" + project), ui.fetchJson("/api/projects/" + project + "/runs"),
      ui.fetchJson("/api/projects/" + project + "/summary" + (branch ? "?branch=" + encodeURIComponent(branch) : "")),
      ui.fetchJson("/api/catalogue"), latestStack(project)])
      .then(function (res) {
        stack = res[4];
        render(app, res[0], res[1].runs, res[2], now, res[3].versions);
      })
      .catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });
    function render(container, info, runs, summary, nowIso, versions) {
      ui.clear(container);
      var opts = branchOptions(runs, info.branch);
      var select = h("select", { id: "branch" }, opts.map(function (o) {
        return h("option", { value: o.branch, selected: o.branch === summary.branch }, o.branch + (o.main ? " · головна" : " · " + o.runs + " " + ui.plural(o.runs, "прогін", "прогони", "прогонів")));
      }));
      select.addEventListener("change", function () { location.search = "?branch=" + encodeURIComponent(select.value); });
      container.appendChild(h("div", { class: "row-wrap" }, h("label", { class: "inline-label" }, "Гілка ", select),
        h("span", { class: "muted small" }, "стан на коміт ", h("span", { class: "mono" }, ui.shortSha(summary.branch_head)),
          " · рівень " + info.settings.level + ", каталог ", h("span", { class: "mono", title: ui.catalogueLabel(versions, info.settings.catalogue_version).title }, ui.catalogueLabel(versions, info.settings.catalogue_version).short))));
      var c = counters(summary);
      var cov = coverageModel(summary.coverage);
      var rows = suiteRows(summary, nowIso);
      var recs = recommendationList(summary.recommendations);
      var main = h("div", { class: "main" },
        h("section", { class: "tiles tiles-big", "aria-label": "Виміряні результати" },
          h("a", { class: "tile tile-cr", href: c.href }, h("span", { class: "tile-label" }, "Критичні"),
            h("span", { class: "tile-num tile-num-big" }, ui.formatCount(c.critical))),
          h("a", { class: "tile tile-wa", href: c.href }, h("span", { class: "tile-label" }, "Зауваження"),
            h("span", { class: "tile-num tile-num-big" }, ui.formatCount(c.remarks)),
            h("span", { class: "tile-sub" }, "не зіставлено: " + c.unmapped + " · поза профілем: " + c.outsideProfile))),
        h("section", { class: "band band-hu", "aria-labelledby": "hu-h" },
          h("h2", { id: "hu-h" }, "Перевіряється людиною — " + cov.human + " " + ui.plural(cov.human, "правило", "правила", "правил")),
          h("p", { class: "small" }, "Рев'ю чи ручна позначка. Це твердження, а не замір: у «Критичні» й «Зауваження» не входить. " +
            "Тримається: 0 · порушено: 0 · без твердження: " + cov.human + " (твердження з'являться у третій фазі).")),
        coverageCard(cov), suitesCard(rows));
      var side = h("aside", { class: "side" }, recommendationsCard(recs, project), stackCard());
      container.appendChild(h("div", { class: "cols" }, main, side));
    }
    function coverageCard(cov) {
      var names = { measured: "Виміряно", review: "Твердження рев'ю", notChecked: "Не перевірено" };
      var bar = ui.svg("svg", { viewBox: "0 0 100 2", preserveAspectRatio: "none", class: "cov-bar", role: "img",
        "aria-label": "Виміряно " + cov.measured + ", твердження рев'ю " + cov.review + ", не перевірено " + cov.notChecked });
      var x = 0;  // widths are SVG attributes: no inline style under the CSP
      cov.segments.forEach(function (s) {
        if (s.percent === 0) return;
        bar.appendChild(ui.svg("rect", { x: x, y: 0, width: Math.max(s.percent - 0.4, 0.1), height: 2, class: "cov-" + s.key }));
        x += s.percent;
      });
      var parts = cov.segments.map(function (s) {
        return h("div", { class: "stack-sm" }, h("span", { class: "muted small" }, h("span", { class: "dot cov-" + s.key }), " " + names[s.key]),
          h("b", { class: "big" }, String(s.count)));
      });
      // the machine-checkable parts and the people-checked rules add up to the number of rules in force
      parts.push(h("div", { class: "stack-sm" }, h("span", { class: "muted small" }, h("span", { class: "dot cov-human" }), " Перевіряє людина"),
        h("b", { class: "big" }, String(cov.human))));
      var legend = h("div", { class: "cols4" }, parts);
      return h("section", { class: "card stack", "aria-labelledby": "cov-h" },
        h("div", { class: "row-between" }, h("h2", { id: "cov-h" }, "Покриття чинних правил"),
          h("span", { class: "muted small" }, "чинних правил: " + cov.applicable)), bar, legend);
    }
    function suitesCard(rows) {
      var body = rows.length ? h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Набір", "Інструмент", "Коміт", "Вік", "Тестів", "Статус"].map(function (t) {
          return h("th", { scope: "col" }, t);
        }))),
        h("tbody", null, rows.map(function (r) {
          var pill = PILLS[r.pill];
          return h("tr", null, h("td", null, h("a", { class: "strong", href: r.href }, r.suite)), h("td", { class: "muted" }, r.tool),
            h("td", { class: "mono" }, r.commit), h("td", { class: "muted" }, r.age), h("td", null, r.testsTotal == null ? "—" : String(r.testsTotal), r.testsSkipped ? h("span", { class: "muted small" }, " · пропущено " + r.testsSkipped) : null),
            h("td", null, h("span", { class: "badge " + pill[0] }, pill[1]), r.dirty ? h("span", { class: "badge badge-no" }, "невідтворюваний") : null));
        })))) : h("div", { class: "empty" }, "На цій гілці прогонів ще немає.");
      return h("section", { class: "card stack", "aria-labelledby": "su-h" },
        h("div", { class: "row-between" }, h("h2", { id: "su-h" }, "Набори перевірок"),
          h("span", { class: "muted small" }, "застарілий — коміт набору не збігається з головою гілки")), body);
    }
    function recommendationsCard(recs, key) {
      return h("section", { class: "card stack", "aria-labelledby": "rec-h" },
        h("h2", { id: "rec-h" }, "Що робити першим" + (recs.total ? " (" + recs.total + ")" : "")),
        recs.items.length ? h("ol", { class: "recs" }, recs.items.map(function (r) {
          return h("li", null, h("span", { class: "badge badge-no" }, r.kind), " ", h("span", null, r.text));
        })) : h("p", { class: "muted small" }, "Рекомендацій поки немає."),
        recs.more ? h("a", { href: "/p/" + key + "/findings" }, "Усі " + recs.total + " →") : null);
    }
    function stackCard() {
      if (!stack) return h("section", { class: "card stack", "aria-labelledby": "st-h" }, h("h2", { id: "st-h" }, "Стек"),
        h("p", { class: "muted small" }, "Discovery ще не відпрацював для цього проєкту."));
      return h("section", { class: "card stack", "aria-labelledby": "st-h" }, h("h2", { id: "st-h" }, "Стек"),
        h("p", { class: "small" }, stack.stack.languages.join(" · ") || "—"),
        h("ul", { class: "plain stack-sm small" }, stack.stack.roots.map(function (r) {
          return h("li", null, h("span", { class: "mono" }, r.path), " — " + (r.frameworks.length ? r.frameworks.join(", ") : "без відомих фреймворків")); })),
        h("a", { href: "/p/" + project + "/discovery" }, "Докладно — структура й стек →"));
    }
  }

  var api = { counters: counters, suiteRows: suiteRows, pillOf: pillOf, coverageModel: coverageModel,
    branchOptions: branchOptions, recommendationList: recommendationList, stackRows: stackRows };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "overview") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
