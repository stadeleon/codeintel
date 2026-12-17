/* Main (projects): a card per project of the registry. The pure functions come first; the DOM layer runs only when
   the page container is there. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;

  function catalogueState(listing) {
    return listing && listing.version ? "ready" : "missing";
  }

  function newestAt(suites) {
    var best = null;
    suites.forEach(function (s) {
      if (s.received_at && (best === null || new Date(s.received_at).getTime() > new Date(best).getTime())) best = s.received_at;
    });
    return best;
  }

  function trendModel(trend) {
    if (!trend || !trend.length) return null;
    var critical = trend.map(function (d) { return d.critical; });
    var remarks = trend.map(function (d) { return d.warning; });
    var last = trend.length - 1;
    var description = "Тренд за " + trend.length + " дн.: критичних з " + critical[0] + " до " + critical[last] +
      ", зауважень з " + remarks[0] + " до " + remarks[last];
    return { dates: trend.map(function (d) { return d.date; }), critical: critical, remarks: remarks,
      description: description };
  }

  function sparkPath(values, width, height, max) {
    if (!values || !values.length) return "";
    var y = function (v) { return max > 0 ? height - (v * height) / max : height; };
    var fmt = function (n) { return String(Number(n.toFixed(1))); };
    if (values.length === 1) return "M0," + fmt(y(values[0])) + " L" + fmt(width) + "," + fmt(y(values[0]));
    return values.map(function (v, i) {
      return (i === 0 ? "M" : "L") + fmt((i * width) / (values.length - 1)) + "," + fmt(y(v));
    }).join(" ");
  }

  function cardModel(project, summary, latestVersionId, versions) {
    var t = ui.totals(project.summary);
    var unconfirmed = !project.confirmed;
    var suites = summary ? summary.suites || [] : [];
    var stale = suites.filter(function (s) { return s.stale; }).length;
    var human = summary && summary.coverage ? Number((summary.coverage.totals || {}).human) || 0 : 0;
    var notes = [];
    if (stale > 0) notes.push({ kind: "stale", count: stale });
    if (human > 0) notes.push({ kind: "human", count: human });
    var version = project.catalogue_version;
    return {
      key: project.key, title: project.title, href: "/p/" + project.key, unconfirmed: unconfirmed,
      profile: project.profile, approaches: project.approaches, level: project.level,
      levelLabel: project.level, pending: !!project.pending, setBy: project.set_by || null, branch: project.branch,
      critical: t.critical, remarks: t.remarks, unmapped: t.unmapped,
      catalogue: { version: version, label: ui.catalogueLabel(versions, version), newer: latestVersionId != null && version != null && latestVersionId > version },
      staleSuites: stale, notes: notes, lastRunAt: newestAt(suites),
      empty: summary !== null && summary !== undefined && suites.length === 0,
      trend: summary ? trendModel(summary.trend) : null,
    };
  }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  function noteText(n) {
    if (n.kind === "stale") return ui.plural(n.count, "Застарілий набір", "Застарілі набори", "Застарілих наборів") + ": " + n.count + " — коміт набору не збігається з головою гілки";
    return n.count + " " + ui.plural(n.count, "правило", "правила", "правил") + " перевіряє людина — у лічильники не входять";
  }

  function sparkline(model) {
    var max = Math.max.apply(null, model.critical.concat(model.remarks).concat([1]));
    var svg = ui.svg("svg", { viewBox: "0 0 280 48", preserveAspectRatio: "none", class: "spark", role: "img",
      "aria-label": model.description });
    [["remarks", "spark-wa"], ["critical", "spark-cr"]].forEach(function (pair) {
      svg.appendChild(ui.svg("path", { d: sparkPath(model[pair[0]], 280, 46, max), class: pair[1] }));
    });
    return svg;
  }

  function renderCard(card, now, latest) {
    var h = ui.el;
    var head = h("div", { class: "card-head" },
      h("div", { class: "card-title" },
        h("h2", null, h("a", { href: card.href }, card.title)),
        h("span", { class: "mono muted small" }, card.key)),
      card.pending ? h("a", { class: "badge badge-wa", href: card.href + "/discovery" }, "discovery бачить зміни") : null);
    var profile = h("div", { class: "stack-sm" },
      h("span", { class: "strong" }, card.profile + (card.approaches.length ? " · " + card.approaches.join(" + ") : "")
        + " · " + card.levelLabel),
      h("span", { class: "muted small" }, "каталог ", h("span", { class: "mono", title: card.catalogue.label.title }, card.catalogue.label.short),
        " ", card.catalogue.newer ? h("span", { class: "badge badge-ac" }, "є новіша " + latest.short) : null));
    var body;
    if (card.empty) {
      body = h("div", { class: "empty" }, h("span", { class: "strong" }, "Прогонів ще немає"),
        h("span", { class: "muted" }, "Результати надсилає агент після своїх перевірок (MCP ", h("span", { class: "mono" }, "run_submit"),
          ") або власник скриптом ", h("span", { class: "mono" }, "bin/rules-report.sh"), " на хості."));
    } else {
      body = h("div", { class: "stack" },
        h("div", { class: "row-between muted small" },
          h("span", null, "гілка ", h("span", { class: "mono" }, card.branch), " · головна"),
          h("span", null, card.lastRunAt ? ui.formatDate(card.lastRunAt, now) : "—")),
        h("div", { class: "tiles" },
          h("a", { class: "tile tile-cr", href: card.href + "/findings" }, h("span", { class: "tile-label" }, "Критичні"),
            h("span", { class: "tile-num" }, ui.formatCount(card.critical))),
          h("a", { class: "tile tile-wa", href: card.href + "/findings" }, h("span", { class: "tile-label" }, "Зауваження"),
            h("span", { class: "tile-num" }, ui.formatCount(card.remarks)))),
        card.trend ? h("div", { class: "stack-sm" }, h("span", { class: "muted small" }, "14 днів, головна гілка"),
          sparkline(card.trend)) : null,
        h("ul", { class: "notes" }, card.notes.map(function (n) { return h("li", null, noteText(n)); })));
    }
    return h("article", { class: "card stack" }, head, profile, h("hr", { class: "rule" }), body,
      h("a", { class: "card-link", href: card.href }, "Огляд проєкту →"));
  }

  function renderMissing() {
    var h = ui.el;
    return h("section", { class: "card center stack" },
      h("h2", null, "Каталог правил ще не імпортовано"),
      h("p", { class: "muted" }, "Без каталогу не видно, які правила чинні, тож проєкти й прогони не показуються. " +
        "Дерево dev-rules має бути чистим: версія каталогу — це SHA коміту."),
      h("p", { class: "muted small" }, "На хості: ", h("span", { class: "mono" }, "services/rules/import-catalogue.sh")));
  }

  function start(app) {
    var h = ui.el;
    var now = ui.nowIso();
    Promise.all([ui.fetchJson("/api/catalogue"), ui.fetchJson("/api/projects")]).then(function (res) {
      var listing = res[0], projects = res[1].projects;
      ui.clear(app);
      app.appendChild(h("div", { class: "stack-sm" }, h("h1", { class: "page-h1" }, "Проєкти"),
        h("p", { class: "lead" }, "Стан архітектурних правил у кожному проєкті окремо. Сторінка показує результати " +
          "перевірок і нічого не блокує: злиття вирішують ворота самого проєкту.")));
      if (catalogueState(listing) === "missing") {
        app.appendChild(renderMissing());
        return;
      }
      var v = listing.version;
      app.appendChild(h("section", { class: "bar", "aria-label": "Каталог" },
        h("span", { class: "strong" }, "Каталог dev-rules"), h("span", { class: "mono" }, ui.shortSha(v.sha)),
        h("span", { class: "muted" }, ui.formatCount(v.rule_count) + " " + ui.plural(v.rule_count, "правило", "правила", "правил") + " · імпортовано " + ui.formatDate(v.imported_at, now)),
        h("span", { class: "spacer" }), h("a", { class: "strong", href: "/catalogue" }, "Відкрити каталог →")));
      var grid = h("div", { class: "grid" });
      app.appendChild(grid);
      var latest = listing.versions.reduce(function (m, x) { return Math.max(m, x.id); }, 0);
      projects.forEach(function (p) {
        var slot = h("div", { class: "card loading" }, "Завантаження…");
        grid.appendChild(slot);
        ui.fetchJson("/api/projects/" + p.key + "/summary").then(function (summary) {
          slot.replaceWith(renderCard(cardModel(p, summary, latest, listing.versions), now, ui.catalogueLabel(listing.versions, latest)));
        }).catch(function (e) { slot.replaceWith(ui.flash(e.message)); });
      });
    }).catch(function (e) {
      ui.clear(app);
      app.appendChild(ui.flash(e.message));
    });
  }

  var api = { catalogueState: catalogueState, cardModel: cardModel, trendModel: trendModel, sparkPath: sparkPath };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "main") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
