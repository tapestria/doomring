"""Brutal Strike (SRD 5.2 Barbarian 9): "If you use Reckless Attack, you can forgo any Advantage
on one Strength-based attack roll of your choice on your turn. The chosen attack roll mustn't have
Disadvantage. If the chosen attack roll hits, the target takes an extra 1d10 damage of the same
type dealt by the weapon or Unarmed Strike, and you can cause one Brutal Strike effect of your
choice." Improved Brutal Strike adds two effects at 13; at 17 the extra damage is 2d10, and "you
can use two different Brutal Strike effects".
"""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine import Adjudication, adjudicate
from dnd5e_engine.events import (
    ActorMoved,
    AttackFailed,
    AttackRolled,
    CombatantMoved,
    DamageApplied,
    EffectExpired,
    IntentSubmitted,
    SaveRolled,
)
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.specs import PartyMemberSpec
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start, wizard

HERO, FOE = "char:hero", "mon:foe"
BRUTE = {"attack_bonus": 5, "damage_dice": "1d4", "damage_type": "bludgeoning"}


def barbarian(level: int = 9, entity_id: str = HERO, **fields: Any) -> PartyMemberSpec:
    return pc(
        entity_id,
        class_slug="barbarian",
        character_level=level,
        equipment=["greataxe", "handaxe", "shortbow", "dart"],
        **({"strength": 18, "dexterity": 14, "hp_current": 300, "hp_max": 300} | fields),
    )


def strike(handle: Any, *blows: str, reckless: bool = True, by: str = HERO, **intent: Any) -> None:
    rider = {"feature_id": "reckless-attack"} if reckless else {}
    base = {"intent_type": "attack", "target_id": FOE, "weapon_id": "greataxe"}
    act(handle, by, **(base | rider | {"brutal_strike": blows} | intent))


def rolls(live: _LiveCombat, attacker: str = HERO) -> list[AttackRolled]:
    return [r for r in events(live, AttackRolled) if r.attacker_id == attacker]


def dice(damage: DamageApplied) -> list[int]:
    assert damage.roll is not None
    return sorted(group.die_size for group in damage.roll.dice for _ in group.faces)


@pytest.mark.parametrize("first", [True, False])
def test_one_attack_of_the_turn_gives_up_its_advantage_for_a_die(first: bool) -> None:
    handle, live = start([barbarian()], seed=2)
    strike(handle, *(("hamstring-blow",) if first else ()))
    strike(handle, *(() if first else ("hamstring-blow",)), reckless=False)
    brutal, plain = (0, 1) if first else (1, 0)
    assert [r.is_hit for r in rolls(live)] == [True, True]
    assert (rolls(live)[brutal].advantage, rolls(live)[brutal].causes) == (
        "normal",
        ["Brutal Strike"],
    )
    assert (rolls(live)[plain].advantage, rolls(live)[plain].causes) == (
        "advantage",
        ["Reckless Attack"],
    )
    damage = events(live, DamageApplied)
    assert dice(damage[brutal]) == [10, 12]
    assert dice(damage[plain]) == [12]
    assert {d.damage_type for d in damage} == {"slashing"}


def test_it_is_for_one_attack_a_turn() -> None:
    handle, live = start([barbarian()], seed=2)
    strike(handle, "hamstring-blow")
    strike(handle, "hamstring-blow", reckless=False)
    assert [f.reason for f in events(live, AttackFailed)] == ["used_this_turn"]
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    strike(handle, "hamstring-blow")
    assert [r.causes for r in rolls(live)] == [["Brutal Strike"]] * 2


@pytest.mark.parametrize(
    ("level", "blows", "how", "reason"),
    [
        (8, ("hamstring-blow",), {}, "feature_not_granted"),
        (9, ("sundering-blow",), {}, "feature_not_granted"),
        (13, ("sundering-blow", "hamstring-blow"), {}, "one_effect"),
        (9, ("hamstring-blow",), {"reckless": False}, "not_reckless"),
        (9, ("hamstring-blow",), {"weapon_id": "shortbow"}, "no_strength_attack"),
    ],
)
def test_a_refusal_spends_nothing(
    level: int, blows: tuple[str, ...], how: dict[str, Any], reason: str
) -> None:
    handle, live = start([barbarian(level)], seed=2)
    strike(handle, *blows, **how)
    assert [f.reason for f in events(live, AttackFailed)] == [reason]
    assert rolls(live) == []
    assert combatant(live).action_available
    assert not combatant(live).reckless


def test_a_roll_with_disadvantage_is_an_ordinary_one() -> None:
    """The Handaxe flies 25 feet, past its normal range of 20."""
    handle, live = start([barbarian()], seed=2, encounter=[foe(zone_id=cell_id(5, 0))])
    strike(handle, "forceful-blow", weapon_id="handaxe")
    (roll,) = rolls(live)
    assert roll.is_hit
    assert "Brutal Strike" not in roll.causes
    assert dice(events(live, DamageApplied)[0]) == [6]
    assert events(live, CombatantMoved) == []
    # The turn's Brutal Strike is still there.
    act(handle, HERO, intent_type="move", target_zone_id=cell_id(4, 0))
    strike(handle, "forceful-blow", reckless=False)
    assert rolls(live)[-1].causes == ["Brutal Strike"]


def _forceful(to: str | None, **foe_fields: Any) -> _LiveCombat:
    """A Forceful Blow at 0,0 on the foe at 1,0, with another foe beside the barbarian."""
    guard = foe(entity_id="mon:guard", zone_id=cell_id(0, 1), **BRUTE)
    handle, live = start([barbarian()], seed=2, encounter=[foe(**foe_fields), guard])
    strike(handle, "forceful-blow", target_zone_id=to)
    return live


def test_a_forceful_blow_pushes_15_feet_and_the_barbarian_may_follow() -> None:
    live = _forceful(cell_id(3, 0))
    (pushed,) = events(live, CombatantMoved)
    assert (pushed.actor_id, pushed.distance_ft, pushed.to_zone) == (FOE, 15, cell_id(4, 0))
    # "up to half your Speed straight toward the target without provoking Opportunity Attacks"
    assert sum(m.distance_ft for m in events(live, ActorMoved)) == 15
    assert live.actor_zone[HERO] == cell_id(3, 0)
    assert rolls(live, "mon:guard") == []
    # It is a move of its own, and the turn's is whole.
    assert combatant(live).movement_remaining == 30
    assert not combatant(live).disengaging_this_turn


@pytest.mark.parametrize("to", [None, cell_id(0, 2), cell_id(2, 1), cell_id(3, 2), cell_id(4, 0)])
def test_the_barbarian_stays_where_the_way_isnt_toward_the_target(to: str | None) -> None:
    live = _forceful(to)
    assert live.actor_zone[FOE] == cell_id(4, 0)
    assert live.actor_zone[HERO] == cell_id(0, 0)


def test_a_killing_blow_pushes_nobody() -> None:
    live = _forceful(None, hp_current=1, hp_max=1)
    assert live.actor_zone[FOE] == cell_id(1, 0)


def test_two_hamstring_blows_take_15_feet_once() -> None:
    """The foe 20 feet away has a Speed of 30 and needs 15 to strike back."""
    other = "char:other"
    party = [barbarian(), barbarian(entity_id=other, initiative=19, zone_id=cell_id(0, 1))]
    target = foe(zone_id=cell_id(4, 0), **BRUTE)
    handle, live = start(party, seed=2, encounter=[target])
    for who in (HERO, other):
        strike(handle, "hamstring-blow", by=who, weapon_id="handaxe")
        act(handle, who, intent_type="pass")
    assert [r.is_hit for r in (*rolls(live), *rolls(live, other))] == [True, True]
    assert [e.id for e in live.active_effects[FOE]] == ["effect:hamstrung"]
    monster_turn(handle)
    assert sum(m.distance_ft for m in events(live, ActorMoved)) == 15
    assert len(rolls(live, FOE)) == 1
    # "until the start of your next turn": of the one whose blow it was.
    assert live.active_effects[FOE]
    act(handle, HERO, intent_type="pass")
    assert not live.active_effects.get(FOE)


def test_a_hamstrung_foe_out_of_its_shorter_reach_does_not_attack() -> None:
    """15 feet of Speed and a Dash is 30, with no action left."""
    handle, live = start(
        [barbarian()], seed=2, encounter=[foe(zone_id=cell_id(4, 0), base_speed=25, **BRUTE)]
    )
    strike(handle, "hamstring-blow", weapon_id="handaxe")
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert rolls(live, FOE) == []


def test_a_staggering_blow_hinders_one_save_and_the_opportunity_attacks() -> None:
    party = [
        barbarian(13),
        wizard(zone_id=cell_id(2, 0), spells_known=["acid-splash"], ac=30),
        wizard("char:second", zone_id=cell_id(5, 5), initiative=10, spells_known=["acid-splash"]),
    ]
    handle, live = start(party, seed=2, encounter=[foe(**BRUTE)])
    strike(handle, "staggering-blow")
    act(handle, HERO, intent_type="pass")
    act(handle, "char:wiz", intent_type="move", target_zone_id=cell_id(4, 0))
    assert rolls(live, FOE) == []
    for who in ("char:wiz", "char:second"):
        act(
            handle,
            who,
            intent_type="cast_spell",
            spell_id="acid-splash",
            target_id=FOE,
        )
    modes = [(s.advantage, s.causes) for s in events(live, SaveRolled) if s.target_id == FOE]
    assert modes == [("disadvantage", ["Staggered"]), ("normal", [])]


def test_a_save_ends_the_disadvantage_alone() -> None:
    """ "it can't make Opportunity Attacks until the start of your next turn", saved or not."""
    party = [
        barbarian(13),
        wizard(zone_id=cell_id(3, 0), spells_known=["acid-splash"]),
        wizard("char:near", zone_id=cell_id(2, 0), initiative=10),
        wizard("char:late", zone_id=cell_id(2, 1), initiative=5),
    ]
    handle, live = start(party, seed=2, encounter=[foe(**BRUTE)])
    strike(handle, "staggering-blow")
    act(handle, HERO, intent_type="pass")
    act(handle, "char:wiz", intent_type="cast_spell", spell_id="acid-splash", target_id=FOE)
    assert [s.causes for s in events(live, SaveRolled) if s.target_id == FOE] == [["Staggered"]]
    act(handle, "char:near", intent_type="move", target_zone_id=cell_id(4, 0))
    assert rolls(live, FOE) == []
    act(handle, "char:near", intent_type="pass")
    act(handle, "char:late", intent_type="pass")
    monster_turn(handle)
    act(handle, HERO, intent_type="pass")
    act(handle, "char:wiz", intent_type="pass")
    act(handle, "char:near", intent_type="pass")
    before = len(rolls(live, FOE))
    act(handle, "char:late", intent_type="move", target_zone_id=cell_id(4, 1))
    assert [r.is_opportunity_attack for r in rolls(live, FOE)[before:]] == [True]


def test_a_sundering_blow_gives_5_to_the_next_attack_of_somebody_else() -> None:
    friend = pc(
        "char:friend",
        initiative=15,
        zone_id=cell_id(2, 0),
        class_slug="fighter",
        character_level=5,
        equipment=["greataxe"],
        strength=18,
    )
    handle, live = start([barbarian(13), friend], seed=2)
    strike(handle, "sundering-blow")
    strike(handle, reckless=False)
    own = rolls(live)
    assert own[0].modifier == own[1].modifier
    act(handle, HERO, intent_type="pass")
    assert events(live, EffectExpired) == []
    for _ in range(2):
        strike(handle, by="char:friend", reckless=False)
    first, second = rolls(live, "char:friend")
    assert first.modifier is not None
    assert first.modifier - 5 == second.modifier
    assert [e.reason for e in events(live, EffectExpired)] == ["expended"]


def test_at_level_17_two_dice_and_two_effects() -> None:
    handle, live = start([barbarian(17)], seed=2)
    strike(handle, "forceful-blow", "sundering-blow")
    assert dice(events(live, DamageApplied)[0]) == [10, 10, 12]
    assert live.actor_zone[FOE] == cell_id(4, 0)
    assert [e.name for e in live.active_effects[FOE]] == ["Sundered"]
    assert events(live, IntentSubmitted)[0].feature_id == "reckless-attack"


def test_a_cleave_after_it_is_an_ordinary_attack() -> None:
    """SRD 5.2 Cleave makes a second attack roll, and the Brutal Strike is the first one."""
    encounter = [foe(), foe(entity_id="mon:near", zone_id=cell_id(1, 1))]
    handle, live = start([barbarian(weapon_masteries=["greataxe"])], seed=2, encounter=encounter)
    strike(handle, "hamstring-blow")
    first, second = rolls(live)
    assert second.cleave
    assert first.causes == ["Brutal Strike"]
    assert second.causes == ["Reckless Attack"]
    assert [dice(d) for d in events(live, DamageApplied)] == [[10, 12], [12]]
    assert not live.active_effects.get("mon:near")


def test_a_cleave_is_none_either_when_the_first_roll_had_disadvantage() -> None:
    encounter = [foe(), foe(entity_id="mon:near", zone_id=cell_id(1, 1))]
    handle, live = start([barbarian(weapon_masteries=["greataxe"])], seed=2, encounter=encounter)
    unseen = Adjudication(kind="condition", target_id=FOE, condition="invisible", reason="A mist.")
    adjudicate(handle, unseen)
    strike(handle, "forceful-blow")
    first, second = rolls(live)
    assert (first.is_hit, second.is_hit, second.cleave) == (True, True, True)
    assert not any("Brutal Strike" in roll.causes for roll in (first, second))
    assert [dice(d) for d in events(live, DamageApplied)] == [[12], [12]]
    assert events(live, CombatantMoved) == []
    # The turn's Brutal Strike is still there.
    strike(handle, "forceful-blow", reckless=False, target_id="mon:near")
    assert rolls(live)[2].causes == ["Brutal Strike"]


def test_a_dart_flies_with_strength() -> None:
    """A Ranged weapon with Finesse, for which Reckless Attack gives Advantage."""
    target = foe(zone_id=cell_id(3, 0))
    handle, live = start([barbarian()], seed=2, encounter=[target])
    strike(handle, "hamstring-blow", weapon_id="dart")
    assert events(live, AttackFailed) == []
    assert [r.causes for r in rolls(live)] == [["Brutal Strike"]]
    assert dice(events(live, DamageApplied)[0]) == [4, 10]
