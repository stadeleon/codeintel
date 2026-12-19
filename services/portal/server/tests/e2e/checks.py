"""Client side of caddy-sso.sh: requests through the REAL Caddy (rendered snippet) to the REAL portal and a fake upstream.
Prints `ok: …` / `FAIL: …` lines; exit 1 on any failure. Never prints a key, a password or a cookie value."""
import http.client
import json
import os
import sys
from urllib.parse import parse_qs, urlencode, urlsplit

CADDY, CONTROL = os.environ["CADDY"], os.environ["CONTROL"]
AGENT, PASSWORD = os.environ["AGENT"], os.environ["PASSWORD"]
OWNER = os.environ.get("OWNER", "")
SECRETS = tuple(s for s in (AGENT, PASSWORD, OWNER) if s)
PORT = 8080
HTML = "text/html,application/xhtml+xml,*/*;q=0.8"
JSONA = "application/json"
fails = 0


def ok(cond, what):
    global fails
    print(("ok: " if cond else "FAIL: ") + what)
    if not cond:
        fails += 1


def req(host, path="/", method="GET", accept=JSONA, headers=None, body=None, caddy=CADDY):
    c = http.client.HTTPConnection(caddy, PORT, timeout=10)
    h = {"Host": f"{host}:{PORT}", "Accept": accept}
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read().decode(errors="replace")
    out = {"status": r.status, "headers": {k.lower(): v for k, v in r.getheaders()},
           "set_cookie": [v for k, v in r.getheaders() if k.lower() == "set-cookie"], "body": data}
    c.close()
    leaked = [s for s in SECRETS if s in data or any(s in v for v in out["headers"].values())]
    if leaked:
        ok(False, f"{method} {host}{path}: a secret is in the answer")
    return out


def upstream(r):
    try:
        return json.loads(r["body"])
    except ValueError:
        return {}


W, R, G, P = "worklog.codeintel.localhost", "rules.codeintel.localhost", "graph.codeintel.localhost", "codeintel.localhost"

# 1. agents: the header, unchanged (GET: the decision does not depend on the method, and the agents' branch is untouched
#    by this change, including a POST race Caddy has there today; see services/portal/README.md)
for host in (W, R, G):
    r = req(host, "/mcp", headers={"X-Codeintel-Token": AGENT})
    ok(r["status"] == 200 and upstream(r).get("token_ok"), f"1. agent header on {host} -> 200, upstream got the key")
    r = req(host, "/mcp", headers={"X-Codeintel-Token": "wrong"})
    ok(r["status"] == 403, f"1. a wrong agent header on {host} -> 403 ({r['status']})")

# 2. nothing, not a browser -> 403 at Caddy (the portal is not asked)
for host in (W, R, G):
    r = req(host, "/api/x")
    ok(r["status"] == 403 and "location" not in r["headers"], f"2. no credential, API on {host} -> 403 ({r['status']})")

# 3. a browser without a session -> 302 to the portal login with the original URL as `next`
for host in (W, R):
    r = req(host, "/days?x=1", accept=HTML)
    loc = r["headers"].get("location", "")
    u = urlsplit(loc)
    nxt = parse_qs(u.query).get("next", [""])[0]
    ok(r["status"] == 302 and f"{u.scheme}://{u.netloc}{u.path}" == "https://codeintel.localhost/login"
       and nxt == f"http://{host}:{PORT}/days?x=1", f"3. browser without login on {host} -> 302 to the login, next = the page ({r['status']}, next {nxt!r})")
r = req(G, "/", accept=HTML)
ok(r["status"] == 403, f"3. graph (no browser page) stays header-only for a browser -> 403 ({r['status']})")

# 4. login
r = req(P, "/login", accept=HTML)
ok(r["status"] == 200 and 'type="password"' in r["body"], "4. the login page is open")
r = req(P, "/login", "POST", headers={"Content-Type": "application/x-www-form-urlencoded"}, body="password=wrong&next=/")
ok(r["status"] == 401 and not r["set_cookie"], f"4. wrong password -> 401, no cookie ({r['status']})")
from urllib.parse import urlencode  # noqa: E402
form = urlencode({"password": PASSWORD, "next": f"http://{W}:{PORT}/days"})
r = req(P, "/login", "POST", headers={"Content-Type": "application/x-www-form-urlencoded"}, body=form)
sc = r["set_cookie"][0] if r["set_cookie"] else ""
low = sc.lower()
ok(r["status"] == 303 and r["headers"].get("location") == f"http://{W}:{PORT}/days", f"4. right password -> 303 to next ({r['status']})")
ok(all(f in low for f in ("httponly", "secure", "samesite=lax", "domain=codeintel.localhost", "max-age=604800", "path=/")),
   "4. session cookie: HttpOnly, Secure, SameSite=Lax, Domain=codeintel.localhost, 7 days")
SESSION = sc.split(";")[0].split("=", 1)[1] if "=" in sc else ""
ok(bool(SESSION) and not any(s in SESSION for s in SECRETS), "4. the cookie holds neither the key nor the password")
r = req(P, "/login", "POST", headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode({"password": PASSWORD, "next": "https://evil.example/"}))
ok(r["headers"].get("location") == "/", "4. next on another host -> / (no open redirect)")
COOKIE = {"Cookie": f"codeintel_session={SESSION}"}

# 5. the session opens the browser pages of worklog and rules, for pages and for their API calls
for host in (W, R):
    for accept in (HTML, JSONA):
        r = req(host, "/api/state", accept=accept, headers=COOKIE)
        u = upstream(r)
        ok(r["status"] == 200 and u.get("token_ok") is True, f"5. session on {host} ({accept.split(',')[0]}) -> 200, upstream got the key")
    r = req(host, "/api/do", "POST", headers=dict(COOKIE, **{"Content-Type": "application/json"}), body="{}")
    ok(r["status"] == 200 and upstream(r).get("method") == "POST", f"5. session POST on {host} reaches the service with its body")
r = req(G, "/mcp", "POST", headers=dict(COOKIE, **{"Content-Type": "application/json"}), body="{}")
ok(r["status"] == 403, f"5. the session does NOT open graph (header only) -> 403 ({r['status']})")

# 6. a bad cookie: API 403, browser 302; a garbage cookie never passes by itself
body_, sig = SESSION.split(".") if "." in SESSION else (SESSION, "")
TAMPERED = {"Cookie": f"codeintel_session={body_}.{sig[:-2]}{'AA' if not sig.endswith('AA') else 'BB'}"}
for host in (W, R):
    r = req(host, "/api/state", headers=TAMPERED)
    ok(r["status"] == 403 and upstream(r) == {}, f"6. tampered cookie, API on {host} -> 403, upstream not reached ({r['status']})")
    r = req(host, "/", accept=HTML, headers=TAMPERED)
    ok(r["status"] == 302, f"6. tampered cookie, browser on {host} -> 302 to login ({r['status']})")
    r = req(host, "/api/state", headers={"Cookie": "codeintel_session=x"})
    ok(r["status"] == 403, f"6. garbage cookie on {host} -> 403 ({r['status']})")

# 7. the rules owner branch comes first and is unchanged: an owner cookie goes to rules' own check (which refuses here)
r = req(R, "/api/projects", headers={"Cookie": f"codeintel_owner=forged; codeintel_session={SESSION}"})
ok(r["status"] == 403 and r["body"].startswith("owner"), f"7. an owner cookie is decided by rules' /_auth/owner, as before ({r['status']})")

# 8. the portal site
r = req(P, "/auth", headers=COOKIE)
ok(r["status"] == 404, f"8. /auth is not reachable on the public portal site -> 404 ({r['status']})")
r = req(P, "/", accept=HTML)
ok(r["status"] == 302 and r["headers"].get("location", "").startswith("/login"), f"8. portal home without login -> 302 /login ({r['status']})")
r = req(P, "/", accept=HTML, headers=COOKIE)
ok(r["status"] == 200 and all(t in r["body"] for t in ("Graph", "Rules", "Worklog", "Docs", "Serena", "Log out")),
   f"8. portal home with the session -> 200 with the five cards ({r['status']})")
r = req(P, "/api/status", headers={"X-Codeintel-Token": AGENT})
ok(r["status"] == 200 and "cards" in r["body"], f"8. /api/status with the agent header -> 200 ({r['status']})")

# 8b. the rules owner step (the portal asks the fake rules for a ticket with the owner key, inside the network)
def counts():
    c = http.client.HTTPConnection("codeintel-rules", 8814, timeout=10)
    c.request("GET", "/_test/counts")
    data = json.loads(c.getresponse().read())
    c.close()
    return data
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
RULES_LOGIN = "https://rules.codeintel.localhost/login#ticket="
before = counts()["tickets"]
r = req(P, "/login", "POST", headers=FORM, body=urlencode({"password": PASSWORD, "owner": "on", "next": "/"}))
ok(r["status"] == 303 and r["headers"].get("location", "").startswith(RULES_LOGIN) and bool(r["set_cookie"]),
   f"8b. login with «also rules owner» -> 303 to the rules login page with a ticket in the fragment, portal cookie set ({r['status']})")
r = req(P, "/owner", "POST", headers=dict(COOKIE, **FORM), body=urlencode({"password": PASSWORD}))
ok(r["status"] == 303 and r["headers"].get("location", "").startswith(RULES_LOGIN), f"8b. owner step with session + password -> 303 to the rules login ({r['status']})")
r = req(P, "/owner", "POST", headers=dict(COOKIE, **FORM), body=urlencode({"password": "wrong"}))
ok(r["status"] == 401, f"8b. owner step with session + wrong password -> 401 ({r['status']})")
r = req(P, "/owner", "POST", headers=dict(FORM, **{"X-Codeintel-Token": AGENT}), body=urlencode({"password": PASSWORD}))
ok(r["status"] == 403, f"8b. owner step with the agent key and the password but no session -> 403 ({r['status']})")
ok(counts()["tickets"] - before == 2, "8b. exactly two tickets were asked (checkbox, step), none for the refused ones")
r = req(P, "/", accept=HTML, headers=COOKIE)
ok("Rules owner: on (1 session)" in r["body"] and 'action="/owner"' in r["body"], "8b. the home page shows the owner state and the step")

# 9. logout (with a session it also ends every rules owner session)
revokes = counts()["revokes"]
r = req(P, "/logout", "POST", headers=COOKIE)
lc = (r["set_cookie"][0] if r["set_cookie"] else "").lower()
ok(r["status"] == 303 and "max-age=0" in lc and "domain=codeintel.localhost" in lc, f"9. logout clears the cookie on the domain ({r['status']})")
ok(counts()["revokes"] - revokes == 1, "9. logout asked rules to end every owner session (one revoke)")
r = req(P, "/logout", "POST", headers={"X-Codeintel-Token": AGENT})
ok(counts()["revokes"] - revokes == 1, "9. a logout with only the agent key ends no owner session")

# C. red control: the same snippet without the portal's forward_auth lets a garbage session cookie through, so 6 can fail
r = req(W, "/api/state", headers={"Cookie": "codeintel_session=x"}, caddy=CONTROL)
ok(r["status"] == 200, f"C. control: without forward_auth a garbage cookie reaches the service ({r['status']}), so check 6 can fail")

sys.exit(1 if fails else 0)
