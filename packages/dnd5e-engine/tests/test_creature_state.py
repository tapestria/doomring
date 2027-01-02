"""``CreatureState``: every pool written out, saved and loaded, and carried through a
change of the sheet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CharacterBuildSpec, DerivedSheet, derive_sheet, make_build_spec
from dnd5e_engine.creature.state import (
    CreatureState,
    DeathSaves,
    LastingSpell,
    carry_state,
    fresh_state,
)

LOADER = BundledAssetLoader()
CLASSES = LOADER.list_slugs("classes")


def _sheet(
    classes: Mapping[str, int],
    *,
    constitution: int = 14,
    equipment: tuple[str, ...] = (),
    attuned: tuple[str, ...] = (),
) -> DerivedSheet:
    build: CharacterBuildSpec = make_build_spec(
        species_slug="human",
        classes=classes,
        ability_scores={"con": constitution},
        equipment=equipment,
        attuned_items=attuned,
    )
    return derive_sheet(build, loader=LOADER)


def _state(**stated: Any) -> CreatureState:
    empty: dict[str, Any] = {
        "hp": 1,
        "spell_slots": {},
        "pact_slots": {},
        "hit_dice": {},
        "uses_spent": {},
    }
    return CreatureState(**{**empty, **stated})


# ── a full state ─────────────────────────────────────────────────────────────


def test_a_fresh_character_has_every_pool_written_out() -> None:
    state = fresh_state(_sheet({"wizard": 3, "warlock": 2}))
    assert state == CreatureState(
        hp=34,
        spell_slots={1: 4, 2: 2},
        pact_slots={1: 2},
        hit_dice={6: 3, 8: 2},
        uses_spent={},
    )
    assert (state.temp_hp, state.exhaustion, state.dead, state.knocked_out) == (0, 0, False, False)
    assert (state.death_saves, state.lasting, state.holding) == (None, (), None)


def test_a_fresh_stat_block_has_its_hit_points_and_no_pools() -> None:
    for slug in LOADER.list_slugs("monsters"):
        monster = LOADER.get_monster(slug)
        assert monster is not None
        assert fresh_state(monster) == _state(hp=monster.hp), slug


@pytest.mark.parametrize("pool", ["spell_slots", "pact_slots", "hit_dice", "uses_spent"])
def test_no_pool_may_be_left_out(pool: str) -> None:
    """So that an empty pool is never taken for a full one."""
    saved = _state().model_dump()
    del saved[pool]
    with pytest.raises(ValueError, match=pool):
        CreatureState.model_validate(saved)


# ── saved and loaded ─────────────────────────────────────────────────────────

_ON_SOMEBODY = (
    LastingSpell(spell="aid", caster_id="char:cleric", slot_level=4, hours_left=8),
    LastingSpell(
        spell="protection-from-energy",
        caster_id="char:wizard",
        slot_level=3,
        option="fire",
        hours_left=1,
    ),
)


def test_a_state_with_everything_in_it_comes_back_the_same() -> None:
    state = _state(
        hp=0,
        temp_hp=7,
        exhaustion=2,
        dead=False,
        knocked_out=True,
        death_saves=DeathSaves(successes=2, failures=1, stable=True),
        spell_slots={1: 0, 3: 2},
        pact_slots={5: 1},
        hit_dice={10: 4},
        uses_spent={"feature_use:rage": 2, "divine-aid": 1},
        lasting=_ON_SOMEBODY,
        holding=LastingSpell(spell="barkskin", caster_id="me", slot_level=2, hours_left=1),
    )
    # JSON turns the keys of a pool into strings.
    assert CreatureState.model_validate_json(state.model_dump_json()) == state


def test_a_record_without_the_newer_fields_loads_as_a_fight_starts_today() -> None:
    """The shape of a record from before Temporary Hit Points, Exhaustion, Death
    Saving Throws and knocking out were kept between fights."""
    saved = {
        "hp": 0,
        "dead": False,
        "spell_slots": {"1": 2},
        "pact_slots": {},
        "hit_dice": {"8": 1},
        "uses_spent": {},
        "lasting": [
            {"spell": "mage-armor", "caster_id": "char:wizard", "slot_level": 1, "hours_left": 7}
        ],
    }
    state = CreatureState.model_validate(saved)
    assert (state.temp_hp, state.exhaustion, state.knocked_out) == (0, 0, False)
    # Not known: the record can't tell a Stable creature from a dying one.
    assert state.death_saves is None
    assert state.spell_slots == {1: 2}
    assert state.lasting[0].option is None
    assert state.holding is None


def test_a_record_of_a_newer_release_loads_without_what_is_not_known() -> None:
    saved = _state(lasting=_ON_SOMEBODY, death_saves=DeathSaves(failures=1)).model_dump()
    saved["heroic_inspiration"] = True
    saved["death_saves"]["since_round"] = 4
    saved["lasting"][0]["dc"] = 15
    loaded = CreatureState.model_validate(saved)
    assert loaded == _state(lasting=_ON_SOMEBODY, death_saves=DeathSaves(failures=1))


# ── a sheet that changes ─────────────────────────────────────────────────────


@pytest.mark.parametrize("slug", CLASSES)
def test_a_level_keeps_wounds_and_what_was_spent(slug: str) -> None:
    before = _sheet({slug: 1})
    for level in range(2, 21):
        after = _sheet({slug: level})
        full = fresh_state(before)
        assert carry_state(full, before, after) == fresh_state(after), level
        spent = full.model_copy(
            update={
                "hp": full.hp - 3,
                "spell_slots": {k: v - 1 for k, v in full.spell_slots.items()},
                "hit_dice": {k: v - 1 for k, v in full.hit_dice.items()},
                "uses_spent": {"feature_use:rage": 1},
            }
        )
        carried = carry_state(spent, before, after)
        assert after.hp_max - carried.hp == 3, level
        for size, total in after.hit_dice.items():
            assert total - carried.hit_dice[size] == 1, level
        for size, total in after.spell_slots.items():
            # A slot level the character did not have comes full.
            assert total - carried.spell_slots[size] == (size in before.spell_slots), level
        assert carried.uses_spent == {"feature_use:rage": 1}
        before = after


def test_spent_pact_slots_stay_spent_when_their_level_rises() -> None:
    before, after = _sheet({"warlock": 2}), _sheet({"warlock": 3})
    assert (before.pact_slots, after.pact_slots) == ({1: 2}, {2: 2})
    carried = carry_state(_state(pact_slots={1: 1}), before, after)
    assert carried.pact_slots == {2: 1}


def test_a_second_class_brings_its_own_dice_and_slots() -> None:
    before, after = _sheet({"fighter": 2}), _sheet({"fighter": 2, "warlock": 1})
    carried = carry_state(_state(hp=5, hit_dice={10: 0}), before, after)
    assert carried.hit_dice == {10: 0, 8: 1}
    assert carried.pact_slots == {1: 1}
    assert carried.hp == 5 + after.hp_max - before.hp_max


def test_a_pool_that_shrinks_never_goes_below_nothing() -> None:
    before, after = _sheet({"wizard": 5}), _sheet({"wizard": 1})
    spent = _state(spell_slots={1: 0, 2: 0, 3: 0}, hit_dice={6: 0}, pact_slots={})
    carried = carry_state(spent, before, after)
    assert (carried.spell_slots, carried.hit_dice) == ({1: 0}, {6: 0})


@pytest.mark.parametrize(
    ("hp", "carried"),
    [
        (44, 59),  # full stays full
        (20, 35),
        (0, 0),  # a level brings nobody up
        (49, 64),  # what a spell holds above the maximum stays above it
    ],
)
def test_hit_points_follow_the_maximum_up(hp: int, carried: int) -> None:
    before = _sheet({"fighter": 5}, constitution=14)
    after = _sheet({"fighter": 5}, constitution=20)
    assert (before.hp_max, after.hp_max) == (44, 59)
    assert carry_state(_state(hp=hp), before, after).hp == carried


@pytest.mark.parametrize(("hp", "carried"), [(59, 44), (30, 15), (3, 1), (0, 0)])
def test_hit_points_follow_the_maximum_down(hp: int, carried: int) -> None:
    """A named difference between the engine and a host that only cuts the Hit Points
    off at the new maximum when an item is taken off: it keeps 30 of 59 as 30 of 44
    and this makes them 15. Neither downs a creature."""
    before = _sheet({"fighter": 5}, constitution=20)
    after = _sheet({"fighter": 5}, constitution=14)
    assert carry_state(_state(hp=hp), before, after).hp == carried


def test_carrying_changes_nothing_else_and_leaves_the_old_state() -> None:
    before, after = _sheet({"bard": 1}), _sheet({"bard": 2})
    state = _state(
        hp=4,
        temp_hp=5,
        exhaustion=1,
        knocked_out=True,
        spell_slots={1: 1},
        hit_dice={8: 1},
        uses_spent={"feature_use:bardic-inspiration": 1},
        lasting=_ON_SOMEBODY,
    )
    saved = state.model_dump()
    carried = carry_state(state, before, after)
    changed = {"hp", "spell_slots", "hit_dice"}
    assert {k for k, v in carried.model_dump().items() if v != saved[k]} == changed
    assert state.model_dump() == saved
    assert carried.uses_spent is not state.uses_spent
