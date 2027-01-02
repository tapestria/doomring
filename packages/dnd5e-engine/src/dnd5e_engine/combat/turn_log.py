"""What the event log says of the turn under way."""

from __future__ import annotations

from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.events import (
    ActorMoved,
    AttackRolled,
    CombatantMoved,
    CombatEvent,
    DamageApplied,
    EffectApplied,
    IntentSubmitted,
    TurnStarted,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spellcasting import follows_a_hit


def _current_turn_events(live: _LiveCombat, actor_id: str) -> list[CombatEvent]:
    """The events since ``actor_id``'s most recent ``TurnStarted`` — from a
    ``turn_end`` hook, the turn now ending. Empty before its first turn."""
    for i in range(len(live.event_log) - 1, -1, -1):
        ev = live.event_log[i]
        if isinstance(ev, TurnStarted) and ev.actor_id == actor_id:
            return live.event_log[i + 1 :]
    return []


def _effect_applied_during_current_turn(
    live: _LiveCombat, actor_id: str, identity: tuple[str, str, str]
) -> bool:
    """Was ``identity`` applied during the turn of ``actor_id`` that is ending?

    Read-only over ``live.event_log``: find the most recent
    ``TurnStarted(actor_id)`` (the turn now ending, since this is only called
    from a ``turn_end`` hook) and look for a matching ``EffectApplied`` after
    it. This is how "until the end of your NEXT turn" gets its one-turn grace
    without a side table — an effect applied on your own turn survives that
    turn's end; one applied on somebody else's turn dies at your very next
    one. Effects seeded into ``start_combat`` emit no ``EffectApplied`` and so
    read as "not applied this turn", which is the right answer for them.
    """
    target_id, effect_id, origin = identity
    return any(
        isinstance(ev, EffectApplied)
        and ev.effect.target_id == target_id
        and ev.effect.id == effect_id
        and ev.effect.origin == origin
        for ev in _current_turn_events(live, actor_id)
    )


def _last_hits(live: _LiveCombat, actor_id: str) -> list[AttackRolled]:
    """The hits of the last attack ``actor_id`` made this turn, a Cleave's second one too."""
    rolled: list[AttackRolled] = []
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted) or (rolled and isinstance(event, IntentSubmitted)):
            break
        if isinstance(event, AttackRolled) and event.attacker_id == actor_id:
            rolled.append(event)
    return [event for event in rolled if event.is_hit]


def _goes_with(spell: Spell, hit: AttackRolled) -> bool:
    """Whether ``hit`` is one that ``spell`` follows (``spellcasting.follows_a_hit``)."""
    if hit.weapon_id is None:
        return False
    weapon = get_lib_loader().get_weapon(hit.weapon_id)
    ranged = weapon is not None and weapon.weapon_category.endswith("ranged")
    return not (ranged and follows_a_hit(spell) == "melee")


def _hit_followed(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, spell: Spell | None
) -> AttackRolled | None:
    """The hit whose damage ``spell`` adds to, for one such as Divine Smite."""
    if spell is None or follows_a_hit(spell) is None:
        return None
    return next((h for h in _last_hits(live, actor_id) if h.target_id == intent.target_id), None)


def _die_floor_of(live: _LiveCombat, hit: AttackRolled | None) -> int | None:
    """The least that a damage die of ``hit`` counts, as its damage tells. SRD 5.2 Divine Smite
    is "damage from the attack", so what lifts the dice of the one lifts those of the other."""
    if hit is None:
        return None
    dealt = None
    for event in reversed(live.event_log):
        if event is hit:
            break
        if isinstance(event, DamageApplied) and event.target_id == hit.target_id:
            dealt = event
    if dealt is None or dealt.roll is None:
        return None
    return max((group.minimum for group in dealt.roll.dice), default=None)


def _moved_this_turn(live: _LiveCombat, actor_id: str) -> bool:
    """Whether the creature has walked or teleported since the turn started.
    Standing up is no move, and nor is being pushed."""
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted):
            break
        if isinstance(event, ActorMoved) and event.actor_id == actor_id:
            return True
        if isinstance(event, CombatantMoved) and event.actor_id == actor_id and not event.forced:
            return True
    return False


def _attacked_this_turn(live: _LiveCombat, actor_id: str) -> bool:
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted):
            break
        if isinstance(event, AttackRolled) and event.attacker_id == actor_id:
            return True
    return False
