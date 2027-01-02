"""The closed sets of an act, and where its types may sit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

from dnd5e_engine import events
from dnd5e_engine.activities.output import ActOutput, ProcKind
from dnd5e_engine.combat.act import (
    PATH_DIFFERENCES,
    Difference,
    RefusalReason,
    ResolutionPath,
    SimpleKind,
    TurnMark,
)
from dnd5e_engine.combat.intents import IntentRejectedError
from dnd5e_engine.events import IntentType
from dnd5e_engine.types.combat import Combatant
from tests.architecture.guards import LAYERS, layer_of
from tests.architecture.source import engine_module, engine_modules, imports

_SNAPSHOT = Path(__file__).parent / "snapshots" / "surface.json"


def test_refusal_reasons_are_the_reasons_of_the_seam() -> None:
    literals = [IntentRejectedError.RejectionReason] + [
        event.model_fields["reason"].annotation
        for event in (events.CastFailed, events.AttackFailed, events.MoveFailed)
    ]
    of_the_code = {reason for literal in literals for reason in get_args(literal)}
    of_the_snapshot = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))["refusal_reason_strings"]
    assert {reason.value for reason in RefusalReason} == of_the_code == set(of_the_snapshot)
    assert [reason.name for reason in RefusalReason] == [r.value.upper() for r in RefusalReason]


def test_the_intents_that_resolve_no_activity() -> None:
    with_activities = {"attack", "cast_spell", "use_item", "use_feature"}
    assert {kind.value for kind in SimpleKind} == set(get_args(IntentType)) - with_activities


def test_a_turn_mark_names_a_field_of_the_combatant() -> None:
    assert {mark.value for mark in TurnMark} <= set(Combatant.model_fields)


def test_every_path_has_a_row_and_every_difference_a_path() -> None:
    assert set(PATH_DIFFERENCES) == set(ResolutionPath)
    assert set().union(*PATH_DIFFERENCES.values()) == set(Difference)


def test_the_output_of_an_act_starts_empty_and_shares_nothing() -> None:
    first, second = ActOutput(), ActOutput()
    first.spent.add("strike")
    first.carried.duplicates["a"] = 1
    assert second == ActOutput()
    assert get_args(ProcKind) == ("vex", "sap", "slow", "push", "cleave", "studied-attacks")


def test_the_resolvers_output_imports_nothing_above_them() -> None:
    reached = [
        target
        for each in imports(engine_modules()["activities.output"])
        if (target := engine_module(each.source, each.name)) is not None
    ]
    assert reached
    assert [t for t in reached if layer_of(t) > LAYERS["activities.*"]] == []
