"""Several casts of one spell on one creature.

SRD 5.2 Combining Spell Effects: "The effects of different spells add together while the
durations of the spells overlap. In contrast, the effects of the same spell cast multiple
times don't combine. Instead, the most potent effect [...] from those castings applies while
their durations overlap."
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import CheckSpec, CombatHandle, resolve_check
from dnd5e_engine.events import AttackRolled, EffectExpired
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectChange, EffectSource
from tests.c20_support import act, combatant, events, monster_turn, pc, start

HERO, FOE, ANA, BO = "char:hero", "mon:foe", "char:ana", "char:bo"


def _cast_by_two(spell: str, slot: int, *, seed: int = 1) -> tuple[CombatHandle, _LiveCombat]:
    """The turn of a hero on whom Ana and then Bo have cast ``spell``."""
    casters = [
        pc(
            name,
            initiative=30 - row,
            zone_id=cell_id(0, row),
            class_slug="cleric",
            character_level=5,
            wisdom=16,
            constitution=30,
            spells_known=[spell],
            spell_slots={slot: 1},
        )
        for row, name in enumerate((ANA, BO), start=1)
    ]
    handle, live = start([*casters, pc(ac=10, equipment=["longsword"])], seed=seed)
    for caster in (ANA, BO):
        act(
            handle,
            caster,
            intent_type="cast_spell",
            spell_id=spell,
            target_id=HERO,
            slot_level=slot,
        )
        if live.initiative[live.current_turn_index].entity_id == caster:
            act(handle, caster, intent_type="pass")
    assert [e.source.id for e in live.active_effects[HERO] if e.source] == [spell, spell]
    return handle, live


def _added_to_a_swing(handle: CombatHandle, live: _LiveCombat) -> int:
    act(handle, HERO, intent_type="attack", target_id=FOE, weapon_id="longsword")
    roll = events(live, AttackRolled)[-1]
    assert roll.natural is not None
    assert roll.modifier is not None
    return roll.roll_total - roll.natural - roll.modifier


def test_two_clerics_bless_adds_one_d4() -> None:
    added = {_added_to_a_swing(*_cast_by_two("bless", 1, seed=seed)) for seed in range(40)}
    assert added == {1, 2, 3, 4}


def test_what_is_left_of_two_blesses_goes_on() -> None:
    """Ana lets go of hers in the next round. Bo's is still on."""
    added = set()
    for seed in range(40):
        handle, live = _cast_by_two("bless", 1, seed=seed)
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        act(handle, ANA, intent_type="drop_concentration")
        assert [e.effect_id for e in events(live, EffectExpired)] == ["effect:blessed"]
        act(handle, ANA, intent_type="pass")
        act(handle, BO, intent_type="pass")
        added.add(_added_to_a_swing(handle, live))
    assert added == {1, 2, 3, 4}


def test_two_shields_of_faith_raise_the_armor_class_by_two() -> None:
    totals = set()
    for seed in range(60):
        handle, live = _cast_by_two("shield-of-faith", 1, seed=seed)
        act(handle, HERO, intent_type="pass")
        monster_turn(handle, target_id=HERO)
        for roll in events(live, AttackRolled):
            if roll.natural not in (1, 20):
                assert roll.is_hit == (roll.roll_total >= 12)
                totals.add(roll.roll_total)
    assert {11, 12, 13} <= totals


def test_two_hastes_double_the_speed_once() -> None:
    _, live = _cast_by_two("haste", 3)
    assert combatant(live).movement_remaining == 60


def _blessing(value: str, **fields: Any) -> ActiveEffect:
    return ActiveEffect(
        **{
            "id": "effect:blessed",
            "name": "Blessed",
            "origin": "cast:blessed:char:ana",
            "target_id": HERO,
            "changes": [ActiveEffectChange(key="save.bonus", mode="add", value=value)],
            "source": EffectSource(kind="spell", id="bless", name="Bless"),
        }
        | fields
    )


@pytest.mark.parametrize(
    ("second", "bonus"),
    [
        ({"origin": "cast:blessed:char:bo"}, 2),
        ({"id": "effect:warded", "name": "Warded"}, 4),
        ({"source": EffectSource(kind="spell", id="warding-bond", name="Warding Bond")}, 4),
        ({"source": EffectSource(kind="item", id="bless", name="Bless")}, 4),
        ({"source": EffectSource(kind="item", id="potion-of-heroism", name="Potion")}, 2),
        ({"source": None}, 4),
    ],
)
def test_a_check_outside_a_fight_counts_the_same_spell_once(
    second: dict[str, Any], bonus: int
) -> None:
    """Another effect, another spell, an item or something unnamed adds to it. A Potion of
    Heroism is "the effect of the Bless spell"."""
    result = resolve_check(
        CheckSpec(
            kind="saving_throw",
            ability="wisdom",
            ability_scores={"wisdom": 10},
            proficient_skills=(),
            proficient_saves=(),
            proficiency_bonus=2,
            active_effects=(_blessing("2"), _blessing("2", **second)),
        )
    )
    assert result.modifier == bonus
