"""Nobody has to make an Opportunity Attack. SRD 5.2: "You can make an Opportunity Attack when a
creature that you can see leaves your reach", and it takes the one Reaction of the round."""

from __future__ import annotations

import asyncio

import pytest

from dnd5e_engine import (
    IntentRejectedError,
    advance_monster_turn,
    drain_pending_events,
    freeze_combat,
    get_live,
    hold_opportunity_attacks,
    release_combat,
    thaw_combat,
)
from dnd5e_engine.events import AttackRolled
from dnd5e_engine.orchestrator import CombatHandle, _LiveCombat
from tests.c21_support import act, combatant, events, foe, monster_turn, pc, start

HERO, ALLY, FAR = "char:hero", "char:ally", "char:far"


def _beside_a_foe() -> tuple[CombatHandle, _LiveCombat]:
    """The foe runs past both heroes to a third far away."""
    party = [
        pc(zone_id="1,1"),
        pc(ALLY, zone_id="1,3", initiative=1),
        pc(FAR, zone_id="6,2", initiative=2),
    ]
    return start(party, seed=1, encounter=[foe(zone_id="1,2", initiative=10)])


def _struck_at(live: _LiveCombat) -> list[str]:
    return sorted(e.attacker_id for e in events(live, AttackRolled) if e.is_opportunity_attack)


def _leaves(handle: CombatHandle) -> None:
    act(handle, HERO, intent_type="pass")
    asyncio.run(advance_monster_turn(handle, target_id=FAR))


@pytest.mark.parametrize("held", [[], [HERO], [HERO, ALLY]])
def test_who_holds_back_keeps_the_reaction(held: list[str]) -> None:
    handle, live = _beside_a_foe()
    for hero in held:
        hold_opportunity_attacks(handle, hero, hold=True)
    _leaves(handle)
    assert _struck_at(live) == [who for who in (ALLY, HERO) if who not in held]
    assert {who: combatant(live, who).reaction_available for who in (HERO, ALLY)} == {
        who: who in held for who in (HERO, ALLY)
    }


def test_it_lasts_until_the_player_says_otherwise_and_costs_nothing() -> None:
    handle, live = _beside_a_foe()
    before = combatant(live), len(live.event_log)
    hold_opportunity_attacks(handle, HERO, hold=True)
    assert combatant(live).holds_opportunity_attacks
    act(handle, HERO, intent_type="pass")
    monster_turn(handle)
    assert combatant(live).holds_opportunity_attacks
    hold_opportunity_attacks(handle, HERO, hold=False)
    assert not combatant(live).holds_opportunity_attacks

    handle, live = _beside_a_foe()
    hold_opportunity_attacks(handle, HERO, hold=True)
    hold_opportunity_attacks(handle, HERO, hold=False)
    assert (combatant(live), len(live.event_log)) == before
    _leaves(handle)
    assert _struck_at(live) == [ALLY, HERO]


def test_a_frozen_combat_remembers_it() -> None:
    handle, _ = _beside_a_foe()
    hold_opportunity_attacks(handle, HERO, hold=True)
    drain_pending_events(handle)
    frozen = freeze_combat(handle)
    release_combat(handle)
    thawed = thaw_combat(frozen)
    view = get_live(thawed)
    assert [c.entity_id for c in view.initiative if c.holds_opportunity_attacks] == [HERO]


def test_only_somebody_in_the_combat() -> None:
    handle, _ = _beside_a_foe()
    with pytest.raises(IntentRejectedError) as refused:
        hold_opportunity_attacks(handle, "char:nobody", hold=True)
    assert refused.value.reason == "actor_not_in_initiative"
