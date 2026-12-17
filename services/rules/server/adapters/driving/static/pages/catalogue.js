/* Catalogue: rules by group tabs, collapsible category cards, filters. The filters use the applicability semantics of
   the domain (DESIGN 3.3). The active tab lives in the URL hash (#group=<id>). */
(function (root) {
  "use strict";
  var ui = root.RulesUI;
  var LEVELS = ["baseline", "standard", "strict"];
  var HUMAN = ["review", "manual"];
  var SHORT = { all: "Усі", process: "Процес", quality: "Якість", architecture: "Архітектура", "security-tools": "Безпека" };
  /** Short tab label: an own entry of SHORT, never an inherited property of the object (a group called «constructor»). */
  function shortName(id, title) { return Object.prototype.hasOwnProperty.call(SHORT, id) ? SHORT[id] : (title || id); }

  function rank(level) { return LEVELS.indexOf(level); }

  /** Severity of a rule at a level: the nearest lower key; null below the rule's own level (it does not apply). */
  function severityAt(rule, level) {
    if (rank(level) < rank(rule.level)) return null;
    for (var i = rank(level); i >= 0; i--) if (rule.severity[LEVELS[i]]) return rule.severity[LEVELS[i]];
    return null;
  }

  function searchRules(rules, query) {
    var q = (query || "").trim().toLowerCase();
    if (!q) return rules.slice();
    return rules.filter(function (r) { return r.id.toLowerCase().indexOf(q) >= 0 || r.title.toLowerCase().indexOf(q) >= 0; });
  }

  function ancestors(tax, profile) {
    var extend = {};
    tax.profiles.forEach(function (p) { extend[p.id] = p.extends; });
    var out = [profile], cur = extend[profile];
    while (cur && out.indexOf(cur) < 0) { out.push(cur); cur = extend[cur]; }
    return out;
  }

  function matches(semantics, wanted, selected) {
    if (!wanted.length) return true;
    if (semantics === "all-of") return wanted.every(function (w) { return selected.indexOf(w) >= 0; });
    return wanted.some(function (w) { return selected.indexOf(w) >= 0; });
  }

  function on(v) { return v !== null && v !== undefined; }

  function filterRules(rules, filters, taxonomy) {
    var f = filters || {};
    var processSem = "any-of";
    ((taxonomy && taxonomy.dimensions) || []).forEach(function (d) { if (d.id === "process") processSem = d.semantics; });
    var anc = on(f.profile) && f.profile !== "" ? ancestors(taxonomy, f.profile) : null;
    var found = f.query ? searchRules(rules, f.query) : rules;
    return found.filter(function (r) {
      if (on(f.level) && f.level !== "" && rank(r.level) > rank(f.level)) return false;
      if (anc && r.profiles.length && !r.profiles.some(function (p) { return anc.indexOf(p) >= 0; })) return false;
      if (on(f.approaches) && !matches(taxonomy.approach_semantics, r.approaches, f.approaches)) return false;
      if (on(f.facets) && !matches(taxonomy.facet_semantics, r.facets, f.facets)) return false;
      if (on(f.process) && !matches(processSem, r.process, f.process)) return false;
      if (on(f.kind) && f.kind !== "" && r.check_kinds.indexOf(f.kind) < 0) return false;
      if (on(f.area) && f.area !== "" && r.area !== f.area) return false;
      if (on(f.severity) && f.severity !== "") {
        if (on(f.level) && f.level !== "") { if (severityAt(r, f.level) !== f.severity) return false; }
        else if (Object.keys(r.severity).map(function (k) { return r.severity[k]; }).indexOf(f.severity) < 0) return false;
      }
      return true;
    });
  }

  function kindTone(kind) { return HUMAN.indexOf(kind) >= 0 ? "human" : "machine"; }

  function summaryLine(rules) {
    var humanOnly = rules.filter(function (r) { return r.check_kinds.every(function (k) { return HUMAN.indexOf(k) >= 0; }); }).length;
    return { total: rules.length, machine: rules.length - humanOnly, humanOnly: humanOnly };
  }

  function facetOptions(rules, taxonomy) {
    var uniq = function (get) {
      var s = new Set();
      rules.forEach(function (r) { get(r).forEach(function (x) { if (x) s.add(x); }); });
      return Array.from(s).sort();
    };
    var processDim = taxonomy.dimensions.filter(function (d) { return d.id === "process"; })[0];
    return { levels: taxonomy.levels.slice(), profiles: taxonomy.profiles.map(function (p) { return p.id; }),
      approaches: taxonomy.approaches.map(function (a) { return a.id; }), facets: taxonomy.facets.map(function (x) { return x.id; }),
      process: processDim ? processDim.values.map(function (v) { return v.id; }) : [],
      kinds: uniq(function (r) { return r.check_kinds; }), severities: ["critical", "warning", "note"],
      areas: uniq(function (r) { return [r.area]; }) };
  }

  // ---- group tabs ------------------------------------------------------------------------------------------------
  /** The group a rule belongs to: its own `group`, else the group that lists its area. */
  function groupOf(rule, groups) {
    if (rule.group) return rule.group;
    var hit = groups.filter(function (g) { return Array.isArray(g.areas) && g.areas.indexOf(rule.area) >= 0; })[0];
    return hit ? hit.id : null;
  }

  /** «Усі» plus one tab per group; `count` = rules of `shown` in it (all rules when nothing filters). */
  function groupTabs(shown, groups) {
    var tabs = [{ id: "all", title: "Усі", short: SHORT.all, count: shown.length }];
    groups.forEach(function (g) {
      tabs.push({ id: g.id, title: g.title, short: shortName(g.id, g.title),
        count: shown.filter(function (r) { return groupOf(r, groups) === g.id; }).length });
    });
    return tabs;
  }

  /** Category cards of a tab: every area of the group (all groups for «Усі» or a search over all groups). Each card
      carries the rules that pass the filters (`shown`) out of all the rules of the area (`total`). */
  function cardsOf(allRules, shownRules, areas, groups, tabId) {
    var shownIds = new Set(shownRules.map(function (r) { return r.id; }));
    return areas.filter(function (a) { return tabId === "all" || a.group === tabId; }).map(function (a) {
      var group = groups.filter(function (g) { return g.id === a.group; })[0];
      var mine = allRules.filter(function (r) { return r.area === a.id; });
      return { id: a.id, title: a.title, group: a.group, groupTitle: group ? shortName(group.id, group.title) : "",
        total: mine.length, shown: mine.filter(function (r) { return shownIds.has(r.id); }),
        file: a.file };
    });
  }

  /** «N правил», or «k з N» while something filters. */
  function countLabel(card, filtering) {
    return filtering ? card.shown.length + " з " + card.total : card.total + " " + ui.plural(card.total, "правило", "правила", "правил");
  }

  /** The areas of the view that have no match: the «Без збігів: …» line. */
  function emptyAreas(cards) {
    return cards.filter(function (c) { return c.shown.length === 0; }).map(function (c) { return c.id; });
  }

  /** `#group=<id>` of the address: a known id, else «all». */
  function groupFromHash(hash, groups) {
    var m = /(?:^|[#&])group=([A-Za-z0-9_-]+)/.exec(hash || "");
    var id = m ? m[1] : "all";
    return id === "all" || groups.some(function (g) { return g.id === id; }) ? id : "all";
  }

  function hashFor(tabId) { return tabId === "all" ? "" : "#group=" + tabId; }

  /** How many filters are set (the number on the «Фільтри · N» button of a narrow screen). */
  function activeFilters(f) {
    var n = 0;
    ["level", "profile", "kind", "severity"].forEach(function (k) { if (on(f[k]) && f[k] !== "") n += 1; });
    ["approaches", "facets", "process"].forEach(function (k) { if (on(f[k])) n += 1; });
    return n;
  }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var SEV = { critical: ["badge-cr", "К"], warning: ["badge-wa", "П"], note: ["badge-no", "Пр"] };
  var EMPTY = function () { return { query: "", level: "", profile: "", approaches: null, facets: null, process: null, kind: "", severity: "" }; };

  function start(app) {
    var h = ui.el;
    var S = { listing: null, filters: EMPTY(), version: null, tab: "all", searchAll: true, focusKey: null, collapsed: new Set(), filtersOpen: false };
    var view = h("div", { class: "stack" });

    function load(versionId) {
      return ui.fetchJson(versionId ? "/api/catalogue/versions/" + versionId : "/api/catalogue").then(function (l) {
        S.listing = l; S.version = l.version ? l.version.id : null;
        S.tab = groupFromHash(location.hash, l.groups || []);
        ui.clear(app); app.appendChild(view); render();
      }).catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });
    }
    load(null);
    window.addEventListener("hashchange", function () {
      if (!S.listing) return;
      S.tab = groupFromHash(location.hash, S.listing.groups || []);
      S.searchAll = false;  // a link or the back button to a tab shows that tab only
      render();
    });

    function setTab(id) {
      S.tab = id; S.searchAll = false;
      location.hash = hashFor(id);  // fires hashchange, which renders; an unchanged hash needs the explicit render
      render();
    }

    function select(label, key, values, anyLabel) {
      var sel = h("select", null, [h("option", { value: "" }, anyLabel || "усі")].concat(values.map(function (v) {
        return h("option", { value: v, selected: S.filters[key] === v }, v); })));
      sel.addEventListener("change", function () { S.filters[key] = sel.value; render(); });
      return h("label", { class: "field" }, h("span", { class: "muted small" }, label), sel);
    }
    function multi(label, key, values) {
      var current = S.filters[key];
      var box = h("fieldset", { class: "field" }, h("legend", { class: "muted small" }, label));
      values.forEach(function (v) {
        var cb = h("input", { type: "checkbox", checked: !!current && current.indexOf(v) >= 0 });
        cb.addEventListener("change", function () {
          var set = new Set(S.filters[key] || []);
          if (cb.checked) set.add(v); else set.delete(v);
          S.filters[key] = set.size ? Array.from(set).sort() : null; render();
        });
        box.appendChild(h("label", { class: "check small" }, cb, " " + v));
      });
      return box;
    }

    function ruleTable(rules) {
      return h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", { scope: "col" }, "Правило"), LEVELS.map(function (lv) { return h("th", { scope: "col" }, lv); }),
          h("th", { scope: "col" }, "Перевірка"))),
        h("tbody", null, rules.map(function (r) {
          return h("tr", null,
            h("td", null, h("a", { class: "mono", href: "/catalogue/rules/" + r.id }, r.id), " ", h("span", null, r.title),
              r.optional ? h("span", { class: "badge badge-wa" }, "опційне") : null),
            LEVELS.map(function (lv) {
              var s = severityAt(r, lv);
              return h("td", null, s ? h("span", { class: "badge " + SEV[s][0], title: s }, SEV[s][1]) : h("span", { class: "muted" }, "—"));
            }),
            h("td", null, r.check_kinds.map(function (k) { return h("span", { class: "badge " + (kindTone(k) === "human" ? "badge-hu" : "badge-no") }, k); })));
        }))));
    }

    function categoryCard(card, filtering, showGroup) {
      var open = !S.collapsed.has(card.id);
      var head = h("button", { type: "button", class: "cat-head", "aria-expanded": open ? "true" : "false", "aria-controls": "cat-" + card.id },
        h("span", { class: "mono strong" }, card.id), h("span", { class: "cat-title" }, card.title),
        showGroup ? h("span", { class: "badge badge-ac" }, "вкладка «" + card.groupTitle + "»") : null,
        h("span", { class: "muted small" }, countLabel(card, filtering)),
        h("span", { class: "cat-chevron", "aria-hidden": "true" }, open ? "▾" : "▸"));
      head.addEventListener("click", function () {
        if (S.collapsed.has(card.id)) S.collapsed.delete(card.id); else S.collapsed.add(card.id);
        render();
      });
      return h("section", { class: "card cat-card", "aria-label": card.id + " " + card.title }, h("h2", { class: "cat-h" }, head),
        open ? h("div", { id: "cat-" + card.id }, ruleTable(card.shown)) : null);
    }

    function render() {
      var focused = document.activeElement;  // a rebuild from a hash change must not drop the focus either
      if (!S.focusKey && focused && focused.getAttribute && focused.getAttribute("data-fk")) S.focusKey = focused.getAttribute("data-fk");
      ui.clear(view);
      var l = S.listing;
      if (!l.version) { view.appendChild(h("div", { class: "empty" }, "Каталог ще не імпортовано.")); return; }
      var groups = l.groups || [], areas = l.areas || [];
      if (areas.length === 0) {  // a catalogue without groups: one tab, the areas read off the rules
        var seen = {};
        l.rules.forEach(function (r) { if (r.area && !seen[r.area]) { seen[r.area] = true; areas.push({ id: r.area, title: "", group: null, file: null }); } });
      }
      var opts = facetOptions(l.rules, l.taxonomy);
      var shown = filterRules(l.rules, S.filters, l.taxonomy);
      var filtering = S.filters.query.trim() !== "" || activeFilters(S.filters) > 0;
      var tabs = groupTabs(shown, groups);
      var scopeAll = S.tab === "all" || (S.filters.query.trim() !== "" && S.searchAll);
      var cards = cardsOf(l.rules, shown, areas, groups, scopeAll ? "all" : S.tab);
      var withMatches = cards.filter(function (c) { return c.shown.length > 0; });
      var versionSel = h("select", { "aria-label": "Версія" }, l.versions.slice().reverse().map(function (v) {
        return h("option", { value: v.id, selected: v.id === S.version }, ui.shortSha(v.sha) + " · " + v.rule_count); }));
      versionSel.addEventListener("change", function () { load(Number(versionSel.value)); });
      var search = h("input", { type: "search", placeholder: "id або слова з назви", value: S.filters.query, "aria-label": "Пошук" });
      search.addEventListener("input", function () {
        S.filters.query = search.value; // the scope of the search is the radiogroup «Де шукати» (every group by default)
        var pos = search.selectionStart;
        render();
        var again = view.querySelector("input[type=search]");
        if (again) { again.focus(); again.setSelectionRange(pos, pos); }
      });
      var tabTitle = (tabs.filter(function (t) { return t.id === S.tab; })[0] || tabs[0]).short;
      var scopeBox = null;
      if (S.tab !== "all" && S.filters.query.trim() !== "") {  // where to search: every group, or only the open tab
        scopeBox = h("fieldset", { class: "field", role: "radiogroup" }, h("legend", { class: "muted small" }, "Де шукати"),
          [[true, "У всіх групах"], [false, "Лише «" + tabTitle + "»"]].map(function (o) {
            var radio = h("input", { type: "radio", name: "search-scope", checked: S.searchAll === o[0] });
            radio.setAttribute("data-fk", "scope:" + o[0]);
            radio.addEventListener("change", function () { S.searchAll = o[0]; S.focusKey = "scope:" + o[0]; render(); });
            return h("label", { class: "check small" }, radio, " " + o[1]);
          }));
      }
      var reset = h("button", { type: "button", class: "btn btn-small" }, "Скинути фільтри");
      reset.addEventListener("click", function () { S.filters = EMPTY(); S.searchAll = true; render(); });
      var nActive = activeFilters(S.filters);
      var filterBtn = h("button", { type: "button", class: "btn filters-toggle", "aria-expanded": S.filtersOpen ? "true" : "false" },
        nActive ? "Фільтри · " + nActive : "Фільтри");
      filterBtn.addEventListener("click", function () { S.filtersOpen = !S.filtersOpen; render(); });
      var filters = h("aside", { class: "card stack side-narrow filters-box" + (S.filtersOpen ? " open" : ""), "aria-label": "Фільтри" },
        h("label", { class: "field" }, h("span", { class: "muted small" }, "Версія"), versionSel),
        h("label", { class: "field" }, h("span", { class: "muted small" }, "Пошук"), search),
        scopeBox,
        select("Рівень", "level", opts.levels), select("Тип архітектури", "profile", opts.profiles),
        multi("Підходи (будь-який)", "approaches", opts.approaches), multi("Процес (будь-який)", "process", opts.process),
        multi("Фасети (усі)", "facets", opts.facets), select("Вид перевірки", "kind", opts.kinds),
        select("Критичність", "severity", opts.severities), reset);

      var tabEls = [];
      var tabList = h("div", { class: "group-tabs", role: "tablist", "aria-label": "Групи правил" }, tabs.map(function (t, i) {
        var selected = t.id === S.tab;
        var b = h("button", { type: "button", role: "tab", id: "tab-" + t.id, class: "tabbtn", "aria-selected": selected ? "true" : "false",
          "aria-controls": "group-panel", tabindex: selected ? "0" : "-1", "data-fk": "tab:" + t.id, title: t.title },
          h("span", { class: "tab-long" }, t.title), h("span", { class: "tab-short" }, t.short), h("span", { class: "count" }, String(t.count)));
        b.addEventListener("click", function () { S.focusKey = "tab:" + t.id; setTab(t.id); });
        b.addEventListener("keydown", function (ev) {  // WAI-ARIA tabs: arrows move and activate, Home and End jump
          var to = ev.key === "ArrowRight" ? (i + 1) % tabs.length : ev.key === "ArrowLeft" ? (i + tabs.length - 1) % tabs.length
            : ev.key === "Home" ? 0 : ev.key === "End" ? tabs.length - 1 : -1;
          if (to < 0) return;
          ev.preventDefault();
          S.focusKey = "tab:" + tabs[to].id;
          setTab(tabs[to].id);
        });
        tabEls.push(b);
        return b;
      }));

      var sum = summaryLine(l.rules);
      view.appendChild(h("div", { class: "stack-sm" }, h("h1", { class: "page-h1" }, "Каталог правил"),
        h("p", { class: "lead" }, "dev-rules — " + sum.total + " " + ui.plural(sum.total, "правило", "правила", "правил") + " у " + areas.length + " " +
          ui.plural(areas.length, "області", "областях", "областях") + ", згруповані у " + groups.length + " вкладки. Числа у вкладках і заголовках областей враховують фільтри.")));
      view.appendChild(tabList);
      if (filtering && scopeAll) {
        // hits of the search per tab: a chip opens that tab
        view.appendChild(h("div", { class: "row-wrap small" }, h("span", { class: "muted" }, "Збіги за вкладками:"),
          tabs.filter(function (t) { return t.id !== "all" && t.count > 0; }).map(function (t) {
            var chip = h("button", { type: "button", class: "chip" }, t.short + " " + t.count);
            chip.addEventListener("click", function () { setTab(t.id); });
            return chip;
          })));
      }
      view.appendChild(filterBtn);

      var list;
      if (withMatches.length === 0) {
        var again = h("button", { type: "button", class: "btn" }, "Скинути фільтри");
        again.addEventListener("click", function () { S.filters = EMPTY(); S.searchAll = true; render(); });
        list = h("div", { class: "empty stack-sm" }, h("span", { class: "strong" }, "Нічого не знайдено"),
          h("span", { class: "muted" }, "У цій вкладці жодне правило не проходить фільтри."), again);
      } else {
        var expandAll = h("button", { type: "button", class: "btn btn-small" }, "Розгорнути всі");
        expandAll.addEventListener("click", function () { S.collapsed.clear(); render(); });
        var collapseAll = h("button", { type: "button", class: "btn btn-small" }, "Згорнути всі");
        collapseAll.addEventListener("click", function () { withMatches.forEach(function (c) { S.collapsed.add(c.id); }); render(); });
        var skipped = emptyAreas(cards);
        list = h("div", { class: "stack" },
          h("div", { class: "row-between" },
            h("p", { class: "muted small" }, "Показано " + shown.length + " з " + l.rules.length + " · К критична · П попередження · Пр примітка · — не діє на рівні"),
            h("div", { class: "row-wrap" }, collapseAll, expandAll)),
          withMatches.map(function (c) { return categoryCard(c, filtering, scopeAll); }),
          skipped.length && filtering ? h("p", { class: "muted small" }, "Без збігів: " + skipped.join(", ")) : null);
      }
      list.setAttribute("role", "tabpanel");
      list.setAttribute("id", "group-panel");
      list.setAttribute("aria-labelledby", "tab-" + S.tab);
      view.appendChild(h("div", { class: "cols" }, filters, h("div", { class: "main" }, list)));
      if (S.focusKey) {  // render() rebuilt the controls: give the focus back to the one the user was on
        var again = Array.prototype.filter.call(view.querySelectorAll("[data-fk]"), function (e) { return e.getAttribute("data-fk") === S.focusKey; })[0];
        if (again) again.focus();
        S.focusKey = null;
      }
    }
  }

  var api = { filterRules: filterRules, searchRules: searchRules, severityAt: severityAt, kindTone: kindTone, summaryLine: summaryLine,
    facetOptions: facetOptions, groupTabs: groupTabs, cardsOf: cardsOf, countLabel: countLabel, emptyAreas: emptyAreas,
    groupFromHash: groupFromHash, hashFor: hashFor, activeFilters: activeFilters, groupOf: groupOf };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "catalogue") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
