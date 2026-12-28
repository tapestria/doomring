"""SRD 5.2 Repelling Blast: "When you hit a Large or smaller creature with that cantrip, you can
push the creature up to 10 feet straight away from you"."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import GridScene
from dnd5e_engine.events import AttackRolled, CastFailed, CombatantMoved, SpellCast
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, pc, start

HERO, FOE = "char:hero", "mon:foe"


def _blast(
    *foes: Any,
    level: int = 2,
    invocation: bool = True,
    scene: GridScene | None = None,
    **cast: Any,
) -> _LiveCombat:
    """A warlock at 0,0 casts Eldritch Blast at a foe of Armor Class 1 in the next cell but one."""
    hero = pc(
        HERO,
        class_slug="warlock",
        character_level=level,
        charisma=18,
        spells_known=["eldritch-blast"],
        chosen_features=["repelling-blast"] if invocation else [],
    )
    for seed in range(20):
        handle, live = start([hero], seed=seed, encounter=list(foes) or [_foe()], grid_scene=scene)
        act(
            handle,
            HERO,
            intent_type="cast_spell",
            spell_id="eldritch-blast",
            **({"target_id": FOE} | cast),
        )
        rolls = events(live, AttackRolled)
        if all(roll.is_hit for roll in rolls):
            return live
    raise AssertionError("a natural 1 with every seed")


def _foe(**fields: Any) -> Any:
    return foe(**({"zone_id": cell_id(2, 0)} | fields))


def _pushed(live: _LiveCombat) -> list[tuple[str, int, str]]:
    return [(e.actor_id, e.distance_ft, e.to_zone) for e in events(live, CombatantMoved)]


def test_a_hit_pushes_ten_feet() -> None:
    live = _blast()
    assert _pushed(live) == [(FOE, 10, cell_id(4, 0))]
    assert events(live, CombatantMoved)[0].forced


def test_it_pushes_along_the_line_of_the_beam() -> None:
    """Eight columns over and one row down: what lies across the corner is not behind the foe."""
    scene = GridScene(width=12, height=6, blocked_cells=[cell_id(9, 2)])
    live = _blast(_foe(zone_id=cell_id(8, 1)), scene=scene)
    assert _pushed(live) == [(FOE, 10, cell_id(10, 1))]


def test_only_with_the_invocation() -> None:
    assert _pushed(_blast(invocation=False)) == []


def test_each_beam_that_hits_pushes() -> None:
    live = _blast(level=5, target_id=None, target_ids=(FOE, FOE))
    assert len(events(live, AttackRolled)) == 2
    assert _pushed(live) == [(FOE, 10, cell_id(4, 0)), (FOE, 10, cell_id(6, 0))]


@pytest.mark.parametrize(("slug", "cells"), [("ogre", 2), ("hill-giant", 0)])
def test_a_huge_creature_stands(slug: str, cells: int) -> None:
    """An Ogre is Large, a Hill Giant Huge."""
    live = _blast(_foe(monster_template_slug=slug, ac=1))
    assert live.actor_zone[FOE] == cell_id(2 + cells, 0)


def test_the_warlock_may_hold_it_back_for_one_and_not_for_the_other() -> None:
    other = "mon:other"
    live = _blast(
        _foe(),
        _foe(entity_id=other, zone_id=cell_id(0, 2)),
        level=5,
        target_id=None,
        target_ids=(FOE, other),
        excluded_target_ids=(FOE,),
    )
    assert _pushed(live) == [(other, 10, cell_id(0, 4))]


def test_without_the_invocation_there_is_nothing_to_hold_back() -> None:
    hero = pc(HERO, class_slug="warlock", character_level=2, spells_known=["eldritch-blast"])
    handle, live = start([hero], seed=1, encounter=[_foe()])
    blast = {"spell_id": "eldritch-blast", "target_id": FOE, "excluded_target_ids": (FOE,)}
    act(handle, HERO, intent_type="cast_spell", **blast)
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert events(live, SpellCast) == []


def test_a_wall_a_creature_and_a_ledge_stop_it() -> None:
    walled = GridScene(width=10, height=10, blocked_cells=[cell_id(4, 0)])
    assert _pushed(_blast(scene=walled)) == [(FOE, 5, cell_id(3, 0))]
    behind = _foe(entity_id="mon:behind", zone_id=cell_id(4, 0))
    assert _pushed(_blast(_foe(), behind)) == [(FOE, 5, cell_id(3, 0))]
    ledge = GridScene(width=10, height=10, elevation_ft={cell_id(c, 0): 10 for c in range(4)})
    assert _pushed(_blast(scene=ledge)) == [(FOE, 5, cell_id(3, 0))]
