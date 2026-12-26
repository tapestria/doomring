"""A monster or NPC that the host treats like a character at 0 Hit Points.

SRD 5.2 Monster Death: "A monster dies the instant it drops to 0 Hit Points,
although a Game Master can ignore this rule for an individual monster and treat
it like a character." ``EncounterMemberSpec.like_a_character`` is that choice.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from dnd5e_engine import (
    Adjudication,
    CombatHandle,
    adjudicate,
    drain_pending_events,
    end_combat,
    get_live,
)
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import CombatEvent
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, foe, monster_turn, pc, start

HERO, ALLY, VILLAIN = "char:hero", "npc:ally", "npc:villain"


class _D20Shows10(random.Random):
    """Every d20 shows 10, so AC 1 is always hit and nothing crits by a natural 20."""

    def randint(self, a: int, b: int) -> int:
        return 10 if (a, b) == (1, 20) else super().randint(a, b)


def _villain(**fields: Any) -> Any:
    base = {"entity_id": VILLAIN, "hp_current": 1, "hp_max": 1, "like_a_character": True}
    return foe(**(base | fields))


def _ally(block: str, **fields: Any) -> Any:
    base = {
        "entity_id": ALLY,
        "side": "party",
        "initiative": 19,
        "monster_template_slug": block,
        "zone_id": cell_id(0, 1),
    }
    return foe(**(base | fields))


def _fight(*encounter: Any, hero: dict[str, Any] | None = None, **kwargs: Any) -> CombatHandle:
    with rng_factory(_D20Shows10):
        handle, _ = start([pc(**(hero or {}))], seed=1, encounter=list(encounter), **kwargs)
    return handle


def _told(handle: CombatHandle, *kinds: str) -> list[CombatEvent]:
    return [e for e in drain_pending_events(handle) if e.type in kinds]


def _types(handle: CombatHandle) -> list[str]:
    ends = ("death", "unconscious", "knocked_out", "stabilized", "death_save_rolled")
    return [e.type for e in _told(handle, *ends)]


def _reason(handle: CombatHandle) -> str:
    return asyncio.run(end_combat(handle)).outcome.ended_reason


@pytest.mark.parametrize(("spared", "ends"), [(True, "knocked_out"), (False, "death")])
def test_an_ally_knocks_out_only_whom_the_host_spares(spared: bool, ends: str) -> None:
    handle = _fight(_ally("commoner"), _villain(like_a_character=spared))
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert _types(handle) == [ends]
    assert _reason(handle) == "victory"


def test_what_an_ally_shoots_lies_dying_and_out_of_the_fight() -> None:
    handle = _fight(_ally("scout", zone_id=cell_id(0, 8)), _villain(zone_id=cell_id(9, 0)))
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert _types(handle)[0] == "unconscious"
    view = get_live(handle)
    assert view.tracked_hp[VILLAIN] == 0
    assert VILLAIN not in view.dead_ids | view.knocked_out_ids
    assert _reason(handle) == "victory"


@pytest.mark.parametrize(("weapon", "cell"), [("longsword", (1, 0)), ("longbow", (8, 0))])
def test_a_characters_own_blow_kills(weapon: str, cell: tuple[int, int]) -> None:
    handle = _fight(_villain(zone_id=cell_id(*cell)))
    act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=VILLAIN)
    assert _types(handle) == ["death"]


def test_a_characters_own_blow_can_still_knock_out() -> None:
    handle = _fight(_villain())
    act(
        handle,
        HERO,
        intent_type="attack",
        weapon_id="longsword",
        target_id=VILLAIN,
        knock_out=True,
    )
    assert _types(handle) == ["knocked_out"]


def test_undead_fortitude_is_for_the_blow_that_brings_it_to_0() -> None:
    """SRD 5.2: "If damage reduces the zombie to 0 Hit Points". The save would succeed here."""
    shot = _villain(monster_template_slug="zombie", zone_id=cell_id(8, 0))
    handle = _fight(shot, foe(monster_template_slug="ogre", zone_id=cell_id(9, 9)))
    felled = Adjudication(
        kind="damage", target_id=VILLAIN, amount=1, damage_type="radiant", reason="A beam falls."
    )
    adjudicate(handle, felled)
    act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id=VILLAIN)
    ends = [e.type for e in _told(handle, "unconscious", "save_rolled", "death")]
    assert ends == ["unconscious", "death"]


def test_a_later_ray_does_not_raise_whom_an_earlier_one_felled() -> None:
    hero = {"spells_known": ["scorching-ray"], "spell_slots": {2: 1}}
    fell = 0
    for seed in range(1, 40):
        handle, _ = start(
            [pc(**hero)],
            seed=seed,
            encounter=[
                _villain(monster_template_slug="zombie", ac=1, side="party"),
                foe(monster_template_slug="ogre", zone_id=cell_id(9, 9)),
            ],
        )
        cast = {"intent_type": "cast_spell", "spell_id": "scorching-ray", "slot_level": 2}
        act(handle, HERO, **cast, target_id=VILLAIN, target_ids=[VILLAIN] * 3)
        if "unconscious" in _types(handle):
            fell += 1
            assert get_live(handle).tracked_hp[VILLAIN] == 0
    assert fell > 10


def _dying_ally(**hero: Any) -> CombatHandle:
    """An ally of 4 Hit Points, felled by an ogre before the hero's turn comes round."""
    hero = {"spells_known": ["spare-the-dying"], "equipment": ["healers-kit"]} | hero
    handle = _fight(
        _ally("commoner", hp_current=4, hp_max=4, ac=1, initiative=30, like_a_character=True),
        foe(monster_template_slug="ogre", initiative=25, zone_id=cell_id(0, 2)),
        hero=hero,
    )
    monster_turn(handle)
    monster_turn(handle)
    return handle


def test_an_ally_falls_unconscious_however_hard_the_blow() -> None:
    """The ogre deals more than twice the ally's Hit Points, which would kill a character."""
    handle = _dying_ally()
    assert _types(handle) == ["unconscious"]
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    [save] = _told(handle, "death_save_rolled")
    assert getattr(save, "target_id", None) == ALLY


@pytest.mark.parametrize(
    "intent",
    [
        {"intent_type": "cast_spell", "spell_id": "spare-the-dying"},
        {"intent_type": "use_item", "item_id": "healers-kit"},
    ],
)
def test_a_dying_ally_can_be_made_stable(intent: dict[str, Any]) -> None:
    handle = _dying_ally()
    act(handle, HERO, target_id=ALLY, **intent)
    assert _types(handle) == ["unconscious", "stabilized"]
    [ally] = [c for c in get_live(handle).initiative if c.entity_id == ALLY]
    assert DeathSaveState.from_dict(ally.death_saves).is_stable


def test_a_character_dies_of_massive_damage_as_before() -> None:
    handle = _fight(
        foe(monster_template_slug="ogre", initiative=30),
        hero={"hp_current": 3, "hp_max": 3, "ac": 1},
    )
    monster_turn(handle)
    assert _types(handle) == ["death"]


def test_the_blow_that_bloodies_says_so_once() -> None:
    """SRD 5.2 Bloodied: "half its Hit Points or fewer remaining"."""
    handle = _fight(_ally("commoner", initiative=0), foe(hp_current=30, hp_max=30, ac=1))
    said = []
    for _ in range(12):
        actor = get_live(handle).initiative[get_live(handle).current_turn_index]
        if actor.entity_id == HERO:
            act(
                handle,
                HERO,
                intent_type="attack",
                weapon_id="longsword",
                target_id="mon:foe",
            )
        else:
            monster_turn(handle)
        left = get_live(handle).tracked_hp["mon:foe"]
        for event in _told(handle, "damage_applied"):
            if getattr(event, "target_id", "") == "mon:foe":
                said.append((getattr(event, "bloodied", None), left))
        if left <= 0:
            break
    bloody = [left for bloodied, left in said if bloodied]
    assert len(bloody) == 1
    assert 0 < bloody[0] <= 15


@pytest.mark.parametrize(
    ("weapon", "cell", "thrown"),
    [
        ("javelin", (4, 0), True),
        ("javelin", (1, 0), False),
        ("dart", (4, 0), True),
        ("longbow", (4, 0), False),
    ],
)
def test_the_roll_says_whether_the_weapon_was_thrown(
    weapon: str, cell: tuple[int, int], thrown: bool
) -> None:
    handle = _fight(foe(zone_id=cell_id(*cell)))
    act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id="mon:foe")
    [roll] = _told(handle, "attack_rolled")
    assert getattr(roll, "thrown", None) is thrown
