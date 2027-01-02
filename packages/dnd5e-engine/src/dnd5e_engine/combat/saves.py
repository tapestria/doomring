"""A save or a check rolled in a fight, and Legendary Resistance."""

from __future__ import annotations

from collections.abc import Sequence

from dnd5e_engine.activities.actor_stats import check_modifier
from dnd5e_engine.activities.d20 import HALFLING_LUCK, AdvantageSources, D20Result, roll_d20_test
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.combat.effect_projection import _save_entry
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import _features_in_force, _find_combatant
from dnd5e_engine.combat.targeting import _condition_check_sources
from dnd5e_engine.events import (
    Ability,
    AdvantageSource,
    CheckRolled,
    LegendaryResistanceUsed,
    SaveCause,
    SaveRolled,
    Stabilized,
)
from dnd5e_engine.rules.conditions import d20_test_penalty
from dnd5e_engine.types.combat import Combatant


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


def _roll_skill_check(
    live: _LiveCombat, current: Combatant, ability: str, skill: str, modifier: int, *, dc: int
) -> bool:
    """One ability check of an action, reported; whether it succeeded."""
    # SRD 5.2 Exhaustion — "the roll is reduced by 2 times your Exhaustion
    # level" on EVERY D20 Test, ability checks included. The grapple SAVE
    # already threads this (mirroring ``_run_end_of_turn_saves``); the
    # escape check must too.
    modifier += d20_test_penalty(current.conditions)
    lucky = HALFLING_LUCK in _features_in_force(live, current)
    roll = roll_d20_test(live.rng, modifier, _condition_check_sources(live, current), lucky=lucky)
    succeeded = roll.total >= dc
    _emit(
        live,
        CheckRolled(
            actor_id=current.entity_id,
            ability=ability,
            skill=skill,
            dc=dc,
            roll_total=roll.total,
            succeeded=succeeded,
            advantage=roll.mode,
            natural=roll.kept,
            modifier=roll.modifier,
            sources=list(roll.sources),
            causes=list(roll.causes),
            dice=list(roll.dice),
        ),
    )
    return succeeded


def _try_to_stabilize(live: _LiveCombat, current: Combatant, fallen_id: str) -> None:
    """The check of ``_help_stabilizes``."""
    medicine = check_modifier(current, "wis", "medicine").total
    if _roll_skill_check(live, current, "wis", "medicine", medicine, dc=10):
        _emit(live, Stabilized(target_id=fallen_id))
