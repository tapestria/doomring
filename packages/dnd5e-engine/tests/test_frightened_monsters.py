"""SRD 5.2 Frightened: "You can't willingly move closer to the source of fear." It holds for a
monster that the engine plays too."""

from __future__ import annotations

from typing import Any

from dnd5e_engine import GridScene
from dnd5e_engine.events import ActorMoved, AttackRolled, DashTaken
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import GridTopology, cell_id
from dnd5e_engine.types.effects import ActiveEffect
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, FRIEND, FOE = "char:hero", "char:friend", "mon:foe"
ROOM = GridScene(width=30, height=3)
GRID = GridTopology(ROOM)
AT_THE_HERO = cell_id(15, 1)


def _turn(
    slug: str,
    at: tuple[int, int],
    *,
    afraid: bool = True,
    friend: tuple[int, int] | None = None,
    **foe_fields: Any,
) -> _LiveCombat:
    """The turn of a ``slug`` that is Frightened of the hero at 15,1. The friend is hurt, so
    that a monster would rather take him."""
    party = [pc(HERO, zone_id=AT_THE_HERO)]
    if friend is not None:
        party.append(pc(FRIEND, initiative=19, hp_current=10, zone_id=cell_id(*friend)))
    fear = ActiveEffect(
        id="effect:fear",
        name="Fear",
        origin=f"cast:fear:{HERO}",
        target_id=FOE,
        statuses={"frightened"},
    )
    handle, live = start(
        party,
        seed=3,
        encounter=[foe(monster_template_slug=slug, zone_id=cell_id(*at), **foe_fields)],
        grid_scene=ROOM,
        active_effects=[fear] if afraid else [],
    )
    for member in party:
        act(handle, member.entity_id, intent_type="pass")
    monster_turn(handle)
    return live


def _distances(live: _LiveCombat) -> list[int]:
    """How far from the hero each step of the monster led on from and to."""
    walk = [e for e in events(live, ActorMoved) if e.actor_id == FOE]
    cells = [walk[0].from_zone, *(e.to_zone for e in walk)] if walk else []
    return [GRID.distance_ft(cell, AT_THE_HERO) or 0 for cell in cells]


def test_it_does_not_come_to_whom_it_fears() -> None:
    """A Wolf bites at 5 feet and has nothing else."""
    assert _distances(_turn("wolf", (9, 1), afraid=False))[-1] == 5
    live = _turn("wolf", (9, 1))
    assert _distances(live) == []
    assert events(live, DashTaken) == []


def test_beside_whom_it_fears_it_bites() -> None:
    live = _turn("wolf", (14, 1))
    assert [e.target_id for e in events(live, AttackRolled) if e.attacker_id == FOE] == [HERO]


def test_it_shoots_from_where_it_stands() -> None:
    """A Scout has a Longbow (150 feet)."""
    live = _turn("scout", (3, 1))
    shots = [e for e in events(live, AttackRolled) if e.attacker_id == FOE]
    assert {e.target_id for e in shots} == {HERO}
    distances = _distances(live)
    assert distances == sorted(distances)


def test_it_goes_for_somebody_else_without_coming_nearer() -> None:
    """The friend stands beyond the monster, and the hero is the nearer one."""
    live = _turn("wolf", (9, 1), friend=(3, 1))
    assert {e.target_id for e in events(live, AttackRolled) if e.attacker_id == FOE} == {FRIEND}
    distances = _distances(live)
    assert len(distances) > 1
    assert distances == sorted(distances)


def test_somebody_behind_whom_it_fears_is_safe() -> None:
    live = _turn("wolf", (9, 1), friend=(17, 1))
    assert _distances(live) == []


def test_it_flees_without_a_step_toward_whom_it_fears() -> None:
    """A monster with less than a tenth of its Hit Points runs from every enemy: here from the
    friend beside it, and unafraid that is toward the hero."""
    hurt = {"friend": (3, 1), "hp_current": 9, "hp_max": 100}
    unafraid = _distances(_turn("wolf", (4, 1), afraid=False, **hurt))
    assert unafraid[-1] < unafraid[0]
    distances = _distances(_turn("wolf", (4, 1), **hurt))
    assert len(distances) > 1
    assert distances == sorted(distances)
