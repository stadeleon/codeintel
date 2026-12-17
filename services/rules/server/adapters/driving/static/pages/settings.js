/* Settings of one project. They change ONLY here: every request is built by one of the *Request functions below. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;
  var LEVELS = ["baseline", "standard", "strict"];
  var SEVERITIES = ["note", "warning", "critical"];
  var ACTIONS = ["disable", "enable", "severity"];

  function sortedCopy(list) { return list.slice().sort(); }

  function draftOf(settings) {
    var dims = settings.dims || {};
    return { profile: settings.profile, approaches: (settings.approaches || []).slice(), facets: (settings.facets || []).slice(),
      process: (dims.process || []).slice(), level: settings.level };
  }

  function toggleValue(list, value) {
    var has = list.indexOf(value) >= 0;
    var next = has ? list.filter(function (v) { return v !== value; }) : list.concat([value]);
    return Array.from(new Set(next)).sort();
  }

  function payloadOf(draft) {
    return { profile: draft.profile, approaches: sortedCopy(draft.approaches), facets: sortedCopy(draft.facets),
      dims: { process: sortedCopy(draft.process) }, level: draft.level };
  }

  function changeLines(saved, draft) {
    var before = { profile: saved.profile, approaches: sortedCopy(saved.approaches || []), facets: sortedCopy(saved.facets || []),
      process: sortedCopy((saved.dims || {}).process || []), level: saved.level };
    var after = { profile: draft.profile, approaches: sortedCopy(draft.approaches), facets: sortedCopy(draft.facets),
      process: sortedCopy(draft.process), level: draft.level };
    return Object.keys(before).filter(function (k) { return JSON.stringify(before[k]) !== JSON.stringify(after[k]); })
      .map(function (k) { return { field: k, before: before[k], after: after[k] }; });
  }

  function isDirty(saved, draft) { return changeLines(saved, draft).length > 0; }

  function previewModel(preview, savedLevel, draftLevel) {
    var by = preview.critical_by_level || {};
    var raised = LEVELS.indexOf(draftLevel) > LEVELS.indexOf(savedLevel)
      ? Math.max(0, (by[draftLevel] || 0) - (by[savedLevel] || 0)) : 0;
    return { count: preview.count, added: preview.added.length, removed: preview.removed.length,
      critical: preview.critical, raisedByLevel: raised };
  }

  function validateException(input) {
    var errors = {};
    var id = (input.ruleId || "").trim();
    if (!id) errors.ruleId = "required";
    else if (!/^[A-Z][A-Z0-9]*-\d+$/.test(id)) errors.ruleId = "invalid";
    if (ACTIONS.indexOf(input.action) < 0) errors.action = "invalid";
    if (!(input.reason || "").trim()) errors.reason = "required";
    if (input.action === "severity") {
      if (!input.severity) errors.severity = "required";
      else if (SEVERITIES.indexOf(input.severity) < 0) errors.severity = "invalid";
    }
    return { ok: Object.keys(errors).length === 0, errors: errors };
  }

  function optionalRules(rules, overrides) {
    return rules.filter(function (r) { return r.optional; }).map(function (r) {
      return { id: r.id, title: r.title, area: r.area, facets: r.facets, enabled: overrides.some(function (o) {
        return o.rule_id === r.id && o.action === "enable"; }) };
    });
  }

  function exceptionRows(overrides) {
    return overrides.map(function (o) {
      return { id: o.id, ruleId: o.rule_id, action: o.action, severity: o.severity || null, paths: o.paths || [],
        reason: o.reason, reviewBy: o.review_by || null, createdAt: o.created_at };
    });
  }

  function historyRows(history) {
    return history.map(function (h, i) { return { h: h, i: i }; })
      .sort(function (a, b) { return a.h.at < b.h.at ? 1 : a.h.at > b.h.at ? -1 : b.i - a.i; })
      .map(function (x) {
        var before = x.h.before || {}, after = x.h.after || {};
        var keys = Array.from(new Set(Object.keys(before).concat(Object.keys(after)))).sort();
        var changes = keys.filter(function (k) { return JSON.stringify(before[k]) !== JSON.stringify(after[k]); })
          .map(function (k) { return { field: k, before: before[k] === undefined ? null : before[k], after: after[k] === undefined ? null : after[k] }; });
        return { kind: x.h.kind, by: x.h.by, at: x.h.at, changes: changes, discoveryId: x.h.discovery_id === undefined ? null : x.h.discovery_id, commit: x.h.commit || null };
      });
  }

  function deleteResultsAllowed(typed, key) { return !!key && typed === key; }

  function dangerActions(hasDiscovery) {
    return [{ id: "delete-results", enabled: true },
      hasDiscovery ? { id: "reset-discovery", enabled: true, hint: "Винятки лишаються; нові коміти знову застосовуватимуться автоматично." }
        : { id: "reset-discovery", enabled: false, hint: "Стане доступною, коли discovery відпрацює." }];
  }

  function upgradeTarget(versions, currentId) {
    if (currentId === null || currentId === undefined) return null;
    var newer = versions.filter(function (v) { return v.id > currentId; });
    if (!newer.length) return null;
    return newer.reduce(function (a, b) { return b.id > a.id ? b : a; });
  }

  function isList(v) { return Array.isArray(v); }

  /** History changes as readable parts: lists as added/removed values, scalars as from -> to; `dims` is opened per dimension. */
  function readableChanges(changes) {
    var out = [];
    function one(field, before, after) {
      if (isList(before) || isList(after)) {
        var b = before || [], a = after || [];
        out.push({ field: field, list: true, added: a.filter(function (x) { return b.indexOf(x) < 0; }).sort(), removed: b.filter(function (x) { return a.indexOf(x) < 0; }).sort() });
      } else out.push({ field: field, list: false, from: before === null || before === undefined ? null : before, to: after === null || after === undefined ? null : after });
    }
    changes.forEach(function (c) {
      if (c.field === "dims") {
        var b = c.before || {}, a = c.after || {};
        Array.from(new Set(Object.keys(b).concat(Object.keys(a)))).sort().forEach(function (k) {
          if (JSON.stringify(b[k] || []) !== JSON.stringify(a[k] || [])) one(k, b[k] || [], a[k] || []);
        });
      } else one(c.field, c.before, c.after);
    });
    return out.filter(function (c) { return !c.list || c.added.length || c.removed.length; });
  }

  /** Marks on the values of the selectors: «· discovery» (it set them), «· ваша правка» (you changed them since the base),
      «· discovery пропонує» (a change discovery found that is not taken yet). Keys: dimension -> value -> mark. */
  function valueMarks(settings) {
    var out = { profile: {}, approaches: {}, process: {}, facets: {}, level: {} };
    var cur = { profile: settings.profile, level: settings.level, approaches: settings.approaches || [], facets: settings.facets || [], process: (settings.dims || {}).process || [] };
    if (settings.set_by === "discovery") {
      out.profile[cur.profile] = "discovery"; out.level[cur.level] = "discovery";
      ["approaches", "facets", "process"].forEach(function (k) { cur[k].forEach(function (v) { out[k][v] = "discovery"; }); });
      return out;
    }
    var p = settings.pending;
    if (!p) return out;
    var base = p.base, found = p.found;
    ["profile", "level"].forEach(function (k) {
      if (base && cur[k] !== base[k]) out[k][cur[k]] = "own";
      if (found[k] !== (base ? base[k] : undefined) && found[k] !== cur[k]) out[k][found[k]] = "propose";
    });
    [["approaches", "approaches"], ["facets", "facets"], ["process", null]].forEach(function (t) {
      var key = t[0];
      var baseL = base ? (t[1] ? base[key] : (base.dims || {}).process) || [] : null;
      var foundL = (t[1] ? found[key] : (found.dims || {}).process) || [];
      if (baseL) {
        cur[key].filter(function (v) { return baseL.indexOf(v) < 0; }).forEach(function (v) { out[key][v] = "own"; });
        baseL.filter(function (v) { return cur[key].indexOf(v) < 0; }).forEach(function (v) { out[key][v] = "own"; });
      }
      foundL.filter(function (v) { return (baseL || []).indexOf(v) < 0 && cur[key].indexOf(v) < 0; }).forEach(function (v) { out[key][v] = "propose"; });
    });
    return out;
  }

  var MARK_TEXT = { discovery: "· discovery", own: "· ваша правка", propose: "· discovery пропонує" };

  /** The line over the selectors when discovery wrote the settings (null when the owner did or nothing is set). */
  function autoNote(settings) {
    if (settings.set_by !== "discovery" || !settings.discovery) return null;
    return { commit: ui.shortSha(settings.discovery.commit), discoveryId: settings.discovery.id, at: settings.discovery.at };
  }

  function listDiff(a, b) {
    return { added: (b || []).filter(function (x) { return (a || []).indexOf(x) < 0; }).sort(),
      removed: (a || []).filter(function (x) { return (b || []).indexOf(x) < 0; }).sort() };
  }

  /** The «discovery бачить зміни» panel: base -> found -> yours, per field, and what applying would give (null when nothing is pending). */
  function pendingModel(pending, current) {
    if (!pending) return null;
    var base = pending.base || { approaches: [], facets: [], dims: {}, profile: null, level: null };
    var found = pending.found, mine = pending.current || current;
    var rows = [];
    ["profile", "level"].forEach(function (k) {
      if (base[k] !== found[k]) rows.push({ field: k, base: base[k], found: found[k], mine: mine[k], keeps: mine[k] !== base[k] && mine[k] !== found[k] });
    });
    [["approaches", base.approaches, found.approaches, mine.approaches], ["facets", base.facets, found.facets, mine.facets],
      ["process", (base.dims || {}).process, (found.dims || {}).process, (mine.dims || {}).process]].forEach(function (t) {
      var d = listDiff(t[1], t[2]);
      if (d.added.length || d.removed.length) rows.push({ field: t[0], base: t[1] || [], found: t[2] || [], mine: t[3] || [], added: d.added, removed: d.removed });
    });
    rows.forEach(function (r) {
      if (r.added) r.result = (r.mine || []).filter(function (x) { return r.removed.indexOf(x) < 0; }).concat(r.added.filter(function (x) { return (r.mine || []).indexOf(x) < 0; })).sort();
      else r.result = r.found !== r.base ? r.found : r.mine;
    });
    return { discoveryId: pending.discovery_id, commit: ui.shortSha(pending.commit), baseCommit: pending.base_commit ? ui.shortSha(pending.base_commit) : null,
      baseId: pending.base_discovery_id, rows: rows };
  }

  var base = function (project) { return "/api/projects/" + project; };
  function saveRequest(project, draft) { return { url: base(project) + "/settings", method: "PUT", body: payloadOf(draft) }; }
  function previewRequest(project, draft) { return { url: base(project) + "/settings/preview", method: "POST", body: payloadOf(draft) }; }
  function addExceptionRequest(project, input) {
    var body = { rule_id: input.ruleId, action: input.action };
    if (input.action === "severity") body.severity = input.severity;
    body.reason = (input.reason || "").trim();
    body.paths = input.paths || [];
    return { url: base(project) + "/overrides", method: "POST", body: body };
  }
  function deleteExceptionRequest(project, id) { return { url: base(project) + "/overrides/" + id, method: "DELETE" }; }
  function deleteResultsRequest(project) { return { url: base(project) + "/results", method: "DELETE", body: { confirm: project } }; }
  function upgradeRequest(project, version) { return { url: base(project) + "/catalogue-upgrade", method: "POST", body: { version: version } }; }
  function applyDiscoveryRequest(project, discoveryId) { return { url: base(project) + "/settings/apply-discovery", method: "POST", body: { discovery_id: discoveryId } }; }
  function resetDiscoveryRequest(project) { return { url: base(project) + "/settings/reset-to-discovery", method: "POST", body: {} }; }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  var ACTION_TEXT = { disable: "вимкнути", enable: "увімкнути", severity: "змінити критичність" };
  var FIELD_TEXT = { profile: "тип", approaches: "підходи", facets: "фасети", process: "процес", level: "суворість",
    catalogue_version: "версія каталогу", dims: "процес" };
  var KIND_TEXT = { "discovery-initial": "discovery записав налаштування", "discovery-auto": "discovery застосував зміни", "apply-discovery": "власник застосував зміни discovery",
    "reset-to-discovery": "скинуто до пропозиції discovery", settings: "власник зберіг налаштування", catalogue_upgrade: "оновлено версію каталогу" };
  var LEVEL_HELP = { baseline: "мінімум для будь-якого проєкту", standard: "більшість меж — критичні",
    strict: "найвища вимогливість: більше правил і вища критичність" };
  var ERROR_TEXT = { required: "обов'язково", invalid: "некоректне значення" };

  function show(v) { return Array.isArray(v) ? (v.length ? v.join(", ") : "—") : v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v); }

  function start(app) {
    var h = ui.el;
    var project = app.getAttribute("data-project");
    var S = { saved: null, draft: null, tax: null, rules: [], versions: [], preview: null, seq: 0, error: null, exErr: {}, now: ui.nowIso() };
    var view = h("div", { class: "stack" });

    function call(req) { return ui.fetchJson(req.url, { method: req.method, body: req.body }); }

    Promise.all([ui.fetchJson(base(project) + "/settings"), ui.fetchJson("/api/catalogue"), ui.fetchJson("/api/session"),
      ui.fetchJson("/api/projects/" + project).catch(function () { return { tool_exceptions: [] }; })]).then(function (res) {
      S.owner = !!res[2].owner;
      S.toolExceptions = toolExceptionSets(res[3].tool_exceptions);
      S.saved = res[0]; S.draft = draftOf(res[0]);
      S.tax = res[1].taxonomy; S.rules = res[1].rules; S.versions = res[1].versions;
      ui.clear(app); app.appendChild(view);
      render(); refreshPreview();
    }).catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });

    function refreshPreview() {
      var n = ++S.seq;  // answers of older requests are dropped
      call(previewRequest(project, S.draft)).then(function (p) {
        if (n !== S.seq) return;
        S.preview = p; S.error = null; render();
      }).catch(function (e) { if (n === S.seq) { S.error = e.message; render(); } });
    }
    function changed() { render(); refreshPreview(); }

    function option(selected, title, desc, onPick, type, mark) {
      var input = h("input", { type: type, checked: selected, class: "sr-only" });
      var label = h("label", { class: "choice" + (selected ? " choice-on" : "") }, input,
        h("span", { class: "strong" }, title, mark ? h("span", { class: "mark mark-" + mark }, " " + MARK_TEXT[mark]) : null), desc ? h("span", { class: "muted small" }, desc) : null);
      input.addEventListener("change", onPick);
      return label;
    }

    function section(title, hint, body) {
      return h("section", { class: "card stack" }, h("h2", null, title), hint ? h("p", { class: "muted small" }, hint) : null, body);
    }

    function render() {
      ui.clear(view);
      var tax = S.tax, d = S.draft;
      var marks = valueMarks(S.saved);
      var profile = h("div", { class: "choices" }, tax.profiles.map(function (p) {
        return option(d.profile === p.id, p.id, p.title, function () { d.profile = p.id; changed(); }, "radio", marks.profile[p.id]); }));
      var approaches = h("div", { class: "choices" }, tax.approaches.map(function (a) {
        return option(d.approaches.indexOf(a.id) >= 0, a.id, a.title, function () { d.approaches = toggleValue(d.approaches, a.id); changed(); }, "checkbox", marks.approaches[a.id]); }));
      var processDim = tax.dimensions.filter(function (x) { return x.id === "process"; })[0] || { values: [] };
      var process = h("div", { class: "choices" }, processDim.values.map(function (v) {
        return option(d.process.indexOf(v.id) >= 0, v.id, v.title, function () { d.process = toggleValue(d.process, v.id); changed(); }, "checkbox", marks.process[v.id]); }));
      var facets = h("div", { class: "chips-row" }, tax.facets.map(function (f) {
        var on = d.facets.indexOf(f.id) >= 0;
        var b = h("button", { type: "button", class: "chipbtn" + (on ? " chipbtn-on" : ""), "aria-pressed": on ? "true" : "false", title: f.title }, f.id, marks.facets[f.id] ? h("span", { class: "mark mark-" + marks.facets[f.id] }, " " + MARK_TEXT[marks.facets[f.id]]) : null);
        b.addEventListener("click", function () { d.facets = toggleValue(d.facets, f.id); changed(); });
        return b; }));
      var levels = h("div", { class: "choices" }, tax.levels.map(function (lv) {
        return option(d.level === lv, lv + (S.saved.level === lv ? " · збережено" : ""), LEVEL_HELP[lv], function () { d.level = lv; changed(); }, "radio", marks.level[lv]); }));

      var form = h("div", { class: "main" },
        section("Тип архітектури", "один", profile),
        section("Підходи", "кілька; правило діє, якщо називає хоч один обраний", approaches),
        section("Процес і склад команди", "кілька", process),
        section("Фасети", "правило діє, лише якщо обрано всі його фасети", facets),
        section("Суворість", "вищий рівень і додає правила, і підвищує критичність наявних — так задає каталог", levels),
        catalogueSection(), optionalSection(), exceptionsSection(), toolExceptionsSection());
      view.appendChild(h("p", { class: "lead" }, "Профіль, суворість і винятки змінюються лише тут. Агенти через MCP бачать їх тільки для читання — щоб ніхто не «позеленив» проєкт, знизивши вимоги."));
      var auto = autoNote(S.saved);
      if (auto) view.appendChild(h("div", { class: "hint-box stack-sm", role: "note" },
        h("span", null, "Встановлено автоматично discovery на ", h("span", { class: "mono" }, auto.commit), " · ", h("a", { href: "/p/" + project + "/discovery?id=" + auto.discoveryId }, "доказ discovery #" + auto.discoveryId + " →")),
        h("span", { class: "muted small" }, "Поки ви тут нічого не змінюєте, нові коміти застосовуються автоматично. Збереження робить вас автором налаштувань: далі discovery лише пропонуватиме зміни.")));
      if (S.saved.confirmed === false) view.appendChild(h("p", { class: "hint-box", role: "status" }, "Налаштувань ще немає: discovery не відпрацював, вимкнений або не зміг прочитати коміт. Показано значення за замовчуванням."));
      var pend = pendingPanel();
      if (pend) view.appendChild(pend);
      view.appendChild(h("div", { class: "cols" }, form, h("aside", { class: "side" }, previewCard(), stateCard(), historyCard(), dangerCard())));
      if (!S.owner) {  // an agent or a browser without the owner session reads the settings, nothing more
        view.insertBefore(h("p", { class: "hint-box", role: "status" }, "Лише перегляд: налаштування міняє власник. Відкрий сторінку через bin/open-page.sh rules --owner (ключ власника, окремий від ключа агента)."), view.firstChild);
        view.querySelectorAll("input, select, button, textarea").forEach(function (e) { e.disabled = true; });
      }
    }

    function cellText(v) { return Array.isArray(v) ? (v.length ? v.join(", ") : "—") : v === null || v === undefined ? "—" : String(v); }

    function pendingPanel() {
      var m = pendingModel(S.saved.pending, S.saved);
      if (!m) return null;
      var msg = h("span", { class: "flash-inline small", role: "status" });
      var head = h("tr", null, h("th", { scope: "col" }, "Поле"),
        h("th", { scope: "col" }, "База discovery", h("span", { class: "muted small block" }, m.baseId ? "#" + m.baseId + (m.baseCommit ? " · " + m.baseCommit : "") : "—")),
        h("th", { scope: "col" }, "Discovery змінив", h("span", { class: "muted small block" }, "#" + m.discoveryId + " · " + m.commit)),
        h("th", { scope: "col" }, "Ваші значення"), h("th", { scope: "col" }, "Результат після застосування"));
      var table = h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Різниця: база discovery, знайдене й ваші значення" }, h("table", { class: "tbl" }, h("caption", { class: "sr-only" }, "Трибічна різниця: база discovery, нова пропозиція і ваші значення"),
        h("thead", null, head), h("tbody", null, m.rows.map(function (r) {
          return h("tr", null, h("th", { scope: "row" }, FIELD_TEXT[r.field] || r.field), h("td", { class: "small" }, cellText(r.base)),
            h("td", { class: "small" }, r.added ? r.added.map(function (x) { return "+" + x; }).concat((r.removed || []).map(function (x) { return "−" + x; })).join(" ") : cellText(r.found)),
            h("td", { class: "small" }, cellText(r.mine), r.keeps ? h("span", { class: "badge badge-ac" }, "лишиться") : null),
            h("td", { class: "small strong" }, cellText(r.result)));
        }))));
      var action;
      if (S.owner) {
        action = h("button", { type: "button", class: "btn btn-primary" }, "Застосувати зміни discovery");
        action.addEventListener("click", function () {
          action.disabled = true;
          call(applyDiscoveryRequest(project, m.discoveryId)).then(function (saved) { S.saved = saved; S.draft = draftOf(saved); S.error = null; render(); refreshPreview(); })
            .catch(function (e) { msg.textContent = e.status === 409 ? "З'явився новіший запис discovery — оновіть сторінку, щоб побачити нову різницю." : e.message; action.disabled = false; });
        });
      } else action = h("span", { class: "muted small" }, "Застосувати може лише власник у своїй сесії — у сесії агента кнопки немає, і MCP-інструмента для цього теж немає.");
      return h("section", { class: "card stack band band-wa", "aria-labelledby": "pd-h" }, h("h2", { id: "pd-h" }, "discovery бачить зміни"),
        h("p", { class: "small" }, "Налаштування не змінено: ви правили їх після бази. Застосування бере лише те, що змінив discovery, і накладає на ваші значення."),
        table, h("div", { class: "row-wrap" }, action, h("a", { href: "/p/" + project + "/discovery?id=" + m.discoveryId }, "Доказ discovery #" + m.discoveryId + " →")), msg);
    }

    function previewCard() {
      var lines = changeLines(S.saved, S.draft);
      var dirty = lines.length > 0;
      var m = S.preview ? previewModel(S.preview, S.saved.level, S.draft.level) : null;
      var save = h("button", { type: "button", class: "btn btn-primary", disabled: !dirty && S.saved.confirmed }, "Зберегти");
      save.addEventListener("click", function () {
        save.disabled = true;
        call(saveRequest(project, S.draft)).then(function (saved) { S.saved = saved; S.draft = draftOf(saved); S.error = null; render(); refreshPreview(); })
          .catch(function (e) { S.error = e.message; render(); });
      });
      var cancel = h("button", { type: "button", class: "btn", disabled: !dirty }, "Скасувати зміни");
      cancel.addEventListener("click", function () { S.draft = draftOf(S.saved); changed(); });
      return h("section", { class: "card stack", "aria-labelledby": "pv-h" }, h("h2", { id: "pv-h" }, "Перегляд до збереження"),
        S.error ? ui.flash(S.error) : null,
        m ? h("div", { class: "stack-sm" },
          h("div", null, "Чинних правил: ", h("b", null, String(m.count)), " ", h("span", { class: "muted" }, "(+" + m.added + " / −" + m.removed + ")")),
          h("div", null, "Критичні за останнім станом: ", h("b", null, String(m.critical)),
            m.raisedByLevel ? h("span", { class: "muted" }, " · з них " + m.raisedByLevel + " — через підвищення рівня") : null)) : h("p", { class: "muted small" }, "Рахуємо…"),
        h("p", { class: "small " + (dirty ? "strong" : "muted") }, dirty ? lines.length + " " + ui.plural(lines.length, "незбережена зміна", "незбережені зміни", "незбережених змін") + ": " + lines.map(function (l) {
          return FIELD_TEXT[l.field] + " " + show(l.before) + " → " + show(l.after); }).join("; ") : "Змін немає"),
        h("div", { class: "row-wrap" }, save, cancel));
    }

    function catalogueSection() {
      var current = S.saved.catalogue_version;
      var target = upgradeTarget(S.versions, current);
      var cur = ui.catalogueLabel(S.versions, current);
      var body = h("div", { class: "stack-sm" }, current == null ? h("span", null, "Закріплено каталог — (не підтверджено)")
        : h("span", { title: cur.title }, "Закріплено каталог ", h("span", { class: "mono" }, cur.short), cur.importedAt ? " · імпортовано " + cur.importedAt : (cur.unknown ? " · невідома версія" : "")));
      if (target) {
        var tgt = ui.catalogueLabel(S.versions, target.id);
        var btn = h("button", { type: "button", class: "btn", title: tgt.title }, "Перейти на " + tgt.short);
        btn.addEventListener("click", function () {
          call(upgradeRequest(project, target.id)).then(function (saved) { S.saved = saved; S.draft = draftOf(saved); changed(); })
            .catch(function (e) { S.error = e.message; render(); });
        });
        body.appendChild(h("span", { class: "muted small" }, "Є новіша: " + tgt.short + ", правил: " + target.rule_count + ". Оновлення — лише явно."));
        body.appendChild(btn);
      } else if (current != null) body.appendChild(h("span", { class: "muted small" }, "Це найновіша версія каталогу."));
      return section("Каталог", null, body);
    }

    function optionalSection() {
      var rules = optionalRules(S.rules, S.saved.overrides);
      if (!rules.length) return null;
      return section("Опційні правила", "діють лише після увімкнення; увімкнення створює виняток із причиною", h("ul", { class: "plain stack-sm" },
        rules.map(function (r) {
          var reason = h("input", { type: "text", placeholder: "причина (обов'язково)", "aria-label": "Причина для " + r.id });
          var btn = h("button", { type: "button", class: "btn" }, "Увімкнути");
          var note = h("span", { class: "muted small" });
          btn.addEventListener("click", function () {
            var input = { ruleId: r.id, action: "enable", reason: reason.value, severity: null, paths: [] };
            var v = validateException(input);
            if (!v.ok) { note.textContent = "Причина " + ERROR_TEXT[v.errors.reason]; return; }
            call(addExceptionRequest(project, input)).then(reloadSettings).catch(function (e) { S.error = e.message; render(); });
          });
          return h("li", { class: "row-wrap" }, h("a", { class: "mono", href: "/catalogue/rules/" + r.id }, r.id), h("span", { class: "grow" }, r.title),
            r.enabled ? h("span", { class: "badge badge-ok" }, "увімкнено винятком") : h("span", { class: "row-wrap" }, reason, btn, note));
        })));
    }

    function reloadSettings() {
      return ui.fetchJson(base(project) + "/settings").then(function (s) { S.saved = s; S.error = null; render(); refreshPreview(); });
    }

    /** A path-scoped exception matches the `path` of a finding; JUnit and go-test findings carry a class or a package there,
        so the scope would not apply to the checks that rule is measured by: say it on the row (the alternative, matching by test id, was not chosen). */
    function pathsWarning(r) {
      if (!r.paths.length) return null;
      var rule = S.rules.filter(function (x) { return x.id === r.ruleId; })[0];
      var testy = rule ? rule.check_kinds.some(function (k) { return ["test", "arch-test", "db-test", "build-graph"].indexOf(k) >= 0; }) : false;
      return testy ? h("span", { class: "flash-inline small", role: "note" }, "шляхи не застосовуються до знахідок тестів без файлового шляху") : null;
    }

    function exceptionsSection() {
      var rows = exceptionRows(S.saved.overrides);
      var list = rows.length ? h("ul", { class: "plain stack-sm" }, rows.map(function (r) {
        var del = h("button", { type: "button", class: "btn btn-small", "aria-label": "Видалити виняток " + r.ruleId }, "Видалити");
        del.addEventListener("click", function () { call(deleteExceptionRequest(project, r.id)).then(reloadSettings).catch(function (e) { S.error = e.message; render(); }); });
        return h("li", { class: "card-inner stack-sm" }, h("div", { class: "row-wrap" }, h("a", { class: "mono", href: "/catalogue/rules/" + r.ruleId }, r.ruleId),
          h("span", { class: "badge badge-ac" }, ACTION_TEXT[r.action] + (r.severity ? " → " + r.severity : "")), r.paths.length ? h("span", { class: "mono small" }, r.paths.join(", ")) : h("span", { class: "muted small" }, "увесь проєкт"),
          h("span", { class: "spacer" }), del),
        h("span", null, r.reason), h("span", { class: "muted small" }, "додано " + ui.formatDate(r.createdAt, S.now)),
        pathsWarning(r));
      })) : h("p", { class: "muted small" }, "Винятків немає.");
      var id = h("input", { type: "text", placeholder: "TEST-018", "aria-label": "Правило" });
      var action = h("select", { "aria-label": "Дія" }, ACTIONS.map(function (a) { return h("option", { value: a }, ACTION_TEXT[a]); }));
      var severity = h("select", { "aria-label": "Критичність" }, [h("option", { value: "" }, "—")].concat(SEVERITIES.map(function (s) { return h("option", { value: s }, s); })));
      var paths = h("input", { type: "text", placeholder: "шляхи через кому, напр. server/**", "aria-label": "Шляхи" });
      var reason = h("input", { type: "text", placeholder: "причина (обов'язково)", "aria-label": "Причина" });
      var note = h("span", { class: "flash-inline small" });
      var add = h("button", { type: "button", class: "btn" }, "Додати виняток");
      add.addEventListener("click", function () {
        var input = { ruleId: id.value, action: action.value, reason: reason.value, severity: severity.value || null,
          paths: paths.value.split(",").map(function (p) { return p.trim(); }).filter(Boolean) };
        var v = validateException(input);
        if (!v.ok) { note.textContent = Object.keys(v.errors).map(function (k) { return k + ": " + ERROR_TEXT[v.errors[k]]; }).join("; "); return; }
        call(addExceptionRequest(project, input)).then(reloadSettings).catch(function (e) { note.textContent = e.message; });
      });
      return section("Винятки · " + rows.length, "кожен виняток має причину", h("div", { class: "stack" }, list,
        h("div", { class: "row-wrap" }, id, action, severity, paths, reason, add), note));
    }

    /** Baselines and ignore lists of the guards: files of the overlay git, read only here (they change by a commit, not on this page). */
    function toolExceptionsSection() {
      var sets = S.toolExceptions || [];
      var total = sets.reduce(function (n, s) { return n + s.count; }, 0);
      return h("section", { class: "card stack", "aria-labelledby": "te-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "te-h" }, "Винятки інструментів · " + total),
          h("span", { class: "badge badge-no" }, "лише читання · з файлів оверлею"),
          h("p", { class: "muted small" }, "Базові лінії й списки ігнорування сторожів. Це не винятки власника: вони живуть у git оверлею й змінюються комітом у файлі. Знахідки, що збіглися з ними, не входять у «Критичні» й «Зауваження» — їх видно окремим рядком.")),
        sets.length ? sets.map(function (s) {
          return h("article", { class: "card-inner stack-sm te-set", "aria-label": "Набір " + s.set },
            h("div", { class: "row-wrap" }, h("b", { class: "mono" }, s.set), h("span", { class: "muted small" }, "формат " + s.format), h("span", { class: "badge badge-no" }, s.count + " " + ui.plural(s.count, "запис", "записи", "записів"))),
            h("div", { class: "row-wrap small" }, h("span", { class: "mono break" }, s.file), h("span", null, "причина: ", h("b", null, "«" + s.reason + "»"))),
            s.error ? h("div", { class: "flash", role: "alert" }, "Файл винятків недоступний: " + s.error) : null,
            s.empty ? h("span", { class: "muted small" }, "Список порожній: виключати нічого. Зараз це нормальний стан.") : null,
            s.lines.length ? h("ul", { class: "plain stack-sm" }, s.lines.map(function (l) { return h("li", { class: "mono small break" }, l); })) : null,
            s.more ? h("span", { class: "muted small" }, "Ще " + s.more + " — повний перелік у файлі.") : null);
        }) : h("p", { class: "muted small" }, "У файлі відповідностей жоден набір не має поля exceptions. Винятків інструментів немає."),
        h("p", { class: "muted small" }, "Джерело — поле exceptions наборів у mappings/" + project + ".yaml. Сторінка не змінює ці файли."));
    }

    function chips(values, sign) {
      return values.map(function (v) { return h("span", { class: "badge mono " + (sign === "+" ? "badge-ok" : "badge-no") }, sign + v); });
    }

    function changeLine(c) {
      var label = FIELD_TEXT[c.field] || c.field;
      if (c.list) return h("span", { class: "small row-wrap" }, h("span", { class: "muted" }, label + ":"), chips(c.added, "+"), chips(c.removed, "−"));
      var fmt = function (v) { return v === null ? "—" : c.field === "catalogue_version" ? ui.catalogueLabel(S.versions, v).short : String(v); };
      return h("span", { class: "small row-wrap" }, h("span", { class: "muted" }, label + ":"), h("span", { class: "mono" }, fmt(c.from) + " → " + fmt(c.to)));
    }

    function historyCard() {
      var rows = historyRows(S.saved.history);
      return h("section", { class: "card stack", "aria-labelledby": "hs-h" }, h("h2", { id: "hs-h" }, "Історія змін"),
        rows.length ? h("ul", { class: "plain stack-sm" }, rows.map(function (r) {
          var parts = readableChanges(r.changes);
          var kind = r.kind === "settings" ? "owner" : r.kind;
          return h("li", { class: "stack-sm hist-item" },
            h("span", { class: "row-wrap" }, h("span", { class: "badge badge-ac mono" }, kind), h("span", { class: "muted small" }, ui.formatDate(r.at, S.now) + " · " + r.by + (r.commit ? " · " + ui.shortSha(r.commit) : ""))),
            KIND_TEXT[r.kind] ? h("span", { class: "small" }, KIND_TEXT[r.kind]) : null,
            parts.length ? parts.map(changeLine) : h("span", { class: "small" }, r.kind === "reset_results" ? "Результати видалено" : "Без змін полів"));
        })) : h("p", { class: "muted small" }, "Змін ще не було."));
    }

    function stateCard() {
      if (!S.saved.confirmed) return null;
      var disc = S.saved.discovery;
      var last = historyRows(S.saved.history)[0];
      var by = S.saved.set_by === "discovery" ? "discovery" + (disc ? " · " + ui.formatDate(disc.at, S.now) : "") : "власник" + (last ? " · " + ui.formatDate(last.at, S.now) : "");
      var rules = S.preview ? S.preview.count + " з " + S.rules.length : "…";
      return h("section", { class: "card stack", "aria-labelledby": "ss-h" }, h("h2", { id: "ss-h" }, "Стан налаштувань"),
        h("dl", { class: "dl" }, h("dt", null, "Виставив"), h("dd", null, by),
          h("dt", null, "База discovery"), h("dd", { class: "mono" }, disc ? "#" + disc.id + " · " + ui.shortSha(disc.commit) : "—"),
          h("dt", null, "Чинних правил"), h("dd", null, rules)),
        h("p", { class: "muted small" }, S.saved.set_by === "discovery" ? "Нові коміти застосовуються автоматично, поки ви тут нічого не змінюєте." : "Діють ваші значення: discovery лише пропонує зміни."));
    }

    function dangerCard() {
      var acts = dangerActions(!!S.saved.discovery && S.owner);
      var resetDialog = h("dialog", { class: "dialog", "aria-labelledby": "rd-h" });
      var resetMsg = h("span", { class: "flash-inline small" });
      var resetOk = h("button", { type: "button", class: "btn btn-danger" }, "Скинути");
      var resetNo = h("button", { type: "button", class: "btn" }, "Скасувати");
      resetNo.addEventListener("click", function () { resetDialog.close(); });
      resetOk.addEventListener("click", function () {
        call(resetDiscoveryRequest(project)).then(function (saved) { resetDialog.close(); S.saved = saved; S.draft = draftOf(saved); S.error = null; render(); refreshPreview(); })
          .catch(function (e) { resetMsg.textContent = e.message; });
      });
      resetDialog.appendChild(h("form", { method: "dialog", class: "stack" }, h("h2", { id: "rd-h" }, "Скинути налаштування до пропозиції discovery?"),
        h("p", null, "Ваші правки налаштувань зникнуть, а нові коміти знову застосовуватимуться автоматично. Винятки лишаються."), resetMsg,
        h("div", { class: "row-wrap" }, resetOk, resetNo)));
      var dialog = h("dialog", { class: "dialog", "aria-labelledby": "dlg-h" });
      var typed = h("input", { type: "text", "aria-label": "Ключ проєкту", autocomplete: "off" });
      var confirm = h("button", { type: "button", class: "btn btn-danger", disabled: true }, "Видалити результати");
      var cancel = h("button", { type: "button", class: "btn" }, "Скасувати");
      var msg = h("span", { class: "flash-inline small" });
      typed.addEventListener("input", function () { confirm.disabled = !deleteResultsAllowed(typed.value, project); });
      cancel.addEventListener("click", function () { dialog.close(); });
      confirm.addEventListener("click", function () {
        call(deleteResultsRequest(project)).then(function () { dialog.close(); reloadSettings(); }).catch(function (e) { msg.textContent = e.message; });
      });
      dialog.appendChild(h("form", { method: "dialog", class: "stack" }, h("h2", { id: "dlg-h" }, "Видалити результати?"),
        h("p", null, "Буде видалено всі прогони, знахідки й сирі звіти проєкту. Налаштування й історія лишаються. Відновлення — лише з бекапу файла бази."),
        h("label", { class: "field" }, h("span", { class: "small" }, "Введіть ключ проєкту «" + project + "»"), typed), msg,
        h("div", { class: "row-wrap" }, confirm, cancel)));
      var del = h("button", { type: "button", class: "btn btn-danger" }, "Видалити результати…");
      del.addEventListener("click", function () { typed.value = ""; confirm.disabled = true; msg.textContent = ""; dialog.showModal(); });
      var reset = h("button", { type: "button", class: "btn", disabled: !acts[1].enabled, title: acts[1].hint }, "Скинути до пропозиції discovery…");
      reset.addEventListener("click", function () { resetMsg.textContent = ""; resetDialog.showModal(); });
      return h("section", { class: "card stack danger", "aria-labelledby": "dz-h" }, h("h2", { id: "dz-h" }, "Небезпечна зона"),
        h("p", { class: "muted small" }, "Скинути налаштування до пропозиції discovery. Винятки лишаються. " + acts[1].hint), reset, resetDialog,
        h("p", { class: "muted small" }, "Видалити всі прогони, знахідки й сирі звіти проєкту. Налаштування й історія лишаються."), del, dialog);
    }
  }

  /** Tool exceptions (DESIGN 15.5): the sets of the mapping that declare a file of exceptions, with the lines of the file. Read only. */
  var TE_LINES = 10;
  function toolExceptionSets(list) {
    return (list || []).map(function (s) {
      var entries = s.entries || [];
      return { set: s.suite, format: s.format, file: s.source, reason: s.reason, count: entries.length, lines: entries.slice(0, TE_LINES),
        more: Math.max(0, entries.length - TE_LINES), error: s.error || null, empty: !s.error && entries.length === 0 };
    });
  }

  var api = { readableChanges: readableChanges, valueMarks: valueMarks, autoNote: autoNote, pendingModel: pendingModel, applyDiscoveryRequest: applyDiscoveryRequest, resetDiscoveryRequest: resetDiscoveryRequest, draftOf: draftOf, toggleValue: toggleValue, payloadOf: payloadOf, changeLines: changeLines, isDirty: isDirty,
    previewModel: previewModel, validateException: validateException, optionalRules: optionalRules, exceptionRows: exceptionRows,
    historyRows: historyRows, deleteResultsAllowed: deleteResultsAllowed, dangerActions: dangerActions, upgradeTarget: upgradeTarget,
    saveRequest: saveRequest, previewRequest: previewRequest, addExceptionRequest: addExceptionRequest,
    toolExceptionSets: toolExceptionSets,
    deleteExceptionRequest: deleteExceptionRequest, deleteResultsRequest: deleteResultsRequest, upgradeRequest: upgradeRequest };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "settings") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
