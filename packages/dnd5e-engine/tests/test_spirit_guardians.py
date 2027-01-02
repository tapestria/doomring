"""SRD 5.2 Spirit Guardians: an Emanation that moves with its caster while the spell lasts."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dnd5e_engine import (
    Adjudication,
    CombatHandle,
    PlayerIntent,
    adjudicate,
    freeze_combat,
    get_live,
    preview_area,
    thaw_combat,
)
from dnd5e_engine.combat.pushes import push_combatant
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    CastFailed,
    CombatantMoved,
    DamageApplied,
    MoveFailed,
    SaveRolled,
    SpellCast,
    TurnEnded,
    TurnStarted,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.testing import LiveCombat, registry
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, seat_summon, start

CLERIC, FRIEND, FOE = "char:cleric", "char:friend", "mon:foe"
SPELL = "spirit-guardians"


def _cleric(col: int = 10, **fields: Any) -> PartyMemberSpec:
    base: dict[str, Any] = {
        "class_slug": "cleric",
        "character_level": 9,
        "wisdom": 18,
        "spells_known": [SPELL, "bless", "thunderwave"],
        "spell_slots": {1: 4, 3: 3, 5: 1},
        "zone_id": cell_id(col, 5),
        "hp_current": 300,
        "hp_max": 300,
    }
    return pc(CLERIC, **(base | fields))


def _foe(col: int, row: int = 5, **fields: Any) -> EncounterMemberSpec:
    base = {"zone_id": cell_id(col, row), "hp_current": 900, "hp_max": 900, "base_speed": 30}
    return foe(**(base | fields))


def _begin(
    party: list[PartyMemberSpec], *foes: EncounterMemberSpec, seed: int = 3, **scene: Any
) -> tuple[CombatHandle, LiveCombat]:
    return start(
        party,
        seed=seed,
        encounter=list(foes),
        grid_scene=GridScene(**({"width": 40, "height": 11} | scene)),
    )


def _cast(handle: CombatHandle, **intent: Any) -> None:
    fields = {"intent_type": "cast_spell", "spell_id": SPELL, "slot_level": 3}
    act(handle, CLERIC, **(fields | intent))


def _go(handle: CombatHandle, who: str, col: int, row: int = 5) -> None:
    act(handle, who, intent_type="move", target_zone_id=cell_id(col, row))


def _pass(handle: CombatHandle, who: str) -> None:
    act(handle, who, intent_type="pass")


def _savers(live: LiveCombat, since: int = 0) -> list[str]:
    return [e.target_id for e in live.event_log[since:] if isinstance(e, SaveRolled)]


def _hero_foe(col: int, row: int = 5, **fields: Any) -> PartyMemberSpec:
    """A creature the test steers and the cleric doesn't spare: it acts second."""
    base = {"zone_id": cell_id(col, row), "initiative": 15, "hp_current": 900, "hp_max": 900}
    return pc(FRIEND, **(base | fields))


# ── The cast ─────────────────────────────────────────────────────────────────


def test_the_cast_catches_everyone_within_15_feet_but_the_casters_side() -> None:
    handle, live = _begin(
        [_cleric(), _hero_foe(11)],
        _foe(13),
        _foe(8, entity_id="mon:near"),
        _foe(14, entity_id="mon:far"),
    )
    _cast(handle)
    [area] = events(live, AreaTargeted)
    assert (area.shape, area.size_ft, area.origin) == ("emanation", 15, cell_id(10, 5))
    assert sorted(_savers(live)) == [FOE, "mon:near"]
    [emanation] = get_live(handle).emanations.values()
    assert emanation.owner_id == CLERIC
    assert emanation.spell_id == SPELL
    assert emanation.size_ft == 15
    assert emanation.affected_ids == {FOE, "mon:near"}
    assert emanation.spared_ids == {CLERIC, FRIEND}


def test_the_caster_names_who_is_spared() -> None:
    """ "you can designate creatures to be unaffected by it"."""
    handle, live = _begin([_cleric(), _hero_foe(11)], _foe(13), _foe(8, entity_id="mon:near"))
    _cast(handle, excluded_target_ids=[FOE])
    assert sorted(_savers(live)) == [FRIEND, "mon:near"]
    assert combatant(live, FRIEND).entity_id not in get_live(handle).emanations[CLERIC].spared_ids


def test_a_cast_with_nobody_near_waits_for_them() -> None:
    handle, live = _begin([_cleric()], _foe(30))
    _cast(handle)
    assert events(live, CastFailed) == []
    assert _savers(live) == []
    assert get_live(handle).emanations[CLERIC].affected_ids == set()


def test_the_preview_shows_whom_the_cast_would_catch() -> None:
    handle, _ = _begin([_cleric(), _hero_foe(11)], _foe(13), _foe(14, entity_id="mon:far"))
    intent = PlayerIntent(intent_type="cast_spell", spell_id=SPELL, slot_level=3)
    preview = preview_area(handle, actor_id=CLERIC, intent=intent)
    assert set(preview.affected_ids) == {FOE}


# ── Speed ────────────────────────────────────────────────────────────────────


def test_speed_is_halved_only_inside() -> None:
    """ "Any other creature's Speed is halved in the Emanation"."""
    handle, live = _begin([_cleric(), _hero_foe(12)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    assert combatant(live, FRIEND).movement_remaining == 15
    _go(handle, FRIEND, 16)
    assert [e.reason for e in events(live, MoveFailed)] == []
    # 5 feet of 15 to walk to the edge, 10 to the cell beyond: then 30 less those 10.
    assert combatant(live, FRIEND).movement_remaining == 10


def test_what_was_walked_outside_counts_against_the_halved_speed() -> None:
    """SRD 5.2: "subtract the distance already moved from the new speed. ... If the
    result is 0 or less, you can't use the new speed during the current move"."""
    handle, live = _begin([_cleric(), _hero_foe(17)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    assert combatant(live, FRIEND).movement_remaining == 30
    _go(handle, FRIEND, 13)  # 20 feet: past half of the Speed at the edge
    assert live.actor_zone[FRIEND] == cell_id(13, 5)
    assert combatant(live, FRIEND).movement_remaining == 0
    _go(handle, FRIEND, 12)
    assert [e.reason for e in events(live, MoveFailed)] == ["insufficient_movement"]
    act(handle, FRIEND, intent_type="dash")
    # 30 feet with the Dash, 20 of them gone.
    assert combatant(live, FRIEND).movement_remaining == 10


def test_a_way_the_halved_speed_cannot_pay_for_is_refused_whole() -> None:
    handle, live = _begin([_cleric(), _hero_foe(15)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    _go(handle, FRIEND, 11)  # 20 feet, 10 of them before the edge
    assert [e.reason for e in events(live, MoveFailed)] == ["insufficient_movement"]
    assert live.actor_zone[FRIEND] == cell_id(15, 5)
    assert combatant(live, FRIEND).movement_remaining == 30


def test_a_walk_past_it_goes_round() -> None:
    """Straight through is 30 feet too, and half of that more than it can pay."""
    handle, live = _begin([_cleric(), _hero_foe(13, row=9)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    _go(handle, FRIEND, 7, row=9)
    assert live.actor_zone[FRIEND] == cell_id(7, 9)
    assert _savers(live) == []


def test_the_speed_comes_back_when_the_spell_ends() -> None:
    """A creature inside kills the caster on its own turn, and walks on."""
    party = [_cleric(hp_current=1), _hero_foe(11)]
    handle, live = _begin(party, _foe(30))
    _cast(handle, excluded_target_ids=[])
    assert combatant(live, FRIEND).movement_remaining == 15
    act(handle, FRIEND, intent_type="attack", target_id=CLERIC, weapon_id="unarmed-strike")
    assert combatant(live, CLERIC).hp_current == 0
    assert get_live(handle).emanations == {}
    assert combatant(live, FRIEND).movement_remaining == 30


# ── The save ─────────────────────────────────────────────────────────────────


def test_whoever_walks_in_saves_once_a_turn() -> None:
    """ "whenever a creature enters the Emanation or ends its turn there ... only once per
    turn"."""
    handle, live = _begin([_cleric(), _hero_foe(15)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    assert _savers(live) == []
    _go(handle, FRIEND, 13)
    assert _savers(live) == [FRIEND]
    [entered] = [e for e in events(live, SaveRolled)]
    assert (entered.ability, entered.dc, entered.source_id) == ("wis", 16, SPELL)
    assert entered.source_entity_id == CLERIC
    # It moved in before the save, and the walk's report ends there.
    moved = events(live, ActorMoved)[-1]
    assert live.event_log.index(moved) < live.event_log.index(entered)
    _go(handle, FRIEND, 14)
    _go(handle, FRIEND, 13)
    _pass(handle, FRIEND)
    assert _savers(live) == [FRIEND]
    # The next turn it ends there again.
    monster_turn(handle)
    _pass(handle, CLERIC)
    _pass(handle, FRIEND)
    assert _savers(live) == [FRIEND, FRIEND]


def test_whoever_ends_a_turn_there_saves_before_it_ends() -> None:
    handle, live = _begin([_cleric(), _hero_foe(12)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    before = len(live.event_log)
    assert _savers(live) == [FRIEND]  # the cast, on the cleric's turn
    _pass(handle, FRIEND)
    assert _savers(live, before) == [FRIEND]
    log = live.event_log[before:]
    save = next(i for i, e in enumerate(log) if isinstance(e, SaveRolled))
    end = next(i for i, e in enumerate(log) if isinstance(e, TurnEnded) and e.actor_id == FRIEND)
    assert save < end


def test_it_moves_with_the_caster_and_catches_whom_it_reaches() -> None:
    """ "whenever the Emanation enters a creature's space"."""
    handle, live = _begin([_cleric()], _foe(20, base_speed=0))
    _cast(handle)
    monster_turn(handle)
    assert _savers(live) == []
    _go(handle, CLERIC, 16)
    assert _savers(live) == []
    _pass(handle, CLERIC)
    monster_turn(handle)
    _go(handle, CLERIC, 18)
    assert _savers(live) == [FOE]
    _go(handle, CLERIC, 16)  # and away
    assert get_live(handle).emanations[CLERIC].affected_ids == set()


def test_a_push_into_it_counts() -> None:
    handle, live = _begin([_cleric()], _foe(14, base_speed=0))
    _cast(handle)
    push_combatant(live, FOE, cell_id(15, 5), 5)
    assert events(live, CombatantMoved)
    assert _savers(live) == [FOE]


def test_the_damage_is_the_slots_and_half_on_a_save() -> None:
    """ "The damage increases by 1d8 for each spell slot level above 3"."""
    seen: dict[tuple[int, bool], list[int]] = {}
    for slot in (3, 5):
        for seed in range(1, 25):
            handle, live = _begin([_cleric(), _hero_foe(14)], _foe(30), seed=seed)
            _cast(handle, slot_level=slot, excluded_target_ids=[])
            _go(handle, FRIEND, 13)
            [save] = events(live, SaveRolled)
            [hit] = events(live, DamageApplied)
            assert hit.damage_type == "radiant"
            seen.setdefault((slot, save.succeeded), []).append(hit.amount)
    assert set(seen[3, False]) <= set(range(3, 25))
    assert set(seen[5, False]) <= set(range(5, 41))
    assert max(seen[5, False]) > 24
    assert max(seen[3, True]) <= 12
    assert max(seen[5, True]) <= 20


def test_a_player_chooses_the_damage_once_for_the_whole_spell() -> None:
    handle, live = _begin([_cleric(), _hero_foe(12)], _foe(30))
    _cast(handle, excluded_target_ids=[], damage_type="necrotic")
    _pass(handle, FRIEND)
    assert [e.damage_type for e in events(live, DamageApplied)] == ["necrotic", "necrotic"]


def test_two_of_them_force_one_save_and_halve_a_speed_once() -> None:
    """ "the effects of the same spell cast multiple times don't combine"."""
    second = _cleric(12).model_copy(update={"entity_id": "char:second", "initiative": 18})
    handle, live = _begin([_cleric(), second, _hero_foe(11)], _foe(30))
    _cast(handle, excluded_target_ids=["char:second"])
    fields = {"intent_type": "cast_spell", "spell_id": SPELL, "excluded_target_ids": [CLERIC]}
    act(handle, "char:second", slot_level=5, **fields)
    assert combatant(live, FRIEND).movement_remaining == 15
    before = len(live.event_log)
    _pass(handle, FRIEND)
    assert _savers(live, before) == [FRIEND]
    # "the most potent effect ... applies": the slot of level 5.
    [hit] = [e for e in live.event_log[before:] if isinstance(e, DamageApplied)]
    [save] = [e for e in live.event_log[before:] if isinstance(e, SaveRolled)]
    assert save.source_entity_id == "char:second"
    assert hit.roll is not None
    assert len(hit.roll.dice[0].faces) == 5


# ── How it ends ──────────────────────────────────────────────────────────────


def test_it_ends_with_concentration() -> None:
    handle, live = _begin([_cleric(), _hero_foe(12)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    _pass(handle, FRIEND)
    monster_turn(handle)
    act(handle, CLERIC, intent_type="cast_spell", spell_id="bless", target_ids=[CLERIC])
    assert get_live(handle).emanations == {}
    before = len(live.event_log)
    _pass(handle, FRIEND)
    assert _savers(live, before) == []


def test_a_recast_takes_the_place_of_the_first() -> None:
    handle, live = _begin([_cleric(), _hero_foe(12)], _foe(30))
    _cast(handle, excluded_target_ids=[])
    _pass(handle, FRIEND)
    monster_turn(handle)
    _cast(handle, slot_level=5, excluded_target_ids=[FRIEND])
    [emanation] = get_live(handle).emanations.values()
    assert emanation.spared_ids == {CLERIC, FRIEND}
    before = len(live.event_log)
    _pass(handle, FRIEND)
    assert _savers(live, before) == []


@pytest.mark.parametrize("dies", [False, True])
def test_a_push_through_a_corner_of_it_enters_it(dies: bool) -> None:
    """ "whenever a creature enters the Emanation": Thunderwave drives the foe 10 feet,
    over one cell of the area and out again. One that dies there lies there."""
    mage = {"spells_known": ["thunderwave"], "spell_slots": {1: 1}, "class_slug": "wizard"}
    hp = 17 if dies else 900
    for seed in range(1, 80):
        party = [_cleric(), _hero_foe(15, row=6, **mage)]
        handle, live = _begin(party, _foe(14, row=7, hp_current=hp, hp_max=hp), seed=seed)
        _cast(handle)
        assert _savers(live) == []
        wave = {"intent_type": "cast_spell", "spell_id": "thunderwave", "slot_level": 1}
        act(handle, FRIEND, target_id=FOE, **wave)
        pushed = [e.to_zone for e in events(live, CombatantMoved)]
        if pushed and (FOE in get_live(handle).dead_ids) is dies:
            break
    saves = [e.source_id for e in events(live, SaveRolled)]
    assert saves == ["thunderwave", SPELL]
    assert pushed == [cell_id(13, 8), cell_id(12, 9)][: 1 if dies else 2]
    assert live.actor_zone[FOE] == pushed[-1]


@pytest.mark.parametrize("slots", [(3, 5), (5, 3)])
def test_of_two_entered_at_once_the_stronger_one_counts(slots: tuple[int, int]) -> None:
    """SRD 5.2 Combining Spell Effects: "the most potent effect"."""
    other = _cleric().model_copy(
        update={"entity_id": FRIEND, "zone_id": cell_id(10, 6), "initiative": 15}
    )
    party = [_cleric(spell_slots={3: 1, 5: 1}, zone_id=cell_id(10, 4)), other]
    handle, live = _begin(party, _foe(15))
    act(handle, CLERIC, intent_type="cast_spell", spell_id=SPELL, slot_level=slots[0])
    act(handle, FRIEND, intent_type="cast_spell", spell_id=SPELL, slot_level=slots[1])
    monster_turn(handle)
    [save] = events(live, SaveRolled)
    assert save.source_entity_id == (CLERIC if slots[0] == 5 else FRIEND)


def test_a_creature_that_dies_walking_in_stops_there() -> None:
    handle, live = _begin(
        [_cleric()],
        _foe(16, hp_current=1, hp_max=1),
        _foe(38, entity_id="mon:other", base_speed=0),
    )
    _cast(handle)
    monster_turn(handle)
    assert FOE in get_live(handle).dead_ids
    assert live.actor_zone[FOE] in get_live(handle).emanations[CLERIC].cells
    assert events(live, TurnStarted)[-1].actor_id != FOE


def test_a_summon_that_drops_as_its_turn_ends_costs_nobody_a_turn() -> None:
    handle, live = _begin([_cleric(), _hero_foe(30)], _foe(35, initiative=14, base_speed=0))
    _cast(handle, excluded_target_ids=[])
    spirit = seat_summon(live, FRIEND, zone_id=cell_id(14, 5), hp=1)
    _pass(handle, FRIEND)
    _go(handle, spirit, 13)
    assert spirit not in [c.entity_id for c in live.initiative]
    assert get_live(handle).initiative[live.current_turn_index].entity_id == FOE


def test_a_summon_that_ends_its_turn_there_hands_on_the_turn() -> None:
    handle, live = _begin([_cleric(), _hero_foe(30)], _foe(35, initiative=14, base_speed=0))
    _cast(handle, excluded_target_ids=[])
    spirit = seat_summon(live, FRIEND, zone_id=cell_id(12, 5), hp=1)
    _pass(handle, FRIEND)
    assert events(live, TurnStarted)[-1].actor_id == spirit
    _pass(handle, spirit)
    assert [e.actor_id for e in events(live, TurnStarted)[-2:]] == [spirit, FOE]
    assert spirit not in [c.entity_id for c in live.initiative]


# ── What the server plays ────────────────────────────────────────────────────


def _priest(col: int, **fields: Any) -> EncounterMemberSpec:
    base = {
        "entity_id": "mon:priest",
        "name": "Priest",
        "monster_template_slug": "priest",
        "initiative": 25,
        "hp_current": 200,
        "hp_max": 200,
    }
    return _foe(col, **(base | fields))


def test_a_priest_the_server_plays_keeps_it_around_itself() -> None:
    party = [
        _hero_foe(11),
        _hero_foe(11, row=6, initiative=12).model_copy(update={"entity_id": "char:other"}),
    ]
    handle, live = _begin(party, _priest(10), _foe(9))
    monster_turn(handle)
    [cast] = events(live, SpellCast)
    assert cast.spell_id == SPELL
    assert sorted(_savers(live)) == [FRIEND, "char:other"]
    [emanation] = get_live(handle).emanations.values()
    assert emanation.spared_ids == {"mon:priest", FOE}
    assert combatant(live, FRIEND).movement_remaining == 15
    before = len(live.event_log)
    _pass(handle, FRIEND)
    assert _savers(live, before) == [FRIEND]


def test_a_monster_walks_no_farther_than_its_halved_speed() -> None:
    for seed in range(1, 6):
        handle, live = _begin([_cleric()], _foe(16), seed=seed)
        _cast(handle)
        monster_turn(handle)
        walked = sum(e.distance_ft for e in events(live, ActorMoved) if e.actor_id == FOE)
        assert live.topology.within_range(live.actor_zone[FOE], cell_id(10, 5), 5)
        assert walked == 25  # it needs the Dash: 15 to the edge, 30 at half Speed
        assert _savers(live) == [FOE]
        assert events(live, DamageApplied)


# ── Saved fights ─────────────────────────────────────────────────────────────


def test_a_frozen_fight_goes_on_as_it_would_have() -> None:
    handle, live = _begin([_cleric(), _hero_foe(15)], _foe(30))
    _cast(handle, excluded_target_ids=[])

    async def _drained() -> CombatHandle:
        while not live.event_queue.empty():
            live.event_queue.get_nowait()
        return thaw_combat(freeze_combat(handle))

    again = asyncio.run(_drained())
    for one in (handle, again):
        _go(one, FRIEND, 13)
        _pass(one, FRIEND)
    logs = [
        [e.model_dump(exclude={"event_uuid"}) for e in registry[one.handle_id].event_log[-8:]]
        for one in (handle, again)
    ]
    assert logs[0] == logs[1]


@pytest.mark.parametrize("target", [None, FOE])
def test_a_named_target_changes_nothing(target: str | None) -> None:
    """Hosts wrote the cast with a creature before the Emanation was one: their saved
    fights play on."""
    handle, live = _begin([_cleric()], _foe(12))
    _cast(handle, target_id=target)
    assert events(live, CastFailed) == []
    assert _savers(live)[0] == FOE


def test_the_dead_do_not_stand_in_it() -> None:
    handle, live = _begin([_cleric()], _foe(13), _foe(12, entity_id="mon:near"))
    _cast(handle)
    fall = {"kind": "damage", "amount": 900, "damage_type": "force", "reason": "It falls."}
    adjudicate(handle, Adjudication(target_id=FOE, **fall))
    assert live.dead_ids == {FOE}
    [emanation] = get_live(handle).emanations.values()
    assert emanation.affected_ids == {"mon:near"}
