"""The engine's modules as syntax trees."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path

PACKAGE = "dnd5e_engine"
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / PACKAGE


@dataclass(frozen=True)
class Module:
    """A module by its dotted name below the package, such as ``combat.roster``
    or ``activities.__init__``."""

    name: str
    text: str
    tree: ast.Module

    @property
    def package(self) -> tuple[str, ...]:
        """The parts of the package a relative import starts from."""
        return tuple(self.name.split(".")[:-1])


def parse_module(name: str, text: str) -> Module:
    return Module(name, text, ast.parse(text))


@cache
def engine_modules() -> dict[str, Module]:
    modules = {}
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        name = ".".join(path.relative_to(SOURCE_ROOT).with_suffix("").parts)
        modules[name] = parse_module(name, path.read_text(encoding="utf-8"))
    return modules


class Runs(StrEnum):
    """When an import statement runs."""

    LOADING = "as the module loads"
    CALLED = "inside a function"
    NEVER = "for the type checker"


@dataclass(frozen=True)
class Import:
    """One imported name; ``source`` is written absolute, and ``name`` is None
    for a plain ``import``."""

    source: str
    name: str | None
    bound_as: str
    line: int
    runs: Runs


_TYPES_ONLY = ("TYPE_CHECKING", "typing.TYPE_CHECKING")


def _statements(node: ast.AST, runs: Runs) -> Iterator[tuple[ast.Import | ast.ImportFrom, Runs]]:
    if isinstance(node, ast.Import | ast.ImportFrom):
        yield node, runs
    elif isinstance(node, ast.If) and ast.unparse(node.test) in _TYPES_ONLY:
        for child in node.body:
            yield from _statements(child, Runs.NEVER)
        for child in node.orelse:
            yield from _statements(child, runs)
    else:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            runs = Runs.CALLED
        for child in ast.iter_child_nodes(node):
            yield from _statements(child, runs)


@cache
def _imports_of(tree: ast.Module, package: tuple[str, ...]) -> tuple[Import, ...]:
    found = []
    for node, runs in _statements(tree, Runs.LOADING):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound_as = alias.asname or alias.name
                found.append(Import(alias.name, None, bound_as, node.lineno, runs))
            continue
        source = node.module or ""
        if node.level:
            base = (PACKAGE, *package[: len(package) - node.level + 1])
            source = ".".join((*base, source) if source else base)
        for alias in node.names:
            bound_as = alias.asname or alias.name
            found.append(Import(source, alias.name, bound_as, node.lineno, runs))
    return tuple(found)


def imports(module: Module) -> tuple[Import, ...]:
    """Every import, wherever it stands."""
    return _imports_of(module.tree, module.package)


def engine_module(source: str, name: str | None) -> str | None:
    """The engine module an import reaches, or None for one from outside."""
    if source != PACKAGE and not source.startswith(f"{PACKAGE}."):
        return None
    modules = engine_modules()
    parts = source.split(".")[1:]
    for candidate in ([*parts, name] if name else [], parts):
        dotted = ".".join(candidate)
        if dotted in modules:
            return dotted
        if f"{dotted}.__init__" in modules:
            return f"{dotted}.__init__"
    return ".".join(parts) or "__init__"


def is_a_module(imported: Import) -> bool:
    """Whether an import binds an engine module and not a name out of one."""
    target = engine_module(imported.source, imported.name)
    if target is None:
        return False
    return imported.name is None or target != engine_module(imported.source, None)


def imported_thing(imported: Import) -> str:
    """What an import takes: ``views.AreaPreview``, or ``views`` for all of it."""
    target = engine_module(imported.source, imported.name) or imported.source
    if imported.name is None or is_a_module(imported):
        return target
    return f"{target}.{imported.name}"


def local_names(module: Module, wanted: str) -> set[str]:
    """``wanted`` and every name the module imports it as."""
    return {wanted, *(each.bound_as for each in imports(module) if each.name == wanted)}


def called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None
