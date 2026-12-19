"""The structure of a project as the evaluators see it (DESIGN 15.3): source files classified by root, bounded context,
layer and role. Pure Python; everything that names a directory, a layer or a role comes from DATA (``bindings.yaml``, the
project's ``structure:`` block, the layer table of the chosen approach in the catalogue), never from this code.

A *role* has a ``kind`` (what the code understands) and a name (what the data calls it); a role may be tied to a layer
(``layer``): then its files stand in that layer of the approach (the file a context shows to the others, the tests).
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from domain.catalogue import Approach
from domain.discovery.evidence import digest
from domain.discovery.tree import dir_prefixes, under
from domain.globs import glob_match, glob_regex

SCHEMA = 1
CONTEXT_CONTAINER = "context-container"  # a directory that holds one bounded context per child
SURFACE = "surface"  # the only files of a context that others may import
SHARED = "shared"  # the minimal kernel: imports no context
COMPOSITION_ROOT = "composition-root"  # wires everything: may import all, nobody imports it
TESTING = "testing"  # tests: may import everything
LAYER_MEMBER = "layer-member"  # files that stand in a layer of the approach by a glob (a directory the layer names do not reach)
TOOLING = "tooling"  # opt-in (a project block): schema migrations and one-off scripts; they may import only the lowest layer and shared
ROLE_KINDS = (CONTEXT_CONTAINER, SURFACE, SHARED, COMPOSITION_ROOT, TESTING, LAYER_MEMBER, TOOLING)
EVALUATORS = ("layer-direction", "closed-world", "public-only", "context-acyclic", "cross-root", "semgrep")
EDGE_SOURCES = ("imports",)


@dataclass(frozen=True)
class Binding:
    rule_id: str
    evaluator: str
    edges: str | None = None
    config: str | None = None  # semgrep: the rule file, run on the host
    scope_layer: str | None = None  # semgrep: the layer whose directories the rule scans (names come from the approach and its aliases)


@dataclass(frozen=True)
class Role:
    name: str
    kind: str
    globs: tuple[str, ...]
    layer: str | None = None


@dataclass(frozen=True)
class Allowance:
    """An import the layer table forbids but the project's OWN check allows (DESIGN 15.3, project data): files matching ``from_glob``
    may import files matching ``to_glob``; ``type_only`` limits it to type-only imports. ``source`` names the line of the project's
    test or ADR it comes from: an allowance without a source is refused."""

    from_glob: str
    to_glob: str
    source: str
    type_only: bool = False


@dataclass(frozen=True)
class StructureSpec:
    bindings: tuple[Binding, ...] = ()
    roles: tuple[Role, ...] = ()
    layer_aliases: Mapping[str, Mapping[str, tuple[str, ...]]] = field(default_factory=dict)
    matrix_depth: int = 2
    closed_world_examples: int = 20
    closed_world_ignore: tuple[str, ...] = ()  # globs (a trailing `/` is a directory) of files that no layer has to own
    allow: tuple[Allowance, ...] = ()

    def binding(self, rule_id: str) -> Binding | None:
        return next((b for b in self.bindings if b.rule_id == rule_id), None)


@dataclass(frozen=True)
class ImportEdge:
    from_path: str
    to_path: str
    line: int | None = None
    type_only: bool = False  # `import type`, or an import under TYPE_CHECKING: the edge names a type, not a value


@dataclass(frozen=True)
class FileClass:
    root: str | None  # the code root the file lies in
    context: str | None  # the directory of its bounded context
    layer: str | None  # a layer of the approach (or the layer a role is tied to)
    role: str | None  # the name of the role, when the file has one
    kind: str | None  # the kind of that role


@dataclass(frozen=True)
class LayerModel:
    """The layer table of the chosen approach (catalogue) and the directory names that stand for each layer."""

    approach: str
    allowed: Mapping[str, tuple[str, ...]]  # layer -> layers it may import ("*": all)
    names: Mapping[str, tuple[tuple[str, ...], ...]]  # layer -> directory name sequences


# ------------------------------------------------------------------------------------------------- the spec as data

def _strings(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise ValueError(f"{where}: must be a list of non-empty strings")
    return tuple(value)


def _roles(raw: Any, where: str) -> tuple[Role, ...]:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be a mapping role -> {{kind, globs, layer?}}")
    out: list[Role] = []
    for name, body in raw.items():
        if not isinstance(body, dict) or set(body) - {"kind", "globs", "layer"}:
            raise ValueError(f"{where}.{name}: must be a mapping with kind, globs and an optional layer")
        if body.get("kind") not in ROLE_KINDS:
            raise ValueError(f"{where}.{name}.kind: must be one of {', '.join(ROLE_KINDS)}")
        layer = body.get("layer")
        if layer is not None and not isinstance(layer, str):
            raise ValueError(f"{where}.{name}.layer: must be a string")
        out.append(Role(name=str(name), kind=body["kind"], globs=_strings(body.get("globs"), f"{where}.{name}.globs"),
                        layer=layer))
    return tuple(out)


def _aliases(raw: Any, where: str) -> dict[str, dict[str, tuple[str, ...]]]:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be a mapping approach -> layer -> directory names")
    out: dict[str, dict[str, tuple[str, ...]]] = {}
    for approach, layers in raw.items():
        if not isinstance(layers, dict):
            raise ValueError(f"{where}.{approach}: must be a mapping layer -> directory names")
        out[str(approach)] = {str(layer): _strings(names, f"{where}.{approach}.{layer}") for layer, names in layers.items()}
    return out


_NUMBER_KEYS = ("matrix_depth", "closed_world_examples")
STRUCTURE_KEYS = (*_NUMBER_KEYS, "closed_world_ignore")


def _structure_numbers(raw: Any, where: str, depth: int, examples: int) -> tuple[int, int]:
    if raw is None:
        return depth, examples
    if not isinstance(raw, dict) or set(raw) - set(STRUCTURE_KEYS):
        raise ValueError(f"{where}: allowed keys are {', '.join(STRUCTURE_KEYS)}")
    for key in _NUMBER_KEYS:
        if key in raw and (isinstance(raw[key], bool) or not isinstance(raw[key], int) or raw[key] < 1):
            raise ValueError(f"{where}.{key}: must be an integer >= 1")
    return int(raw.get("matrix_depth", depth)), int(raw.get("closed_world_examples", examples))


def _allow(raw: Any, where: str) -> tuple[Allowance, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{where}: must be a list of {{from, to, source, type_only?}}")
    out: list[Allowance] = []
    for i, item in enumerate(raw):
        w = f"{where}[{i}]"
        if not isinstance(item, dict) or set(item) - {"from", "to", "source", "type_only"}:
            raise ValueError(f"{w}: must be a mapping with from, to, source and an optional type_only")
        for key in ("from", "to", "source"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"{w}.{key}: required, a non-empty string (an allowance names the test or ADR line it comes from)")
        if not isinstance(item.get("type_only", False), bool):
            raise ValueError(f"{w}.type_only: must be true or false")
        out.append(Allowance(item["from"], item["to"], item["source"].strip(), bool(item.get("type_only", False))))
    return tuple(out)


def parse_spec(doc: Any) -> StructureSpec:
    """Validate ``bindings.yaml``. Raises ``ValueError`` naming the field."""
    if not isinstance(doc, dict) or set(doc) - {"schema", "evaluators", "layer_aliases", "roles", "structure", "allow"}:
        raise ValueError("bindings: the top level has schema, evaluators, layer_aliases, roles, structure and allow")
    if doc.get("schema") != SCHEMA:
        raise ValueError(f"schema: must be {SCHEMA}")
    raw = doc.get("evaluators", {})
    if not isinstance(raw, dict):
        raise ValueError("evaluators: must be a mapping rule id -> {evaluator, edges?, config?}")
    bindings: list[Binding] = []
    for rule_id, body in raw.items():
        where = f"evaluators.{rule_id}"
        if not isinstance(body, dict) or set(body) - {"evaluator", "edges", "config", "scope_layer"}:
            raise ValueError(f"{where}: must be a mapping with evaluator, edges, config and scope_layer")
        if body.get("evaluator") not in EVALUATORS:
            raise ValueError(f"{where}.evaluator: must be one of {', '.join(EVALUATORS)}")
        if body.get("edges") is not None and body["edges"] not in EDGE_SOURCES:
            raise ValueError(f"{where}.edges: must be one of {', '.join(EDGE_SOURCES)}")
        if body["evaluator"] == "semgrep" and not isinstance(body.get("config"), str):
            raise ValueError(f"{where}.config: a semgrep evaluator names its rule file")
        bindings.append(Binding(rule_id=str(rule_id), evaluator=body["evaluator"], edges=body.get("edges"),
                                config=body.get("config"), scope_layer=body.get("scope_layer")))
    depth, examples = _structure_numbers(doc.get("structure"), "structure", 2, 20)
    ignore = _strings((doc.get("structure") or {}).get("closed_world_ignore", []), "structure.closed_world_ignore")
    return StructureSpec(bindings=tuple(bindings), roles=_roles(doc.get("roles", {}), "roles"),
                         layer_aliases=_aliases(doc.get("layer_aliases", {}), "layer_aliases"),
                         matrix_depth=depth, closed_world_examples=examples, closed_world_ignore=ignore,
                         allow=_allow(doc.get("allow", []), "allow"))


def with_project_block(spec: StructureSpec, block: Any) -> StructureSpec:
    """The ``structure:`` block of a project's mapping wins over ``bindings.yaml``, key by key: a role or an approach of the
    block replaces the one with the same name. Raises ``ValueError`` naming the field."""
    if block is None:
        return spec
    if not isinstance(block, dict) or set(block) - {"roles", "layer_aliases", "allow", *STRUCTURE_KEYS}:
        raise ValueError(f"structure: allowed keys are roles, layer_aliases, {', '.join(STRUCTURE_KEYS)}")
    roles = {r.name: r for r in spec.roles}
    roles.update({r.name: r for r in _roles(block.get("roles", {}), "structure.roles")})
    aliases = {k: dict(v) for k, v in spec.layer_aliases.items()}
    aliases.update(_aliases(block.get("layer_aliases", {}), "structure.layer_aliases"))
    depth, examples = _structure_numbers({k: v for k, v in block.items() if k in STRUCTURE_KEYS} or None, "structure",
                                     spec.matrix_depth, spec.closed_world_examples)
    ignore = (*spec.closed_world_ignore, *_strings(block.get("closed_world_ignore", []), "structure.closed_world_ignore"))
    return StructureSpec(bindings=spec.bindings, roles=tuple(roles.values()), layer_aliases=aliases,
                         matrix_depth=depth, closed_world_examples=examples, closed_world_ignore=ignore,
                         allow=(*spec.allow, *_allow(block.get("allow", []), "structure.allow")))


def spec_digest(spec: StructureSpec) -> str:
    """SHA-256 of the canonical form: it is part of the key of an assessment, so a change of the bindings recounts it."""
    doc = {"bindings": [[b.rule_id, b.evaluator, b.edges, b.config, b.scope_layer] for b in spec.bindings],
           "roles": [[r.name, r.kind, list(r.globs), r.layer] for r in spec.roles],
           "aliases": {a: {k: list(v) for k, v in sorted(ls.items())} for a, ls in sorted(spec.layer_aliases.items())},
           "depth": spec.matrix_depth, "examples": spec.closed_world_examples, "ignore": list(spec.closed_world_ignore),
           "allow": [[a.from_glob, a.to_glob, a.type_only] for a in spec.allow]}
    return digest(doc)


# ------------------------------------------------------------------------------------------------- the layer model

def layer_dirs(model: LayerModel | None, layer: str) -> tuple[str, ...]:
    """The directory names that stand for ``layer`` in this project: the layer name itself and its aliases, resolved by
    `layer_model` (the scope of a Semgrep evaluator whose binding names a ``scope_layer``). Empty when no selected approach
    has that layer."""
    if model is None:
        return ()
    return tuple("/".join(seq) for seq in model.names.get(layer, ()))


def layer_model(approaches: Iterable[Approach], selected: Collection[str], spec: StructureSpec) -> LayerModel | None:
    """The table of the first SELECTED approach (catalogue order) that has a layer table; None when none has."""
    for approach in approaches:
        if approach.id in selected and approach.layers:
            aliases = spec.layer_aliases.get(approach.id, {})
            names = {layer: tuple(tuple(name.split("/")) for name in (layer, *aliases.get(layer, ())))
                     for layer in approach.layers}
            return LayerModel(approach=approach.id, allowed=dict(approach.layers), names=names)
    return None


# ------------------------------------------------------------------------------------------------- classification

def _dir_match(glob: str, path: str) -> str | None:
    """For a glob that ends with ``/`` (a directory): the shortest directory prefix of ``path`` it matches."""
    return next((d for d in dir_prefixes(path) if glob_match(glob[:-1], d)), None)


def glob_hit(globs: Iterable[str], path: str) -> bool:
    """A glob with a trailing `/` names a directory (any file below it), one without it names a file."""
    return any((_dir_match(g, path) is not None) if g.endswith("/") else glob_match(g, path) for g in globs)


def _role_hit(role: Role, path: str) -> bool:
    return glob_hit(role.globs, path)


def _context_of(path: str, spec: StructureSpec) -> str | None:
    for role in spec.roles:
        if role.kind == CONTEXT_CONTAINER:
            for g in role.globs:
                if g.endswith("/") and (d := _dir_match(g, path)) is not None:
                    return d
    return None


def _layer_in(rel_dirs: list[str], model: LayerModel | None) -> str | None:
    """The layer whose directory name occurs EARLIEST in the path (the longest name wins a tie)."""
    if model is None:
        return None
    best: tuple[int, int, str] | None = None
    for layer, sequences in model.names.items():
        for seq in sequences:
            for i in range(len(rel_dirs) - len(seq) + 1):
                if tuple(rel_dirs[i:i + len(seq)]) == seq:
                    key = (i, -len(seq), layer)
                    best = key if best is None or key < best else best
                    break
    return best[2] if best else None


def edge_allowed(spec_allow: Iterable[Allowance], from_path: str, to_path: str, type_only: bool) -> bool:
    """Does an allowance of the project cover this import?"""
    return any((type_only or not a.type_only) and glob_hit((a.from_glob,), from_path) and glob_hit((a.to_glob,), to_path)
               for a in spec_allow)


def root_of(path: str, roots: Iterable[str]) -> str | None:
    found = [r for r in roots if under(r, path)]
    return max(found, key=len) if found else None


def classify(path: str, roots: Iterable[str], spec: StructureSpec, model: LayerModel | None) -> FileClass:
    root = root_of(path, roots)
    context = _context_of(path, spec)
    # The first kind that has a hit decides; file order in a kind. A layer-member role comes BEFORE shared and surface: it is an
    # explicit statement of the project ("this directory stands in that layer"), while a shared or surface glob may be a generic
    # name of ``bindings.yaml`` (config, logger, metrics) that fits the directory only by its name.
    for kind in (TESTING, COMPOSITION_ROOT, TOOLING, LAYER_MEMBER, SHARED, SURFACE):
        for role in spec.roles:
            if role.kind == kind and _role_hit(role, path):
                return FileClass(root=root, context=context, layer=role.layer, role=role.name,
                                 kind=None if kind == LAYER_MEMBER else kind)
    base = context if context is not None else (root if root not in (None, ".") else "")
    rel = path[len(base) + 1:] if base else path
    return FileClass(root=root, context=context, layer=_layer_in(rel.split("/")[:-1], model), role=None, kind=None)


def classify_all(paths: Iterable[str], roots: Iterable[str], spec: StructureSpec,
                 model: LayerModel | None) -> dict[str, FileClass]:
    roots = tuple(roots)
    return {p: classify(p, roots, spec, model) for p in sorted(set(paths))}


def test_files_regex(spec: StructureSpec) -> str:
    """The files of the ``testing`` roles as one regular expression (empty when there are none): the usage weights of the graph
    leave them out, as the imports do (DESIGN 15.2, ``content_ignore``): a test beside the code is not a use of the code."""
    parts = [glob_regex(g) for role in spec.roles if role.kind == TESTING for g in role.globs]
    return "|".join(f"(?:{p})" for p in parts)


# ------------------------------------------------------------------------------------------------- the lowest kinds

def lowest_layers(model: LayerModel | None) -> frozenset[str]:
    """The layers of the approach that import no other layer (the bottom of the table): what a shared file or a tool may reach."""
    if model is None:
        return frozenset()
    return frozenset(layer for layer, allowed in model.allowed.items() if all(x == layer for x in allowed))


def low_kind_breach(a: FileClass, b: FileClass, model: LayerModel | None) -> str | None:
    """THE decision for an import out of a ``shared`` or ``tooling`` file (the evaluator and the matrix both ask it), or None when
    the import is fine or the kinds do not apply.

    * ``shared`` is the lowest level: it imports no layer, no bounded context and no composition root; shared -> shared and
      shared -> external are fine. A target that has neither layer nor kind (a file no role owns) is not judged here.
    * ``tooling`` (opt-in) may also import the lowest layer of the approach, nothing above it.

    The composition root is judged by the caller (nobody but the root imports it). Returns the text of the finding.
    """
    if a.kind not in (SHARED, TOOLING) or b.kind in (SHARED, TOOLING, TESTING, COMPOSITION_ROOT):
        return None
    what = a.kind if a.kind == TOOLING else "the shared kernel"
    if b.context is not None:
        if a.kind == TOOLING and b.layer in lowest_layers(model) and b.kind is None:
            return None
        return f"{what} imports bounded context file"
    if b.layer is not None and not (a.kind == TOOLING and b.layer in lowest_layers(model)):
        return f"{what} imports layer {b.layer} file"
    return None
