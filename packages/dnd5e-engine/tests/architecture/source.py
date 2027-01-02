"""The engine's modules as syntax trees."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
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


def imports(module: Module) -> Iterator[tuple[str, str | None, int]]:
    """Every import, wherever it stands, as ``(source, name, line)`` with the
    source written absolute; ``name`` is None for a plain ``import``."""
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None, node.lineno
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                base = (PACKAGE, *module.package[: len(module.package) - node.level + 1])
                source = ".".join((*base, source) if source else base)
            for alias in node.names:
                yield source, alias.name, node.lineno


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


def local_names(module: Module, wanted: str) -> set[str]:
    """``wanted`` and every name the module imports it as."""
    renamed = {
        alias.asname
        for node in ast.walk(module.tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == wanted and alias.asname
    }
    return {wanted, *renamed}


def called_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None
