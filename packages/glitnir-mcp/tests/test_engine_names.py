"""Glitnir takes from the engine only what the engine declares for its hosts."""

import ast
import importlib
from pathlib import Path

import glitnir_mcp


def test_every_engine_name_is_declared_by_its_module() -> None:
    undeclared = set()
    for file in Path(glitnir_mcp.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("dnd5e_engine"):
                declared = getattr(importlib.import_module(str(node.module)), "__all__", ())
                undeclared |= {
                    f"{node.module}.{name.name}" for name in node.names if name.name not in declared
                }
    assert undeclared == set()
