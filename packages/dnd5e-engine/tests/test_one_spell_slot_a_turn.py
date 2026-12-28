"""SRD 5.2 Casting Spells, One Spell with a Spell Slot per Turn: "On a turn, you can expend only
one spell slot to cast a spell. This rule means you can't, for example, cast a spell with a spell
slot using the Magic action and another one using a Bonus Action on the same turn."
"""

from __future__ import annotations

from typing import Any

from dnd5e_engine import ReactionOffer
from dnd5e_engine.events import AttackRolled, CastFailed, SpellCast
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
WIZARD: dict[str, Any] = {
    "class_slug": "wizard",
    "character_level": 5,
    "intelligence": 16,
    "spell_slots": {1: 4, 2: 3},
    "spells_known": ["magic-missile", "fire-bolt", "misty-step", "shield"],
}


def _cast(handle, spell_id: str, **more: Any) -> None:
    act(handle, HERO, intent_type="cast_spell", spell_id=spell_id, **more)


def _step(handle, cell: str = cell_id(0, 1)) -> None:
    _cast(handle, "misty-step", slot_level=2, target_zone_id=cell)


def _missile(handle) -> None:
    _cast(handle, "magic-missile", slot_level=1, target_id=FOE)


def _refusals(live) -> list[str]:
    return [event.reason for event in events(live, CastFailed)]


def test_a_second_slot_in_the_turn_is_refused_and_costs_nothing() -> None:
    handle, live = start([pc(**WIZARD)], seed=1)
    _step(handle)
    _missile(handle)
    assert _refusals(live) == ["slot_spent_this_turn"]
    assert live.spell_slots_by_entity[HERO] == {1: 4, 2: 2}
    assert combatant(live).action_available


def test_a_cantrip_follows_and_the_next_turn_has_a_slot_again() -> None:
    handle, live = start([pc(**WIZARD)], seed=1)
    _step(handle)
    _cast(handle, "fire-bolt", target_id=FOE)
    monster_turn(handle)
    _missile(handle)
    assert _refusals(live) == []
    assert [e.spell_id for e in events(live, SpellCast)] == [
        "misty-step",
        "fire-bolt",
        "magic-missile",
    ]


def test_a_spell_cast_without_a_slot_follows() -> None:
    handle, live = start([pc(**WIZARD, slotless_casts=["magic-missile"])], seed=1)
    _step(handle)
    _cast(handle, "magic-missile", target_id=FOE)
    assert _refusals(live) == []
    assert live.spell_slots_by_entity[HERO] == {1: 4, 2: 2}


def _shield_offers(*, step_first: bool) -> list[ReactionOffer]:
    """The wizard walks away from the foe, whose Opportunity Attack hits."""
    offers: list[ReactionOffer] = []

    def choose(offer: ReactionOffer) -> bool:
        offers.append(offer)
        return False

    handle, live = start(
        [pc(**WIZARD, ac=12)],
        seed=1,
        encounter=[foe(attack_bonus=9, damage_dice="1d4", damage_type="slashing")],
        choose_reaction=choose,
    )
    if step_first:
        _step(handle)
    act(handle, HERO, intent_type="move", target_zone_id=cell_id(0, 4))
    [attack] = events(live, AttackRolled)
    assert (attack.is_opportunity_attack, attack.is_hit) == (True, True)
    return offers


def test_a_reaction_in_the_same_turn_has_no_slot_either() -> None:
    assert [offer.spell_id for offer in _shield_offers(step_first=False)] == ["shield"]
    assert _shield_offers(step_first=True) == []
