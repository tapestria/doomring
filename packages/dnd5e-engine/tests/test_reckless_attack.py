"""Reckless Attack (SRD 5.2 Barbarian 2): "When you make your first attack roll
on your turn, you can decide to attack recklessly. Doing so gives you Advantage
on attack rolls using Strength until the start of your next turn, but attack
rolls against you have Advantage during that time."

Frenzy (Berserker 3): "If you use Reckless Attack while your Rage is active, you
deal extra damage to the first target you hit on your turn with a Strength-based
attack. To determine the extra damage, roll a number of d6s equal to your Rage
Damage bonus".
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import AttackFailed, AttackRolled, DamageApplied
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

BARBARIAN_5: dict[str, Any] = {
    "class_slug": "barbarian",
    "subclass_slug": "berserker",
    "character_level": 5,
    "strength": 16,
    "dexterity": 14,
    "equipment": ["greataxe", "shortbow"],
    "hp_current": 300,
    "hp_max": 300,
}


def _attack(handle, *, reckless: bool = False, weapon: str = "greataxe") -> None:
    rider = {"feature_id": "reckless-attack"} if reckless else {}
    act(handle, "char:hero", intent_type="attack", target_id="mon:foe", weapon_id=weapon, **rider)


def _rage(handle) -> None:
    act(handle, "char:hero", intent_type="use_feature", feature_id="rage")


def _rolls(live, attacker: str = "char:hero") -> list[tuple[str, bool]]:
    return [
        (r.advantage, "Reckless Attack" in r.causes)
        for r in events(live, AttackRolled)
        if r.attacker_id == attacker
    ]


def _dice(damage: DamageApplied) -> list[int]:
    assert damage.roll is not None
    return sorted(group.die_size for group in damage.roll.dice for _ in group.faces)


def _brute():
    return foe(attack_bonus=5, damage_dice="1d4", damage_type="bludgeoning")


def test_every_strength_attack_of_the_turn_and_every_attack_back_has_advantage() -> None:
    handle, live = start([pc(**BARBARIAN_5)], seed=1, encounter=[_brute()])
    _attack(handle, reckless=True)
    _attack(handle)  # Extra Attack
    assert _rolls(live) == [("advantage", True)] * 2
    assert combatant(live).reckless
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert _rolls(live, "mon:foe") == [("advantage", True)]
    # "until the start of your next turn"
    assert not combatant(live).reckless
    _attack(handle)
    assert _rolls(live)[-1] == ("normal", False)


def test_a_dexterity_attack_has_no_advantage_but_opens_the_barbarian_all_the_same() -> None:
    handle, live = start([pc(**BARBARIAN_5)], seed=1, encounter=[_brute()])
    _attack(handle, reckless=True, weapon="shortbow")
    assert _rolls(live)[0] != ("advantage", True)
    assert combatant(live).reckless


def test_after_the_first_attack_roll_it_is_refused_with_nothing_spent() -> None:
    handle, live = start([pc(**BARBARIAN_5)], seed=1)
    _attack(handle)
    left = combatant(live).attacks_remaining
    _attack(handle, reckless=True)
    [refused] = events(live, AttackFailed)
    assert refused.reason == "not_first_attack"
    assert (combatant(live).attacks_remaining, combatant(live).reckless) == (left, False)


def test_who_lacks_the_feature_is_refused() -> None:
    handle, live = start([pc(class_slug="fighter", character_level=5)], seed=1)
    _attack(handle, reckless=True)
    [refused] = events(live, AttackFailed)
    assert refused.reason == "feature_not_granted"
    assert combatant(live).action_available


def test_frenzy_adds_the_rage_bonus_in_d6_to_the_first_hit_only() -> None:
    handle, live = start([pc(**BARBARIAN_5)], seed=1)
    _rage(handle)
    _attack(handle, reckless=True)
    _attack(handle)
    first, second = events(live, DamageApplied)
    assert (first.frenzy, second.frenzy) == (True, False)
    # 1d12 + 2d6, plus Strength 3 and Rage 2.
    assert _dice(first) == [6, 6, 12]
    assert _dice(second) == [12]


def test_great_weapon_fighting_counts_for_the_dice_of_frenzy() -> None:
    handle, live = start([pc(**BARBARIAN_5, fighting_style="great-weapon-fighting")], seed=1)
    _rage(handle)
    _attack(handle, reckless=True)
    [hit] = events(live, DamageApplied)
    assert hit.frenzy
    assert hit.roll is not None
    assert [group.minimum for group in hit.roll.dice] == [3, 3]


@pytest.mark.parametrize("raging", [True, False])
def test_frenzy_needs_both_rage_and_reckless_attack(raging: bool) -> None:
    handle, live = start([pc(**BARBARIAN_5)], seed=1)
    if raging:
        _rage(handle)
    _attack(handle, reckless=not raging)
    assert [d.frenzy for d in events(live, DamageApplied)] == [False]


@pytest.mark.parametrize(
    ("classes", "weapon"),
    [
        ({"barbarian": 3}, "shortsword"),
        ({"barbarian": 3, "monk": 2}, "unarmed-strike"),
    ],
)
def test_it_takes_strength_where_the_wielder_may_choose(
    classes: dict[str, int], weapon: str
) -> None:
    """Dexterity is the better score, and would leave the Advantage out."""
    hero = BARBARIAN_5 | {
        "character_level": sum(classes.values()),
        "class_slug": "barbarian",
        "classes": classes,
        "strength": 13,
        "dexterity": 16,
        "equipment": ["shortsword"],
    }
    handle, live = start([pc(**hero)], seed=1)
    _attack(handle, reckless=True, weapon=weapon)
    [roll] = events(live, AttackRolled)
    assert (roll.advantage, "Reckless Attack" in roll.causes) == ("advantage", True)
    assert roll.modifier == 1 + (2 if len(classes) == 1 else 3)  # Strength, proficiency
