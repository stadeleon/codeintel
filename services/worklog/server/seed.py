"""Початкове наповнення (DESIGN, «Відповіді на питання будівника», п.1). Один рядок seed — одна робота.

buffer.tsv:              тікети(через кому)  початок  кінець  години  опис     (час — пояс проєкту)
                         тікетів може не бути (робота поза задачами); порожні «години» — тривалість
                         інтервалу (напр. час, відновлений з дат комітів), інакше — години як задано.
jira-<дата>-logged.tsv:  тікет  HH:MM  секунди  опис  — роботи, уже залоговані на <дату>;
                         зіставляються з ворклогом Jira за підказкою (тікет + started).
"""
from __future__ import annotations

import os
import re

from store import Store


def _rows(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            yield line.split("\t")


def load_if_empty(store: Store, seed_dir: str) -> dict:
    if store.meta_get("seeded") or not os.path.isdir(seed_dir):
        return {"buffer": 0, "logged": 0}
    n = {"buffer": 0, "logged": 0}
    with store.tx():  # атомарно: або весь seed, або нічого (і «seeded» не ставиться)
        _load(store, seed_dir, n)
    return n


def _load(store: Store, seed_dir: str, n: dict) -> None:
    buf = os.path.join(seed_dir, "buffer.tsv")
    if os.path.exists(buf):
        for c in _rows(buf):
            tickets = [t for t in c[0].split(",") if t.strip()]
            hours = c[3].strip()
            store.work_add(tickets, [(c[1], c[2])], c[4].strip(), minutes=round(float(hours) * 60) if hours else None,
                           estimate=True, source="seed")
            n["buffer"] += 1
    for name in sorted(os.listdir(seed_dir)):
        m = re.match(r"^jira-(\d{4}-\d{2}-\d{2})-logged\.tsv$", name)
        if not m:
            continue
        for c in _rows(os.path.join(seed_dir, name)):
            key = store.norm(c[0])
            store.create_work([key], c[3].strip(), "seed", minutes=round(int(c[2]) / 60),
                              hint_key=key, hint_started=f"{m.group(1)}T{c[1].strip()}")
            n["logged"] += 1
    store.meta_set("seeded", "1")
