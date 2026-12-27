"""SRD 5.2 Legendary Actions: "Immediately after another creature's turn, the monster can
expend a use of its Legendary Actions". With ``plays_legendary_actions`` that is before the
next creature's turn begins."""

from __future__ import annotations

import asyncio

import pytest

from dnd5e_engine import Adjudication, IntentRejectedError, adjudicate, advance_monster_turn
from dnd5e_engine.events import LegendaryActionUsed, TurnEnded, TurnStarted
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, events, foe, monster_turn, pc, start

LOADER = get_lib_loader()


def _legendary() -> list[str]:
    return [
        slug
        for slug in LOADER.list_slugs("monsters")
        if LOADER.get_monster(slug).legendary_action_uses
    ]


def test_every_legendary_creature_acts_before_the_next_turn_begins() -> None:
    acted = set()
    for slug in _legendary():
        party = [
            pc(f"char:h{n}", initiative=20 - n, hp_current=900, hp_max=900, zone_id=cell_id(0, n))
            for n in range(3)
        ]
        beast = foe(
            monster_template_slug=slug,
            hp_current=900,
            hp_max=900,
        )
        handle, live = start(party, seed=1, encounter=[beast], plays_legendary_actions=True)
        for hero in party:
            if live.current_actor_id == hero.entity_id:
                act(handle, hero.entity_id, intent_type="pass")
        monster_turn(handle)
        turn: str | None = None
        for event in live.event_log:
            if isinstance(event, TurnStarted):
                turn = event.actor_id
            elif isinstance(event, TurnEnded):
                assert turn == event.actor_id
                turn = None
            elif isinstance(event, LegendaryActionUsed):
                assert turn is None, slug
                acted.add(slug)
    assert len(acted) > 20
    assert len(acted) >= 0.9 * len(_legendary())


def test_no_legendary_action_follows_the_place_of_the_dead() -> None:
    """The dead keep their place in the order, and nobody has a turn there."""
    lord = foe(monster_template_slug="mummy-lord")
    dead = foe(entity_id="mon:dead", initiative=10, hp_current=1, zone_id=cell_id(5, 5))
    handle, live = start([pc()], seed=1, encounter=[lord, dead], plays_legendary_actions=True)
    fell = Adjudication(
        target_id="mon:dead", kind="damage", amount=9, damage_type="fire", reason="A torch falls."
    )
    adjudicate(handle, fell)
    act(handle, "char:hero", intent_type="pass")
    assert len(events(live, LegendaryActionUsed)) == 1
    assert live.current_actor_id == "mon:dead"
    monster_turn(handle)
    assert live.current_actor_id == "mon:foe"
    assert len(events(live, LegendaryActionUsed)) == 1
    with pytest.raises(IntentRejectedError, match="no turn has just ended"):
        asyncio.run(advance_monster_turn(handle, legendary=True))


def test_a_host_that_calls_for_them_itself_is_asked_as_before() -> None:
    dragon = foe(monster_template_slug="adult-red-dragon")
    handle, live = start([pc()], seed=1, encounter=[dragon])
    act(handle, "char:hero", intent_type="pass")
    assert not events(live, LegendaryActionUsed)
