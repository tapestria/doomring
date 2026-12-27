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
PARTS = re.findall(r"^\d+\. ``(\w+)``$", dnd5e_engine.combat.__doc__ or "", re.MULTILINE)


def _imported(file: Path) -> set[str]:
    """Every module ``file`` imports from, inside functions too."""
    tree = ast.walk(ast.parse(file.read_text()))
    return {
        name
        for node in tree
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }


def test_the_package_names_all_its_parts() -> None:
    assert sorted(PARTS) == sorted(p.stem for p in PACKAGE.glob("*.py") if p.stem != "__init__")


def test_a_part_imports_only_the_ones_before_it() -> None:
    wrong = {
        part: later
        for i, part in enumerate(PARTS)
        if (
            later := _imported(PACKAGE / f"{part}.py")
            & {"dnd5e_engine.orchestrator", *(f"dnd5e_engine.combat.{p}" for p in PARTS[i:])}
        )
    }
    assert wrong == {}


def test_the_views_import_nothing_of_the_orchestrator() -> None:
    assert "dnd5e_engine.orchestrator" not in _imported(PACKAGE.parent / "views.py")


def test_every_part_logs_as_the_orchestrator() -> None:
    names = {
        logger.name
        for part in PARTS
        for logger in vars(importlib.import_module(f"dnd5e_engine.combat.{part}")).values()
        if isinstance(logger, logging.Logger)
    }
    assert names == {"dnd5e_engine.orchestrator"}
