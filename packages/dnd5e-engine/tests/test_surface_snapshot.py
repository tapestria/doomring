"""What a host can see of the engine, and what hosts import of it.

``snapshots/surface.json`` is recorded from the code: every module that declares
``__all__``, the fields of its public models (whether each is required, whether it admits
``None``, and the literal values it admits), the other public attributes of its public
classes, the values of its public literals and enums, the refusal reasons and the event
types. A change to any of them is deliberate only when the same commit records the
snapshot again::

    uv run python tests/test_surface_snapshot.py

It does not pin signatures, default values, the values of constants, or any other part of
a field's type: ``int`` may become ``str`` unseen. Of a private class that a module exports
under a public name, and of the state of a running fight, it pins that name alone: what
they hold stays private.

``snapshots/host_imports.json`` is written by hand, from the source of two hosts: the
names each one imports, the paths one patches by text, and the names it still imports
that no longer exist.
"""

import ast
import dataclasses
import importlib
import inspect
import json
import pkgutil
import sys
import textwrap
import types
import typing
from collections.abc import Iterator
from enum import Enum
from pathlib import Path

import pytest
from pydantic import BaseModel

import dnd5e_engine
from dnd5e_engine import IntentRejectedError, events
from dnd5e_engine.testing import LiveCombat, Summon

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


def _admits_none(annotation: object) -> bool:
    if isinstance(annotation, typing.TypeAliasType):
        return _admits_none(annotation.__value__)
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return any(map(_admits_none, typing.get_args(annotation)))
    return annotation in (None, types.NoneType)


class _Field(typing.NamedTuple):
    annotation: object
    required: bool


def _fields(cls: type) -> dict[str, _Field]:
    """The fields of a model; none for a class that is not one."""
    annotations: dict[str, object]
    if issubclass(cls, BaseModel):
        annotations = {name: field.annotation for name, field in cls.model_fields.items()}
        required = {name for name, field in cls.model_fields.items() if field.is_required()}
    elif dataclasses.is_dataclass(cls):
        hints = _hints(cls)
        annotations = {f.name: hints[f.name] for f in dataclasses.fields(cls)}
        required = {
            f.name
            for f in dataclasses.fields(cls)
            if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
        }
    elif typing.is_typeddict(cls):
        annotations = _hints(cls)
        required = set(cls.__required_keys__)
    elif issubclass(cls, tuple) and hasattr(cls, "_fields"):
        annotations = _hints(cls)
        required = annotations.keys() - cls._field_defaults.keys()
    else:
        return {}
    return {
        name: _Field(annotation, name in required)
        for name, annotation in annotations.items()
        if not name.startswith("_")
    }


def _assigned_on_self(cls: type) -> set[str]:
    """What the methods of ``cls`` set on the instance, which the class itself never lists."""
    return {
        node.attr
        for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(cls))))
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Store)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    }


def _members(cls: type) -> list[str]:
    """Methods, properties and attributes that the engine gives ``cls``, bases included."""
    own = [base for base in cls.__mro__ if base.__module__.startswith("dnd5e_engine")]
    names = set().union(*(vars(base).keys() | _assigned_on_self(base) for base in own))
    names -= _fields(cls).keys() | {"model_config"}
    if issubclass(cls, Enum):
        names -= cls.__members__.keys()
    return sorted(name for name in names if not name.startswith("_"))


def _refusal_reasons() -> dict[str, list[str]]:
    annotations = {
        "IntentRejectedError": IntentRejectedError.RejectionReason,
        "CastFailed": events.CastFailed.model_fields["reason"].annotation,
        "AttackFailed": events.AttackFailed.model_fields["reason"].annotation,
        "MoveFailed": events.MoveFailed.model_fields["reason"].annotation,
    }
    return {name: sorted(_literal_values(a)) for name, a in annotations.items()}


def _public_objects(modules: dict[str, list[str]]) -> dict[str, object]:
    """Every exported object under its bare name.

    The modules that export a name are pinned on their own, so moving a class or exporting
    it once more changes no line about its fields. That needs one meaning per name.
    """
    objects: dict[str, object] = {}
    for module_name, names in modules.items():
        for name in names:
            value = getattr(importlib.import_module(module_name), name)
            if objects.setdefault(name, value) is not value:
                raise ValueError(f"two public objects are called {name}")
    return objects


def surface() -> dict:
    modules = _public_modules()
    fields: dict[str, dict[str, str]] = {}
    field_values: dict[str, dict[str, list[str]]] = {}
    members: dict[str, list[str]] = {}
    literals: dict[str, object] = {}
    for name, value in _public_objects(modules).items():
        if not isinstance(value, type):
            if values := _literal_values(value):
                literals[name] = sorted(values)
        elif value.__module__.startswith("dnd5e_engine") and not (
            value.__name__.startswith("_") or value in (LiveCombat, Summon)
        ):
            if issubclass(value, Enum):
                literals[name] = {m.name: m.value for m in value}
            if found := _fields(value):
                fields[name] = {
                    key: ("required" if field.required else "optional")
                    + (" or None" if _admits_none(field.annotation) else "")
                    for key, field in found.items()
                }
                field_values[name] = {
                    key: sorted(values)
                    for key, field in found.items()
                    if (values := _literal_values(field.annotation))
                }
            if names := _members(value):
                members[name] = names
    reasons = _refusal_reasons()
    return {
        "modules": modules,
        "fields": fields,
        "field_values": {name: values for name, values in field_values.items() if values},
        "members": members,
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
