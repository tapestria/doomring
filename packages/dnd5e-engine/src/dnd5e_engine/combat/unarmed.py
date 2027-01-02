"""Grapple, Shove, and the ways out of a hold."""

from __future__ import annotations

import logging
from typing import Literal

from dnd5e_engine.activities.actor_stats import check_modifier, proficiency_bonus_of, save_modifier
from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.combat.aiming import _help_stabilizes, _martial_arts_active
from dnd5e_engine.combat.economy import _attack_action_is_spent, _bonus_unarmed_strike_open
from dnd5e_engine.combat.effects import (
    _emit_condition_applied,
    _end_grapple,
    _end_hold,
    _expire_effect,
    _held_by,
    _impose_grapple,
    _own_way_out,
    _repeat_save,
    _way_out_for_another,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import IntentRejectedError, PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.names import _UNARMED_STRIKE
from dnd5e_engine.combat.pushes import push_combatant
from dnd5e_engine.combat.roster import (
    BURNING,
    _current_actor,
    _escapable_grapple,
    _find_combatant,
    _flames_on,
    _Hold,
    _update_combatant,
)
from dnd5e_engine.combat.saves import _roll_plain_save, _roll_skill_check
from dnd5e_engine.combat.turn import _end_action, _keep_turn
from dnd5e_engine.events import Ability, IntentSubmitted, SaveRolled
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import AUTO_FAIL_STR_DEX, active_condition_names
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.types.combat import Combatant

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


# ── Unarmed Strike: the Grapple option + escape ─────────────────────────────
#
# SRD 5.2 (Unarmed Strike, "Grapple"): "The target must succeed on a Strength
# or Dexterity saving throw (it chooses which), or it has the Grappled
# condition. The DC for the saving throw and any escape attempts equals 8
# plus your Strength modifier and Proficiency Bonus."
#
# A deterministic-choice policy, since the engine has no player-facing
# choice prompt: the target saves with whichever of STR/DEX
# has the higher save modifier (tie -> STR); the escaper picks Athletics vs
# Acrobatics by higher check modifier (tie -> Athletics/STR).
#
# Out of scope (BACKLOG.md): the size gate ("a creature can grapple
# no more than one size larger than itself"), the free-hand gate (SRD
# requires "a hand free") and dragging a grappled creature along: a grappler
# that moves out of range lets go (``_end_stretched_grapples``).


def _unarmed_option_dc(attacker: Combatant) -> int:
    """SRD 5.2 Unarmed Strike — Grapple / Shove: "The DC ... equals 8 plus
    your Strength modifier and Proficiency Bonus." Shared by both options.
    Martial Arts (Dexterous Attacks):
    "you can use your Dexterity modifier instead of your Strength modifier
    to determine the save DC"."""
    ability_mod = ability_modifier(attacker.strength)
    if _martial_arts_active(attacker):
        ability_mod = max(ability_mod, ability_modifier(attacker.dexterity))
    return 8 + ability_mod + proficiency_bonus_of(attacker)


def _resolve_grapple_save_ability(target: Combatant) -> Ability:
    """The target saves with whichever of STR/DEX has
    the higher save modifier (tie -> STR)."""
    str_total = save_modifier(target, "str").total
    dex_total = save_modifier(target, "dex").total
    return "str" if str_total >= dex_total else "dex"


def _roll_unarmed_option_save(
    live: _LiveCombat,
    attacker: Combatant,
    target: Combatant,
    option: Literal["grapple", "shove"],
) -> SaveRolled:
    """SRD 5.2 Unarmed Strike, Grapple/Shove: the save both options make against
    ``_unarmed_option_dc(attacker)``. A deterministic-choice policy, since the
    engine has no player-facing choice prompt: the target saves with
    whichever of STR/DEX has the higher save modifier (tie -> STR), via
    ``_resolve_grapple_save_ability``."""
    failing = {c.condition for c in target.conditions} & AUTO_FAIL_STR_DEX
    return _roll_plain_save(
        live,
        target,
        _resolve_grapple_save_ability(target),
        _unarmed_option_dc(attacker),
        auto_fail_causes=sorted(condition.capitalize() for condition in failing),
        source_entity_id=attacker.entity_id,
        source_id=f"contest:{option}",
        cause="contest",
    )


def _after_unarmed_option(live: _LiveCombat, actor_id: str, intent: PlayerIntent) -> None:
    """What follows a Grapple or a Shove. SRD 5.2 Unarmed Strike: "Whenever you use
    your Unarmed Strike, choose one of the following options", so it was one attack of
    the Attack action, and the turn goes on or ends as after any other."""
    if not _attack_action_is_spent(live, _current_actor(live)) or _bonus_unarmed_strike_open(
        live, actor_id, intent, get_lib_loader().get_weapon(_UNARMED_STRIKE)
    ):
        _keep_turn(live)
        return
    _end_action(live, actor_id, intent)


def _handle_grapple(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Unarmed Strike — Grapple. Rolls the target's save via
    ``_roll_unarmed_option_save`` (shared with ``_handle_shove`` — auto-fail
    conditions + exhaustion penalty come free; no advantage source of its
    own — a plain D20 Test), so Paralyzed/Stunned/Petrified/Unconscious
    targets auto-fail with zero draws. On failure, applies the engine-owned
    Grappled condition with the escape DC + source effect stored on the
    ``ActiveCondition`` (see ``_impose_grapple``) — unless
    the target is immune to it (``is_condition_immune``: the Ghost). The
    attack is already spent (budget consumed by the caller); Grapple
    resolves no other activities (``_after_unarmed_option``)."""
    assert intent.target_id is not None  # narrowed by the range gate above
    target_id = intent.target_id
    target = _find_combatant(live, target_id)
    assert target is not None  # narrowed by the range gate above
    save = _roll_unarmed_option_save(live, attacker, target, "grapple")
    if not save.succeeded:
        if is_condition_immune(target, "grappled"):
            _LOGGER.info(
                "condition_immune_suppressed status=%s target_id=%s", "grappled", target_id
            )
        elif target_id not in _held_by(live, attacker.entity_id, "unarmed-strike"):
            _impose_grapple(
                live,
                attacker.entity_id,
                target,
                source="unarmed-strike",
                statuses=["grappled"],
                escape_dc=save.dc,
                range_ft=attacker.melee_reach_ft,
            )
    _after_unarmed_option(live, attacker.entity_id, intent)


# SRD 5.2 Unarmed Strike, "Shove": "The target must succeed on a Strength or
# Dexterity saving throw (it chooses which), or you either push it 5 feet
# away or cause it to have the Prone condition. The DC for the saving throw
# equals 8 plus your Strength modifier and Proficiency Bonus. This shove is
# possible only if the target is no more than one size larger than you."
#
# Reuses Grapple's save shape byte-for-byte (``_unarmed_option_dc``, the
# higher-of-STR/DEX target save via ``_resolve_grapple_save_ability``, the
# ``_run_end_of_turn_saves``-style auto-fail/exhaustion machinery) — only the
# on-failure OUTCOME differs, per the shover's pre-declared
# ``intent.shove_push`` choice (no player-facing choice prompt exists at
# this seam, so the choice rides the intent).
#
# Out of scope (BACKLOG.md): the size gate ("no more than one size
# larger than you").


def _handle_shove(live: _LiveCombat, attacker: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Unarmed Strike — Shove. Rolls the target's save via the same
    ``_roll_unarmed_option_save`` helper ``_handle_grapple`` uses (auto-fail
    conditions + exhaustion penalty come free; no advantage source of its
    own — a plain D20 Test). On failure: Prone (default; withheld from a
    creature immune to it, ``_emit_condition_applied``) or a 5-ft forced push
    away from the shover, per ``intent.shove_push``. No damage either way.
    The attack is already spent (budget consumed by the caller); Shove
    resolves no other activities (``_after_unarmed_option``)."""
    assert intent.target_id is not None  # narrowed by the range gate above
    target_id = intent.target_id
    target = _find_combatant(live, target_id)
    assert target is not None  # narrowed by the range gate above
    save = _roll_unarmed_option_save(live, attacker, target, "shove")
    if not save.succeeded:
        if intent.shove_push:
            origin_cell = live.actor_zone.get(attacker.entity_id)
            assert origin_cell is not None  # the attacker is on the live grid
            push_combatant(live, target_id, origin_cell=origin_cell, distance_ft=5)
        else:
            _emit_condition_applied(live, target, "prone")
    _after_unarmed_option(live, attacker.entity_id, intent)


def _named_escape(live: _LiveCombat, current: Combatant, intent: PlayerIntent) -> PlayerIntent:
    """An ``escape_grapple`` with the spell it is from in ``spell_id``, which stays empty
    for a grapple, and a ``help`` that puts out the flames on somebody with ``BURNING``
    there; every other intent as it is. Raises
    ``IntentRejectedError("target_invalid")`` for an actor that nothing holds, or not what
    the intent names."""
    if intent.intent_type == "help" and not _help_stabilizes(live, current.entity_id, intent):
        freed = _way_out_for_another(live, current.entity_id, intent)
        if freed is not None and freed.way.spell_id == BURNING:
            return intent.model_copy(update={"spell_id": BURNING})
    if intent.intent_type != "escape_grapple":
        return intent
    hold = _own_way_out(live, current, intent.spell_id)
    if hold is None:
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={current.entity_id!r} is not Grappled by a grapple with an escape DC, nor "
            "held by a spell that an action ends; nothing to escape",
        )
    return intent.model_copy(update={"spell_id": hold.way.spell_id})


def _escape_hold(live: _LiveCombat, monster: Combatant) -> bool:
    """A creature the engine plays spends its action on getting free of the grapple or the
    spell that holds it (``_own_way_out``), if one does. Whether it tried."""
    hold = _own_way_out(live, monster)
    if hold is None or not monster.action_available:
        return False
    _update_combatant(live, monster.entity_id, action_available=False)
    _emit(
        live,
        IntentSubmitted(
            actor_id=monster.entity_id, intent_type="escape_grapple", spell_id=hold.way.spell_id
        ),
    )
    _break_free(live, monster, hold)
    return True


def _break_free(live: _LiveCombat, actor: Combatant, hold: _Hold) -> None:
    """``actor``'s action against ``hold``, on itself or on somebody beside it: the check
    or the save it takes, and the end of the hold on a success. Poisoned, and Frightened
    while its source is in sight, roll the check at Disadvantage
    (``_condition_check_sources``)."""
    way, spell = hold
    if way.spell_id == BURNING:
        if "prone" not in active_condition_names(actor.conditions):
            _emit_condition_applied(live, actor, "prone")
        _put_out_the_flames(live, actor.entity_id)
        return
    if spell is not None and way.ability is not None and way.skill is None:
        _repeat_save(live, *spell)
        return
    if way.ability is not None and way.skill is not None:
        assert way.dc is not None  # every check has one
        modifier = check_modifier(actor, way.ability, way.skill).total
        if not _roll_skill_check(live, actor, way.ability, way.skill, modifier, dc=way.dc):
            return
    if spell is not None:
        _end_hold(live, *spell)
    elif (grapple := _escapable_grapple(actor)) is not None:
        _end_grapple(live, actor.entity_id, grapple.source_effect_id)


def _put_out_the_flames(live: _LiveCombat, burning_id: str) -> None:
    for flames in _flames_on(live, burning_id):
        _expire_effect(live, flames, "freed")
