"""SRD 5.2 Aid: "Each target's Hit Point maximum and current Hit Points increase by 5 for the
duration." Death Ward: "The first time the target would drop to 0 Hit Points before the spell
ends, the target instead drops to 1 Hit Point, and the spell ends." """

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import ActiveEffect, CombatHandle, get_live
from dnd5e_engine.events import DamageApplied, Death, EffectApplied, EffectExpired, Unconscious
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.types.effects import ActiveEffectDuration
from tests.c21_support import act, cleric, events, foe, monster_turn, start

HERO = "char:cleric"


def _start(seed: int = 1, *, foes: Any = None, **fields: Any) -> tuple[CombatHandle, _LiveCombat]:
    spells = {"spells_known": ["aid", "death-ward"], "spell_slots": {2: 2, 3: 1, 4: 1}}
    effects = fields.pop("active_effects", ())
    hero = cleric(**(spells | fields))
    return start([hero], seed=seed, encounter=foes, active_effects=effects)


def _cast(handle: CombatHandle, spell: str, slot: int) -> None:
    while (view := get_live(handle)).initiative[view.current_turn_index].entity_id != HERO:
        monster_turn(handle)
    act(handle, HERO, intent_type="cast_spell", spell_id=spell, target_id=HERO, slot_level=slot)


def _hp(handle: CombatHandle) -> tuple[int, int]:
    """Hit Points and their maximum."""
    hero = next(c for c in get_live(handle).initiative if c.entity_id == HERO)
    assert hero.hp_current == get_live(handle).tracked_hp[HERO]
    return hero.hp_current, hero.hp_max


def _weak() -> list[Any]:
    """A foe that is far away and does nothing."""
    return [foe(zone_id="9,9", base_speed=0)]


def _landed(spell: str, slot: int) -> ActiveEffect:
    handle, live = _start(foes=_weak())
    _cast(handle, spell, slot)
    return events(live, EffectApplied)[0].effect


@pytest.mark.parametrize(("slot", "more"), [(2, 5), (3, 10)])
def test_aid_raises_the_maximum_and_the_hit_points_of_somebody_unhurt(slot: int, more: int) -> None:
    handle, _ = _start(foes=_weak())
    _cast(handle, "aid", slot)
    assert _hp(handle) == (40 + more, 40 + more)


def test_aid_cast_twice_counts_once_and_the_higher_wins() -> None:
    handle, _ = _start(foes=_weak(), hp_current=20)
    _cast(handle, "aid", 3)
    assert _hp(handle) == (30, 50)
    _cast(handle, "aid", 2)
    assert _hp(handle) == (35, 50)


def test_aid_from_before_the_fight_raises_the_maximum_until_it_ends() -> None:
    aid = _landed("aid", 2)
    lasting = aid.model_copy(update={"duration": ActiveEffectDuration(turns=1)})
    handle, _ = _start(foes=_weak(), hp_current=45, active_effects=[lasting])
    assert _hp(handle) == (45, 45)
    act(handle, HERO, intent_type="pass")
    assert _hp(handle) == (40, 40)


def _brute(**fields: Any) -> list[Any]:
    return [foe(attack_bonus=60, damage_dice="6d1+20", **fields)]


def _hits(live: _LiveCombat) -> int:
    return sum(e.target_id == HERO for e in events(live, DamageApplied))


@pytest.mark.parametrize("before", [False, True])
def test_death_ward_leaves_one_hit_point_once(before: bool) -> None:
    ward = [_landed("death-ward", 4)] if before else []
    for seed in range(1, 40):
        handle, live = _start(seed, foes=_brute(), hp_current=20, active_effects=ward)
        if not before:
            _cast(handle, "death-ward", 4)
        else:
            act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        if _hits(live) == 1:
            break
    assert _hp(handle) == (1, 40)
    [ended] = events(live, EffectExpired)
    assert (ended.reason, ended.source and ended.source.id) == ("expended", "death-ward")
    assert not any(e.is_overkill for e in events(live, DamageApplied) if e.target_id == HERO)
    assert not events(live, Unconscious)
    while _hits(live) == 1:
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
    assert events(live, Unconscious)


def test_death_ward_waits_for_the_whole_of_a_hit_and_for_massive_damage() -> None:
    """A hit of two damage types is one drop to 0 Hit Points, however much of it is left over."""
    ward = [_landed("death-ward", 4)]
    for seed in range(1, 40):
        balor = [foe(monster_template_slug="balor", ac=19, hp_current=287, hp_max=287)]
        handle, live = _start(seed, foes=balor, hp_current=3, hp_max=4, active_effects=ward)
        act(handle, HERO, intent_type="pass")
        monster_turn(handle)
        parts = [e for e in events(live, DamageApplied) if e.target_id == HERO]
        if any(e.hit_continues for e in parts):
            break
    first = live.event_log.index(events(live, EffectExpired)[0])
    whole = [e for e in live.event_log[:first] if isinstance(e, DamageApplied)]
    assert [part.hit_continues for part in whole] == [True, False]
    assert not [e for e in live.event_log[:first] if isinstance(e, Death | Unconscious)]
