/* Shell wiring: the theme button and the catalogue pill of the top bar. Page logic lives in static/pages/. */
(function () {
  "use strict";
  var ui = window.RulesUI;
  var root = document.documentElement;

  function stored() {
    try { return window.localStorage.getItem("rules-theme"); } catch (e) { return null; }
  }

  function applyChoice(choice) {
    if (choice === "light" || choice === "dark") root.setAttribute("data-theme", choice);
    else root.removeAttribute("data-theme");
    var btn = document.getElementById("theme-btn");
    if (btn) btn.setAttribute("aria-label", "Тема: " + ui.themeLabel(choice) + ". Змінити тему");
  }

  var btn = document.getElementById("theme-btn");
  applyChoice(stored());
  if (btn) {
    btn.addEventListener("click", function () {
      var next = ui.nextThemeChoice(stored());
      try {
        if (next === "system") window.localStorage.removeItem("rules-theme");
        else window.localStorage.setItem("rules-theme", next);
      } catch (e) { /* storage may be blocked: the choice then lasts until reload */ }
      applyChoice(next === "system" ? null : next);
    });
  }

  var logout = document.getElementById("logout-btn");
  if (logout) {  // «Вийти» is there only while the owner session is active
    ui.fetchJson("/api/session").then(function (s) {
      if (s && s.owner) logout.hidden = false;
    }).catch(function () { /* no session info: the button stays hidden */ });
    logout.addEventListener("click", function () {
      ui.fetchJson("/api/owner-logout", { method: "POST" }).then(function () { window.location.reload(); })
        .catch(function () { window.location.reload(); });
    });
  }

  var pill = document.getElementById("catalogue-pill");
  if (pill) {
    ui.fetchJson("/api/catalogue").then(function (cat) {
      if (!cat || !cat.version) return;
      document.getElementById("catalogue-sha").textContent = ui.shortSha(cat.version.sha);
      document.getElementById("catalogue-count").textContent = "· " + ui.formatCount(cat.version.rule_count) + " " + ui.plural(cat.version.rule_count, "правило", "правила", "правил");
      pill.hidden = false;
    }).catch(function () { /* no catalogue yet: the pill stays hidden */ });
  }
})();
