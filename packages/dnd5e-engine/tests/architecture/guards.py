"""What each guard counts.

A guard reads one module and answers ``{what: lines}``: the places that break its
rule, grouped by the thing that breaks it. The number of a thing is the number of
its lines, except for the size budgets, where it is the size itself.
"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from typing import get_args

from dnd5e_srd_data.loader import AssetLoader, BundledAssetLoader, Category

from tests.architecture.source import (
    Module,
    Runs,
    called_name,
    engine_module,
    engine_modules,
    imported_thing,
    imports,
    is_a_module,
    local_names,
)

LAYERS: dict[str, int] = json.loads(
    (Path(__file__).parent / "layers.json").read_text(encoding="utf-8")
)
HOST_LAYER = max(LAYERS.values())


class Guard(StrEnum):
    """Each value names the directory that holds the guard's numbers."""

    LAYERING = "layering"
    CONTENT_SLUGS = "content_slugs"
    PRIVATE_IMPORTS = "private_imports"
    CONTEXT_BUILDS = "context_builds"
    DROPPED_OUTPUTS = "dropped_outputs"
    SECOND_STORES = "second_stores"
    LOADER_READS = "loader_reads"
    SIZE_BUDGETS = "size_budgets"


@dataclass(frozen=True)
class Found:
    number: int
    lines: tuple[int, ...]


Findings = dict[str, Found]


def _counted(places: list[tuple[str, int]]) -> Findings:
    grouped: defaultdict[str, list[int]] = defaultdict(list)
    for what, line in places:
        grouped[what].append(line)
    return {what: Found(len(lines), tuple(sorted(lines))) for what, lines in grouped.items()}


# -- A module imports only from its own layer or a lower one, and not in a circle. --

#: Advice is what the rules recommend, not what they require: only a host asks for it.
_ADVICE = "creature.advice"
#: The bottom layer names the dataset's types and never reads its content.
_SCHEMA = "dnd5e_srd_data.schema"


def layer_of(module: str) -> int:
    layers = [layer for pattern, layer in LAYERS.items() if fnmatchcase(module, pattern)]
    if len(layers) != 1:
        raise LookupError(f"{module} needs exactly one layer in layers.json, it has {len(layers)}")
    return layers[0]


@cache
def _loaded_with(name: str) -> frozenset[str]:
    """The engine modules that loading this one loads too."""
    found: set[str] = set()
    waiting = [name]
    while waiting:
        for each in imports(engine_modules()[waiting.pop()]):
            target = engine_module(each.source, each.name)
            if each.runs is Runs.LOADING and target in engine_modules() and target not in found:
                found.add(target)
                waiting.append(target)
    return frozenset(found)


def layering(module: Module) -> Findings:
    own = layer_of(module.name)
    places = []
    for each in imports(module):
        target = engine_module(each.source, each.name)
        if target is None:
            reads_content = each.source.startswith("dnd5e_srd_data")
            if own == 0 and reads_content and not each.source.startswith(_SCHEMA):
                places.append((imported_thing(each), each.line))
        elif layer_of(target) > own or (target == _ADVICE and own < HOST_LAYER):
            places.append((imported_thing(each), each.line))
        elif layer_of(target) == own and (
            # Within a layer only a circle makes an import wait for a call.
            each.runs is Runs.CALLED
            or (each.runs is Runs.LOADING and module.name in _loaded_with(target))
        ):
            places.append((f"circle: {imported_thing(each)}", each.line))
    return _counted(places)


# -- Engine logic names no SRD entry. --

_CATEGORIES = (
    "items",
    "monsters",
    "spells",
    "species",
    "classes",
    "subclasses",
    "backgrounds",
    "feats",
    "features",
    "conditions",
    "traits",
)

#: One-word slugs that are also words of the rules: a condition, a damage type, a
#: movement mode, a sense, an activity kind, a creature type. Every other one-word
#: slug counts as a name of content. A looked-up name counts even if it is here.
ORDINARY_WORDS = frozenset(
    {
        *("blinded", "charmed", "deafened", "exhaustion", "frightened", "grappled"),
        *("incapacitated", "invisible", "paralyzed", "petrified", "poisoned", "prone"),
        *("restrained", "stunned", "unconscious"),
        *("acid", "darkvision", "dice", "expertise", "fiend", "fly", "heal", "light"),
        *("resistance", "slow", "spellcasting", "swarm"),
    }
)

#: The one place that is to name content, and the helpers written for tests.
_MAY_NAME_CONTENT = frozenset({"creature.unplayed", "testing"})

_LOADER_METHODS = frozenset(
    name for name in vars(AssetLoader) if name.startswith(("get_", "list_"))
)


@cache
def content_slugs() -> frozenset[str]:
    loader = BundledAssetLoader()
    return frozenset(slug for category in _CATEGORIES for slug in loader.list_slugs(category))


def _docstrings(tree: ast.Module) -> set[int]:
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def content_slug_strings(module: Module) -> Findings:
    if module.name in _MAY_NAME_CONTENT:
        return {}
    slugs = content_slugs()
    named = {slug for slug in slugs if "-" in slug or slug not in ORDINARY_WORDS}
    looked_up = {
        id(node.args[0])
        for node in ast.walk(module.tree)
        if isinstance(node, ast.Call) and node.args and called_name(node) in _LOADER_METHODS
    }
    lists_as_text = {
        id(node.func.value)
        for node in ast.walk(module.tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "split"
    }
    docstrings = _docstrings(module.tree)
    places = []
    for node in ast.walk(module.tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in docstrings:
            continue
        counted = slugs if id(node) in looked_up else named
        # A counter key or an effect id carries its slug between colons.
        separators = r"[:,\s]+" if id(node) in lists_as_text else ":"
        parts = re.split(separators, node.value)
        places += [(part, node.lineno) for part in parts if part in counted]
    return _counted(places)


# -- A private name stays in its module. --


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def private_imports(module: Module) -> Findings:
    places = [
        (imported_thing(each), each.line)
        for each in imports(module)
        if each.name is not None
        and _private(each.name)
        and engine_module(each.source, None) is not None
    ]
    modules = {each.bound_as: imported_thing(each) for each in imports(module) if is_a_module(each)}
    places += [
        (f"{modules[held]}.{node.attr}", node.lineno)
        for node in ast.walk(module.tree)
        if isinstance(node, ast.Attribute)
        and _private(node.attr)
        and (held := ast.unparse(node.value)) in modules
    ]
    return _counted(places)


# -- One caller builds the context of a resolution, and nobody changes it after. --

_BUILDER = "build_activity_context"
_CONTEXT_CLASS = "ActivityResolutionContext"
_CONTEXT_MODULE = "activities.context"
_BUILDER_MODULE = "activities.build_context"
_ONE_BUILDER_CALL_IN = "combat.context"
_MUTATORS = frozenset(
    [
        "add",
        "append",
        "clear",
        "discard",
        "extend",
        "insert",
        "pop",
        "popitem",
        "remove",
        "setdefault",
        "sort",
        "update",
    ]
)


@cache
def _context_fields() -> frozenset[str]:
    for node in ast.walk(engine_modules()[_CONTEXT_MODULE].tree):
        if isinstance(node, ast.ClassDef) and node.name == _CONTEXT_CLASS:
            return frozenset(
                item.target.id
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            )
    raise LookupError(f"{_CONTEXT_CLASS} is no longer in {_CONTEXT_MODULE}")


def _names_a_context(node: ast.AST) -> bool:
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
    return name.endswith(("ctx", "context"))


def _of_a_context(node: ast.AST) -> bool:
    """A field of a context, or an item at any depth within one."""
    while isinstance(node, ast.Subscript):
        node = node.value
    return (
        isinstance(node, ast.Attribute)
        and node.attr in _context_fields()
        and _names_a_context(node.value)
    )


def _writes_a_context(node: ast.AST) -> bool:
    """Assigns or deletes a field or an item in one, or calls what changes a container."""
    if isinstance(node, ast.Attribute | ast.Subscript):
        return not isinstance(node.ctx, ast.Load) and _of_a_context(node)
    if not isinstance(node, ast.Call):
        return False
    if called_name(node) in {"setattr", "__setattr__"}:
        return bool(node.args) and _names_a_context(node.args[0])
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr in _MUTATORS and _of_a_context(func.value)


def _replaces_a_context(node: ast.Call, replacers: set[str]) -> bool:
    if called_name(node) not in replacers or not node.args:
        return False
    first = node.args[0]
    if _names_a_context(first):
        return True
    # ``**fields`` has no name to go by, so it counts as a context's.
    keywords = [keyword.arg for keyword in node.keywords]
    return bool(keywords) and all(
        keyword is None or keyword in _context_fields() for keyword in keywords
    )


def _lines_naming(tree: ast.AST, names: set[str]) -> list[int]:
    """Where a name is used in any way, called or handed on, such as to ``partial``."""
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.Attribute) and node.attr in names)
    )


def context_builds(module: Module) -> Findings:
    built = _lines_naming(module.tree, local_names(module, _BUILDER))
    if module.name == _ONE_BUILDER_CALL_IN:
        built = built[1:]
    places = [(_BUILDER, line) for line in built]
    calls = [node for node in ast.walk(module.tree) if isinstance(node, ast.Call)]
    if module.name != _BUILDER_MODULE:
        classes = local_names(module, _CONTEXT_CLASS)
        makers = [
            *(node.func for node in calls),
            *(node.args[0] for node in calls if called_name(node) == "partial" and node.args),
        ]
        places += [
            (_CONTEXT_CLASS, node.lineno)
            for node in makers
            if (isinstance(node, ast.Name) and node.id in classes)
            or (isinstance(node, ast.Attribute) and node.attr in classes)
        ]
    if module.name != _CONTEXT_MODULE:
        places += [
            (f"write({_CONTEXT_CLASS})", node.lineno)
            for node in ast.walk(module.tree)
            if _writes_a_context(node)
        ]
        replacers = local_names(module, "replace")
        places += [
            (f"replace({_CONTEXT_CLASS})", node.lineno)
            for node in calls
            if _replaces_a_context(node, replacers)
        ]
    return _counted(places)


# -- The engine hands every resolver the output of its act. --


@cache
def _output_places() -> dict[str, int | None]:
    """The functions that go on without an ``out``, for a caller outside the engine, and
    its place among their positional arguments."""
    places: dict[str, int | None] = {}
    for module in engine_modules().values():
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            by_place = [arg.arg for arg in node.args.posonlyargs + node.args.args]
            optional = by_place[len(by_place) - len(node.args.defaults) :]
            if "out" in optional:
                places[node.name] = by_place.index("out")
            elif any(
                arg.arg == "out" and default is not None
                for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
            ):
                places[node.name] = None
    return places


def dropped_outputs(module: Module) -> Findings:
    """Calls whose requests, and whatever they use up, would be lost."""
    places = []
    for name, place in _output_places().items():
        called_as = local_names(module, name)
        places += [
            (name, node.lineno)
            for node in ast.walk(module.tree)
            if isinstance(node, ast.Call)
            and called_name(node) in called_as
            and not any(keyword.arg == "out" for keyword in node.keywords)
            and (place is None or len(node.args) <= place)
        ]
    return _counted(places)


# -- One store per fact of a fight. --

#: The stores of a fight that repeat a fact held elsewhere.
_SECOND_STORES = frozenset(
    {
        "tracked_hp",
        "tracked_temp_hp",
        "active_conditions",
        "conditions_by_effect",
        "knocked_out_ids",
        "legendary_resistance_applied_event_indices",
    }
)
#: Fields of ``Combatant`` that only the view of a fight should fill.
_PROJECTED_FIELDS = frozenset({"concentration_effect_id", "lit_by_guiding_bolt", "sundered_by"})
_VIEW_MODULE = "views"


def _named_field(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.keyword):
        return node.arg
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def second_stores(module: Module) -> Findings:
    forbidden = _SECOND_STORES
    if module.name != _VIEW_MODULE:
        forbidden = forbidden | _PROJECTED_FIELDS
    return _counted(
        [
            (name, node.lineno)
            for node in ast.walk(module.tree)
            if (name := _named_field(node)) in forbidden
        ]
    )


# -- Two modules read content; every other one is handed it. --

_CONTENT_READERS = frozenset({"content", "lib_loader"})
_LOADER_SOURCES = (
    "get_lib_loader",
    "BundledAssetLoader",
    "MemoryAssetLoader",
    "OverlayAssetLoader",
)


def _asks_whether_content_has(node: ast.AST) -> bool:
    """``(category, slug) in loader``: no other key starts with a category."""
    return (
        isinstance(node, ast.Compare)
        and isinstance(node.ops[0], ast.In | ast.NotIn)
        and isinstance(node.left, ast.Tuple)
        and bool(node.left.elts)
        and isinstance(first := node.left.elts[0], ast.Constant)
        and first.value in get_args(Category)
    )


def loader_reads(module: Module) -> Findings:
    if module.name in _CONTENT_READERS:
        return {}
    sources = {name: source for source in _LOADER_SOURCES for name in local_names(module, source)}
    places = []
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Call) and (called := called_name(node)) in sources:
            places.append((sources[called], node.lineno))
        elif isinstance(node, ast.Attribute) and node.attr in _LOADER_METHODS:
            places.append((node.attr, node.lineno))
        elif _asks_whether_content_has(node):
            places.append(("in loader", node.lineno))
    return _counted(places)


# -- A module and a function stay small enough to read. --

MODULE_LINE_BUDGET = 1500
FUNCTION_LINE_BUDGET = 120


def _functions(node: ast.AST, prefix: str = "") -> list[tuple[str, int, int]]:
    found = []
    for child in ast.iter_child_nodes(node):
        name = prefix
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            name = f"{prefix}{child.name}."
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            start = min([child.lineno, *(each.lineno for each in child.decorator_list)])
            found.append((name.rstrip("."), start, (child.end_lineno or start) - start + 1))
        found += _functions(child, name)
    return found


def size_budgets(module: Module) -> Findings:
    findings = {
        f"function {name}": Found(size, (start,))
        for name, start, size in _functions(module.tree)
        if size > FUNCTION_LINE_BUDGET
    }
    lines = len(module.text.splitlines())
    if lines > MODULE_LINE_BUDGET:
        findings["module lines"] = Found(lines, ())
    return findings


GUARDS: dict[Guard, Callable[[Module], Findings]] = {
    Guard.LAYERING: layering,
    Guard.CONTENT_SLUGS: content_slug_strings,
    Guard.PRIVATE_IMPORTS: private_imports,
    Guard.CONTEXT_BUILDS: context_builds,
    Guard.DROPPED_OUTPUTS: dropped_outputs,
    Guard.SECOND_STORES: second_stores,
    Guard.LOADER_READS: loader_reads,
    Guard.SIZE_BUDGETS: size_budgets,
}

#: Breaches that are known and why they stand: ``(guard, module, what)``. Each is
#: also written down in the module's file; an entry goes with its breach.
KNOWN_EXCEPTIONS: dict[tuple[Guard, str, str], str] = {
    (
        Guard.LAYERING,
        "activities.cast",
        "circle: activities.resolver.resolve_activity",
    ): "a cast activity resolves the activities of its spell, and the resolver a cast activity",
}
