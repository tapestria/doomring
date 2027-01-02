"""``_emit`` and what follows from an event: every change of the live state that an event stands
for, and the events that come of it, such as a broken Concentration or a repeated save.

One module, because all of it leads back to ``_emit``."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Final, Literal, cast

from dnd5e_srd_data.schema.common import Activity, HealActivity, SaveActivity
from dnd5e_srd_data.schema.monster import ActionCondition, CreatureSize, MonsterAction
from dnd5e_srd_data.schema.spell import Spell, SpellEnding

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.conjuration import UNSUMMONED_ROLL_DATA
from dnd5e_engine.activities.context import (
    ActivityResolutionContext,
    AttackKind,
    DamageReaction,
    DamageReduction,
)
from dnd5e_engine.activities.d20 import (
    HALFLING_LUCK,
    AdvantageSources,
    D20Result,
    roll_d20_test,
)
from dnd5e_engine.activities.dice import roll_expr, rolled_damage_part
from dnd5e_engine.activities.effects import (
    effect_id_from_name,
    hides_until_it_acts,
    is_condition_immune,
    is_duplicate,
    opens_to_attack,
    passive_effect_to_active_effect,
    spoils_next_attack,
)
from dnd5e_engine.activities.formula import resolve_damage_block
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.activities.save import deal_failed_save_damage, spell_save_dc
from dnd5e_engine.areas import area_template, template_placed
from dnd5e_engine.combat.brutal_strike import STAGGERED, SUNDERED
from dnd5e_engine.combat.effect_projection import (
    _avoided_with_advantage,
    _build_hydration_payload,
    _hp_max_raise,
    _is_warded,
    _on_hit_extra_damage,
    _save_entry,
    _shown_up_by,
    _what_wards,
)
from dnd5e_engine.combat.intents import ReactionOffer
from dnd5e_engine.combat.live_state import _LastingArea, _LiveCombat, _OpenHit, _Volley
from dnd5e_engine.combat.roster import (
    _TURNED_EFFECT_ID,
    _attacks_per_action,
    _can_take_a_reaction,
    _clamp_movement_budget,
    _class_levels,
    _current_movement_cap,
    _current_stat_block_slug,
    _dodge_benefit_active,
    _effective_speed,
    _endings_of,
    _feature_use_spent,
    _feature_uses_left,
    _features_in_force,
    _fell,
    _find_combatant,
    _granted_feature_slugs,
    _has_persistent_rage,
    _hp_max_for,
    _increment_feature_use,
    _is_wild_shaped,
    _makes_death_saves,
    _origin_entity,
    _rage_effect,
    _refit_movement,
    _remove_from_roster,
    _restore_withheld_movement,
    _scale_values_of,
    _size_of,
    _stat_block_athletics,
    _stat_block_magnitudes_of,
    _target_kind_for,
    _transform_of,
    _update_combatant,
)
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _attacker_vex_advantage_map,
    _caught_in,
    _combatant_can_see,
    _condition_source_entity,
    _covered_cells,
    _fear_source_in_sight,
    _hostile_adjacent_to_attacker,
    _invisibility_pierced_maps,
    _marked_by,
    _may_be_thrown_at,
    _monster_attack_range_ft,
    _pack_tactics_map,
    _ruled_by,
    _strongest_first,
    _target_cover_map,
    _target_distance_map,
    _target_help_advantage_map,
    _target_visibility_maps,
    _walked_through,
)
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    Ability,
    ActionOutcomeText,
    ActorMoved,
    AdvantageSource,
    AreaTargeted,
    AttackRolled,
    CastFailed,
    CombatantJoined,
    CombatantLeft,
    CombatantLeftReason,
    CombatantMoved,
    CombatEvent,
    ConcentrationCheck,
    ConcentrationDropped,
    ConditionApplied,
    ConditionRemoved,
    ConditionType,
    DamageApplied,
    DamageReduced,
    Death,
    EffectApplied,
    EffectExpired,
    EffectExpiryReason,
    HealingApplied,
    HeldOn,
    KnockedOut,
    LegendaryResistanceUsed,
    ReactionTriggered,
    SaveCause,
    SaveRolled,
    SpellCast,
    Stabilized,
    TempHpApplied,
    TurnStarted,
    Unconscious,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.outcome import DeathRecord, KnockOutRecord
from dnd5e_engine.rules.conditions import (
    Condition,
    active_condition_names,
    d20_test_penalty,
    is_condition_active,
)
from dnd5e_engine.spellcasting import (
    emanation_halves_speed,
    ground_harm,
    lasting_emanation,
    lasting_ground,
)
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import (
    UNTIL_END_OF_TURN,
    ActiveEffect,
    ActiveEffectDuration,
    EffectSource,
)

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _sync_legendary_resistance(live: _LiveCombat, pre_event_count: int) -> None:
    """C18 §Monster action economy — reconcile Legendary Resistance state
    after a resolution that may have rolled a save.

    Scans ``live.event_log[pre_event_count:]`` for ``LegendaryResistanceUsed``
    (the "read the events" pattern the reaction drains use) and, for each
    one not yet processed, decrements the AUTHORITATIVE
    ``Combatant.legendary_resistances_remaining`` and
    ``live.legendary_resistance_armed`` — the per-resolution hydration
    payload the primary conversion (``save_primitive.roll_save``) actually
    mutated was a disposable COPY (``_build_hydration_payload``), so this is
    the one place those two canonical stores are written down for THAT path.

    Idempotent: every processed event's log index is recorded in
    ``live.legendary_resistance_applied_event_indices`` and never processed
    again. The orchestrator-level save paths
    (``_emit_legendary_resistance_used``) record their index at emit time —
    they already decremented both stores directly — so a scan window that
    wraps one of them (the concentration check fires from INSIDE
    ``resolve_activity``) skips it, and two overlapping windows can never
    double-decrement either. The set is bounded by the combat's total
    Legendary Resistance uses.

    A no-op when the resolution converted nothing (the common case — every
    currently-legal combat is byte-identical).
    """
    for index, ev in enumerate(live.event_log[pre_event_count:], start=pre_event_count):
        if not isinstance(ev, LegendaryResistanceUsed):
            continue
        if index in live.legendary_resistance_applied_event_indices:
            continue
        live.legendary_resistance_applied_event_indices.add(index)
        armed = live.legendary_resistance_armed.get(ev.actor_id, 0)
        if armed > 0:
            live.legendary_resistance_armed[ev.actor_id] = armed - 1
        bearer = _find_combatant(live, ev.actor_id)
        if bearer is not None:
            bearer.legendary_resistances_remaining = ev.uses_remaining


def _consume_armed_legendary_resistance(live: _LiveCombat, target: Combatant) -> int | None:
    """SRD 5.2 Legendary Resistance ("If the monster fails a saving throw, it
    can choose to succeed instead") for the orchestrator-level save rolls
    that bypass the typed activity resolver entirely (the end-of-turn repeat
    save, the concentration check, and the Grapple/Shove unarmed-option save)
    — ``activities/save_primitive.roll_save`` never runs for any of these, so
    its conversion never sees them. Death saves are OUT OF SCOPE by design —
    a death save has no DC/pass-fail shape this gate applies to.

    Mirrors the primary conversion's gate exactly: a no-op (``None``) unless
    ``target`` has an armed use (``live.legendary_resistance_armed``) AND at
    least one use remains (``Combatant.legendary_resistances_remaining``). On
    a hit, decrements both AUTHORITATIVE stores directly (no disposable
    hydration copy is in play on these paths) and returns the NEW remaining
    count. It emits nothing: the caller flips its own ``succeeded`` flag,
    emits its roll (a ``SaveRolled``, or the concentration check's
    ``ConcentrationCheck``) with the converted outcome, THEN calls
    ``_emit_legendary_resistance_used`` — the event's documented "after the
    roll it converts" order. Draws no dice.
    """
    armed = live.legendary_resistance_armed.get(target.entity_id, 0)
    if armed <= 0 or target.legendary_resistances_remaining <= 0:
        return None
    live.legendary_resistance_armed[target.entity_id] = armed - 1
    target.legendary_resistances_remaining -= 1
    return target.legendary_resistances_remaining


def _emit_legendary_resistance_used(live: _LiveCombat, target_id: str, uses_remaining: int) -> None:
    """Emit the ``LegendaryResistanceUsed`` for a conversion
    ``_consume_armed_legendary_resistance`` already applied, and record its
    log index in ``live.legendary_resistance_applied_event_indices`` so an
    enclosing ``_sync_legendary_resistance`` window (the concentration check
    fires from INSIDE ``resolve_activity``) never decrements it a second
    time. Callers invoke this AFTER their own ``SaveRolled`` /
    ``ConcentrationCheck``.
    """
    _emit(live, LegendaryResistanceUsed(actor_id=target_id, uses_remaining=uses_remaining))
    live.legendary_resistance_applied_event_indices.add(len(live.event_log) - 1)


def _attacker_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    origin_cell: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block that every creature's
    resolution shares, a character's or a monster's: what depends only on the
    actor, its targets and the hydration ``payload``, never on the activity,
    spell or weapon. ``origin_cell`` is an area's point of origin, which cover
    is measured from (``_target_cover_map``)."""
    target_unseen, attacker_unseen_by = _target_visibility_maps(live, current, target_list)
    attacker_invisibility_pierced_by, target_invisibility_pierced = _invisibility_pierced_maps(
        live, current, target_list
    )
    return {
        "on_hit_extra_damage": _on_hit_extra_damage(live, current),
        "hunted_ids": _marked_by(live, current.entity_id, _HUNTERS_MARK),
        "shown_up_by": _shown_up_by(live, current, target_list),
        **_what_wards(live, current, target_list),
        "passive_damage_modifiers": payload["passive_damage_modifiers"],
        "save_modifiers": payload["save_modifiers"],
        "check_modifiers": payload["check_modifiers"],
        "d20_test_penalty": payload["d20_test_penalty"],
        "target_cover": _target_cover_map(
            live, current.entity_id, target_list, origin_cell=origin_cell
        ),
        "target_distance_ft": _target_distance_map(live, current.entity_id, target_list),
        # SRD 5.2 §Actions in Combat, Dodge (C16b): *"any attack roll made
        # against you has Disadvantage if you can see the attacker"*: the
        # dodging target must also see THIS attacker (``current``).
        "target_dodging": {
            t.entity_id: _dodge_benefit_active(live, t) and _combatant_can_see(live, t, current)
            for t in target_list
        },
        # SRD 5.2 §Actions in Combat, Help, Assist an Attack Roll: from an
        # ally of the attacker, a monster's or a character's. The one-use pop
        # fires after resolution.
        "target_help_advantage": _target_help_advantage_map(live, current.entity_id, target_list),
        "attacker_grappler_id": _condition_source_entity(live, current, "grappled"),
        "target_unseen": target_unseen,
        "attacker_unseen_by": attacker_unseen_by,
        "attacker_invisibility_pierced_by": attacker_invisibility_pierced_by,
        "target_invisibility_pierced": target_invisibility_pierced,
        # SRD 5.2 Frightened line-of-sight gate (C16b): PRE-RESOLVED
        # attacker-own-perception flag.
        "attacker_fear_source_in_sight": _fear_source_in_sight(live, current),
        # SRD 5.2 "Ranged Attacks in Close Combat": per-ATTACKER flag folded
        # into attack disadvantage (attack.py, "ranged_in_melee") for an
        # effectively-ranged attack.
        "attacker_ranged_in_melee": _hostile_adjacent_to_attacker(live, current),
        # SRD 5.2 §Weapon Mastery, Vex / Sap: PRE-RESOLVED per-target
        # vex-grant / per-attacker sap-mark flags. A monster's attack makes
        # neither (no ``Weapon``), but can use up what a weapon hit left.
        "attacker_vex_advantage": _attacker_vex_advantage_map(live, current.entity_id, target_list),
        "attacker_sapped": current.entity_id in live.sap_marks,
        # C18 §Monster action economy, Legendary Resistance sidecars: any
        # resolution can force a save on a creature holding a pre-armed
        # conversion.
        "legendary_resistance_armed": payload["legendary_resistance_armed"],
        "legendary_resistances_remaining_by_entity": payload[
            "legendary_resistances_remaining_by_entity"
        ],
        # C18 §Monster action economy, Pack Tactics holds whichever entry
        # point drives its bearer: a monster's turn, a form's (C21) or a
        # host-driven monster's. ``attack.py`` applies it only to an attacker
        # carrying the trait.
        "pack_tactics_ally_adjacent": _pack_tactics_map(live, current, target_list),
        # C18 §Monster action economy, Undead Fortitude is a TARGET-side
        # trait, so this handshake dict is threaded at every
        # ``build_activity_context`` call site. See ``_LiveCombat.
        # undead_fortitude_holds`` / the ``ActivityResolutionContext``
        # field docstring for the full contract — this MUST be the live
        # object itself, never a copy.
        "undead_fortitude_holds": live.undead_fortitude_holds,
        "damage_reaction": _damage_reaction(live, current),
    }


def _monster_context_kwargs(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    payload: dict[str, Any],
    *,
    origin_cell: str | None = None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block shared by every monster
    resolution path (its attacks, its stat-block spells):
    ``_attacker_context_kwargs`` and what only a stat block has. What depends
    on the activity or spell stays per call (``slot_level``,
    ``spellcasting_ability``, ``source_passive_effects``, ...)."""
    return _attacker_context_kwargs(
        live, current, target_list, payload, origin_cell=origin_cell
    ) | {
        # C18 §Monster action economy, Sunlight Sensitivity: a monster
        # attack/cast is the only path its bearer resolves through today.
        "attacker_in_sunlight": live.scene_sunlight,
        # C21: a transformed monster's turn rolls at its form's real
        # scores and Proficiency Bonus. A template monster's own actions take
        # its stat block's instead (``_monster_attack_context``); its spells
        # keep the spellcasting model (``build_context._casts_from_stat_block``).
        "stat_block_magnitudes": _stat_block_magnitudes_of(live, current),
        # A summon stat block seated with no summoner (an Animated Object
        # fought as a foe) reads the level its spell prints it at.
        "summon_roll_data": UNSUMMONED_ROLL_DATA.get(
            _current_stat_block_slug(live, current.entity_id) or ""
        ),
    }


#: What a context has to say of its spell when no spell is cast.
_NO_SPELL: Final[Mapping[str, Any]] = {
    "slot_level": None,
    "base_spell_level": None,
    "spellcasting_ability": None,
    "concentration": False,
    "source_passive_effects": [],
    "spell_book": {},
}


#: ``ActiveEffect.flags`` key: the effect ends when its target takes damage.
_ENDS_ON_DAMAGE_FLAG: Final = "ends_on_damage"

#: ``ActiveEffect.flags`` key: the action its creator can't use on its target.
_SPARED_FROM_FLAG: Final = "spared_from"

_SIZES: Final = tuple(CreatureSize)


def _emit_outcome_text(
    live: _LiveCombat, actor_id: str, action: MonsterAction, target_ids: list[str], text: list[str]
) -> None:
    if target_ids and text:
        _emit(
            live,
            ActionOutcomeText(
                actor_id=actor_id, action_slug=action.slug, target_ids=target_ids, text=text
            ),
        )


def _impose_action_condition(
    live: _LiveCombat,
    source_id: str,
    target_id: str,
    action: MonsterAction,
    given: ActionCondition,
    *,
    save: SaveRolled | None,
) -> bool:
    """Give ``target_id`` one condition of ``action``'s outcome, within the
    limits the text sets: the target's size, its immunities, how many creatures
    can be held at once. ``save`` is the one the target failed, which a repeated
    save rolls against. Whether it landed."""
    target = _find_combatant(live, target_id)
    if target is None or not target.is_alive:
        return False
    if given.max_size is not None and _SIZES.index(_size_of(live, target)) > _SIZES.index(
        given.max_size
    ):
        return False
    statuses = cast(list[ConditionType], [given.condition, *given.with_it])
    warded = _is_warded(live, target, _find_combatant(live, source_id))
    if is_condition_immune(target, given.condition, imposed=statuses, warded=warded):
        return False
    if given.condition == "grappled":
        return _hold(live, source_id, target, action, given, statuses)
    if given.condition == "prone":
        # Prone lasts until the creature stands up: no effect owns it.
        if is_condition_active(Condition.PRONE, active_condition_names(target.conditions)):
            return False
        return _emit_condition_applied(live, target, "prone")
    flags: dict[str, Any] = {}
    if given.ends_on_damage:
        flags[_ENDS_ON_DAMAGE_FLAG] = True
    if given.lasts == "target_turn_end":
        flags["until_end_of_next_turn_of"] = target_id
    elif given.lasts == "source_turn_end":
        flags["until_end_of_next_turn_of"] = source_id
    effect = ActiveEffect(
        id=f"effect:{action.slug}:{given.condition}",
        name=action.name,
        origin=f"action:{action.slug}:{source_id}",
        target_id=target_id,
        statuses=set(statuses),
        duration=ActiveEffectDuration(rounds=given.minutes * 10 if given.minutes else None),
        flags=flags,
    )
    identity = (target_id, effect.id, effect.origin)
    # Again from the same creature: it starts over.
    live.active_effects[target_id] = _other_effects(live, effect)
    _emit(live, EffectApplied(effect=effect))
    for condition in statuses:
        if not is_condition_immune(target, condition, imposed=statuses, warded=warded):
            _emit(live, ConditionApplied(target_id=target_id, condition=condition))
    if given.lasts == "source_turn_start":
        live.reaction_effects_pending_expiry.setdefault(source_id, []).append(identity)
    if given.repeats_save is not None and save is not None:
        spec: dict[str, Any] = {
            "ability": save.ability,
            "dc": save.dc,
            "effect_name": effect.name,
            "condition": given.condition,
            "caster_id": source_id,
            "source_id": action.slug,
        }
        if given.repeats_save == "once":
            spec["once"] = (action, given.then)
        live.repeat_save_on_turn_end[identity] = [spec]
    return True


def _hold(
    live: _LiveCombat,
    source_id: str,
    target: Combatant,
    action: MonsterAction,
    given: ActionCondition,
    statuses: Sequence[ConditionType],
) -> bool:
    """A stat-block action's grapple, unless ``source_id`` holds ``target`` with
    it already, has no limb left ("from one of two claws"), or was felled by its own blow
    (SRD 5.2: a grapple ends "if the grappler has the Incapacitated condition")."""
    grappler = _find_combatant(live, source_id)
    if grappler is None or _fell(live, grappler):
        return False
    holding = _held_by(live, source_id, action.slug)
    if target.entity_id in holding or (given.at_most is not None and len(holding) >= given.at_most):
        return False
    _impose_grapple(
        live,
        source_id,
        target,
        source=action.slug,
        statuses=statuses,
        # SRD 5.2 prints 10 plus the stat block's Athletics bonus: the
        # Crocodile's "escape DC 12" with Strength 15. The Aboleth's is another.
        escape_dc=given.escape_dc or 10 + _stat_block_athletics(live, grappler),
        range_ft=_monster_attack_range_ft(action.activities, grappler.melee_reach_ft)
        or grappler.melee_reach_ft,
        spared_from=given.spared_from,
    )
    return True


def _expire_effect(live: _LiveCombat, effect: ActiveEffect, reason: EffectExpiryReason) -> None:
    _emit_expiry(live, (effect.target_id, effect.id, effect.origin), reason)


def _emit_expiry(
    live: _LiveCombat, identity: tuple[str, str, str], reason: EffectExpiryReason
) -> None:
    """End the effect with this identity (target, effect id, origin)."""
    target_id, effect_id, origin = identity
    _emit(
        live,
        EffectExpired(target_id=target_id, effect_id=effect_id, origin=origin, reason=reason),
    )


def _fold_condition_onto_combatant(
    live: _LiveCombat,
    entity_id: str,
    condition: str,
    *,
    save_dc: int | None = None,
    source_effect_id: str | None = None,
) -> None:
    """Materialise a condition on **both** condition stores: the coarse
    ``live.active_conditions`` name set (what ``views.py`` shows a host) and
    ``Combatant.conditions``,
    the typed list every projection reads (speed, incapacitated gate, save
    auto-fail, attack rows).

    Writing both here — rather than leaving ``active_conditions`` to each
    caller — is what makes this helper safe to call from OUTSIDE the
    ``ConditionApplied`` fold (``start_combat``'s 0-HP hydration is one such
    caller). A caller that set only one store would leave the two views
    disagreeing, which is exactly the class of bug the condition-immunity gates
    exist to prevent. The ``active_conditions`` write is deliberately BEFORE the
    idempotence guard, so it still lands for a combatant that is unknown or
    already carries the typed entry — preserving the pre-existing
    unconditional-write semantics of the ``ConditionApplied`` branch of
    ``_emit``.

    Idempotent per condition name, or per name and ``source_effect_id`` when one
    is given (two monsters can hold one creature); implied conditions are NOT materialised —
    ``is_condition_active`` resolves ``CONDITION_IMPLIES`` from the names.

    ``save_dc`` / ``source_effect_id`` are optional keyword-only overrides for
    the newly-materialised ``ActiveCondition`` — C14's Grapple option threads
    the escape DC and the imposing effect's id here (via
    ``_impose_grapple``) so later escape attempts read the
    STORED DC rather than recomputing it. Every other call site (the generic
    ``ConditionApplied`` fold in ``_emit``, ``start_combat``'s 0-HP hydration)
    leaves both at their ``None`` default — unchanged behavior.
    """
    live.active_conditions.setdefault(entity_id, set()).add(condition)
    c = _find_combatant(live, entity_id)
    if c is None or any(
        ac.condition == condition and source_effect_id in (None, ac.source_effect_id)
        for ac in c.conditions
    ):
        return
    new = [
        *c.conditions,
        ActiveCondition(
            condition=condition,
            source_entity_id="implied:event",
            scope="combat",
            applied_round=live.round_number,
            save_dc=save_dc,
            source_effect_id=source_effect_id,
        ),
    ]
    _update_combatant(live, entity_id, conditions=new)
    _clamp_movement_budget(live, entity_id)
    _end_what_incapacitation_ends(live, entity_id, condition)


def _emit_condition_applied(
    live: _LiveCombat,
    target: Combatant,
    condition: ConditionType,
    *,
    in_the_space_of: str | None = None,
) -> bool:
    """Emit ``ConditionApplied`` for a condition an action applies (Shove's
    Prone, Hide's Invisible) unless the target is immune — SRD 5.2: "If you
    have Immunity to a damage type or a condition, it doesn't affect you in any
    way." Takes the ``Combatant`` directly: both callers already hold it, so
    there is no need for a second lookup. Returns whether the condition
    landed."""
    if is_condition_immune(target, condition):
        _LOGGER.info(
            "condition_immune_suppressed status=%s target_id=%s", condition, target.entity_id
        )
        return False
    _emit(
        live,
        ConditionApplied(
            target_id=target.entity_id, condition=condition, in_the_space_of=in_the_space_of
        ),
    )
    return True


def _end_what_incapacitation_ends(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """What ``condition`` ends as it first lands on ``entity_id``, when it is
    Incapacitated or implies it (Paralyzed / Petrified / Stunned / Unconscious
    via ``CONDITION_IMPLIES``).

    Keyed to the condition's first materialisation on ``Combatant.conditions``,
    not a raw HP threshold. Two folds write that store, and whichever writes
    the condition first calls this, so it runs once however the condition
    arrives: ``_emit_apply_effect_applied`` for an effect's status (Hold
    Person's Paralyzed, whose ``ConditionApplied`` then finds the condition
    already there) and ``_fold_condition_onto_combatant`` for a bare
    ``ConditionApplied`` (0 HP's Unconscious).
    """
    if not is_condition_active(Condition.INCAPACITATED, [condition]):
        return
    # SRD 5.2 Incapacitated — "No Concentration. Your Concentration is broken."
    _drop_concentration(live, entity_id)
    # SRD 5.2 "Ending a Grapple" — "The condition also ends if the grappler has
    # the Incapacitated condition." Release every victim this newly
    # incapacitated combatant is grappling.
    _release_grapple_victims_of(live, entity_id)
    _end_rage_on_incapacitation(live, entity_id, condition)
    # SRD 5.2 Wild Shape: the form lasts "until you ... have the Incapacitated
    # condition".
    _end_wild_shape(live, entity_id, "incapacitated")
    _end_turning_by(live, entity_id, "incapacitated")


def _strip_condition_from_combatant(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """Drop the ``Combatant.conditions`` entries named ``condition`` after a
    ``ConditionRemoved``.

    Multi-source stacking guard (same rule ``_emit_apply_effect_expired``
    honours): an entry bridged from an effect that is STILL active is kept —
    ``_drop_concentration`` emits one ``ConditionRemoved`` per condition its
    dropped effect installed, and that must not clear a condition another live
    effect keeps imposing. The invariant: ``live.active_conditions``'s coarse
    name for ``condition`` agrees with whether a typed entry for it survives.
    ``_emit`` discards that name before calling us, so the name is re-added
    whenever an entry survives, whether or not this filter dropped any.
    """
    c = _find_combatant(live, entity_id)
    if c is None or not any(ac.condition == condition for ac in c.conditions):
        return
    live_effect_ids = {eff.id for eff in live.active_effects.get(entity_id, [])}
    new = [
        ac
        for ac in c.conditions
        if ac.condition != condition
        or (ac.source_effect_id is not None and ac.source_effect_id in live_effect_ids)
        or _is_own_unconscious_entry(live, entity_id, ac)
    ]
    if len(new) != len(c.conditions):
        _update_combatant(live, entity_id, conditions=new)
    if any(ac.condition == condition for ac in new):
        live.active_conditions.setdefault(entity_id, set()).add(condition)


def _drop_concentration(
    live: _LiveCombat, caster_id: str, *, reason: EffectExpiryReason = "concentration_drop"
) -> None:
    """Cascade a concentration drop: ``ConcentrationDropped`` + per-target
    ``EffectExpired(reason=...)`` + ``ConditionRemoved`` for every
    condition the dropped effect installed.

    ``reason`` distinguishes a broken concentration ("concentration_drop")
    from the spell's own maximum duration running out ("duration"); the
    ``ConcentrationDropped`` marker fires either way.

    Reads the persistent ``live.concentration_chain[caster_id]`` (the
    caster's owned-effects-by-name map) and
    ``live.conditions_by_effect[(target_id, effect_name)]`` (the
    persistent effect→condition bijection the orchestrator maintains in
    lieu of the transient ``ctx.parent_chain``). Clears both on
    completion + removes any matching ``repeat_save_on_turn_end`` specs
    so a paralyzed target whose source effect is gone stops rolling
    end-of-turn saves on the next turn.

    Idempotent against an empty chain — calling on a non-concentrating
    caster is a no-op.
    """
    entries = list(live.concentration_chain.get(caster_id) or ())
    if not entries:
        return
    for identity in entries:
        target_id, effect_id, origin = identity
        # ``ConcentrationDropped.effect_name`` carries the effect *id*
        # (``effect:<slug>``) — the single representation the rest of the
        # lifecycle uses: ``concentration_chain`` / ``conditions_by_effect`` key
        # on ``effect.id``. Resolving the human-readable ``ActiveEffect.name`` here only
        # when the effect was still in ``active_effects`` produced two divergent
        # representations from one emit site; the id is canonical. The display
        # name rides ``ConcentrationDropped.name``.
        effect = _known_effect(live, target_id, effect_id, origin)
        _emit(
            live,
            ConcentrationDropped(
                target_id=caster_id,
                effect_name=effect_id,
                name=effect.name if effect is not None else None,
                source=effect.source if effect is not None else None,
            ),
        )
        _emit_expiry(live, identity, reason)
        conditions = live.conditions_by_effect.pop(identity, [])
        for cond in conditions:
            # Cast back to the literal type expected by ConditionRemoved.
            _emit(
                live,
                ConditionRemoved(
                    target_id=target_id,
                    condition=cond,
                ),
            )
        # Drop any pending repeat-save spec keyed off this expired effect.
        live.repeat_save_on_turn_end.pop(identity, None)
    live.concentration_chain.pop(caster_id, None)
    live.concentration_rounds_remaining.pop(caster_id, None)
    live.lasting_areas = [
        area
        for area in live.lasting_areas
        if area.owner_id != caster_id or area.ground is None or area.turns_left is not None
    ]
    _update_combatant(live, caster_id, concentration_effect_id=None)


#: ``ActiveEffect.flags`` key of a grapple: its range in feet.
_GRAPPLE_RANGE_FLAG: Final = "grapple_range_ft"


def _held_by(live: _LiveCombat, grappler_id: str, source: str) -> set[str]:
    """Whom ``grappler_id`` holds with ``source`` (``_impose_grapple``)."""
    origin = f"grapple:{source}:{grappler_id}"
    return {
        c.entity_id
        for c in live.initiative
        if c.is_alive and any(e.origin == origin for e in live.active_effects.get(c.entity_id, []))
    }


def _impose_grapple(
    live: _LiveCombat,
    grappler_id: str,
    target: Combatant,
    *,
    source: str,
    statuses: Sequence[ConditionType],
    escape_dc: int,
    range_ft: int,
    spared_from: str | None = None,
) -> None:
    """Grapple ``target``: one effect owning every one of ``statuses`` (Grappled
    first, then what the hold also causes), so they end together
    (``_end_grapple``). ``source`` is the slug of what grapples
    (``unarmed-strike`` or a stat-block action). The escape DC is stored on the
    ``ActiveCondition``, so ``escape_grapple`` reads it instead of recomputing
    it; that store is written here, and the ``ConditionApplied`` fold in
    ``_emit`` then finds it done."""
    target_id = target.entity_id
    landing = [c for c in statuses if not is_condition_immune(target, c, imposed=statuses)]
    effect = ActiveEffect(
        id=f"effect:grapple:{live.round_number}:{grappler_id}:{target_id}",
        name="Grappled",
        origin=f"grapple:{source}:{grappler_id}",
        target_id=target_id,
        statuses=set(landing),
        flags={_GRAPPLE_RANGE_FLAG: range_ft, _SPARED_FROM_FLAG: spared_from},
    )
    live.active_effects.setdefault(target_id, []).append(effect)
    for condition in landing:
        _fold_condition_onto_combatant(
            live, target_id, condition, save_dc=escape_dc, source_effect_id=effect.id
        )
        _emit(live, ConditionApplied(target_id=target_id, condition=condition))


def _end_grapple(live: _LiveCombat, victim_id: str, effect_id: str | None) -> None:
    """End the grapple that ``effect_id`` keeps on ``victim_id``, with everything
    it caused. The effect goes BEFORE the ``ConditionRemoved``:
    ``_strip_condition_from_combatant`` keeps an entry whose effect is still
    there. A condition something else keeps on the victim is not reported as
    ended."""
    effects = live.active_effects.get(victim_id, [])
    ended = next((e for e in effects if e.id == effect_id), None)
    if ended is not None:
        live.active_effects[victim_id] = [e for e in effects if e is not ended]
    for condition in sorted(ended.statuses if ended is not None else {"grappled"}):
        _strip_condition_from_combatant(live, victim_id, condition)
        victim = _find_combatant(live, victim_id)
        if victim is not None and condition not in active_condition_names(victim.conditions):
            _emit(
                live,
                ConditionRemoved(target_id=victim_id, condition=cast(ConditionType, condition)),
            )


def _release_grapple_victims_of(live: _LiveCombat, grappler_id: str) -> None:
    """SRD 5.2 "Ending a Grapple" — "The condition also ends if the grappler
    has the Incapacitated condition." Called from
    ``_end_what_incapacitation_ends`` (beside the concentration drop) whenever
    ``grappler_id`` newly becomes Incapacitated, however the condition arrives,
    and when it dies or leaves: release every creature it has Grappled."""
    for victim in list(live.initiative):
        for effect in list(live.active_effects.get(victim.entity_id, [])):
            if (
                effect.origin.startswith("grapple:")
                and _origin_entity(effect.origin) == grappler_id
            ):
                _end_grapple(live, victim.entity_id, effect.id)
        if _condition_source_entity(live, victim, "grappled") == grappler_id:
            _end_grapple(live, victim.entity_id, None)


def _end_stretched_grapples(live: _LiveCombat, mover_id: str) -> None:
    """SRD 5.2 "Ending a Grapple": the condition ends "if the distance between
    the Grappled target and the grappler exceeds the grapple's range". Asked
    whenever ``mover_id``, either of the two, has moved."""
    for victim_id, effects in list(live.active_effects.items()):
        for effect in list(effects):
            range_ft = effect.flags.get(_GRAPPLE_RANGE_FLAG)
            grappler_id = _origin_entity(effect.origin)
            if range_ft is None or grappler_id is None or mover_id not in (victim_id, grappler_id):
                continue
            cells = live.actor_zone.get(grappler_id), live.actor_zone.get(victim_id)
            if cells[0] is None or cells[1] is None:
                continue
            if not live.topology.within_range(cells[0], cells[1], range_ft):
                _end_grapple(live, victim_id, effect.id)


def _end_webs_left(live: _LiveCombat, mover_id: str) -> None:
    """SRD 5.2 Web: "the Restrained condition while in the webs or until it breaks
    free". Asked whenever ``mover_id`` has moved, by a teleport or a push."""
    for effect in list(live.active_effects.get(mover_id, [])):
        owner = _origin_entity(effect.origin)
        webs = next(
            (a for a in live.lasting_areas if (a.owner_id, a.spell_id) == (owner, "web")), None
        )
        if (
            webs is None
            or "restrained" not in effect.statuses
            or effect.source is None
            or effect.source.id != "web"
            or live.actor_zone.get(mover_id) in _covered_cells(live, webs)
        ):
            continue
        identity = (mover_id, effect.id, effect.origin)
        for spec in live.repeat_save_on_turn_end.get(identity, []):
            _end_hold(live, identity, spec, reason="moved")


def _roll_save_d20(
    live: _LiveCombat,
    target: Combatant,
    ability: Ability,
    *,
    favor: tuple[AdvantageSource, ...] = (),
    favor_causes: tuple[str, ...] = (),
) -> tuple[D20Result, int] | None:
    """The roll and the total of a save that no activity forces, with all that counts on a
    save an activity does (``_save_entry``): conditions, spells, items, features and an Aura
    of Protection. ``None`` where a condition fails it without a die: SRD 5.2 Paralyzed and
    its like fail Strength and Dexterity saves."""
    entry = _save_entry(live, target)
    code = ability.upper()
    if code in entry.get("passive_save_auto_fail", []):
        return None
    favored = code in entry["passive_save_adv"]
    hindered = code in entry["passive_save_dis"]
    sources = AdvantageSources(
        advantage=(*(("condition:target",) if favored else ()), *favor),
        disadvantage=("condition:target",) if hindered else (),
        causes=(*entry.get("save_mode_causes", {}).get(code, ()), *favor_causes),
    )
    modifier = entry["saves"][ability] + d20_test_penalty(target.conditions)
    lucky = HALFLING_LUCK in _features_in_force(live, target)
    roll = roll_d20_test(live.rng, modifier, sources, lucky=lucky)
    dice = entry.get("passive_save_bonus")
    return roll, roll.total + (roll_expr(dice, live.rng) if dice else 0)


def _roll_plain_save(
    live: _LiveCombat,
    target: Combatant,
    ability: Ability,
    dc: int,
    *,
    favor: tuple[AdvantageSource, ...] = (),
    favor_causes: tuple[str, ...] = (),
    auto_fail_causes: Sequence[str] = (),
    source_entity_id: str,
    source_id: str | None,
    cause: SaveCause,
) -> SaveRolled:
    """One save outside an activity, rolled (``_roll_save_d20``) and reported.

    ``activities/save_primitive.roll_save`` never sees these saves, so an armed
    Legendary Resistance is used here: the ``SaveRolled`` carries what it makes
    of the roll, and ``LegendaryResistanceUsed`` follows it."""
    rolled = _roll_save_d20(live, target, ability, favor=favor, favor_causes=favor_causes)
    roll, total = rolled or (None, 0)
    succeeded = roll is not None and total >= dc
    lr_remaining = None if succeeded else _consume_armed_legendary_resistance(live, target)
    save = SaveRolled(
        target_id=target.entity_id,
        ability=ability,
        dc=dc,
        roll_total=total,
        succeeded=succeeded or lr_remaining is not None,
        advantage=roll.mode if roll else "normal",
        natural=roll.kept if roll else None,
        modifier=roll.modifier if roll else 0,
        sources=list(roll.sources) if roll else [],
        causes=list(roll.causes if roll else auto_fail_causes),
        dice=list(roll.dice) if roll else [],
        source_entity_id=source_entity_id,
        source_id=source_id,
        cause=cause,
    )
    _emit(live, save)
    if lr_remaining is not None:
        _emit_legendary_resistance_used(live, target.entity_id, lr_remaining)
    return save


_MONKS_FOCUS: Final = "monks-focus"
_ELDRITCH_MIND: Final = "eldritch-mind"
_RELENTLESS_ENDURANCE: Final = "relentless-endurance"
_RELENTLESS_RAGE: Final = "relentless-rage"
_RELENTLESS_HUNTER: Final = "relentless-hunter"
_HUNTERS_MARK: Final = "hunters-mark"


def _resolution_emitter(live: _LiveCombat, dealer: Combatant) -> Callable[[CombatEvent], None]:
    """The ``event_emitter`` of a resolution context whose actor (the
    context's ``caster``) is ``dealer``: every ``DamageApplied`` it emits is
    folded as dealt by that creature, so a death or knock-out it causes names
    the creature that resolved it (an opportunity attack's reactor, a
    legendary action's monster), not whoever's turn it is."""
    dealer_id = dealer.entity_id

    def emit(event: CombatEvent) -> None:
        # A dead creature regains nothing (``_emit_apply_healing``), so a
        # resolution reports no heal or Temporary Hit Points on one: a host
        # that folds the events would otherwise show the dead healed.
        if isinstance(event, HealingApplied | TempHpApplied) and event.target_id in live.dead_ids:
            return
        _emit(live, event, dealer_id=dealer_id)

    return emit


def _known_effect(
    live: _LiveCombat, target_id: str, effect_id: str, origin: str
) -> ActiveEffect | None:
    """The effect with this identity: the live one the ``EffectExpired`` fold
    pops, else the last one that ended or left with its creature
    (``_LiveCombat.ended_effects``), else ``None``."""
    return next(
        (
            eff
            for eff in live.active_effects.get(target_id, [])
            if eff.id == effect_id and eff.origin == origin
        ),
        live.ended_effects.get((target_id, effect_id, origin)),
    )


def _named_expiry(live: _LiveCombat, event: EffectExpired) -> EffectExpired:
    """``event`` with the ending effect's display name and source, unless it
    already carries a name or names an effect the engine never held."""
    if event.name is not None:
        return event
    effect = _known_effect(live, event.target_id, event.effect_id, event.origin)
    if effect is None:
        return event
    return event.model_copy(update={"name": effect.name, "source": effect.source})


def _named_refusal(live: _LiveCombat, event: CastFailed) -> CastFailed:
    """``event`` with the item or feature the submitted ``use_item`` or
    ``use_feature`` named, so no gate has to repeat it. An act nobody submitted
    (``action_slug``) is not that intent's."""
    intent = live.submitted_intent
    if intent is None or event.action_slug is not None:
        return event
    if intent.intent_type == "use_item":
        return event.model_copy(update={"item_id": intent.item_id})
    if intent.intent_type == "use_feature":
        return event.model_copy(update={"feature_id": intent.feature_id})
    return event


def _publish(live: _LiveCombat, event: CombatEvent) -> None:
    """Report ``event`` to the host, in order: the log, the queue, the
    listeners. The one place that does. What a creature's drop to 0 Hit Points
    causes inside a volley is held instead, and reported when the volley ends
    (``_simultaneous_volley``)."""
    if live.volley is not None and live.volley.dropping_id is not None:
        live.volley.held[live.volley.dropping_id].append(event)
        return
    live.event_log.append(event)
    live.event_queue.put_nowait(event)
    for listener in live.event_listeners:
        listener(event)


@contextmanager
def _simultaneous_volley(live: _LiveCombat, *, simultaneous: bool) -> Iterator[None]:
    """Resolve a volley that strikes at once; does nothing unless
    ``simultaneous`` (``_strikes_simultaneously``).

    Every dart's damage is reported first. What reaching 0 Hit Points caused
    (death, falling Unconscious, a knock-out, a summon leaving, and whatever
    those end) follows, one creature after the other in the order they were
    first hit, so no creature is reported hit after its death. Only the report
    waits: each dart is folded as it lands, so the draws, the concentration
    checks, the death save failures and who is alive are those of darts
    resolved one by one."""
    if not simultaneous:
        yield
        return
    volley = live.volley = _Volley()
    try:
        yield
    finally:
        live.volley = None
        for held in volley.held.values():
            for event in held:
                _publish(live, event)


@contextmanager
def _dropping_to_zero_hp(live: _LiveCombat, target_id: str) -> Iterator[None]:
    """The events published inside are caused by ``target_id`` reaching 0 Hit
    Points; a volley reports them after its last dart."""
    if live.volley is None:
        yield
        return
    live.volley.dropping_id = target_id
    try:
        yield
    finally:
        live.volley.dropping_id = None


def _emit(live: _LiveCombat, event: CombatEvent, *, dealer_id: str | None = None) -> None:
    """Append to the event log, update outcome-tracking running state, then enqueue.

    ``dealer_id`` is the creature that dealt a ``DamageApplied``: the actor
    of the resolution context that emitted it (``_resolution_emitter``).
    ``None`` for a ``DamageApplied`` emitted outside a resolution, which
    then credits no killer. Ignored for every other event.

    Per Agent 03 (outcome-population): the orchestrator is the single source
    of truth for end-state derivation. Per-effect handlers emit canonical
    ``CombatEvent`` instances; this listener folds them into running totals
    so ``end_combat`` can project a populated ``CombatOutcome`` without
    re-reading per-effect state.

    Side-effect: when a non-PC combatant's running HP drops to ≤0 from a
    ``DamageApplied`` (and we have not already recorded its death), the
    orchestrator synthesizes a ``Death(reason="damage")`` event. This mirrors
    legacy combat semantics — monsters die immediately at 0 HP (SRD §Damage
    at 0 Hit Points); only PCs route through death saves.

    An ``EffectExpired`` is named here, before anyone sees it
    (``_named_expiry``), so no path that ends an effect can leave it nameless.
    A ``CastFailed`` gets the refused item or feature the same way
    (``_named_refusal``).
    """
    if isinstance(event, Death) and _warded_from(live, event):
        return
    if isinstance(event, AttackRolled):
        _spend_attack_roll_marks(live, event)
    if isinstance(event, EffectExpired):
        event = _named_expiry(live, event)
    elif isinstance(event, CastFailed):
        event = _named_refusal(live, event)
    elif isinstance(event, HealingApplied):
        event = event.model_copy(update={"regained": _regained(live, event)})
    elif isinstance(event, DamageApplied):
        event = event.model_copy(
            update={
                "bloodied": _makes_bloodied(live, event),
                "is_overkill": event.is_overkill and not _is_kept_up(live, event),
            }
        )
    _publish(live, event)
    _show_who_acted(live, event, dealer_id)

    if isinstance(event, (AttackRolled, SaveRolled, ConcentrationCheck)):
        _end_what_the_roll_ends(live, event)
        return

    if isinstance(event, TurnStarted):
        _emit_apply_turn_started(live, event)
        return

    if isinstance(event, DamageApplied):
        _emit_apply_damage(live, event, dealer_id=dealer_id)
        return

    if isinstance(event, HealingApplied):
        _emit_apply_healing(live, event)
        return

    if isinstance(event, TempHpApplied):
        _emit_apply_temp_hp(live, event)
        return

    if isinstance(event, Stabilized):
        state = DeathSaveState()
        state.stabilize()
        _update_combatant(live, event.target_id, death_saves=state.to_dict())
        return

    if isinstance(event, ConditionApplied):
        # Both stores are written by the helper — see its docstring.
        _fold_condition_onto_combatant(live, event.target_id, event.condition)
        return

    if isinstance(event, ConditionRemoved):
        live.active_conditions.get(event.target_id, set()).discard(event.condition)
        _strip_condition_from_combatant(live, event.target_id, event.condition)
        _restore_withheld_movement(live, event.target_id)
        return

    if isinstance(event, (ActorMoved, CombatantMoved)):
        _end_stretched_grapples(live, event.actor_id)
        _end_webs_left(live, event.actor_id)
        _follow_areas(live, event)
        return

    if isinstance(event, CombatantJoined):
        _follow_areas(live)
        return

    if isinstance(event, EffectApplied):
        _emit_apply_effect_applied(live, event)
        _note_what_a_roll_ends(live, event.effect.target_id)
        return

    if isinstance(event, EffectExpired):
        _emit_apply_effect_expired(live, event)
        _note_what_a_roll_ends(live, event.target_id)
        _restore_withheld_movement(live, event.target_id)
        return

    if isinstance(event, Death):
        if event.target_id in live.dead_ids:
            return
        # A ``Death`` reaches this fold from a failed death save, rolled by the dying
        # creature on its own turn, which nobody dealt, and from a spell that kills at once.
        _record_death(live, event, killer_id=dealer_id)
        live.tracked_hp[event.target_id] = 0
        _update_combatant(live, event.target_id, hp_current=0)


def _warded_from(live: _LiveCombat, death: Death) -> bool:
    """Whether a Death Ward negates a death without damage, which uses the ward up. SRD 5.2:
    "that effect is instead negated against the target, and the spell ends."""
    ward = _death_ward_on(live, death.target_id) if death.reason == "instant_kill" else None
    if ward is not None:
        _expire_effect(live, ward, "expended")
    return ward is not None


def _show_who_acted(live: _LiveCombat, event: CombatEvent, dealer_id: str | None) -> None:
    """End the invisibility that lasts until its bearer acts
    (``activities.effects.hides_until_it_acts``)."""
    match event:
        case AttackRolled():
            creature_id: str | None = event.attacker_id
        case SpellCast():
            creature_id = event.actor_id
        case DamageApplied(amount=amount) if amount > 0:
            creature_id = dealer_id
        case _:
            return
    for effect in list(live.active_effects.get(creature_id or "", [])):
        if hides_until_it_acts(effect):
            identity = (effect.target_id, effect.id, effect.origin)
            spec = {"caster_id": _origin_entity(effect.origin), "spell_id": "invisibility"}
            _end_hold(live, identity, spec, reason="expended")


def _ends_with(event: AttackRolled | SaveRolled | ConcentrationCheck, effect: ActiveEffect) -> bool:
    """Whether ``effect`` was for the next roll of that kind alone, on or by its target."""
    if not isinstance(event, AttackRolled):
        return effect.id == STAGGERED
    others = effect.id == SUNDERED and _origin_entity(effect.origin) != event.attacker_id
    return others or opens_to_attack(effect)


def _note_what_a_roll_ends(live: _LiveCombat, target_id: str) -> None:
    """Copy onto the creature what it bears that helps the next attack roll against it:
    Guiding Bolt's effect, and Sundering Blow's."""
    target = _find_combatant(live, target_id)
    borne = live.active_effects.get(target_id, [])
    lit = any(map(opens_to_attack, borne))
    sundered_by = tuple(
        source
        for effect in borne
        if effect.id == SUNDERED and (source := _origin_entity(effect.origin)) is not None
    )
    if target is not None and (target.lit_by_guiding_bolt, target.sundered_by) != (
        lit,
        sundered_by,
    ):
        _update_combatant(live, target_id, lit_by_guiding_bolt=lit, sundered_by=sundered_by)


def _end_what_the_roll_ends(
    live: _LiveCombat, event: AttackRolled | SaveRolled | ConcentrationCheck
) -> None:
    """End what was for this one roll alone, and the duplicate that an attack hit."""
    for effect in list(live.active_effects.get(event.target_id, [])):
        if _ends_with(event, effect):
            _expire_effect(live, effect, "expended")
    if not isinstance(event, AttackRolled):
        return
    for effect in list(live.active_effects.get(event.attacker_id, [])):
        if spoils_next_attack(effect):
            _expire_effect(live, effect, "expended")
    if event.hit_duplicate:
        for duplicate in filter(is_duplicate, list(live.active_effects.get(event.target_id, []))):
            _expire_effect(live, duplicate, "expended")
            break


def _spend_attack_roll_marks(live: _LiveCombat, event: AttackRolled) -> None:
    """Drop what lasted only until this attack roll."""
    _update_combatant(live, event.attacker_id, steady_aim=False)
    _update_combatant(live, event.target_id, open_to_attack_by=None)


#: What ends for everybody when the next turn starts, whoever's turn it was.
_LASTS_THIS_TURN: Final[Mapping[str, Any]] = {
    "steady_aim": False,
    "speed_held": False,
    "frenzy_ready": False,
    "brutal_strike_used_this_turn": False,
    "strike_spent_this_turn": False,
    "stunning_strike_used_this_turn": False,
    "open_hand_on": None,
    "cast_leveled_spell_this_turn": False,
    "quickened_this_turn": False,
    "spent_slot_this_turn": False,
    # SRD 5.2 Sneak Attack and Savage Attacker: "Once per turn" — any creature's
    # turn, not only the attacker's own: an opportunity attack on another
    # creature's turn can use them again.
    "sneak_attack_spent_this_turn": False,
    "savage_attacker_spent_this_turn": False,
}


def _emit_apply_turn_started(live: _LiveCombat, event: TurnStarted) -> None:
    """Fold a ``TurnStarted`` into running state: set the current actor and
    refresh that actor's per-turn Action / Bonus Action / Reaction / movement
    budgets on the initiative slot."""
    live.current_actor_id = event.actor_id
    live.movement_withheld = 0
    live.movement_overrun = 0
    live.dashes_this_turn = 0
    live.fell_this_turn.clear()
    for area in live.lasting_areas:
        area.saved.clear()
    # What lasts "until the end of the current turn", whoever's it was; cleared
    # before the new actor's movement is read below.
    for idx, c in enumerate(live.initiative):
        lapsed = dict(_LASTS_THIS_TURN)
        if event.actor_id in (c.speed_halved_by, c.open_to_attack_by):
            lapsed |= {"speed_halved_by": None, "open_to_attack_by": None}
        live.initiative[idx] = c.model_copy(update=lapsed)
    # SRD §Action Economy — refresh the actor's per-turn budgets on the
    # start of their own turn. The reaction line ("You regain your
    # reaction at the start of your turn") and the Action/Bonus Action
    # budgets all reset here; consumption sites in submit_player_intent
    # (and, for reactions, future off-turn intent paths) are the only
    # writers that flip these False.
    actor = _find_combatant(live, event.actor_id)
    if actor is not None:
        speed = _effective_speed(actor, live)
        if speed == 0:
            # Nothing is spent yet: the whole Speed the creature has
            # without its conditions waits for the Speed 0 to end.
            live.movement_withheld = _effective_speed(
                actor.model_copy(update={"conditions": []}), live
            )
        _update_combatant(
            live,
            event.actor_id,
            action_available=True,
            bonus_action_available=True,
            reaction_available=True,
            # SRD §Movement — the budget refreshes to the actor's
            # EFFECTIVE Speed (Speed-0 conditions, Exhaustion) at the
            # start of their turn; this is the only reset.
            movement_remaining=speed,
            # SRD §Disengage — "for the rest of the turn"; this is
            # the start of a NEW turn, so the suppression lapses.
            disengaging_this_turn=False,
            # SRD §Extra Attack / §Two-Weapon Fighting — refresh the
            # per-Action attack budget and clear the TWF window at
            # the start of the actor's own turn.
            attacks_remaining=_attacks_per_action(live, actor),
            attack_action_engaged=False,
            light_weapon_swing_slug=None,
            offhand_attack_spent=False,
            # SRD §Actions in Combat — Dodge: "until the start of
            # your next turn". The reset here, at the dodger's OWN
            # turn start, is the exact SRD expiry point.
            dodging=False,
            reckless=False,
            # SRD 5.2 §Actions in Combat — Hide (F3): one attempt per
            # turn; the gate resets alongside Dodge at the actor's own
            # TurnStarted.
            hide_attempted_this_turn=False,
            # SRD 5.2 Loading — the one-fire-per-turn cap resets at
            # the actor's own TurnStarted, alongside the other
            # per-turn attack-economy fields.
            loading_weapon_fired_this_turn=False,
            # SRD 5.2 §Weapon Mastery — Cleave: "only once per turn";
            # the cap resets at the actor's own TurnStarted.
            cleave_spent_this_turn=False,
            # SRD 5.2 Flurry of Blows — strikes still owed lapse at
            # the actor's own turn start.
            flurry_strikes_remaining=0,
            # SRD 5.2 Action Surge — an unspent additional action and
            # the once-per-turn mark lapse at the actor's turn start.
            extra_actions_remaining=0,
            action_surge_used_this_turn=False,
        )
    # SRD 5.2 §Actions in Combat — Help: "This benefit expires at the start
    # of your next turn" — the HELPER's own next turn, not the helped-
    # against target's. Strip this actor's entity_id out of every grant
    # list (an unconsumed grant simply lapses); drop any list left empty so
    # ``help_grants`` never accumulates dead keys.
    for target_id in list(live.help_grants):
        helpers = [h for h in live.help_grants[target_id] if h != event.actor_id]
        if helpers:
            live.help_grants[target_id] = helpers
        else:
            del live.help_grants[target_id]
    # SRD 5.2 §Weapon Mastery — Sap: "before the start of your
    # next turn" — the SOURCE ATTACKER's own next turn, not the sapped
    # creature's. Clear every outstanding mark this actor sourced (an
    # unconsumed mark simply lapses), mirroring the Help sweep above.
    for sapped_id in [sid for sid, src in live.sap_marks.items() if src == event.actor_id]:
        del live.sap_marks[sapped_id]
    # SRD 5.2 §Weapon Mastery — Slow: "until the start of your
    # next turn" — again the SOURCE attacker's own next turn. Drop this
    # actor out of every slowed creature's source set; a creature whose set
    # empties is no longer slowed (its Speed projects normally from the
    # next read; an in-flight budget is never RAISED — only its own next
    # TurnStarted refreshes it).
    for slowed_id in list(live.slow_marks):
        sources = live.slow_marks[slowed_id]
        sources.discard(event.actor_id)
        if not sources:
            del live.slow_marks[slowed_id]


def _emit_apply_damage(
    live: _LiveCombat, event: DamageApplied, *, dealer_id: str | None = None
) -> None:
    """Fold a ``DamageApplied`` into running state: temp-HP absorption, HP
    tracking + initiative sync, ``last_damaged_by`` attribution, and, once the
    hit's last ``DamageApplied`` is in (``hit_continues``), what the whole hit
    causes: the concentration CON save cascade and the drop to 0 Hit Points. A
    death or knock-out this damage causes credits ``dealer_id`` (``_emit``)."""
    if live.volley is not None:
        live.volley.held.setdefault(event.target_id, [])
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None:
        return
    hit = live.open_hit or _OpenHit(hp_before=tracked)
    live.open_hit = hit if event.hit_continues else None
    # Temp HP absorbs first (SRD §Temporary Hit Points).
    temp = live.tracked_temp_hp.get(event.target_id, 0)
    remaining = event.amount
    if temp > 0:
        absorbed = min(temp, remaining)
        live.tracked_temp_hp[event.target_id] = temp - absorbed
        remaining -= absorbed
    # SRD 5.2 Polymorph ends the moment its Temporary Hit Points are gone; the
    # rest of this hit then lands on the creature's own Hit Points.
    _end_polymorph_on_depletion(live, event.target_id)
    new_hp = max(0, tracked - remaining)
    # C18 §Monster action economy — SRD 5.2 stat-block trait
    # "Undead Fortitude": "On a successful save, the [monster] drops to 1
    # Hit Point instead." ``activities/apply.py`` already rolled the save
    # and reported the FULL, unmodified ``event.amount`` (so the
    # narration keeps saying "took 12 damage"); THIS is the one place that
    # full amount would otherwise drop ``tracked_hp`` to ≤0 and (below)
    # synthesize a ``Death``. Popped at the end of every hit, whether or not it
    # changes the outcome, so a stale flag never leaks into a later one. A later
    # ray of one cast can carry it for a creature that an earlier one brought to
    # 0 (its snapshot is older): that one stays down.
    held_on = not event.hit_continues and live.undead_fortitude_holds.pop(event.target_id, False)
    if held_on and hit.hp_before > 0:
        new_hp = max(1, new_hp)
    warded = None
    if new_hp <= 0 < hit.hp_before and not (event.hit_continues or event.knock_out):
        warded = _death_ward_on(live, event.target_id)
        new_hp = 1 if warded else _holds_on(live, event.target_id, hit, remaining)
    # SRD 5.2 Knocking Out a Creature: "When you would reduce a creature to 0
    # Hit Points with a melee attack, you can instead reduce the creature to 1
    # Hit Point." Only a creature that has Hit Points to lose can be reduced
    # to 0, and a summon "disappears when it drops to 0 Hit Points" whatever
    # the attacker chose. ``activities/apply.py`` skips Undead Fortitude's
    # save on the same test (``ActivityResolutionContext.knock_out_exempt_ids``).
    if (
        event.knock_out
        and new_hp <= 0
        and tracked > 0
        and event.target_id not in live.dead_ids
        and event.target_id not in live.summons
    ):
        new_hp = 1
        hit.pulled = True
    if new_hp <= 0 < tracked:
        live.fell_this_turn.add(event.target_id)
    live.tracked_hp[event.target_id] = new_hp
    # Sync hp_current / temp_hp on the initiative slot so downstream
    # readers (monster gambit targeting, OA HP checks, hydration
    # passive projection) observe the post-damage state instead of the
    # opening snapshot. Combined into the same model_copy as the
    # ``last_damaged_by`` update below.
    new_temp_hp = live.tracked_temp_hp.get(event.target_id, 0)
    update_payload: dict[str, Any] = {
        "hp_current": new_hp,
        "temp_hp": new_temp_hp,
    }
    # SRD 5.2 Hellish Rebuke — "The creature that damaged you": the dealer,
    # the same creature a kill or knock-out by this damage credits, so an
    # opportunity attack's reactor counts though it is not the current actor.
    # Self-damage is excluded so Hellish Rebuke's validation can't ping-pong.
    if dealer_id and dealer_id != event.target_id:
        update_payload["last_damaged_by"] = dealer_id
    _update_combatant(live, event.target_id, **update_payload)
    hit.damage += event.amount
    hit.damage_after_temp += remaining
    if event.hit_continues:
        return
    if warded is not None:
        _expire_effect(live, warded, "expended")
    if hit.damage > 0:
        for effect in list(live.active_effects.get(event.target_id, [])):
            if effect.flags.get(_ENDS_ON_DAMAGE_FLAG):
                _expire_effect(live, effect, "damage")
        _answer_damage(live, event.target_id, dealer_id)
    # "The creature then has the Unconscious condition": a creature immune to
    # it is left at 1 Hit Point and is not knocked out (SRD 5.2 Immunity: "it
    # doesn't affect you in any way").
    target_now = _find_combatant(live, event.target_id) if hit.pulled else None
    knocked_out = target_now is not None and not is_condition_immune(target_now, "unconscious")
    # SRD §Concentration on Damage — *"You must make a Constitution
    # saving throw … DC = 10 or half the damage taken, whichever is
    # higher. On a failed save, the spell ends."* One save for the hit, on all
    # its damage; damage an immunity reduced to 0 was not taken. If the damaged
    # combatant is concentrating on an effect (tracked in
    # ``concentration_chain``), roll the CON save and cascade on
    # failure.
    # Capped at 30 — SRD 5.2 "up to a maximum DC of 30" (2024-specific; the 2014
    # formula has no cap).
    # Done BEFORE death synthesis so a dropped-conc + slain caster
    # still surface the cascade before the Death event.
    caster_chain = live.concentration_chain.get(event.target_id)
    concentrator = _find_combatant(live, event.target_id) if caster_chain else None
    if concentrator is not None and hit.damage > 0 and not _hunts_relentlessly(live, concentrator):
        dc = min(30, max(10, hit.damage // 2))
        # SRD 5.2 Eldritch Mind: "Advantage on Constitution saving throws that you make
        # to maintain Concentration".
        keen = _ELDRITCH_MIND in _features_in_force(live, concentrator)
        rolled = _roll_save_d20(live, concentrator, "con", favor=("trait",) if keen else ())
        assert rolled is not None  # no condition fails a Constitution save
        roll, roll_total = rolled
        succeeded = roll_total >= dc
        # C18 §Monster action economy — Legendary Resistance: the
        # concentration check bypasses ``activities/save_primitive.roll_save``
        # (it rolls its own d20 above), so the conversion is decided before
        # its ``ConcentrationCheck`` carries ``succeeded`` and
        # ``LegendaryResistanceUsed`` is emitted after it — via the same
        # shared helpers the repeat save uses.
        lr_remaining = (
            _consume_armed_legendary_resistance(live, concentrator) if not succeeded else None
        )
        if lr_remaining is not None:
            succeeded = True
        _emit(
            live,
            ConcentrationCheck(
                target_id=event.target_id,
                dc=dc,
                roll_total=roll_total,
                succeeded=succeeded,
                advantage=roll.mode,
                natural=roll.kept,
                modifier=roll.modifier,
                sources=list(roll.sources),
                dice=list(roll.dice),
            ),
        )
        if lr_remaining is not None:
            _emit_legendary_resistance_used(live, event.target_id, lr_remaining)
        if not succeeded:
            _drop_concentration(live, event.target_id)
    with _dropping_to_zero_hp(live, event.target_id):
        if knocked_out:
            _knock_out(live, event.target_id, attacker_id=dealer_id)
        elif new_hp <= 0 and event.target_id not in live.dead_ids:
            _end_knock_out(live, event.target_id)
            if event.target_id in live.summons:
                # SRD 5.2 Summon Dragon: "The creature disappears when it drops to
                # 0 Hit Points" — no death, death save or XP. Its caster keeps
                # concentrating (the SRD is silent; a host can drop it).
                _leave_roster(live, event.target_id, "zero_hp")
            elif _falls_unconscious(live, event.target_id, hit, dealer_id):
                _apply_zero_hp_to_character(
                    live,
                    event,
                    hp_before=hit.hp_before,
                    damage_after_temp=hit.damage_after_temp,
                    dealer_id=dealer_id,
                )
            else:
                # SRD 5.2 "Monster Death" — a monster dies the instant it drops to
                # 0 HP. Recursion guard: _emit re-enters here for the Death, but
                # ``_record_death`` ignores a creature already dead, and Death's
                # only running-state effect is to record the death.
                death_event = Death(target_id=event.target_id, reason="damage")
                _record_death(live, death_event, killer_id=dealer_id)
                _publish(live, death_event)


def _hunts_relentlessly(live: _LiveCombat, concentrator: Combatant) -> bool:
    """SRD 5.2 Relentless Hunter: "Taking damage can't break your Concentration on
    Hunter's Mark"."""
    return _RELENTLESS_HUNTER in _features_in_force(live, concentrator) and bool(
        _marked_by(live, concentrator.entity_id, _HUNTERS_MARK)
    )


def _is_kept_up(live: _LiveCombat, event: DamageApplied) -> bool:
    """Whether Death Ward or Relentless Endurance keeps this hit from bringing its target to 0
    Hit Points."""
    hit = live.open_hit
    before = live.tracked_hp.get(event.target_id, 0) if hit is None else hit.hp_before
    if before <= 0 or event.knock_out:
        return False
    target = _find_combatant(live, event.target_id)
    return _death_ward_on(live, event.target_id) is not None or (
        target is not None
        and _has_left(live, target, _RELENTLESS_ENDURANCE)
        and event.amount - before < _hp_max_for(live, event.target_id)
    )


def _has_left(live: _LiveCombat, creature: Combatant, feature_id: str) -> bool:
    return feature_id in _features_in_force(live, creature) and bool(
        _feature_uses_left(live, creature, feature_id)
    )


def _holds_on(live: _LiveCombat, target_id: str, hit: _OpenHit, remaining: int) -> int:
    """The Hit Points a creature has after a hit that leaves it none, once its own features
    had their say. SRD 5.2 Relentless Rage: "If you drop to 0 Hit Points while your Rage is
    active and don't die outright, you can make a DC 10 Constitution saving throw. If you
    succeed, your Hit Points instead change to a number equal to twice your Barbarian level.
    Each time you use this feature after the first, the DC increases by 5." Relentless
    Endurance drops its bearer "to 1 Hit Point instead". Nobody would rather fall, so both are
    used as they can be, first the one that comes back with a Short Rest."""
    target = _find_combatant(live, target_id)
    over = hit.damage_after_temp + remaining - hit.hp_before
    if target is None or over >= _hp_max_for(live, target_id):
        return 0
    if _has_left(live, target, _RELENTLESS_RAGE) and _rage_effect(live, target_id):
        dc = 10 + 5 * _feature_use_spent(live, target_id, _RELENTLESS_RAGE)
        _increment_feature_use(live, target_id, _RELENTLESS_RAGE)
        rolled = _roll_save_d20(live, target, "con")
        assert rolled is not None  # no condition fails a Constitution save
        roll, total = rolled
        _publish(
            live,
            SaveRolled(
                target_id=target_id,
                ability="con",
                dc=dc,
                roll_total=total,
                succeeded=total >= dc,
                advantage=roll.mode,
                natural=roll.kept,
                modifier=roll.modifier,
                sources=list(roll.sources),
                causes=list(roll.causes),
                dice=list(roll.dice),
                source_entity_id=target_id,
                source_id=_RELENTLESS_RAGE,
                cause="trait",
            ),
        )
        if total >= dc:
            hp = 2 * _class_levels(target).get("barbarian", 0)
            _publish(live, HeldOn(target_id=target_id, feature_id=_RELENTLESS_RAGE, hp=hp))
            return hp
    if _has_left(live, target, _RELENTLESS_ENDURANCE):
        _increment_feature_use(live, target_id, _RELENTLESS_ENDURANCE)
        _publish(live, HeldOn(target_id=target_id, feature_id=_RELENTLESS_ENDURANCE, hp=1))
        return 1
    return 0


def _death_ward_on(live: _LiveCombat, target_id: str) -> ActiveEffect | None:
    """SRD 5.2 Death Ward: "The first time the target would drop to 0 Hit Points before
    the spell ends, the target instead drops to 1 Hit Point, and the spell ends." The
    dataset has the effect with nothing behind it, so its spell names it here."""
    return next(
        (
            effect
            for effect in live.active_effects.get(target_id, [])
            if effect.source is not None and effect.source.id == "death-ward"
        ),
        None,
    )


def _falls_unconscious(
    live: _LiveCombat, target_id: str, hit: _OpenHit, dealer_id: str | None
) -> bool:
    """Whether the hit that leaves ``target_id`` at 0 Hit Points is a matter of death
    saves, and no death at once."""
    target = _find_combatant(live, target_id)
    if target is None or not _makes_death_saves(target):
        return False
    return hit.damage_after_temp <= 0 or not _slain_by_a_character(live, target, dealer_id)


def _knock_out(live: _LiveCombat, target_id: str, *, attacker_id: str | None) -> None:
    """SRD 5.2 Knocking Out a Creature: "The creature then has the Unconscious
    condition." The pulled blow already left it at 1 Hit Point. ``KnockedOut``
    names ``attacker_id``, the creature that dealt the blow, then Unconscious applies every
    rule of the condition at once (Incapacitated, Prone, Speed 0, Advantage
    against it, the auto-crit within 5 feet). No ``Unconscious`` marker and no
    death saves: the creature is not dying. A creature knocked out again moves
    to the end of the knock-out order with its new attacker."""
    _end_knock_out(live, target_id)
    live.knocked_out_ids.add(target_id)
    live.knock_outs.append(
        KnockOutRecord(
            target_id=target_id,
            target_kind=_target_kind_for(live, target_id),
            attacker_id=attacker_id,
        )
    )
    _emit(live, KnockedOut(target_id=target_id, attacker_id=attacker_id))
    target = _find_combatant(live, target_id)
    if target is None:
        return
    if "unconscious" not in active_condition_names(target.conditions):
        _emit(live, ConditionApplied(target_id=target_id, condition="unconscious"))
        return
    _hold_own_unconscious(live, target_id)


def _hold_own_unconscious(live: _LiveCombat, entity_id: str) -> None:
    """Give ``entity_id`` an Unconscious entry no effect owns, when an effect
    already holds it Unconscious: a knock-out or a drop to 0 Hit Points keeps
    the creature Unconscious after that effect ends
    (``_is_own_unconscious_entry``). No event: the creature already has the
    condition."""
    c = _find_combatant(live, entity_id)
    if c is None or any(_is_own_unconscious_entry(live, entity_id, ac) for ac in c.conditions):
        return
    entry = ActiveCondition(
        condition="unconscious",
        source_entity_id="implied:event",
        scope="combat",
        applied_round=live.round_number,
    )
    _update_combatant(live, entity_id, conditions=[*c.conditions, entry])
    live.active_conditions.setdefault(entity_id, set()).add("unconscious")


def _is_own_unconscious_entry(live: _LiveCombat, entity_id: str, ac: ActiveCondition) -> bool:
    """Whether ``ac`` is the Unconscious entry no effect owns, held while the
    creature is knocked out or dying (alive at 0 Hit Points). SRD 5.2
    Knocking Out a Creature: "The creature remains Unconscious until it
    regains any Hit Points or until someone uses an action to administer
    first aid to it"; Dropping to 0 Hit Points: "you have the Unconscious
    condition until you regain any Hit Points". Only regaining Hit Points
    (``_emit_apply_healing``, a natural 20 on a death save, both of which
    raise Hit Points above 0 first) or death ends it, never another source's
    removal."""
    return (
        ac.condition == "unconscious"
        and ac.source_effect_id is None
        and (
            entity_id in live.knocked_out_ids
            or (live.tracked_hp.get(entity_id) == 0 and entity_id not in live.dead_ids)
        )
    )


def _end_knock_out(live: _LiveCombat, target_id: str) -> bool:
    """Drop ``target_id`` from the knocked-out creatures (it woke or dropped
    to 0 Hit Points); ``True`` when it was one."""
    if target_id not in live.knocked_out_ids:
        return False
    live.knocked_out_ids.discard(target_id)
    live.knock_outs = [r for r in live.knock_outs if r.target_id != target_id]
    return True


def _apply_zero_hp_to_character(
    live: _LiveCombat,
    event: DamageApplied,
    *,
    hp_before: int,
    damage_after_temp: int,
    dealer_id: str | None = None,
) -> None:
    """SRD 5.2 "Dropping to 0 Hit Points" for a Character, once per hit.

    * Massive Damage: "When damage reduces a character to 0 Hit Points and
      damage remains, the character dies if the remainder equals or exceeds
      their Hit Point maximum." -> ``Death(reason="instant_kill")``. Of characters
      only: a host that spares a commoner of 4 Hit Points means the first blow.
    * Falling Unconscious: otherwise the character gains the Unconscious
      condition (``ConditionApplied``; the legacy ``Unconscious`` marker is
      emitted first for hosts that narrate it) and death saves begin on their
      next turn (``_maybe_roll_death_save``).
    * Damage at 0 Hit Points: "If you take any damage while you have 0 Hit
      Points, you suffer a Death Saving Throw failure. ... If the damage
      equals or exceeds your Hit Point maximum, you die." A Critical Hit
      counts as TWO failures instead of one (C15 — ``DamageApplied.is_crit``
      threaded into ``DeathSaveState.apply_damage_while_unconscious``).

    A character already Unconscious (knocked out, or held by an effect such
    as a sleep) keeps that condition and now starts dying: the
    ``Unconscious`` marker is emitted alone, and it holds an Unconscious entry
    of its own so the effect ending does not wake it. A death here credits
    ``dealer_id``, the creature that dealt the damage.
    """
    target = _find_combatant(live, event.target_id)
    if target is None:
        return
    hp_max = _hp_max_for(live, event.target_id)
    remainder = damage_after_temp - hp_before if hp_before > 0 else damage_after_temp
    if remainder >= hp_max and target.entity_type == "Character":
        death_event = Death(target_id=event.target_id, reason="instant_kill")
        _record_death(live, death_event, killer_id=dealer_id)
        _publish(live, death_event)
        return
    if hp_before > 0:
        if "unconscious" not in active_condition_names(target.conditions):
            _emit(live, Unconscious(target_id=event.target_id))
            _emit(live, ConditionApplied(target_id=event.target_id, condition="unconscious"))
        else:
            _emit(live, Unconscious(target_id=event.target_id))
            _hold_own_unconscious(live, event.target_id)
        return
    # SRD 5.2 charges a failure for damage TAKEN: an immune damage type (or a
    # hit fully absorbed by temp HP) reaches this fold with nothing left, and
    # ``activities/apply.py`` emits ``DamageApplied`` unconditionally.
    if damage_after_temp <= 0:
        return
    state = DeathSaveState.from_dict(target.death_saves) if target.death_saves else DeathSaveState()
    # SRD 5.2 "Damage at 0 Hit Points" — the Critical-Hit two-failure clause:
    # a Critical Hit against a creature already at 0 HP counts
    # as TWO death-save failures instead of one. ``DamageApplied.is_crit``
    # (this event) now carries that flag straight from the attack resolver.
    outcome = state.apply_damage_while_unconscious(event.is_crit)
    _update_combatant(live, event.target_id, death_saves=state.to_dict())
    if outcome == "dead":
        death_event = Death(target_id=event.target_id, reason="death_saves")
        _record_death(live, death_event, killer_id=dealer_id)
        _publish(live, death_event)


def _makes_bloodied(live: _LiveCombat, event: DamageApplied) -> bool:
    """Whether ``event`` takes a creature to half its Hit Points or fewer, and not to 0."""
    before, half = live.tracked_hp.get(event.target_id, 0), _hp_max_for(live, event.target_id) / 2
    left = before - max(0, event.amount - live.tracked_temp_hp.get(event.target_id, 0))
    left = max(1, left) if _is_kept_up(live, event) else left
    return before > half >= left > 0


def _regained(live: _LiveCombat, event: HealingApplied) -> int:
    """How many Hit Points ``event`` gives back: up to the maximum, and none to a
    dead creature."""
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None or event.target_id in live.dead_ids:
        return 0
    return min(event.amount, _hp_max_for(live, event.target_id) - tracked)


def _emit_apply_healing(live: _LiveCombat, event: HealingApplied) -> None:
    """Fold a ``HealingApplied`` into running state: HP tracking (capped at
    max), initiative sync, and the 0→positive revive (clear death saves +
    unconscious condition), which also wakes a knocked-out creature.

    A dead creature (``live.dead_ids``) regains nothing: SRD 5.2 Death Saving
    Throws revives only "a creature with 0 Hit Points" that is dying, and no
    activity the engine resolves returns the dead to life."""
    tracked = live.tracked_hp.get(event.target_id)
    if tracked is None or event.target_id in live.dead_ids:
        return
    new_hp = tracked + _regained(live, event)
    live.tracked_hp[event.target_id] = new_hp
    # SRD §Death Saves — "If a creature with 0 hit points regains any
    # hit points, it becomes conscious again." When tracked HP
    # transitions 0 → positive, clear the death-save counters and drop the
    # ``unconscious`` ActiveCondition bridged by the dying state (a dying
    # creature was never dead, so ``is_alive`` is already True). HP sync runs
    # unconditionally so downstream readers (monster gambit targeting,
    # hydration) observe the post-heal state even when the heal didn't cross
    # the 0->1 revive boundary.
    # SRD 5.2 Knocking Out a Creature: "The creature remains Unconscious until
    # it regains any Hit Points" — any heal wakes it as a revive does.
    woken = event.amount > 0 and _end_knock_out(live, event.target_id)
    revived = (tracked == 0 and new_hp > 0) or woken
    target = _find_combatant(live, event.target_id)
    update: dict[str, Any] = {"hp_current": new_hp}
    wakes = False
    if revived and target is not None:
        # Regaining Hit Points ends the dying or knocked-out Unconscious, not
        # one a still-running effect imposes.
        live_effect_ids = {eff.id for eff in live.active_effects.get(event.target_id, [])}
        kept = [
            cond
            for cond in target.conditions
            if cond.condition != "unconscious" or cond.source_effect_id in live_effect_ids
        ]
        wakes = not any(cond.condition == "unconscious" for cond in kept)
        # SRD 5.2 Unconscious: "When this condition ends, you remain Prone."
        if wakes and not any(cond.condition == "prone" for cond in kept):
            kept.append(
                ActiveCondition(
                    condition="prone",
                    source_entity_id="implied:revive",
                    scope="combat",
                    applied_round=live.round_number,
                )
            )
        update |= {"death_saves": {}, "conditions": kept}
    _update_combatant(live, event.target_id, **update)
    if wakes:
        _emit(live, ConditionRemoved(target_id=event.target_id, condition="unconscious"))
        _emit(live, ConditionApplied(target_id=event.target_id, condition="prone"))


def _emit_apply_temp_hp(live: _LiveCombat, event: TempHpApplied) -> None:
    """Fold a ``TempHpApplied`` into running state: max-not-additive temp-HP
    tracking + initiative slot sync."""
    # SRD §Temporary Hit Points — new amount replaces existing if higher,
    # not additive.
    current = live.tracked_temp_hp.get(event.target_id, 0)
    new_temp = max(current, event.amount)
    live.tracked_temp_hp[event.target_id] = new_temp
    # Sync the initiative slot's temp_hp so downstream readers
    # (hydration, passive projection) observe the post-grant state.
    _update_combatant(live, event.target_id, temp_hp=new_temp)


@contextmanager
def _following_hp_max(live: _LiveCombat, target_id: str) -> Iterator[None]:
    """Bring the target's Hit Point maximum in line with a change to its effects made
    within. Its Hit Points never stay above the maximum, and what raises them is healing."""
    before = _hp_max_raise(live.active_effects.get(target_id, ()))
    yield
    change = _hp_max_raise(live.active_effects.get(target_id, ())) - before
    if not change or target_id not in live.tracked_hp:
        return
    top = _hp_max_for(live, target_id) + change
    live.tracked_hp[target_id] = min(live.tracked_hp[target_id], top)
    _update_combatant(live, target_id, hp_max=top, hp_current=live.tracked_hp[target_id])


def _other_effects(live: _LiveCombat, effect: ActiveEffect) -> list[ActiveEffect]:
    """What lies on the target of ``effect`` but for the same effect from the same creature."""
    return [
        other
        for other in live.active_effects.get(effect.target_id, [])
        if (other.id, other.origin) != (effect.id, effect.origin)
    ]


def _emit_apply_effect_applied(live: _LiveCombat, event: EffectApplied) -> None:
    """Fold an ``EffectApplied`` into running state: track the active effect,
    stamp one ``ActiveCondition`` entry per (status, effect) — the same key
    the ``start_combat`` seed stamps (``_seed_active_effects``) — onto the
    target's conditions, and record concentration spell-slot expenditure
    for PCs."""
    applied = event.effect
    # One Concentration holds one such effect, and Mirror Image has three duplicates, however
    # often they are cast.
    starts_over = bool(applied.flags.get("concentration")) or is_duplicate(applied)
    with _following_hp_max(live, applied.target_id):
        if starts_over:
            live.active_effects[applied.target_id] = _other_effects(live, applied)
        live.active_effects.setdefault(applied.target_id, []).append(applied)
    # One entry per (status, effect), the seed's key: an effect that lands a
    # condition the target already holds from another effect gets its own
    # entry, so losing either effect later (``_emit_apply_effect_expired`` /
    # ``_strip_condition_from_combatant``, both keyed on ``source_effect_id``)
    # removes only its entry and the condition survives on the other's.
    # Passive projections (advantage/disadvantage on attack, save, etc.)
    # observe the new state immediately.
    target_combatant = _find_combatant(live, applied.target_id)
    added: list[str] = []
    if target_combatant is not None and applied.statuses:
        # Captured BEFORE any entry below is added: the first-landing hooks
        # near the end of this function fire once per condition NAME newly
        # held, not once per owning effect — a second effect landing a
        # condition the creature already has isn't a new incapacitation
        # (``_end_what_incapacitation_ends``'s own invariant: "runs once
        # however the condition arrives").
        already_named = {ac.condition for ac in target_combatant.conditions}
        existing_keys = {(ac.condition, ac.source_effect_id) for ac in target_combatant.conditions}
        new_conditions = list(target_combatant.conditions)
        dirty = False
        source = _find_combatant(live, _origin_entity(applied.origin) or "")
        warded = _is_warded(live, target_combatant, source)
        for status in sorted(applied.statuses):
            # SRD §Condition Immunity — an immune target never acquires the
            # condition. ``activities/effects.py::apply_activity_effects``
            # already SUPPRESSES the matching ``ConditionApplied``; without the
            # same gate here the status would still land on
            # ``Combatant.conditions`` and drive every C12 projection (the
            # Incapacitated action block, ``project_speed``, the STR/DEX save
            # auto-fail, the within-5-ft auto-crit) against a creature that
            # cannot have the condition — and would diverge from
            # ``live.active_conditions``, the store ``views.py`` shows the host.
            # The shared predicate, so a condition-granted immunity counts
            # too: Petrified — held, or arriving in this same effect — keeps
            # Poisoned off. Runs for every status regardless of whether the
            # NAME is already held — being already Paralyzed grants no
            # immunity to Paralyzed, so a second genuine source must still
            # clear this gate on its own.
            if is_condition_immune(
                target_combatant, status, imposed=applied.statuses, warded=warded
            ):
                _LOGGER.info(
                    "condition_immune_not_folded status=%s target_id=%s",
                    status,
                    applied.target_id,
                )
                continue
            # The seed's (status, effect id) key. Effect ids derive from the
            # effect's name, so one spell from two casters lands two effects
            # with one id: they share this entry, which the expiry and
            # ConditionRemoved folds keep while either effect lasts.
            if (status, applied.id) in existing_keys:
                continue
            # The implied-source marker: ``source_effect_id`` leads to the
            # effect, whose origin tag names its creator
            # (``_condition_source_entity``).
            source_entity_id = "implied:effect"
            new_conditions.append(
                ActiveCondition(
                    condition=status,
                    source_entity_id=source_entity_id,
                    scope="combat",
                    source_effect_id=applied.id,
                )
            )
            dirty = True
            if status not in already_named:
                added.append(status)
        if dirty:
            _update_combatant(live, applied.target_id, conditions=new_conditions)
        # C12 — a newly applied Speed-0 / Exhaustion condition immediately
        # caps whatever movement the target had left this turn.
        _clamp_movement_budget(live, applied.target_id)
    # SRD spell-slot consumption: spell effects with concentration imply
    # a slot was spent. The slot level is not on the event; we record under a
    # coarse "slots" label keyed by name.
    is_concentration = bool(applied.flags.get("concentration"))
    if is_concentration and applied.target_id in live.party_ids:
        bucket = live.expended_resources.setdefault(applied.target_id, {})
        bucket[applied.name] = bucket.get(applied.name, 0) + 1
    # This fold, not the ``ConditionApplied`` that follows, first writes an
    # effect's status onto the combatant, so this is where an Incapacitated
    # status ends concentration, grapples and Rage. The effect is fully folded
    # first.
    for status in added:
        _end_what_incapacitation_ends(live, applied.target_id, status)


def _emit_apply_effect_expired(live: _LiveCombat, event: EffectExpired) -> None:
    """Fold an ``EffectExpired`` into running state: pop the matching effect,
    then clear each status it imposed from both ``live.active_conditions`` and
    the target's conditions — unless that status's own ``ActiveCondition``
    entry is owned by a DIFFERENT effect still in ``live.active_effects``
    (``source_effect_id``: the same per-entry signal
    ``_strip_condition_from_combatant`` reads for ``ConditionRemoved``, so the
    two folds agree without a second bookkeeping structure). Merely listing
    the status in another effect's raw ``statuses`` does not count: SRD
    Immunity means a withheld status (Petrified's Poisoned, see
    ``is_condition_immune``) never gets an entry, so an effect that lists a
    status it never landed can't keep a different, now-expiring effect's
    status alive."""
    target_effects = live.active_effects.get(event.target_id, [])
    expired_effect: ActiveEffect | None = None
    for i, eff in enumerate(target_effects):
        if eff.id == event.effect_id and eff.origin == event.origin:
            with _following_hp_max(live, event.target_id):
                expired_effect = target_effects.pop(i)
            live.ended_effects[(event.target_id, eff.id, eff.origin)] = expired_effect
            live.repeat_save_on_turn_end.pop((event.target_id, eff.id, eff.origin), None)
            break
    if expired_effect is not None and expired_effect.statuses:
        combatant = _find_combatant(live, event.target_id)
        remaining_effect_ids = {eff.id for eff in live.active_effects.get(event.target_id, [])}
        surviving_statuses: set[str] = set()
        if combatant is not None:
            new_conditions = [
                ac
                for ac in combatant.conditions
                if ac.condition not in expired_effect.statuses
                or (ac.source_effect_id is not None and ac.source_effect_id in remaining_effect_ids)
                or _is_own_unconscious_entry(live, event.target_id, ac)
            ]
            if len(new_conditions) != len(combatant.conditions):
                _update_combatant(live, event.target_id, conditions=new_conditions)
            surviving_statuses = {ac.condition for ac in new_conditions}
        # Also clear the status from live.active_conditions — the coarse
        # per-entity name set a host mirrors into its own storage. Without
        # this, a host's mirror re-attaches the expired status to its own
        # state on the next sync. Derived from the same ``surviving_statuses``
        # the typed list above just computed, so the two stores cannot
        # disagree.
        active_cond_set = live.active_conditions.get(event.target_id)
        if active_cond_set is not None:
            for status in expired_effect.statuses:
                if status not in surviving_statuses:
                    active_cond_set.discard(status)
        # SRD 5.2 Unconscious: "When this condition ends, you remain Prone."
        if "unconscious" in expired_effect.statuses - surviving_statuses:
            target = _find_combatant(live, event.target_id)
            if target is not None and target.is_alive:
                _emit_condition_applied(live, target, "prone")
    _end_anchor_dependents(live, event)
    _revert_transform_on_expiry(live, event)


def _slain_by_a_character(live: _LiveCombat, target: Combatant, dealer_id: str | None) -> bool:
    """Whether a hostile treated like a character dies of this damage at once: it is a
    character's, or that of a character's summon, whose player could have spared it."""
    if target.entity_type == "Character" or target.entity_id not in live.encounter_ids:
        return False
    summon = live.summons.get(dealer_id or "")
    dealer = _find_combatant(live, summon.owner_id if summon is not None else dealer_id or "")
    return dealer is not None and dealer.entity_type == "Character"


def _record_death(live: _LiveCombat, event: Death, *, killer_id: str | None) -> None:
    """Mark the entity dead and append its DeathRecord. Every death passes
    here (damage to 0, massive damage, a third failed death save): it is the
    one place a live creature becomes dead, and ``Combatant.is_alive`` the one
    place that is stored (``_LiveCombat.dead_ids`` reads it). No path sets it
    back: nothing the engine resolves returns the dead to life.

    Killer attribution: ``killer_id`` is the creature that dealt the killing
    damage (the actor of the resolution that emitted it, ``_emit``), whoever's
    turn it is: an opportunity attack's reactor, a legendary action's monster,
    a commanded summon, the owner of a spell's construct. A death by death
    saves credits the creature whose damage at 0 Hit Points added the final
    failure (``_apply_zero_hp_to_character``), and ``None`` when the failing
    save was rolled on the dying creature's own turn (``_emit``'s ``Death``
    fold); ``None`` too for a creature that killed itself.
    Synthesized deaths from ``DamageApplied`` reuse this path.
    """
    if event.target_id in live.dead_ids:
        return
    if live.tracked_hp.get(event.target_id, 0) > 0:
        live.fell_this_turn.add(event.target_id)
    _update_combatant(live, event.target_id, is_alive=False)
    _end_knock_out(live, event.target_id)
    live.deaths_recorded.append(
        DeathRecord(
            target_id=event.target_id,
            target_kind=_target_kind_for(live, event.target_id),
            location_id=live.scene_location_id,
            reason=event.reason,
            killer_id=killer_id if killer_id != event.target_id else None,
        )
    )
    # SRD 5.2 §Concentration — "Your Concentration ends if ... you die."
    # Idempotent for non-concentrating dead (empty-chain no-op), and safe
    # inside the _emit fold: the cascade emits no DamageApplied/Death, so
    # it cannot recurse into death synthesis.
    _drop_concentration(live, event.target_id)
    _release_grapple_victims_of(live, event.target_id)
    # SRD 5.2 Wild Shape: "...or die"; shape-shifting: "You revert to your true
    # form if you die."
    _end_wild_shape(live, event.target_id, "source_dead")
    _end_turning_by(live, event.target_id, "source_dead")


# ── Persistent IEffect-graph lifecycle linkage ──────────────────────────────


def _begins_concentration(event: CombatEvent) -> bool:
    """Whether ``event`` applies an effect its caster now concentrates on. The anchor of
    a spell that goes on without a creature in it (``_end_hold``) begins nothing."""
    return (
        isinstance(event, EffectApplied)
        and bool(event.effect.flags.get("concentration"))
        and not event.effect.flags.get(_GOES_ON_FLAG)
    )


def _record_effect_lifecycle_links(
    live: _LiveCombat,
    caster: Combatant,
    pre_event_count: int,
    *,
    actx: ActivityResolutionContext | None = None,
    concentration_max_rounds: int | None = None,
    goes_on: bool = False,
) -> None:
    """Project this turn's effect-application events into persistent lifecycle state.

    The ieffect2 handler's ``ctx.parent_chain`` is per-evaluation; the
    cross-turn cascade walks (concentration drop → expire dependent
    effects → remove sourced conditions) need a persistent index. We
    walk the slice of ``live.event_log`` produced by this evaluator
    call and fold three pieces of structure into ``_LiveCombat``:

    * ``concentration_chain[caster_id][effect_name] = [target_ids]`` —
      every ``EffectApplied(is_concentration=True)`` emitted while
      ``caster`` was the active actor is owned by that caster. The
      damage-driven concentration save in ``_emit`` consults this map
      to decide whether to roll a save; ``_drop_concentration`` walks
      it to cascade EffectExpired across every target.

    * ``conditions_by_effect[(target_id, effect_name)] = [conditions]``
      — every ``ConditionApplied`` that lands on a target within the
      same evaluator call as an ``EffectApplied`` for that target is
      attributed to that effect. SRD §Hold Person installs the
      paralyzed condition as a structured passive on the ieffect2 node,
      so the canonical pairing in the event stream is *(EffectApplied,
      ConditionApplied)* on the same target inside the save's fail
      branch. The orchestrator does not need IR-level parent links to
      observe this — the emit order is the load-bearing signal.

    * ``repeat_save_on_turn_end[identity]`` — for an effect of a spell whose
      text gives a way out of it (``Spell.ending``), that way, with the DC of
      the save that let the effect in, else the caster's spell save DC out of
      ``actx``. Effects that end together share one spec.

    ``goes_on``: the events are of a spell cast before, which catches somebody more. What it
    held so far, and how long it lasts, stay as they are.

    Linkage scope: only events emitted by THIS evaluator call (the
    ``pre_event_count`` slice). Events from prior turns have already
    been folded in; re-walking them would double-count.
    """
    new_events = live.event_log[pre_event_count:]
    # SRD 5.2 §Concentration — "You lose Concentration on an effect the
    # moment you start casting a spell that requires Concentration."
    # (Foundry mixin.mjs:470-476 ends the oldest effect before beginning
    # the new one; attributes.concentration.limit is 1 for every SRD
    # creature.) When THIS resolution applied a new concentration effect
    # and the caster already had a chain from a PRIOR resolution, cascade
    # the old drop first. Identities applied within this same slice (one
    # multi-target cast) are never dropped against each other, and a
    # same-spell/same-target recast (identical identity tuple) is a
    # silent refresh rather than a drop-and-reapply.
    new_conc_identities = [
        (ev.effect.target_id, ev.effect.id, ev.effect.origin)
        for ev in new_events
        if isinstance(ev, EffectApplied) and _begins_concentration(ev) and not goes_on
    ]
    if new_conc_identities:
        prior = [
            entry
            for entry in live.concentration_chain.get(caster.entity_id, [])
            if entry not in new_conc_identities
        ]
        if prior:
            live.concentration_chain[caster.entity_id] = prior
            _drop_concentration(live, caster.entity_id)
        if concentration_max_rounds is not None:
            live.concentration_rounds_remaining[caster.entity_id] = concentration_max_rounds
        else:
            live.concentration_rounds_remaining.pop(caster.entity_id, None)
    # Per-target tracking within this slice.
    last_failed_save_by_target: dict[str, SaveRolled] = {}
    last_effect_by_target: dict[str, ActiveEffect] = {}
    for ev in new_events:
        if isinstance(ev, SaveRolled) and ev.cause == "activity" and not ev.succeeded:
            last_failed_save_by_target[ev.target_id] = ev
            continue
        if isinstance(ev, EffectApplied):
            applied = ev.effect
            _record_ending(
                live, caster, applied, last_failed_save_by_target.get(applied.target_id), actx
            )
            if _begins_concentration(ev):
                chain = live.concentration_chain.setdefault(caster.entity_id, [])
                identity = (applied.target_id, applied.id, applied.origin)
                if identity not in chain:
                    chain.append(identity)
            last_effect_by_target[applied.target_id] = applied
            continue
        if isinstance(ev, ConditionApplied):
            eff = last_effect_by_target.get(ev.target_id)
            if eff is None:
                continue
            key = (ev.target_id, eff.id, eff.origin)
            live.conditions_by_effect.setdefault(key, []).append(ev.condition)
            continue
    # After _drop_concentration, which clears it for the spell that made way.
    if new_conc_identities:
        _update_combatant(
            live, caster.entity_id, concentration_effect_id=new_conc_identities[-1][1]
        )


def _record_ending(
    live: _LiveCombat,
    caster: Combatant,
    applied: ActiveEffect,
    failed_save: SaveRolled | None,
    actx: ActivityResolutionContext | None,
) -> None:
    """Keep how ``applied``'s target gets free of it, if its spell's text says how. An
    effect whose conditions the target is immune to holds nobody."""
    ending = _spell_ending(applied)
    target = _find_combatant(live, applied.target_id)
    if actx is None or ending is None or target is None:
        return
    if applied.statuses and all(ac.source_effect_id != applied.id for ac in target.conditions):
        return
    assert applied.source is not None  # ``_spell_ending`` read it
    identity = (applied.target_id, applied.id, applied.origin)
    # Caught again by the same spell: one hold, and one save against it.
    live.active_effects[applied.target_id] = [*_other_effects(live, applied), applied]
    for (target_id, *_), specs in live.repeat_save_on_turn_end.items():
        for spec in specs:
            if (
                target_id == applied.target_id
                and spec.get("spell_id") == applied.source.id
                and spec["caster_id"] == caster.entity_id
                and identity not in spec["effects"]
            ):
                spec["effects"].append(identity)
                return
    live.repeat_save_on_turn_end[identity] = [
        {
            "ability": ending.save.ability if ending.save is not None else None,
            "dc": failed_save.dc if failed_save is not None else spell_save_dc(actx),
            "caster_id": caster.entity_id,
            "source_id": failed_save.source_id if failed_save is not None else applied.source.id,
            "spell_id": applied.source.id,
            "slot_level": actx.slot_level,
            "ending": ending,
            "effects": [identity],
            "successes": 0,
            "failures": 0,
        }
    ]


def _spell_ending(effect: ActiveEffect) -> SpellEnding | None:
    """``Spell.ending`` of the spell ``effect`` comes from, if that is about ``effect``."""
    if effect.source is None or effect.source.kind != "spell":
        return None
    spell = get_lib_loader().get_spell(effect.source.id)
    if spell is None or spell.ending is None:
        return None
    held = {
        effect_id_from_name(pe.name)
        for pe in spell.passive_effects
        if pe.id in spell.ending.effects
    }
    return spell.ending if effect.id in held else None


#: ``ActiveEffect.flags`` key marking a concentration anchor: the caster-side
#: effect a concentration spell holds when its resolution applied no
#: concentration effect of its own.
_ANCHOR_FLAG: Final = "concentration_anchor"

#: ``ActiveEffect.flags`` key of the anchor a running spell keeps its caster's
#: concentration on once its last creature is free of it.
_GOES_ON_FLAG: Final = "concentration_goes_on"


def _anchor_identity(spell_slug: str, caster_id: str) -> tuple[str, str, str]:
    """``caster_id``'s anchor for ``spell_slug`` as a ``concentration_chain``
    entry, ``(target_id, effect_id, origin)``: the caster holds it."""
    return (caster_id, f"effect:{spell_slug}", f"cast:{spell_slug}:{caster_id}")


def _emit_anchor(live: _LiveCombat, caster_id: str, spell: Spell, **flags: bool) -> None:
    target_id, effect_id, origin = _anchor_identity(spell.slug, caster_id)
    _emit(
        live,
        EffectApplied(
            effect=ActiveEffect(
                id=effect_id,
                name=spell.name,
                origin=origin,
                target_id=target_id,
                flags={"concentration": True, _ANCHOR_FLAG: True} | flags,
                source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
            )
        ),
    )


def _end_rage(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s Rage, if it has one."""
    rage = _rage_effect(live, entity_id)
    if rage is not None:
        _expire_effect(live, rage, reason)


def _end_rage_on_incapacitation(live: _LiveCombat, entity_id: str, condition: str) -> None:
    """SRD 5.2 Rage: "it ends early if you don Heavy armor or have the
    Incapacitated condition." ``condition`` is Incapacitated or implies it.
    Persistent Rage: "Your Rage ends early if you have the Unconscious
    condition (not just the Incapacitated condition)"."""
    if _rage_effect(live, entity_id) is None:
        return
    unconscious = is_condition_active(Condition.UNCONSCIOUS, [condition])
    if not unconscious and _has_persistent_rage(live, entity_id):
        return
    _end_rage(live, entity_id, "incapacitated")


def _answer_damage(live: _LiveCombat, entity_id: str, dealer_id: str | None) -> None:
    """What damage does to the spells that hold ``entity_id``. SRD 5.2 Hypnotic
    Pattern: "The spell ends for an affected creature if it takes any damage";
    Suggestion: "until you or your allies deal damage to the target"; Dominate
    Person: "Whenever the target takes damage, it repeats the save"."""
    target = _find_combatant(live, entity_id)
    if live.tracked_hp[entity_id] <= 0 and not (target and _makes_death_saves(target)):
        return
    for identity, spec in _endings_of(live, entity_id):
        ending: SpellEnding | None = spec.get("ending")
        if ending is None:
            continue
        by_casters_side = dealer_id in _allied_ids(live, spec["caster_id"])
        if ending.ends_on_damage == "any" or (
            ending.ends_on_damage == "casters_side" and by_casters_side
        ):
            _end_hold(live, identity, spec, reason="damage")
        elif ending.save is not None and "damage" in ending.save.when:
            _repeat_save(live, identity, spec, better=ending.save.advantage_on_damage)


def _repeat_save(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    better: bool = False,
) -> None:
    """One more save of ``identity``'s target against ``spec``, and what follows."""
    target = _find_combatant(live, identity[0])
    if target is None:  # pragma: no cover - whoever leaves takes its effects along
        return
    ending: SpellEnding | None = spec.get("ending")
    repeated = ending.save if ending is not None else None
    save = _roll_repeated_save(live, target, identity, spec, better=better)
    if save.succeeded:
        if repeated is None or not repeated.of_three or _third(spec, "successes"):
            _end_hold(live, identity, spec)
        return
    if "once" in spec:
        action, then = spec["once"]
        for effect in list(live.active_effects.get(target.entity_id, [])):
            if (effect.id, effect.origin) == identity[1:]:
                _expire_effect(live, effect, "duration")
        worse = _impose_action_condition(
            live, spec["caster_id"], target.entity_id, action, then, save=save
        )
        if worse and action.outcome is not None:
            _emit_outcome_text(
                live, spec["caster_id"], action, [target.entity_id], action.outcome.then_text
            )
        return
    if repeated is None or (repeated.of_three and not _third(spec, "failures")):
        return
    if repeated.failure_damage_activity is not None:
        _hurt_again(live, target, spec, repeated.failure_damage_activity)
    if repeated.failure_condition is not None:
        _worsen(live, identity, spec, cast(ConditionType, repeated.failure_condition))
    elif repeated.of_three:
        # SRD 5.2 Contagion: "If the target fails three of the saves, the spell
        # lasts for 7 days on it."
        live.repeat_save_on_turn_end.pop(identity, None)


def _third(spec: dict[str, Any], outcome: Literal["successes", "failures"]) -> bool:
    spec[outcome] += 1
    return bool(spec[outcome] >= 3)


def _roll_repeated_save(
    live: _LiveCombat,
    target: Combatant,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    better: bool,
) -> SaveRolled:
    """Advantage comes from a species trait (``_avoided_with_advantage``), or from
    the spell when damage asked for the save (``better``)."""
    conditions = live.conditions_by_effect.get(identity) or [spec.get("condition", "")]
    kept_from = [c for c in conditions if c in _avoided_with_advantage(live, target)]
    return _roll_plain_save(
        live,
        target,
        spec["ability"],
        int(spec["dc"]),
        favor=(*(("trait",) if kept_from else ()), *(("effect",) if better else ())),
        favor_causes=(
            *(f"to end {condition.title()}" for condition in kept_from),
            *(("damaged",) if better else ()),
        ),
        source_entity_id=spec["caster_id"],
        source_id=spec.get("source_id"),
        cause="repeat",
    )


def _hurt_again(
    live: _LiveCombat, target: Combatant, spec: dict[str, Any], activity_id: str
) -> None:
    """The damage a repeated save deals on a failure (SRD 5.2 Weird, Phantasmal Killer),
    as strong as the slot the spell was cast with."""
    caster = _find_combatant(live, spec["caster_id"])
    spell = get_lib_loader().get_spell(spec["spell_id"])
    if caster is None or spell is None:  # pragma: no cover - both held as the spell began
        return
    payload = _build_hydration_payload(live)
    ctx = build_activity_context(
        caster,
        [target],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, caster),
        slot_level=spec["slot_level"],
        base_spell_level=spell.level,
        spellcasting_ability=None,
        concentration=False,
        source_passive_effects=[],
        spell_book={},
        passive_damage_modifiers=payload["passive_damage_modifiers"],
        save_modifiers=payload["save_modifiers"],
        undead_fortitude_holds=live.undead_fortitude_holds,
        damage_reaction=_damage_reaction(live, caster),
    )
    [activity] = [a for a in spell.activities if a.id == activity_id]
    deal_failed_save_damage(cast(SaveActivity, activity), ctx)


def _worsen(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    condition: ConditionType,
) -> None:
    """A failure turns what the spell gave into ``condition``, for the rest of its
    duration: SRD 5.2 Sleep's Unconscious, Flesh to Stone's Petrified."""
    target = _find_combatant(live, identity[0])
    effect = _known_effect(live, *identity)
    if target is None or effect is None or is_condition_immune(target, condition):
        _end_hold(live, identity, spec)
        return
    _expire_identity(live, identity, "duration")
    worse = effect.model_copy(update={"statuses": {condition}, "changes": []})
    _emit(live, EffectApplied(effect=worse))
    _emit(live, ConditionApplied(target_id=target.entity_id, condition=condition))
    live.conditions_by_effect[identity] = [condition]
    ending: SpellEnding = spec["ending"]
    live.repeat_save_on_turn_end[identity] = [
        spec | {"ending": ending.model_copy(update={"save": None})}
    ]


def _end_hold(
    live: _LiveCombat,
    identity: tuple[str, str, str],
    spec: dict[str, Any],
    *,
    reason: EffectExpiryReason = "freed",
) -> None:
    """``identity``'s target is free of the spell or action of ``spec``: all of its
    effects end together. The caster's concentration ends with the last creature it
    held, unless the spell goes on without one (``SpellEnding.spell_goes_on``): then
    the caster concentrates on the spell itself, as after a cast that caught nobody."""
    ended = spec.get("effects", [identity])
    caster_id = spec["caster_id"]
    chain = live.concentration_chain.get(caster_id, [])
    left = [entry for entry in chain if entry not in ended]
    last = len(left) < len(chain) and not any(_still_holds(live, *entry) for entry in left)
    ending: SpellEnding | None = spec.get("ending")
    goes_on = ending is not None and ending.spell_goes_on
    if last and not goes_on:
        _drop_concentration(live, caster_id, reason=reason)
    elif len(left) < len(chain):
        live.concentration_chain[caster_id] = left
    for each in ended:
        _expire_identity(live, each, reason)
    spell = get_lib_loader().get_spell(spec["spell_id"]) if last and goes_on else None
    # Of a cast that caught nobody at first the caster holds the anchor already.
    if spell is not None and _anchor_identity(spell.slug, caster_id) not in left:
        _emit_anchor(live, caster_id, spell, **{_GOES_ON_FLAG: True})
        anchor = _anchor_identity(spell.slug, caster_id)
        live.concentration_chain[caster_id] = [anchor]
        _update_combatant(live, caster_id, concentration_effect_id=anchor[1])


def _still_holds(live: _LiveCombat, target_id: str, effect_id: str, origin: str) -> bool:
    return target_id not in live.dead_ids and any(
        (e.id, e.origin) == (effect_id, origin) for e in live.active_effects.get(target_id, [])
    )


def _expire_identity(
    live: _LiveCombat, identity: tuple[str, str, str], reason: EffectExpiryReason
) -> None:
    """End one effect, and report the end of each condition it gave."""
    for effect in list(live.active_effects.get(identity[0], [])):
        if (effect.id, effect.origin) == identity[1:]:
            _expire_effect(live, effect, reason)
    live.repeat_save_on_turn_end.pop(identity, None)
    for condition in dict.fromkeys(live.conditions_by_effect.pop(identity, [])):
        _emit(
            live,
            ConditionRemoved(target_id=identity[0], condition=cast(ConditionType, condition)),
        )


def _end_turning_by(
    live: _LiveCombat, cleric_id: str, reason: Literal["incapacitated", "source_dead"]
) -> None:
    """SRD 5.2 Turn Undead ends "if you have the Incapacitated condition, or if you
    die"."""
    for effect in [e for held in live.active_effects.values() for e in held]:
        if effect.id == _TURNED_EFFECT_ID and _origin_entity(effect.origin) == cleric_id:
            _expire_effect(live, effect, reason)


def _leave_roster(live: _LiveCombat, entity_id: str, reason: CombatantLeftReason) -> None:
    """A creature disappears from the combat (C21). SRD 5.2 Summon Dragon:
    "The creature disappears when it drops to 0 Hit Points or when the spell
    ends."

    Ends whatever it concentrates on through the drop cascade (nothing it
    maintained outlives it) and lets go of whom it grapples, then splices it out and emits
    ``CombatantLeft``. When it was the current
    actor, the turn passes on — nobody skipped — once the resolution in
    progress completes (``_hand_off_departed_turn``), so the rest of that
    resolution never lands inside the next turn. While that hand-off is
    pending no turn is running, so a creature removed from the slot the
    pointer names never had a turn to end. A no-op for an id not in the
    roster, so two expiries in one cascade never remove it twice. Draws
    nothing.
    """
    if _find_combatant(live, entity_id) is None:
        return
    _drop_concentration(live, entity_id)
    _release_grapple_victims_of(live, entity_id)
    was_current = _remove_from_roster(live, entity_id)
    _emit(live, CombatantLeft(entity_id=entity_id, reason=reason))
    if was_current and live.departed_actor_id is None:
        live.departed_actor_id = entity_id


def _end_anchor_dependents(live: _LiveCombat, event: EffectExpired) -> None:
    """Remove every construct, Emanation and summon whose concentration anchor just
    expired: the force "lasts for the duration" of its concentration spell,
    and a summoned creature "disappears ... when the spell ends", so a broken
    or dropped concentration, the spell's end, its owner's death or
    Incapacitated condition, and a recast all end them here. A summon leaves
    with ``spell_ended`` at the spell's maximum duration and with
    ``concentration_drop`` on every other path."""
    identity = (event.target_id, event.effect_id, event.origin)
    for construct_id in [cid for cid, c in live.constructs.items() if c.anchor == identity]:
        del live.constructs[construct_id]
    for area in [area for area in live.lasting_areas if area.anchor == identity]:
        before = _current_movement_cap(live)
        live.lasting_areas.remove(area)
        _refit_movement(live, before)
    reason: CombatantLeftReason = (
        "spell_ended" if event.reason == "duration" else "concentration_drop"
    )
    for summon_id in [sid for sid, s in live.summons.items() if s.anchor == identity]:
        _leave_roster(live, summon_id, reason)


# ── Areas that last (SRD 5.2 Spirit Guardians, Web) ─────────────────────────


def _raise_emanation(
    live: _LiveCombat,
    caster: Combatant,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    spared_ids: Collection[str] | None,
) -> None:
    """Keep the Emanation a cast of ``spell`` surrounds its caster with. The save of
    those the cast was aimed at is made, and was theirs for this turn; whoever else stands
    there makes it now (a readied cast is aimed at its caster). ``spared_ids`` are the
    creatures it leaves alone, ``None`` for the caster's side; an Emanation's origin is
    never in it."""
    if spell is None or actx is None or (save := lasting_emanation(spell)) is None:
        return
    template = area_template(save)
    assert template is not None  # each of these spells has a radius
    spared = _allied_ids(live, caster.entity_id) if spared_ids is None else spared_ids
    emanation = _LastingArea(
        **_cast_as(caster, spell, actx),
        template=template,
        spared_ids=frozenset({*spared, caster.entity_id}),
        halves_speed=emanation_halves_speed(spell),
        anchor=_anchor_identity(spell.slug, caster.entity_id),
    )
    emanation.inside = _caught_in(live, emanation)
    emanation.saved = emanation.inside & {target.entity_id for target in actx.targets}
    before = _current_movement_cap(live)
    _put_area(live, emanation)
    _refit_movement(live, before)
    _force_area_save(live, emanation, _ruled_by(live, emanation, emanation.inside))


def _put_area(live: _LiveCombat, area: _LastingArea) -> None:
    """Add a new area. One that its caster concentrates on takes the place of the same
    spell's before; two that need no concentration lie there together (SRD 5.2 Grease)."""
    if area.turns_left is None:
        live.lasting_areas = [
            other
            for other in live.lasting_areas
            if (other.owner_id, other.spell_id) != (area.owner_id, area.spell_id)
        ]
    live.lasting_areas.append(area)


def _cast_as(caster: Combatant, spell: Spell, actx: ActivityResolutionContext) -> dict[str, Any]:
    """What the later saves against an area of ``spell`` need to know of its cast."""
    return {
        "owner_id": caster.entity_id,
        "spell_id": spell.slug,
        "slot_level": actx.slot_level or spell.level,
        "spellcasting_ability": actx.spellcasting_ability,
        "save_dc": actx.save_dc_override if actx.parent_chain else None,
        "damage_type_choices": dict(actx.damage_type_choices),
    }


def _lay_ground(
    live: _LiveCombat,
    caster: Combatant,
    spell: Spell | None,
    actx: ActivityResolutionContext | None,
    pre_event_count: int,
    placed_since: int | None,
) -> None:
    """Keep the area that a cast of ``spell`` put on the ground (``lasting_ground``), where its
    ``AreaTargeted`` says. A readied cast puts it nowhere. Who made the save of the cast has
    made this turn's, and whom Sculpt Spells left out of it succeeds on the later ones too."""
    ground = lasting_ground(spell) if spell is not None else None
    since = pre_event_count if placed_since is None else placed_since
    placed = next(
        (
            e
            for e in reversed(live.event_log[since:])
            if isinstance(e, AreaTargeted) and e.actor_id == caster.entity_id
        ),
        None,
    )
    if spell is None or ground is None or actx is None or placed is None:
        return
    if spell.concentration and caster.entity_id not in live.concentration_chain:
        return  # its own area broke it
    turns = ground.turns
    if turns is not None and live.current_actor_id == caster.entity_id:
        turns += 1  # the end of this turn counts one off
    area = _LastingArea(
        **_cast_as(caster, spell, actx),
        template=template_placed(placed.shape, placed.size_ft, at_a_point=placed.direction is None),
        ground=ground,
        origin=placed.origin,
        direction=placed.direction,
        spared_ids=frozenset(placed.excluded_ids),
        turns_left=turns,
    )
    area.inside = _caught_in(live, area)
    if ground.once_a_turn:
        area.saved = {target.entity_id for target in actx.targets}
    _put_area(live, area)
    _after_failed_saves(live, area, pre_event_count)


def _area_harm(area: _LastingArea) -> Activity:
    """The save, or the damage, of whoever ``area`` catches."""
    spell = get_lib_loader().get_spell(area.spell_id)
    assert spell is not None  # it was cast
    if area.ground is not None:
        return ground_harm(spell)
    save = lasting_emanation(spell)
    assert save is not None  # ``_raise_emanation`` read it
    return save


def _follow_areas(live: _LiveCombat, moved: ActorMoved | CombatantMoved | None = None) -> None:
    """After any creature has moved or arrived, or an area has: who stands in each area now,
    what movement that leaves the current actor, and the saves of whoever is newly in one.
    SRD 5.2: "whenever the Emanation enters a creature's space and whenever a creature
    enters the Emanation"."""
    if not live.lasting_areas:
        return
    before = _current_movement_cap(live)
    due: list[tuple[_LastingArea, set[str]]] = []
    for area in _strongest_first(live):
        now = _caught_in(live, area)
        caught = now - area.inside if area.ground is None or "enter" in area.ground.caught else ()
        area.inside = now
        if moved is not None and _walked_through(area, moved):
            caught = {moved.actor_id}
        due.append((area, _ruled_by(live, area, caught)))
    _refit_movement(live, before)
    for area, those in due:
        _force_area_save(live, area, those, entering=True)


def _hook_area_saves(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_end`` hook. SRD 5.2 Spirit Guardians: "or ends its turn there". Then what
    lasts for a number of its caster's turns is a turn nearer to its end."""
    if actor_id is None:
        return
    due = [
        area
        for area in _strongest_first(live)
        if (area.ground is None or "end" in area.ground.caught)
        and _ruled_by(live, area, {actor_id})
    ]
    for area in due:
        _force_area_save(live, area, {actor_id})
    for area in list(live.lasting_areas):
        if area.turns_left is not None and area.owner_id == actor_id:
            area.turns_left -= 1
            if area.turns_left <= 0:
                live.lasting_areas.remove(area)


def _hook_ground_at_turn_start(live: _LiveCombat, actor_id: str | None) -> None:
    """``turn_start`` hook. SRD 5.2 Cloudkill: "The Sphere moves 10 feet away from you at the
    start of each of your turns"; Web: "or starts its turn there"."""
    if actor_id is None:
        return
    for area in _strongest_first(live):
        here = live.actor_zone.get(area.owner_id)
        if area.ground is None or area.origin is None or here is None:
            continue
        if area.ground.drifts_ft and area.owner_id == actor_id:
            drift = live.topology.push_path(here, area.origin, area.ground.drifts_ft)
            if drift:
                area.origin = drift[-1]
                _follow_areas(live)
    due = [
        area
        for area in _strongest_first(live)
        if area.ground is not None
        and "start" in area.ground.caught
        and _ruled_by(live, area, {actor_id})
    ]
    for area in due:
        _force_area_save(live, area, {actor_id})


def _force_area_save(
    live: _LiveCombat, area: _LastingArea, caught: Collection[str], *, entering: bool = False
) -> None:
    """The save of those among ``caught`` that have not made it this turn, and its damage,
    rolled as at the cast: once for all of them, with the caster's own DC and the slot
    the spell was cast with."""
    ground = area.ground
    owner = _find_combatant(live, area.owner_id)
    spell = get_lib_loader().get_spell(area.spell_id)
    if area not in live.lasting_areas or owner is None or spell is None:
        return  # the saves of another one ended it
    limited = ground is None or ground.once_a_turn or (entering and ground.once_entering)
    targets = [
        c
        for c in live.initiative
        if c.entity_id in caught
        and c.is_alive
        and not (limited and _has_saved(live, area, c.entity_id))
    ]
    if limited:
        area.saved |= {c.entity_id for c in targets}
    harm = _area_harm(area)
    held = {c.entity_id for c in targets if _held_by_spell(live, c.entity_id, area)}
    if held and isinstance(harm, SaveActivity):
        # What holds a creature already can't hold it twice, and may still hurt it.
        again = harm.model_copy(update={"effects": []})
        hurt = [c for c in targets if c.entity_id in held] if harm.damage.parts else []
        _resolve_area_harm(live, owner, area, spell, again, hurt)
        targets = [c for c in targets if c.entity_id not in held]
    _resolve_area_harm(live, owner, area, spell, harm, targets)


def _has_saved(live: _LiveCombat, area: _LastingArea, entity_id: str) -> bool:
    """Whether the creature has made the save of ``area`` this turn, or that of another casting
    of its spell that lies where it stands. One that lies elsewhere is a spell of its own."""
    here = live.actor_zone.get(entity_id)
    return any(
        entity_id in other.saved
        and (
            other is area
            or (other.spell_id == area.spell_id and here in _covered_cells(live, other))
        )
        for other in live.lasting_areas
    )


def _held_by_spell(live: _LiveCombat, entity_id: str, area: _LastingArea) -> bool:
    """Whether an effect of the spell that made ``area``, by the same caster, is on this
    creature."""
    return area.ground is not None and any(
        effect.source is not None
        and effect.source.id == area.spell_id
        and _origin_entity(effect.origin) == area.owner_id
        and not effect.flags.get(_ANCHOR_FLAG)
        for effect in live.active_effects.get(entity_id, [])
    )


def _resolve_area_harm(
    live: _LiveCombat,
    owner: Combatant,
    area: _LastingArea,
    spell: Spell,
    harm: Activity,
    targets: list[Combatant],
) -> None:
    if not targets:
        return
    payload = _build_hydration_payload(live)
    pre_event_count = len(live.event_log)
    ctx = build_activity_context(
        owner,
        targets,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        slot_level=area.slot_level,
        base_spell_level=spell.level,
        spellcasting_ability=area.spellcasting_ability,
        concentration=area.ground is not None and spell.concentration,
        source_passive_effects=[] if area.ground is None else spell.passive_effects,
        effect_source=EffectSource(kind="spell", id=spell.slug, name=spell.name),
        spell_book={},
        damage_type_choices=area.damage_type_choices,
        # As at the cast: cover counts from where the area is, wherever its caster went.
        **_monster_context_kwargs(live, owner, targets, payload, origin_cell=area.origin),
    )
    if area.save_dc is not None:
        ctx = replace(ctx, save_dc_override=area.save_dc)
    resolve_activity(harm, ctx)
    if area.ground is not None:
        _record_effect_lifecycle_links(live, owner, pre_event_count, actx=ctx, goes_on=True)
        _after_failed_saves(live, area, pre_event_count)
    _sync_legendary_resistance(live, pre_event_count)


def _after_failed_saves(live: _LiveCombat, area: _LastingArea, pre_event_count: int) -> None:
    """What a failed save against ``area`` does that its spell's data has as text alone. SRD
    5.2 Sleet Storm: "have the Prone condition and lose Concentration"."""
    ground = area.ground
    if ground is None or not ground.knocks_prone:
        return
    for event in live.event_log[pre_event_count:]:
        if (
            not isinstance(event, SaveRolled)
            or event.succeeded
            or event.source_id != area.spell_id
            or (target := _find_combatant(live, event.target_id)) is None
        ):
            continue
        if "prone" not in active_condition_names(target.conditions):
            _emit_condition_applied(live, target, "prone")
        if ground.breaks_concentration:
            _drop_concentration(live, target.entity_id)


def _end_transform(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s transformation, if any, through its effect: a
    transformation its caster concentrates on (Polymorph) ends that
    concentration, the one path C13 cascades; any other (Wild Shape) expires
    its effect directly. Either way ``_revert_transform_on_expiry`` reverts it."""
    transform = live.transforms.get(entity_id)
    if transform is None:
        return
    identity = (entity_id, transform.effect_id, transform.origin)
    caster_id = transform.origin.split(":", 2)[-1]
    if identity in live.concentration_chain.get(caster_id, []):
        _drop_concentration(live, caster_id, reason=reason)
        return
    _emit_expiry(live, (entity_id, transform.effect_id, transform.origin), reason)


def _revert_transform_on_expiry(live: _LiveCombat, event: EffectExpired) -> None:
    """Revert the creature whose transformation effect just expired: restore
    every stashed field and the monster's own actions, re-clamp its movement,
    and — for Polymorph's own grant — empty its Temporary Hit Points ("These
    Temporary Hit Points vanish if any remain when the spell ends"). Wild
    Shape's Temporary Hit Points stay."""
    transform = live.transforms.get(event.target_id)
    if transform is None or (transform.effect_id, transform.origin) != (
        event.effect_id,
        event.origin,
    ):
        return
    del live.transforms[event.target_id]
    _update_combatant(live, event.target_id, **transform.stash)
    if transform.original_monster_slug is None:
        live.monster_slug_by_entity.pop(event.target_id, None)
    else:
        live.monster_slug_by_entity[event.target_id] = transform.original_monster_slug
    if transform.original_action_uses is None:
        live.monster_action_uses_by_entity.pop(event.target_id, None)
    else:
        live.monster_action_uses_by_entity[event.target_id] = transform.original_action_uses
    _clamp_movement_budget(live, event.target_id)
    if transform.clears_temp_hp_on_end:
        live.tracked_temp_hp[event.target_id] = 0
        _update_combatant(live, event.target_id, temp_hp=0)


def _end_wild_shape(live: _LiveCombat, entity_id: str, reason: EffectExpiryReason) -> None:
    """End ``entity_id``'s Wild Shape form, if it is in one. SRD 5.2: "You stay
    in that form ... until you use Wild Shape again, have the Incapacitated
    condition, or die. You can also leave the form early as a Bonus Action."
    A Polymorph form is its spell's to end."""
    if _is_wild_shaped(live, entity_id):
        _end_transform(live, entity_id, reason)


def _end_polymorph_on_depletion(live: _LiveCombat, target_id: str) -> None:
    """SRD 5.2 Polymorph: "The spell ends early on the target if it has no
    Temporary Hit Points left." The damage fold calls this after Temporary Hit
    Points absorb a hit and before it writes Hit Points, so the rest of that
    hit lands on the creature's own Hit Points. A Wild Shape form is kept: it
    does not end with its Temporary Hit Points."""
    transform = _transform_of(live, target_id)
    if (
        transform is not None
        and transform.source == "polymorph"
        and live.tracked_temp_hp.get(target_id, 0) == 0
    ):
        _end_transform(live, target_id, "temp_hp_depleted")


# SRD 5.2 the features that take a Reaction to damage, in the order they are asked about.
# Deflect Energy (Monk 13) is Deflect Attacks "against attacks that deal any damage type".
_DEFLECT_ATTACKS: Final = "deflect-attacks"
_DEFLECT_ENERGY: Final = "deflect-energy"
_UNCANNY_DODGE: Final = "uncanny-dodge"
_STONES_ENDURANCE: Final = "stones-endurance"
_SUPERIOR_HUNTERS_DEFENSE: Final = "superior-hunters-defense"
#: The features whose Reaction ``choose_reaction`` is asked about. ``use_feature``
#: resolves none of them: they are taken as the damage lands, or not at all.
REACTION_FEATURES: Final = frozenset(
    {
        _DEFLECT_ATTACKS,
        _DEFLECT_ENERGY,
        _STONES_ENDURANCE,
        _SUPERIOR_HUNTERS_DEFENSE,
        _UNCANNY_DODGE,
    }
)
_PHYSICAL: Final = frozenset({"bludgeoning", "piercing", "slashing"})
# "a creature you can see within 5 feet of yourself if the attack was a melee attack or
# ... within 60 feet of yourself ... if the attack was a ranged attack"
_THROWN_BACK_FT: Final[Mapping[AttackKind, int]] = {"melee": 5, "ranged": 60}


def _damage_reaction(live: _LiveCombat, dealer: Combatant) -> DamageReaction | None:
    """``ActivityResolutionContext.damage_reaction`` for what ``dealer`` deals: the
    ``REACTION_FEATURES``, offered to whom ``choose_reaction`` answers for."""
    if live.choose_reaction is None:
        return None

    def react(
        target: Combatant,
        damage: Mapping[str, int],
        resisted: frozenset[str],
        attack: AttackKind | None,
    ) -> DamageReduction | None:
        reactor = _find_combatant(live, target.entity_id)
        if reactor is None or not _can_take_a_reaction(reactor):
            return None
        granted = _granted_feature_slugs(reactor)
        deflects = attack is not None and (
            _DEFLECT_ENERGY in granted
            or (_DEFLECT_ATTACKS in granted and any(damage.get(kind) for kind in _PHYSICAL))
        )
        if deflects and _agreed(live, reactor, dealer, _DEFLECT_ATTACKS, damage):
            assert attack is not None
            return DamageReduction(
                _reduce(live, reactor, _DEFLECT_ATTACKS, damage),
                none_left=lambda: _throw_back(
                    live, reactor.entity_id, dealer.entity_id, damage, attack
                ),
            )
        if (
            _UNCANNY_DODGE in granted
            and attack is not None
            and _combatant_can_see(live, reactor, dealer)
            and _agreed(live, reactor, dealer, _UNCANNY_DODGE, damage)
        ):
            return DamageReduction(_halve(live, reactor, damage))
        if (
            _STONES_ENDURANCE in granted
            and _feature_uses_left(live, reactor, _STONES_ENDURANCE)
            and _agreed(live, reactor, dealer, _STONES_ENDURANCE, damage)
        ):
            _increment_feature_use(live, reactor.entity_id, _STONES_ENDURANCE)
            return DamageReduction(_reduce(live, reactor, _STONES_ENDURANCE, damage))
        # Of several types the player would choose the one that deals the most.
        resists = max(damage.keys() - resisted, key=lambda kind: (damage[kind], kind), default=None)
        if (
            _SUPERIOR_HUNTERS_DEFENSE in granted
            and resists is not None
            and _agreed(
                live, reactor, dealer, _SUPERIOR_HUNTERS_DEFENSE, {resists: damage[resists]}
            )
        ):
            _take_resistance(live, reactor, resists)
            return DamageReduction({}, resists=resists)
        return None

    return react


def _agreed(
    live: _LiveCombat,
    reactor: Combatant,
    dealer: Combatant,
    feature_id: str,
    damage: Mapping[str, int],
) -> bool:
    assert live.choose_reaction is not None
    return bool(
        live.choose_reaction(
            ReactionOffer(
                reactor_id=reactor.entity_id,
                spell_id=None,
                slot_level=None,
                trigger="damaged_by_attack"
                if feature_id in (_DEFLECT_ATTACKS, _UNCANNY_DODGE)
                else "damaged",
                triggering_actor_id=dealer.entity_id,
                feature_id=feature_id,
                damage=dict(damage),
                uses_left=_feature_uses_left(live, reactor, _STONES_ENDURANCE)
                if feature_id == _STONES_ENDURANCE
                else None,
            )
        )
    )


def _react(live: _LiveCombat, reactor: Combatant, feature_id: str) -> None:
    _update_combatant(live, reactor.entity_id, reaction_available=False)
    _emit(
        live,
        ReactionTriggered(
            actor_id=reactor.entity_id, reaction_name=feature_id, trigger_event_uuid=""
        ),
    )


def _halve(live: _LiveCombat, reactor: Combatant, damage: Mapping[str, int]) -> dict[str, int]:
    """SRD 5.2 Uncanny Dodge: "you can take a Reaction to halve the attack's damage against
    you (round down)". The whole is rounded and not each type, so of two odd types the first
    keeps its odd point."""
    _react(live, reactor, _UNCANNY_DODGE)
    before = sum(damage.values())
    over = before // 2 - sum(amount // 2 for amount in damage.values())
    left = {}
    for kind, amount in damage.items():
        extra = min(over, amount % 2)
        left[kind] = amount // 2 + extra
        over -= extra
    _emit(
        live,
        DamageReduced(
            target_id=reactor.entity_id,
            source_id=_UNCANNY_DODGE,
            amount=before - before // 2,
            damage_before=before,
            damage_left=before // 2,
        ),
    )
    return left


def _take_resistance(live: _LiveCombat, reactor: Combatant, damage_type: str) -> None:
    """SRD 5.2 Superior Hunter's Defense: "give yourself Resistance to that damage and any
    other damage of the same type until the end of the current turn"."""
    _react(live, reactor, _SUPERIOR_HUNTERS_DEFENSE)
    feature = get_lib_loader().get_feature(_SUPERIOR_HUNTERS_DEFENSE)
    [resistance] = [
        effect
        for effect in (feature.passive_effects if feature is not None else ())
        if any(change.value == damage_type for change in effect.changes)
    ]
    effect = passive_effect_to_active_effect(
        resistance,
        target_id=reactor.entity_id,
        caster_id=reactor.entity_id,
        ctx=_own_feature_context(live, reactor, reactor, _SUPERIOR_HUNTERS_DEFENSE),
        extra_flags={UNTIL_END_OF_TURN: True},
    )
    # The data counts one turn of the bearer, which would hold until the end of its next.
    _emit(
        live,
        EffectApplied(effect=effect.model_copy(update={"duration": ActiveEffectDuration()})),
    )


def _reduce(
    live: _LiveCombat, reactor: Combatant, feature_id: str, damage: Mapping[str, int]
) -> dict[str, int]:
    """Take ``reactor``'s Reaction, roll what ``feature_id`` takes off ``damage``, the
    amount its data has as a heal of its user, and return what is left of each type."""
    _react(live, reactor, feature_id)
    ctx = _own_feature_context(live, reactor, reactor, feature_id)
    [heal] = [a for a in _feature_activities(feature_id) if isinstance(a, HealActivity)]
    rolled = rolled_damage_part(resolve_damage_block(heal.healing, ctx), live.rng)
    less = max(0, rolled.total)
    before = sum(damage.values())
    _emit(
        live,
        DamageReduced(
            target_id=reactor.entity_id,
            source_id=feature_id,
            amount=less,
            roll=rolled.as_damage_roll(),
            damage_before=before,
            damage_left=max(0, before - less),
        ),
    )
    left = {}
    for kind, amount in damage.items():
        left[kind] = max(0, amount - less)
        less = max(0, less - amount)
    return left


def _throw_back(
    live: _LiveCombat,
    monk_id: str,
    attacker_id: str,
    damage: Mapping[str, int],
    attack: AttackKind,
) -> None:
    """SRD 5.2 Deflect Attacks: "If you reduce the damage to 0, you can expend 1 Focus
    Point to redirect some of the attack's force. ... That creature must succeed on a
    Dexterity saving throw or take damage equal to two rolls of your Martial Arts die
    plus your Dexterity modifier. The damage is the same type dealt by the attack": of
    an attack with several, the one that dealt the most."""
    monk = _find_combatant(live, monk_id)
    if monk is None or not (points := _feature_uses_left(live, monk, _MONKS_FOCUS)):
        return
    targets = _may_be_thrown_at(live, monk, attacker_id, _THROWN_BACK_FT[attack])
    if live.choose_reaction is None or not targets:
        return
    answer = live.choose_reaction(
        ReactionOffer(
            reactor_id=monk_id,
            spell_id=None,
            slot_level=None,
            trigger="attack_deflected",
            triggering_actor_id=attacker_id,
            feature_id=_DEFLECT_ATTACKS,
            target_ids=targets,
            uses_left=points,
        )
    )
    if answer is False:
        return
    chosen = targets[0] if answer is True else answer
    if chosen not in targets:
        raise ValueError(f"choose_reaction: {chosen!r} is not one of {targets}")
    target = _find_combatant(live, chosen)
    assert target is not None
    _increment_feature_use(live, monk_id, _MONKS_FOCUS)
    [save] = [a for a in _feature_activities(_DEFLECT_ATTACKS) if isinstance(a, SaveActivity)]
    [force] = save.damage.parts
    force = force.model_copy(update={"types": [max(damage, key=lambda kind: damage[kind])]})
    redirected = save.model_copy(
        update={"damage": save.damage.model_copy(update={"parts": [force]})}
    )
    pre_event_count = len(live.event_log)
    resolve_activity(redirected, _own_feature_context(live, monk, target, _DEFLECT_ATTACKS))
    _sync_legendary_resistance(live, pre_event_count)


def _feature_activities(feature_id: str) -> Sequence[Any]:
    feature = get_lib_loader().get_feature(feature_id)
    return feature.activities if feature is not None else ()


def _own_feature_context(
    live: _LiveCombat, owner: Combatant, target: Combatant, feature_id: str
) -> ActivityResolutionContext:
    """A context for what ``owner``'s feature does to ``target`` off its turn."""
    feature = get_lib_loader().get_feature(feature_id)
    payload = _build_hydration_payload(live)
    return build_activity_context(
        owner,
        [target],
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        **_NO_SPELL,
        effect_source=EffectSource(
            kind="feature", id=feature_id, name=feature.name if feature is not None else feature_id
        ),
        scale_values=_scale_values_of(owner),
        class_levels=_class_levels(owner),
        activities_state_own_dc=True,
        **_monster_context_kwargs(live, owner, [target], payload),
    )
