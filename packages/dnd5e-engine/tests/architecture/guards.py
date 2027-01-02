"""What each guard counts.

A guard reads one module and answers ``{what: lines}``: the places that break its
rule, grouped by the thing that breaks it. The number of a thing is the number of
its lines, except for the size budgets, where it is the size itself.
"""

from __future__ import annotations

import ast
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path

from dnd5e_srd_data.loader import AssetLoader, BundledAssetLoader

from tests.architecture.source import (
    Module,
    called_name,
    engine_module,
    engine_modules,
    imports,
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


# -- A module imports only from its own layer or a lower one. --

#: Advice is what the rules recommend, not what they require: only a host asks for it.
_ADVICE = "creature.advice"
#: The bottom layer names the dataset's types and never reads its content.
_SCHEMA = "dnd5e_srd_data.schema"


def layer_of(module: str) -> int:
    layers = [layer for pattern, layer in LAYERS.items() if fnmatchcase(module, pattern)]
    if len(layers) != 1:
        raise LookupError(f"{module} needs exactly one layer in layers.json, it has {len(layers)}")
    return layers[0]


def layering(module: Module) -> Findings:
    own = layer_of(module.name)
    places: set[tuple[str, int]] = set()
    for source, name, line in imports(module):
        target = engine_module(source, name)
        if target is not None:
            if layer_of(target) > own or (target == _ADVICE and own < HOST_LAYER):
                places.add((target, line))
        elif own == 0 and source.startswith("dnd5e_srd_data") and not source.startswith(_SCHEMA):
            places.add((source, line))
    return _counted(sorted(places))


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
    docstrings = _docstrings(module.tree)
    places = []
    for node in ast.walk(module.tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in docstrings:
            continue
        counted = slugs if id(node) in looked_up else named
        # A counter key or an effect id carries its slug between colons.
        places += [(part, node.lineno) for part in node.value.split(":") if part in counted]
    return _counted(places)


# -- A private name stays in its module. --


def private_imports(module: Module) -> Findings:
    return _counted(
        [
            (f"{engine_module(source, None)}.{name}", line)
            for source, name, line in imports(module)
            if name is not None
            and name.startswith("_")
            and not name.startswith("__")
            and engine_module(source, None) is not None
        ]
    )


# -- One caller builds the context of a resolution, and nobody patches it after. --

_BUILDER = "build_activity_context"
_CONTEXT_CLASS = "ActivityResolutionContext"
_CONTEXT_MODULE = "activities.context"
_ONE_BUILDER_CALL_IN = "combat.context"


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


def _replaces_a_context(node: ast.Call) -> bool:
    if called_name(node) != "replace" or not node.args:
        return False
    first = node.args[0]
    if isinstance(first, ast.Name) and first.id.endswith(("ctx", "context")):
        return True
    keywords = [keyword.arg for keyword in node.keywords]
    return bool(keywords) and all(keyword in _context_fields() for keyword in keywords)


def context_builds(module: Module) -> Findings:
    builders = local_names(module, _BUILDER)
    calls = [node for node in ast.walk(module.tree) if isinstance(node, ast.Call)]
    built = sorted(node.lineno for node in calls if called_name(node) in builders)
    if module.name == _ONE_BUILDER_CALL_IN:
        built = built[1:]
    places = [(_BUILDER, line) for line in built]
    if module.name != _CONTEXT_MODULE:
        places += [
            (f"replace({_CONTEXT_CLASS})", node.lineno)
            for node in calls
            if _replaces_a_context(node)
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
_LOADER_SOURCES = ("get_lib_loader", "BundledAssetLoader")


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
    Guard.SECOND_STORES: second_stores,
    Guard.LOADER_READS: loader_reads,
    Guard.SIZE_BUDGETS: size_budgets,
}

#: Breaches that are known and why they stand: ``(guard, module, what)``. Each is
#: also written down in the module's file; an entry goes with its breach.
KNOWN_EXCEPTIONS: dict[tuple[Guard, str, str], str] = {
    (Guard.LAYERING, "combat.area_aiming", "views"): (
        "AreaPreview is a view class that the aiming of areas builds; it is to move "
        "to combat.area_aiming, with views taking it from there"
    ),
}
