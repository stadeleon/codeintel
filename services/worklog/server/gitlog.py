"""Читання git для стендапу дня (DESIGN 29.11.2026, §1 крок 3 і §8): лише читання, `dulwich`, без підпроцесів.

Репозиторій проєкту змонтовано в контейнер лише для читання (`up.sh`: <repo>/.git → /run/worklog-git/<id>:ro).
Коміти: лише з `refs/heads/*` (без нотаток, віддалених гілок і тегів), з **датою автора** в межах доби, без дублів за
SHA. Тікет коміту — `KEY-NN` у темі (зокрема в темі злиття). Будь-який збій — GitUnavailable з причиною без шляхів
хоста: закриття дня від цього не падає, лише не має комітів.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

WALK_MARGIN = timedelta(days=7)   # дата автора не монотонна відносно дати коміту — обхід глибший за межу доби
_TICKET = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9})-(\d{1,7})(?!\d)")
TITLE_MAX = 120


class GitUnavailable(Exception):
    """Репозиторій недоступний або не читається; текст — без шляхів хоста."""


@dataclass(frozen=True)
class Commit:
    sha: str
    at_utc: datetime
    subject: str
    tickets: tuple[str, ...]


def _open(git_dir: str):
    try:
        from dulwich.repo import Repo
        return Repo(git_dir)
    except ImportError:
        raise GitUnavailable("бібліотека dulwich не встановлена") from None
    except Exception as e:  # noqa: BLE001 — NotGitRepository, OSError тощо; шлях не віддаємо
        raise GitUnavailable(f"репозиторій не читається ({type(e).__name__})") from None


def tickets_in(subject: str, keys: tuple[str, ...], norm: Callable[[str], str]) -> tuple[str, ...]:
    out: list[str] = []
    for k, n in _TICKET.findall(subject):
        if k not in keys:
            continue
        try:
            t = norm(f"{k}-{n}")
        except ValueError:
            continue
        if t not in out:
            out.append(t)
    return tuple(out)


def commits_in(git_dir: str, a_utc: datetime, b_utc: datetime, keys: tuple[str, ...],
               norm: Callable[[str], str]) -> list[Commit]:
    """Коміти з датою автора в [a_utc, b_utc), досяжні з refs/heads/*; від найранішого до найпізнішого."""
    repo = _open(git_dir)
    try:
        heads = [bytes(sha) for sha in repo.refs.as_dict(b"refs/heads").values()]
        if not heads:
            return []
        since = int((a_utc - WALK_MARGIN).timestamp())
        out: dict[str, Commit] = {}
        for entry in repo.get_walker(include=heads, since=since):
            c = entry.commit
            at = datetime.fromtimestamp(c.author_time, timezone.utc)
            if not a_utc <= at < b_utc:
                continue
            sha = c.id.decode()
            subject = c.message.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
            out[sha] = Commit(sha, at, subject, tickets_in(subject, keys, norm))
        return sorted(out.values(), key=lambda x: (x.at_utc, x.sha))
    except GitUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        raise GitUnavailable(f"помилка читання комітів ({type(e).__name__})") from None
    finally:
        repo.close()


def clean_title(cell: str) -> str:
    """Клітинка беклогу → коротка назва: без номера «N.», markdown і хвоста після першої «(» (до 120 символів)."""
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    t = t.replace("`", "").replace("**", "").replace("*", "")
    t = re.sub(r"^\s*\d+\.\s+", "", t)
    t = t.split("(", 1)[0]
    t = re.sub(r"\s+", " ", t).strip(" \t—-:;,")
    return t[:TITLE_MAX].rstrip()


def parse_backlog(text: str, keys: tuple[str, ...], norm: Callable[[str], str]) -> dict[str, str]:
    titles: dict[str, str] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or not line.lstrip().startswith("|"):
            continue
        m = _TICKET.fullmatch(cells[0])
        if not m or m.group(1) not in keys:
            continue
        try:
            key = norm(cells[0])
        except ValueError:
            continue
        title = clean_title(cells[1])
        if title:
            titles[key] = title
    return titles


def backlog_titles(git_dir: str, branch: str, path: str, keys: tuple[str, ...],
                   norm: Callable[[str], str]) -> dict[str, str]:
    """Назви задач із беклогу `path` на вершині гілки `branch` (блоб із git, а не з робочої копії)."""
    repo = _open(git_dir)
    try:
        ref = b"refs/heads/" + branch.encode()
        try:
            head = repo.refs[ref]
        except KeyError:
            raise GitUnavailable(f"гілки {branch} немає в репозиторії") from None
        tree = repo.get_object(repo.get_object(head).tree)
        try:
            _, sha = tree.lookup_path(repo.get_object, path.encode())
        except KeyError:
            raise GitUnavailable(f"файлу {path} немає на гілці {branch}") from None
        return parse_backlog(repo.get_object(sha).data.decode("utf-8", "replace"), keys, norm)
    except GitUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        raise GitUnavailable(f"помилка читання беклогу ({type(e).__name__})") from None
    finally:
        repo.close()
