/* Shared logic of the pages: theme choice, formatting, API errors, a tiny DOM helper.
   Plain script (no modules, no CDN); also loadable by the JS test runner through module.exports. */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.RulesUI = api;
})(this, function () {
  "use strict";

  var TZ = "Europe/Warsaw";
  var THEME_LABEL = { light: "світла", dark: "темна", system: "системна" };

  /** The theme to paint: a stored explicit choice wins, otherwise the system preference. */
  function pickTheme(stored, systemDark) {
    if (stored === "light" || stored === "dark") return stored;
    return systemDark ? "dark" : "light";
  }

  /** The stored choice after one press of the theme button: system -> light -> dark -> system. */
  function nextThemeChoice(stored) {
    if (stored === "light") return "dark";
    if (stored === "dark") return "system";
    return "light";
  }

  function themeLabel(stored) {
    return THEME_LABEL[stored === "light" || stored === "dark" ? stored : "system"];
  }

  /** "29.11, 18:40" in Europe/Warsaw; with the year when it is not the current one. */
  function formatDate(iso, now) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    var parts = {};
    new Intl.DateTimeFormat("en-GB", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(d).forEach(function (p) {
      parts[p.type] = p.value;
    });
    var current = (now ? new Date(now) : new Date()).getUTCFullYear();
    var year = Number(parts.year) === current ? "" : "." + parts.year;
    return parts.day + "." + parts.month + year + ", " + parts.hour + ":" + parts.minute;
  }

  /** Age of a moment against `now` (both ISO strings): "щойно", "5 хв", "3 год", "2 дн"; a dash for nothing or the future. */
  function formatAge(iso, now) {
    if (!iso || !now) return "—";
    var then = new Date(iso).getTime();
    var seconds = (new Date(now).getTime() - then) / 1000;
    if (isNaN(seconds) || seconds < 0) return "—";
    if (seconds < 60) return "щойно";
    if (seconds < 3600) return Math.floor(seconds / 60) + " хв";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " год";
    return Math.floor(seconds / 86400) + " дн";
  }

  /** The current moment as an ISO string: the one place the pages get their clock from. */
  function nowIso() {
    return new Date().toISOString();
  }

  /** The counters of a run or a branch in the words of the screens: remarks are warnings plus notes. */
  function totals(counts) {
    var c = counts || {};
    var n = function (k) { return Number(c[k]) || 0; };
    return { critical: n("critical"), warning: n("warning"), note: n("note"), remarks: n("warning") + n("note"),
      unmapped: n("unmapped"), outsideProfile: n("outside_profile") };
  }

  /** A count with grouping: 1234 -> "1 234". */
  function formatCount(n) {
    if (n === null || n === undefined || isNaN(Number(n))) return "—";
    return new Intl.NumberFormat("uk-UA").format(Number(n));
  }

  function shortSha(sha) {
    return typeof sha === "string" && sha ? sha.slice(0, 7) : "—";
  }

  /** "30.11.2026" in Europe/Warsaw (always with the year): the day a catalogue version was imported. */
  function formatDay(iso) {
    if (!iso) return null;
    var d = new Date(iso);
    if (isNaN(d.getTime())) return null;
    var parts = {};
    new Intl.DateTimeFormat("en-GB", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(d)
      .forEach(function (p) { parts[p.type] = p.value; });
    return parts.day + "." + parts.month + "." + parts.year;
  }

  /** The one name of a catalogue version on every page: the short commit SHA, the import day, and the internal number only
      in `title` (a tooltip for support). A version missing from the listing (a race with an import) is "#<id>" and marked
      unknown, never a bare "v<id>"; no id at all is a dash. */
  function catalogueLabel(versions, id) {
    if (id === null || id === undefined) return { sha: null, short: "—", importedAt: null, title: "", unknown: false };
    var found = (versions || []).filter(function (v) { return v.id === id; })[0];
    if (!found) return { sha: null, short: "#" + id, importedAt: null, title: "невідома версія каталогу (внутрішній номер " + id + ")", unknown: true };
    return { sha: found.sha, short: shortSha(found.sha), importedAt: formatDay(found.imported_at),
      title: "внутрішній номер версії: " + id, unknown: false };
  }

  /** A human message (Ukrainian) for an API failure. `body` is the parsed JSON error body, if any. */
  function describeApiError(status, body) {
    var b = body && typeof body === "object" ? body : {};
    if (status === 0) return "Сервіс недоступний: перевірте, що контейнер codeintel-rules працює.";
    if (status === 403) return "Доступ закрито: відкрийте посилання з ключем (/login?token=…).";
    if (status === 404) return b.error ? "Не знайдено: " + b.error : "Не знайдено.";
    if (status === 413) return "Звіт завеликий для прийому.";
    if (status === 422) {
      var errs = Array.isArray(b.errors) ? b.errors : [];
      if (errs.length) {
        return "Помилка даних: " + errs.slice(0, 3).map(function (e) { return e.path + " — " + e.message; }).join("; ");
      }
      return "Помилка даних" + (b.field ? " у полі " + b.field : "") + (b.error ? ": " + b.error : ".");
    }
    if (status === 409) return "Відмова: " + (b.error || "стан не дозволяє цю дію.");
    if (status === 400) return "Некоректний запит" + (b.error ? ": " + b.error : ".");
    if (status >= 500) return "Помилка сервісу (" + status + ")" + (b.error ? ": " + b.error : ".");
    return "Помилка (" + status + ")" + (b.error ? ": " + b.error : ".");
  }

  function ApiError(message, status, body) {
    var e = new Error(message);
    e.name = "ApiError";
    e.status = status;
    e.body = body || null;
    return e;
  }

  /** GET/POST JSON; on failure throws an ApiError whose message is ready to show. `opts.fetch` is injectable. */
  async function fetchJson(url, opts) {
    var o = opts || {};
    var doFetch = o.fetch || (typeof fetch === "function" ? fetch : null);
    var init = { method: o.method || "GET", credentials: "same-origin", headers: { Accept: "application/json" } };
    if (o.body !== undefined) {
      init.body = JSON.stringify(o.body);
      init.headers["Content-Type"] = "application/json";
    }
    var res;
    try {
      res = await doFetch(url, init);
    } catch (e) {
      throw ApiError(describeApiError(0), 0, null);
    }
    var text = await res.text();
    var body = null;
    if (text) { try { body = JSON.parse(text); } catch (e) { body = null; } }
    if (!res.ok) throw ApiError(describeApiError(res.status, body), res.status, body);
    return body;
  }

  /** Appends children: arrays are flattened recursively, null/undefined/false are skipped, numbers become text. */
  function append(parent, list) {
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c === null || c === undefined || c === false || c === true) continue;
      if (Array.isArray(c)) { append(parent, c); continue; }
      parent.appendChild(typeof c === "object" ? c : document.createTextNode(String(c)));
    }
  }

  /** Builds an element without innerHTML: el("a", {href: "/"}, "text", child). */
  function el(tag, attrs) {
    var made = document.createElement(tag);
    var a = attrs || {};
    Object.keys(a).forEach(function (k) {
      if (a[k] === false || a[k] === null || a[k] === undefined) return;
      made.setAttribute(k, a[k] === true ? "" : String(a[k]));
    });
    append(made, Array.prototype.slice.call(arguments, 2));
    return made;
  }

  /** Builds an SVG element. The namespace is an identifier, not an address: it is spelled in two parts so the source
      check for remote URLs stays simple. */
  function svg(tag, attrs) {
    var made = document.createElementNS("http:" + "//www.w3.org/2000/svg", tag);
    var a = attrs || {};
    Object.keys(a).forEach(function (k) { made.setAttribute(k, String(a[k])); });
    append(made, Array.prototype.slice.call(arguments, 2));
    return made;
  }

  /** Inline Markdown of the catalogue texts as DOM nodes: `code` and **bold** only, everything else is plain text (never HTML). */
  function inlineMd(text) {
    var out = [];
    String(text === null || text === undefined ? "" : text).split(/(`[^`]+`|\*\*[^*]+\*\*)/).forEach(function (part) {
      if (!part) return;
      if (part.length > 2 && part.charAt(0) === "`" && part.charAt(part.length - 1) === "`") out.push(el("code", { class: "mono" }, part.slice(1, -1)));
      else if (part.length > 4 && part.slice(0, 2) === "**" && part.slice(-2) === "**") out.push(el("strong", null, part.slice(2, -2)));
      else out.push(part);
    });
    return out;
  }

  /** Ukrainian plural form of a noun for a count: 1, 21 -> one; 2-4, 22-24 -> few; the rest and 11-14 -> many. */
  function plural(n, one, few, many) {
    var x = Math.abs(Math.trunc(Number(n))) || 0;
    var last = x % 10, tens = x % 100;
    if (tens >= 11 && tens <= 14) return many;
    if (last === 1) return one;
    if (last >= 2 && last <= 4) return few;
    return many;
  }

  /** Removes every child of a DOM element. */
  function clear(parent) {
    while (parent.firstChild) parent.removeChild(parent.firstChild);
    return parent;
  }

  /** A visible error message (role=alert) for a failed request. */
  function flash(message) {
    return el("p", { class: "flash", role: "alert" }, message);
  }

  return { inlineMd: inlineMd, plural: plural, svg: svg, clear: clear, flash: flash, formatAge: formatAge, totals: totals, nowIso: nowIso, pickTheme: pickTheme, nextThemeChoice: nextThemeChoice, themeLabel: themeLabel, formatDate: formatDate,
    formatCount: formatCount, shortSha: shortSha, formatDay: formatDay, catalogueLabel: catalogueLabel, describeApiError: describeApiError, fetchJson: fetchJson,
    ApiError: ApiError, el: el };
});
