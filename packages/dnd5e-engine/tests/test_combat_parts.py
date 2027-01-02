"""``dnd5e_engine.combat`` holds what the orchestrator stands on. Its parts stand on each
other in one order, and hosts see no difference: they log under the name they always had."""

from __future__ import annotations

import ast
import importlib
import logging
import re
from pathlib import Path

import dnd5e_engine.combat

PACKAGE = Path(dnd5e_engine.combat.__file__).parent
#: The modules in the order the package states, ``dnd5e_engine.views`` among them.
MODULES = [
    name if "." in name else f"dnd5e_engine.combat.{name}"
    for name in re.findall(r"^\d+\. ``([\w.]+)``", dnd5e_engine.combat.__doc__ or "", re.MULTILINE)
]


def _imported(module: str) -> set[str]:
    """Every module ``module`` imports from, inside functions too. A line marked ``# cycle``
    does not count: it is a call back up the order, imported inside its function, so that
    neither module needs the other while it loads."""
    file = Path(importlib.import_module(module).__file__ or "")
    source = file.read_text()
    lines = source.splitlines()
    return {
        name
        for node in ast.walk(ast.parse(source))
        if not (isinstance(node, ast.ImportFrom) and lines[node.lineno - 1].endswith("# cycle"))
        for name in (
            [node.module or "", *(f"{node.module}.{alias.name}" for alias in node.names)]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }


def test_the_package_names_all_its_parts() -> None:
    parts = {f"dnd5e_engine.combat.{p.stem}" for p in PACKAGE.glob("*.py") if p.stem != "__init__"}
    assert sorted(MODULES) == sorted(parts | {"dnd5e_engine.views"})


def test_a_part_imports_only_the_ones_before_it() -> None:
    wrong = {
        module: later
        for i, module in enumerate(MODULES)
        if (later := _imported(module) & {"dnd5e_engine.orchestrator", *MODULES[i:]})
    }
    assert wrong == {}


def test_the_views_import_nothing_of_the_orchestrator() -> None:
    assert "dnd5e_engine.orchestrator" not in _imported("dnd5e_engine.views")


def test_every_part_logs_as_the_orchestrator() -> None:
    names = {
        logger.name
        for module in MODULES
        for logger in vars(importlib.import_module(module)).values()
        if isinstance(logger, logging.Logger)
    }
    assert names == {"dnd5e_engine.orchestrator"}
