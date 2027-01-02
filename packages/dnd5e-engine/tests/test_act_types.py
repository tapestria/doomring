"""The closed sets of an act, and what its types can carry."""

from __future__ import annotations

import json
import re
from dataclasses import fields
from pathlib import Path
from typing import get_args

from dnd5e_engine import events
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.output import ActOutput
from dnd5e_engine.combat.act import (
    PATH_DIFFERENCES,
    Choices,
    Difference,
    RefusalReason,
    ResolutionPath,
    SimpleKind,
    TurnMark,
)
from dnd5e_engine.combat.intents import IntentRejectedError, PlayerIntent
from dnd5e_engine.events import IntentType
from dnd5e_engine.types.combat import Combatant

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


def test_an_act_has_a_place_for_each_field_of_an_intent() -> None:
    of_the_source = {"spell_id", "slot_level", "item_id", "feature_id", "activity_id"}
    of_the_source |= {"stat_block_action_id"}
    of_the_targets = {"target_id", "target_ids", "target_zone_id", "direction"}
    of_the_targets |= {"excluded_target_ids", "willing_target_ids"}
    of_the_cost = {"use_bonus_action"}
    of_a_simple_act = {"reaction_trigger", "shove_push", "defenses"}
    chosen = {field.name for field in fields(Choices)} - {"rider"}
    elsewhere = of_the_source | of_the_targets | of_the_cost | of_a_simple_act
    assert chosen.isdisjoint(elsewhere)
    assert chosen | elsewhere | {"intent_type"} == set(PlayerIntent.model_fields)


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


def test_a_context_cannot_be_changed() -> None:
    assert ActivityResolutionContext.__dataclass_params__.frozen  # type: ignore[attr-defined]
    annotations = ActivityResolutionContext.__annotations__
    mutable = [
        name for name, said in annotations.items() if re.search(r"\b(dict|list|set)\b", said)
    ]
    assert mutable == []
