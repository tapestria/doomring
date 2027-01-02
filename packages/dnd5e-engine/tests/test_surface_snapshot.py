"""What a host can see of the engine, and what hosts import of it.

``snapshots/surface.json`` is recorded from the code: every module that declares
``__all__``, the fields of its public models, the values of its public literals and
enums, the refusal reasons and the event types. A change to any of them is deliberate
only when the same commit records the snapshot again::

    uv run python tests/test_surface_snapshot.py

``snapshots/host_imports.json`` is written by hand, from the source of two hosts: the
names each one imports, the paths one patches by text, and the names it still imports
that no longer exist.
"""

import ast
import dataclasses
import importlib
import json
import pkgutil
import sys
import typing
from collections.abc import Iterator
from enum import Enum
from pathlib import Path

import pytest
from pydantic import BaseModel

import dnd5e_engine
from dnd5e_engine import events
from dnd5e_engine.orchestrator import IntentRejectedError

SNAPSHOTS = Path(__file__).parent / "snapshots"
SURFACE = SNAPSHOTS / "surface.json"
HOSTS: dict[str, dict] = json.loads((SNAPSHOTS / "host_imports.json").read_text())
RECORD = "uv run python tests/test_surface_snapshot.py"


def _public_modules() -> dict[str, list[str]]:
    names = ["dnd5e_engine"] + [
        info.name
        for info in pkgutil.walk_packages(dnd5e_engine.__path__, "dnd5e_engine.")
        if not any(part.startswith("_") for part in info.name.split("."))
    ]
    modules = {name: importlib.import_module(name) for name in names}
    return {
        name: sorted(module.__all__)
        for name, module in modules.items()
        if hasattr(module, "__all__")
    }


def _literal_values(annotation: object) -> set[str]:
    """Every literal or engine enum value that ``annotation`` admits, at any depth."""
    if isinstance(annotation, typing.TypeAliasType):
        return _literal_values(annotation.__value__)
    if typing.get_origin(annotation) is typing.Literal:
        return {str(getattr(v, "value", v)) for v in typing.get_args(annotation)}
    if isinstance(annotation, type):
        if issubclass(annotation, Enum) and annotation.__module__.startswith("dnd5e_engine"):
            return {str(member.value) for member in annotation}
        return set()
    return set().union(*map(_literal_values, typing.get_args(annotation)))


def _type_checking_names(module_name: str) -> dict[str, object]:
    """What the module imports for its annotations only, which a run never binds."""
    source = Path(str(sys.modules[module_name].__file__)).read_text()
    return {
        alias.asname or alias.name: getattr(importlib.import_module(node.module), alias.name)
        for block in ast.parse(source).body
        if isinstance(block, ast.If) and ast.unparse(block.test).endswith("TYPE_CHECKING")
        for node in block.body
        if isinstance(node, ast.ImportFrom) and node.module and not node.level
        for alias in node.names
    }


def _hints(cls: type) -> dict[str, object]:
    return typing.get_type_hints(cls, localns=_type_checking_names(cls.__module__))


def _field_annotations(cls: type) -> dict[str, object] | None:
    """The fields of a model, or ``None`` for a class that is not one."""
    if issubclass(cls, BaseModel):
        return {name: field.annotation for name, field in cls.model_fields.items()} | {
            name: field.return_type for name, field in cls.model_computed_fields.items()
        }
    if dataclasses.is_dataclass(cls):
        hints = _hints(cls)
        return {f.name: hints[f.name] for f in dataclasses.fields(cls)}
    if typing.is_typeddict(cls) or (issubclass(cls, tuple) and hasattr(cls, "_fields")):
        return _hints(cls)
    return None


def _refusal_reasons() -> dict[str, list[str]]:
    annotations = {
        "IntentRejectedError": IntentRejectedError.RejectionReason,
        "CastFailed": events.CastFailed.model_fields["reason"].annotation,
        "AttackFailed": events.AttackFailed.model_fields["reason"].annotation,
        "MoveFailed": events.MoveFailed.model_fields["reason"].annotation,
    }
    return {name: sorted(_literal_values(a)) for name, a in annotations.items()}


def surface() -> dict:
    modules = _public_modules()
    models: dict[str, dict[str, list[str] | None]] = {}
    literals: dict[str, object] = {}
    for module_name, names in modules.items():
        module = importlib.import_module(module_name)
        for name in names:
            value = getattr(module, name)
            if isinstance(value, type) and value.__module__.startswith("dnd5e_engine"):
                # Keyed by where the class is defined, so a re-export adds no second entry.
                key = f"{value.__module__}.{value.__qualname__}"
                if issubclass(value, Enum):
                    literals[key] = {m.name: m.value for m in value}
                elif (fields := _field_annotations(value)) is not None:
                    models[key] = {
                        field: sorted(_literal_values(annotation)) or None
                        for field, annotation in fields.items()
                        if not field.startswith("_")
                    }
            elif not isinstance(value, type) and (values := _literal_values(value)):
                literals[f"{module_name}.{name}"] = sorted(values)
    reasons = _refusal_reasons()
    return {
        "modules": modules,
        "models": models,
        "literals": literals,
        "refusal_reasons": reasons,
        "refusal_reason_strings": sorted(set().union(*reasons.values())),
        "event_types": sorted(
            value
            for cls in events.ALL_COMBAT_EVENT_TYPES
            for value in _literal_values(cls.model_fields["type"].annotation)
        ),
    }


def _lines(node: object, path: str = "") -> Iterator[str]:
    """One line per leaf, so that a difference names what moved and where."""
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from _lines(value, f"{path} / {key}" if path else key)
    elif isinstance(node, list) and node:
        for item in node:
            yield f"{path} = {item}"
    else:
        yield f"{path} = {node}" if node is not None else path


def _record() -> None:
    SURFACE.write_text(json.dumps(surface(), indent=1, sort_keys=True) + "\n")


def test_the_surface_equals_the_snapshot() -> None:
    recorded = set(_lines(json.loads(SURFACE.read_text())))
    now = set(_lines(surface()))
    difference = [f"- {line}" for line in sorted(recorded - now)]
    difference += [f"+ {line}" for line in sorted(now - recorded)]
    if difference:
        pytest.fail(
            "The public surface differs from tests/snapshots/surface.json "
            "(- recorded, + now):\n"
            + "\n".join(difference)
            + f"\nIf the change is meant, record it from packages/dnd5e-engine:\n    {RECORD}",
            pytrace=False,
        )


def _resolves(dotted: str) -> bool:
    try:
        pkgutil.resolve_name(dotted)
    except (ImportError, AttributeError):
        return False
    return True


def _imported(host: str, package: str) -> list[str]:
    return [
        dotted
        for module, names in HOSTS[host]["imports"].items()
        if module.split(".")[0] == package
        for dotted in [module, *(f"{module}.{name}" for name in names)]
    ]


# The bridge is not a dependency of the engine, so an environment with the engine alone
# reports its case as skipped.
@pytest.mark.parametrize("package", ["dnd5e_engine", "dnd5e_srd_data", "nat20_bridge"])
@pytest.mark.parametrize("host", sorted(HOSTS))
def test_every_name_a_host_imports_exists(host: str, package: str) -> None:
    pytest.importorskip(package)
    wanted = _imported(host, package)
    wanted += [p for p in HOSTS[host].get("patched_by_text", []) if p.split(".")[0] == package]
    missing = [dotted for dotted in wanted if not _resolves(dotted)]
    assert missing == [], f"{host} imports or patches names that are gone: {missing}"


@pytest.mark.parametrize("host", sorted(HOSTS))
def test_names_listed_as_already_gone_are_gone(host: str) -> None:
    back = [dotted for dotted in HOSTS[host].get("already_gone", []) if _resolves(dotted)]
    assert back == [], f"{host}: these exist, so move them to its imports: {back}"


if __name__ == "__main__":
    _record()
