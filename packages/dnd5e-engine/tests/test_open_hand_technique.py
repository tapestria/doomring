"""Open Hand Technique (SRD 5.2 Warrior of the Open Hand 3): "Whenever you hit a creature
with an attack granted by your Flurry of Blows, you can impose one of the following effects on
that target. Addle. The target can't make Opportunity Attacks until the start of its next turn.
Push. The target must succeed on a Strength saving throw or be pushed up to 15 feet away from
you. Topple. The target must succeed on a Dexterity saving throw or have the Prone condition."
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import (
    AttackRolled,
    CastFailed,
    CombatantMoved,
    SaveRolled,
)
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

MONK: dict[str, Any] = {
    "class_slug": "monk",
    "subclass_slug": "hand",
    "character_level": 3,
    "dexterity": 16,
    "wisdom": 16,
}
WAYS = {"addle": "1jdSaWanuRrdkVs3", "push": "XoaS0RtDCGAqrQsf", "topple": "5Qgc0K3TfuonkPIG"}


def flurry(handle) -> None:
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="monks-focus",
        activity_id="2ghJTBhilLrFn9xT",
    )


def strike(handle, target: str = "mon:foe") -> None:
    act(handle, "char:hero", intent_type="attack", target_id=target, weapon_id="unarmed-strike")


def impose(handle, way: str, target: str = "mon:foe") -> None:
    act(
        handle,
        "char:hero",
        intent_type="use_feature",
        feature_id="open-hand-technique",
        activity_id=WAYS[way],
        target_id=target,
    )


def imposed(way: str, *, saves: bool = False, **fields: Any):
    """A fight whose first Flurry strike hits, and whose foe saves against ``way`` or not."""
    for seed in range(1, 80):
        handle, live = start([pc(**MONK)], seed=seed, encounter=[foe(**fields)])
        flurry(handle)
        strike(handle)
        if not events(live, AttackRolled)[0].is_hit:
            continue
        impose(handle, way)
        if [s.succeeded for s in events(live, SaveRolled)] == ([] if way == "addle" else [saves]):
            assert not events(live, CastFailed)
            return handle, live
    raise AssertionError("no seed gives that save")


def is_prone(live) -> bool:
    return "prone" in [c.condition for c in combatant(live, "mon:foe").conditions]


@pytest.mark.parametrize("saves", [False, True])
def test_topple(saves: bool) -> None:
    handle, live = imposed("topple", saves=saves)
    [save] = events(live, SaveRolled)
    assert (save.ability, save.dc) == ("dex", 13)
    assert is_prone(live) is not saves
    # It costs nothing, and the turn goes on.
    assert live.custom_counters_by_entity["char:hero"]["feature_use:monks-focus"]["spent"] == 1
    assert combatant(live).action_available
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert not is_prone(live)


@pytest.mark.parametrize("saves", [False, True])
def test_push(saves: bool) -> None:
    _, live = imposed("push", saves=saves)
    [save] = events(live, SaveRolled)
    assert (save.ability, save.dc) == ("str", 13)
    assert live.actor_zone["mon:foe"] == (cell_id(1, 0) if saves else cell_id(4, 0))
    assert [(m.distance_ft, m.forced) for m in events(live, CombatantMoved)] == (
        [] if saves else [(15, True)]
    )


def test_an_addled_creature_makes_no_opportunity_attack_until_its_next_turn() -> None:
    handle, live = imposed("addle", damage_dice="1d4")

    def swings() -> int:
        return sum(roll.attacker_id == "mon:foe" for roll in events(live, AttackRolled))

    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(0, 3))
    assert swings() == 0
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    before = swings()
    act(handle, "char:hero", intent_type="move", target_zone_id=cell_id(5, 8))
    assert swings() == before + 1


def test_one_effect_for_each_hit_of_the_flurry_and_for_no_other() -> None:
    for seed in range(1, 80):
        handle, live = start([pc(**MONK | {"character_level": 5})], seed=seed)
        strike(handle)  # the first of the Attack action's two
        impose(handle, "topple")
        flurry(handle)
        impose(handle, "topple")
        strike(handle)
        impose(handle, "addle")
        impose(handle, "push")
        strike(handle)
        impose(handle, "push")
        if all(roll.is_hit for roll in events(live, AttackRolled)):
            break
    assert [e.reason for e in events(live, CastFailed)] == ["no_qualifying_hit"] * 3
    assert len(events(live, AttackRolled)) == 3
    assert len(events(live, SaveRolled)) == 1


def test_a_miss_opens_nothing_and_a_creature_that_cannot_fall_stays_up() -> None:
    handle, live = start([pc(**MONK)], seed=1, encounter=[foe(ac=60)])
    flurry(handle)
    strike(handle)
    impose(handle, "addle")
    assert [e.reason for e in events(live, CastFailed)] == ["no_qualifying_hit"]
    _, live = imposed("topple", condition_immunities=["prone"])
    assert not is_prone(live)
