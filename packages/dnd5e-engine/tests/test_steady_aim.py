"""Steady Aim (SRD 5.2 Rogue 3): "As a Bonus Action, you give yourself Advantage
on your next attack roll on the current turn. You can use this feature only if
you haven't moved during this turn, and after you use it, your Speed is 0 until
the end of the current turn."
"""

from __future__ import annotations

from typing import Any

from dnd5e_engine.events import AttackRolled, CastFailed, DamageApplied
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

ROGUE_3: dict[str, Any] = {
    "class_slug": "rogue",
    "character_level": 3,
    "dexterity": 16,
    "equipment": ["shortbow"],
}


def _aim(handle) -> None:
    act(handle, "char:hero", intent_type="use_feature", feature_id="steady-aim")


def _shoot(handle) -> None:
    act(handle, "char:hero", intent_type="attack", target_id="mon:foe", weapon_id="shortbow")


def _far_foe():
    return foe(zone_id=cell_id(6, 0))


def test_the_next_attack_roll_has_advantage_and_sneak_attack() -> None:
    handle, live = start([pc(**ROGUE_3)], seed=2, encounter=[_far_foe()])
    _aim(handle)
    hero = combatant(live)
    assert (hero.movement_remaining, hero.bonus_action_available, hero.action_available) == (
        0,
        False,
        True,
    )
    _shoot(handle)
    [roll] = events(live, AttackRolled)
    assert (roll.advantage, roll.causes) == ("advantage", ["Steady Aim"])
    assert any(d.sneak_attack for d in events(live, DamageApplied)) is roll.is_hit
    # The turn is over: the next one starts with the whole Speed and no Advantage.
    monster_turn(handle)
    assert combatant(live).movement_remaining == 30
    _shoot(handle)
    assert events(live, AttackRolled)[-1].advantage == "normal"


def test_no_movement_for_the_rest_of_the_turn() -> None:
    handle, live = start([pc(**ROGUE_3)], seed=2, encounter=[_far_foe()])
    _aim(handle)
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 1))
    assert live.actor_zone["char:hero"] == cell_id(0, 0)


def test_after_moving_it_is_refused_with_nothing_spent() -> None:
    handle, live = start([pc(**ROGUE_3)], seed=2, encounter=[_far_foe()])
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 1))
    _aim(handle)
    [refused] = events(live, CastFailed)
    assert refused.reason == "already_moved"
    hero = combatant(live)
    assert (hero.bonus_action_available, hero.movement_remaining, hero.steady_aim) == (
        True,
        25,
        False,
    )
