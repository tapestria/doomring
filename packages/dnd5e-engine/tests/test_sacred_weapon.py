"""Sacred Weapon (SRD 5.2 Paladin, Oath of Devotion 3): "When you take the Attack
action, you can expend one use of your Channel Divinity to imbue one Melee
weapon that you are holding with positive energy. For 10 minutes or until you
use this feature again, you add your Charisma modifier to attack rolls you make
with that weapon (minimum bonus of +1), and each time you hit with it, you cause
it to deal its normal damage type or Radiant damage."
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import AttackRolled, CastFailed, DamageApplied, EffectApplied
from dnd5e_engine.orchestrator import get_live
from tests.c20_support import act, combatant, events, pc, start

PALADIN_5: dict[str, Any] = {
    "class_slug": "paladin",
    "subclass_slug": "devotion",
    "character_level": 5,
    "strength": 16,
    "charisma": 16,
    "equipment": ["longsword", "shortbow", "mace"],
}


def _imbue(handle, weapon: str = "longsword") -> None:
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="sacred-weapon",
        weapon_id=weapon,
    )


def _attack(handle, weapon: str = "longsword", **more: Any) -> None:
    act(
        handle,
        "char:hero",
        intent_type="attack",
        target_id="mon:foe",
        weapon_id=weapon,
        **more,
    )


def _spent(live) -> int:
    counters = live.custom_counters_by_entity.get("char:hero", {})
    return counters.get("feature_use:channel-divinity-paladin", {}).get("spent", 0)


def test_the_weapon_gets_the_charisma_modifier_and_may_deal_radiant_damage() -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    _imbue(handle)
    assert _spent(live) == 1
    assert combatant(live).action_available
    assert combatant(live).bonus_action_available
    _attack(handle, damage_type="radiant")
    _attack(handle)
    first, second = events(live, AttackRolled)
    assert first.modifier == second.modifier == 3 + 3 + 3  # STR, proficiency, CHA
    assert [d.damage_type for d in events(live, DamageApplied)] == ["radiant", "slashing"]


def test_another_weapon_gets_nothing() -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    _imbue(handle)
    _attack(handle, "mace", damage_type="radiant")
    [roll] = events(live, AttackRolled)
    assert roll.modifier == 6
    assert [d.damage_type for d in events(live, DamageApplied)] == ["bludgeoning"]


def test_it_can_be_used_between_the_two_attacks_of_one_action_and_again() -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    _attack(handle)
    _imbue(handle)
    _imbue(handle, "mace")
    assert _spent(live) == 2
    [effect] = live.active_effects["char:hero"]
    assert effect.flags == {"sacred_weapon": "mace"}
    assert len(events(live, EffectApplied)) == 2


@pytest.mark.parametrize("weapon", ["shortbow", "greataxe", "unarmed-strike", None])
def test_only_a_melee_weapon_that_is_carried(weapon: str | None) -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="sacred-weapon",
        weapon_id=weapon,
    )
    [refused] = events(live, CastFailed)
    assert refused.reason == "invalid_weapon"
    assert _spent(live) == 0


def test_with_no_channel_divinity_left_it_is_refused() -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    _imbue(handle)
    _imbue(handle)
    _imbue(handle)
    [refused] = events(live, CastFailed)
    assert refused.reason == "no_uses_remaining"
    assert _spent(live) == 2


def test_the_bonus_is_at_least_one() -> None:
    handle, live = start([pc(**(PALADIN_5 | {"charisma": 8}))], seed=1)
    _imbue(handle)
    _attack(handle)
    assert events(live, AttackRolled)[0].modifier == 3 + 3 + 1


def test_it_needs_an_attack_action_still_to_be_had() -> None:
    handle, live = start([pc(**PALADIN_5)], seed=1)
    act(handle, "char:hero", intent_type="dash")
    _imbue(handle)
    [refused] = events(live, CastFailed)
    assert refused.reason == "no_attack_action"
    assert _spent(live) == 0


def test_a_host_can_ask_which_weapon_is_imbued() -> None:
    handle, _ = start([pc(**PALADIN_5)], seed=1)
    assert get_live(handle).sacred_weapons == {}
    _imbue(handle)
    assert get_live(handle).sacred_weapons == {"char:hero": "longsword"}
