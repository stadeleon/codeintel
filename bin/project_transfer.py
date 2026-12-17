"""Per-project export/import of the private overlay (helper of bin/project-export.sh and bin/project-import.sh).

Runs in a container (the graph image: Python 3.12 + PyYAML) or, in tests, under a plain ``python``. It touches only the
directories it is given; it never talks to the network: the shell scripts fetch and send the rules data with curl.

    project_transfer.py export  --core C --priv P --project K --stage S [--rules-raw R] [--meta M]
    project_transfer.py pack    --stage S --out F
    project_transfer.py unpack  --tgz F --dest S
    project_transfer.py plan    --core C --priv P --stage S --repo-path R [--catalogue-path X] [--home H] [--force] [--apply]
    project_transfer.py rules-plan --stage S --catalogue J --target J --out D [--discovery J] [--settings]
    project_transfer.py jget    FILE KEY[.KEY…]           (prints a scalar of a JSON file; exit 1 when absent)
    project_transfer.py info    --priv P --project K      (prints: branch<TAB>repo_path)
    project_transfer.py catalogue-path --priv P          (prints catalogue.path of rules/rules.yaml; exit 1 when absent)
    project_transfer.py dump-objects --batch F --out D   (blobs and commits of a `git cat-file --batch` stream, for the scan)

Exit codes: 0 done, 1 refused (the reason is printed), 2 usage or a broken input.

Layout of the archive (everything under one top directory ``codeintel-export/``):
    manifest.json                 what is inside, versions, placeholders, what is excluded and why
    registry/<project>.yaml       the registry entry, a standalone YAML document ``<project>: {...}`` (comments kept)
    project/<overlay path>        files that belong to this project only (layer, mapping, runner, runtime readers)
    shared/<overlay path>         installation-wide files this project relies on (guards, Semgrep, codeintel.mk, rules.yaml…)
    shared/docs/libraries.txt     only the catalogue lines of the libraries the project names
    rules/settings.json, rules/overrides.json, rules/stack-decisions.json, [rules/results.json]
    [catalogue/catalogue.bundle]  (--with-catalogue) `git bundle` of the rules catalogue, one branch at the manifest commit

Host paths of the exporting machine are replaced by placeholders ``__CODEINTEL_<NAME>__`` (valid in YAML, inert in shell):
REPO_PATH, CORE_DIR, PRIVATE_DIR, CATALOGUE_PATH, HOME. The importer substitutes its own values.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import io
import json
import os
import posixpath
import re
import stat
import sys
import tarfile
from pathlib import Path

import yaml

FORMAT = "codeintel-project-export/1"
TOP = "codeintel-export"
PH = "__CODEINTEL_{}__"
PH_RX = re.compile(r"__CODEINTEL_([A-Z_]+?)__")
PLACEHOLDERS = ("REPO_PATH", "CORE_DIR", "PRIVATE_DIR", "CATALOGUE_PATH", "HOME")
# Installation-wide overlay paths the core reads (codeintel.mk, the rules service, install.sh links). A project relies on
# them, but they are not its own: the importer keeps its version when it differs unless --force.
SHARED = ("AGENTS.local.md", "codeintel.mk", "guards", "semgrep", "semgrep.ignore", "semgrep-tests", "rules/rules.yaml")
SKIP_NAMES = (".DS_Store",)
SKIP_SUFFIXES = (".log", ".pyc")
EXCLUDED = [
    {"what": "worklog/ (projects.yaml, seed) and the worklog service data",
     "why": "the owner's personal time log and Jira settings; a colleague starts their own"},
    {"what": "graph, Serena and docs volumes",
     "why": "derived from the repository: services/graph/reindex.sh, services/serena/up.sh, services/docs/index.sh rebuild them"},
    {"what": "rules run history and raw reports",
     "why": "derived: the project's runner re-measures them on the importer's checkout (rules/runners/<project>.sh)"},
    {"what": "the rules catalogue repository (catalogue.path)",
     "why": "a separate repository; settings name its commit (rules/settings.json catalogue.sha) and the importer imports it"},
    {"what": "other projects of the registry, notes/, tests/, publish-denylist.txt",
     "why": "not this project's configuration (tests and notes of the owner's overlay, words of the public-export denylist)"},
    {"what": "secrets.env, services/*/secrets/, any .env value",
     "why": "never exported; the archive is scanned for token shapes and secret values before it is written"},
]


class Refused(Exception):
    pass


def die(msg: str, code: int = 2) -> None:
    print(f"project_transfer: {msg}", file=sys.stderr)
    sys.exit(code)


# ---- registry text ---------------------------------------------------------------------------------------------
def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _projects_span(lines: list[str]) -> tuple[int, int, int]:
    """(index of the line after ``projects:``, end index of that block, indent of its keys)."""
    start = next((i for i, l in enumerate(lines) if re.match(r"^projects:\s*(#.*)?$", l)), None)
    if start is None:
        raise Refused("the registry has no top-level `projects:` block")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        l = lines[i]
        if l.strip() and not l.lstrip().startswith("#") and _indent(l) == 0:
            end = i
            break
    ind = next((_indent(l) for l in lines[start + 1:end] if l.strip() and not l.lstrip().startswith("#")), 2)
    return start + 1, end, ind


def _key_rx(key: str, ind: int) -> re.Pattern:
    return re.compile(r"^" + " " * ind + r"(" + re.escape(key) + r"|'" + re.escape(key) + r"'|\"" + re.escape(key) + r"\")"
                      r":\s*(#.*)?$")


def entry_span(lines: list[str], key: str) -> tuple[int, int, int] | None:
    """(first, end, indent) of project ``key``'s block in the registry text, or None."""
    s, e, ind = _projects_span(lines)
    rx = _key_rx(key, ind)
    first = next((i for i in range(s, e) if rx.match(lines[i])), None)
    if first is None:
        return None
    end = e
    for i in range(first + 1, e):
        l = lines[i]
        if l.strip() and _indent(l) <= ind:
            end = i
            break
    while end > first + 1 and not lines[end - 1].strip():
        end -= 1
    return first, end, ind


def fragment_of(registry_text: str, key: str, entry: dict) -> tuple[str, bool]:
    """The entry as a standalone document ``key: {...}`` at column 0. Comments are kept when the text block parses back
    to exactly the loaded entry; otherwise the entry is dumped (second value False: comments lost)."""
    lines = registry_text.splitlines()
    span = entry_span(lines, key)
    if span is not None:
        first, end, ind = span
        block = [l[ind:] if l[:ind].strip() == "" else l for l in lines[first:end]]
        text = "\n".join(block) + "\n"
        try:
            if (yaml.safe_load(text) or {}).get(key) == entry:
                return text, True
        except yaml.YAMLError:
            pass
    return yaml.safe_dump({key: entry}, allow_unicode=True, sort_keys=False), False


def merge_registry(registry_text: str, key: str, fragment: str, replace: bool) -> str:
    lines = registry_text.splitlines()
    s, e, ind = _projects_span(lines)
    frag = [(" " * ind + l) if l.strip() else l for l in fragment.rstrip("\n").splitlines()]
    span = entry_span(lines, key)
    if span is not None:
        if not replace:
            raise Refused(f"project {key!r} is already in the registry; --force replaces it")
        first, end, _ = span
        out = lines[:first] + frag + lines[end:]
    else:
        at = e
        while at > s and not lines[at - 1].strip():
            at -= 1
        out = lines[:at] + frag + lines[at:]
    return "\n".join(out) + "\n"


def load_projects_module(core: Path):
    sys.path.insert(0, str(core / "services/graph/server"))
    import projects  # noqa: E402  the registry validator of the graph service: one definition of a valid registry
    return projects


# ---- files ----------------------------------------------------------------------------------------------------
def _skip(rel: str) -> bool:
    name = posixpath.basename(rel)
    return name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES) or "/__pycache__/" in f"/{rel}/"


def walk(priv: Path, rel: str) -> list[str]:
    p = priv / rel
    if p.is_file():
        return [] if _skip(rel) else [rel]
    if not p.is_dir():
        return []
    out = []
    for root, dirs, files in os.walk(p):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.startswith(".git"))
        for f in sorted(files):
            r = Path(root, f).relative_to(priv).as_posix()
            if not _skip(r) and not os.path.islink(Path(root, f)):
                out.append(r)
    return out


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def rewrite_paths(text: str, values: dict[str, str]) -> str:
    for name, value in sorted(((n, v) for n, v in values.items() if v and v != "/"), key=lambda x: -len(x[1])):
        text = text.replace(value.rstrip("/"), PH.format(name))
    return text


def substitute(text: str, values: dict[str, str]) -> tuple[str, set[str]]:
    missing: set[str] = set()

    def sub(m: re.Match) -> str:
        name = m.group(1)
        if name in values and values[name]:
            return values[name].rstrip("/")
        missing.add(name)
        return m.group(0)
    return PH_RX.sub(sub, text), missing


def libraries_lines(text: str, wanted: list[str]) -> tuple[list[str], list[str]]:
    """Catalogue lines (`<name> <version|-> <url> …`) of the libraries named `name@version`; and the names not found."""
    want = {w: False for w in wanted}
    out = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#") or len(parts) < 3:
            continue
        key = f"{parts[0]}@{parts[1]}"
        if key in want or (parts[1] == "-" and parts[0] in want):
            out.append(line)
            want[key if key in want else parts[0]] = True
    return out, [w for w, found in want.items() if not found]


# ---- export ---------------------------------------------------------------------------------------------------
def cmd_export(a) -> None:
    core, priv, key, stage = Path(a.core), Path(a.priv), a.project, Path(a.stage)
    reg_path = priv / "codeintel-projects.yaml"
    reg_text = reg_path.read_text(encoding="utf-8")
    reg = yaml.safe_load(reg_text) or {}
    entry = (reg.get("projects") or {}).get(key)
    if not isinstance(entry, dict):
        raise Refused(f"no project {key!r} in {reg_path} (projects: {', '.join(sorted(reg.get('projects') or {}))})")
    meta = json.loads(Path(a.meta).read_text(encoding="utf-8")) if a.meta else {}
    rules_yaml = priv / "rules/rules.yaml"
    rules_cfg = yaml.safe_load(rules_yaml.read_text(encoding="utf-8")) if rules_yaml.is_file() else {}
    cat_path = ((rules_cfg or {}).get("catalogue") or {}).get("path")
    values = {"REPO_PATH": entry.get("repo_path", ""), "CORE_DIR": str(core), "PRIVATE_DIR": str(priv),
              "CATALOGUE_PATH": cat_path or "", "HOME": a.home or os.environ.get("HOME", "")}

    files: dict[str, tuple[str, str]] = {}   # archive path -> (overlay path, kind)
    for rel in walk(priv, f"projects/{key}"):
        files[f"project/{rel}"] = (rel, "project")
    for rel in (f"rules/mappings/{key}.yaml", f"rules/runners/{key}.sh"):
        if (priv / rel).is_file():
            files[f"project/{rel}"] = (rel, "project")
    rr = (entry.get("graph") or {}).get("runtime_readers")
    if rr:
        if not (priv / rr).is_file():
            raise Refused(f"projects.{key}.graph.runtime_readers names {rr}, which is not in the overlay")
        files[f"project/{rr}"] = (rr, "project")
    shared = list(SHARED)
    for v in _strings(rules_cfg):   # rules.yaml may point at files of the overlay's rules/ (mounted as /private-rules)
        if v.startswith("/private-rules/"):
            shared.append("rules/" + v[len("/private-rules/"):])
    for rel0 in shared:
        for rel in walk(priv, rel0):
            if f"project/{rel}" not in files:
                files[f"shared/{rel}"] = (rel, "shared")

    stage.mkdir(parents=True, exist_ok=True)
    root = stage / TOP
    if root.exists() and any(root.iterdir()):
        raise Refused(f"{root} is not empty")
    manifest_files = []
    collisions = []

    def put(arc: str, data: bytes, mode: int, kind: str, source: str | None) -> None:
        if is_text(data):
            text = data.decode("utf-8")
            if PH_RX.search(text):
                collisions.append(source or arc)
            data = rewrite_paths(text, values).encode("utf-8")
        target = root / arc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        os.chmod(target, 0o755 if mode & stat.S_IXUSR else 0o644)
        manifest_files.append({"path": arc, "kind": kind, "source": source, "sha256": sha256(data), "bytes": len(data),
                               "mode": "755" if mode & stat.S_IXUSR else "644"})

    fragment, kept = fragment_of(reg_text, key, entry)
    put(f"registry/{key}.yaml", fragment.encode("utf-8"), 0o644, "registry", "codeintel-projects.yaml")
    for arc, (rel, kind) in sorted(files.items()):
        p = priv / rel
        put(arc, p.read_bytes(), p.stat().st_mode, kind, rel)
    libs = list((entry.get("docs") or {}).get("libraries") or [])
    lib_missing: list[str] = []
    if libs:
        cat = priv / "docs/libraries.txt"
        lines, lib_missing = libraries_lines(cat.read_text(encoding="utf-8") if cat.is_file() else "", libs)
        if lib_missing:
            raise Refused(f"docs.libraries of {key} not in docs/libraries.txt: {', '.join(lib_missing)}")
        body = (f"# Libraries of project {key} (lines of the exporter's docs/libraries.txt; format: name version url options)\n"
                + "\n".join(lines) + "\n")
        put("shared/docs/libraries.txt", body.encode("utf-8"), 0o644, "libraries", "docs/libraries.txt")
    if collisions:
        raise Refused("these files already contain __CODEINTEL_*__ placeholders, so the import could not tell them from "
                      "rewritten paths: " + ", ".join(sorted(set(collisions))))

    rules_info = {"included": False}
    if a.rules_raw:
        rules_info = export_rules(Path(a.rules_raw), root, manifest_files)
    catalogue_info = None
    if a.catalogue_bundle:
        data = Path(a.catalogue_bundle).read_bytes()
        (root / "catalogue").mkdir(parents=True, exist_ok=True)
        (root / "catalogue/catalogue.bundle").write_bytes(data)
        manifest_files.append({"path": "catalogue/catalogue.bundle", "kind": "catalogue", "source": "git bundle",
                               "sha256": sha256(data), "bytes": len(data), "mode": "644"})
        catalogue_info = {"sha": a.catalogue_sha, "branch": a.catalogue_branch, "bundle": "catalogue/catalogue.bundle"}
    leftovers = sorted({m["path"] for m in manifest_files if m["kind"] != "catalogue" and
                        re.search(r"/(Users|home)/[^/\s]+/", (root / m["path"]).read_text(encoding="utf-8", errors="ignore"))})
    manifest = {
        "format": FORMAT, "project": key, "title": entry.get("title"),
        "created_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "core": meta.get("core"), "overlay": meta.get("overlay"),
        "registry": {"branch": entry.get("branch"), "comments_kept": kept,
                     "services": [s.get("name") for s in (entry.get("graph") or {}).get("services") or []],
                     "docs_libraries": libs},
        "rules": rules_info,
        "catalogue": catalogue_info,
        "placeholders": {n: f"{PH.format(n)}" for n in PLACEHOLDERS if values.get(n)},
        "other_home_paths": leftovers,
        "files": sorted(manifest_files, key=lambda m: m["path"]),
        "excluded": EXCLUDED,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"staged {len(manifest_files)} files of project {key}"
          f" (project {sum(m['kind'] == 'project' for m in manifest_files)},"
          f" shared {sum(m['kind'] in ('shared', 'libraries') for m in manifest_files)},"
          f" rules {sum(m['kind'] == 'rules' for m in manifest_files)},"
          f" catalogue bundle {sum(m['kind'] == 'catalogue' for m in manifest_files)})")
    if leftovers:
        print("note: other home-directory paths remain in: " + ", ".join(leftovers))


def _strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)
    elif isinstance(o, str):
        yield o


def _read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def export_rules(raw: Path, root: Path, manifest_files: list) -> dict:
    """Settings, exceptions and stack decisions from the GET answers of the rules service (raw/*.json)."""
    settings = _read_json(raw / "settings.json")
    if not isinstance(settings, dict):
        raise Refused("rules: no settings answer (raw/settings.json)")
    cat = settings.get("catalogue") or {}
    out_settings = {k: settings.get(k) for k in ("profile", "approaches", "facets", "dims", "level")}
    out_settings.update({"set_by": settings.get("set_by"), "confirmed": settings.get("confirmed"),
                         "catalogue": {"sha": cat.get("sha"), "version_at_export": settings.get("catalogue_version")}})
    overrides = [{k: o.get(k) for k in ("rule_id", "action", "severity", "paths", "reason")}
                 for o in settings.get("overrides") or []]
    disc = _read_json(raw / "discovery.json") or {}
    decisions = {k: {"status": v.get("status"), "reason": v.get("reason")}
                 for k, v in sorted((disc.get("stack_decisions") or {}).items())}
    docs = {"rules/settings.json": out_settings, "rules/overrides.json": overrides,
            "rules/stack-decisions.json": decisions}
    results = _read_json(raw / "findings.json")
    if results is not None:
        docs["rules/results.json"] = results
    for arc, doc in docs.items():
        data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        (root / arc).parent.mkdir(parents=True, exist_ok=True)
        (root / arc).write_bytes(data)
        manifest_files.append({"path": arc, "kind": "rules", "source": "rules service (GET)", "sha256": sha256(data),
                               "bytes": len(data), "mode": "644"})
    return {"included": True, "set_by": out_settings["set_by"], "catalogue_sha": cat.get("sha"),
            "overrides": len(overrides), "stack_decisions": len(decisions), "results": results is not None,
            "discovery_commit": disc.get("commit")}


# ---- pack / unpack ----------------------------------------------------------------------------------------------
def cmd_pack(a) -> None:
    root = Path(a.stage) / TOP
    if not (root / "manifest.json").is_file():
        raise Refused(f"no manifest in {root}")
    out = Path(a.out)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        paths = sorted(p for p in root.rglob("*"))
        for p in paths:
            info = tar.gettarinfo(str(p), arcname=f"{TOP}/{p.relative_to(root).as_posix()}")
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            if p.is_file():
                with open(p, "rb") as f:
                    tar.addfile(info, f)
            else:
                tar.addfile(info)
    tmp = out.with_name(out.name + ".part")
    tmp.write_bytes(buf.getvalue())
    os.chmod(tmp, 0o600)
    os.replace(tmp, out)
    print(f"{out}\t{len(buf.getvalue())}\t{sha256(buf.getvalue())}")


def cmd_unpack(a) -> None:
    dest = Path(a.dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(a.tgz, mode="r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            parts = m.name.split("/")
            if (m.name.startswith("/") or ".." in parts or parts[0] != TOP or not (m.isfile() or m.isdir())
                    or m.size > 50 * 1024 * 1024):
                raise Refused(f"unsafe or foreign archive member: {m.name!r}")
        for m in members:
            target = dest / m.name
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            data = tar.extractfile(m).read()
            target.write_bytes(data)
            os.chmod(target, 0o755 if m.mode & stat.S_IXUSR else 0o644)
    manifest = _read_json(dest / TOP / "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise Refused(f"not a {FORMAT} archive (manifest.json missing or of another format)")
    for f in manifest["files"]:
        p = dest / TOP / f["path"]
        if not p.is_file() or sha256(p.read_bytes()) != f["sha256"]:
            raise Refused(f"archive member {f['path']} does not match its manifest checksum")
    print(manifest["project"])


# ---- plan / apply ---------------------------------------------------------------------------------------------
def _diff(old: str, new: str, path: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}"))


def cmd_plan(a) -> None:
    core, priv, root = Path(a.core), Path(a.priv), Path(a.stage) / TOP
    manifest = _read_json(root / "manifest.json")
    key = manifest["project"]
    reg_path = priv / "codeintel-projects.yaml"
    reg_text = reg_path.read_text(encoding="utf-8") if reg_path.is_file() else "version: 1\nprojects:\n"
    reg = yaml.safe_load(reg_text) or {}
    existing = (reg.get("projects") or {}).get(key)
    if existing is not None and not a.force:
        raise Refused(f"project {key!r} already exists in {reg_path}; nothing changed (--force replaces it)")
    cat_path = a.catalogue_path
    if not cat_path and (priv / "rules/rules.yaml").is_file():
        cat_path = ((yaml.safe_load((priv / "rules/rules.yaml").read_text(encoding="utf-8")) or {}).get("catalogue") or {}).get("path")
    values = {"REPO_PATH": a.repo_path, "CORE_DIR": str(core), "PRIVATE_DIR": str(priv),
              "CATALOGUE_PATH": cat_path or "", "HOME": a.home or os.environ.get("HOME", "")}
    actions = []      # (verb, overlay path, new bytes|None, mode, note)
    missing_of: dict[str, set] = {}   # overlay path -> placeholders it would keep unresolved

    def resolved(arc: str, rel: str) -> bytes:
        data = (root / arc).read_bytes()
        if not is_text(data):
            return data
        text, missing = substitute(data.decode("utf-8"), values)
        if missing:
            missing_of[rel] = missing
        return text.encode("utf-8")

    fragment = resolved(f"registry/{key}.yaml", "codeintel-projects.yaml").decode("utf-8")
    entry = (yaml.safe_load(fragment) or {}).get(key) or {}
    rr = (entry.get("graph") or {}).get("runtime_readers")
    own_rr = ((existing or {}).get("graph") or {}).get("runtime_readers")
    refused = []
    # with --drop-example, a file of an untouched example project that nobody else references is not "taken"
    early_drops = set(example_leftovers(core, priv, key, reg_text)[0]) if a.drop_example else set()
    ex_dir = core / "examples/private"
    other_refs = {((p.get("graph") or {}).get("runtime_readers")) for k2, p in ((reg.get("projects") or {}).items())
                  if k2 not in early_drops and k2 != key and isinstance(p, dict)}

    def example_free(rel: str) -> bool:
        return (a.drop_example and (ex_dir / rel).is_file() and (priv / rel).is_file() and rel not in other_refs
                and (priv / rel).read_bytes() == (ex_dir / rel).read_bytes())
    for f in manifest["files"]:
        arc, kind = f["path"], f["kind"]
        if kind in ("registry", "rules", "libraries", "catalogue"):
            continue
        rel = f["source"]
        new = resolved(arc, rel)
        mode = 0o755 if f["mode"] == "755" else 0o644
        cur = priv / rel
        if kind == "project" and rel == rr and example_free(rel) and cur.read_bytes() != new:
            actions.append(("replace", rel, new, mode, "replaces the unchanged example file (--drop-example)"))
            continue
        if kind == "project" and rel == rr and cur.is_file() and cur.read_bytes() != new and not (a.force and own_rr == rr):
            stem, ext = posixpath.splitext(rel)
            alt = f"{stem}-{key}{ext}"
            if rel in missing_of:
                missing_of[alt] = missing_of.pop(rel)
            fragment = re.sub(r"(runtime_readers:\s*['\"]?)" + re.escape(rr), lambda m: m.group(1) + alt, fragment, count=1)
            actions.append(("add" if not (priv / alt).is_file() else ("same" if (priv / alt).read_bytes() == new else "replace"),
                            alt, new, mode, f"{rel} is taken by another project: installed as {alt}"))
            continue
        if not cur.exists():
            actions.append(("add", rel, new, mode, ""))
        elif cur.read_bytes() == new:
            actions.append(("same", rel, None, mode, ""))
        elif kind == "project" and a.force:
            actions.append(("replace", rel, new, mode, ""))
        elif kind == "project":
            refused.append(rel)
            actions.append(("conflict", rel, new, mode, "file of this project already exists with other content"))
        elif a.take_shared:
            actions.append(("replace", rel, new, mode, "installation-wide file (--take-shared)"))
        else:
            actions.append(("keep", rel, new, mode, "installation-wide file differs: yours is kept (--take-shared takes the exported one)"))
    # docs/libraries.txt: append the missing `name version` lines
    lib_arc = root / "shared/docs/libraries.txt"
    if lib_arc.is_file():
        cur_p = priv / "docs/libraries.txt"
        cur_text = cur_p.read_text(encoding="utf-8") if cur_p.is_file() else ""
        have = {tuple(l.split()[:2]) for l in cur_text.splitlines() if l.split() and not l.startswith("#")}
        add = [l for l in lib_arc.read_text(encoding="utf-8").splitlines()
               if l.split() and not l.startswith("#") and tuple(l.split()[:2]) not in have]
        if add:
            new_text = cur_text + ("" if cur_text.endswith("\n") or not cur_text else "\n") + f"# imported with project {key}\n" + "\n".join(add) + "\n"
            actions.append(("add" if not cur_p.is_file() else "append", "docs/libraries.txt", new_text.encode("utf-8"), 0o644,
                            f"{len(add)} library line(s)"))
        else:
            actions.append(("same", "docs/libraries.txt", None, 0o644, "all library lines present"))
    # example projects of <core>/examples/private still untouched in this overlay (copied from the examples)
    drops, notes = example_leftovers(core, priv, key, reg_text)
    deletes = []
    if drops and a.drop_example:
        for k, info in drops.items():
            reg_text = drop_entry(reg_text, k)
            if info["worklog"] is not None:
                actions.append(("replace", "worklog/projects.yaml", info["worklog"].encode("utf-8"), 0o644,
                                f"example project {k} removed from the work log"))
    elif drops:
        for k, info in drops.items():
            notes.append(f"example project {k} (repo {info['repo_path']}) is still in the registry, untouched: "
                         "--drop-example removes it")
    # the registry
    merged = merge_registry(reg_text, key, fragment, replace=a.force)
    projects = load_projects_module(core)
    try:
        projects.parse(yaml.safe_load(merged))
    except (ValueError, yaml.YAMLError) as e:
        raise Refused(f"the merged registry is not valid: {e}")
    deletes, more_notes = example_file_cleanup(core, priv, manifest, actions, yaml.safe_load(merged), a)
    notes.extend(more_notes)
    actions.insert(0, ("replace" if existing is not None else "add-project", "codeintel-projects.yaml", merged.encode("utf-8"),
                       0o644, f"project {key}" + (f"; example project(s) {', '.join(drops)} removed"
                                                   if drops and a.drop_example else "")))
    actions.extend(deletes)
    to_write = [x for x in actions if x[0] in ("add", "replace", "append", "add-project")]
    needed_missing = sorted({n for x in to_write for n in missing_of.get(x[1], ())})
    # report
    print(f"import of project {key} into {priv}{' (dry run)' if not a.apply else ''}")
    for verb, rel, new, _mode, note in actions:
        print(f"  {verb:<11} {rel}{('  — ' + note) if note else ''}")
    for n in notes:
        print(f"  note        {n}")
    if not a.apply:
        for verb, rel, new, _mode, _note in actions:
            if verb == "delete":
                print(f"--- a/{rel}\n+++ /dev/null  (removed)")
            elif verb in ("replace", "append", "add-project", "keep", "conflict") and new is not None:
                old = (priv / rel).read_text(encoding="utf-8", errors="replace") if (priv / rel).is_file() else ""
                d = _diff(old, new.decode("utf-8", errors="replace"), rel)
                if d:
                    print(d, end="" if d.endswith("\n") else "\n")
            elif verb == "add":
                print(f"--- /dev/null\n+++ b/{rel}  (new, {len(new.splitlines())} lines)")
    if needed_missing:
        where = sorted(x[1] for x in to_write if missing_of.get(x[1]))
        raise Refused(f"unresolved placeholders {', '.join(needed_missing)} in {', '.join(where)}"
                      + ("; pass --catalogue-path" if "CATALOGUE_PATH" in needed_missing else ""))
    if refused:
        raise Refused("files of this project already exist with other content (--force replaces them): " + ", ".join(refused))
    if a.apply:
        for verb, rel, new, mode, _note in to_write:
            target = priv / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".import-tmp")
            tmp.write_bytes(new)
            os.chmod(tmp, mode)
            os.replace(tmp, target)
        for verb, rel, *_ in actions:
            if verb == "delete":
                (priv / rel).unlink()
                d = (priv / rel).parent
                while d != priv and d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
                    d = d.parent
        print(f"removed: {sum(x[0] == 'delete' for x in actions)} file(s); "
              f"written: {len(to_write)} file(s); unchanged: {sum(x[0] == 'same' for x in actions)};"
              f" kept yours: {sum(x[0] == 'keep' for x in actions)}")


def drop_entry(text: str, key: str) -> str:
    """``text`` without project ``key``'s block under ``projects:`` and without ``default: key``."""
    lines = text.splitlines()
    span = entry_span(lines, key)
    if span is not None:
        lines = lines[:span[0]] + lines[span[1]:]
    lines = [l for l in lines if not re.match(r"^default:\s*['\"]?" + re.escape(key) + r"['\"]?\s*(#.*)?$", l)]
    return "\n".join(lines) + "\n"


# Files of examples/private that are this installation's own configuration, not the example project's: never removed.
EXAMPLE_KEEP = ("codeintel-projects.yaml", "rules/rules.yaml", "rules/runners/README.md", "docs/libraries.txt")


def example_file_cleanup(core: Path, priv: Path, manifest: dict, actions: list, merged: dict, a) -> tuple[list, list[str]]:
    """--drop-example: delete every file of <core>/examples/private still byte-identical in the overlay (the example
    project's layer, mapping, Semgrep rules and fixtures, baselines, codeintel.mk, ...), except the installation's own
    configuration (EXAMPLE_KEEP, worklog/), files this import writes, and runtime-readers files a remaining project
    references; drop example lines of docs/libraries.txt that no remaining project lists. Nothing when an example project
    is still in the registry (changed by its owner). --take-shared without --drop-example: warn about example Semgrep
    rule files that stay next to the imported ones."""
    ex = core / "examples/private"
    if not ex.is_dir():
        return [], []
    ex_keys = set(((yaml.safe_load((ex / "codeintel-projects.yaml").read_text(encoding="utf-8")) or {})
                   .get("projects") or {}) if (ex / "codeintel-projects.yaml").is_file() else ())
    projects = merged.get("projects") or {}
    ours = {f["source"] for f in manifest["files"] if f["kind"] in ("project", "shared")} | {x[1] for x in actions}
    candidates = [rel for rel in walk(ex, ".") if rel not in EXAMPLE_KEEP and not rel.startswith("worklog/")
                  and rel not in ours and (priv / rel).is_file()]
    identical = [rel for rel in candidates if (priv / rel).read_bytes() == (ex / rel).read_bytes()]
    notes: list[str] = []
    if not a.drop_example:
        if a.take_shared:
            for rel in identical:
                if rel.startswith("semgrep/"):
                    notes.append(f"WARNING: {rel} is an example Semgrep rule file still in the overlay: the guards run it "
                                 "next to the imported rules; --drop-example removes it")
        return [], notes
    left = sorted(ex_keys & set(projects))
    if left:
        return [], [f"example project(s) {', '.join(left)} still in the registry (changed): example files left alone"]
    referenced = {((p.get("graph") or {}).get("runtime_readers")) for p in projects.values() if isinstance(p, dict)}
    deletes = []
    for rel in sorted(candidates):
        if rel in identical and rel not in referenced:
            deletes.append(("delete", rel, None, 0, "example file, unchanged"))
        elif rel in identical:
            deletes.append(("keep", rel, None, 0, "example file, but a project of the registry references it"))
        else:
            deletes.append(("keep", rel, None, 0, "example file changed by you: not removed"))
    # docs/libraries.txt: example lines no remaining project lists
    ex_lib = ex / "docs/libraries.txt"
    if ex_lib.is_file():
        listed = {lib for p in projects.values() if isinstance(p, dict) for lib in ((p.get("docs") or {}).get("libraries") or [])}
        ex_lines = {tuple(l.split()[:2]) for l in ex_lib.read_text(encoding="utf-8").splitlines()
                    if l.split() and not l.startswith("#")}
        lib_action = next((x for x in actions if x[1] == "docs/libraries.txt"), None)
        if lib_action is not None and lib_action[2] is not None:
            text = lib_action[2].decode("utf-8")
        else:
            text = (priv / "docs/libraries.txt").read_text(encoding="utf-8") if (priv / "docs/libraries.txt").is_file() else ""
        drop = [l for l in text.splitlines() if l.split() and not l.startswith("#") and tuple(l.split()[:2]) in ex_lines
                and f"{l.split()[0]}@{l.split()[1]}" not in listed and l.split()[0] not in listed]
        if drop:
            new = "\n".join(l for l in text.splitlines() if l not in drop) + "\n"
            if lib_action is not None:
                actions.remove(lib_action)
            actions.append(("replace", "docs/libraries.txt", new.encode("utf-8"), 0o644,
                            f"{len(drop)} example library line(s) no project lists"
                            + (f"; {lib_action[4]}" if lib_action is not None and lib_action[0] != "same" else "")))
    return deletes, notes


def example_leftovers(core: Path, priv: Path, key: str, reg_text: str) -> tuple[dict, list[str]]:
    """Projects of <core>/examples/private whose registry entry in this overlay is still exactly the example's:
    {name: {repo_path, files: [(overlay path, byte-equal to the example)], worklog: new worklog text or None}}."""
    ex = core / "examples/private"
    ex_reg = ex / "codeintel-projects.yaml"
    if not ex_reg.is_file():
        return {}, []
    ex_projects = (yaml.safe_load(ex_reg.read_text(encoding="utf-8")) or {}).get("projects") or {}
    mine = (yaml.safe_load(reg_text) or {}).get("projects") or {}
    out: dict = {}
    notes: list[str] = []
    for k, entry in ex_projects.items():
        if k == key or k not in mine:
            continue
        if mine[k] != entry:
            notes.append(f"project {k} has the name of an example project but was changed: left alone")
            continue
        files = []
        for rel in walk(ex, f"projects/{k}") + [r for r in (f"rules/mappings/{k}.yaml", f"rules/runners/{k}.sh")
                                              if (ex / r).is_file()]:
            if (priv / rel).is_file():
                files.append((rel, (priv / rel).read_bytes() == (ex / rel).read_bytes()))
        worklog = None
        wl, ex_wl = priv / "worklog/projects.yaml", ex / "worklog/projects.yaml"
        if wl.is_file() and ex_wl.is_file():
            wl_text = wl.read_text(encoding="utf-8")
            ex_entry = ((yaml.safe_load(ex_wl.read_text(encoding="utf-8")) or {}).get("projects") or {}).get(k)
            my_entry = ((yaml.safe_load(wl_text) or {}).get("projects") or {}).get(k)
            if ex_entry is not None and my_entry == ex_entry:
                worklog = drop_entry(wl_text, k)
        out[k] = {"repo_path": entry.get("repo_path"), "files": files, "worklog": worklog}
    return out, notes


# ---- rules plan ---------------------------------------------------------------------------------------------
def _ov_key(o: dict) -> tuple:
    return (o.get("rule_id"), o.get("action"), o.get("severity"), tuple(sorted(o.get("paths") or [])), o.get("reason") or "")


def cmd_rules_plan(a) -> None:
    from urllib.parse import quote

    root, out = Path(a.stage) / TOP, Path(a.out)
    settings = _read_json(root / "rules/settings.json")
    if settings is None:
        print("rules: not in the archive (exported with --no-rules)")
        return
    out.mkdir(parents=True, exist_ok=True)
    catalogue = _read_json(Path(a.catalogue)) or {}
    target = _read_json(Path(a.target)) or {}
    lines = []
    sha = (settings.get("catalogue") or {}).get("sha")
    local = next((v["id"] for v in catalogue.get("versions") or [] if v.get("sha") == sha), None)
    put = None
    if settings.get("set_by") == "discovery" and not a.settings:
        lines.append(f"settings: skipped — set by discovery at export time; this installation's discovery derives them "
                     f"from the same commits (--settings applies them as the owner's)")
    elif local is None:
        lines.append(f"settings: NOT applied — catalogue {sha} is not imported here; import it first "
                     f"(check out that commit of the catalogue and run services/rules/import-catalogue.sh)")
    else:
        put = {k: settings[k] for k in ("profile", "approaches", "facets", "dims", "level")}
        put["catalogue_version"] = local
        cur = {k: target.get(k) for k in ("profile", "approaches", "facets", "dims", "level")}
        if cur == {k: put[k] for k in cur} and target.get("catalogue_version") == local:
            lines.append("settings: already equal")
            put = None
        else:
            (out / "settings.json").write_text(json.dumps(put, ensure_ascii=False), encoding="utf-8")
            lines.append(f"settings: PUT profile={put['profile']} level={put['level']} catalogue_version={local} (catalogue {sha})")
    have = {_ov_key(o) for o in target.get("overrides") or []}
    n = 0
    for o in _read_json(root / "rules/overrides.json") or []:
        if _ov_key(o) in have:
            lines.append(f"exception {o['rule_id']} {o['action']}: already present")
            continue
        n += 1
        (out / f"override-{n:03d}.json").write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")
        lines.append(f"exception {o['rule_id']} {o['action']} {o.get('paths') or ''}: POST")
    m = 0
    current = ((_read_json(Path(a.discovery)) or {}).get("stack_decisions") or {}) if a.discovery else {}
    for k, d in (_read_json(root / "rules/stack-decisions.json") or {}).items():
        cur = current.get(k) or {}
        if (cur.get("status"), cur.get("reason")) == (d.get("status"), d.get("reason")):
            lines.append(f"stack decision {k}: already {d['status']}")
            continue
        m += 1
        (out / f"decision-{m:03d}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        (out / f"decision-{m:03d}.path").write_text(quote(k, safe="/:"), encoding="utf-8")
        lines.append(f"stack decision {k}: {d['status']}")
    if not (root / "rules/overrides.json").is_file() or not (_read_json(root / "rules/overrides.json") or []):
        lines.append("exceptions: none in the archive")
    if not (_read_json(root / "rules/stack-decisions.json") or {}):
        lines.append("stack decisions: none in the archive")
    print("\n".join(lines))


# ---- small readers ------------------------------------------------------------------------------------------
def cmd_jget(a) -> None:
    try:
        v = json.loads(Path(a.file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sys.exit(1)
    for part in a.key.split("."):
        if isinstance(v, dict) and part in v:
            v = v[part]
        elif isinstance(v, list) and part.isdigit() and int(part) < len(v):
            v = v[int(part)]
        else:
            sys.exit(1)
    if v is None or isinstance(v, (dict, list)):
        sys.exit(1)
    print(str(v).lower() if isinstance(v, bool) else v)


def cmd_info(a) -> None:
    reg = yaml.safe_load((Path(a.priv) / "codeintel-projects.yaml").read_text(encoding="utf-8")) or {}
    e = (reg.get("projects") or {}).get(a.project)
    if not isinstance(e, dict):
        die(f"no project {a.project!r} in the registry", 1)
    print(f"{e.get('branch', '')}\t{e.get('repo_path', '')}")


def cmd_catalogue_path(a) -> None:
    p = Path(a.priv) / "rules/rules.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None
    path = ((cfg or {}).get("catalogue") or {}).get("path")
    if not path:
        die(f"no catalogue.path in {p}", 1)
    print(path)


def cmd_dump_objects(a) -> None:
    """Write every blob (as <sha>) and all commit objects (one file) of a `git cat-file --batch` stream into ``--out``, so
    that the text scan sees the content and history a binary bundle would carry."""
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    blobs = commits = 0
    with open(a.batch, "rb") as f, open(out / "_commits.txt", "wb") as cf:
        while True:
            header = f.readline()
            if not header:
                break
            parts = header.split()
            if len(parts) == 2 and parts[1] == b"missing":
                raise Refused(f"object {parts[0].decode()} is missing")
            sha, kind, size = parts[0].decode(), parts[1], int(parts[2])
            body = f.read(size)
            f.read(1)   # the newline after the content
            if kind == b"blob":
                (out / sha).write_bytes(body)
                blobs += 1
            elif kind == b"commit":
                cf.write(body + b"\n")
                commits += 1
    print(f"{blobs}\t{commits}")


def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="project_transfer.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("export")
    for k in ("--core", "--priv", "--project", "--stage"):
        p.add_argument(k, required=True)
    p.add_argument("--rules-raw")
    p.add_argument("--meta")
    p.add_argument("--catalogue-bundle")
    p.add_argument("--catalogue-sha")
    p.add_argument("--catalogue-branch")
    p.add_argument("--home")
    p = sub.add_parser("pack")
    p.add_argument("--stage", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("unpack")
    p.add_argument("--tgz", required=True)
    p.add_argument("--dest", required=True)
    p = sub.add_parser("plan")
    for k in ("--core", "--priv", "--stage", "--repo-path"):
        p.add_argument(k, required=True)
    p.add_argument("--catalogue-path")
    p.add_argument("--home")
    p.add_argument("--force", action="store_true")
    p.add_argument("--take-shared", action="store_true")
    p.add_argument("--drop-example", action="store_true")
    p.add_argument("--apply", action="store_true")
    p = sub.add_parser("rules-plan")
    for k in ("--stage", "--catalogue", "--target", "--out"):
        p.add_argument(k, required=True)
    p.add_argument("--discovery")
    p.add_argument("--settings", action="store_true")
    p = sub.add_parser("jget")
    p.add_argument("file")
    p.add_argument("key")
    p = sub.add_parser("catalogue-path")
    p.add_argument("--priv", required=True)
    p = sub.add_parser("dump-objects")
    p.add_argument("--batch", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("info")
    p.add_argument("--priv", required=True)
    p.add_argument("--project", required=True)
    a = ap.parse_args(argv)
    try:
        {"export": cmd_export, "pack": cmd_pack, "unpack": cmd_unpack, "plan": cmd_plan, "rules-plan": cmd_rules_plan,
         "jget": cmd_jget, "info": cmd_info, "catalogue-path": cmd_catalogue_path,
         "dump-objects": cmd_dump_objects}[a.cmd](a)
    except Refused as e:
        die(f"REFUSED: {e}", 1)


if __name__ == "__main__":
    main(sys.argv[1:])
