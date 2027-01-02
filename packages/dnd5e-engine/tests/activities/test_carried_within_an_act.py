"""What the first part of an act uses up is gone for the next: each test plays two parts
on one ``ActOutput``."""

from __future__ import annotations

import random
from typing import Any

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader
from dnd5e_srd_data.schema.common import AttackActivity, AttackDamageBlock, RangeBlock

from dnd5e_engine.activities.attack import resolve_attack
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.mastery import apply_mastery_on_hit
from dnd5e_engine.activities.output import ActOutput, Carried
from dnd5e_engine.activities.save_primitive import roll_save
from dnd5e_engine.events import AttackRolled, CombatEvent, LegendaryResistanceUsed, SaveRolled
from dnd5e_engine.types.combat import Combatant

_HERO, _FOE = "char:hero", "mon:foe"


def _creature(entity_id: str) -> Combatant:
    return Combatant(
        entity_id=entity_id,
        entity_type="Monster" if entity_id == _FOE else "Character",
        name=entity_id,
        initiative=1,
        hp_current=50,
        hp_max=50,
    )


def _context(**fields: Any) -> tuple[ActivityResolutionContext, list[CombatEvent]]:
    told: list[CombatEvent] = []
    context = ActivityResolutionContext(
        rng=random.Random(1),
        caster=_creature(_HERO),
        targets=[_creature(_FOE), _creature(_FOE)],
        event_emitter=told.append,
        caster_abilities=dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 10),
        **fields,
    )
    return context, told


@pytest.mark.parametrize(
    ("carried", "sapped", "cause"),
    [
        (Carried(target_help_advantage={_FOE: True}), False, "Help"),
        (Carried(attacker_vex_advantage={_FOE: "Vex"}), False, "Vex"),
        (Carried(), True, "Sap"),
    ],
)
def test_only_the_first_of_two_rays_has_it(carried: Carried, sapped: bool, cause: str) -> None:
    """Help: "the next attack roll"; Vex: "your next attack roll"; Sap: "its next attack
    roll"."""
    ray = AttackActivity(
        name="Ray", range=RangeBlock(units="ft", value="60"), damage=AttackDamageBlock()
    )
    context, told = _context(attacker_sapped=sapped)
    resolve_attack(ray, context, ActOutput(carried=carried))
    assert [e.causes for e in told if isinstance(e, AttackRolled)] == [[cause], []]


def _resisting(armed: int, left: int) -> ActOutput:
    return ActOutput(
        carried=Carried(
            legendary_resistance_armed={_FOE: armed},
            legendary_resistances_remaining_by_entity={_FOE: left},
        )
    )


@pytest.mark.parametrize(("armed", "left"), [(1, 2), (2, 1)])
def test_a_second_failed_save_needs_a_second_legendary_resistance(armed: int, left: int) -> None:
    """One use declared and two left of the day's, or two declared and one left."""
    context, _ = _context()
    out = _resisting(armed, left)
    saves = [roll_save(context, out, target, "wis", dc=99) for target in context.targets]
    assert [save.succeeded for save in saves] == [True, False]
    assert [save.legendary_resistance_remaining for save in saves] == [left - 1, None]


def test_the_save_of_topple_takes_from_the_same_legendary_resistances() -> None:
    maul = BundledAssetLoader().get_weapon("maul")
    assert maul is not None
    context, told = _context(passive_save_modifiers={_FOE: {"con": -50}})
    out = _resisting(1, 2)
    for target in context.targets:
        apply_mastery_on_hit(maul, context, out, target, "str")
    assert [e.succeeded for e in told if isinstance(e, SaveRolled)] == [True, False]
    assert [e.uses_remaining for e in told if isinstance(e, LegendaryResistanceUsed)] == [1]
