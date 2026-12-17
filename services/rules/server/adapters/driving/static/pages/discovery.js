/* Discovery of one project: what the service found in the commit of the registry branch, with the evidence, why the level is
   what it is, the stack and the history. The pure functions come first; the DOM layer runs only when the container is there.
   Texts of the evidence (markers, paths) come from the catalogue and the commit; this page only describes them. */
(function (root) {
  "use strict";
  var ui = root.RulesUI;

  var EFFECT_TEXT = { written: "записано як налаштування", applied: "застосовано автоматично",
    "waits for the owner": "чекає власника", unchanged: "без змін", failed: "помилка",
    "taken by the owner": "власник застосував зміни discovery", "reset by the owner": "власник скинув налаштування до пропозиції" };
  var TRIGGER_TEXT = { start: "старт сервісу", poll: "новий коміт гілки", ingest: "прийом прогону", catalogue: "імпорт каталогу",
    mcp: "агент (MCP)", page: "кнопка на сторінці" };
  var DIM_TEXT = { profile: "Тип архітектури", approaches: "Підходи", process: "Процес і команда", facets: "Фасети", level: "Суворість" };

  var NOTE_TEXT = { "no discovery data in catalogue: process and facets are not proposed, the level is the default":
    "каталог не має даних discovery для процесу, фасетів і рівня: пропонуються лише тип і підходи, рівень — типовий" };

  /** A note of the evidence in Ukrainian (known ones by text, the rest by pattern; unknown technical text stays as it is). */
  function noteText(note) {
    if (!note) return "";
    if (NOTE_TEXT[note]) return NOTE_TEXT[note];
    var m = /^blocked by unless: (.+)$/.exec(note);
    if (m) return "заблоковано: " + m[1];
    if (note === "no markers") return "у каталозі немає маркерів";
    m = /^(.+): could not be parsed/.exec(note);
    if (m) return m[1] + ": файл не вдалося розібрати";
    m = /^(.+): unknown manifest format/.exec(note);
    if (m) return m[1] + ": невідомий формат маніфесту";
    return note;
  }

  /** One condition of a level rule in Ukrainian, from its structured form (never from the English message of the service). */
  function conditionText(c) {
    if (c.ok === undefined && c.message) return c.message;  // a condition without structure (an older record) keeps the text it has
    if (c.skipped) return c.check + ": не потрібна, фасет " + c.when_facet + " не запропоновано";
    if (c.closed_world || c.roots_every) {
      if (c.roots_total > 1 || c.roots_every) return c.check + ": " + (c.closed_world ? "замкнений світ" : "файли") + " у " + c.roots_with + " з " + c.roots_total + " коренів";
      return c.check + ": " + (c.ok ? "замкнений світ підтверджено" : "ознак замкненого світу немає");
    }
    if (c.roots_total > 1) return c.check + ": файли у " + c.roots_with + " з " + c.roots_total + " коренів";
    return c.check + ": " + (c.ok ? "знайдено" : "не знайдено");
  }

  function ruleFailures(r) {
    var out = (r.all || []).filter(function (c) { return !c.ok; }).map(conditionText);
    if ((r.any || []).length && !(r.any || []).some(function (c) { return c.ok; })) out.push("жодна з умов: " + (r.any || []).map(conditionText).join("; "));
    return out;
  }

  function effectText(effect) { return EFFECT_TEXT[effect] || effect || "—"; }
  function triggerText(trigger) { return TRIGGER_TEXT[trigger] || trigger || "—"; }

  /** The marker as it stands in the catalogue, in words. */
  function markerLabel(m) {
    if (typeof m === "string") return m;
    if (m === null || typeof m !== "object") return String(m);
    if (m.path !== undefined && m.min_distinct !== undefined) return m.path + " · різних каталогів ≥ " + m.min_distinct;
    if (m.path !== undefined) return m.path + (m.min > 1 ? " · файлів ≥ " + m.min : "");
    if (m.dep !== undefined) return "пакети " + m.dep.join(", ") + " (" + m.ecosystem + ")";
    if (m.content !== undefined) return "вміст /" + m.content + "/ у " + (m["in"] || []).join(", ") + (m.min_files > 1 ? " · файлів ≥ " + m.min_files : "");
    if (m.languages_min !== undefined) return "мов у проєкті ≥ " + m.languages_min;
    if (m.authors_min !== undefined) return "авторів ≥ " + m.authors_min + " в останніх " + m.commits + " комітах";
    if (m.registry !== undefined) return "у реєстрі оверлею є блок " + m.registry;
    if (m.overlay !== undefined) return "проєкт відомий сервісу " + m.overlay;
    if (m.any !== undefined) return "будь-який із " + m.any.length;
    if (m.all !== undefined) return "усі " + m.all.length;
    return JSON.stringify(m);
  }

  /** Flat table rows of one evidence entry: a marker per row, nested groups indented. */
  function evidenceRows(markers, depth) {
    var out = [];
    (markers || []).forEach(function (e) {
      out.push({ marker: markerLabel(e.marker), hit: !!e.hit, count: e.count, examples: (e.examples || []).join(", "), depth: depth || 0 });
      if (e.children) out = out.concat(evidenceRows(e.children, (depth || 0) + 1));
    });
    return out;
  }

  function entryOf(evidence, dimension, id) {
    return (evidence.entries || []).filter(function (e) { return e.dimension === dimension && e.id === id; })[0] || null;
  }

  function fraction(e) { return e.hits + "/" + e.total; }

  /** Five rows «що знайшов discovery»: type, approaches, process, facets, level — each with its values, the reason and the evidence. */
  function foundRows(proposal, evidence) {
    var entries = evidence.entries || [];
    var rows = [];
    var chosen = proposal.profile;
    var profileEntry = entryOf(evidence, "profiles", chosen);
    var fallback = !!(evidence.profile && evidence.profile.fallback);
    rows.push({ key: "profile", dim: DIM_TEXT.profile, values: [chosen],
      why: fallback ? "запасний вибір: жоден профіль не підтвердився маркерами структури"
        : "маркери " + (profileEntry ? fraction(profileEntry) : "—") + (profileEntry && profileEntry.semantics === "all-of" ? " (потрібні всі)" : ""),
      evidenceLabel: profileEntry ? "маркери «" + chosen + "»" : "немає маркерів", evidence: profileEntry ? evidenceRows(profileEntry.markers) : [],
      alternatives: entries.filter(function (e) { return e.dimension === "profiles" && e.id !== chosen && e.hits > 0; })
        .map(function (e) { return { id: e.id, score: fraction(e), why: e.proposed ? "спрацював, але поступився за глибиною extends чи порядком каталогу" : "виконано не всі маркери" }; }) });
    function group(key, dimension, values, label) {
      var list = entries.filter(function (e) { return e.dimension === dimension; });
      var proposed = list.filter(function (e) { return e.proposed; });
      var shown = proposed.concat(list.filter(function (e) { return !e.proposed; }));
      var flat = [];
      shown.forEach(function (e) {
        flat.push({ marker: e.id + (e.proposed ? " · запропоновано" : " · ні") + " (" + fraction(e) + ")", hit: e.proposed, count: e.hits, examples: noteText(e.note), depth: 0, head: true });
        evidenceRows(e.markers, 1).forEach(function (r) { flat.push(r); });
      });
      rows.push({ key: key, dim: label, values: values, why: values.length + " з " + list.length + " значень каталогу",
        evidenceLabel: list.length + " " + ui.plural(list.length, "значення", "значення", "значень"), evidence: flat, alternatives: [] });
    }
    group("approaches", "approaches", proposal.approaches || [], DIM_TEXT.approaches);
    group("process", "process", (proposal.dims || {}).process || [], DIM_TEXT.process);
    group("facets", "facets", proposal.facets || [], DIM_TEXT.facets);
    rows.push({ key: "level", dim: DIM_TEXT.level, values: [proposal.level], why: levelModel(evidence.level || {}).summary, evidenceLabel: "перевірки проєкту",
      evidence: [], alternatives: [] });
    return rows;
  }

  /** «Чому рівень»: the level rules top to bottom with the one that held, and the check × root tables. */
  function levelModel(level) {
    var rules = (level.rules || []).map(function (r) {
      var conds = (r.all || []).concat(r.any || []).map(conditionText);
      return { name: r.level, held: !!r.held, state: r.held ? "виконується" : "не виконується",
        rule: conds.length ? conds.join(" · ") : "умов немає — рівень за замовчуванням", why: r.held ? "" : ruleFailures(r).join("; ") };
    });
    var perRoot = [], repo = [];
    (level.table || []).forEach(function (c) {
      if (c.scope === "per-root") {
        perRoot.push({ id: c.id || c.check, kind: c.kind, rows: c.rows.map(function (row) {
          var f = row.files[0];
          return { root: row.root, file: f ? f.path : "—", lines: row.closed_world_lines, files: row.file_count,
            result: row.closed_world ? "замкнений світ" : row.file_count ? "перевірка є, ознак замкненого світу немає" : "перевірки немає", ok: !!row.closed_world };
        }) });
      } else {
        var r0 = c.rows[0] || { file_count: 0, files: [] };
        repo.push({ id: c.check, kind: c.kind, count: r0.file_count, examples: r0.files.map(function (f) { return f.path; }).join(", ") });
      }
    });
    var notHeld = rules.filter(function (r) { return !r.held && r.why; }).map(function (r) { return r.name + " не виконується: " + r.why; });
    var summary = (rules.some(function (r) { return r.held; }) ? level.level + " виконується" : "жодне правило рівня не виконалось — рівень за замовчуванням") + (notHeld.length ? ". " + notHeld.join(". ") : "");
    return { level: level.level, summary: summary, ladder: rules, perRoot: perRoot, repo: repo };
  }

  /** Languages and roots of the stack. */
  function stackModel(stack) {
    var langs = (stack.languages || []).map(function (l) { return { name: l.language, pct: Math.round(l.share * 1000) / 10 + " %", files: l.files, share: l.share }; });
    var roots = (stack.roots || []).map(function (r) {
      var fws = (r.frameworks || []);
      return { path: r.path, langs: (r.languages || []).map(function (l) { return l.language + " " + Math.round(l.share * 100) + " %"; }).join(", ") || "—",
        files: (r.languages || []).reduce(function (n, l) { return n + l.files; }, 0),
        frameworks: fws.map(function (f) { return f.name + " " + f.version; }),
        sources: fws.map(function (f) { return f.source; }), noLock: fws.some(function (f) { return !f.exact; }) };
    });
    return { langs: langs, roots: roots };
  }

  function sameList(a, b) { return JSON.stringify((a || []).slice().sort()) === JSON.stringify((b || []).slice().sort()); }

  /** What a proposal changes against the previous one (for the history line). */
  function changeSummary(prev, cur) {
    if (!cur) return "—";
    if (!prev) return "перша пропозиція: " + cur.profile + " · " + (cur.facets || []).length + " " + ui.plural((cur.facets || []).length, "фасет", "фасети", "фасетів") + " · " + cur.level;
    var parts = [];
    if (prev.profile !== cur.profile) parts.push("тип " + prev.profile + " → " + cur.profile);
    if (prev.level !== cur.level) parts.push("суворість " + prev.level + " → " + cur.level);
    [["approaches", "підходи"], ["facets", "фасети"]].forEach(function (p) {
      var add = (cur[p[0]] || []).filter(function (x) { return (prev[p[0]] || []).indexOf(x) < 0; });
      var del = (prev[p[0]] || []).filter(function (x) { return (cur[p[0]] || []).indexOf(x) < 0; });
      if (add.length || del.length) parts.push(p[1] + ": " + add.map(function (x) { return "+" + x; }).concat(del.map(function (x) { return "−" + x; })).join(" "));
    });
    if (!sameList((prev.dims || {}).process, (cur.dims || {}).process)) parts.push("процес: " + ((cur.dims || {}).process || []).join(" + "));
    return parts.length ? parts.join("; ") : "пропозиція та сама";
  }

  /** History rows, newest first as the API gives them; each row compares with the next (older) record that has a proposal. */
  function historyRows(list) {
    return list.map(function (d, i) {
      var older = list.slice(i + 1).filter(function (x) { return x.proposal; })[0];
      return { id: d.id, commit: d.commit ? ui.shortSha(d.commit) : "—", at: d.finished_at, trigger: triggerText(d.trigger), status: d.status,
        what: d.status === "ok" ? changeSummary(older ? older.proposal : null, d.proposal) : (d.error || "помилка"), effect: effectText(d.effect) };
    });
  }

  function statusModel(d) {
    return { title: "Discovery #" + d.id + (d.status === "ok" ? " · завершено" : " · помилка"), ok: d.status === "ok", commit: d.commit ? ui.shortSha(d.commit) : "—",
      branch: d.branch, at: d.finished_at, trigger: triggerText(d.trigger), effect: effectText(d.effect), error: d.error, durationMs: d.duration_ms };
  }

  function recountRequest(project) { return { url: "/api/projects/" + project + "/discoveries", method: "POST", body: {} }; }
  function listRequest(project) { return { url: "/api/projects/" + project + "/discoveries?limit=30" }; }
  function detailRequest(project, id) { return { url: "/api/projects/" + project + "/discoveries/" + id }; }

  // ---- phase 2B: structure, stack decisions, host part (DESIGN 15.8) ---------------------------------------------------
  var EVAL_TEXT = { "layer-direction": "напрям шарів", "closed-world": "замкнений світ", "public-only": "лише public між контекстами",
    "context-acyclic": "контексти без циклів", "cross-root": "між коренями", semgrep: "Semgrep (хост)" };
  var STATE_TEXT = { evaluated: "оцінено", partial: "оцінено частково", "not-applicable": "не застосовне", "not-bound": "не оцінено", host: "на хості" };
  var PARTIAL_DONE = { "public-only": "імпорти між контекстами йдуть лише у файли ролі public" };
  var PARTIAL_LEFT = { "public-only": "карта стрілок між контекстами: вона в рішеннях проєкту, а не в даних" };
  var REC_KIND_TEXT = { fix: "виправити", "adopt-check": "додати перевірку", mapping: "відповідності", "confirm-stack": "підтвердити стек" };
  var GRAPH_TEXT = { ok: "граф: вага вжитку є", truncated: "граф: відповідь обрізано", unavailable: "граф недоступний" };

  /** Pills of the status block: the graph and the host part. */
  function structurePills(structure) {
    if (!structure) return { graph: { text: "структура ще не пораховано", cls: "badge-no" }, host: { text: "хост-частини немає", cls: "badge-no" } };
    var g = structure.graph_status;
    return { graph: { text: GRAPH_TEXT[g] || g, cls: g === "ok" && !structure.mismatch ? "badge-ok" : "badge-wa" },
      host: hostModel(structure, null).pill };
  }

  /** The warning over the page when the graph describes another commit than the analysis, or the answer is cut. */
  function graphWarning(structure, commit) {
    if (!structure) return null;
    if (structure.graph_status === "unavailable" && structure.graph_kept) return { title: "Граф недоступний — uses застарілі", text: "Вага вжитку лишилась із попереднього підрахунку (граф описував " + ui.shortSha(structure.graph_sha) + ") і застаріла" + (structure.graph_reason ? ": " + structure.graph_reason : "") + ". Імпорти й оцінювачі працюють як звичайно." };
    if (structure.graph_status === "unavailable") return { title: "Граф недоступний", text: "Матриця лише з імпортів коміту; оцінювачі працюють як звичайно." + (structure.graph_reason ? " Причина: " + structure.graph_reason : "") };
    if (structure.graph_status === "truncated") return { title: "Відповідь графа обрізано", text: "Відповідь має рівно ліміт рядків, тож uses може бути неповним. Імпорти з коміту точні." };
    if (structure.mismatch) return { title: "Граф описує інший коміт", text: "Граф описує " + ui.shortSha(structure.graph_sha) + ", аналіз — " + ui.shortSha(commit) +
      ". Це стосується лише uses; імпорти й знахідки прив'язані до коміту аналізу." };
    return null;
  }

  /** The matrix of one code root: columns/rows are the directories, a cell has imports, uses, the mark against the direction and the re-export mark. */
  function matrixModel(matrix, rootName) {
    var cells = ((matrix && matrix.cells) || []).filter(function (c) { return c.root === rootName; });
    var dirs = {};
    cells.forEach(function (c) { dirs[c.from] = true; dirs[c.to] = true; });
    var names = Object.keys(dirs).sort();
    var byPair = {};
    cells.forEach(function (c) { byPair[c.from + "\n" + c.to] = c; });
    // "through public": EVERY import of the cell goes to a file with the role of surface (c.via_surface, counted by the service from the roles) and the
    // graph weight is larger than the imports: the extra references pass through the re-exports of that surface. Never on a cell against the direction.
    function mark(c) { return !!c && !c.against && c.imports > 0 && c.via_surface === c.imports && c.uses > c.imports; }
    var rows = names.map(function (from) {
      return { name: from, cells: names.map(function (to) {
        var c = byPair[from + "\n" + to];
        return { from: from, to: to, imports: c ? c.imports : 0, uses: c ? c.uses : 0, against: !!(c && c.against), excepted: c ? (c.excepted || 0) : 0, viaPublic: mark(c), empty: !c };
      }) };
    });
    var pairs = cells.map(function (c) { return { from: c.from, to: c.to, imports: c.imports, uses: c.uses, against: !!c.against, excepted: c.excepted || 0, viaPublic: mark(c) }; });
    return { name: rootName, dirs: names, rows: rows, pairs: pairs, against: pairs.filter(function (p) { return p.against; }),
      hasViaPublic: pairs.some(function (p) { return p.viaPublic; }),
      hasExcepted: pairs.some(function (p) { return p.excepted > 0; }),
      foot: pairs.length + " " + ui.plural(pairs.length, "пара", "пари", "пар") + " тек · " + pairs.reduce(function (n, p) { return n + p.imports; }, 0) +
        " імпортів · " + pairs.reduce(function (n, p) { return n + p.uses; }, 0) + " uses" };
  }

  /** Tabs of the roots with the number of cells against the direction. */
  function rootTabs(matrix) {
    var roots = (matrix && matrix.roots) || [];
    return roots.map(function (r) {
      var against = ((matrix.cells) || []).filter(function (c) { return c.root === r && c.against; }).length;
      return { name: r, against: against };
    });
  }

  /** The evaluators with the state in words; "not evaluated" are the rules with no evaluator and no other machine check. */
  function notEvaluatedModel(structure, coverage) {
    var checked = {};
    ((coverage && coverage.rules) || []).forEach(function (r) { checked[r.rule_id] = r.state; });
    var list = (structure && structure.not_evaluated) || [];
    var unchecked = list.filter(function (r) { return r.state === "not-bound" && !r.human_only && checked[r.rule_id] !== "passed" && checked[r.rule_id] !== "failed"; });
    var human = list.filter(function (r) { return r.human_only; }).length;
    var partial = ((structure && structure.evaluators) || []).filter(function (e) { return e.state === "partial"; }).map(function (e) {
      return { id: e.rule_id, evaluator: EVAL_TEXT[e.evaluator] || e.evaluator, done: PARTIAL_DONE[e.evaluator] || "перевірено частину правила", left: PARTIAL_LEFT[e.evaluator] || e.reason || "—" };
    });
    var na = ((structure && structure.evaluators) || []).filter(function (e) { return e.state === "not-applicable"; })
      .map(function (e) { return { id: e.rule_id, evaluator: EVAL_TEXT[e.evaluator] || e.evaluator, why: e.reason }; });
    return { rows: unchecked.slice(0, 20).map(function (r) { return { id: r.rule_id, why: "немає оцінювача, сторожа чи тесту" }; }), n: unchecked.length, human: human,
      shown: Math.min(20, unchecked.length), partial: partial, notApplicable: na };
  }

  /** The tiles and the table "what is already used": guards of the overlay, project tests, evaluators, nothing. */
  var GUARD_TOOLS = { "import-linter": "контракти", "dependency-cruiser": "правила", "golangci-lint": "списки", semgrep: "правила" };
  function coverageModel(summary, structure) {
    var suites = (summary && summary.suites) || [];
    // the numbers come from the guard FILES (structure.guards); a number the files do not give is a dash with the reason, never a guess
    var guards = structure && Array.isArray(structure.guards) ? structure.guards.map(function (g) {
      return { tool: g.tool, suite: g.file, n: g.n === null || g.n === undefined ? "—" : String(g.n), unit: g.unit, detail: g.detail || "", reason: g.n === null || g.n === undefined ? (g.reason || "число з файлів не виведено") : "" };
    }) : suites.filter(function (s) { return GUARD_TOOLS[s.tool]; }).map(function (s) {
      return { tool: s.tool, suite: s.suite, n: s.tests_total === null || s.tests_total === undefined ? "—" : String(s.tests_total), unit: GUARD_TOOLS[s.tool], status: s.status,
        detail: "", reason: s.tests_total === null || s.tests_total === undefined ? "звіт сторожа не містить числа перевірок" : "" };
    });
    var tests = suites.filter(function (s) { return s.format === "junit" || s.format === "go-test-json"; });
    var evals = ((structure && structure.evaluators) || []).filter(function (e) { return e.state === "evaluated" || e.state === "partial"; });
    var totals = ((summary && summary.coverage) || {}).totals || {};
    var checkedBy = {};
    (((summary && summary.coverage) || {}).rules || []).forEach(function (r) { checkedBy[r.rule_id] = r.checked_by || []; });
    var rows = ((structure && structure.evaluators) || []).filter(function (e) { return e.evaluator || (/^ARCH-/.test(e.rule_id) && !e.human_only); }).map(function (e) {
      var by = (checkedBy[e.rule_id] || []).filter(function (s) { return s !== "discovery-structure" && s !== "discovery-semgrep"; });
      return { id: e.rule_id, by: by.length ? by.join(", ") : "—", ev: e.evaluator ? (EVAL_TEXT[e.evaluator] || e.evaluator) + " · " + (STATE_TEXT[e.state] || e.state) : STATE_TEXT[e.state] };
    }).sort(function (a, b) { return a.id < b.id ? -1 : 1; });
    return { tiles: [{ k: "Сторожі оверлею", n: guards.length, sub: "набори сторожів у прогонах" }, { k: "Тести проєкту", n: tests.length, sub: "набори тестів у прогонах" },
      { k: "Оцінювачі discovery", n: evals.length, sub: "правил оцінено" }, { k: "Нічим", n: totals.not_checked || 0, sub: ui.plural(totals.not_checked || 0, "правило", "правила", "правил") + " без машинної перевірки" }],
      guards: guards, rows: rows };
  }

  /** Findings of the evaluators (the runs of discovery-structure and discovery-semgrep), the first 20 places per rule. */
  function problemsModel(structure, runs) {
    var byRule = {};
    (runs || []).forEach(function (run) {
      (run.findings || []).forEach(function (f) {
        if (f.excepted_source || f.outside_profile) return;
        (byRule[f.rule_id || f.raw_rule] = byRule[f.rule_id || f.raw_rule] || []).push({ where: (f.path || "—") + (f.line ? ":" + f.line : ""), msg: f.message || "", severity: f.severity });
      });
    });
    var ev = {};
    ((structure && structure.evaluators) || []).forEach(function (e) { ev[e.rule_id] = e; });
    var rules = Object.keys(byRule).sort().map(function (id) {
      var all = byRule[id];
      return { id: id, evaluator: ev[id] ? (EVAL_TEXT[ev[id].evaluator] || ev[id].evaluator) : "—", total: all.length, shown: all.slice(0, 20), more: Math.max(0, all.length - 20) };
    });
    var recs = ((structure && structure.recommendations) || []).map(function (r) {
      return { kind: REC_KIND_TEXT[r.kind] || r.kind, rule: r.rule_id || r.root || "", text: r.text };
    });
    return { recs: recs, rules: rules, total: rules.reduce(function (n, r) { return n + r.total; }, 0) };
  }

  /** The host part: nothing yet / partial / done, what it brought and the command that makes it. */
  function hostModel(structure, project) {
    var host = structure ? structure.host : null;
    var cmd = "services/rules/discover.sh --project " + (project || "<проєкт>");
    if (!host) return { state: "none", pill: { text: "хост-частини немає", cls: "badge-no" }, text: "Semgrep-оцінювачі ARCH-004 і ARCH-006 і сторожі проєкту біжать на хості. Результату для цього коміту ще немає.", rows: [], cmd: cmd };
    var done = host.status === "ok";
    return { state: done ? "done" : "partial", pill: { text: done ? "хост-частина є" : "хост-частина неповна", cls: done ? "badge-ok" : "badge-wa" },
      text: done ? "Хост-частина отримана для цього коміту." : "Хост-частина прийшла зі статусом «" + host.status + "»: щось не виміряно, перезапустіть команду.",
      rows: [{ k: "прогонів", v: String((host.runs || []).length) }, { k: "інструменти", v: Object.keys(host.tools || {}).map(function (t) { return t + " " + host.tools[t]; }).join(", ") || "—" },
        { k: "отримано", v: host.received_at || "—" }, { k: "тривалість", v: host.duration_ms + " мс" }], cmd: cmd };
  }

  /** Components of the stack with the owner's decision on each (the key is root:ecosystem:name). */
  function stackComponents(stack, decisions) {
    var out = [];
    ((stack && stack.roots) || []).forEach(function (r) {
      (r.frameworks || []).forEach(function (f) {
        var key = r.path + ":" + f.ecosystem + ":" + f.name;
        var d = (decisions || {})[key];
        out.push({ key: key, name: f.name, version: f.version, source: f.source, exact: !!f.exact, root: r.path,
          state: d ? d.status : "open", reason: d ? d.reason : null, at: d ? d.at : null });
      });
    });
    return out;
  }

  function stackSummary(components) {
    return { ok: components.filter(function (c) { return c.state === "confirmed"; }).length, bad: components.filter(function (c) { return c.state === "rejected"; }).length,
      open: components.filter(function (c) { return c.state === "open"; }).length };
  }

  function decisionRequest(project, key, status, reason) {
    return { url: "/api/projects/" + project + "/stack/" + encodeURIComponent(key).replace(/%3A/g, ":").replace(/%2F/g, "/") + "/decision", method: "POST", body: reason ? { status: status, reason: reason } : { status: status } };
  }
  function summaryRequest(project) { return { url: "/api/projects/" + project + "/summary" }; }
  function runRequest(project, id) { return { url: "/api/projects/" + project + "/runs/" + id }; }

  // ---- DOM layer -------------------------------------------------------------------------------------------------
  function start(app) {
    var h = ui.el;
    var project = app.getAttribute("data-project");
    var wanted = new URLSearchParams(location.search).get("id");
    var now = ui.nowIso();

    var owner = false;
    ui.fetchJson(listRequest(project).url).then(function (hist) {
      var list = hist.discoveries;
      if (!list.length) return { hist: list, detail: null };
      var ok = list.filter(function (d) { return d.status === "ok"; })[0];
      var pick = wanted ? Number(wanted) : (ok || list[0]).id;
      return ui.fetchJson(detailRequest(project, pick).url).then(function (d) { return { hist: list, detail: d }; });
    }).then(function (res) {
      if (!res.detail || !res.detail.structure) return Object.assign(res, { summary: null, runs: [] });
      // the coverage of the other suites, the findings of the evaluators and who is looking: none of them may break the page
      var st = res.detail.structure;
      var runIds = [st.run_id].concat(((st.host || {}).runs) || []).filter(function (x) { return x !== null && x !== undefined; }).slice(0, 6);
      return Promise.all([
        ui.fetchJson(summaryRequest(project).url).catch(function () { return null; }),
        ui.fetchJson("/api/session").catch(function () { return { owner: false }; }),
        Promise.all(runIds.map(function (id) { return ui.fetchJson(runRequest(project, id).url).catch(function () { return null; }); }))
      ]).then(function (more) { owner = !!(more[1] && more[1].owner); return Object.assign(res, { summary: more[0], runs: more[2].filter(Boolean) }); });
    }).then(function (res) { render(res.hist, res.detail, res.summary, res.runs); })
      .catch(function (e) { ui.clear(app); app.appendChild(ui.flash(e.message)); });

    function copyButton(text) {
      var btn = h("button", { type: "button", class: "btn btn-small", "aria-label": "Копіювати команду" }, "Копіювати");
      btn.addEventListener("click", function () {
        var done = function () { btn.textContent = "Скопійовано"; };
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, function () { btn.textContent = "Не вдалося"; });
        else btn.textContent = "Скопіюйте вручну";
      });
      return btn;
    }

    /** The stack with the owner's decision on every component; the decision never changes the proposal of discovery. */
    function stackConfirmSection(d, stackNotes) {
      var comps = stackComponents(d.stack, d.stack_decisions);
      var sum = stackSummary(comps);
      var m = stackModel(d.stack);
      var list = h("ul", { class: "plain" }, comps.map(function (c) {
        var state = { confirmed: ["підтверджено", "badge-ok"], rejected: ["хибний", "badge-cr"], open: ["без рішення", "badge-wa"] }[c.state];
        var note = h("span", { class: "flash-inline small", role: "status" });
        var box = h("div", { class: "stack-sm" });
        function decide(status, reason) {
          var req = decisionRequest(project, c.key, status, reason);
          return ui.fetchJson(req.url, { method: req.method, body: req.body }).then(function () { window.location.reload(); })
            .catch(function (e) { note.textContent = e.message; });
        }
        var actions = null;
        if (owner && c.state === "open") {
          var ok = h("button", { type: "button", class: "btn btn-small" }, "Підтвердити");
          ok.addEventListener("click", function () { decide("confirmed"); });
          var bad = h("button", { type: "button", class: "btn btn-small", "aria-expanded": "false" }, "Позначити хибним…");
          bad.addEventListener("click", function () {
            if (box.firstChild) { ui.clear(box); bad.setAttribute("aria-expanded", "false"); return; }
            bad.setAttribute("aria-expanded", "true");
            var id = "why-" + c.key.replace(/[^a-z0-9]/gi, "-");
            var why = h("textarea", { id: id, rows: "2", "aria-required": "true" });
            var go = h("button", { type: "button", class: "btn btn-small btn-primary" }, "Позначити хибним");
            go.addEventListener("click", function () {
              if (!why.value.trim()) { note.textContent = "Вкажіть причину — без неї рішення не зберігається."; why.setAttribute("aria-invalid", "true"); return; }
              decide("rejected", why.value.trim());
            });
            box.appendChild(h("form", { class: "stack-sm card-inner", "aria-label": "Позначити хибним: " + c.name },
              h("label", { for: id, class: "strong small" }, "Чому " + c.name + " — хибний компонент стеку? (обов'язково)"), why,
              h("span", { class: "muted small" }, "Компонент буде закреслено з причиною. Пропозиція discovery і налаштування не зміняться."), go));
          });
          actions = h("div", { class: "row-wrap" }, ok, bad);
        }
        return h("li", { class: "item stack-sm" },
          h("div", { class: "row-between" },
            h("div", { class: "stack-sm grow" },
              h("span", { class: "row-wrap" }, h("b", { class: c.state === "rejected" ? "struck" : null }, c.name + " " + c.version), h("span", { class: "mono small muted" }, c.key)),
              h("span", { class: "small muted" }, "доказ: ", h("span", { class: "mono" }, c.source), c.exact ? null : h("span", { class: "badge badge-wa" }, "без lock-файла — діапазон")),
              c.reason ? h("span", { class: "small" }, "Причина: " + c.reason) : null),
            h("span", { class: "badge " + state[1] }, state[0]), actions),
          box, note);
      }));
      return h("section", { class: "card stack", "aria-labelledby": "stack-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "stack-h" }, "Стек — підтвердження"),
          h("span", { class: "muted small" }, "Компоненти з lock-файлів коміту. Рішення стосується компонента й переживає нові discovery; пропозиції discovery воно не змінює."),
          h("ul", { class: "plain row-wrap", "aria-label": "Підсумок рішень" }, h("li", { class: "badge badge-ok" }, "підтверджено " + sum.ok), h("li", { class: "badge badge-cr" }, "хибні " + sum.bad),
            h("li", { class: "badge badge-wa" }, "без рішення " + sum.open))),
        stackNotes && stackNotes.length ? h("p", { class: "muted small" }, stackNotes.map(noteText).join(" · ")) : null,
        h("ul", { class: "plain row-wrap" }, m.langs.map(function (l) { return h("li", { class: "badge badge-no" }, h("b", null, l.name), " " + l.pct + " · " + l.files + " файлів"); })),
        comps.length ? list : h("p", { class: "muted small" }, "Компонентів стеку не знайдено."),
        owner ? null : h("p", { class: "muted small" }, "Підтверджує й позначає хибним лише власник у своїй сесії."));
    }

    /** The matrix directory -> directory: a root per tab, two numbers per cell; on a narrow screen a list of the edges against the direction. */
    function matrixSection(d) {
      var st = d.structure, tabs = rootTabs(st.matrix);
      if (!tabs.length) return null;
      var current = tabs[0].name;
      var body = h("div", { class: "stack" });
      var tablist = h("div", { class: "tablist", role: "tablist", "aria-label": "Корінь коду" });
      function draw() {
        ui.clear(body); ui.clear(tablist);
        tabs.forEach(function (t) {
          var b = h("button", { type: "button", role: "tab", class: "tabbtn", "aria-selected": t.name === current ? "true" : "false" }, t.name,
            t.against ? h("span", { class: "count" }, t.against + " проти напряму") : null);
          b.addEventListener("click", function () { current = t.name; draw(); });
          tablist.appendChild(b);
        });
        var m = matrixModel(st.matrix, current);
        body.appendChild(m.dirs.length ? matrixTable(m) : h("p", { class: "muted small" }, "У цьому корені немає ребер між теками."));
        body.appendChild(matrixList(m));
        body.appendChild(h("div", { class: "stack-sm small muted" }, h("span", null, m.foot),
          m.hasExcepted ? h("span", { role: "note" }, h("b", null, "в — виняток сторожа проєкту."), " Імпорт проти напряму, який дозволяє власний файл винятків сторожа: це не порушення, але він показаний.") : null,
          m.hasViaPublic ? h("span", { role: "note" }, h("b", null, "п — через public, не порушення."), " Усі імпорти клітинки йдуть у файли public, а посилання графа йдуть крізь його реекспорти до місця визначення, тож uses більший за imports.") : null,
          h("span", null, "нерозв'язаних відносних імпортів: " + ((st.detail || {}).unresolved_imports || 0)),
          ((st.detail || {}).notes || []).filter(function (n) { return /went into the run/.test(n); }).map(function (n) { return h("span", { role: "note", class: "small" }, "Обрізано: " + n); })));
      }
      draw();
      return h("section", { class: "card stack", "aria-labelledby": "mx-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "mx-h" }, "Структура — тека → тека"),
          h("span", { class: "muted small" }, "Рядок — звідки, стовпець — куди. У клітинці ", h("b", null, "imports"), " — імпорти з коміту (точно, на них працюють оцінювачі) і ",
            h("b", null, "uses"), " — посилання з графа коду (вага). Глибина " + st.matrix.depth + " від кореня, тести не враховано.")),
        tablist,
        h("div", { class: "row-wrap small muted mx-legend" }, h("span", null, h("b", null, "12"), " / 340 — imports / uses"), h("span", null, h("span", { class: "mx-sw", "aria-hidden": "true" }), " проти напряму шарів"),
          h("span", null, "р — uses без imports або uses ≫ imports"), h("span", null, "· — немає ребер")),
        body);
    }

    function matrixTable(m) {
      return h("div", { class: "table-wrap mx-wide", tabindex: "0", role: "region", "aria-label": "Матриця залежностей кореня " + m.name }, h("table", { class: "tbl mx" },
        h("caption", { class: "sr-only" }, "Матриця залежностей кореня " + m.name + ": imports з коміту і uses з графа"),
        h("thead", null, h("tr", null, h("th", { scope: "col" }, "з ↓ · у →"), m.dirs.map(function (n) { return h("th", { scope: "col", class: "mono small" }, n); }))),
        h("tbody", null, m.rows.map(function (r) {
          return h("tr", null, h("th", { scope: "row", class: "mono small" }, r.name), r.cells.map(function (c) {
            if (c.empty) return h("td", { class: "mx-cell mx-empty", "aria-label": c.from + " → " + c.to + ": немає ребер" }, "·");
            return h("td", { class: "mx-cell" + (c.against ? " mx-against" : ""), "aria-label": c.from + " → " + c.to + ": imports " + c.imports + ", uses " + c.uses + (c.against ? ", проти напряму шарів" : "") },
              h("b", null, String(c.imports)), h("span", { class: "muted small" }, " / " + c.uses), c.viaPublic ? h("span", { class: "mx-re", title: "через public" }, " п") : null, c.excepted ? h("span", { class: "mx-re", title: "виняток сторожа" }, " в") : null);
          }));
        }))));
    }

    /** The narrow form: the edges against the direction first, all pairs below. */
    function matrixList(m) {
      return h("div", { class: "stack-sm mx-narrow" }, h("h3", null, "Ребра проти напряму · " + m.name + " · " + m.against.length),
        m.against.length ? null : h("span", { class: "muted small" }, "Ребер проти напряму немає."),
        h("ul", { class: "plain stack-sm" }, m.against.map(function (p) {
          return h("li", { class: "card-inner" }, h("span", { class: "mono small break" }, p.from + " → " + p.to), h("span", { class: "small" }, " imports ", h("b", null, String(p.imports)), " · uses " + p.uses)); })),
        h("details", null, h("summary", null, "Усі пари тек · " + m.pairs.length),
          h("ul", { class: "plain stack-sm" }, m.pairs.map(function (p) {
            return h("li", null, h("span", { class: "mono small break" }, p.from + " → " + p.to), h("span", { class: "small" }, " " + p.imports + " / " + p.uses + (p.viaPublic ? " п" : "") + (p.excepted ? " в" : ""))); }))));
    }

    function coverageSection(summary, st) {
      var m = coverageModel(summary, st);
      var excepted = summary && summary.counts ? (summary.counts.excepted || 0) : 0;
      return h("section", { class: "card stack", "aria-labelledby": "cv-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "cv-h" }, "Що вже використано"),
          h("span", { class: "muted small" }, "Правило може мати кілька перевірок; «нічим» — без жодної машинної.")),
        h("ul", { class: "plain tiles" }, m.tiles.map(function (t) { return h("li", { class: "tile" }, h("span", { class: "tile-label" }, t.k), h("span", { class: "tile-num" }, String(t.n)), h("span", { class: "tile-sub" }, t.sub)); })),
        m.guards.length ? h("div", { class: "stack-sm" }, h("h3", null, "Сторожі оверлею"), h("ul", { class: "plain stack-sm" }, m.guards.map(function (g) {
          return h("li", { class: "row-wrap" }, h("b", null, g.tool), h("span", { title: g.reason || null }, g.n + " " + g.unit), g.detail ? h("span", { class: "small muted" }, g.detail) : null, h("span", { class: "mono small muted" }, g.suite)); }))) : null,
        m.rows.length ? h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Чим перевіряється кожне архітектурне правило" }, h("table", { class: "tbl" },
          h("caption", { class: "sr-only" }, "Чим перевіряється кожне архітектурне правило"),
          h("thead", null, h("tr", null, ["Правило", "Набори прогонів", "Оцінювач discovery"].map(function (t) { return h("th", { scope: "col" }, t); }))),
          h("tbody", null, m.rows.map(function (r) { return h("tr", null, h("th", { scope: "row" }, h("a", { class: "mono", href: "/catalogue/rules/" + r.id }, r.id)), h("td", { class: "small" }, r.by), h("td", { class: "small" }, r.ev)); })))) : null,
        h("a", { class: "card-inner row-between", href: "/p/" + project + "/settings" }, h("span", null, "Винятки інструментів: ", h("b", null, String(excepted)), " — не входять у «Критичні» й «Зауваження»"), h("span", null, "Налаштування →")));
    }

    function notEvaluatedSection(summary, st) {
      var m = notEvaluatedModel(st, summary && summary.coverage);
      return h("section", { class: "card stack", "aria-labelledby": "ne-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "ne-h" }, "Не оцінено · " + m.n),
          h("span", { class: "muted small" }, "Чинні правила з машинною перевіркою, яких не перевіряє ні сторож, ні тест проєкту, ні оцінювач. Це не «виконано». Правила «перевіряє людина» (" + m.human + ") — окремо, на «Огляді».")),
        m.rows.length ? h("ul", { class: "plain stack-sm" }, m.rows.map(function (r) {
          return h("li", { class: "row-wrap" }, h("a", { class: "mono", href: "/catalogue/rules/" + r.id }, r.id), h("span", { class: "small muted" }, r.why)); })) : h("p", { class: "muted small" }, "Немає."),
        m.n > m.shown ? h("span", { class: "muted small" }, "Показано " + m.shown + " з " + m.n + " · ", h("a", { href: "/catalogue" }, "усі в каталозі")) : null,
        h("div", { class: "stack-sm" }, h("h3", null, "Оцінено частково · " + m.partial.length),
          m.partial.length ? m.partial.map(function (p) {
            return h("div", { class: "card-inner stack-sm" }, h("span", null, h("b", { class: "mono" }, p.id), " · оцінювач " + p.evaluator),
              h("span", { class: "small" }, h("b", null, "Перевірено: "), p.done), h("span", { class: "small" }, h("b", null, "Не перевірено: "), p.left)); })
            : h("span", { class: "muted small" }, "Немає: кожен застосовний оцінювач перевіряє правило повністю."),
          m.notApplicable.length ? h("details", null, h("summary", null, "Не застосовні · " + m.notApplicable.length), h("ul", { class: "plain stack-sm" }, m.notApplicable.map(function (n) {
            return h("li", { class: "small" }, h("b", { class: "mono" }, n.id), " · " + n.evaluator + ": " + n.why); }))) : null));
    }

    function problemsSection(st, runs, commit) {
      var m = problemsModel(st, runs);
      return h("section", { class: "card stack", "aria-labelledby": "pr-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "pr-h" }, "Проблеми й рекомендації"),
          h("span", { class: "muted small" }, "Знахідки оцінювачів — звичайні прогони наборів ", h("span", { class: "mono" }, "discovery-structure"), " і ", h("span", { class: "mono" }, "discovery-semgrep"),
            " на коміті " + ui.shortSha(commit) + ". Перелік лише для читання; прийняти чи відхилити рекомендацію — у фазі 3."), h("span", { class: "badge " + (m.total ? "badge-cr" : "badge-ok") }, m.total + " " + ui.plural(m.total, "знахідка", "знахідки", "знахідок"))),
        h("h3", null, "Рекомендації · " + m.recs.length),
        m.recs.length ? h("ol", { class: "plain stack-sm" }, m.recs.map(function (r) {
          return h("li", { class: "card-inner row-wrap" }, h("span", { class: "badge badge-ac" }, r.kind), r.rule ? h("span", { class: "mono small" }, r.rule) : null, h("span", { class: "small" }, r.text)); })) : h("p", { class: "muted small" }, "Рекомендацій немає."),
        h("h3", null, "За оцінювачами"),
        m.rules.length ? m.rules.map(function (r) {
          return h("article", { class: "card-inner stack-sm", "aria-label": r.id + " · " + r.evaluator },
            h("div", { class: "row-wrap" }, h("a", { class: "mono", href: "/catalogue/rules/" + r.id }, r.id), h("span", { class: "muted small" }, r.evaluator), h("span", { class: "badge badge-cr" }, r.total + " " + ui.plural(r.total, "знахідка", "знахідки", "знахідок"))),
            h("ul", { class: "plain stack-sm" }, r.shown.map(function (f) { return h("li", { class: "small" }, h("span", { class: "mono break" }, f.where), " — " + f.msg); })),
            r.more ? h("span", { class: "muted small" }, "і ще " + r.more + " · ", h("a", { href: "/p/" + project + "/findings" }, "усі знахідки")) : null); })
          : h("p", { class: "muted small" }, "Оцінювачі не знайшли порушень."),
        h("a", { class: "small", href: "/p/" + project + "/findings" }, "Усі знахідки →"));
    }

    function hostCard(st) {
      var m = hostModel(st, project);
      return h("section", { class: "card stack", "aria-labelledby": "hp-h" },
        h("div", { class: "row-between" }, h("h2", { id: "hp-h" }, "Хост-частина"), h("span", { class: "badge " + m.pill.cls }, m.pill.text)),
        h("span", { class: "small" }, m.text),
        m.rows.length ? h("dl", { class: "meta" }, m.rows.map(function (r) { return h("div", null, h("dt", { class: "muted small" }, r.k), h("dd", null, r.v)); })) : null,
        h("div", { class: "stack-sm" }, h("span", { class: "muted small" }, "Команда на хості"), h("div", { class: "row-wrap" }, h("code", { class: "mono small break" }, m.cmd), copyButton(m.cmd))),
        h("ol", { class: "notes" }, h("li", null, "запис discovery для коміту (або той самий);"), h("li", null, "git archive коміту → копія в .cache/;"),
          h("li", null, "Semgrep ARCH-004, ARCH-006 і самоперевірка;"), h("li", null, "--with-guards: сторожі проєкту, лише коли HEAD чекауту = коміт;"), h("li", null, "результат → сюди. Дерево проєкту не змінюється.")));
    }

    function graphCard(st) {
      var g = (st.detail || {}).graph || {};
      var rows = [{ k: "стан", v: GRAPH_TEXT[st.graph_status] || st.graph_status }, { k: "коміт графа", v: st.graph_sha ? ui.shortSha(st.graph_sha) : "—" },
        { k: "відставання", v: st.mismatch ? "так — граф описує інший коміт" : "ні" }, { k: "причина", v: g.reason || "—" }];
      return h("section", { class: "card stack", "aria-labelledby": "gr-h" }, h("h2", { id: "gr-h" }, "Граф коду"),
        h("dl", { class: "meta" }, rows.map(function (r) { return h("div", null, h("dt", { class: "muted small" }, r.k), h("dd", null, r.v)); })),
        h("span", { class: "muted small" }, "Граф дає лише uses. Оцінювачі працюють на імпортах коміту, тож відставання графа знахідок не змінює."));
    }

    function evidenceTable(rows) {
      return h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Доказ: маркери, збіги й приклади шляхів" }, h("table", { class: "tbl" },
        h("thead", null, h("tr", null, ["Маркер", "Збіг", "Кількість", "Приклади шляхів"].map(function (t) { return h("th", { scope: "col" }, t); }))),
        h("tbody", null, rows.map(function (r) {
          return h("tr", { class: r.head ? "row-head" : null },
            h("td", { class: "mono small ev-d" + Math.min(r.depth, 3) }, r.marker),
            h("td", null, r.head ? null : h("span", { class: "badge " + (r.hit ? "badge-ok" : "badge-no") }, r.hit ? "так" : "ні")),
            h("td", null, String(r.count)), h("td", { class: "mono small break" }, r.examples));
        }))));
    }

    function foundSection(d) {
      var rows = foundRows(d.proposal, d.evidence);
      return h("section", { class: "card stack", "aria-labelledby": "found-h" },
        h("h2", { id: "found-h" }, "Що знайшов discovery"),
        h("p", { class: "muted small" }, "Ознаки — з каталогу dev-rules, не з коду сервісу. Розгорніть «Доказ», щоб побачити маркер, кількість збігів і приклади шляхів."),
        rows.map(function (r) {
          var body = [];
          if (r.key === "level") body.push(h("p", { class: "small" }, "Докладно — у блоці «Чому рівень» нижче."));
          else {
            if (r.evidence.length) body.push(evidenceTable(r.evidence));
            if (r.alternatives.length) body.push(h("div", { class: "stack-sm" }, h("span", { class: "strong small" }, "Не обрано"),
              h("ul", { class: "plain stack-sm small" }, r.alternatives.map(function (a) {
                return h("li", null, h("span", { class: "mono" }, a.id), " ", h("b", null, a.score), " — " + a.why); }))));
          }
          return h("div", { class: "found-row" }, h("span", { class: "dim-label" }, r.dim),
            h("div", { class: "stack-sm" },
              h("ul", { class: "plain row-wrap", "aria-label": r.dim }, r.values.length ? r.values.map(function (v) { return h("li", { class: "badge badge-ac mono" }, v); }) : h("li", { class: "muted small" }, "нічого")),
              h("span", { class: "muted small" }, r.why),
              r.key === "level" ? null : h("details", { class: "evidence" }, h("summary", null, "Доказ · " + r.evidenceLabel), body)));
        }));
    }

    function stackSection(stack, notes) {
      var m = stackModel(stack);
      return h("section", { class: "card stack", "aria-labelledby": "stack-h" }, h("h2", { id: "stack-h" }, "Стек"),
        notes && notes.length ? h("p", { class: "muted small" }, notes.map(noteText).join(" · ")) : null,
        h("ul", { class: "plain row-wrap" }, m.langs.map(function (l) {
          return h("li", { class: "badge badge-no" }, h("b", null, l.name), " " + l.pct + " · " + l.files + " файлів"); })),
        h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Корені коду, мови й фреймворки" }, h("table", { class: "tbl" }, h("caption", { class: "sr-only" }, "Корені коду, мови й фреймворки з lock-файлів"),
          h("thead", null, h("tr", null, ["Корінь", "Мови", "Фреймворки й версії", "Джерело версій"].map(function (t) { return h("th", { scope: "col" }, t); }))),
          h("tbody", null, m.roots.map(function (r) {
            return h("tr", null, h("th", { scope: "row", class: "mono small" }, r.path, h("span", { class: "muted small block" }, r.files + " файлів")),
              h("td", { class: "small" }, r.langs),
              h("td", { class: "small" }, r.frameworks.length ? r.frameworks.join(", ") : "—"),
              h("td", { class: "mono small break" }, r.sources.length ? r.sources.join(", ") : "—",
                r.noLock ? h("span", { class: "badge badge-wa" }, "без lock-файла — діапазон") : null));
          })))));
    }

    function levelSection(level) {
      var m = levelModel(level);
      return h("section", { class: "card stack", "aria-labelledby": "lv-h" },
        h("h2", { id: "lv-h" }, "Чому рівень ", h("span", { class: "badge badge-ac mono" }, m.level)),
        h("p", { class: "muted small" }, m.summary),
        h("ol", { class: "plain stack-sm", "aria-label": "Правила рівнів згори вниз" }, m.ladder.map(function (l) {
          return h("li", { class: "ladder-step" + (l.held ? " ladder-on" : "") }, h("span", { class: "strong" }, l.name, " ",
            h("span", { class: "badge " + (l.held ? "badge-ok" : "badge-no") }, l.state)), h("span", { class: "small" }, l.rule)); })),
        m.perRoot.map(function (c) {
          return h("div", { class: "stack-sm" }, h("h3", null, "Перевірка ", h("span", { class: "mono" }, c.id), " × корінь коду"),
            h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Перевірка " + c.id + " за коренями коду" }, h("table", { class: "tbl" },
              h("thead", null, h("tr", null, ["Корінь", "Файл перевірки", "Рядки closed_world", "Результат"].map(function (t) { return h("th", { scope: "col" }, t); }))),
              h("tbody", null, c.rows.map(function (r) {
                return h("tr", null, h("th", { scope: "row", class: "mono small" }, r.root), h("td", { class: "mono small break" }, r.file), h("td", null, String(r.lines)),
                  h("td", null, h("span", { class: "badge " + (r.ok ? "badge-ok" : "badge-wa") }, r.result))); }))))); }),
        m.repo.length ? h("div", { class: "stack-sm" }, h("h3", null, "Перевірки рівня репозиторію"),
          h("ul", { class: "plain stack-sm" }, m.repo.map(function (c) {
            return h("li", { class: "stack-sm" }, h("span", null, h("b", { class: "mono" }, c.id), " · " + c.count + " " + ui.plural(c.count, "файл", "файли", "файлів")),
              h("span", { class: "mono small muted break" }, c.examples || "—")); }))) : null);
    }

    function historySection(list) {
      var rows = historyRows(list);
      return h("section", { class: "card stack", "aria-labelledby": "hist-h" }, h("h2", { id: "hist-h" }, "Історія discovery"),
        h("p", { class: "muted small" }, "нові першими · записи лише додаються"),
        rows.length ? h("ol", { class: "plain stack-sm" }, rows.map(function (r) {
          return h("li", { class: "stack-sm hist-item" }, h("span", null, h("a", { href: "?id=" + r.id }, h("b", null, "#" + r.id)), " ", h("span", { class: "mono small" }, r.commit), " ",
            h("span", { class: "muted small" }, ui.formatDate(r.at, now))),
            h("span", { class: "muted small" }, "тригер: " + r.trigger), h("span", { class: "small" }, r.what), h("span", { class: "small strong" }, r.effect)); }))
          : h("p", { class: "muted small" }, "Записів ще немає."));
    }

    function ruleCard() {
      return h("section", { class: "card stack", "aria-labelledby": "rule-h" }, h("h2", { id: "rule-h" }, "Як discovery пише налаштування"),
        h("span", { class: "small" }, h("b", null, "Перший запуск"), " — записує пропозицію як налаштування."),
        h("span", { class: "small" }, h("b", null, "Далі"), " — застосовує нову пропозицію сам, поки ви налаштувань не змінювали."),
        h("span", { class: "small" }, h("b", null, "Після вашої правки"), " — нічого не змінює, а показує в «Налаштуваннях» плашку «discovery бачить зміни»; застосувати — один клік власника."),
        h("span", { class: "muted small" }, "Агент може лише перерахувати discovery; ваших значень він не змінить."));
    }

    function render(list, d, summary, runs) {
      ui.clear(app);
      if (!d) {
        app.appendChild(h("div", { class: "empty" }, h("p", { class: "strong" }, "Discovery ще не відпрацював"),
          h("p", { class: "muted" }, "Він рахується на старті сервісу, після імпорту каталогу й коли гілка реєстру отримує новий коміт.")));
        app.appendChild(recountButton(null));
        return;
      }
      var s = statusModel(d);
      var msg = h("span", { class: "flash-inline small", role: "status" });
      var status = h("section", { class: "card row-between", "aria-labelledby": "st-h" },
        h("div", { class: "stack-sm" }, h("h2", { id: "st-h" }, s.title, " ", h("span", { class: "badge " + (s.ok ? "badge-ok" : "badge-cr") }, s.ok ? "ok" : "помилка")),
          h("span", { class: "muted small" }, "коміт ", h("span", { class: "mono" }, s.commit), " гілки " + s.branch + " · " + ui.formatDate(s.at, now) + " · тригер: " + s.trigger + " · " + s.durationMs + " мс"),
          h("span", { class: "small" }, "Налаштування: ", h("b", null, s.effect), " · ", h("a", { href: "/p/" + project + "/settings" }, "відкрити налаштування")),
          d.structure ? h("ul", { class: "plain row-wrap", "aria-label": "Джерела структури" }, h("li", { class: "badge badge-ok" }, "імпорти коміту · " + ((d.structure.detail || {}).edges || 0)),
            h("li", { class: "badge " + structurePills(d.structure).graph.cls }, structurePills(d.structure).graph.text), h("li", { class: "badge " + structurePills(d.structure).host.cls }, structurePills(d.structure).host.text)) : null,
          s.error ? h("span", { class: "flash-inline small", role: "alert" }, s.error) : null, msg),
        recountButton(msg));
      var st = d.structure;
      var main = [status];
      var warn = st ? graphWarning(st, d.commit) : null;
      if (warn) main.push(h("div", { class: "hint-box", role: "status" }, h("b", null, warn.title + ". "), warn.text));
      var side = [];
      if (d.status === "ok") {
        main.push(foundSection(d), st ? stackConfirmSection(d, d.evidence.notes) : stackSection(d.stack, d.evidence.notes), levelSection(d.evidence.level));
        if (st) { main.push(matrixSection(d), coverageSection(summary, st), notEvaluatedSection(summary, st), problemsSection(st, runs, d.commit)); side.push(hostCard(st), graphCard(st)); }
        else main.push(h("section", { class: "hint-box", "aria-label": "Структура" }, "Структуру ще не пораховано: вона рахується після discovery."));
      }
      app.appendChild(h("div", { class: "cols" }, h("div", { class: "main" }, main), h("aside", { class: "side" }, side, historySection(list), ruleCard())));
    }

    function recountButton(msg) {
      var btn = h("button", { type: "button", class: "btn" }, "Перерахувати discovery");
      btn.addEventListener("click", function () {
        btn.disabled = true;
        var req = recountRequest(project);
        ui.fetchJson(req.url, { method: req.method, body: req.body }).then(function (r) {
          if (r.deduped) { if (msg) msg.textContent = "Нічого нового: коміт, каталог і словник ті самі."; btn.disabled = false; return; }
          window.location.reload();
        }).catch(function (e) { if (msg) msg.textContent = e.message; btn.disabled = false; });
      });
      return btn;
    }
  }

  var api = { markerLabel: markerLabel, evidenceRows: evidenceRows, foundRows: foundRows, levelModel: levelModel, stackModel: stackModel,
    changeSummary: changeSummary, noteText: noteText, conditionText: conditionText, historyRows: historyRows, statusModel: statusModel, effectText: effectText, triggerText: triggerText,
    recountRequest: recountRequest, listRequest: listRequest, detailRequest: detailRequest,
    structurePills: structurePills, graphWarning: graphWarning, matrixModel: matrixModel, rootTabs: rootTabs, notEvaluatedModel: notEvaluatedModel,
    coverageModel: coverageModel, problemsModel: problemsModel, hostModel: hostModel, stackComponents: stackComponents, stackSummary: stackSummary,
    decisionRequest: decisionRequest, summaryRequest: summaryRequest, runRequest: runRequest };
  if (typeof module === "object" && module.exports) module.exports = api;
  var app = typeof document !== "undefined" ? document.getElementById("app") : null;
  if (app && app.getAttribute("data-page") === "discovery") start(app);
})(typeof globalThis !== "undefined" ? globalThis : this);
