"""Клієнт Jira Cloud REST v3 для worklog: лише ключі проєктів Jira, дозволені проєкту worklog,
і лише ворклоги поточного користувача (облікові дані — свої для кожного проєкту worklog).

Читання — тільки GET. Запис (POST worklog; PUT worklog — зміна started і тривалості при перерозподілі дня)
— лише коли allow_write=True і лише для дозволеного ключа.
Облікові дані ніколи не потрапляють у тексти помилок.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import httpx

from scheduler import TZ
from store import to_utc_str

# Entity property on every worklog the service writes (its row id): the ledger recognises its own worklogs by it.
# Per project: projects.yaml jira.property_key (an installation that already wrote worklogs keeps its old key).
PROP_KEY = "codeintel-worklog"
_PKEY = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")


class JiraError(Exception):
    pass


def load_env_file(path: str) -> dict:
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            out[k] = v
    return out


def _adf_text(node) -> str:
    if not node:
        return ""
    if isinstance(node, str):
        return node
    if node.get("type") == "text":
        return node.get("text", "")
    parts = [_adf_text(c) for c in node.get("content", [])]
    sep = "\n" if node.get("type") == "doc" else ""
    return sep.join(p for p in parts if p) if sep else "".join(parts)


def parse_started(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%f%z")


def check_key(key: str, keys: tuple[str, ...] = ("DEMO",)) -> str:
    m = re.match(r"^([A-Z][A-Z0-9]{1,9})-[1-9][0-9]{0,6}$", key) if isinstance(key, str) else None
    if not m or m.group(1) not in keys:
        raise ValueError(f"дозволено лише тікети {', '.join(keys)}: {key!r}")
    return key


BRIEF_FIELDS = "summary,status,priority,issuetype,parent"


def brief(key: str, f: dict) -> dict:
    """Поля тікета з відповіді Jira → плаский словник (тип і батько — для групування стендапу за епіком)."""
    parent = f.get("parent") or {}
    return {"key": key, "summary": f.get("summary") or "",
            "status": (f.get("status") or {}).get("name") or "",
            "priority": (f.get("priority") or {}).get("name") or "",
            "type": (f.get("issuetype") or {}).get("name") or "",
            "parent": parent.get("key") or "",
            "parent_summary": (parent.get("fields") or {}).get("summary") or ""}


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, allow_write: bool = False, timeout: float = 30,
                 keys: tuple[str, ...] = ("DEMO",), tz=TZ, prop_key: str = PROP_KEY):
        if not keys or any(not _PKEY.match(k) for k in keys):
            raise ValueError("ключі проєктів Jira: латиниця у верхньому регістрі")
        self.allow_write = allow_write
        self.keys, self.tz, self.prop_key = tuple(keys), tz, prop_key
        self._http = httpx.Client(base_url=base_url.rstrip("/"), auth=(email, token), timeout=timeout,
                                  headers={"Accept": "application/json"}, follow_redirects=False)
        self._me: dict | None = None

    def close(self):
        self._http.close()

    def _req(self, method: str, path: str, **kw):
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise JiraError(f"{method} {path}: мережа ({type(e).__name__})") from None
        if r.status_code >= 400:
            msg = ""
            try:
                j = r.json()
                msg = "; ".join(j.get("errorMessages", []) + [f"{k}: {v}" for k, v in (j.get("errors") or {}).items()])
            except ValueError:
                pass
            raise JiraError(f"{method} {path}: HTTP {r.status_code} {msg[:300]}".rstrip())
        try:
            return r.json()
        except ValueError:
            raise JiraError(f"{method} {path}: відповідь не JSON") from None

    def _allowed(self, key: str) -> bool:
        try:
            check_key(key, self.keys)
            return True
        except ValueError:
            return False

    def myself(self) -> dict:
        if self._me is None:
            j = self._req("GET", "/rest/api/3/myself")
            self._me = {"accountId": j["accountId"], "timeZone": j.get("timeZone") or "Europe/Warsaw"}
        return self._me

    def issue_keys(self, since: date) -> list[str]:
        jql = f'project in ({", ".join(self.keys)}) AND worklogAuthor = currentUser() AND worklogDate >= "{since.isoformat()}"'
        keys, token = [], None
        for _ in range(1000):
            params = {"jql": jql, "fields": "summary", "maxResults": 100}
            if token:
                params["nextPageToken"] = token
            j = self._req("GET", "/rest/api/3/search/jql", params=params)
            keys += [i["key"] for i in j.get("issues", [])]
            token = j.get("nextPageToken")
            if j.get("isLast", not token) or not token:
                break
        return [k for k in dict.fromkeys(keys) if self._allowed(k)]

    def search(self, jql: str, fields: str = "summary,status,priority", limit: int = 100) -> list[dict]:
        """Пошук (лише GET) у межах ключів проєкту: JQL має починатися з project in (<ключі>)."""
        if not jql.startswith(f"project in ({', '.join(self.keys)})"):
            raise ValueError("JQL має бути обмежений ключами проєкту")
        out, token = [], None
        while len(out) < limit:
            params = {"jql": jql, "fields": fields, "maxResults": min(100, limit - len(out))}
            if token:
                params["nextPageToken"] = token
            j = self._req("GET", "/rest/api/3/search/jql", params=params)
            for i in j.get("issues", []):
                if self._allowed(i.get("key", "")):
                    out.append(brief(i["key"], i.get("fields") or {}))
            token = j.get("nextPageToken")
            if j.get("isLast", not token) or not token:
                break
        return out[:limit]

    def issues(self, keys: list[str]) -> dict[str, dict]:
        """Коротко про тікети (GET issue?fields=summary,status,priority,issuetype,parent): поля як у search.
        Недоступний тікет — порожні поля, не помилка."""
        out = {}
        for k in keys:
            check_key(k, self.keys)
            try:
                f = self._req("GET", f"/rest/api/3/issue/{k}", params={"fields": BRIEF_FIELDS}).get("fields") or {}
            except JiraError:
                f = {}
            out[k] = brief(k, f)
        return out

    def issue_worklogs(self, key: str, since: date | None) -> list[dict]:
        """Ворклоги поточного користувача на тікеті з початку дня since (пояс проєкту); since=None — уся історія."""
        check_key(key, self.keys)
        me = self.myself()["accountId"]
        # startedAfter у Jira — «після» (виключно): -1 мс, щоб ворклог рівно опівночі теж потрапив
        after = int(datetime.combine(since, time(0), self.tz).timestamp() * 1000) - 1 if since else None
        out, start = [], 0
        for _ in range(1000):
            j = self._req("GET", f"/rest/api/3/issue/{key}/worklog",
                          params={k: v for k, v in {"startedAfter": after, "startAt": start, "maxResults": 1000,
                                                       "expand": "properties"}.items() if v is not None})
            ws = j.get("worklogs", [])
            for w in ws:
                if (w.get("author") or {}).get("accountId") != me:
                    continue
                prop = None
                for p in w.get("properties") or []:
                    if p.get("key") == self.prop_key and isinstance(p.get("value"), dict):
                        prop = p["value"]
                out.append({"id": str(w["id"]), "issue_key": key,
                            "started_utc": to_utc_str(parse_started(w["started"])),
                            "seconds": int(w["timeSpentSeconds"]), "comment": _adf_text(w.get("comment")),
                            "prop": prop})
            start += len(ws)
            if not ws or start >= int(j.get("total", 0)):
                break
        return out

    def my_worklogs(self, since: date, keys: list[str] | None = None) -> list[dict]:
        out = []
        for k in (self.issue_keys(since) if keys is None else [check_key(k, self.keys) for k in keys]):
            out += self.issue_worklogs(k, since)
        out.sort(key=lambda r: (r["started_utc"], r["id"]))
        return out

    def add_worklog(self, key: str, started: datetime, seconds: int, comment: str, prop: dict) -> str:
        check_key(key, self.keys)
        if not self.allow_write:
            raise PermissionError("запис у Jira вимкнено для цього проєкту (writes_enabled: false у projects.yaml)")
        if started.tzinfo is None:
            raise ValueError("started має містити пояс")
        tz = ZoneInfo(self.myself()["timeZone"])
        body = {
            "started": started.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S.000%z"),
            "timeSpentSeconds": int(seconds),
            "comment": {"type": "doc", "version": 1, "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": comment}]}]},
            "properties": [{"key": self.prop_key, "value": prop}],
        }
        j = self._req("POST", f"/rest/api/3/issue/{key}/worklog", params={"adjustEstimate": "leave"}, json=body)
        return str(j.get("id"))

    def update_worklog(self, key: str, worklog_id: str, started: datetime, seconds: int) -> None:
        """Змінити started і тривалість наявного ворклогу (PUT). Коментар і властивості в тілі не
        передаються — Jira лишає їх як були (виміряно на Jira Cloud 24.11.2026)."""
        check_key(key, self.keys)
        if not self.allow_write:
            raise PermissionError("запис у Jira вимкнено для цього проєкту (writes_enabled: false у projects.yaml)")
        if started.tzinfo is None:
            raise ValueError("started має містити пояс")
        if not str(worklog_id).isdigit():
            raise ValueError(f"номер ворклогу: {worklog_id!r}")
        tz = ZoneInfo(self.myself()["timeZone"])
        body = {"started": started.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S.000%z"), "timeSpentSeconds": int(seconds)}
        self._req("PUT", f"/rest/api/3/issue/{key}/worklog/{worklog_id}", params={"adjustEstimate": "leave"}, json=body)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
