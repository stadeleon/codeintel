"""Фальшивий Jira Cloud (REST v3) для тестів: myself, search/jql, issue worklog GET/POST/PUT.

Стан — у пам'яті. Сторінки навмисно малі (page=2), щоб перевірити пагінацію.
`drop_after_store` — номери POST (1-based), на яких запис зберігається, а з'єднання рветься
без відповіді (втрачена відповідь); `drop_before_store` — рветься, нічого не зберігши.
"""
from __future__ import annotations

import base64
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

EMAIL, TOKEN = "me@example.test", "fake-token-SECRET-123"


class FakeJira:
    def __init__(self, tz="Europe/Warsaw", page=2):
        self.tz = tz
        self.page = page
        self.me = "acc-me"
        self.worklogs: dict[str, list[dict]] = {}
        self.issues: dict[str, dict] = {}  # key → {summary, status, priority, assignee, type, parent}
        self.next_id = 1000
        self.posts: list[dict] = []
        self.puts: list[dict] = []
        self.fail_put: set[int] = set()  # номери PUT (1-based), на яких Jira відповідає 500 і нічого не змінює
        self.requests: list[tuple[str, str]] = []
        self.drop_after_store: set[int] = set()
        self.drop_before_store: set[int] = set()
        self.lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _auth_ok(self):
                want = "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
                return self.headers.get("Authorization") == want

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.requests.append(("GET", self.path))
                if not self._auth_ok():
                    return self._send(401, {"errorMessages": ["auth"]})
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if u.path == "/rest/api/3/myself":
                    return self._send(200, {"accountId": fake.me, "timeZone": fake.tz, "emailAddress": EMAIL})
                if u.path == "/rest/api/3/search/jql":
                    return self._send(200, fake._search(q))
                parts = u.path.split("/")
                if len(parts) == 6 and parts[4] == "issue":
                    i = fake.issues.get(parts[5])
                    return self._send(200, {"key": parts[5], "fields": fake._fields(parts[5])}) if i \
                        else self._send(404, {"errorMessages": ["Issue does not exist"]})
                if len(parts) == 7 and parts[4] == "issue" and parts[6] == "worklog":
                    return self._send(200, fake._list(parts[5], q))
                self._send(404, {"errorMessages": ["not found"]})

            def do_POST(self):
                fake.requests.append(("POST", self.path))
                if not self._auth_ok():
                    return self._send(401, {"errorMessages": ["auth"]})
                u = urlparse(self.path)
                parts = u.path.split("/")
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                with fake.lock:
                    n = len(fake.posts) + 1
                    fake.posts.append({"key": parts[5], "body": body, "query": u.query})
                    if n in fake.drop_before_store:
                        self.close_connection = True
                        self.connection.shutdown(2)
                        return
                    wl = fake.add(parts[5], fake.me, body["started"], body["timeSpentSeconds"],
                                  comment=body.get("comment"), properties=body.get("properties"))
                    if n in fake.drop_after_store:
                        self.close_connection = True
                        self.connection.shutdown(2)
                        return
                self._send(201, wl)

            def do_PUT(self):
                fake.requests.append(("PUT", self.path))
                if not self._auth_ok():
                    return self._send(401, {"errorMessages": ["auth"]})
                u = urlparse(self.path)
                parts = u.path.split("/")
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                with fake.lock:
                    fake.puts.append({"key": parts[5], "id": parts[7] if len(parts) > 7 else None, "body": body,
                                      "query": u.query})
                    if len(fake.puts) in fake.fail_put:
                        return self._send(500, {"errorMessages": ["boom"]})
                    if len(parts) != 8 or parts[6] != "worklog":
                        return self._send(404, {"errorMessages": ["not found"]})
                    wl = next((w for w in fake.worklogs.get(parts[5], []) if w["id"] == parts[7]), None)
                    if wl is None:
                        return self._send(404, {"errorMessages": ["Worklog does not exist"]})
                    # як Jira Cloud: що не передано (коментар, властивості) — лишається
                    for k in ("started", "timeSpentSeconds"):
                        if k in body:
                            wl[k] = body[k]
                self._send(200, wl)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def add(self, key, author, started, seconds, comment=None, properties=None):
        self.next_id += 1
        wl = {"id": str(self.next_id), "issueId": key, "author": {"accountId": author},
              "started": started, "timeSpentSeconds": seconds,
              "comment": comment or {"type": "doc", "version": 1, "content": [
                  {"type": "paragraph", "content": [{"type": "text", "text": "manual"}]}]},
              "properties": properties or []}
        self.worklogs.setdefault(key, []).append(wl)
        return wl

    def _search(self, q):
        jql = q.get("jql", "")
        import re
        m = re.search(r"project in \(([^)]*)\)", jql)
        if m and "worklogAuthor" not in jql:
            return self._search_status(q, {x.strip() for x in m.group(1).split(",")})
        assert m and "worklogAuthor = currentUser()" in jql, jql
        allowed = {x.strip() for x in m.group(1).split(",")}
        keys = sorted(k for k, ws in self.worklogs.items()
                      if k.split("-")[0] in allowed and any(w["author"]["accountId"] == self.me for w in ws))
        start = int(q.get("nextPageToken") or 0)
        chunk = keys[start:start + self.page]
        out = {"issues": [{"id": k, "key": k} for k in chunk], "isLast": start + self.page >= len(keys)}
        if not out["isLast"]:
            out["nextPageToken"] = str(start + self.page)
        return out

    def _search_status(self, q, allowed):
        import re
        jql = q["jql"]
        st = set(re.findall(r'"([^"]+)"', re.search(r"status in \(([^)]*)\)", jql).group(1)))
        mine = "assignee = currentUser()" in jql
        rank = {"Highest": 0, "High": 1, "Medium": 2, "Low": 3, "Lowest": 4}
        keys = [k for k, i in self.issues.items() if k.split("-")[0] in allowed and i["status"] in st
                and (not mine or i.get("assignee") == self.me)]
        if "ORDER BY priority" in jql:
            keys.sort(key=lambda k: rank.get(self.issues[k].get("priority", ""), 9))
        lim = int(q.get("maxResults", 50))
        return {"issues": [{"id": k, "key": k, "fields": self._fields(k)} for k in keys[:lim]], "isLast": True}

    def _fields(self, k):
        """Поля тікета як у Jira: summary, status, priority, issuetype, parent (з назвою батька)."""
        i = self.issues[k]
        f = {"summary": i["summary"], "status": {"name": i["status"]}, "priority": {"name": i.get("priority", "")},
             "issuetype": {"name": i.get("type", "Task")}}
        if i.get("parent"):
            p = self.issues.get(i["parent"], {})
            f["parent"] = {"key": i["parent"], "fields": {"summary": p.get("summary", ""),
                                                          "issuetype": {"name": p.get("type", "Epic")}}}
        return f

    def _list(self, key, q):
        ws = self.worklogs.get(key, [])
        after = int(q.get("startedAfter", -1))
        ws = [w for w in ws if datetime.strptime(w["started"], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp() * 1000 > after]
        start = int(q.get("startAt", 0))
        props = "properties" in q.get("expand", "")
        chunk = [dict(w) if props else {k: v for k, v in w.items() if k != "properties"}
                 for w in ws[start:start + self.page]]
        return {"startAt": start, "maxResults": self.page, "total": len(ws), "worklogs": chunk}
