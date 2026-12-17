/* Owner login: the one-time ticket arrives in the URL fragment (never sent to a server, so not in any access log or
   Referer). It is removed from the address at once and redeemed with a POST; the reply sets the owner cookie. */
(function () {
  var status = document.getElementById("login-status");
  var match = /^#ticket=([A-Za-z0-9_-]+)$/.exec(window.location.hash);
  if (!match) return;
  var ticket = match[1];
  window.history.replaceState(null, "", window.location.pathname);
  if (status) status.textContent = "Вхід власника…";
  window.fetch("/api/owner-login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ ticket: ticket })
  }).then(function (resp) {
    if (resp.ok) { window.location.replace("/"); return; }
    return resp.text().then(function (text) {
      if (status) status.textContent = text.replace(/^codeintel:\s*/, "") || "Вхід не вдався.";
    });
  }).catch(function () {
    if (status) status.textContent = "Сервіс не відповів. Спробуйте ще раз.";
  });
})();
