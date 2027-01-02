"""Turn Undead (SRD 5.2 Cleric 2): "Each Undead of your choice within 30 feet of you must
make a Wisdom saving throw. If the creature fails its save, it has the Frightened and
Incapacitated conditions for 1 minute. For that duration, it tries to move as far from you as
it can on its turns. This effect ends early on the creature if it takes any damage, if you
have the Incapacitated condition, or if you die." Sear Undead (Cleric 5): "Each Undead that
fails its saving throw against that use of Turn Undead takes Radiant damage equal to the
roll's total. This damage doesn't end the turn effect."
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dnd5e_engine import (
    Adjudication,
    PlayerIntent,
    adjudicate,
    end_combat,
    get_live,
    preview_area,
    start_combat,
)
from dnd5e_engine.events import (
    ActorMoved,
    AttackRolled,
    CastFailed,
    DamageApplied,
    EffectExpired,
    SaveRolled,
)
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import GridScene
from dnd5e_engine.testing import registry
from dnd5e_engine.views import LiveCombatView
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

CLERIC: dict[str, Any] = {
    "class_slug": "cleric",
    "character_level": 2,
    "wisdom": 16,
    "strength": 16,
    "equipment": ["mace"],
}
TURN = {
    "intent_type": "use_feature",
    "feature_id": "channel-divinity-cleric",
    "activity_id": "aOptL5pMaj3WtR8S",
}


def undead(name: str = "foe", at: tuple[int, int] = (3, 0), **fields: Any):
    base = {"creature_type": "undead", "zone_id": cell_id(*at)}
    return foe(entity_id=f"mon:{name}", name=name.title(), **(base | fields))


def turned(*encounter: Any, **hero: Any):
    """A fight whose cleric has just turned every Undead of ``encounter`` that is in reach."""
    for seed in range(1, 80):
        handle, live = start([pc(**(CLERIC | hero))], seed=seed, encounter=list(encounter))
        act(handle, "char:hero", **TURN)
        saves = events(live, SaveRolled)
        if saves and not any(save.succeeded for save in saves):
            return handle, live
    raise AssertionError("no seed fails every save")


def conditions(live: Any, entity_id: str) -> set[str]:
    return {c.condition for c in combatant(live, entity_id).conditions}


def test_each_undead_foe_within_30_feet_saves_and_nobody_else() -> None:
    friend = undead("friend", (0, 1), side="party")
    living = foe(entity_id="mon:living", creature_type="humanoid")
    _, live = turned(undead("near", (6, 0)), undead("far", (7, 0)), living, friend)
    [save] = events(live, SaveRolled)
    assert (save.target_id, save.ability, save.dc) == ("mon:near", "wis", 13)
    assert conditions(live, "mon:near") == {"frightened", "incapacitated"}
    assert not conditions(live, "mon:far") | conditions(live, "mon:living")
    counters = live.custom_counters_by_entity["char:hero"]
    assert counters["feature_use:channel-divinity-cleric"]["spent"] == 1
    assert LiveCombatView.from_live(live).turned_by_entity == {"mon:near": ["char:hero"]}


def test_the_cleric_chooses_and_no_use_is_left_after_two() -> None:
    handle, live = start(
        [pc(**CLERIC)], seed=1, encounter=[undead("a"), undead("b", (4, 0), base_speed=0)]
    )
    chosen = TURN | {"excluded_target_ids": ("mon:a",)}
    area = preview_area(handle, "char:hero", PlayerIntent(**chosen))
    assert area is not None
    assert area.affected_ids == ("mon:b",)
    for _ in range(3):
        act(handle, "char:hero", **chosen)
        while live.current_actor_id != "char:hero":
            monster_turn(handle)
    assert [s.target_id for s in events(live, SaveRolled)] == ["mon:b", "mon:b"]
    assert events(live, CastFailed)[-1].reason == "no_uses_remaining"


def test_a_turned_creature_runs_does_nothing_else_and_nobody_strikes_after_it() -> None:
    handle, live = turned(undead(at=(1, 0)))
    monster_turn(handle)
    moved = events(live, ActorMoved)
    assert {m.actor_id for m in moved} == {"mon:foe"}
    assert live.actor_zone["mon:foe"].startswith("7,")
    assert not events(live, AttackRolled)
    assert combatant(live).reaction_available
    assert conditions(live, "mon:foe") == {"frightened", "incapacitated"}


def test_a_prone_one_gets_up_and_runs() -> None:
    handle, live = turned(undead(at=(1, 0)))
    adjudicate(
        handle,
        Adjudication(kind="condition", target_id="mon:foe", condition="prone", reason="a push"),
    )
    monster_turn(handle)
    assert "prone" not in conditions(live, "mon:foe")
    assert live.actor_zone["mon:foe"].startswith("4,")


def test_it_runs_into_the_corner_and_not_past_the_cleric() -> None:
    for seed in range(1, 80):
        started = asyncio.run(
            start_combat(
                session_id=f"turned-{seed}",
                party=[pc(**CLERIC, zone_id=cell_id(3, 0))],
                encounter=[undead(at=(1, 0))],
                grid_scene=GridScene(width=12, height=2),
                rng_seed=seed,
            )
        )
        live = registry[started.handle.handle_id]
        act(started.handle, "char:hero", **TURN)
        if conditions(live, "mon:foe"):
            break
    monster_turn(started.handle)
    assert live.actor_zone["mon:foe"].startswith("0,")


def test_no_step_of_the_run_leads_closer_to_the_cleric() -> None:
    """The only way on past the bend is 5 feet nearer: "can't willingly move closer"."""
    way = [(12, 5), (13, 5), (14, 5), (15, 5), (15, 6), (15, 7), (14, 7), (14, 8), (14, 9)]
    way += [(15, 9), (16, 9), (17, 9), (18, 9)]
    open_cells = {(10, 5), (11, 5), *way}
    walls = [cell_id(c, r) for c in range(20) for r in range(11) if (c, r) not in open_cells]
    scene = GridScene(width=20, height=11, blocked_cells=walls)
    for seed in range(1, 80):
        started = asyncio.run(
            start_combat(
                session_id=f"bend-{seed}",
                party=[pc(**CLERIC, zone_id=cell_id(10, 5))],
                encounter=[undead(at=(12, 5), base_speed=60)],
                grid_scene=scene,
                rng_seed=seed,
            )
        )
        live = registry[started.handle.handle_id]
        act(started.handle, "char:hero", **TURN)
        if conditions(live, "mon:foe"):
            break
    monster_turn(started.handle)
    assert live.actor_zone["mon:foe"] == cell_id(15, 5)


def test_any_damage_ends_it_and_the_creature_fights_again() -> None:
    handle, live = turned(undead(at=(1, 0), damage_dice="1d4"))
    adjudicate(
        handle,
        Adjudication(
            kind="damage", target_id="mon:foe", amount=1, damage_type="fire", reason="a torch"
        ),
    )
    assert [e.reason for e in events(live, EffectExpired)] == ["damage"]
    assert not conditions(live, "mon:foe")
    monster_turn(handle)
    assert [r.attacker_id for r in events(live, AttackRolled)] == ["mon:foe"]


@pytest.mark.parametrize(
    ("happens", "reason"),
    [
        ({"kind": "condition", "condition": "stunned"}, "incapacitated"),
        ({"kind": "damage", "amount": 30, "damage_type": "fire"}, "incapacitated"),
        ({"kind": "damage", "amount": 90, "damage_type": "fire"}, "source_dead"),
    ],
)
def test_it_ends_with_the_cleric(happens: dict[str, Any], reason: str) -> None:
    handle, live = turned(undead())
    adjudicate(handle, Adjudication(target_id="char:hero", reason="a trap", **happens))
    assert [e.reason for e in events(live, EffectExpired)] == [reason]
    assert not conditions(live, "mon:foe")


def test_it_lasts_a_minute() -> None:
    handle, live = turned(undead())
    # The turn it was used on is the first of ten rounds.
    for _ in range(9):
        assert conditions(live, "mon:foe")
        monster_turn(handle)
        act(handle, "char:hero", intent_type="pass")
    assert not conditions(live, "mon:foe")
    assert [e.reason for e in events(live, EffectExpired)] == ["duration"]


@pytest.mark.parametrize(("wisdom", "dice"), [(16, 3), (8, 1)])
def test_sear_undead_burns_each_that_fails_and_leaves_it_turned(wisdom: int, dice: int) -> None:
    for seed in range(1, 80):
        hero = pc(**(CLERIC | {"character_level": 5, "wisdom": wisdom}))
        crowd = [undead("a"), undead("b", (4, 0)), undead("c", (5, 0))]
        handle, live = start([hero], seed=seed, encounter=crowd)
        act(handle, "char:hero", **TURN)
        if [s.succeeded for s in events(live, SaveRolled)] == [False, False, True]:
            break
    burns = [b for b in events(live, DamageApplied) if b.amount]
    assert [b.target_id for b in burns] == ["mon:a", "mon:b"]
    assert {b.damage_type for b in burns} == {"radiant"}
    assert burns[0].amount == burns[1].amount
    assert dice <= burns[0].amount <= 8 * dice
    assert conditions(live, "mon:a") == conditions(live, "mon:b") == {"frightened", "incapacitated"}
    assert not conditions(live, "mon:c")


def test_an_undead_immune_to_fear_is_still_turned() -> None:
    handle, live = turned(undead(condition_immunities=["frightened"]))
    assert conditions(live, "mon:foe") == {"incapacitated"}
    monster_turn(handle)
    assert events(live, ActorMoved)


def test_an_ally_leaves_the_turned_alone_unless_told() -> None:
    ally = foe(
        entity_id="npc:ally", name="Ally", side="party", initiative=10, zone_id=cell_id(4, 1)
    )
    standing = foe(entity_id="mon:living", creature_type="humanoid", zone_id=cell_id(4, 2))
    weak = undead(at=(4, 0), hp_current=5)
    handle, live = turned(weak, standing, ally)
    monster_turn(handle)
    assert [r.target_id for r in events(live, AttackRolled)] == ["mon:living"]
    handle, live = turned(weak, ally)
    monster_turn(handle)
    assert not events(live, AttackRolled)
    assert not events(live, ActorMoved)
    assert asyncio.run(end_combat(handle)).outcome.ended_reason == "flee"
    handle, live = turned(weak, ally)
    monster_turn(handle, target_id="mon:foe")
    assert [r.target_id for r in events(live, AttackRolled)] == ["mon:foe"]


# ── With Spirit Guardians ────────────────────────────────────────────────────

GUARDED: dict[str, Any] = {
    "character_level": 5,
    "spells_known": ["spirit-guardians"],
    "spell_slots": {3: 2},
}
GUARD = {"intent_type": "cast_spell", "spell_id": "spirit-guardians", "slot_level": 3}


def turned_among_spirits(**runner: Any):
    """An Undead 10 feet from a cleric who cast Spirit Guardians and has just turned it."""
    for seed in range(1, 80):
        party = [pc(**(CLERIC | GUARDED))]
        handle, live = start(party, seed=seed, encounter=[undead(at=(2, 0), **runner)])
        act(handle, "char:hero", **GUARD)
        monster_turn(handle)
        act(handle, "char:hero", **TURN)
        if live.current_actor_id == "mon:foe" and "incapacitated" in conditions(live, "mon:foe"):
            return handle, live
    raise AssertionError("no seed turns it")


def test_a_turned_creature_that_gets_out_of_the_spirits_stays_turned() -> None:
    handle, live = turned_among_spirits()
    before = len(live.event_log)
    monster_turn(handle)
    walked = sum(e.distance_ft for e in live.event_log[before:] if isinstance(e, ActorMoved))
    assert walked == 30  # its whole Speed again, once it is out
    assert not [e for e in live.event_log[before:] if isinstance(e, SaveRolled)]
    assert conditions(live, "mon:foe") == {"frightened", "incapacitated"}


def test_one_that_ends_its_turn_among_the_spirits_is_turned_no_longer() -> None:
    handle, live = turned_among_spirits(base_speed=5)
    before = len(live.event_log)
    monster_turn(handle)
    [save] = [e for e in live.event_log[before:] if isinstance(e, SaveRolled)]
    assert save.source_id == "spirit-guardians"
    assert not conditions(live, "mon:foe")
    assert get_live(handle).turned_by_entity == {}


def test_a_run_into_another_clerics_spirits_ends_there() -> None:
    """Hurt on the way, it stops running, and fights with the movement it has left."""
    friend = pc("char:friend", **(CLERIC | GUARDED), initiative=30, zone_id=cell_id(9, 0))
    for seed in range(1, 80):
        party = [friend, pc(**CLERIC)]
        encounter = [undead(at=(3, 0), base_speed=60)]
        handle, live = start(party, seed=seed, encounter=encounter)
        act(handle, "char:friend", **GUARD)
        act(handle, "char:hero", **TURN)
        if not conditions(live, "mon:foe"):
            continue
        monster_turn(handle)
        kinds = [type(e) for e in live.event_log if getattr(e, "source_id", "") != "sear-undead"]
        ran = kinds.index(ActorMoved)
        assert not conditions(live, "mon:foe")
        assert kinds[ran:].index(SaveRolled) < kinds[ran:].index(AttackRolled)
        assert live.actor_zone["mon:foe"] in {cell_id(8, 0), cell_id(8, 1)}
        return
    raise AssertionError("no seed turns it")


def test_an_ally_spares_the_turned_when_it_casts_spirit_guardians() -> None:
    priest = foe(
        entity_id="npc:ally",
        entity_type="NPC",
        side="party",
        monster_template_slug="priest",
        initiative=10,
        zone_id=cell_id(1, 1),
    )
    living = foe(entity_id="mon:living", creature_type="humanoid", zone_id=cell_id(2, 1))
    handle, _ = turned(undead(at=(6, 0)), living, priest)
    monster_turn(handle)
    [emanation] = get_live(handle).emanations.values()
    assert emanation.spared_ids == {"char:hero", "npc:ally", "mon:foe"}
    assert emanation.affected_ids == {"mon:living"}
