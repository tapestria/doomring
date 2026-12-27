"""An ally the engine plays helps a dying one before it fights, and heals the badly hurt.

SRD 5.2 Healing Word: "A creature of your choice that you can see within range regains Hit
Points", a Bonus Action at 60 feet; Priest, Divine Aid (3/Day): "The priest casts Bless,
Dispel Magic, Healing Word, or Lesser Restoration". Help, Stabilize: "You can take the Help
action to try to stabilize a creature with 0 Hit Points, which requires a successful DC 10
Wisdom (Medicine) check." Whom a creature helps is the game master's choice: here a Bonus
Action spell comes first and leaves it its Action, and a Humanoid without one gives first aid
instead of attacking.
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import get_live
from dnd5e_engine.events import (
    ActorMoved,
    CheckRolled,
    CombatEvent,
    HealingApplied,
    IntentSubmitted,
    SpellCast,
    Stabilized,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

ALLY = "npc:ally"
DOWN = "char:down"


def _ally(slug: str, **fields: Any) -> Any:
    base = {
        "entity_id": ALLY,
        "entity_type": "NPC",
        "name": "Ally",
        "side": "party",
        "initiative": 10,
        "hp_current": 38,
        "hp_max": 38,
        "creature_type": "humanoid",
        "monster_template_slug": slug,
        "zone_id": cell_id(0, 1),
    }
    return foe(**(base | fields))


def _ally_turn(*allies: Any, seed: int = 1, foe_at: str = "1,1", **down: Any) -> _LiveCombat:
    """The turn of each of ``allies`` while a hero lies dying at 1,2."""
    fallen = pc(DOWN, initiative=1, **({"hp_current": 0, "zone_id": cell_id(1, 2)} | down))
    handle, live = start(
        [pc(), fallen], seed=seed, encounter=[*allies, foe(zone_id=foe_at, initiative=0)]
    )
    act(handle, "char:hero", intent_type="pass")
    for _ in allies:
        monster_turn(handle)
    return live


def _of_ally[T: CombatEvent](live: _LiveCombat, kind: type[T]) -> list[T]:
    return [e for e in events(live, kind) if getattr(e, "actor_id", None) == ALLY]


def test_a_priest_heals_the_dying_and_keeps_its_action() -> None:
    live = _ally_turn(_ally("priest"))
    assert [e.spell_id for e in _of_ally(live, SpellCast)] == [
        "healing-word",
        "spirit-guardians",
    ]
    assert [e.target_id for e in events(live, HealingApplied)] == [DOWN]
    assert combatant(live, DOWN).hp_current > 0
    assert [e.intent_type for e in _of_ally(live, IntentSubmitted)] == ["cast_spell"]


def test_the_uses_of_divine_aid_run_out_and_first_aid_follows() -> None:
    """The Acolyte has one use a day: the second who falls gets first aid."""
    fallen = [pc(f"char:{n}", initiative=1, hp_current=0, zone_id=cell_id(n, 2)) for n in (1, 2)]
    handle, live = start([pc(), *fallen], seed=1, encounter=[_ally("priest-acolyte"), foe()])
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert [e.target_id for e in events(live, HealingApplied)] == ["char:1"]
    assert [(e.intent_type, e.target_id) for e in _of_ally(live, IntentSubmitted)] == [
        ("help", "char:2")
    ]


def test_first_aid_is_a_check_against_dc_10_in_place_of_the_attack() -> None:
    stable = set()
    for seed in range(1, 12):
        live = _ally_turn(_ally("commoner"), seed=seed)
        assert [(e.intent_type, e.target_id) for e in _of_ally(live, IntentSubmitted)] == [
            ("help", DOWN)
        ]
        [check] = _of_ally(live, CheckRolled)
        assert (check.skill, check.dc, check.modifier) == ("medicine", 10, 0)
        assert [e.target_id for e in events(live, Stabilized)] == [DOWN] * check.succeeded
        stable.add(check.succeeded)
    assert stable == {True, False}


def test_first_aid_uses_the_stat_blocks_medicine() -> None:
    """A Priest prints Medicine +7. The first who lies there gets its Bonus Action."""
    fallen = [pc(f"char:{n}", initiative=1, hp_current=0, zone_id=cell_id(n, 2)) for n in (1, 2)]
    handle, live = start([pc(), *fallen], seed=1, encounter=[_ally("priest"), foe()])
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert [e.modifier for e in _of_ally(live, CheckRolled)] == [7]


def test_an_ally_walks_to_the_dying() -> None:
    live = _ally_turn(_ally("commoner"), foe_at="9,9", zone_id=cell_id(5, 5))
    assert _of_ally(live, ActorMoved)
    assert _of_ally(live, CheckRolled)


@pytest.mark.parametrize(
    ("ally", "down"),
    [
        # A Wolf gives no first aid.
        (_ally("wolf", creature_type="beast"), {}),
        # 9 squares away, with 30 feet of movement.
        (_ally("commoner"), {"zone_id": cell_id(9, 9)}),
        # Hurt, but not badly: 11 of 40.
        (_ally("priest"), {"hp_current": 11}),
    ],
)
def test_who_is_not_helped(ally: Any, down: dict[str, Any]) -> None:
    live = _ally_turn(ally, **down)
    assert not events(live, HealingApplied)
    assert not events(live, Stabilized)
    assert _of_ally(live, IntentSubmitted)[0].intent_type in ("attack", "cast_spell")


@pytest.mark.parametrize("first", ["priest", "commoner"])
def test_the_next_ally_helps_only_while_somebody_is_dying(first: str) -> None:
    second = "npc:second"
    did = set()
    for seed in range(1, 12):
        live = _ally_turn(
            _ally(first),
            _ally("commoner", entity_id=second, initiative=9, zone_id=cell_id(2, 1)),
            seed=seed,
        )
        helped = bool(events(live, Stabilized) or events(live, HealingApplied))
        [intent] = [e for e in events(live, IntentSubmitted) if e.actor_id == second]
        checks = [e.succeeded for e in _of_ally(live, CheckRolled)]
        dying_still = checks == [False]
        assert intent.intent_type == ("help" if dying_still else "attack")
        assert dying_still or helped
        did.add(intent.intent_type)
    assert did == ({"attack"} if first == "priest" else {"attack", "help"})


def test_a_foe_leaves_its_own_dying_to_the_host() -> None:
    priest = _ally("priest", side="encounter", initiative=30)
    fallen = _ally(
        "commoner",
        entity_id="npc:down",
        side="encounter",
        hp_current=0,
        initiative=2,
        zone_id=cell_id(0, 2),
        like_a_character=True,
    )
    handle, live = start([pc()], seed=1, encounter=[priest, fallen])
    monster_turn(handle)
    assert not events(live, HealingApplied)


@pytest.mark.parametrize(
    ("hp", "fallen_at", "walked", "helps"),
    [
        (38, 6, 15, True),
        (1, 6, 10, False),  # the spirits drop it as it comes in
        (38, 8, 30, False),  # too far at half its Speed, so it Dashes at the priest instead
    ],
)
def test_an_ally_goes_to_the_dying_among_a_foes_spirit_guardians(
    hp: int, fallen_at: int, walked: int, helps: bool
) -> None:
    fallen = pc(DOWN, initiative=1, hp_current=0, zone_id=cell_id(fallen_at, 0))
    hero = pc(zone_id=cell_id(fallen_at + 1, 1), hp_current=300, hp_max=300)
    priest = foe(
        entity_id="mon:priest",
        monster_template_slug="priest",
        initiative=30,
        zone_id=cell_id(fallen_at + 1, 0),
    )
    commoner = _ally("commoner", hp_current=hp, zone_id=cell_id(2, 0))
    handle, live = start([hero, fallen], seed=1, encounter=[priest, commoner])
    monster_turn(handle)
    assert [e.spell_id for e in events(live, SpellCast)] == ["spirit-guardians"]
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert sum(e.distance_ft for e in _of_ally(live, ActorMoved)) == walked
    assert bool(_of_ally(live, CheckRolled)) == helps


@pytest.mark.parametrize(("spent", "left"), [(0, 2), (2, 0), (3, 0), (9, 0)])
def test_uses_spent_before_the_fight_are_gone(spent: int, left: int) -> None:
    ally = _ally("priest", uses_spent={"divine-aid": spent})
    fallen = pc(DOWN, initiative=1, hp_current=0, zone_id=cell_id(1, 2))
    handle, live = start([pc(), fallen], seed=1, encounter=[ally, foe(zone_id="1,1", initiative=0)])
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    healed = any(e.spell_id == "healing-word" for e in events(live, SpellCast))
    assert healed == (spent < 3)
    uses = get_live(handle).monster_action_uses_by_entity[ALLY]
    assert uses["divine-aid"].uses_remaining == {"divine-aid": left}


def _healed(live: _LiveCombat) -> list[str]:
    return [e.target_id for e in events(live, HealingApplied)]


@pytest.mark.parametrize("left", [1, 3, 9])
def test_a_badly_hurt_priest_heals_itself_and_fights_on(left: int) -> None:
    """With 3 of 38 Hit Points it used to run away with three uses of Divine Aid left."""
    live = _ally_turn(_ally("priest", hp_current=left), hp_current=5)
    assert _healed(live) == [ALLY]
    assert combatant(live, ALLY).hp_current > left
    assert [e.intent_type for e in _of_ally(live, IntentSubmitted)] == ["cast_spell"]
    assert not combatant(live, ALLY).has_fled


def test_a_priest_heals_the_worst_hurt_friend_and_still_acts() -> None:
    hurt = [
        pc("char:some", initiative=1, hp_current=10, zone_id=cell_id(1, 3)),
        pc("char:worst", initiative=1, hp_current=2, zone_id=cell_id(2, 3)),
    ]
    handle, live = start([pc(), *hurt], seed=1, encounter=[_ally("priest"), foe()])
    act(handle, "char:hero", intent_type="pass")
    monster_turn(handle)
    assert _healed(live) == ["char:worst"]
    assert _of_ally(live, IntentSubmitted)[0].intent_type == "cast_spell"


@pytest.mark.parametrize("left", [38, 3])
def test_the_dying_come_before_the_healer_itself(left: int) -> None:
    live = _ally_turn(_ally("priest", hp_current=left))
    assert _healed(live) == [DOWN]
    # Its one Bonus Action is spent, and it still wants to get away.
    assert combatant(live, ALLY).has_fled is (left == 3)


def test_who_has_no_healing_left_flees_and_gives_no_first_aid() -> None:
    live = _ally_turn(_ally("commoner", hp_current=1))
    assert not _healed(live)
    assert not _of_ally(live, CheckRolled)
    assert combatant(live, ALLY).has_fled


def test_the_wounded_foes_are_left_to_the_host() -> None:
    priest = _ally("priest", side="encounter", initiative=30, hp_current=3)
    handle, live = start([pc()], seed=1, encounter=[priest])
    monster_turn(handle)
    assert not _healed(live)
    assert combatant(live, ALLY).has_fled
