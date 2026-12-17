"""Опис проєктів (projects.yaml): кожен — незалежний простір із власним часом логування і Jira.

Секретів тут немає: jira.secrets — ім'я файлу (KEY=VALUE: JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN),
який шукається в каталогах секретів (монтуються лише для читання).

Блок jira необов'язковий. Проєкт без Jira (локальний облік, напр. особистий проєкт із беклогом у git)
задає ключі задач полем keys верхнього рівня і, за бажання, ticket_digits — ширину номера з нулями
попереду (SMP-01). Такий проєкт ніколи не звертається до мережі: без файлу секретів, writes_enabled
лише false; синхронізація, перегляд і запис відповідають «Jira не налаштовано».
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from scheduler import Window

DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_KEY = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


LANGUAGES = ("en", "uk")
PRECISIONS = ("second", "microsecond")
_REL = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]{0,255}$")


@dataclass(frozen=True)
class DayClose:
    """Закриття днів за календарним часом (DESIGN 29.11.2026): звіт поверх журналу, у Jira не пише."""
    enabled: bool
    since: date                 # перший день, що закривається
    close_at: time              # день D закривається о цій годині D+1 (пояс проєкту)
    standup: bool               # стендап «підсумок дня» на кожен непорожній закритий день
    git: bool = False           # читати коміти й назви задач із репозиторію проєкту (лише читання)
    titles: str | None = None   # шлях беклогу в репозиторії (на гілці реєстру) — назви задач для стендапу

    def public(self) -> dict:
        out = {"enabled": self.enabled, "from": self.since.isoformat(),
               "close_at": self.close_at.strftime("%H:%M"), "standup": self.standup}
        if self.git:
            out["git"] = {"titles": self.titles} if self.titles else {}
        return out


@dataclass(frozen=True)
class Project:
    id: str
    title: str
    tz: ZoneInfo
    window: Window
    norm_min: int
    workdays: frozenset[int]
    keys: tuple[str, ...]
    secrets: str | None          # None — проєкт без Jira
    since: date
    seed: str | None
    writes_enabled: bool
    ticket_digits: int = 0       # 0 — номер як у Jira (без нулів попереду); >0 — дописати нулі до ширини
    # Нові поля — останні (позиційні конструктори не ламаються); типові значення = поведінка без цих блоків.
    language: str = "en"             # мова описів робіт і стендапу дня
    time_precision: str = "second"   # точність часу work_start/work_stop: second | microsecond
    day_close: DayClose | None = None
    jira_property: str = "codeintel-worklog"   # jira.property_key: властивість ворклогів, які записав сервіс
    repo_env: str | None = None      # jira.repo_env: файл секретів у репозиторії проєкту (реєстр оверлею), не в secrets/

    @property
    def has_jira(self) -> bool:
        return self.secrets is not None

    @property
    def closes_days(self) -> bool:
        return self.day_close is not None and self.day_close.enabled

    def public(self) -> dict:
        """Налаштування без секретів (для сторінки й project_show). Нові ключі — лише коли значення не
        типове: для проєкту без них відповідь байт-у-байт та сама."""
        w = self.window
        out = {"id": self.id, "title": self.title, "timezone": self.tz.key,
               "workday": {"start": w.start.strftime("%H:%M"), "end": w.end.strftime("%H:%M"),
                           "lunch_start": w.lunch_start.strftime("%H:%M"),
                           "lunch_end": w.lunch_end.strftime("%H:%M")},
               "norm_hours": self.norm_min / 60,
               "workdays": [k for k, v in DAYS.items() if v in self.workdays],
               "jira": self.has_jira, "keys": list(self.keys),
               "jira_keys": list(self.keys) if self.has_jira else [], "since": self.since.isoformat(),
               "writes_enabled": self.writes_enabled}
        if self.language != "en":
            out["language"] = self.language
        if self.time_precision != "second":
            out["time_precision"] = self.time_precision
        if self.day_close is not None:
            out["day_close"] = self.day_close.public()
        return out


def _t(v, field: str) -> time:
    try:
        return datetime.strptime(str(v), "%H:%M").time()
    except ValueError:
        raise ValueError(f"{field}: очікується HH:MM, маємо {v!r}") from None


def _day_close(p: str, c, language: str) -> DayClose:
    f = f"{p}.day_close"
    if not isinstance(c, dict):
        raise ValueError(f"{f}: словник enabled/from/close_at/standup/git")
    unknown = sorted(set(c) - {"enabled", "from", "close_at", "standup", "git"})
    if unknown:
        raise ValueError(f"{f}.{unknown[0]}: невідоме поле")
    enabled = c.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"{f}.enabled: true або false")
    try:
        raw = c.get("from")
        since = raw if type(raw) is date else date.fromisoformat(raw if isinstance(raw, str) else "")
    except ValueError:
        raise ValueError(f"{f}.from: дата YYYY-MM-DD") from None
    ca = c.get("close_at", "06:00")
    if not isinstance(ca, str):
        raise ValueError(f"{f}.close_at: рядок HH:MM, маємо {ca!r}")
    close_at = _t(ca, f"{f}.close_at")
    if close_at.hour == 2:
        raise ValueError(f"{f}.close_at: 02:00–02:59 — година переходу на літній/зимовий час, оберіть іншу")
    standup = c.get("standup", False)
    if not isinstance(standup, bool):
        raise ValueError(f"{f}.standup: true або false")
    if standup and language != "uk":
        raise ValueError(f"{f}.standup: стендап дня є лише для language: uk (маємо {language})")
    git, titles = False, None
    if "git" in c:
        g = c["git"] if c["git"] is not None else {}
        if not isinstance(g, dict) or set(g) - {"titles"}:
            raise ValueError(f"{f}.git: словник з необов'язковим titles")
        git, titles = True, g.get("titles")
        if titles is not None and (not isinstance(titles, str) or titles.startswith("/")
                                   or ".." in titles.split("/") or not _REL.match(titles)):
            raise ValueError(f"{f}.git.titles: відносний шлях у репозиторії без '..' (напр. docs/BACKLOG.md)")
    return DayClose(enabled, since, close_at, standup, git, titles)


def _project(pid: str, c: dict) -> Project:
    if not _ID.match(pid):
        raise ValueError(f"id проєкту {pid!r}: малі латинські літери, цифри, дефіс")
    if not isinstance(c, dict):
        raise ValueError(f"{pid}: очікується словник")
    p = f"projects.{pid}"
    try:
        tz = ZoneInfo(str(c.get("timezone", "")))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"{p}.timezone: невідомий пояс {c.get('timezone')!r}") from None
    wd = c.get("workday") or {}
    window = Window(_t(wd.get("start"), f"{p}.workday.start"), _t(wd.get("end"), f"{p}.workday.end"),
                    _t(wd.get("lunch_start"), f"{p}.workday.lunch_start"),
                    _t(wd.get("lunch_end"), f"{p}.workday.lunch_end"))
    try:
        window.validate()
    except ValueError as e:
        raise ValueError(f"{p}.workday: {e}") from None
    norm = c.get("norm_hours", 8)
    if isinstance(norm, bool) or not isinstance(norm, (int, float)) or norm <= 0 or round(norm * 60) % 15:
        raise ValueError(f"{p}.norm_hours: додатне, кратне 15 хв")
    days = c.get("workdays") or []
    if not days or any(d not in DAYS for d in days):
        raise ValueError(f"{p}.workdays: перелік із {', '.join(DAYS)}")
    j = c.get("jira")
    if j is not None:
        # проєкт із Jira: ключі й файл секретів — у блоці jira; keys верхнього рівня — двозначність
        if not isinstance(j, dict):
            raise ValueError(f"{p}.jira: словник keys + secrets або без блоку jira (локальний проєкт)")
        if "keys" in c:
            raise ValueError(f"{p}.keys: у проєкту з Jira ключі — у jira.keys, не на верхньому рівні")
        if "ticket_digits" in c:
            raise ValueError(f"{p}.ticket_digits: лише для проєкту без Jira — у Jira номер без нулів попереду")
        keys, kfield = tuple(j.get("keys") or []), f"{p}.jira.keys"
        sec = j.get("secrets", "")
        if not isinstance(sec, str) or not _FILE.match(sec):
            raise ValueError(f"{p}.jira.secrets: ім'я файлу в каталозі секретів")
        prop = j.get("property_key", "codeintel-worklog")
        if not isinstance(prop, str) or not _PROP.match(prop):
            raise ValueError(f"{p}.jira.property_key: ключ властивості ворклогу (латиниця, цифри, . _ -)")
        renv = j.get("repo_env")
        if renv is not None and (not isinstance(renv, str) or renv.startswith("/") or ".." in renv.split("/")
                                 or not _REL.match(renv)):
            raise ValueError(f"{p}.jira.repo_env: відносний шлях файлу в репозиторії проєкту (напр. .env.jira)")
    else:
        keys, kfield, sec, prop, renv = tuple(c.get("keys") or []), f"{p}.keys", None, "codeintel-worklog", None
    if not keys or any(not isinstance(k, str) or not _KEY.match(k) for k in keys):
        raise ValueError(f"{kfield}: ключі задач, напр. [DEMO]"
                         + ("" if j is not None else " (проєкт без Jira — keys на верхньому рівні)"))
    digits = c.get("ticket_digits", 0)
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 7:
        raise ValueError(f"{p}.ticket_digits: ціле 0–7 (ширина номера задачі з нулями попереду)")
    try:
        since = date.fromisoformat(str(c.get("since", "")))
    except ValueError:
        raise ValueError(f"{p}.since: дата YYYY-MM-DD") from None
    wr = c.get("writes_enabled", False)
    if not isinstance(wr, bool):
        raise ValueError(f"{p}.writes_enabled: true або false")
    if wr and sec is None:
        raise ValueError(f"{p}.writes_enabled: без блоку jira запис у Jira неможливий — лише false")
    language = c.get("language", "en")
    if language not in LANGUAGES:
        raise ValueError(f"{p}.language: одне з {', '.join(LANGUAGES)}")
    precision = c.get("time_precision", "second")
    if precision not in PRECISIONS:
        raise ValueError(f"{p}.time_precision: одне з {', '.join(PRECISIONS)}")
    dc = _day_close(p, c["day_close"], language) if "day_close" in c else None
    return Project(pid, str(c.get("title") or pid), tz, window, int(round(norm * 60)),
                   frozenset(DAYS[d] for d in days), keys, sec, since, c.get("seed") or None, wr, digits,
                   language, precision, dc, prop, renv)


def load(path: str) -> tuple[dict[str, Project], str]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return parse(data)


def parse(data) -> tuple[dict[str, Project], str]:
    if not isinstance(data, dict) or not isinstance(data.get("projects"), dict) or not data["projects"]:
        raise ValueError("projects.yaml: потрібен словник projects з принаймні одним проєктом")
    projects = {pid: _project(pid, c) for pid, c in data["projects"].items()}
    owner: dict[str, str] = {}
    for p in projects.values():  # ключ — лише одного проєкту (з Jira чи без): інакше інваріант і копії Jira змішуються
        for k in p.keys:
            if k in owner:
                field = "jira.keys" if p.has_jira else "keys"
                raise ValueError(f"projects.{p.id}.{field}: ключ {k} уже належить проєкту {owner[k]}")
            owner[k] = p.id
    default = data.get("default") or next(iter(projects))
    if default not in projects:
        raise ValueError(f"default: проєкту {default!r} немає")
    return projects, default


def _main(argv: list[str]) -> int:
    """CLI для up.sh: `projects.py <projects.yaml> git-projects` — id проєктів, яким треба змонтувати .git;
    `projects.py <projects.yaml> repo-env` — рядки «id<TAB>repo_env<TAB>secrets» проєктів, чий файл секретів лежить
    у їхньому репозиторії (up.sh монтує його як <каталог секретів репозиторіїв>/<secrets>)."""
    if len(argv) != 3 or argv[2] not in ("git-projects", "repo-env"):
        print("usage: projects.py <projects.yaml> git-projects|repo-env", file=sys.stderr)
        return 2
    try:
        projects, _ = load(argv[1])
    except ValueError as e:
        print(f"worklog-projects: ПОМИЛКА: {e}", file=sys.stderr)
        return 1
    for p in projects.values():
        if argv[2] == "repo-env":
            if p.repo_env and p.secrets:
                print(f"{p.id}\t{p.repo_env}\t{p.secrets}")
        elif p.day_close and p.day_close.enabled and p.day_close.git:
            print(p.id)
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
