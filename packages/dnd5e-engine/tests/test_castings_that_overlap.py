"""Several castings of one spell that stays on the ground. SRD 5.2 Combining Spell Effects: "the
effects of the same spell cast multiple times don't combine. Instead, the most potent effect [...]
applies while their durations overlap. The most recent effect applies if the castings are equally
potent". Two that lie apart are two spells."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine import CombatHandle, get_live
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    ConditionApplied,
    DamageApplied,
    SaveRolled,
)
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.testing import rng_factory
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start
from tests.test_spells_repeat_their_save import Dice

MIRA, IVO, BROM, FOE = "char:mira", "char:ivo", "char:brom", "mon:foe"
SRD = BundledAssetLoader()


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(SRD)
    yield
    set_lib_loader_for_tests(None)


def _begin(
    spell: str, *, brom: int, face: int = 20, foe_fields: dict[str, Any] | None = None
) -> tuple[CombatHandle, _LiveCombat, Dice]:
    """Two wizards with ``spell``, then Brom in row 5 with a Speed of 30 feet, then a foe that
    is far away. Each die shows ``face``."""
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    dice = Dice()
    dice.face = face
    caster: dict[str, Any] = {
        "class_slug": "wizard",
        "subclass_slug": "evoker",
        "character_level": 17,
        "intelligence": 18,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": [spell],
        "spell_slots": {level: 4, level + 1: 4},
    }
    much = {"hp_current": 900, "hp_max": 900}
    with rng_factory(lambda _: dice):
        handle, live = start(
            [
                pc(MIRA, **caster, zone_id=cell_id(8, 0)),
                pc(IVO, **caster, zone_id=cell_id(8, 10), initiative=18),
                pc(BROM, **much, zone_id=cell_id(brom, 5), initiative=15),
            ],
            seed=1,
            encounter=[
                foe(**({"zone_id": cell_id(38, 10), "base_speed": 0} | much | (foe_fields or {})))
            ],
            grid_scene=GridScene(width=40, height=11),
        )
    return handle, live, dice


def _cast(handle: CombatHandle, who: str, spell: str, col: int, up: int = 0, **rest: Any) -> None:
    level = SRD.get_spell(spell).level  # type: ignore[union-attr]
    cell = cell_id(col, 5)
    fields = {"spell_id": spell, "slot_level": level + up, "target_zone_id": cell} | rest
    act(handle, who, intent_type="cast_spell", **fields)
    _pass(handle, who)


def _pass(handle: CombatHandle, who: str) -> None:
    if get_live(handle).initiative[get_live(handle).current_turn_index].entity_id == who:
        act(handle, who, intent_type="pass")


def _go(handle: CombatHandle, who: str, col: int) -> None:
    act(handle, who, intent_type="move", target_zone_id=cell_id(col, 5))


def _saves(live: _LiveCombat, since: int = 0) -> list[tuple[str, str | None]]:
    """Who saved, and against whose casting."""
    return [
        (e.target_id, e.source_entity_id)
        for e in live.event_log[since:]
        if isinstance(e, SaveRolled)
    ]


# ── one over the other ───────────────────────────────────────────────────────


def test_two_beds_of_spikes_hurt_each_step_once() -> None:
    handle, live, _ = _begin("spike-growth", brom=18, face=1)
    _cast(handle, MIRA, "spike-growth", 12)
    _cast(handle, IVO, "spike-growth", 12)
    _go(handle, BROM, 15)
    assert [e.target_id for e in events(live, DamageApplied)] == [BROM, BROM]


def test_two_greases_ask_once_at_each_moment() -> None:
    handle, live, _ = _begin("grease", brom=15)
    _cast(handle, MIRA, "grease", 12, up=1)
    _cast(handle, IVO, "grease", 12)
    since = len(live.event_log)
    _go(handle, BROM, 12)
    # The higher slot, though it is the older one.
    assert _saves(live, since) == [(BROM, MIRA)]
    _pass(handle, BROM)
    assert _saves(live, since) == [(BROM, MIRA)] * 2


@pytest.mark.parametrize("spell", ["web", "sleet-storm"])
def test_two_castings_ask_once_as_a_turn_starts(spell: str) -> None:
    handle, live, _ = _begin(spell, brom=12)
    _cast(handle, MIRA, spell, 12)
    _cast(handle, IVO, spell, 12)
    # Equally potent: "the most recent effect applies".
    assert _saves(live) == [(BROM, IVO)]


def test_what_is_left_of_two_goes_on() -> None:
    handle, live, _ = _begin("web", brom=12)
    _cast(handle, MIRA, "web", 12)
    _cast(handle, IVO, "web", 12)
    _pass(handle, BROM)
    monster_turn(handle)
    _pass(handle, MIRA)
    act(handle, IVO, intent_type="drop_concentration")
    since = len(live.event_log)
    _pass(handle, IVO)
    assert _saves(live, since) == [(BROM, MIRA)]


# ── side by side ─────────────────────────────────────────────────────────────


def test_two_beams_apart_have_a_save_each() -> None:
    handle, live, _ = _begin("moonbeam", brom=9)
    _cast(handle, MIRA, "moonbeam", 12)
    _cast(handle, IVO, "moonbeam", 16)
    _go(handle, BROM, 12)
    assert _saves(live) == [(BROM, MIRA)]
    _go(handle, BROM, 15)
    assert _saves(live) == [(BROM, MIRA), (BROM, IVO)]
    # "A creature makes this save only once per turn", of each.
    _pass(handle, BROM)
    assert len(_saves(live)) == 2


def test_the_second_of_two_webs_catches_who_came_through_the_first() -> None:
    handle, live, _ = _begin("web", brom=9)
    _cast(handle, MIRA, "web", 12)
    _cast(handle, IVO, "web", 16)
    first, second = (ground.cells for ground in get_live(handle).grounds)
    assert not set(first) & set(second)
    since = len(live.event_log)
    act(handle, BROM, intent_type="dash")
    _go(handle, BROM, 14)
    assert _saves(live, since) == [(BROM, MIRA), (BROM, IVO)]


# ── two of one caster ────────────────────────────────────────────────────────


def test_grease_stays_beside_the_next_one() -> None:
    """It needs no concentration, and each has its minute."""
    handle, _, _ = _begin("grease", brom=38)
    _cast(handle, MIRA, "grease", 10)
    _pass(handle, IVO)
    _pass(handle, BROM)
    monster_turn(handle)
    _cast(handle, MIRA, "grease", 18)
    grounds = [ground.origin for ground in get_live(handle).grounds]
    assert grounds == [cell_id(10, 5), cell_id(18, 5)]


# ── whom it leaves alone ─────────────────────────────────────────────────────


def test_sculpt_spells_counts_for_the_later_saves_too() -> None:
    """ "The chosen creatures automatically succeed on their saving throws against the spell, and
    they take no damage if they would normally take half damage on a successful save."."""
    handle, live, _ = _begin("moonbeam", brom=12, face=1)
    _cast(handle, MIRA, "moonbeam", 12, excluded_target_ids=[BROM])
    [area] = events(live, AreaTargeted)
    assert area.excluded_ids == [BROM]
    _pass(handle, IVO)
    [ground] = get_live(handle).grounds
    assert ground.inside_ids == {BROM}
    _pass(handle, BROM)
    assert _saves(live) == []
    assert events(live, DamageApplied) == []


def test_a_beam_that_nobody_sculpted_counts_under_one_that_somebody_did() -> None:
    handle, live, _ = _begin("moonbeam", brom=12)
    _cast(handle, MIRA, "moonbeam", 12, up=1, excluded_target_ids=[BROM])
    _cast(handle, IVO, "moonbeam", 12)
    assert _saves(live) == [(BROM, IVO)]


@pytest.mark.parametrize(("slug", "held"), [("giant-spider", False), ("brown-bear", True)])
def test_webs_hold_nobody_who_walks_in_them(slug: str, held: bool) -> None:
    """Web Walker: "The spider ignores movement restrictions caused by webs"."""
    walker = {"monster_template_slug": slug, "zone_id": cell_id(15, 5), "base_speed": 30}
    handle, live, _ = _begin("web", brom=8, face=1, foe_fields=walker)
    _cast(handle, MIRA, "web", 14)
    [ground] = get_live(handle).grounds
    assert ground.inside_ids == {FOE}
    _pass(handle, IVO)
    _pass(handle, BROM)
    monster_turn(handle)
    webbed = [e for e in events(live, SaveRolled) if (e.target_id, e.source_id) == (FOE, "web")]
    assert bool(webbed) is held
    assert bool([e for e in events(live, ConditionApplied) if e.target_id == FOE]) is held
    steps = [e for e in events(live, ActorMoved) if e.actor_id == FOE]
    assert bool(steps) is not held
    # "movement restrictions": the webs cost it 5 feet a cell.
    assert {e.distance_ft for e in steps if e.to_zone in ground.cells} <= {5}


@pytest.mark.parametrize("slug", ["young-white-dragon", "young-red-dragon"])
def test_ice_costs_nothing_for_who_walks_on_it(slug: str) -> None:
    """Ice Walk: "Difficult Terrain composed of ice or snow doesn't cost it extra movement"."""
    walker = {"monster_template_slug": slug, "zone_id": cell_id(20, 5), "base_speed": 40}
    handle, live, _ = _begin("ice-storm", brom=2, foe_fields=walker)
    _cast(handle, MIRA, "ice-storm", 16)
    before = combatant(live, FOE).movement_remaining
    _pass(handle, IVO)
    _pass(handle, BROM)
    monster_turn(handle)
    walked = sum(e.distance_ft for e in events(live, ActorMoved) if e.actor_id == FOE)
    cells = 20 - int(live.actor_zone[FOE].split(",")[0])
    assert cells
    assert (walked == 5 * cells) is (slug == "young-white-dragon"), (walked, cells, before)
