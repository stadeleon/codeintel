/* Applied before first paint (blocking script in <head>): the stored theme choice, so there is no flash.
   The rules of choosing live in common.js (pickTheme); this file only has to be tiny and synchronous. */
(function () {
  var stored = null;
  try { stored = window.localStorage.getItem("rules-theme"); } catch (e) { /* storage may be blocked */ }
  if (stored === "light" || stored === "dark") document.documentElement.setAttribute("data-theme", stored);
})();
