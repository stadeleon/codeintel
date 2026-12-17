"""Імпорт наявного звіту-стендапу (текст без змін) у проєкт worklog. Запуск у контейнері сервісу:

  docker exec -i codeintel-worklog python /opt/worklog/import_standups.py <project> <ім'я-файлу> < файл

Дата й назва — з імені файлу (standup-YYYY-MM-DD[-morning].txt, morning-standup-YYYY-MM-DD.md).
Повторний імпорт того самого файлу дубля не створює.
"""
from __future__ import annotations

import os
import sys

import standup
from projects import load as load_projects
from store import Db


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    pid, name = argv[1], os.path.basename(argv[2])
    parsed = standup.import_name(name)
    if not parsed:
        print(f"не схоже на звіт-стендап: {name}", file=sys.stderr)
        return 2
    projects, _ = load_projects(os.environ.get("WORKLOG_PROJECTS", "/projects.yaml"))
    if pid not in projects:
        print(f"проєкту {pid} немає", file=sys.stderr)
        return 2
    p = projects[pid]
    text = sys.stdin.buffer.read().decode("utf-8")
    db = Db(os.environ.get("WORKLOG_DB", "/data/worklog.db"))
    try:
        s, new = db.project(pid, p.tz, p.keys, p.since, p.ticket_digits, p.time_precision).standup_import(parsed[0], parsed[1], text, name)
    finally:
        db.close()
    print(f"{name}: {'імпортовано' if new else 'вже є'} як #{s['id']} на {s['standup_date']} ({len(text.encode())} байт)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
