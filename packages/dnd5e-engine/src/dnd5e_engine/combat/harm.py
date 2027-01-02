"""What damage and healing do to a creature."""

from __future__ import annotations

from typing import Any, Final

from dnd5e_srd_data.schema.spell import SpellEnding

from dnd5e_engine.activities.apply import apply_damage
from dnd5e_engine.activities.build_context import build_activity_context
from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.combat.conjurations import _end_polymorph_on_depletion, _end_wild_shape
from dnd5e_engine.combat.context import _NO_SPELL
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import (
    _ENDS_ON_DAMAGE_FLAG,
    _death_ward_on,
    _drop_concentration,
    _end_hold,
    _end_turning_by,
    _expire_effect,
    _is_own_unconscious_entry,
    _leave_roster,
    _release_grapple_victims_of,
    _repeat_save,
)
from dnd5e_engine.combat.event_folding import _dropping_to_zero_hp, _emit, _publish
from dnd5e_engine.combat.live_state import _LiveCombat, _OpenHit
from dnd5e_engine.combat.names import _HUNTERS_MARK
from dnd5e_engine.combat.roster import (
    _class_levels,
    _endings_of,
    _feature_use_spent,
    _feature_uses_left,
    _features_in_force,
    _find_combatant,
    _hp_max_for,
    _increment_feature_use,
    _makes_death_saves,
    _rage_effect,
    _target_kind_for,
    _update_combatant,
)
from dnd5e_engine.combat.saves import (
    _consume_armed_legendary_resistance,
    _emit_legendary_resistance_used,
    _roll_save_d20,
)
from dnd5e_engine.combat.targeting import _allied_ids, _marked_by
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    ConcentrationCheck,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    DamageType,
    Death,
    HealingApplied,
    HeldOn,
    KnockedOut,
    SaveRolled,
    TempHpApplied,
    Unconscious,
)
from dnd5e_engine.outcome import DeathRecord, KnockOutRecord
from dnd5e_engine.rules.conditions import active_condition_names
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.conditions import ActiveCondition

_ELDRITCH_MIND: Final = "eldritch-mind"
_RELENTLESS_ENDURANCE: Final = "relentless-endurance"
_RELENTLESS_RAGE: Final = "relentless-rage"
_RELENTLESS_HUNTER: Final = "relentless-hunter"


def _emit_apply_damage(live: _LiveCombat, event: DamageApplied, *, dealer_id: str | None) -> None:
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
    dealer_id: str | None,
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


def _deal_plain_damage(
    live: _LiveCombat, target: Combatant, amount: int, damage_type: DamageType, *, source_id: str
) -> None:
    """Damage that no attack, spell or activity deals."""
    payload = _build_hydration_payload(live)
    apply_damage(
        target,
        {damage_type: amount},
        build_activity_context(
            target,
            [target],
            rng=live.rng,
            event_emitter=lambda event: _emit(live, event),
            **_NO_SPELL,
            passive_damage_modifiers=payload["passive_damage_modifiers"],
            save_modifiers=payload["save_modifiers"],
            undead_fortitude_holds=live.undead_fortitude_holds,
        ),
        source_id=source_id,
    )
