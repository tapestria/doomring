"""Begins and closes a turn."""

from __future__ import annotations

from typing import Final

from dnd5e_engine.activities.d20 import HALFLING_LUCK
from dnd5e_engine.combat.effect_projection import aura_of_protection, save_entry
from dnd5e_engine.combat.event_folding import emit_event
from dnd5e_engine.combat.intents import IntentRejectedError, PlayerIntent
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.monster_acts import eligible_legendary_actor, take_legendary_action
from dnd5e_engine.combat.roster import (
    current_actor,
    features_in_force,
    find_combatant,
    makes_death_saves,
    update_combatant,
)
from dnd5e_engine.death_saves import roll_death_save
from dnd5e_engine.events import (
    ConditionApplied,
    ConditionRemoved,
    IntentSubmitted,
    RoundStarted,
    TurnEnded,
    TurnPhase,
    TurnStarted,
)
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.turn_lifecycle import run_round_start, run_turn_end, run_turn_start
from dnd5e_engine.types.combat import Combatant

_SURVIVOR: Final = "survivor"


def _maybe_roll_death_save(live: LiveCombat) -> None:
    """SRD §Dying — when a PC starts their turn at 0 HP, roll a death save.

    Called immediately after a ``TurnStarted`` is emitted. If the active
    combatant makes death saves (``makes_death_saves``), its tracked HP is ≤ 0 and it is not
    yet recorded dead, roll one death save via
    ``roll_death_save``, emit the returned events
    through ``emit_event`` (so a host receives them), and apply the
    returned ``Combatant`` mutation back into the live initiative slot.

    The death-save state machine in ``death_saves`` owns
    the success/failure counters; this orchestrator helper is the wiring
    that turns its outcome into emitted ``CombatEvent`` instances.
    """
    actor = current_actor(live)
    if not makes_death_saves(actor):
        return
    if actor.entity_id in live.dead_ids:
        return
    tracked = live.tracked_hp.get(actor.entity_id, actor.hp_current)
    if tracked > 0:
        return
    # SRD §Death Saving Throws — stabilized PCs do not roll further death
    # saves until they take damage or are healed. The death-save helper's
    # docstring declares "not yet stable" a caller-owned precondition.
    if actor.death_saves and actor.death_saves.get("is_stable"):
        return
    # PC is at 0 HP — roll one death save.
    features = features_in_force(live, actor)
    helped = save_entry(live, actor)
    result = roll_death_save(
        actor,
        live.rng,
        defies_death=_SURVIVOR in features,
        lucky=HALFLING_LUCK in features,
        bonus=aura_of_protection(live, actor),
        bonus_dice=helped.get("passive_save_bonus"),
        helped_by=helped.get("death_save_adv", ()),
    )
    for ev in result.events:
        emit_event(live, ev)
    # Replace the combatant in initiative with the updated copy.
    for idx, c in enumerate(live.initiative):
        if c.entity_id == actor.entity_id:
            live.initiative[idx] = result.combatant
            break
    # On crit_success (nat-20), HP resets to 1 — sync the tracker so the
    # PC can act on their next turn, and mirror the healing revive's condition
    # events so ``live.active_conditions`` (read by ``views.py`` and by effect
    # expiry) does not keep a stale ``unconscious``. SRD 5.2 Unconscious:
    # "When this condition ends, you remain Prone." Its Speed 0 ends with it:
    # the ``ConditionRemoved`` fold gives the turn's movement back.
    if result.outcome == "critical_success":
        live.tracked_hp[actor.entity_id] = result.combatant.hp_current
        emit_event(live, ConditionRemoved(target_id=actor.entity_id, condition="unconscious"))
        emit_event(live, ConditionApplied(target_id=actor.entity_id, condition="prone"))


def begin_turn(live: LiveCombat, *, new_round: bool) -> None:
    """Open the turn ``live.current_turn_index`` now points at.

    The second half of the turn boundary, shared by ``start_combat`` (which has
    no turn to end) and ``end_turn_and_advance``. Emits the round-start pair
    when ``new_round``, then ``TurnStarted`` (whose ``emit_event`` fold performs the
    action-economy resets), the ``turn_start`` marker + hooks, and finally any
    pending death save.
    """
    if new_round:
        emit_event(live, RoundStarted(round_number=live.round_number))
        emit_event(
            live,
            TurnPhase(actor_id=None, phase="round_start", round_number=live.round_number),
        )
        run_round_start(live)
    actor_id = current_actor(live).entity_id
    live.turn_of_the_dead = actor_id in live.dead_ids
    emit_event(live, TurnStarted(actor_id=actor_id))
    emit_event(
        live,
        TurnPhase(actor_id=actor_id, phase="turn_start", round_number=live.round_number),
    )
    run_turn_start(live, actor_id)
    _maybe_roll_death_save(live)


def _open_turn_at_current_index(live: LiveCombat) -> None:
    """Open the turn ``live.current_turn_index`` names, wrapping to a new
    round when the index has run past the last slot.

    Shared by ``end_turn_and_advance`` (after the ending actor's turn-end
    phase) and ``hand_off_departed_turn`` (a current actor that left the
    initiative order, whose removal already moved the pointer on, C21), so
    neither path skips the next creature's turn.
    """
    new_round = live.current_turn_index >= len(live.initiative)
    if new_round:
        live.current_turn_index = 0
        live.round_number += 1
    begin_turn(live, new_round=new_round)


def end_turn_and_advance(live: LiveCombat, actor_id: str) -> None:
    """SRD §Action Economy — end ``actor_id``'s turn and start the next.

    The ONE turn-advance implementation in the engine: every path that ends a
    turn routes through here, ``start_combat`` runs the second half via
    ``begin_turn``, and ``hand_off_departed_turn`` reuses both halves for a
    creature that left mid-turn (C21).

    Event order at the boundary is fixed and pinned by
    ``tests/test_turn_lifecycle.py``::

        TurnPhase(turn_end, A) -> [turn_end hooks] -> TurnEnded(A)
        -> (on wrap) RoundStarted -> TurnPhase(round_start) -> [round_start hooks]
        -> TurnStarted(B) -> TurnPhase(turn_start, B) -> [turn_start hooks]
        -> pending death save

    The marker precedes its hooks so a host reading the stream sees the phase
    announced before anything that phase causes. That includes the SRD repeat
    save (Hold Person & co.), which is the ``engine:repeat-save`` ``turn_end``
    hook rather than a call at the intent sites — so it fires exactly once per
    turn end and never on the bonus-action path, which returns before reaching
    here.

    A creature that left the initiative order during its own turn (C21) is
    no longer in it: its removal already moved the pointer to the next
    creature, so ending its turn is the pending hand-off
    (``hand_off_departed_turn``), done once.
    """
    if find_combatant(live, actor_id) is None:
        hand_off_departed_turn(live)
        return
    _close_turn(live, actor_id)
    if live.departed_actor_id == actor_id:
        # A summon that dropped to 0 Hit Points as its turn ended: the pointer names the
        # next creature already.
        live.departed_actor_id = None
    else:
        live.current_turn_index += 1
    _open_turn_at_current_index(live)


def _close_turn(live: LiveCombat, actor_id: str) -> None:
    """The first half of the turn boundary: ``actor_id``'s turn-end phase and
    hooks, ``TurnEnded``, and the legendary-action window after it."""
    emit_event(
        live,
        TurnPhase(actor_id=actor_id, phase="turn_end", round_number=live.round_number),
    )
    run_turn_end(live, actor_id)
    emit_event(live, TurnEnded(actor_id=actor_id))
    if live.turn_of_the_dead:
        # No "another creature's turn" for a Legendary Action to follow.
        live.last_ended_turn = None
        return
    # C18 §Monster action economy — record the window a legendary action may
    # be taken in, BEFORE the caller's round/turn-index bump moves
    # ``live.round_number`` past the round this turn just ended in.
    live.last_ended_turn = (live.round_number, actor_id)
    _play_legendary_actions(live)


def _play_legendary_actions(live: LiveCombat) -> None:
    """One Legendary Action of each creature that has one left and somebody to use it on."""
    if not live.plays_legendary_actions:
        return
    for monster_id in [c.entity_id for c in live.initiative if c.legendary_actions_max > 0]:
        try:
            take_legendary_action(live, eligible_legendary_actor(live, monster_id))
        except IntentRejectedError as refused:
            if refused.reason != "no_legendary_action":
                raise


def hand_off_departed_turn(live: LiveCombat, *, turn_began: bool = True) -> None:
    """Open the next creature's turn after the current actor left the
    initiative order (C21), once the intent or legendary action that removed
    it has resolved, so all of that resolution's events precede the next
    ``TurnStarted``. Its removal already moved the pointer to the next
    creature, so the pointer is not bumped. A no-op when nothing is pending.

    A creature that left during its own intent had a turn, and it ends as any
    turn does — the ``turn_end`` phase and hooks, ``TurnEnded``, and the
    window SRD 5.2 Legendary Actions open "immediately after another
    creature's turn". ``turn_began=False`` is a legendary action's removal:
    taken in the window after the previous creature's turn, before this one
    acted, so the departed creature had no turn to end and opens no window.
    """
    departed = live.departed_actor_id
    if departed is None:
        return
    if turn_began:
        _close_turn(live, departed)
    live.departed_actor_id = None
    _open_turn_at_current_index(live)


def keep_turn(live: LiveCombat) -> None:
    """The tail of an intent that keeps its actor's turn: roll the actor's
    pending death save — unless the actor left the initiative order during
    the intent, whose turn is then handed on instead (the pointer already
    names the next creature, whose own turn start rolls its death save)."""
    if live.departed_actor_id is not None:
        hand_off_departed_turn(live)
        return
    _maybe_roll_death_save(live)


def end_action(live: LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """End ``actor_id``'s turn after an Action-costed intent, unless an Action
    Surge extra action is still unspent — SRD 5.2: "On your turn, you can take
    one additional action" — so the turn stays open for it (an unused one
    lapses at the actor's next turn start). ``pass`` always ends the turn."""
    actor = find_combatant(live, actor_id)
    if intent.intent_type != "pass" and actor is not None and actor.extra_actions_remaining > 0:
        _maybe_roll_death_save(live)
        return
    end_turn_and_advance(live, actor_id)


def run_uncommanded_summon_turn(live: LiveCombat, current: Combatant) -> None:
    """A summon's turn with no command. SRD 5.2 Summon Dragon: "It obeys your
    verbal commands (no action required by you). If you don't issue any, it
    takes the Dodge action and uses its movement to avoid danger." A summon
    that cannot take the Action (Incapacitated, or its Action already spent on
    a command) passes instead. It moves nowhere and draws nothing."""
    actor_id = current.entity_id
    if current.action_available and not conditions_block_actions(
        active_condition_names(current.conditions)
    ):
        emit_event(live, IntentSubmitted(actor_id=actor_id, intent_type="dodge"))
        update_combatant(live, actor_id, dodging=True)
    else:
        emit_event(live, IntentSubmitted(actor_id=actor_id, intent_type="pass"))
    end_turn_and_advance(live, actor_id)
