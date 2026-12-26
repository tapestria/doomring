"""Stunning Strike (SRD 5.2 Monk 5): "Once per turn when you hit a creature with a
Monk weapon or an Unarmed Strike, you can expend 1 Focus Point to attempt a
stunning strike. The target must make a Constitution saving throw. On a failed
save, the target has the Stunned condition until the start of your next turn. On
a successful save, the target's Speed is halved until the start of your next
turn, and the next attack roll made against the target before then has
Advantage."
"""

from __future__ import annotations

from typing import Any

from dnd5e_engine.events import AttackRolled, CastFailed, EffectApplied, SaveRolled
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

MONK_5: dict[str, Any] = {
    "class_slug": "monk",
    "character_level": 5,
    "dexterity": 16,
    "wisdom": 16,
    "equipment": ["shortsword", "greatclub", "longsword"],
}


def _hit(handle, weapon: str = "unarmed-strike") -> None:
    act(handle, "char:hero", intent_type="attack", target_id="mon:foe", weapon_id=weapon)


def _stun(handle) -> None:
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="stunning-strike",
        target_id="mon:foe",
    )


def _spent(live) -> int:
    counters = live.custom_counters_by_entity.get("char:hero", {})
    return counters.get("feature_use:monks-focus", {}).get("spent", 0)


def _stunned_foe(*, saves: bool):
    """A fight whose first Stunning Strike the foe saves against, or doesn't."""
    for seed in range(1, 200):
        handle, live = start([pc(**MONK_5)], seed=seed, encounter=[foe()])
        _hit(handle)
        _stun(handle)
        if [save.succeeded for save in events(live, SaveRolled)] == [saves]:
            return handle, live
    raise AssertionError("no seed gives that save")


def _foe(live):
    return combatant(live, "mon:foe")


def test_a_failed_save_stuns_until_the_monk_s_next_turn() -> None:
    handle, live = _stunned_foe(saves=False)
    [save] = events(live, SaveRolled)
    assert (save.ability, save.dc) == ("con", 14)
    assert [c.condition for c in _foe(live).conditions].count("stunned") == 1
    assert _spent(live) == 1
    assert combatant(live).bonus_action_available  # it is no action
    act(handle, "char:hero", intent_type="pass")
    assert "stunned" in [c.condition for c in _foe(live).conditions]
    monster_turn(handle)
    assert live.current_actor_id == "char:hero"
    assert "stunned" not in [c.condition for c in _foe(live).conditions]


def test_a_saved_target_is_slowed_and_the_next_attack_on_it_has_advantage() -> None:
    handle, live = _stunned_foe(saves=True)
    assert not _foe(live).conditions
    assert (_foe(live).speed_halved_by, _foe(live).open_to_attack_by) == ("char:hero",) * 2
    _hit(handle)
    assert [r.causes for r in events(live, AttackRolled)] == [[], ["Stunning Strike"]]
    assert _foe(live).open_to_attack_by is None  # the next attack roll only
    assert _foe(live).speed_halved_by == "char:hero"
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert _foe(live).speed_halved_by is None


def test_once_a_turn_and_only_after_a_qualifying_hit() -> None:
    handle, live = start([pc(**MONK_5)], seed=1)
    _stun(handle)
    _hit(handle, "longsword")  # neither Simple nor Light
    _stun(handle)
    assert [e.reason for e in events(live, CastFailed)] == ["no_qualifying_hit"] * 2
    assert _spent(live) == 0
    _hit(handle, "shortsword")
    _stun(handle)
    _stun(handle)
    assert [e.reason for e in events(live, CastFailed)][-1] == "no_action_economy"
    assert _spent(live) == 1


def test_the_halved_speed_is_all_the_target_can_move() -> None:
    handle, live = _stunned_foe(saves=True)
    act(handle, "char:hero", intent_type="pass")
    assert live.current_actor_id == "mon:foe"
    assert combatant(live, "mon:foe").movement_remaining == 15


def test_the_opening_ends_at_the_monk_s_next_turn() -> None:
    handle, live = _stunned_foe(saves=True)
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert _foe(live).open_to_attack_by is None
    _hit(handle)
    assert events(live, AttackRolled)[-1].causes == []


def test_a_target_immune_to_stunned_saves_or_not_but_is_never_stunned() -> None:
    for seed in range(1, 200):
        handle, live = start(
            [pc(**MONK_5)], seed=seed, encounter=[foe(condition_immunities=["stunned"])]
        )
        _hit(handle)
        _stun(handle)
        if not events(live, SaveRolled)[0].succeeded:
            break
    assert _spent(live) == 1
    assert not _foe(live).conditions
    assert not events(live, EffectApplied)
