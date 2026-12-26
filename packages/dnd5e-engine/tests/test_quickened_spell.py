"""Quickened Spell (SRD 5.2 Sorcerer Metamagic): "When you cast a spell that has
a casting time of an action, you can spend 2 Sorcery Points to change the casting
time to a Bonus Action for this casting. You can't modify a spell in this way if
you've already cast a level 1+ spell on the current turn, nor can you cast a
level 1+ spell on this turn after modifying a spell in this way."
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import AttackRolled, CastFailed, IntentSubmitted, SpellCast
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

SORCERER_5: dict[str, Any] = {
    "class_slug": "sorcerer",
    "character_level": 5,
    "charisma": 16,
    "chosen_features": ["quickened-spell"],
    "spell_slots": {1: 4, 2: 3, 3: 2},
    "spells_known": ["magic-missile", "fire-bolt", "shield", "misty-step"],
}


def _cast(handle, spell_id: str, *, quickened: bool = False, **more: Any) -> None:
    rider = {"feature_id": "quickened-spell"} if quickened else {}
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id=spell_id,
        target_id="mon:foe",
        **rider,
        **more,
    )


def _spent(live) -> int:
    counters = live.custom_counters_by_entity.get("char:hero", {})
    return counters.get("feature_use:font-of-magic", {}).get("spent", 0)


def _refusals(live) -> list[str]:
    return [e.reason for e in events(live, CastFailed)]


def _hero(**more: Any):
    return start([pc(**(SORCERER_5 | more))], seed=1)


def test_an_action_spell_is_cast_with_the_bonus_action_for_two_points() -> None:
    handle, live = _hero()
    _cast(handle, "magic-missile", quickened=True, slot_level=1)
    hero = combatant(live)
    assert (hero.bonus_action_available, hero.action_available) == (False, True)
    assert _spent(live) == 2
    assert [e.spell_id for e in events(live, SpellCast)] == ["magic-missile"]
    assert events(live, IntentSubmitted)[0].feature_id == "quickened-spell"
    # The Action is left for a cantrip, and for no level 1+ spell.
    _cast(handle, "magic-missile", slot_level=1)
    assert _refusals(live) == ["quickened_this_turn"]
    assert live.spell_slots_by_entity["char:hero"][1] == 3
    _cast(handle, "fire-bolt")
    assert [e.spell_id for e in events(live, SpellCast)][-1] == "fire-bolt"


def test_the_next_turn_is_free_of_it() -> None:
    handle, live = _hero()
    _cast(handle, "fire-bolt", quickened=True)
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert not combatant(live).quickened_this_turn


def test_a_quickened_cantrip_rules_out_a_level_one_spell_too() -> None:
    handle, live = _hero()
    _cast(handle, "fire-bolt", quickened=True)
    _cast(handle, "magic-missile", slot_level=1)
    assert _refusals(live) == ["quickened_this_turn"]


def test_not_after_a_level_one_spell() -> None:
    """Misty Step is cast with the Bonus Action, which leaves the turn open."""
    handle, live = _hero()
    act(
        handle,
        "char:hero",
        intent_type="cast_spell",
        spell_id="misty-step",
        slot_level=2,
        target_zone_id="2,2",
    )
    _cast(handle, "magic-missile", quickened=True, slot_level=1)
    assert _refusals(live) == ["leveled_spell_cast"]
    assert _spent(live) == 0


def test_only_a_spell_that_takes_an_action() -> None:
    handle, live = _hero()
    _cast(handle, "misty-step", quickened=True, slot_level=2)
    assert _refusals(live) == ["not_an_action_spell"]
    assert _spent(live) == 0
    assert combatant(live).bonus_action_available


def test_with_too_few_sorcery_points() -> None:
    handle, live = _hero()
    live.custom_counters_by_entity.setdefault("char:hero", {})["feature_use:font-of-magic"] = {
        "spent": 4
    }
    _cast(handle, "magic-missile", quickened=True, slot_level=1)
    assert _refusals(live) == ["no_uses_remaining"]
    assert combatant(live).bonus_action_available
    assert live.spell_slots_by_entity["char:hero"][1] == 4


def test_who_lacks_the_feature() -> None:
    handle, live = _hero(chosen_features=[])
    _cast(handle, "fire-bolt", quickened=True)
    assert _refusals(live) == ["feature_not_granted"]


@pytest.mark.parametrize("item", ["wand-of-fireballs", "wand-of-magic-missiles"])
def test_an_item_casts_no_level_one_spell_after_it(item: str) -> None:
    handle, live = _hero(attuned_items=(item,))
    _cast(handle, "fire-bolt", quickened=True)
    act(handle, "char:hero", intent_type="use_item", item_id=item, target_id="mon:foe")
    assert _refusals(live) == ["quickened_this_turn"]
    assert combatant(live).action_available


def test_no_reaction_spell_after_it_in_the_same_turn() -> None:
    offers: list[object] = []
    handle, live = start(
        [pc(**SORCERER_5)],
        seed=1,
        encounter=[foe(attack_bonus=10, damage_dice="1d4", damage_type="bludgeoning")],
        choose_reaction=lambda offer: not offers.append(offer),
    )
    _cast(handle, "fire-bolt", quickened=True)
    act(handle, "char:hero", intent_type="move", target_zone_id="0,3")
    [attack] = [e for e in events(live, AttackRolled) if e.is_opportunity_attack]
    assert attack.is_hit
    assert offers == []
