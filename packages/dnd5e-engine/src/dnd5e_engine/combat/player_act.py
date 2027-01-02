"""One intent of a player's creature, from its gates to its events."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace

from dnd5e_srd_data.schema.item import WeaponProperty

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.combat.aiming import (
    _chosen_spell_damage,
    _help_stabilizes,
    _item_cast_level_override,
    _leveled_spell_of,
    _resolve_intent_activities,
    _resolve_targets,
    _spell_and_level,
    _spell_from_item,
    _spell_option_of,
    _stabilizes,
    _stat_block_action,
    _strikes_simultaneously,
    _what_was_cast,
    _wielded,
    _willing_ids,
)
from dnd5e_engine.combat.area_aiming import _area_cover_origin
from dnd5e_engine.combat.brutal_strike import brutal_strike_dice
from dnd5e_engine.combat.conjurations import _conjuration_carrier, _repeated_construct
from dnd5e_engine.combat.context import _enchanted_weapon, _pc_attack_context_kwargs
from dnd5e_engine.combat.economy import (
    _ActionCost,
    _attack_action_is_spent,
    _bonus_unarmed_strike_open,
    _classify_action_cost,
    _classify_attack_funding,
    _consume_intent_budget,
    _economy_intent_type,
    _grant_action_surge,
    _grant_flurry_strikes,
)
from dnd5e_engine.combat.effect_projection import _build_hydration_payload, _settled_saves
from dnd5e_engine.combat.effects import (
    _concentration_max_rounds,
    _own_way_out,
    _way_out_for_another,
)
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter, _simultaneous_volley
from dnd5e_engine.combat.feature_damage import (
    affinity,
    spell_damage_bonus,
    spell_damage_bonus_once,
    strike,
)
from dnd5e_engine.combat.features import (
    _DISCIPLE_OF_LIFE,
    _FONT_OF_MAGIC,
    _POTENT_CANTRIP,
    _apply_feature_resources,
    _end_concentration_on_rage,
    _feature_damage_type_choices,
    _feature_healing_minimums,
    _heals_at_most,
    _intent_feature_invocation,
    _leave_wild_shape,
    _record_rage_extension,
    _redeemed_die,
)
from dnd5e_engine.combat.gates import (
    _action_surge_failure,
    _after_quickening_failure,
    _brutal_strike_failure,
    _conjuration_gate_failure,
    _feature_activity_failure,
    _feature_damage_type_failure,
    _gate_feature_and_item_uses,
    _granted_die_failure,
    _intent_economy_failure,
    _loading_weapon_already_fired_failure,
    _no_attack_failure,
    _reject_ready_that_never_fires,
    _rider_failure,
    _second_replacement_failure,
    _spell_choice_failure,
    _spells_after_the_hit,
    _split_rider,
    _uncastable_failure,
    _unknown_content_failure,
    _unreadable_bonus_failure,
    _unresolvable_formula_failure,
)
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_acts import _resolve_construct_attack
from dnd5e_engine.combat.monster_planning import _build_cast_spell_book, _damage_by_alignment
from dnd5e_engine.combat.movement import (
    _apply_forced_movement_riders,
    _apply_teleport,
    _handle_move,
)
from dnd5e_engine.combat.names import (
    _QUICKENED_COST,
    _QUICKENED_SPELL,
    _RECKLESS_ATTACK,
    _FeatureInvocation,
)
from dnd5e_engine.combat.pushes import _repel
from dnd5e_engine.combat.reactions import (
    _apply_magic_missile_shield_carveout,
    _counterspelled,
    _drain_pre_resolution_reactions,
    _register_pending_reaction,
    _shield_reaction,
)
from dnd5e_engine.combat.resources import (
    _item_uses_remaining,
    _record_capped_feature_use,
    _record_item_charge_spend,
    _spend_countered_slotless_cast,
    _spend_spell_slot,
)
from dnd5e_engine.combat.riders import (
    _LIFE_HEALING,
    _SHARED_HEALING,
    _after_open_hand,
    _after_stunning_strike,
    _apply_action_outcome,
    _bless_healer,
    _break_hide_on_attack_or_verbal_cast,
    _brutal_blows,
    _drain_life,
    _expend_granted_die,
    _fold_mastery_procs,
    _pop_help_grant,
    _pop_sap_mark,
    _pop_vex_grants,
    _record_savage_attacker_spent,
    _record_sneak_attack_spent,
)
from dnd5e_engine.combat.roster import (
    BURNING,
    _current_actor,
    _current_stat_block_slug,
    _find_combatant,
    _granted_feature_slugs,
    _imbued_with,
    _increment_feature_use,
    _own_attack_magnitudes_of,
    _rage_effect,
    _update_combatant,
)
from dnd5e_engine.combat.run import _emit_spell_cast_for_on_turn_intent, _fold_resolution_outcome
from dnd5e_engine.combat.saves import _sync_legendary_resistance, _try_to_stabilize
from dnd5e_engine.combat.simple_acts import (
    _cunning_action_intent,
    _handle_dash,
    _handle_disengage,
    _handle_drop_concentration,
    _handle_hide,
    _handle_move_mark,
    _handle_shield,
    _handle_stand_up,
)
from dnd5e_engine.combat.target_gates import (
    _area_target_failure,
    _attack_out_of_range_failure,
    _bardic_inspiration_target_failure,
    _binding_failure,
    _cast_target_invalid_failure,
    _charmed_target_failure,
    _feature_out_of_range_failure,
    _feature_target_failure,
    _item_out_of_range_failure,
    _over_count_targets_failure,
    _reject_invalid_help_target,
    _reject_invalid_unarmed_option_target,
    _reject_knock_out_not_melee,
    _spell_out_of_range_failure,
    _stabilizing_failure,
    _teleport_failure,
    _wrong_creature_failure,
)
from dnd5e_engine.combat.targeting import (
    _cleave_available,
    _cleave_candidate,
    _id_reaches,
    _target_distance_map,
    _versatile_grip_applies,
)
from dnd5e_engine.combat.turn import _end_action, _hand_off_departed_turn, _keep_turn
from dnd5e_engine.combat.turn_log import _die_floor_of, _hit_followed
from dnd5e_engine.combat.unarmed import (
    _break_free,
    _handle_grapple,
    _handle_shove,
    _named_escape,
    _put_out_the_flames,
)
from dnd5e_engine.events import (
    CastFailed,
    CombatEvent,
    IntentSubmitted,
    ReactionTriggered,
    Stabilized,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.spell_clauses import ITEMS_THAT_BIND
from dnd5e_engine.types.combat import Combatant

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _dispatch_simple_turn_ending_intent(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> bool:
    """Route the turn-ending intents that resolve no activities of their own
    — Dodge, Help, Grapple, Shove, ``escape_grapple`` — to their handlers and
    report whether one fired. Every gate (5-ft reach / Grappled-state) has
    already run in ``_resolve_player_intent`` before this is reached.
    Collapsing the dispatch into one call site (mirrors ``_dispatch_turn_
    nonending_intent``'s shape) keeps that function's cyclomatic complexity
    under the lint ceiling."""
    if intent.intent_type == "dodge":
        _update_combatant(live, actor_id, dodging=True)
        _end_action(live, actor_id, intent)
        return True
    if intent.intent_type == "help":
        assert intent.target_id is not None  # mypy: narrowed by the gate above
        if _help_stabilizes(live, actor_id, intent):
            _try_to_stabilize(live, current, intent.target_id)
        elif intent.spell_id == BURNING:
            _put_out_the_flames(live, intent.target_id)
        elif (hold := _way_out_for_another(live, actor_id, intent)) is not None:
            _break_free(live, current, hold)
        else:
            live.help_grants.setdefault(intent.target_id, []).append(actor_id)
        _end_action(live, actor_id, intent)
        return True
    if intent.intent_type == "grapple":
        _handle_grapple(live, current, intent)
        return True
    if intent.intent_type == "shove":
        _handle_shove(live, current, intent)
        return True
    if intent.intent_type == "escape_grapple":
        hold = _own_way_out(live, current, intent.spell_id)
        assert hold is not None  # ``_named_escape``
        _break_free(live, current, hold)
        _end_action(live, actor_id, intent)
        return True
    return False


def _resolve_construct_attack_intent(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> None:
    """A construct's Bonus-Action repeat: move the force to ``target_zone_id``
    (when given), attack, and end the owner's Hide (SRD 5.2 Hide: the
    condition ends "immediately after ... you make an attack roll"). A no-op
    for every other intent; ``_construct_attack_failure`` validated this one
    before anything was spent."""
    construct = _repeated_construct(live, current, intent)
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    if construct is None or target is None:
        return
    if intent.target_zone_id is not None:
        construct.cell = intent.target_zone_id
    _resolve_construct_attack(live, current, construct, target)
    _break_hide_on_attack_or_verbal_cast(live, current, intent, None)


def _drain_counterspell_reaction(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, cost: _ActionCost
) -> bool:
    """SRD 5.2 Counterspell against an on-turn cast (``_counterspelled``).

    Returns ``True`` iff the triggering cast was countered (``CastFailed``
    emitted + the turn ended or kept) — the caller must return
    immediately, BEFORE ``_spend_spell_slot`` ever runs for the triggering
    spell (this is what preserves the interrupted caster's slot — see
    ``docs/dev/reaction-queue.md``, "Slot-consumption redesign").

    "The action, Bonus Action, or Reaction used to cast it is wasted", and
    nothing else: a cast with a Bonus Action or a Reaction keeps the turn, and
    one with the Action ends it as any Action does (``_end_action``)."""
    if intent.intent_type != "cast_spell" or not intent.spell_id:
        return False
    if not _counterspelled(live, current, intent.spell_id):
        return False
    _spend_countered_slotless_cast(live, current, intent)
    if cost.is_bonus_action or cost.is_reaction_cast:
        _keep_turn(live)
    else:
        _end_action(live, current.entity_id, intent)
    return True


async def _dispatch_turn_nonending_intent(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> bool:
    """Dispatch the turn-non-ending intents; return ``True`` when handled.

    SRD §Action Economy — these intents keep the actor on turn (no
    ``_end_turn_and_advance``); the actor may follow with another intent:

    * ``move_mark`` — SRD §Hunter's Mark: *"If the target drops to 0 Hit
      Points before this spell ends, you can take a Bonus Action to move
      the mark to a new creature you can see within range."* A narrow seam:
      no IR evaluation, no slot consumption, no concentration re-check.
    * ``move`` — SRD §Movement: walk the cheapest legal route to
      ``target_zone_id``, paying each step from the per-turn movement budget
      (movement is interleaved with Actions / Bonus Actions). Rejections emit
      ``MoveFailed`` without mutating budget or position.
    * ``dash`` — SRD §Dash: spend the Action (or, with Cunning Action, the
      Bonus Action) to add ``base_speed`` to the movement
      budget. Rejections raise ``IntentRejectedError("no_action_economy")``.
    * ``disengage`` — SRD §Disengage: spend the Action (or, with Cunning
      Action, the Bonus Action); movement provokes
      no Opportunity Attacks for the rest of the turn. Like Dash, keeps
      the actor on turn so a same-turn Disengage→Move sequence works
      (this closes the turn-ending fall-through where
      "disengage" fell through to the generic Action tail that
      unconditionally calls ``_end_turn_and_advance``).
    * ``drop_concentration`` — SRD §Concentration: end Concentration
      voluntarily at any time, no action required. Touches no budget and
      keeps the actor on turn.
    * ``hide`` — SRD §Actions in Combat, Hide: gate on cover/obscurement,
      roll a DC 15 Dexterity (Stealth) check, grant Invisible on success.
      Spends the Action where the host asked for it (``start_combat``'s
      ``hide_takes_action``) and keeps the actor on turn.
    * ``stand_up`` — SRD 5.2 Prone, Restricted Movement: spend half Speed
      (rounded down) of movement to end Prone. Touches NO Action/Bonus
      Action budget — movement only — and keeps the actor on turn.
    * ``don_shield`` / ``doff_shield`` — SRD 5.2 Armor: spend the Action to
      put a Shield on or take it off.
    """
    routed = _cunning_action_intent(current, intent)
    if routed is not None:
        return await _dispatch_turn_nonending_intent(live, current, routed)
    if intent.intent_type == "move_mark":
        await _handle_move_mark(live, current, intent)
        return True
    if intent.intent_type == "move":
        _handle_move(live, current, intent)
        return True
    if intent.intent_type == "dash":
        _handle_dash(live, current, intent)
        return True
    if intent.intent_type == "disengage":
        _handle_disengage(live, current, intent)
        return True
    if intent.intent_type == "drop_concentration":
        _handle_drop_concentration(live, current)
        return True
    if intent.intent_type == "hide":
        _handle_hide(live, current, intent)
        return True
    if intent.intent_type == "stand_up":
        _handle_stand_up(live, current)
        return True
    if intent.intent_type in ("don_shield", "doff_shield"):
        _handle_shield(live, current, intent)
        return True
    return False


def _take_rider(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, rider: str | None
) -> Combatant:
    """Put the riding feature in force for the attack or cast about to be made,
    and remember a cast of a level 1+ spell for Quickened Spell's sake."""
    actor_id = current.entity_id
    if _leveled_spell_of(current, intent):
        _update_combatant(live, actor_id, cast_leveled_spell_this_turn=True)
    if rider == _QUICKENED_SPELL:
        _update_combatant(live, actor_id, quickened_this_turn=True)
        _increment_feature_use(live, actor_id, _FONT_OF_MAGIC, _QUICKENED_COST)
    if rider != _RECKLESS_ATTACK:
        return _current_actor(live)
    frenzy = "frenzy" in _granted_feature_slugs(current) and _rage_effect(live, actor_id)
    _update_combatant(live, actor_id, reckless=True, frenzy_ready=bool(frenzy))
    return _current_actor(live)


async def _resolve_player_intent(
    live: _LiveCombat, current: Combatant, actor_id: str, intent: PlayerIntent
) -> None:
    """Refuse or resolve an ``intent`` whose actor may act now: the body of
    ``submit_player_intent``."""
    intent, rider = _split_rider(intent)
    _reject_knock_out_not_melee(live, current, intent)
    _reject_ready_that_never_fires(intent)

    # Turn-non-ending intents dispatch through their dedicated handlers and keep
    # the actor on turn — see ``_dispatch_turn_nonending_intent``'s docstring for
    # the SRD framing of each.
    if await _dispatch_turn_nonending_intent(live, current, intent):
        # The actor keeps its turn — unless an opportunity attack on its move
        # made it leave the initiative order.
        _hand_off_departed_turn(live)
        return

    # USE_FEATURE — resolve the feature to its single concrete activity BEFORE
    # any action-economy budget is consumed. A refused feature (out of
    # repertoire, no activity, none selected, not resolvable in combat) emits
    # ``CastFailed`` with its reason and the turn stays untouched: no Bonus
    # Action / Action spent, no IntentSubmitted emitted, turn preserved.
    feature_invocation: _FeatureInvocation | None = None
    if intent.feature_id:
        resolved_feature = _intent_feature_invocation(live, current, intent)
        if isinstance(resolved_feature, str):
            _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason=resolved_feature))
            return
        feature_invocation = resolved_feature

    # SRD §Limited-Use Features / §Item Charges — a capped feature
    # (Second Wind) rejects when its per-rest uses are exhausted with no
    # intervening rest; a capped item (Pipes of Haunting) rejects when its
    # charge pool cannot cover this invocation's cost. Checked BEFORE any
    # budget consumption (mirroring the bonus-action gate): a rejected
    # invocation spends no Action/Bonus Action. The matching spend is
    # recorded only once the invocation is committed to resolving (below).
    if _gate_feature_and_item_uses(live, actor_id, intent, feature_invocation):
        return

    # SRD §Action Economy — classify the action cost BEFORE emitting
    # IntentSubmitted so a budget-exhausted intent doesn't pollute the
    # event log with a half-completed cast.
    action_cost = _classify_action_cost(intent, feature_invocation, rider)
    cast_spell_for_timing = action_cost.cast_spell_for_timing
    is_bonus_action = action_cost.is_bonus_action
    is_reaction_cast = action_cost.is_reaction_cast

    # What pays for an attack's swing — the Attack action, the Light property's
    # extra attack, a Flurry of Blows strike or Martial Arts' Bonus Unarmed
    # Strike — is classified BEFORE the economy gate, which routes each funding
    # (``_intent_economy_failure``). An attack that looks like a Light extra
    # attack but fails one of its gates is an Attack-action swing; with
    # ``attacks_remaining`` spent, that gate's turn-keeping
    # ``AttackFailed(reason="no_action_economy")`` rejects it. The weapon is
    # fetched once, here, and the Loading gate below reuses it.
    attack_weapon = (
        get_lib_loader().get_weapon(intent.weapon_id)
        if intent.intent_type == "attack" and intent.weapon_id
        else None
    )
    if attack_weapon is not None:
        attack_weapon = _wielded(attack_weapon, current)
    funding = _classify_attack_funding(
        current,
        intent,
        attack_weapon,
        repeats_construct=_repeated_construct(live, current, intent) is not None,
    )

    # Pre-resolution reject gates — each checked BEFORE any action budget is
    # consumed, so a rejection spends no Action/Bonus Action/slot and leaves the
    # turn untouched. The tuple's order decides which reason a doubly wrong
    # intent reports: the first gate whose failure-builder returns an event
    # wins; that event is emitted and the intent is rejected.
    pre_resolution_gates: tuple[Callable[[], CombatEvent | None], ...] = (
        lambda: _rider_failure(live, current, intent, rider),
        lambda: _brutal_strike_failure(live, current, intent, rider),
        lambda: _after_quickening_failure(current, intent),
        lambda: _spell_out_of_range_failure(live, actor_id, intent, cast_spell_for_timing),
        lambda: _item_out_of_range_failure(live, actor_id, intent),
        lambda: _attack_out_of_range_failure(live, actor_id, intent),
        lambda: _loading_weapon_already_fired_failure(current, actor_id, intent, attack_weapon),
        lambda: _charmed_target_failure(live, actor_id, current, intent),
        lambda: _cast_target_invalid_failure(live, current, actor_id, intent),
        lambda: _stabilizing_failure(live, actor_id, intent),
        lambda: _binding_failure(live, current, intent),
        lambda: _wrong_creature_failure(live, current, intent),
        lambda: _area_target_failure(live, current, actor_id, intent, feature_invocation),
        lambda: _action_surge_failure(current, intent),
        lambda: _feature_target_failure(live, actor_id, intent, feature_invocation),
        lambda: _bardic_inspiration_target_failure(live, actor_id, intent),
        lambda: _granted_die_failure(live, current, intent),
        lambda: _conjuration_gate_failure(live, current, intent),
        lambda: _teleport_failure(live, current, intent, feature_invocation),
        lambda: _feature_activity_failure(live, current, intent),
        lambda: _feature_out_of_range_failure(live, actor_id, intent, feature_invocation),
        lambda: _feature_damage_type_failure(current, intent, feature_invocation),
        lambda: _second_replacement_failure(live, current, intent),
        lambda: _unknown_content_failure(current, intent),
        lambda: _spell_choice_failure(current, intent),
        lambda: _no_attack_failure(current, intent),
        lambda: _unreadable_bonus_failure(live, current, intent),
        lambda: _unresolvable_formula_failure(live, current, intent),
        lambda: _uncastable_failure(live, current, intent),
        lambda: _over_count_targets_failure(live, current, intent),
    )
    for build_pre_resolution_failure in pre_resolution_gates:
        failure = build_pre_resolution_failure()
        if failure is not None:
            _emit(live, failure)
            return

    action_economy_failure = _intent_economy_failure(current, intent, action_cost, funding)
    if action_economy_failure is not None:
        _emit(live, action_economy_failure)
        return

    # SRD 5.2 §Actions in Combat — Help, Assist an Attack Roll: "an enemy
    # within 5 feet of you". Gate BEFORE any budget is consumed — same
    # placement discipline as the ``pre_resolution_gates`` tuple above (spell
    # range / weapon reach / Charmed / cast target_invalid), so a rejected
    # Help spends no Action and leaves the turn untouched. Split out
    # purely to keep this dispatcher's cyclomatic complexity under the lint
    # ceiling.
    _reject_invalid_help_target(live, actor_id, intent)

    # SRD 5.2 Unarmed Strike, Grapple and Shove: same reach-gate placement
    # discipline as Help above.
    _reject_invalid_unarmed_option_target(live, actor_id, intent)

    # SRD 5.2 "Ending a Grapple" — an ``escape_grapple`` intent from an actor
    # that nothing holds has nothing to escape from. Gated BEFORE any budget is
    # consumed, same placement discipline as every other pre-budget target gate
    # above.
    intent = _named_escape(live, current, intent)

    # Consume the budget now: what ``funding`` names for an attack, the
    # classified Action / Bonus Action / Reaction otherwise. ``current`` is
    # refreshed so the turn-advance branch below sees the spend.
    current = _consume_intent_budget(
        live, actor_id, current, intent, action_cost, funding, attack_weapon
    )

    _emit(
        live,
        IntentSubmitted(
            actor_id=actor_id,
            intent_type=intent.intent_type,
            spell_id=intent.spell_id,
            target_id=intent.target_id,
            item_id=intent.item_id,
            feature_id=rider or intent.feature_id,
        ),
    )
    current = _take_rider(live, current, intent, rider)

    # SRD §Actions in Combat — Dodge / Help / Unarmed Strike Grapple/Shove /
    # "Ending a Grapple". Their cost is spent above and they resolve no
    # activities of their own; a Grapple or Shove takes the place of an attack,
    # so it may keep the turn, and the others end it. Each target/actor-state
    # gate already ran before any budget was touched
    # (``_reject_invalid_help_target`` / ``_reject_invalid_unarmed_option_target`` /
    # ``_named_escape``). Collapsed into
    # one dispatch call — see ``_dispatch_simple_turn_ending_intent``'s
    # docstring.
    if _dispatch_simple_turn_ending_intent(live, current, actor_id, intent):
        return

    # SRD §Ready — a "ready" intent pre-arms the pending-reaction queue
    # (docs/dev/reaction-queue.md): the Action is spent NOW (the budget
    # consumption above), the Reaction later, when the trigger fires.
    # Registration draws no dice and resolves no activities; the generic
    # tail below advances the turn exactly as for any other Action. No-op
    # for every other intent type (guard inside the helper).
    _register_pending_reaction(live, actor_id, intent)

    # SRD §Reactions — a 1-reaction-class cast consumes the actor's
    # reaction. Emit ReactionTriggered so downstream consumers (UI,
    # reaction-pool accounting, future off-turn polling) can observe the
    # spend. ``trigger_event_uuid`` is empty until a proper trigger model
    # threads the originating event UUID through.
    if is_reaction_cast:
        _emit(
            live,
            ReactionTriggered(
                actor_id=actor_id,
                reaction_name=intent.spell_id or "",
                trigger_event_uuid="",
            ),
        )

    # SRD 5.2 Counterspell — drain a pending "cast_spell" reaction BEFORE the
    # slot is spent, so an interrupted caster keeps it (docs/dev/reaction-queue.md,
    # "Slot-consumption redesign"). True when the cast was countered: what it was
    # cast with is wasted, and the turn has ended or goes on already.
    if _drain_counterspell_reaction(live, current, intent, action_cost):
        return

    slot_spent = _spend_spell_slot(live, current, intent)

    # C17 — ``SpellCast`` metadata event (component/material/ritual bookkeeping,
    # never enforced). Emitted right after the slot gate passes so it is
    # ordered before any resolution events (damage, saves, ...) the cast produces.
    _emit_spell_cast_for_on_turn_intent(live, actor_id, intent)

    # SRD §Limited-Use Features — every action-economy / slot gate has
    # passed and the invocation is now committed to resolving; record the spend on
    # the caster's per-rest use counter so a later same-rest invocation rejects
    # above. The early gate rejects an over-cap invocation before reaching here, so
    # this only increments a within-cap use (no-op for uncapped / non-feature intents).
    _record_capped_feature_use(live, actor_id, intent.feature_id, feature_invocation)

    # SRD 5.2 Rage — a committed Bonus-Action extension, read by this turn's
    # ``engine:rage-extension`` hook.
    _record_rage_extension(live, actor_id, feature_invocation)
    _end_concentration_on_rage(live, actor_id, intent, feature_invocation)

    # SRD 5.2 Wild Shape — a committed Bonus-Action leave ends the form (no-op
    # for every other intent).
    _leave_wild_shape(live, actor_id, feature_invocation)

    # SRD 5.2 Flurry of Blows — the committed invocation owes the monk its
    # Unarmed Strikes (no-op for every other intent).
    _grant_flurry_strikes(live, actor_id, intent)

    # SRD 5.2 Action Surge — the committed surge adds the extra action (no-op
    # for every other intent).
    _grant_action_surge(live, actor_id, intent)

    # Font of Magic's slots and points, Lay on Hands' Remove Poison (no-op for
    # every other intent).
    _apply_feature_resources(live, current, intent)

    # SRD §Item Charges — the item-charge gate above has passed; commit the
    # spend on the actor's per-rest charge counter (no-op for uncapped /
    # non-use_item intents). ``@item.uses.value`` reads the pool before it.
    item_uses_remaining = _item_uses_remaining(live, actor_id, intent)
    _record_item_charge_spend(live, actor_id, intent)

    # ── Typed-Activity resolution ─────────────────────────────────
    #
    # Fetch the typed entity for the intent's kind from the lib loader and
    # collect the activities the resolver will walk.
    aimed_at = _find_combatant(live, intent.target_id) if intent.target_id else None
    resolved = _resolve_intent_activities(
        intent,
        feature_invocation,
        current,
        stat_block_slug=_current_stat_block_slug(live, current.entity_id),
        target_type=aimed_at.creature_type if aimed_at is not None else None,
        thrown=aimed_at is not None
        and not _id_reaches(live, current.entity_id, aimed_at.entity_id, current.melee_reach_ft),
    )
    activities = resolved.activities
    cast_spell = resolved.cast_spell
    fetched_weapon = _enchanted_weapon(live, current, resolved.fetched_weapon)
    spellcasting_ability = resolved.spellcasting_ability

    # SRD 5.2 §Areas of Effect — an intent whose save, damage or heal activity
    # carries a template resolves against the creatures that area affects
    # (``_area_targets``); any other intent resolves against its named target.
    placed_since = len(live.event_log)
    targets = _resolve_targets(live, current, intent, activities, cast_spell)

    # SRD §Reactions — drain any pending target-owned reactions (Shield)
    # BEFORE the sidecar projection below, so a just-applied reaction effect
    # (Shield's +5 AC) folds into this very resolution's hydration payload.
    # Returns the target ids whose reaction fired against a
    # Magic Missile trigger — needed for the carve-out injection below.
    shielded_vs_magic_missile = _drain_pre_resolution_reactions(live, current, intent, targets)

    # The orchestrator already owns the per-entity passive sidecars; project
    # them once and hand the two dicts ``build_activity_context`` needs in
    # (it stays pure — no orchestrator import, no double-compute).
    payload = _build_hydration_payload(live)

    # SRD Shield — *"...and you take no damage from Magic Missile."* Inject
    # the transient, spell-slug-scoped force carve-out into THIS payload only
    # (rebuilt fresh per resolution; nothing persists). No-op for an empty
    # set (guard inside the helper).
    _apply_magic_missile_shield_carveout(payload, shielded_vs_magic_missile)

    pre_event_count = len(live.event_log)

    # SRD 5.2 Spiritual Weapon — a construct's Bonus-Action repeat resolves
    # here, after the target's readied reactions drained (no-op otherwise).
    _resolve_construct_attack_intent(live, current, intent)

    actx: ActivityResolutionContext | None = None

    if not activities:
        # A spell or item with no activities, or a non-resolving intent kind.
        # Emit nothing, but log the loss — never a silent no-op. (Unknown
        # content was refused before anything was spent:
        # ``_unknown_content_failure``, ``_no_attack_failure``.)
        if intent.intent_type == "cast_spell" and intent.spell_id:
            _LOGGER.warning("activity_resolution_empty slug=%s", intent.spell_id)
        elif intent.intent_type == "use_item" and intent.item_id:
            _LOGGER.warning("activity_resolution_empty slug=%s", intent.item_id)
    else:
        # SRD 5.2 §Weapon Mastery — Cleave: the once-per-turn
        # gate + the deterministic second target, both pre-resolved here
        # (spatial + per-turn state are orchestrator-owned); ``attack.py``
        # chains the extra roll only when BOTH are set. ``None``/False for
        # every non-cleave weapon and non-attack intent. Single-target
        # distance read (weapon attacks resolve against one primary target).
        _primary_distance_ft = (
            _target_distance_map(live, current.entity_id, targets).get(targets[0].entity_id)
            if targets
            else None
        )
        cleave_available = _cleave_available(current, fetched_weapon, _primary_distance_ft)
        cleave_candidate = (
            _cleave_candidate(live, current, fetched_weapon, targets) if cleave_available else None
        )
        # Every PER-TARGET sidecar is built
        # over the primary targets PLUS the cleave candidate, so the chained
        # roll sees the candidate's own full SRD geometry (visibility, cover,
        # distance, range tier, Dodge, Help, Vex) through the same
        # ``_attack_roll_sources`` path as a main swing. ``ctx.targets``
        # itself stays the PRIMARY list — damage / effects / turn-state
        # writebacks never treat the candidate as a primary target. The
        # Help/Vex one-use pops also walk this list: a chained
        # ``AttackRolled`` against the candidate consuming a Help or Vex
        # grant held against IT is SRD-correct ("the next attack roll
        # against that creature").
        geometry_targets: list[Combatant] = (
            [*targets, cleave_candidate] if cleave_candidate is not None else targets
        )
        # SRD 5.2 Versatile property — the attacker's declared
        # two-handed grip (``intent.two_handed``) applies only when the
        # weapon carries VERSATILE AND this swing is an actual melee attack
        # (not a Thrown weapon being thrown at range, per
        # ``_versatile_grip_applies``). Single-target-distance read: weapon
        # attacks resolve against one primary target, so the first entry's
        # distance stands in for "this swing's" distance.
        use_versatile_damage = intent.two_handed and _versatile_grip_applies(
            fetched_weapon, _primary_distance_ft
        )
        casting = _spell_and_level(intent, activities, cast_spell)
        source = cast_spell or _spell_from_item(intent)
        actx = build_activity_context(
            current,
            targets,
            rng=live.rng,
            event_emitter=_resolution_emitter(live, current),
            slot_level=intent.slot_level,
            base_spell_level=cast_spell.level if cast_spell is not None else None,
            spellcasting_ability=spellcasting_ability,
            concentration=cast_spell.concentration if cast_spell is not None else False,
            source_passive_effects=resolved.source_passive_effects,
            effect_source=resolved.effect_source,
            settled_saves=_settled_saves(
                live,
                current,
                source.slug if source is not None else intent.item_id or "",
                targets,
                payload["save_modifiers"],
            ),
            activity_source_id=intent.weapon_id or intent.stat_block_action_id,
            # ``spell_book`` is the Foundry-uuid → Spell map a ``CastActivity``
            # delegates through (scroll/wand casting a referenced spell) — the
            # real uuid→Spell resolution over THIS invocation's own resolved
            # activities. A miss is not silent: ``resolve_cast``
            # (activities/cast.py) logs ``cast_spell_unresolved uuid=...`` at
            # WARNING and returns.
            spell_book=_build_cast_spell_book(activities),
            # SRD §Casting a Spell at a Higher Level — a charges_to_spend
            # ``use_item`` upcast forces the delegated cast to the level the
            # extra charges paid for; ``None`` (the common case) lets
            # ``resolve_cast`` fall through to the wrapper's own/base level.
            cast_level_override=_item_cast_level_override(intent),
            # SRD 5.2 Bardic Inspiration: the die THIS attack asks to redeem
            # (``PlayerIntent.redeem_granted_die``), sized from the granting
            # bard now — ``None`` for every non-attack intent and an attack
            # that asks for none.
            granted_die=_redeemed_die(live, current, intent),
            potent_cantrip=(
                cast_spell is not None
                and cast_spell.level == 0
                and _POTENT_CANTRIP in _granted_feature_slugs(current)
            ),
            # A feature's or an item's save activity states its own DC; the
            # caster's spell DC is a spell's (and an item cast's) alone.
            activities_state_own_dc=bool(intent.feature_id) or intent.intent_type == "use_item",
            item_user_abilities=resolved.item_user_abilities,
            item_spell_modifier=resolved.item_spell_modifier,
            item_uses_remaining=item_uses_remaining,
            # SRD 5.2 Light: the extra attack adds no positive ability modifier —
            # unless Two-Weapon Fighting: "you can add your ability modifier to
            # the damage of that attack if you aren't already adding it".
            suppress_positive_ability_damage_mod=(
                funding == "light_offhand" and "two-weapon-fighting" not in current.fighting_styles
            ),
            # SRD 5.2 Versatile property — see
            # ``use_versatile_damage`` computation above.
            use_versatile_damage=use_versatile_damage,
            # SRD 5.2 §Weapon Mastery — Cleave: see the
            # ``cleave_available`` / ``cleave_candidate`` computation above.
            # The monster site does not thread these: a monster attack
            # carries no ``Weapon``, so it can never cleave today.
            cleave_available=cleave_available,
            cleave_candidate=cleave_candidate,
            # SRD 5.2 Lay on Hands — the ``@scaling`` token this resolution's
            # formulas see: the pool points drawn, set only when the resolved
            # feature activity scales its own-pool cost by amount.
            scaling_value=(
                feature_invocation.scaling_value if feature_invocation is not None else None
            ),
            conjuration=_conjuration_carrier(live, current, intent),
            # A stat-block command (C21) rolls at the stat block's
            # own scores and Proficiency Bonus.
            stat_block_magnitudes=(
                _own_attack_magnitudes_of(live, current) if intent.stat_block_action_id else None
            ),
            # SRD 5.2 Knocking Out a Creature — the attacker's choice, for its
            # own ``attack`` only (``_reject_knock_out_not_melee`` vetted it).
            knock_out=intent.knock_out and intent.intent_type == "attack",
            knock_out_exempt_ids=frozenset(live.summons),
            # A character has no alignment here: ``damage_type`` "necrotic" says
            # that an evil one casts Spirit Guardians.
            damage_type_choices=(
                _feature_damage_type_choices(current, intent, feature_invocation)
                | _chosen_spell_damage(intent)
                | _damage_by_alignment(
                    casting[0] if casting else None, evil=intent.damage_type == "necrotic"
                )
            ),
            healing_minimums=_feature_healing_minimums(intent, feature_invocation),
            # "Each time you hit with it, you cause it to deal its normal damage
            # type or Radiant damage", chosen with the attack.
            weapon_damage_type=(
                "radiant"
                if intent.damage_type == "radiant"
                and _imbued_with(live, current.entity_id, resolved.fetched_weapon)
                else None
            ),
            **_pc_attack_context_kwargs(
                live,
                current,
                geometry_targets,
                base_weapon=resolved.fetched_weapon,
                weapon=fetched_weapon,
                payload=payload,
                # SRD 5.2 §Cover — an area of effect measures cover from its
                # point of origin, which for a target-origin template is NOT the
                # caster's cell. ``None`` for every non-AoE cast/attack ⇒ the
                # caster's cell.
                cover_origin=_area_cover_origin(live, current.entity_id, intent, activities),
            ),
        )
        followed = _hit_followed(live, actor_id, intent, cast_spell)
        actx = replace(
            actx,
            hit_reaction=_shield_reaction(live, current),
            willing_ids=_willing_ids(intent, current, activities),
            spell_option_id=_spell_option_of(intent),
            caster_checks=(intent.item_id, intent.activity_id) in ITEMS_THAT_BIND,
            healing_bonus=(
                _LIFE_HEALING + slot_spent
                if slot_spent and _DISCIPLE_OF_LIFE in _granted_feature_slugs(current)
                else 0
            ),
            spell_damage_bonus=spell_damage_bonus(live, current, cast_spell),
            spell_damage_bonus_once=spell_damage_bonus_once(live, current, cast_spell),
            affinity=affinity(live, current, cast_spell),
            strike=strike(live, current, intent, fetched_weapon),
            brutal_dice=brutal_strike_dice(current, intent),
            healing_is_shared=intent.spell_id in _SHARED_HEALING,
            heals_at_most=_heals_at_most(current, cast_spell, slot_spent, intent.feature_id),
            variables=(
                actx.variables | {"in_crit": 1}
                if followed is not None and followed.is_crit
                else actx.variables
            ),
            attack_die_floor=_die_floor_of(live, followed),
        )
        with _simultaneous_volley(
            live, simultaneous=_strikes_simultaneously(intent, activities, cast_spell)
        ):
            for activity in activities:
                resolve_activity(activity, actx, weapon=fetched_weapon)
        _bless_healer(live, current, slot_spent, pre_event_count)
        _drain_life(live, current, intent, pre_event_count)
        command = _stat_block_action(
            _current_stat_block_slug(live, actor_id), intent.stat_block_action_id
        )
        if command is not None:
            _apply_action_outcome(live, current, command[1], actx, pre_event_count)

        # SRD 5.2 Bardic Inspiration — a die rolled this resolution is spent.
        _expend_granted_die(live, current, actx)

        # SRD 5.2 §Actions in Combat — Help: one-use pop. If this attack
        # landed against a target the caster's Help grant was folded onto
        # (``target_help_advantage`` above), spend exactly ONE matching
        # helper's grant now that the roll has happened.
        _pop_help_grant(live, current.entity_id, geometry_targets, pre_event_count)

        # SRD 5.2 §Weapon Mastery — Vex / Sap: spend the
        # one-use grants/marks that PRE-EXISTED this resolution and were
        # CONSUMED by an attack roll this resolution (mirrors the Help pop
        # immediately above) BEFORE folding any NEW procs THIS resolution
        # produced — a fresh vex/sap proc from THIS hit must survive to gate
        # the attacker's/target's NEXT attack, not this one.
        _pop_vex_grants(live, current.entity_id, geometry_targets, pre_event_count)
        _pop_sap_mark(live, current.entity_id, pre_event_count)
        _fold_mastery_procs(live, current.entity_id, actx)

        # SRD 5.2 §Actions in Combat — Hide, break clause: "the condition
        # ends on you immediately after ... you make an attack roll" or
        # "cast a spell with a Verbal component." The swing/cast just
        # resolved above still benefited from Invisible (the attack
        # context was built before this removal, so the C12 advantage
        # fold already applied) — this only affects the NEXT action.
        _break_hide_on_attack_or_verbal_cast(live, current, intent, cast_spell)

        # "Once per turn": the resolver marks the use, the orchestrator owns the
        # actor-state write.
        _record_sneak_attack_spent(live, current, actx)
        _record_savage_attacker_spent(live, current, actx)

        # SRD 5.2 §Spell Descriptions — typed forced-movement riders (e.g.
        # Thunderwave's "pushed 10 feet away from you") fire after the
        # save/damage resolution so the push never perturbs the seeded roll
        # order and a target that died is left where it fell.
        _apply_forced_movement_riders(live, current, intent, pre_event_count)
        _repel(live, current, intent, pre_event_count)
        _brutal_blows(live, actor_id, intent, actx)
        _after_stunning_strike(live, current.entity_id, intent, pre_event_count)
        _after_open_hand(live, current.entity_id, intent, pre_event_count, funding)

        # SRD 5.2 §Two-Weapon Fighting — after a resolved MAIN-HAND swing
        # (never the off-hand swing itself) with a Light weapon, record its
        # slug so a same-turn different-Light-weapon attack opens the
        # off-hand Bonus Action window (``_twf_window_open``). Recorded
        # unconditionally on hit-or-miss (SRD: the option is "when you take
        # the Attack action... you can use a Bonus Action", not gated on
        # the main-hand swing landing).
        if (
            intent.intent_type == "attack"
            and funding != "light_offhand"
            and fetched_weapon is not None
            and WeaponProperty.LIGHT in fetched_weapon.properties
        ):
            _update_combatant(live, actor_id, light_weapon_swing_slug=fetched_weapon.slug)
            current = _current_actor(live)

        # SRD 5.2 Loading — after ANY resolved swing (main-hand or off-hand)
        # with a Loading weapon, mark the actor's one-fire-per-turn cap so a
        # subsequent same-turn attack attempt with a Loading weapon is
        # rejected pre-budget above. Recorded unconditionally
        # on hit-or-miss, mirroring the Light-weapon record above — the
        # SRD caps firing the weapon, not landing the shot.
        if (
            intent.intent_type == "attack"
            and fetched_weapon is not None
            and WeaponProperty.LOADING in fetched_weapon.properties
        ):
            _update_combatant(live, actor_id, loading_weapon_fired_this_turn=True)
            current = _current_actor(live)

    _apply_teleport(live, current, intent, activities)
    if _stabilizes(intent) and intent.target_id is not None:
        _emit(live, Stabilized(target_id=intent.target_id))

    # SRD §Concentration — the concentration anchor, then ``Combatant.concentration_effect_id``
    # and the persistent lifecycle links
    # (concentration ownership, effect→condition bijection, ways out).
    cast_spell, actx = _what_was_cast(intent, activities, cast_spell, actx)
    _fold_resolution_outcome(
        live,
        current,
        spell=cast_spell,
        actx=actx,
        pre_event_count=pre_event_count,
        concentration_max_rounds=_concentration_max_rounds(cast_spell),
        spared_ids=intent.excluded_target_ids,
        placed_since=placed_since,
    )
    _sync_legendary_resistance(live, pre_event_count)

    # SRD §Hold Person / §Hold Monster — *"At the end of each of its turns,
    # the target repeats the save."* This runs as the ``engine:repeat-save``
    # ``turn_end`` hook inside ``_end_turn_and_advance``, NOT here: a bonus
    # action does not end the turn, so it must not trigger a repeat save.
    #
    # Advance the turn. End-of-round wraps to next round + emits a
    # RoundStarted. Keeping the additive surface minimal: TurnEnded →
    # TurnStarted (and RoundStarted on wrap) is what a narrator-side consumer
    # needs to see.
    #
    # SRD §Action Economy — a bonus action does NOT end the turn; the
    # actor keeps initiative and may follow with a regular Action.
    #
    # Every swing outside the Attack action (``funding`` other than
    # ``"action"``: the Light extra attack, a Flurry strike, the Bonus Unarmed
    # Strike) is bonus-funded too, and ``is_bonus_action`` only covers a
    # Bonus-Action cast or feature. Without this a one-attack actor's extra
    # swing would reach ``_attack_action_is_spent`` below and end the turn,
    # discarding the movement it still owes. A free ``special`` activation
    # (Action Surge) is part of the turn rather than an action, so it keeps
    # the turn too, and so does a spell cast with the Reaction.
    #
    # The one exception: a Bonus Unarmed Strike made AFTER a one-attack Monk's
    # Attack action is what the turn was held open for
    # (``_bonus_unarmed_strike_open``), so it ends the turn. Made first, the
    # Attack action is still to come and the turn is kept.
    if funding == "martial_arts_bonus" and _attack_action_is_spent(live, current):
        _end_action(live, actor_id, intent)
        return
    if (
        is_bonus_action
        or action_cost.is_reaction_cast
        or action_cost.is_free_action
        or funding != "action"
    ):
        _keep_turn(live)
        return
    # SRD §Extra Attack — a main-hand attack keeps the turn while
    # swings remain this Action, OR a two-weapon-fighting off-hand window
    # is still open (``_attack_action_is_spent``), OR a Monk can still make
    # its Bonus Unarmed Strike (``_bonus_unarmed_strike_open``), OR the hit can be
    # followed by a smite (``_spells_after_the_hit``).
    if _economy_intent_type(intent) == "attack" and (
        not _attack_action_is_spent(live, current)
        or _bonus_unarmed_strike_open(live, actor_id, intent, attack_weapon)
        or _spells_after_the_hit(live, actor_id)
    ):
        _keep_turn(live)
        return
    # An Action intent ends the turn unless an Action Surge extra action is left.
    _end_action(live, actor_id, intent)
