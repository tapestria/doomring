"""The life of an effect, a condition, a hold, a grapple and a Concentration."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Final, Literal, cast

from dnd5e_srd_data.schema.common import SaveActivity
from dnd5e_srd_data.schema.monster import ActionCondition, CreatureSize, MonsterAction
from dnd5e_srd_data.schema.spell import Spell, SpellDurationUnits, SpellEnding

from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.effects import (
    effect_id_from_name,
    hides_until_it_acts,
    is_condition_immune,
    is_duplicate,
    opens_to_attack,
    spoils_next_attack,
)
from dnd5e_engine.activities.save import deal_failed_save_damage, spell_save_dc
from dnd5e_engine.combat.brutal_strike import STAGGERED, SUNDERED
from dnd5e_engine.combat.effect_projection import (
    _avoided_with_advantage,
    _build_hydration_payload,
    _hp_max_raise,
    _is_warded,
)
from dnd5e_engine.combat.event_folding import _emit, _known_effect, _resolution_emitter
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import (
    _TURNED_EFFECT_ID,
    _clamp_movement_budget,
    _current_movement_cap,
    _fell,
    _find_combatant,
    _has_persistent_rage,
    _Hold,
    _hp_max_for,
    _origin_entity,
    _rage_effect,
    _refit_movement,
    _remove_from_roster,
    _size_of,
    _stat_block_athletics,
    _update_combatant,
    _ways_out,
)
from dnd5e_engine.combat.saves import _roll_plain_save
from dnd5e_engine.combat.targeting import (
    _condition_source_entity,
    _covered_cells,
    _is_enemy,
    _monster_attack_range_ft,
)
from dnd5e_engine.events import (
    ActionOutcomeText,
    AttackRolled,
    CombatantLeft,
    CombatantLeftReason,
    CombatEvent,
    ConcentrationCheck,
    ConcentrationDropped,
    ConditionApplied,
    ConditionRemoved,
    ConditionType,
    DamageApplied,
    Death,
    EffectApplied,
    EffectExpired,
    EffectExpiryReason,
    SaveRolled,
    SpellCast,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import Condition, active_condition_names, is_condition_active
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectDuration, EffectSource

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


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
    from dnd5e_engine.combat.conjurations import _end_wild_shape  # cycle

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
    from dnd5e_engine.combat.conjurations import _revert_transform_on_expiry  # cycle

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
    from dnd5e_engine.combat.reactions import _damage_reaction  # cycle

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


def _own_way_out(live: _LiveCombat, held: Combatant, spell_id: str | None = None) -> _Hold | None:
    """What ``escape_grapple`` tries: the first of ``held``'s holds that it can end, or the
    first by the ``spell_id`` that the intent names."""
    return next(
        (
            hold
            for hold in _ways_out(live, held)
            if hold.way.by_itself and spell_id in (None, hold.way.spell_id)
        ),
        None,
    )


def _way_out_for_another(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> _Hold | None:
    """What ``actor_id``'s Help frees a creature within 5 feet from, one that isn't its
    enemy: SRD 5.2 Sleep, "someone within 5 feet of it takes an action to shake it out of
    the spell's effect". With several, the one that ``intent.spell_id`` names."""
    target = _find_combatant(live, intent.target_id or "")
    if (
        target is None
        or target.entity_id == actor_id
        or _is_enemy(live, actor_id, target.entity_id)
    ):
        return None
    return next(
        (
            hold
            for hold in _ways_out(live, target)
            if hold.way.by_others and intent.spell_id in (None, hold.way.spell_id)
        ),
        None,
    )


def _apply_concentration_anchor(
    live: _LiveCombat, caster: Combatant, spell: Spell | None, pre_event_count: int
) -> None:
    """Anchor a concentration spell whose resolution applied no concentration
    effect (a summon, a construct, a save every target passed) on its caster.

    Concentration begins only from an applied concentration effect, yet SRD 5.2
    holds for every such spell: "You lose Concentration on an effect the moment
    you start casting a spell that requires Concentration". The anchor carries
    no changes and no duration of its own, so C13 governs it like any other
    concentration effect: one at a time, the damage CON save, Incapacitated and
    death, the spell's maximum duration and the drop intent. C13 keeps an
    identical chain entry across resolutions, so a recast of the same spell
    first ends the running one — otherwise its dependents would outlive it."""
    if spell is None or not spell.concentration:
        return
    if any(_begins_concentration(ev) for ev in live.event_log[pre_event_count:]):
        return
    if _saved_off(live, spell, pre_event_count):
        # The caster's earlier concentration ended as the cast began.
        _drop_concentration(live, caster.entity_id)
        return
    if _anchor_identity(spell.slug, caster.entity_id) in live.concentration_chain.get(
        caster.entity_id, []
    ):
        _drop_concentration(live, caster.entity_id)
    _emit_anchor(live, caster.entity_id, spell)


def _saved_off(live: _LiveCombat, spell: Spell, pre_event_count: int) -> bool:
    """SRD 5.2 Phantasmal Killer: "On a successful save, the target takes half as much
    damage, and the spell ends." """
    if spell.ending is None or not spell.ending.first_success_ends_spell:
        return False
    return any(
        isinstance(ev, SaveRolled) and ev.source_id == spell.slug and ev.succeeded
        for ev in live.event_log[pre_event_count:]
    )


#: SRD 5.2 §Duration — "a round represents about 6 seconds in the game world".
#: The conversion factor for ``ActiveEffectDuration.seconds`` -> rounds.
_SECONDS_PER_ROUND = 6


def _concentration_max_rounds(spell: Spell | None) -> int | None:
    """SRD 5.2 §Concentration maximum duration, in rounds (6 s each, SRD
    §Duration). ``None`` = no engine-tracked cap: non-concentration spells,
    the monster/no-spell paths, and non-metric durations (instantaneous /
    until-dispelled / until-destroyed / permanent / special)."""
    if spell is None or not spell.concentration:
        return None
    duration = spell.duration
    if duration.value is None:
        return None
    per_unit = {
        SpellDurationUnits.ROUND: 1,
        SpellDurationUnits.MINUTE: 10,
        SpellDurationUnits.HOUR: 600,
        SpellDurationUnits.DAY: 14400,
    }.get(duration.units)
    if per_unit is None:
        return None
    return duration.value * per_unit


def _remove_condition(live: _LiveCombat, target_id: str, condition: ConditionType) -> None:
    """End ``condition`` on ``target_id``, and unlink it from any effect that
    imposed it, so that effect's later end does not remove it again."""
    _emit(live, ConditionRemoved(target_id=target_id, condition=condition))
    for identity, conditions in live.conditions_by_effect.items():
        if identity[0] == target_id and condition in conditions:
            live.conditions_by_effect[identity] = [c for c in conditions if c != condition]
