"""The refusals of an intent, apart from those about its targets."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal

from dnd5e_srd_data.schema.common import AttackActivity, CastActivity, EnchantActivity
from dnd5e_srd_data.schema.item import Weapon, WeaponProperty
from dnd5e_srd_data.schema.spell import CastingTimeUnit, Spell

from dnd5e_engine.activities.attack import can_take_strength, is_monk_weapon
from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.conjuration import CONJURATION_ALLOWLIST, CONSTRUCTS, wild_shape_tier
from dnd5e_engine.activities.formula import MissingSpellcastingAbilityError
from dnd5e_engine.combat.aiming import (
    _asked_level,
    _cast_or_item_request,
    _item_cast_level_override,
    _leveled_spell_of,
    _resistances_offered,
    _resolve_intent_activities,
    _spell_cast_by,
    _spell_from_item,
    _stat_block_action,
    _swings_a_weapon,
)
from dnd5e_engine.combat.brutal_strike import brutal_strike_refusal
from dnd5e_engine.combat.conjurations import (
    _challenge_rating_of,
    _construct_cell,
    _repeated_construct,
    _summon_placement,
    _validated_beast_form,
)
from dnd5e_engine.combat.context import _NO_SPELL, _enchanted_weapon, _pc_attack_context_kwargs
from dnd5e_engine.combat.economy import (
    _ACTION_SURGE,
    _UNARMED_OPTIONS,
    AttackFunding,
    _ActionCost,
    _economy_intent_type,
    _extra_action_funds,
    _replaces_an_attack,
)
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.features import (
    _FONT_OF_MAGIC,
    _FONT_OF_MAGIC_CONVERT,
    _FONT_OF_MAGIC_CREATE,
    _LAY_ON_HANDS_REMOVE_POISON,
    _feature_damage_type,
    _font_of_magic_slot_cost,
    _granted_die,
)
from dnd5e_engine.combat.intents import CombatHandle, IntentRejectedError, PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_planning import (
    _build_cast_spell_book,
    _formula_error,
    _scratch_context_args,
)
from dnd5e_engine.combat.names import (
    _OPEN_HAND,
    _QUICKENED_COST,
    _QUICKENED_SPELL,
    _RECKLESS_ATTACK,
    _RIDERS,
    _SACRED_WEAPON,
    _STEADY_AIM,
    _STUNNING_STRIKE,
    _UNARMED_STRIKE,
    _FeatureInvocation,
)
from dnd5e_engine.combat.resources import (
    _carried_charge_cap,
    _cast_payable,
    _feature_spend_fits_cap,
    _feature_uses_exhausted,
    _item_charge_cost,
    _item_charges_spent,
    _item_uses_remaining,
    _own_uses,
    _resolve_charge_request,
    _slot_available,
    _slotless_cast_available,
)
from dnd5e_engine.combat.roster import (
    _attuned_to,
    _class_levels,
    _current_actor,
    _current_stat_block_slug,
    _feature_use_cap,
    _feature_use_spent,
    _find_combatant,
    _granted_feature_slugs,
    _is_wild_shaped,
    _own_attack_magnitudes_of,
    _rage_effect,
    _scale_values_of,
    _transform_of,
    _uses_roll_data,
)
from dnd5e_engine.combat.target_gates import _stat_block_target_out_of_range
from dnd5e_engine.combat.targeting import _in_range_with_los, _range_ft
from dnd5e_engine.combat.turn_log import (
    _attacked_this_turn,
    _goes_with,
    _last_hits,
    _moved_this_turn,
)
from dnd5e_engine.events import AttackFailed, CastFailed, CastFailedReason, CombatEvent
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.spellcasting import can_cast_prepared, cast_options, damage_choices, follows_a_hit
from dnd5e_engine.types.combat import Combatant

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _loading_weapon_already_fired_failure(
    current: Combatant, actor_id: str, intent: PlayerIntent, weapon: Weapon | None
) -> CombatEvent | None:
    """SRD 5.2 Loading — "You can fire only one piece of ammunition from a
    Loading weapon when you use an action, a Bonus Action, or a Reaction to
    fire it, regardless of the number of attacks you can normally make."
    Engine reading: one fire per TURN (the one attack made with a Reaction is
    the melee Opportunity Attack, so the limits of the Action and the Bonus
    Action collapse to the turn boundary); the cap is
    per-actor, not per-weapon (SRD ambiguity resolved toward "you", the
    actor). Applies to BOTH the main-hand and off-hand attack path — one
    of the ``pre_resolution_gates`` failure-builders consumed by
    ``_resolve_player_intent``, so a rejected shot spends no Action/Bonus
    Action and leaves ``attacks_remaining`` untouched."""
    if (
        intent.intent_type != "attack"
        or weapon is None
        or WeaponProperty.LOADING not in weapon.properties
        or not current.loading_weapon_fired_this_turn
    ):
        return None
    return AttackFailed(
        actor_id=actor_id, target_id=intent.target_id, reason="weapon_already_fired"
    )


#: SRD 5.2 Incapacitated — intents that spend NO action, Bonus Action or
#: Reaction and therefore stay legal: ending the turn, and plain movement
#: (Speed is governed separately — see ``_handle_move``'s speed gate).
_INCAPACITATED_ALLOWED_INTENTS: frozenset[str] = frozenset({"pass", "move", "drop_concentration"})


def _feature_pool_request_failure(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation,
) -> bool:
    """True (after emitting ``CastFailed(reason="invalid_charge_spend")``) when
    ``pool_points`` names an activity that doesn't scale by amount, or asks for
    more than the pool has left — SRD 5.2 Lay on Hands: "up to the maximum
    amount remaining in the pool"."""
    if intent.pool_points is None or intent.feature_id is None:
        return False
    fits = _feature_spend_fits_cap(
        live,
        actor_id,
        intent.feature_id,
        cap=feature_invocation.use_cap,
        cost=feature_invocation.use_cost,
    )
    if feature_invocation.scaling_value is not None and fits:
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
    return True


def _item_charge_gate(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True (after emitting ``CastFailed``) when a capped item's remaining
    charges cannot cover this invocation's cost — reject before any budget
    is consumed. Items with no ``uses`` pool (``cap is None``) never gate,
    preserving today's fully ungated ``use_item`` behavior — UNLESS the
    intent carries ``charges_to_spend``, which has nothing to scale against
    on a pool-less item and rejects ``invalid_charge_spend``.
    """
    if intent.intent_type != "use_item" or not intent.item_id:
        return False
    item = get_lib_loader().get_item(intent.item_id)
    if item is None:
        return False  # refused by ``_unknown_content_failure``
    own = _own_uses(intent)
    if own is not None:
        counters = live.custom_counters_by_entity.get(actor_id, {})
        if counters.get(own[0], {}).get("spent", 0) >= own[1]:
            _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="no_charges_remaining"))
            return True
    cap = _carried_charge_cap(live, actor_id, item)
    requested = intent.charges_to_spend
    if cap is None:
        if requested is not None:
            _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="invalid_charge_spend"))
            return True
        return False
    cost = _item_charge_cost(item, intent.activity_id)
    if requested is not None:
        resolved = _resolve_charge_request(live, actor_id, intent.item_id, item, intent, cost, cap)
        if resolved is None:
            return True
        cost = resolved
    elif cost <= 0:
        return False
    if _item_charges_spent(live, actor_id, intent.item_id) + cost > cap:
        _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="no_charges_remaining"))
        return True
    return False


def _gate_feature_and_item_uses(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    feature_invocation: _FeatureInvocation | None,
) -> bool:
    """True (rejects) when a capped feature invocation's per-rest uses, or a
    capped item's charge pool, cannot cover this intent.

    Extracted out of ``_resolve_player_intent`` to keep it under the C901
    complexity ceiling; groups both gates at their shared placement point —
    after feature resolution, BEFORE any action-economy budget is consumed.
    """
    if (
        intent.feature_id
        and feature_invocation is not None
        and (
            _feature_pool_request_failure(live, actor_id, intent, feature_invocation)
            or _feature_uses_exhausted(
                live, actor_id, feature_invocation.pool or intent.feature_id, feature_invocation
            )
        )
    ):
        return True
    return _item_attunement_gate(live, actor_id, intent) or _item_charge_gate(
        live, actor_id, intent
    )


def _item_attunement_gate(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> bool:
    """True (after emitting ``CastFailed(reason="not_attuned")``) when a
    ``use_item`` names an item that requires attunement and the user is not
    attuned to it. SRD 5.2 Attunement: without it "you gain only its
    nonmagical benefits", and an ability the user activates is a magical
    property. Rejects before any budget or charge is spent."""
    if intent.intent_type != "use_item" or not intent.item_id:
        return False
    item = get_lib_loader().get_item(intent.item_id)
    user = _find_combatant(live, actor_id)
    if item is None or user is None or _attuned_to(item, user):
        return False
    _emit(live, CastFailed(actor_id=actor_id, spell_id="", reason="not_attuned"))
    return True


def _granted_die_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``AttackFailed(reason="no_granted_die")`` when an ``attack`` asks to
    redeem a die its attacker cannot roll; ``None`` otherwise. One of the
    ``pre_resolution_gates``, so the refusal spends nothing."""
    if intent.intent_type != "attack" or intent.redeem_granted_die is None:
        return None
    if _granted_die(live, current) is not None:
        return None
    return AttackFailed(
        actor_id=current.entity_id, target_id=intent.target_id, reason="no_granted_die"
    )


def _validate_intent_preconditions(
    live: _LiveCombat,
    handle: CombatHandle,
    actor_id: str,
    *,
    intent: PlayerIntent,
) -> Combatant:
    """Validate that combat is live, ``actor_id`` is in initiative, it is
    currently ``actor_id``'s turn, and that for ``intent`` the actor
    is not dead (a dead creature's turn takes ``pass`` alone) and not
    Incapacitated for an action/bonus/reaction-shaped intent. Raises
    ``IntentRejectedError`` on any failure; returns the current actor's
    ``Combatant`` on success."""
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")

    in_initiative = any(c.entity_id == actor_id for c in live.initiative)
    if not in_initiative:
        raise IntentRejectedError(
            "actor_not_in_initiative",
            f"actor_id={actor_id!r} not in initiative order",
        )

    current = _current_actor(live)
    if current.entity_id != actor_id:
        raise IntentRejectedError(
            "not_actor_turn",
            f"current_turn={current.entity_id!r}, submitted={actor_id!r}",
        )

    # A dead creature does nothing. Death leaves no condition on it (one
    # killed outright never fell Unconscious), so ``is_alive`` is what says so.
    # ``pass`` stays open: a host ends the dead creature's turn with it.
    if intent.intent_type != "pass" and not current.is_alive:
        raise IntentRejectedError(
            "actor_dead", f"actor_id={actor_id!r} is dead and cannot take {intent.intent_type!r}"
        )

    # SRD 5.2 Incapacitated: "You can't take any action, Bonus Action, or
    # Reaction." (implied by Paralyzed / Petrified / Stunned / Unconscious).
    if intent.intent_type not in _INCAPACITATED_ALLOWED_INTENTS and conditions_block_actions(
        active_condition_names(current.conditions)
    ):
        raise IntentRejectedError(
            "actor_incapacitated",
            f"actor_id={actor_id!r} is Incapacitated and cannot take {intent.intent_type!r}",
        )
    return current


# ── C21 conjurations: the shared pre-spend gate and the enchant ─────────────

_ConjurationGate = Callable[[_LiveCombat, Combatant, PlayerIntent], CombatEvent | None]


def _conjuration_gate_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The first C21 conjuration refusal for ``intent``, or ``None``. One
    of ``_resolve_player_intent``'s ``pre_resolution_gates``, so a refused
    conjuration spends no slot, use or action. Each check is a no-op for an
    intent it does not govern."""
    # A shape-shifted actor is refused first: it cannot cast any spell at all,
    # nor make a weapon attack — so a form's weapon attack is refused here,
    # before the stat-block check below ever sees it. A summon's own limits
    # come next, for the same reason: it casts nothing, so a readied
    # conjuration of its reports that, and only its stat block's attacks reach
    # the stat-block check. A readied conjuration is refused before the
    # enchant gate reads its (absent) weapon; the rest govern disjoint intents
    # (a construct's attack names a spell, a stat-block swing names an action,
    # Wild Shape and Polymorph each their own allowlisted source), so their
    # order only fixes which reason a malformed intent reports.
    checks: tuple[_ConjurationGate, ...] = (
        _shape_shifted_failure,
        _raging_cast_failure,
        _summon_command_failure,
        _readied_conjuration_failure,
        _enchant_cast_failure,
        _construct_cast_failure,
        _summon_cast_failure,
        _construct_attack_failure,
        _stat_block_attack_failure,
        _wild_shape_failure,
        _polymorph_form_failure,
    )
    for check in checks:
        failure = check(live, current, intent)
        if failure is not None:
            return failure
    return None


def _readied_conjuration_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for a ``ready`` naming an
    allowlisted conjuration. A readied cast resolves from ``_PendingReaction``,
    which carries only the spell and its slot level, never the weapon, form or
    cell the conjuration needs."""
    if intent.intent_type != "ready" or (intent.spell_id or "") not in CONJURATION_ALLOWLIST:
        return None
    return CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="target_invalid"
    )


def _enchant_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="target_invalid")`` for an allowlisted enchant cast
    whose ``weapon_id`` its ``EnchantActivity.restrictions`` refuse.

    SRD 5.2 Magic Weapon: "You touch a nonmagical weapon." The weapon must be
    a corpus ``Weapon`` (``restrictions.type == "weapon"``) and, under
    ``allow_magical: false``, neither magical nor a +N weapon. An Unarmed
    Strike is not a weapon ("Instead of using a weapon to make a melee attack,
    you can use a punch, kick, headbutt, or similar forceful blow"). Whether
    the target carries the weapon is not checked: equipment is optional on a
    hand-built spec.
    """
    spell_id = intent.spell_id or ""
    if intent.intent_type != "cast_spell" or CONJURATION_ALLOWLIST.get(spell_id) != "enchant":
        return None
    loader = get_lib_loader()
    weapon = loader.get_weapon(intent.weapon_id) if intent.weapon_id else None
    spell = loader.get_spell(spell_id)
    enchant = next(
        (a for a in (spell.activities if spell else ()) if isinstance(a, EnchantActivity)), None
    )
    if (
        weapon is not None
        and weapon.slug != _UNARMED_STRIKE
        and enchant is not None
        and enchant.restrictions.type == "weapon"
        and (enchant.restrictions.allow_magical or not (weapon.magical or weapon.magical_bonus))
    ):
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="target_invalid")


def _construct_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="out_of_range")`` for a construct cast whose force
    cannot be placed: an explicit ``target_zone_id`` the caster cannot reach
    with the spell (off the map, beyond its range, out of sight or behind total
    cover), or a named target farther from the force's space than its reach.
    With no ``target_zone_id`` the force appears in the named target's space,
    which ``_spell_out_of_range_failure`` has already range-checked."""
    spell_id = intent.spell_id or ""
    spec = CONSTRUCTS.get(spell_id)
    if intent.intent_type != "cast_spell" or spec is None:
        return None
    caster_cell = live.actor_zone.get(current.entity_id)
    spell = get_lib_loader().get_spell(spell_id)
    range_ft = _range_ft(spell.range) if spell is not None else None
    in_range = intent.target_zone_id is None or (
        caster_cell is not None
        and range_ft is not None
        and _in_range_with_los(live.topology, caster_cell, intent.target_zone_id, range_ft)
    )
    cell = _construct_cell(live, current, intent)
    target_cell = live.actor_zone.get(intent.target_id) if intent.target_id else None
    reach = live.topology.distance_ft(cell, target_cell) if cell and target_cell else None
    in_reach = target_cell is None or (reach is not None and reach <= spec.reach_ft)
    if in_range and in_reach:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="out_of_range")


def _construct_attack_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a construct's Bonus-Action repeat, or ``None`` (also for
    an attack that repeats no construct: ``_repeated_construct``).

    SRD 5.2 Spiritual Weapon: "As a Bonus Action on your later turns, you can
    move the force up to 20 feet and repeat the attack against a creature
    within 5 feet of it." ``action_unavailable``: the construct was cast this
    round (the cast made its attack), or the repeat also names a weapon — the
    force's attack is the whole of it, and a weapon swing riding the Bonus
    Action would be a free attack. ``target_invalid``: the target is unknown or
    dead. ``out_of_range``: the new ``target_zone_id`` cannot be measured or is
    more than the construct's move away (the force floats: distance, not a
    path), or the target is beyond its reach from the force's (moved) space.
    """
    construct = _repeated_construct(live, current, intent)
    if construct is None:
        return None
    spec = CONSTRUCTS[construct.spell_id]
    if intent.weapon_id or construct.cast_round == live.round_number:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    target = _find_combatant(live, intent.target_id) if intent.target_id else None
    if target is None or target.entity_id in live.dead_ids:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="target_invalid"
        )
    cell = intent.target_zone_id or construct.cell
    moved = live.topology.distance_ft(construct.cell, cell)
    target_cell = live.actor_zone.get(target.entity_id)
    reach = live.topology.distance_ft(cell, target_cell) if target_cell else None
    if moved is None or moved > spec.move_ft or reach is None or reach > spec.reach_ft:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="out_of_range"
        )
    return None


def _stat_block_attack_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """Stat-block commands (C21): an ``attack`` naming ``stat_block_action_id`` is one
    swing of an attack action on the actor's current stat block (its form's
    while transformed). ``AttackFailed(reason="action_unavailable")`` when
    there is nothing to swing — no stat block, no such action, an action with
    no attack roll (the Multiattack itself, since each swing is its own
    intent, and save actions such as a Breath Weapon, which can't be
    commanded yet), or a command that also names a weapon or a spell;
    ``"out_of_range"`` when the target is beyond the action's reach or range.
    ``None`` for every other intent. A refusal spends nothing."""
    if intent.intent_type != "attack" or not intent.stat_block_action_id:
        return None
    found = _stat_block_action(
        _current_stat_block_slug(live, current.entity_id), intent.stat_block_action_id
    )
    activities = list(found[1].activities) if found is not None else []
    if (
        intent.weapon_id
        or intent.spell_id
        or not any(isinstance(a, AttackActivity) for a in activities)
    ):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    if _stat_block_target_out_of_range(live, current, intent.target_id, activities):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="out_of_range"
        )
    return None


def _wild_shape_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """SRD 5.2 Wild Shape (C21): ``use_feature`` of the allowlisted
    ``"transform"`` feature names its Beast form in ``form_id``, checked
    against the Beast Shapes table before anything is spent.
    ``CastFailed(spell_id="", reason="invalid_form")`` for no ``form_id``
    outside a Wild Shape form; a slug that is no usable Beast
    (``_validated_beast_form``); a form above the Druid level's Max CR, or with
    a Fly Speed below Druid level 8; or a creature under Polymorph, whose game
    statistics — class features included — are its Beast's. No ``form_id``
    inside a Wild Shape form is the Bonus-Action leave. ``None`` for every
    other intent."""
    if (
        intent.intent_type != "use_feature"
        or CONJURATION_ALLOWLIST.get(intent.feature_id or "") != "transform"
        or (intent.form_id is None and _is_wild_shaped(live, current.entity_id))
    ):
        return None
    form = _validated_beast_form(intent.form_id)
    tier = wild_shape_tier(_class_levels(current).get("druid", 0))
    transform = _transform_of(live, current.entity_id)
    if (
        form is None
        or tier is None
        or form.cr > tier.max_cr
        or (bool(form.movement.fly) and not tier.fly_allowed)
        or (transform is not None and transform.source == "polymorph")
    ):
        return CastFailed(actor_id=current.entity_id, spell_id="", reason="invalid_form")
    return None


def _polymorph_form_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """SRD 5.2 Polymorph (C21): the cast names its Beast form in ``form_id``,
    checked before the slot is spent. ``CastFailed(reason="invalid_form")``
    for a slug that is no usable Beast (``_validated_beast_form``), a target
    with neither a Challenge Rating nor a level (``_challenge_rating_of``),
    or a form whose Challenge Rating is above it. ``None`` for every other
    intent."""
    spell_id = intent.spell_id or ""
    if (
        intent.intent_type != "cast_spell"
        or CONJURATION_ALLOWLIST.get(spell_id) != "transform_rider"
    ):
        return None
    form = _validated_beast_form(intent.form_id)
    ceiling = _challenge_rating_of(live, intent.target_id) if intent.target_id else None
    if form is None or ceiling is None or form.cr > ceiling:
        return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason="invalid_form")
    return None


def _summon_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed`` for a summon cast whose creature has no legal space
    (``_summon_placement``'s reason), so the refusal spends no slot and no
    Action; ``None`` for every other intent."""
    spell_id = intent.spell_id or ""
    if intent.intent_type != "cast_spell" or CONJURATION_ALLOWLIST.get(spell_id) != "summon":
        return None
    _, reason = _summon_placement(live, current, intent)
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=spell_id, reason=reason)


def _summon_command_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """What a summoned creature cannot be commanded to do (C21): anything off
    its stat block. ``None`` for every other creature.

    ``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell:
    the Draconic Spirit's stat block has no Spellcasting, and SRD 5.2 Ready
    says "When you Ready a spell, you cast it as normal".
    ``AttackFailed(reason="action_unavailable")`` for an attack that names no
    stat-block action — a plain attack, a weapon, or an Unarmed Strike ("a
    melee attack that involves you using your body to damage, grapple, or
    shove a target"), so a Grapple or a Shove too: its attacks are its stat
    block's (``_stat_block_attack_failure`` vets the one a command names).
    Every other action stands — SRD 5.2 Monsters: "A monster can take the
    actions in this section or take one of the actions available to all
    creatures", Dash, Disengage, Dodge, Help and Hide among them. A refusal
    spends nothing.
    """
    if current.entity_id not in live.summons:
        return None
    if (refused := _no_spells(current, intent)) is not None:
        return refused
    if intent.intent_type in ("grapple", "shove") or (
        intent.intent_type == "attack" and not intent.stat_block_action_id
    ):
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    return None


def _no_spells(current: Combatant, intent: PlayerIntent) -> CastFailed | None:
    """``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell of a
    creature that can't cast any, ``None`` for any other intent."""
    if intent.intent_type != "cast_spell" and not (
        intent.intent_type == "ready" and intent.spell_id
    ):
        return None
    return CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="no_spellcasting"
    )


def _raging_cast_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell
    while raging — SRD 5.2 Rage: "No Concentration or Spells. You can't
    maintain Concentration, and you can't cast spells." ``None`` otherwise."""
    if _rage_effect(live, current.entity_id) is None:
        return None
    return _no_spells(current, intent)


def _shape_shifted_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for what a shape-shifted creature cannot do, or ``None``.

    ``CastFailed(reason="no_spellcasting")`` for a cast or a readied spell —
    SRD 5.2 Wild Shape: "You can't cast spells, but shapeshifting doesn't
    break your Concentration"; Polymorph: "it can't speak or cast spells";
    Ready: "When you Ready a spell, you cast it as normal". A running
    concentration is untouched. ``AttackFailed(reason="action_unavailable")``
    for a weapon attack — Wild Shape: "Your ability to handle objects is
    determined by the form's limbs rather than your own"; Polymorph: "The
    target's gear melds into the new form"."""
    if current.entity_id not in live.transforms:
        return None
    if (refused := _no_spells(current, intent)) is not None:
        return refused
    if intent.intent_type == "attack" and intent.weapon_id:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="action_unavailable"
        )
    return None


def _spells_after_the_hit(live: _LiveCombat, actor_id: str) -> bool:
    """Whether ``actor_id`` has just hit somebody and can follow it with a spell such as
    Divine Smite, so that the attack doesn't end the turn: the Bonus Action is unspent,
    and the spell known and payable."""
    actor = _find_combatant(live, actor_id)
    hits = _last_hits(live, actor_id)
    if actor is None or not hits or not actor.bonus_action_available:
        return False
    if not actor.is_alive or conditions_block_actions(active_condition_names(actor.conditions)):
        return False
    candidates = list(live.spells_known_by_entity.get(actor_id, ()))
    listed = live.spells_prepared_by_entity.get(actor_id)
    if listed is not None:  # what needs no entry in either list counts too
        candidates += [*listed, *actor.slotless_casts, *actor.at_will_casts]
    slugs = dict.fromkeys(candidates)
    return any(
        spell is not None
        and follows_a_hit(spell) is not None
        and any(_goes_with(spell, hit) for hit in hits)
        and any(
            _cast_payable(live, actor, spell, level) and _has_prepared(live, actor, spell, level)
            for level in range(spell.level, 10)
        )
        for spell in map(get_lib_loader().get_spell, slugs)
    )


def _action_economy_gate_failure(
    current: Combatant,
    intent: PlayerIntent,
    *,
    is_bonus_action: bool,
    is_reaction_cast: bool,
) -> CombatEvent | None:
    """The action-economy budget gate for ``_resolve_player_intent``: returns
    the rejection event to emit (turn-keeping), or ``None`` when the intent
    may proceed to budget consumption. Raises ``IntentRejectedError`` for
    the cases with no typed event surface today: a non-cast, non-attack
    Action-costed intent with no Action left, and the FIRST swing of an
    Attack action with no Action left (this restores the pre-C14
    hard Action gate so a turn-keeping Action intent, e.g. Dash or
    Disengage, cannot be chained into a free attack sequence).

    ``attack`` gets its own branch (SRD §Extra Attack): an exhausted
    ``attacks_remaining`` is always a turn-KEEPING ``AttackFailed`` —
    unlike every other Action-costed intent, a later same-Action swing
    owes no further Action spend, so its rejection must not look like a
    fresh "no Action" failure. But the FIRST swing (``attack_action_engaged``
    False) still owes the Action itself, exactly like every other
    Action-costed intent.

    ``"pass"`` is exempt from every branch below —
    it was never an Action ("I'm done" needs no budget) and it must ALWAYS
    be accepted and end the turn. Without this exemption, every turn-
    keeping intent (attack/move/cast_spell/drop_concentration/dash/...)
    that leaves ``action_available`` False with nothing left to spend it on
    (e.g. after a multi-attack actor's swings, or after a plain Dash) has
    no way to end the turn: the generic ``not current.action_available``
    branch below would hard-reject ``pass`` itself, deadlocking the turn.

    SRD 5.2 Action Surge (C20): with the base Action spent, an unspent extra
    action admits any Action-costed intent but a Magic action, and an attack
    whose Attack action's swings are spent takes another Attack action on it
    (``_consume_attack_budget``).
    """
    if intent.intent_type == "pass":
        return None
    unpaid = CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="no_action_economy"
    )
    if is_bonus_action:
        return None if current.bonus_action_available else unpaid
    if is_reaction_cast:
        return None if current.reaction_available else unpaid
    intent_type = _economy_intent_type(intent)
    extra_action = _extra_action_funds(current, intent_type)
    if intent_type == "attack":
        if current.attacks_remaining <= 0 and not extra_action:
            if _replaces_an_attack(intent) is not None:
                return CastFailed(
                    actor_id=current.entity_id, spell_id="", reason="no_action_economy"
                )
            if intent.intent_type in _UNARMED_OPTIONS:
                raise IntentRejectedError(
                    "no_action_economy",
                    f"actor_id={current.entity_id!r} has no attack remaining this turn",
                )
            return AttackFailed(
                actor_id=current.entity_id,
                target_id=intent.target_id,
                reason="no_action_economy",
            )
        # SRD §Action Economy — the FIRST swing of the Attack action still
        # owes the hard Action requirement (a turn-keeping
        # Action intent — Dash, Disengage — must not let a same-turn attack
        # sequence resolve for free). Subsequent swings this Action
        # (``attack_action_engaged`` True) skip this: the Action was
        # already paid for, or soft-consumed, by the first swing.
        if not current.attack_action_engaged and not current.action_available and not extra_action:
            if _replaces_an_attack(intent) is not None:
                return CastFailed(
                    actor_id=current.entity_id, spell_id="", reason="no_action_economy"
                )
            raise IntentRejectedError(
                "no_action_economy",
                f"actor_id={current.entity_id!r} has no Action remaining this turn",
            )
        return None
    if not current.action_available and not extra_action:
        if intent.intent_type == "cast_spell":
            return unpaid
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={current.entity_id!r} has no Action remaining this turn",
        )
    return None


def _second_replacement_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``CastFailed(reason="no_action_economy")`` for a Breath Weapon exhalation, or
    a second flask of the same kind, in an Attack action that already holds one: SRD
    5.2, "you can replace one of your attacks with an exhalation". One that starts
    a new Attack action (none under way, or its attacks spent and an Action
    Surge extra action left) passes. ``None`` otherwise."""
    replacing = _replaces_an_attack(intent)
    same_action = current.attack_action_engaged and current.attacks_remaining > 0
    if same_action and replacing in live.attacks_replaced.get(current.entity_id, ()):
        return CastFailed(actor_id=current.entity_id, spell_id="", reason="no_action_economy")
    return None


def _feature_activity_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """A feature activity's own refusal, before anything is spent: a Font of
    Magic slot level the Creating Spell Slots table or the Sorcerer level does
    not allow, a slot to convert that the sorcerer lacks or a conversion with no
    Sorcery Point to regain, and a Lay on Hands Remove Poison on a creature that
    is not Poisoned. ``None`` otherwise."""
    selected = (intent.feature_id, intent.activity_id)
    reason: CastFailedReason | None = None
    if selected == _FONT_OF_MAGIC_CREATE:
        if _font_of_magic_slot_cost(current, intent.slot_level) is None:
            reason = "invalid_slot_level"
    elif selected == _FONT_OF_MAGIC_CONVERT:
        if intent.slot_level is None or not _slot_available(
            live, current.entity_id, intent.slot_level
        ):
            reason = "no_slot"
        elif _feature_use_spent(live, current.entity_id, _FONT_OF_MAGIC) == 0:
            reason = "nothing_to_regain"
    elif intent.feature_id == _STUNNING_STRIKE[0]:
        reason = _stunning_strike_failure(live, current, intent.target_id)
    elif intent.feature_id == _OPEN_HAND:
        if current.open_hand_on != intent.target_id:
            reason = "no_qualifying_hit"
    elif intent.feature_id == _SACRED_WEAPON[0]:
        reason = _sacred_weapon_failure(current, intent.weapon_id)
    elif intent.feature_id == _STEADY_AIM[0]:
        if _moved_this_turn(live, current.entity_id):
            reason = "already_moved"
    elif selected == _LAY_ON_HANDS_REMOVE_POISON:
        # ``_feature_target_failure`` already refused a missing or dead target.
        target = _find_combatant(live, intent.target_id) if intent.target_id else None
        if target is not None and "poisoned" not in active_condition_names(target.conditions):
            reason = "target_invalid"
    if reason is None:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason=reason)


def _stunning_strike_failure(
    live: _LiveCombat, current: Combatant, target_id: str | None
) -> Literal["no_action_economy", "no_qualifying_hit"] | None:
    """SRD 5.2 Stunning Strike: "Once per turn when you hit a creature with a
    Monk weapon or an Unarmed Strike". The hit is one of the last attack's."""
    if current.stunning_strike_used_this_turn:
        return "no_action_economy"
    if not any(
        hit.target_id == target_id
        and hit.weapon_id is not None
        and is_monk_weapon(get_lib_loader().get_weapon(hit.weapon_id))
        for hit in _last_hits(live, current.entity_id)
    ):
        return "no_qualifying_hit"
    return None


def _sacred_weapon_failure(
    current: Combatant, weapon_id: str | None
) -> Literal["invalid_weapon", "no_attack_action"] | None:
    """SRD 5.2 Sacred Weapon: "When you take the Attack action, you can expend
    one use of your Channel Divinity to imbue one Melee weapon that you are
    holding". The Attack action must be under way or still to be had."""
    weapon = get_lib_loader().get_weapon(weapon_id) if weapon_id else None
    if (
        weapon is None
        or weapon.slug == _UNARMED_STRIKE
        or not weapon.weapon_category.endswith("_melee")
        or (current.equipment and weapon.slug not in current.equipment)
    ):
        return "invalid_weapon"
    under_way = current.attack_action_engaged and current.attacks_remaining > 0
    if not (current.action_available or current.extra_actions_remaining or under_way):
        return "no_attack_action"
    return None


def _feature_damage_type_failure(
    current: Combatant, intent: PlayerIntent, feature_invocation: _FeatureInvocation | None
) -> CombatEvent | None:
    """``CastFailed(reason="invalid_damage_type")`` when ``intent.damage_type``
    is not a type the feature activity offers, or not the user's Draconic
    Ancestry for Breath Weapon. ``None`` otherwise."""
    if _feature_damage_type(current, intent, feature_invocation) is not False:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason="invalid_damage_type")


def _intent_economy_failure(
    current: Combatant, intent: PlayerIntent, cost: _ActionCost, funding: AttackFunding
) -> CombatEvent | None:
    """The action-economy gate for ``intent`` paid as ``funding``: the
    turn-keeping rejection to emit, or ``None``. The Light extra attack and a
    Flurry strike were admitted by ``_classify_attack_funding``; the Bonus
    Unarmed Strike and a construct's repeat need the Bonus Action; every
    other intent goes through ``_action_economy_gate_failure`` (which may
    raise)."""
    if funding in ("martial_arts_bonus", "construct_bonus") and not current.bonus_action_available:
        return AttackFailed(
            actor_id=current.entity_id, target_id=intent.target_id, reason="no_action_economy"
        )
    if cost.is_free_action or funding != "action":
        return None
    return _action_economy_gate_failure(
        current,
        intent,
        is_bonus_action=cost.is_bonus_action,
        is_reaction_cast=cost.is_reaction_cast,
    )


def _action_surge_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``CastFailed(reason="no_action_economy")`` for a second Action Surge on
    one turn — SRD 5.2: "Starting at level 17, you can use it twice before a
    rest but only once on a turn." — ``None`` otherwise. One of the
    ``pre_resolution_gates``, so nothing is spent."""
    if intent.feature_id != _ACTION_SURGE or not current.action_surge_used_this_turn:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id="", reason="no_action_economy")


def _spell_choice_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """The refusal for a cast, by the caster or from an item, that chooses what the spell
    doesn't offer: ``invalid_damage_type`` (``damage_choices``, and an item without its
    ``resistance_choices``), ``unsupported_activity`` (``cast_options``). One of the
    ``pre_resolution_gates``: nothing is spent."""
    refused = CastFailed(
        actor_id=current.entity_id, spell_id=intent.spell_id or "", reason="invalid_damage_type"
    )
    resistances = _resistances_offered(intent)
    if resistances and intent.damage_type not in resistances:
        return refused
    spell = _spell_cast_by(intent) or _spell_from_item(intent)
    if spell is None:
        return None
    offered = damage_choices(spell)
    if offered and intent.damage_type is not None and intent.damage_type not in offered:
        return refused
    if intent.spell_option_id is not None and intent.spell_option_id not in {
        option.id for option in cast_options(spell)
    }:
        return refused.model_copy(update={"reason": "unsupported_activity"})
    return None


def _has_prepared(live: _LiveCombat, caster: Combatant, spell: Spell, slot_level: int) -> bool:
    """Whether ``caster``'s own spellcasting may cast ``spell`` at ``slot_level``: always
    without ``PartyMemberSpec.spells_prepared``; else a cantrip or a listed spell
    (``can_cast_prepared``), or a cast that takes no slot (``_slotless_cast_available``).
    With a slot even a spell in ``slotless_casts`` must be listed: SRD 5.2 Gift of the
    Depths gives one cast "without expending a spell slot" and prepares nothing."""
    prepared = live.spells_prepared_by_entity.get(caster.entity_id)
    return (
        prepared is None
        or can_cast_prepared(spell, prepared)
        or _slotless_cast_available(live, caster, spell, slot_level)
    )


def _uncastable_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a cast its caster can't make, or ``None``:
    ``ritual_in_combat`` for a Ritual, which takes 10 minutes longer,
    ``spell_not_prepared`` for a cast or a readied spell the caster hasn't
    prepared (``_has_prepared``), and
    ``no_slot`` for a leveled spell nothing can pay for (``_cast_payable``) or a
    cantrip asked for at a slot level (a caller bug, never silently demoted). One of
    ``_resolve_player_intent``'s ``pre_resolution_gates``, so it comes before a
    readied Counterspell can be drawn by a cast that was never going to
    resolve, and nothing is spent. ``slot_spent_this_turn`` where only an earlier cast of
    the turn is in the way."""
    request = _cast_or_item_request(intent)  # a readied spell too
    spell = _spell_cast_by(request) if request is not None else None
    if spell is None:
        return None
    slot_level = _asked_level(intent, spell)
    casts = intent.intent_type == "cast_spell"
    if casts and intent.as_ritual:
        reason: CastFailedReason = "ritual_in_combat"
    elif not _has_prepared(live, current, spell, slot_level):
        reason = "spell_not_prepared"
    elif not casts:
        return None  # a readied spell is paid for when it is released
    elif (
        slot_level != 0 if spell.level == 0 else not _cast_payable(live, current, spell, slot_level)
    ):
        held = slot_level >= spell.level > 0 and _slot_available(
            live, current.entity_id, slot_level
        )
        reason = "slot_spent_this_turn" if held else "no_slot"
    else:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=intent.spell_id, reason=reason)


def _no_attack_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``AttackFailed(reason="no_attack")`` for an ``attack`` that would roll
    nothing: it names no weapon, a weapon the dataset does not hold, or one with
    no damage of its own (Flame Tongue is an enchantment on "any Melee weapon"
    the dataset names no base for). ``None`` otherwise, and for an attack with a
    stat-block action or a construct, which have gates of their own. One of
    ``_resolve_player_intent``'s ``pre_resolution_gates``: nothing is spent."""
    if intent.intent_type != "attack" or intent.stat_block_action_id or intent.spell_id:
        return None
    resolved = _resolve_intent_activities(intent, None, current)
    weapon = resolved.fetched_weapon
    if weapon is not None and any(
        isinstance(a, AttackActivity)
        and (a.damage.parts or (a.damage.include_base and weapon.damage_parts))
        for a in resolved.activities
    ):
        return None
    _LOGGER.warning("intent_attack_unresolvable slug=%s", intent.weapon_id)
    return AttackFailed(actor_id=current.entity_id, target_id=intent.target_id, reason="no_attack")


def _unknown_content_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    """``CastFailed(reason="unknown_content")`` for a cast, a readied spell or
    an item use that names content the loaded dataset does not hold: the
    ``spell_id``, the ``item_id``, the ``activity_id`` a cast or an item use
    selects, or
    the spell a ``cast`` activity it resolves points at (the Rod of Alertness'
    Detect Evil and Good). ``None`` otherwise. One of
    ``_resolve_player_intent``'s ``pre_resolution_gates``: nothing is spent."""
    request = _cast_or_item_request(intent)
    if request is None:
        return None
    loader = get_lib_loader()
    casts_spell = request.intent_type == "cast_spell"
    named = (
        loader.get_spell(request.spell_id or "")
        if casts_spell
        else loader.get_item(request.item_id or "")
    )
    if named is not None:
        activities = _resolve_intent_activities(request, None, current).activities
        book = _build_cast_spell_book(activities)
        selected = not request.activity_id or bool(activities)
        if selected and all(
            a.spell.uuid in book for a in activities if isinstance(a, CastActivity)
        ):
            return None
    _LOGGER.warning(
        "intent_content_unknown slug=%s", request.spell_id if casts_spell else request.item_id
    )
    return CastFailed(
        actor_id=current.entity_id,
        spell_id=(request.spell_id or "") if casts_spell else "",
        reason="unknown_content",
    )


def _unresolvable_formula_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """The refusal for a cast, a readied spell or an item use whose formulas
    the engine cannot evaluate (``activities/preflight.py``), or ``None``.

    ``no_spellcasting`` for a spell that adds the caster's spellcasting ability
    modifier (Cure Wounds) when nothing gives the caster one: no entry in
    ``spell_abilities`` (a feat's or a species' spell) and no class of its own
    with Spellcasting. ``unsupported_activity`` for a formula the engine
    evaluates for nobody, and for a spell whose attack is a weapon's
    (``_swings_a_weapon``). One of ``_resolve_player_intent``'s
    ``pre_resolution_gates``: nothing is spent. A readied spell is refused when
    it is readied (SRD 5.2 Ready: "you cast it as normal")."""
    request = _cast_or_item_request(intent)
    if request is None:
        return None
    casts_spell = request.intent_type == "cast_spell"
    resolved = _resolve_intent_activities(request, None, current)
    spell = resolved.cast_spell
    # Only an active effect can give a bonus that the engine can't read.
    payload = _build_hydration_payload(live) if any(live.active_effects.values()) else {}
    error = _formula_error(
        lambda: build_activity_context(
            current,
            [],
            **_scratch_context_args(),
            slot_level=intent.slot_level,
            base_spell_level=spell.level if spell is not None else None,
            spellcasting_ability=resolved.spellcasting_ability,
            concentration=False,
            source_passive_effects=resolved.source_passive_effects,
            spell_book=_build_cast_spell_book(resolved.activities),
            passive_damage_modifiers=payload.get("passive_damage_modifiers", {}),
            save_modifiers=payload.get("save_modifiers", {}),
            scale_values=_scale_values_of(current),
            class_levels=_class_levels(current),
            cast_level_override=_item_cast_level_override(intent),
            activities_state_own_dc=not casts_spell,
            item_user_abilities=resolved.item_user_abilities,
            item_spell_modifier=resolved.item_spell_modifier,
            item_uses_remaining=_item_uses_remaining(live, current.entity_id, intent),
        ),
        resolved.activities,
    )
    if error is None and casts_spell and any(map(_swings_a_weapon, resolved.activities)):
        error = ValueError("the spell's attack is made with a weapon, which a cast does not name")
    if error is None:
        return None
    _LOGGER.warning(
        "activity_formula_unresolvable slug=%s error=%s",
        intent.spell_id if casts_spell else intent.item_id,
        error,
    )
    no_ability = casts_spell and isinstance(error, MissingSpellcastingAbilityError)
    return CastFailed(
        actor_id=current.entity_id,
        spell_id=(intent.spell_id or "") if casts_spell else "",
        reason="no_spellcasting" if no_ability else "unsupported_activity",
    )


def _unreadable_bonus_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """``AttackFailed(reason="no_attack")`` for an ``attack`` to which an active effect
    gives a bonus the engine can't read, ``None`` otherwise. A creature's own attack is
    refused for it too (``_monster_act_refused``). One of ``_resolve_player_intent``'s
    ``pre_resolution_gates``: nothing is spent."""
    if intent.intent_type != "attack" or not any(live.active_effects.values()):
        return None
    resolved = _resolve_intent_activities(
        intent, None, current, stat_block_slug=_current_stat_block_slug(live, current.entity_id)
    )
    weapon = _enchanted_weapon(live, current, resolved.fetched_weapon)
    error = _formula_error(
        lambda: build_activity_context(
            current,
            [],
            **_scratch_context_args(),
            **_NO_SPELL,
            stat_block_magnitudes=(
                _own_attack_magnitudes_of(live, current) if intent.stat_block_action_id else None
            ),
            **_pc_attack_context_kwargs(
                live,
                current,
                [],
                base_weapon=resolved.fetched_weapon,
                weapon=weapon,
                payload=_build_hydration_payload(live),
            ),
        ),
        resolved.activities,
        weapon,
    )
    if error is None:
        return None
    _LOGGER.warning("intent_attack_unresolvable slug=%s error=%s", intent.weapon_id, error)
    return AttackFailed(actor_id=current.entity_id, target_id=intent.target_id, reason="no_attack")


def _reject_ready_that_never_fires(intent: PlayerIntent) -> None:
    """Refuse to arm for ``"cast_spell"`` what no cast would ever fire. SRD 5.2
    Counterspell alone is "a Reaction, which you take when you see a creature within 60
    feet of yourself casting a spell"."""
    if (
        intent.intent_type == "ready"
        and intent.reaction_trigger == "cast_spell"
        and intent.spell_id != "counterspell"
    ):
        raise IntentRejectedError(
            "trigger_invalid",
            f"spell_id={intent.spell_id!r}: only counterspell can be readied for 'cast_spell'",
        )


def _split_rider(intent: PlayerIntent) -> tuple[PlayerIntent, str | None]:
    """``intent`` without the feature riding it, and that feature."""
    if (intent.intent_type, intent.feature_id) not in _RIDERS:
        return intent, None
    return intent.model_copy(update={"feature_id": None}), intent.feature_id


def _rider_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, rider: str | None
) -> CombatEvent | None:
    """Why the feature riding ``intent`` can't, before anything is spent."""
    if rider == _QUICKENED_SPELL:
        return _quickened_failure(live, current, intent)
    if rider != _RECKLESS_ATTACK:
        return None
    reason: Literal["feature_not_granted", "not_first_attack"]
    if rider not in _granted_feature_slugs(current):
        reason = "feature_not_granted"
    elif _attacked_this_turn(live, current.entity_id):
        reason = "not_first_attack"
    else:
        return None
    return AttackFailed(actor_id=current.entity_id, target_id=intent.target_id, reason=reason)


def _brutal_strike_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, rider: str | None
) -> CombatEvent | None:
    if intent.intent_type != "attack" or not intent.brutal_strike:
        return None
    reckless = current.reckless or rider == _RECKLESS_ATTACK
    reason = brutal_strike_refusal(live, current, intent, reckless=reckless)
    weapon = get_lib_loader().get_weapon(intent.weapon_id or "")
    if reason is None and weapon is not None and not can_take_strength(weapon):
        reason = "no_strength_attack"
    if reason is None:
        return None
    return AttackFailed(actor_id=current.entity_id, target_id=intent.target_id, reason=reason)


def _quickened_failure(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent
) -> CombatEvent | None:
    """SRD 5.2 Quickened Spell: "When you cast a spell that has a casting time of
    an action, you can spend 2 Sorcery Points to change the casting time to a
    Bonus Action for this casting." """
    spell = get_lib_loader().get_spell(intent.spell_id or "")
    font = get_lib_loader().get_feature(_FONT_OF_MAGIC)
    cap = _feature_use_cap(font, _uses_roll_data(current, _scale_values_of(current)))
    reason: CastFailedReason
    if _QUICKENED_SPELL not in _granted_feature_slugs(current):
        reason = "feature_not_granted"
    elif spell is None:
        return None  # ``_unknown_content_failure`` refuses it
    elif spell.casting_time.unit != CastingTimeUnit.ACTION:
        reason = "not_an_action_spell"
    elif current.cast_leveled_spell_this_turn:
        reason = "leveled_spell_cast"
    elif not _feature_spend_fits_cap(
        live, current.entity_id, _FONT_OF_MAGIC, cap=cap, cost=_QUICKENED_COST
    ):
        reason = "no_uses_remaining"
    else:
        return None
    return CastFailed(actor_id=current.entity_id, spell_id=intent.spell_id or "", reason=reason)


def _after_quickening_failure(current: Combatant, intent: PlayerIntent) -> CombatEvent | None:
    if not current.quickened_this_turn or not _leveled_spell_of(current, intent):
        return None
    return CastFailed(
        actor_id=current.entity_id,
        spell_id=intent.spell_id or "",
        reason="quickened_this_turn",
    )
