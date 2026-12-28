"""SRD 5.2 Moving around Other Creatures: "You can't willingly end a move in a space occupied by
another creature. If you somehow end a turn in a space with another creature, you have the Prone
condition unless you are Tiny or are of a larger size than the other creature."
"""

from __future__ import annotations

import pytest

from dnd5e_engine.events import ConditionApplied
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"


def _fallen(live: _LiveCombat) -> list[tuple[str, str | None]]:
    return [
        (e.target_id, e.in_the_space_of)
        for e in events(live, ConditionApplied)
        if e.condition == "prone"
    ]


def _beside(species: str, monster: str) -> _LiveCombat:
    """A hero and a monster on one cell, after the hero's turn and the monster's."""
    beast = foe(monster_template_slug=monster, zone_id=cell_id(0, 0), damage_dice="1d1")
    hero = pc(species_slug=species, hp_current=300, hp_max=300)
    handle, live = start([hero], seed=1, encounter=[beast])
    act(handle, HERO, intent_type="pass")
    fallen = _fallen(live)
    monster_turn(handle)
    assert _fallen(live)[: len(fallen)] == fallen
    return live


@pytest.mark.parametrize(
    ("species", "monster", "fallen"),
    [
        ("human", "goblin-warrior", [FOE]),  # Small beside Medium
        ("human", "ogre", [HERO]),  # Medium beside Large
        ("human", "rat", []),  # Medium is larger, and the rat is Tiny
        ("human", "swarm-of-rats", []),  # "can occupy another creature's space and vice versa"
    ],
)
def test_who_ends_a_turn_in_the_space_of_another_is_prone(
    species: str, monster: str, fallen: list[str]
) -> None:
    live = _beside(species, monster)
    other = {HERO: FOE, FOE: HERO}
    assert _fallen(live) == [(who, other[who]) for who in fallen]


def test_the_dead_take_no_space() -> None:
    """The hero, on the cell of the foe, kills it with the attack that ends the turn."""
    here = foe(hp_current=1, hp_max=1, zone_id=cell_id(0, 0))
    far = foe(entity_id="mon:far", zone_id=cell_id(9, 9))
    hero = pc(strength=18, equipment=["greataxe"])
    handle, live = start([hero], seed=3, encounter=[here, far])
    act(handle, HERO, intent_type="attack", target_id=FOE, weapon_id="greataxe")
    assert FOE in live.dead_ids
    assert live.current_actor_id != HERO
    assert _fallen(live) == []
