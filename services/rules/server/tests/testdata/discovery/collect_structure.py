"""Collect the INPUT of the structure step (code roots, source files, resolved import edges) from a commit of a real repository, the way
``StructureStep`` computes it, so the tests of the structure roles run on real trees without the repositories.

Read-only: ``git ls-tree`` and ``git cat-file`` through ``GitCommitTree``; nothing is checked out and no file content is stored, only paths
and ``[from, to, line, type_only]`` edges (the flag matters: the project allowances of type-only imports match on it).  Run in the service image, the repository's ``.git`` mounted read-only:

    docker run --rm --network none -v <server dir>:/opt/rules:ro -v <repo>/.git:/g:ro -v <out dir>:/out -v <rules dir>/discovery:/discovery:ro \
        -e PYTHONPATH=/opt/rules:/opt/rules/tests --entrypoint python codeintel-rules:0.2.0 \
        /opt/rules/tests/testdata/discovery/collect_structure.py /g <sha> /out/<name>-structure.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters.driven.git_commit_tree import GitCommitTree, SecretPaths
from adapters.driven.import_scanner import ImportScanner
from adapters.driven.stack_yaml import YamlStackSource
from discovery_support import parse_cat
from domain.discovery.roots import code_roots
from domain.discovery.structure import root_of
from domain.discovery.tree import ext_of, visible_paths

HERE = Path(__file__).resolve().parent


def main() -> None:
    gdir, sha, out_path = sys.argv[1:4]
    patterns = [ln.strip() for ln in (HERE / "secret-excludes.txt").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    tree = GitCommitTree(gdir, secrets=SecretPaths(patterns), max_file_bytes=1_000_000, max_grep_files=5000)
    catalogue = parse_cat()[0]
    stack, _ = YamlStackSource("/discovery/stack.yaml").load()
    visible = visible_paths(tree.paths(sha), catalogue.discovery)
    roots = tuple(r.path for r in code_roots(visible, catalogue.discovery.code_roots, stack))
    source = tuple(p for p in visible if ext_of(p) in stack.languages and root_of(p, roots) is not None)
    scan = ImportScanner().scan(tree, sha, source, roots)
    doc = {"commit": sha, "roots": list(roots), "source": list(source), "unresolved": scan.unresolved,
           "edges": [[e.from_path, e.to_path, e.line, e.type_only] for e in scan.edges]}
    Path(out_path).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{sha[:8]}: roots {list(roots)}, {len(source)} source files, {len(scan.edges)} edges, {scan.unresolved} unresolved")


if __name__ == "__main__":
    main()
