# codeintel-portal

The home page of codeintel (`https://codeintel.localhost`) and the single sign-in check for the browser pages of
`*.codeintel.localhost`. Python/Starlette, `codeintel-portal:8815`, no host port, no volume.

## What it does

- **Home page** (read-only): a card per service for the selected project, and a project switcher (projects from the
  registry, with graph freshness).
  - graph: freshness (`graph_info`), commit, last build, failures in a row, watcher;
  - rules: counts, new critical findings (`findings new_only`), the last run of each suite (`/api/projects/<p>/summary`);
  - worklog: open records, buffer (`work_list`, `buffer_summary`);
  - docs: the indexed libraries and whether `<project>-docs` is among them (`list_libraries`);
  - serena: available projects, language server state (`get_current_config`).

  Links lead to the worklog and rules pages. Only reading tools are called, inside `codeintel-net`, with the agent key.
  All cards, the graph's freshness list and the rules owner state are asked **at the same time under one page budget
  of 10 s** (`cards.PAGE_BUDGET`, `Config.page_budget`): a service that has not answered when it ends becomes a red
  «timeout» card (the owner state «unknown»), the others are kept and the page renders. The project switcher comes from
  the registry file, without the network. Answers are cached for 20 s, a degraded one too, so a hung service costs one
  page load the budget, not every page load.
- **Single sign-in.** The dev-proxy asks `GET /auth` (Caddy `forward_auth`) for the browser branch of worklog and rules:

  | request | answer |
  |---|---|
  | `X-Codeintel-Token` = agent key | 200 (in practice Caddy passes it before asking, so agents never depend on the portal) |
  | valid session cookie `codeintel_session` | 200; Caddy then proxies with the agent key as a header, which the browser never sees |
  | otherwise, `Accept: text/html` | 302 to `https://codeintel.localhost/login?next=<original URL>` |
  | otherwise | 403 |

- **Login** (`/login`): one password, `CODEINTEL_PORTAL_PASSWORD` in `secrets.env` (600, git-ignored), compared in constant
  time. `./setup.sh` and `./up.sh` generate a random one when it is absent and say where it is, never what it is. There is
  no default anywhere. Ten failed attempts from one address lock that address for 15 minutes.
- **Session**: the cookie `codeintel_session` on `Domain=codeintel.localhost` (all subdomains), `HttpOnly; Secure;
  SameSite=Lax; Max-Age` 7 days. Its value is `<payload>.<HMAC-SHA256>`: issue and expiry times and a nonce, signed with
  a key derived from the agent key AND the password. Neither secret is in the cookie; changing either one ends every
  session. **Log out** clears the cookie in that browser. Sessions are stateless: a copied cookie stays valid until it
  expires or a secret changes.
- `next` after login is either a path on the portal or an http(s) URL on `codeintel.localhost` or a subdomain. Anything
  else (another host, `//host`, a backslash, userinfo, control or non-ASCII characters, other schemes) becomes `/`.

## Which hosts use it

Only the hosts with a browser page: **worklog** and **rules**, plus the portal itself. **graph, docs and serena stay
header-only**: no cookie of any kind opens them, which the rules owner-gate test (`caddy-owner-gate.sh`, check 6) has
required since before the portal. Agents are unchanged everywhere: the header is matched first, in Caddy, without the
portal.

The `@sso` branch of the dev-proxy snippet (`install.sh render_body`):

```
@sso expression `header_regexp('Cookie', '(^|;\\s*)codeintel_session=[^;]') || header({'Accept': '*text/html*'})`
handle @sso {
	forward_auth codeintel-portal:8815 { uri /auth }
	reverse_proxy <service> { header_up X-Codeintel-Token "<agent key>"; request_buffers 64KiB; flush_interval -1 }
}
```

Two measured facts behind its shape (Caddy 2.11.4):

- `{cookie.x} != ""` in a CEL expression is **true when the cookie is absent**. The old `@owner` matcher of rules used that
  form, so every request without credentials went to rules' `/_auth/owner` (rules refused them, so nothing leaked, but no
  later branch could be reached). Both matchers now test the `Cookie` header.
- Behind `forward_auth` with `flush_interval -1`, a POST answer was cut short now and then: 7 of 2000 without
  `request_buffers`, 0 of 4000 with it, against a uvicorn upstream. On that error Caddy logs the upstream request headers,
  the injected agent key included. The same race existed on the agents' header-only branch, where the agent sends the
  key itself: 3 of 13000 POSTs without the buffer (each one a log line with the key), 0 of 17000 with it. Every
  `reverse_proxy` of the snippet now carries `request_buffers 64KiB` (`proxy_tail` in `install.sh`); responses still
  stream (`flush_interval -1`).

## Rules owner mode through the portal

Without the portal: `bin/open-page.sh rules --owner` POSTs the owner key to rules `/api/owner-ticket`, gets a one-time
ticket (60 s) and opens `https://rules.codeintel.localhost/login#ticket=…`; the rules login page redeems it
(`/api/owner-login`) for the cookie `codeintel_owner` (host-only on the rules host, HttpOnly, SameSite=Strict, a random
server-side session id, **7 days**; 30 days before the portal step, shortened for every owner session by the owner's
decision, one value for both ways in). Rules checks it itself (`/_auth/owner`); the `@owner` handle of the snippet comes
before `@sso`.

The portal adds the same step from its login page, without a second kind of login (owner's decisions recorded here):

1. **A portal session is not the owner.** Signing in gives the session of the single sign-in only. Owner rights are a
   separate, deliberate step, as today.
2. **The step** is either the checkbox «also sign in as rules owner» on the login form, or the button «Become rules
   owner» on the home page, which asks for the password again (a fresh check, not the session). Both need the portal
   password in the same POST. The portal then asks rules for a ticket itself (inside `codeintel-net`, `Authorization:
   Bearer <owner key>`) and answers `303 https://rules.codeintel.localhost/login#ticket=<ticket>`. The browser redeems it
   on the rules page exactly as with `open-page.sh`, so rules' owner cookie, its scope, the replay detection and the
   60-second ticket are unchanged (its lifetime is the 7 days above). The fragment never reaches a server or a log.
   Wrong passwords on the step and on the login feed ONE throttle per client address (10 in 15 minutes, then 429 for
   both, the right password included).
3. **The agent key never gets owner rights.** The step accepts only a portal session cookie plus the password in the
   form; the `X-Codeintel-Token` header is not a credential for it (403), and no portal route returns a ticket or the
   owner key. Agents have neither the password nor a session.
4. **The portal holds the owner key** (`CODEINTEL_OWNER_TOKEN` in its environment, from `secrets.env` like the agent
   key): it is the only way for the portal to obtain a ticket. That puts the key in one more container. The trust
   boundary does not move: the portal password and the owner key live in the same `secrets.env` (600), so whoever can
   read one can read the other; the password becomes a second way to the same right, guarded by the login throttle.
5. **Logout ends both.** The portal cannot clear rules' host-only cookie, so it ends the owner sessions on the server:
   portal logout calls a new rules endpoint `POST /api/owner-revoke` (owner key as Bearer, from the portal only) that
   drops every owner session and every unused ticket. The owner cookie left in a browser is then dead (`/_auth/owner`
   answers 403). This also ends owner sessions opened with `open-page.sh` (there is one owner). Only a logout WITH a
   portal session revokes: the agent key or a stranger cannot end owner sessions through the portal. If rules does not
   answer, the logout still happens and the login page says the owner sessions could not be ended.
6. **The home page shows the owner state** («Rules owner: on (n sessions) / off / unknown»), read from rules with the
   owner key (`GET /api/owner-sessions` → a count only, no ids). It is the state of the owner, not of this browser.
7. `bin/open-page.sh rules --owner` keeps working unchanged.

Rules changes: two endpoints, both requiring the owner key as Bearer and refusing the agent key, an owner session and no
credential (403; wrong keys feed rules' wrong-key limit): `POST /api/owner-revoke` (`{"revoked_sessions", "dropped_tickets"}`)
and `GET /api/owner-sessions` (`{"sessions": n}`); and `SESSION_TTL_S` 7 days. The dev-proxy answers 403 for both paths on
the public rules site (a `handle` of its own, the first one: a bare `respond` would run after the agent-key `handle`,
measured), so only the portal inside `codeintel-net` reaches them.

## Running

```sh
./up.sh portal                 # build and start (single compose project); generates the password if absent
./install.sh proxy             # writes the codeintel.localhost site and the @sso branches, validates, reloads Caddy
```

The portal reads the registry (`CODEINTEL_PROJECTS_FILE` in `.cache/compose.env`, mounted read-only) and the agent key
and the password from `secrets.env` through compose. Environment: `PORTAL_DOMAIN` (default `codeintel.localhost`),
`PORTAL_SESSION_DAYS` (7), `PORTAL_REGISTRY`, `PORTAL_UPSTREAM_<SERVICE>` (override a service address).

## Tests

```sh
services/portal/run-tests.sh              # unit tests (auth, app, cards) + server/tests/caddy-sso.sh
services/portal/run-tests.sh -p 'test_auth*'
```

`caddy-sso.sh` renders the real snippet with `install.sh render-site` from a throw-away overlay, runs it on a real Caddy
(the dev-proxy image) in front of the portal code of this tree and a fake uvicorn upstream, and checks the decision matrix,
login, cookie flags, `next`, logout and the owner branch. A second Caddy without the portal's `forward_auth` is the red
control. Random keys per run, unique container names, nothing live is touched.

Python dependencies: `server/requirements-lock.txt`, compiled with uv 0.9.5 (`uv pip compile requirements.in
--generate-hashes --exclude-newer 2026-12-07 --exclude-newer-package mcp=2026-12-19 --exclude-newer-package
mcp-types=2026-12-19 --python-version 3.12 --python-platform linux`; mcp 2.4.0 — owner's decision 21.12.2026). The same versions as the
worklog image, without dulwich and urllib3.
