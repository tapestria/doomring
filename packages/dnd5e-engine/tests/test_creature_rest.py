"""``creature/rest`` gives what ``dnd5e_engine.rest`` gives for one die size, and rests
a creature with several."""

from __future__ import annotations

import random

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.creature.resources import (
    SlotPools,
    feature_use_key,
    item_use_key,
    slotless_cast_key,
)
from dnd5e_engine.creature.rest import Resting, long_rest, short_rest
from dnd5e_engine.rest import HitDicePool, resolve_long_rest, resolve_short_rest

LOADER = BundledAssetLoader()
MAXIMUM = SlotPools({1: 4, 2: 2}, {2: 2})


def _resting(
    *,
    hp: int = 3,
    hp_max: int = 60,
    con: int = 2,
    exhaustion: int = 2,
    hit_dice: dict[int, int] | None = None,
    uses_spent: dict[str, int] | None = None,
) -> Resting:
    return Resting(
        hp=hp,
        hp_max=hp_max,
        constitution_modifier=con,
        exhaustion=exhaustion,
        hit_dice={10: 5} if hit_dice is None else hit_dice,
        hit_dice_max={10: 5, 6: 3},
        slots=SlotPools({1: 1, 2: 0}, {2: 0}),
        slots_max=MAXIMUM,
        uses_spent={} if uses_spent is None else uses_spent,
    )


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("spend", [0, 1, 5])
def test_a_short_rest_of_one_size_is_resolve_short_rest(seed: int, spend: int) -> None:
    new_rng, old_rng = random.Random(seed), random.Random(seed)
    who = _resting(con=-3)

    rested = short_rest(who, {10: spend}, recovery={}, rng=new_rng)
    old = resolve_short_rest(
        HitDicePool(10, 5, 5), spend, -3, rng=old_rng, pact_slots={2: 0}, pact_slot_max={2: 2}
    )

    assert tuple(roll.regained for roll in rested.rolls) == old.rolls
    assert rested.hit_dice == {10: old.dice_remaining}
    assert rested.hp == min(60, 3 + old.healed)
    assert rested.slots == SlotPools(who.slots.spellcasting, old.pact_slots or {})
    assert rested.exhaustion == 2
    assert new_rng.getstate() == old_rng.getstate()


def test_a_long_rest_is_resolve_long_rest() -> None:
    rested = long_rest(_resting(), recovery={}, rng=random.Random(1))
    old = resolve_long_rest(
        HitDicePool(10, 1, 5),
        3,
        60,
        spell_slots={1: 1},
        spell_slot_max=MAXIMUM.spellcasting,
        pact_slots={2: 0},
        pact_slot_max=MAXIMUM.pact,
        exhaustion_level=2,
    )

    assert rested.hp == old.hp_current
    assert rested.slots == SlotPools(old.spell_slots or {}, old.pact_slots or {})
    assert rested.exhaustion == old.exhaustion_level
    assert rested.hit_dice == {10: 5, 6: 3}
    assert long_rest(_resting(exhaustion=0), recovery={}, rng=random.Random(1)).exhaustion == 0


def test_dice_of_the_largest_size_are_rolled_first() -> None:
    rested = short_rest(
        _resting(hit_dice={6: 3, 10: 2}), {6: 2, 10: 1}, recovery={}, rng=random.Random(4)
    )

    assert [roll.size for roll in rested.rolls] == [10, 6, 6]
    assert rested.hit_dice == {10: 1, 6: 1}


@pytest.mark.parametrize("seed", range(20))
def test_until_full_stops_at_the_maximum(seed: int) -> None:
    rested = short_rest(
        _resting(hp=1, hp_max=18, hit_dice={10: 2, 6: 3}),
        "until_full",
        recovery={},
        rng=random.Random(seed),
    )

    regained = [roll.regained for roll in rested.rolls]
    assert rested.hp == min(18, 1 + sum(regained))
    assert rested.hp == 18 or rested.hit_dice == {10: 0, 6: 0}
    # Every die was rolled while Hit Points were still missing.
    assert 1 + sum(regained[:-1]) < 18


def test_until_full_spends_nothing_on_a_creature_at_its_maximum() -> None:
    rng = random.Random(1)
    before = rng.getstate()
    rested = short_rest(_resting(hp=60), "until_full", recovery={}, rng=rng)
    assert rested.rolls == ()
    assert rng.getstate() == before


@pytest.mark.parametrize("hit_dice", [{10: 6}, {8: 1}, {10: -1}])
def test_dice_that_are_not_there_are_refused_before_a_roll(hit_dice: dict[int, int]) -> None:
    rng = random.Random(1)
    before = rng.getstate()
    with pytest.raises(ValueError, match="cannot spend"):
        short_rest(_resting(), hit_dice, recovery={}, rng=rng)
    assert rng.getstate() == before


def test_each_rest_gives_back_the_uses_of_its_periods() -> None:
    second_wind = LOADER.get_feature("second-wind")
    wand = LOADER.get_item("wand-of-magic-missiles")
    assert second_wind is not None
    assert wand is not None
    assert second_wind.uses is not None
    assert wand.uses is not None
    feature, item = feature_use_key("second-wind"), item_use_key(wand.slug)
    slotless = slotless_cast_key("bless")
    recovery = {feature: second_wind.uses.recovery, item: wand.uses.recovery}
    who = _resting(uses_spent={feature: 2, item: 7, slotless: 1, "other:thing": 1})

    short = short_rest(who, {}, recovery=recovery, rng=random.Random(1))
    long = long_rest(who, recovery=recovery, rng=random.Random(1))

    assert short.uses_spent == {feature: 1, item: 7, slotless: 1, "other:thing": 1}
    assert long.uses_spent[feature] == long.uses_spent[slotless] == 0
    # The wand recharges at dawn, by 1d6 + 1.
    assert 0 <= long.uses_spent[item] <= 5
    assert long.uses_spent["other:thing"] == 1


def test_a_rest_at_0_hit_points_is_not_refused() -> None:
    """A named difference: the SRD asks for at least 1 Hit Point."""
    assert long_rest(_resting(hp=0), recovery={}, rng=random.Random(1)).hp == 60
    assert short_rest(_resting(hp=0), {10: 1}, recovery={}, rng=random.Random(1)).hp > 0
