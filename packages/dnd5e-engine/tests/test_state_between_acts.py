"""What one act leaves behind for the next: a Shield's numbers, the slot of a held spell,
the Concentration of a mark that moved, who owns a condition, a use of Legendary
Resistance, a duplicate that is gone, and a combat that can still be frozen."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from dnd5e_engine import (
    CombatHandle,
    Defenses,
    GridScene,
    LiveCombatView,
    drain_pending_events,
    freeze_combat,
    get_actor_active_effects,
    get_live,
    release_combat,
    resolve_legendary_resistance,
    start_combat,
    thaw_combat,
)
from dnd5e_engine.events import (
    AttackRolled,
    CombatEvent,
    ConcentrationDropped,
    ConditionRemoved,
    DamageApplied,
    EffectApplied,
    EffectExpired,
    LegendaryResistanceUsed,
    SaveRolled,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import EncounterMemberSpec, PartyMemberSpec
from dnd5e_engine.testing import rng_factory
from dnd5e_engine.types.combat import Combatant
from tests.c21_support import act, foe, monster_turn, pc

HERO, WIZ, OTHER = "char:hero", "char:wiz", "char:other"
FOE, SECOND = "mon:foe", "mon:second"


class Dice(random.Random):
    """Every die shows ``face``, or its highest number where that is lower."""

    def __init__(self, face: int = 1) -> None:
        super().__init__(0)
        self.face = face

    def randint(self, a: int, b: int) -> int:
        return min(self.face, b)


def _start(
    party: list[PartyMemberSpec],
    *encounter: EncounterMemberSpec,
    dice: Dice | None = None,
    **kwargs: Any,
) -> CombatHandle:
    rolled = dice or Dice()
    with rng_factory(lambda _: rolled):
        result = asyncio.run(
            start_combat(
                session_id="between-acts",
                party=party,
                encounter=list(encounter) or [foe(ac=11)],
                grid_scene=GridScene(width=20, height=10),
                rng_seed=1,
                **kwargs,
            )
        )
    return result.handle


def _wizard(entity_id: str, *spells: str, **fields: Any) -> PartyMemberSpec:
    """A Wizard 17 with a spell save DC of 18 and one slot of each level up to 8."""
    base: dict[str, Any] = {
        "class_slug": "wizard",
        "character_level": 17,
        "intelligence": 18,
        "hp_current": 400,
        "hp_max": 400,
        "spells_known": list(spells),
        "spell_slots": dict.fromkeys(range(1, 9), 1),
    }
    return pc(entity_id, **(base | fields))


def _of[T: CombatEvent](told: list[CombatEvent], kind: type[T]) -> list[T]:
    return [e for e in told if isinstance(e, kind)]


def _member(view: LiveCombatView, entity_id: str) -> Combatant:
    return next(c for c in view.initiative if c.entity_id == entity_id)


# ── a Shield ─────────────────────────────────────────────────────────────────


def test_a_shield_put_on_keeps_what_the_sheet_says_of_it() -> None:
    handle = _start([pc(ac=16, base_speed=30)])
    defenses = Defenses(ac=18, ac_on_top=2, base_speed=20)
    act(handle, HERO, intent_type="don_shield", item_id="shield", defenses=defenses)
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)

    hero = _member(get_live(handle), HERO)
    assert "shield" in hero.equipment
    assert hero.shield_equipped
    assert (hero.ac, hero.ac_on_top, hero.base_speed) == (18, 2, 20)
    # The Speed is the budget of the hero's next turn.
    assert hero.movement_remaining == 20


# ── a spell cast with a higher slot ──────────────────────────────────────────


def test_a_repeated_save_hurts_as_hard_as_the_slot_of_the_cast() -> None:
    """SRD 5.2 Phantasmal Killer: "On a failed save, it takes the Psychic damage again",
    4d10, and "The damage increases by 1d10 for each spell slot level above 4"."""
    handle = _start([_wizard(WIZ, "phantasmal-killer")], foe(ac=11, hp_current=150))
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="phantasmal-killer",
        slot_level=6,
        target_id=FOE,
    )
    assert [e.amount for e in _of(drain_pending_events(handle), DamageApplied)] == [6]

    monster_turn(handle)
    told = drain_pending_events(handle)
    assert [e.succeeded for e in _of(told, SaveRolled)] == [False]
    assert [e.amount for e in _of(told, DamageApplied)] == [6]


# ── a mark that moved ────────────────────────────────────────────────────────


def test_dropped_concentration_ends_the_mark_on_its_new_target() -> None:
    ranger = pc(
        class_slug="ranger",
        character_level=5,
        dexterity=18,
        spells_known=["hunters-mark"],
        spell_slots={1: 1},
        equipment=("longbow",),
    )
    handle = _start(
        [ranger],
        foe(hp_current=1, hp_max=1),
        foe(entity_id=SECOND, zone_id=cell_id(3, 0), initiative=0),
        dice=Dice(face=15),
    )
    act(handle, HERO, intent_type="cast_spell", spell_id="hunters-mark", target_id=FOE)
    act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id=FOE)
    act(handle, HERO, intent_type="pass")
    while get_live(handle).initiative[get_live(handle).current_turn_index].entity_id != HERO:
        monster_turn(handle)
    assert FOE in get_live(handle).dead_ids
    act(handle, HERO, intent_type="move_mark", target_id=SECOND)
    [marked] = [
        e.effect
        for e in _of(drain_pending_events(handle), EffectApplied)
        if e.effect.target_id == SECOND
    ]
    assert get_live(handle).concentration_chain[HERO] == [(SECOND, marked.id, marked.origin)]

    act(handle, HERO, intent_type="drop_concentration")

    told = drain_pending_events(handle)
    assert [e.effect_name for e in _of(told, ConcentrationDropped)] == [marked.id]
    assert [(e.target_id, e.reason) for e in _of(told, EffectExpired)] == [
        (SECOND, "concentration_drop")
    ]
    assert HERO not in get_live(handle).concentration_chain
    act(handle, HERO, intent_type="attack", weapon_id="longbow", target_id=SECOND)
    damage = _of(drain_pending_events(handle), DamageApplied)
    assert [e.damage_type for e in damage] == ["piercing"]


# ── a condition that a failed repeat gave ────────────────────────────────────


def test_the_unconsciousness_of_a_second_failed_save_ends_with_sleep() -> None:
    """SRD 5.2 Sleep: "If the target fails the second save, the target has the Unconscious
    condition for the duration.\""""
    handle = _start([_wizard(WIZ, "sleep")])
    act(handle, WIZ, intent_type="cast_spell", spell_id="sleep", slot_level=1, target_id=FOE)
    for _ in range(3):
        if get_live(handle).initiative[get_live(handle).current_turn_index].entity_id == WIZ:
            act(handle, WIZ, intent_type="pass")
        monster_turn(handle)
    assert "unconscious" in get_live(handle).active_conditions[FOE]
    assert [e.statuses for e in get_actor_active_effects(handle, FOE)] == [{"unconscious"}]
    drain_pending_events(handle)

    act(handle, WIZ, intent_type="drop_concentration")

    removed = _of(drain_pending_events(handle), ConditionRemoved)
    assert (FOE, "unconscious") in [(e.target_id, e.condition) for e in removed]
    assert "unconscious" not in get_live(handle).active_conditions.get(FOE, set())
    assert "unconscious" not in [c.condition for c in _member(get_live(handle), FOE).conditions]


# ── Legendary Resistance ─────────────────────────────────────────────────────


@pytest.mark.parametrize("armed", [1, 2, 3])
def test_a_save_and_a_repeat_failed_in_one_act_cost_one_legendary_resistance(armed: int) -> None:
    """A dragon under Dominate Monster takes a Fireball: it fails the save against the
    Fireball, and the save that the damage asks it to repeat.

    Today both failures turn into successes for one use of the dragon's three, even with
    one use declared. SRD 5.2 Legendary Resistance: "If the monster fails a saving throw,
    it can choose to succeed instead", one use for each."""
    dragon = foe(monster_template_slug="adult-silver-dragon", ac=11)
    handle = _start(
        [
            # Out of the Fireball, which would break the Concentration first.
            _wizard(WIZ, "dominate-monster", zone_id=cell_id(12, 0)),
            _wizard(OTHER, "fireball", initiative=19, zone_id=cell_id(0, 1)),
        ],
        dragon,
    )
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="dominate-monster",
        slot_level=8,
        target_id=FOE,
    )
    assert [e.succeeded for e in _of(drain_pending_events(handle), SaveRolled)] == [False]
    for expected in range(1, armed + 1):
        assert resolve_legendary_resistance(handle, FOE) == expected

    act(handle, OTHER, intent_type="cast_spell", spell_id="fireball", slot_level=3, target_id=FOE)

    told = drain_pending_events(handle)
    assert [(s.cause, s.succeeded) for s in _of(told, SaveRolled) if s.target_id == FOE] == [
        ("activity", True),
        ("repeat", True),
    ]
    assert [e.uses_remaining for e in _of(told, LegendaryResistanceUsed)] == [2, 2]
    assert get_live(handle).legendary_resistances_by_entity[FOE] == 2
    # Each success takes one declaration while any is left; the new one joins the rest.
    assert resolve_legendary_resistance(handle, FOE) == max(armed - 2, 0) + 1


# ── Mirror Image ─────────────────────────────────────────────────────────────


def test_a_duplicate_destroyed_by_one_ray_is_gone_for_the_next() -> None:
    """SRD 5.2 Mirror Image: "roll a d6 for each of your remaining duplicates". The three
    rays of one Scorching Ray are three attacks."""
    handle = _start(
        [
            _wizard(WIZ, "mirror-image"),
            _wizard(OTHER, "scorching-ray", initiative=19, zone_id=cell_id(0, 1)),
        ],
        dice=Dice(face=15),
    )
    act(handle, WIZ, intent_type="cast_spell", spell_id="mirror-image", target_id=WIZ)
    drain_pending_events(handle)

    act(
        handle,
        OTHER,
        intent_type="cast_spell",
        spell_id="scorching-ray",
        slot_level=2,
        target_id=WIZ,
    )

    told = drain_pending_events(handle)
    rays = _of(told, AttackRolled)
    assert [(len(r.duplicate_dice), r.hit_duplicate) for r in rays] == [
        (3, True),
        (2, True),
        (1, True),
    ]
    assert [e.reason for e in _of(told, EffectExpired)] == ["expended"] * 3
    assert _of(told, DamageApplied) == []


# ── a frozen combat ──────────────────────────────────────────────────────────


def test_a_combat_holding_spells_and_host_callbacks_still_freezes() -> None:
    handle = _start(
        [_wizard(WIZ, "phantasmal-killer")],
        foe(ac=11, hp_current=150),
        choose_reaction=lambda offer: None,
    )
    act(
        handle,
        WIZ,
        intent_type="cast_spell",
        spell_id="phantasmal-killer",
        slot_level=4,
        target_id=FOE,
    )
    drain_pending_events(handle)

    frozen = freeze_combat(handle)
    before = get_live(handle)
    release_combat(handle)
    thawed = thaw_combat(frozen)

    assert get_live(thawed) == before
    # What the spell still owes is in the bytes too.
    monster_turn(thawed)
    assert [e.amount for e in _of(drain_pending_events(thawed), DamageApplied)] == [4]
