"""SRD 5.2 Guiding Bolt: "the next attack roll made against it before the end of your next turn has
Advantage." Whoever makes that roll, and only the one."""

from __future__ import annotations

from dnd5e_engine import CombatHandle
from dnd5e_engine.events import AttackRolled, EffectExpired
from dnd5e_engine.orchestrator import _LiveCombat
from tests.c21_support import act, cleric, events, foe, monster_turn, pc, start

CLERIC, FRIEND, FOE = "char:cleric", "char:friend", "mon:foe"


def _bolt(seed: int = 3) -> tuple[CombatHandle, _LiveCombat]:
    """A friend who can strike at the foe comes after the cleric, whose bolt hit it."""
    party = [
        cleric(spells_known=["guiding-bolt"], spell_slots={1: 4}, zone_id="8,0"),
        pc(FRIEND, initiative=15, zone_id="1,1", equipment=["dagger"]),
    ]
    handle, live = start(party, seed=seed, encounter=[foe(zone_id="1,0", base_speed=0)])
    act(handle, CLERIC, intent_type="cast_spell", spell_id="guiding-bolt", target_id=FOE)
    assert events(live, AttackRolled)[0].is_hit
    if live.current_actor_id == CLERIC:
        act(handle, CLERIC, intent_type="pass")
    return handle, live


def _strike(handle: CombatHandle, who: str = FRIEND) -> None:
    act(handle, who, intent_type="attack", target_id=FOE, weapon_id="dagger")


def _turn_over(handle: CombatHandle, live: _LiveCombat, who: str) -> None:
    if live.current_actor_id == who:
        act(handle, who, intent_type="pass")


def _on_the_foe(live: _LiveCombat) -> list[AttackRolled]:
    return [e for e in events(live, AttackRolled) if e.target_id == FOE]


def _over(live: _LiveCombat) -> list[str]:
    return [e.reason for e in events(live, EffectExpired) if e.name == "Guiding Bolt"]


def test_the_next_attack_has_advantage_and_the_one_after_has_not() -> None:
    handle, live = _bolt()
    _strike(handle)
    _turn_over(handle, live, FRIEND)
    monster_turn(handle)
    _turn_over(handle, live, CLERIC)
    _strike(handle)
    bolt, first, second = _on_the_foe(live)
    assert "Guiding Bolt" not in bolt.causes
    assert (first.advantage, first.causes, len(first.dice)) == ("advantage", ["Guiding Bolt"], 2)
    assert (second.advantage, second.causes) == ("normal", [])
    assert _over(live) == ["expended"]


def test_it_is_over_at_the_end_of_the_casters_next_turn() -> None:
    handle, live = _bolt()
    _turn_over(handle, live, FRIEND)
    monster_turn(handle)
    assert not _over(live)
    _turn_over(handle, live, CLERIC)
    assert _over(live) == ["duration"]
    _strike(handle)
    assert _on_the_foe(live)[-1].advantage == "normal"


def test_a_second_bolt_uses_the_first_and_opens_the_target_anew() -> None:
    handle, live = _bolt()
    _turn_over(handle, live, FRIEND)
    monster_turn(handle)
    act(handle, CLERIC, intent_type="cast_spell", spell_id="guiding-bolt", target_id=FOE)
    _turn_over(handle, live, CLERIC)
    _, second = _on_the_foe(live)
    assert "Guiding Bolt" in second.causes
    assert second.is_hit
    _strike(handle)
    assert "Guiding Bolt" in _on_the_foe(live)[-1].causes
    assert _over(live) == ["expended", "expended"]
