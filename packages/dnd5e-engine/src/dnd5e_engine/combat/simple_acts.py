"""Acts that resolve no Activity: Dash, Disengage, Hide and the like."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, Literal

from dnd5e_srd_data.schema.item import ArmorCategory

from dnd5e_engine.activities.actor_stats import check_modifier
from dnd5e_engine.combat.economy import action_payment, extra_action_funds
from dnd5e_engine.combat.effects import drop_concentration, emit_condition_applied, emit_expiry
from dnd5e_engine.combat.event_folding import emit_event
from dnd5e_engine.combat.intents import IntentRejectedError, PlayerIntent
from dnd5e_engine.combat.live_state import LiveCombat
from dnd5e_engine.combat.names import CUNNING_ACTION, MONKS_FOCUS, PATIENT_DEFENSE_FREE
from dnd5e_engine.combat.roster import (
    dashed_movement,
    effective_speed,
    feature_slugs_of,
    find_combatant,
    update_combatant,
)
from dnd5e_engine.combat.saves import roll_skill_check
from dnd5e_engine.combat.targeting import allied_ids, combatant_can_see, range_block_ft
from dnd5e_engine.events import (
    CastFailed,
    CastFailedReason,
    ConditionRemoved,
    DashTaken,
    EffectApplied,
    IntentSubmitted,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect, ActiveEffectDuration, EffectSource


def _require_bonus_action_form(
    current: Combatant, action: Literal["Dash", "Disengage", "Hide"]
) -> None:
    """SRD 5.2 Cunning Action (Rogue 2): "On your turn, you can take one of the
    following actions as a Bonus Action: Dash, Disengage, or Hide." Taking
    ``action`` as a Bonus Action needs the feature among the granted ones —
    each class at its own level, so neither a Rogue 1 nor a non-Rogue has it —
    and an unspent Bonus Action; else ``IntentRejectedError("no_action_economy")``.

    Monk's Focus (Monk 2) gives the same Dash and Disengage, never Hide: "You
    can take the Disengage action as a Bonus Action" and "You can take the Dash
    action as a Bonus Action", each without a Focus Point."""
    actor_id = current.entity_id
    granted = feature_slugs_of(current)
    if CUNNING_ACTION not in granted and (action == "Hide" or MONKS_FOCUS not in granted):
        without = "Cunning Action" if action == "Hide" else "Cunning Action or Monk's Focus"
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} cannot {action} as a Bonus Action without {without}",
        )
    if not current.bonus_action_available:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Bonus Action remaining to {action}",
        )


# Cunning Action's activities (Foundry ids) -> the action each takes.
CUNNING_ACTION_ACTIVITIES: Final[Mapping[str, Literal["dash", "disengage", "hide"]]] = {
    "NtS3iThuWWwm8O62": "dash",
    "AeCciDTvw3kS583a": "disengage",
    "NiI5qEhg9TepZxMh": "hide",
}


def cunning_action_intent(current: Combatant, intent: PlayerIntent) -> PlayerIntent | None:
    """A ``use_feature`` of a granted Cunning Action's Dash, Disengage or Hide
    activity, as the ``dash`` / ``disengage`` / ``hide`` intent with
    ``use_bonus_action``: the same handlers, gates and events as those intents,
    each paid with the Bonus Action. ``None`` for
    every other intent, and for a Cunning Action the actor lacks, which the
    ``use_feature`` path refuses. The free Patient Defense is such a Disengage
    too."""
    if intent.intent_type != "use_feature":
        return None
    if intent.feature_id == CUNNING_ACTION:
        action = CUNNING_ACTION_ACTIVITIES.get(intent.activity_id or "")
    elif (intent.feature_id, intent.activity_id) == PATIENT_DEFENSE_FREE:
        action = "disengage"
    else:
        return None
    if action is None or intent.feature_id not in feature_slugs_of(current):
        return None
    return intent.model_copy(
        update={
            "intent_type": action,
            "use_bonus_action": True,
            "feature_id": None,
            "activity_id": None,
        }
    )


def _disengage_as_bonus_action(live: LiveCombat, current: Combatant) -> None:
    """Cunning Action's Disengage: the Bonus Action instead of the Action, with
    the same effect — movement provokes no Opportunity Attacks for the rest of
    the turn."""
    _require_bonus_action_form(current, "Disengage")
    update_combatant(
        live, current.entity_id, bonus_action_available=False, disengaging_this_turn=True
    )
    emit_event(live, IntentSubmitted(actor_id=current.entity_id, intent_type="disengage"))


def handle_dash(live: LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD §Combat — Dash: double the actor's movement budget for this turn.

    Adds ``base_speed`` to ``movement_remaining`` and consumes either the
    Action (default; the Action path pays with the base Action, else an
    Action Surge extra action) or the Bonus Action (Cunning Action, when
    ``intent.use_bonus_action`` is True). Dash does NOT advance the turn.
    Emits ``IntentSubmitted`` then ``DashTaken``.

    Rejections raise ``IntentRejectedError("no_action_economy")``:
      * ``use_bonus_action=True`` without Cunning Action among the granted
        features (``_require_bonus_action_form``)
      * the chosen budget slot is already spent
    """
    actor_id = current.entity_id
    budget_consumed: Literal["action", "bonus_action"]
    if intent.use_bonus_action:
        _require_bonus_action_form(current, "Dash")
        budget_consumed = "bonus_action"
    elif not (current.action_available or extra_action_funds(current, "dash")):
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Action remaining for Dash",
        )
    else:
        budget_consumed = "action"

    # SRD 5.2 Dash adds the creature's (current) Speed; a Speed of 0 "can't increase".
    new_movement = dashed_movement(live, current)
    payment: dict[str, Any] = (
        {"bonus_action_available": False}
        if budget_consumed == "bonus_action"
        else action_payment(current, "dash")
    )
    update_combatant(live, actor_id, **payment, movement_remaining=new_movement)
    live.dashes_this_turn += 1
    emit_event(live, IntentSubmitted(actor_id=actor_id, intent_type="dash"))
    emit_event(
        live,
        DashTaken(
            actor_id=actor_id,
            doubled_movement_remaining=new_movement,
            budget_consumed=budget_consumed,
        ),
    )


def handle_shield(live: LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 Armor: a Shield takes the Utilize action to don or doff. The actor
    keeps the turn. ``PlayerIntent.defenses`` holds what the change makes of the sheet."""
    actor_id, slug, defenses = current.entity_id, intent.item_id or "", intent.defenses
    armor = get_lib_loader().get_armor(slug)
    dons = intent.intent_type == "don_shield"
    if (
        defenses is None
        or armor is None
        or armor.armor_category != ArmorCategory.SHIELD
        or actor_id in live.transforms
        or (current.shield_equipped if dons else slug not in current.equipment)
    ):
        raise IntentRejectedError(
            "shield_unavailable", f"actor_id={actor_id!r} can't {intent.intent_type} {slug!r}"
        )
    payment = action_payment(current, intent.intent_type)
    if not payment:
        raise IntentRejectedError(
            "no_action_economy", f"actor_id={actor_id!r} has no Action remaining for a Shield"
        )
    equipment = [*current.equipment, slug] if dons else list(current.equipment)
    if not dons:
        equipment.remove(slug)
    update_combatant(
        live,
        actor_id,
        **payment,
        equipment=tuple(equipment),
        shield_equipped=dons,
        ac=defenses.ac,
        ac_on_top=defenses.ac_on_top,
        base_speed=defenses.base_speed,
    )
    emit_event(
        live, IntentSubmitted(actor_id=actor_id, intent_type=intent.intent_type, item_id=slug)
    )


def handle_drop_concentration(live: LiveCombat, current: Combatant) -> None:
    """SRD 5.2 §Concentration — "The creator can end Concentration at any
    time (no action required)." (Foundry actor.mjs:1065-1108
    ``endConcentration``: callable at any time, no action-economy gate.)

    Emits ``IntentSubmitted`` then cascades the drop via
    ``drop_concentration``. Touches NO Action / Bonus Action / Reaction /
    movement budget and keeps the actor on turn. Idempotent: a caster with
    no active concentration gets only the ``IntentSubmitted`` marker.
    """
    emit_event(
        live,
        IntentSubmitted(actor_id=current.entity_id, intent_type="drop_concentration"),
    )
    drop_concentration(live, current.entity_id)


def _walled_off_from_enemies(live: LiveCombat, entity_id: str) -> bool:
    """A wall or other solid thing stands between ``entity_id`` and every
    living enemy: Total Cover from each (SRD 5.2 §Point of Origin: "To block a
    line, an obstruction must provide Total Cover"). False with no enemy left
    to be behind cover from."""
    cell = live.actor_zone.get(entity_id)
    if cell is None:
        return False
    allies = allied_ids(live, entity_id)
    enemy_cells = [
        zone
        for c in live.initiative
        if c.is_alive
        and c.entity_id not in allies
        and (zone := live.actor_zone.get(c.entity_id)) is not None
    ]
    return bool(enemy_cells) and not any(
        live.topology.has_line_of_sight(zone, cell) for zone in enemy_cells
    )


def handle_hide(live: LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD 5.2 §Actions in Combat — Hide.

    *"You must succeed on a DC 15 Dexterity (Stealth) check while you're
    Heavily Obscured or behind Three-Quarters Cover or Total Cover, and
    you must be out of any enemy's line of sight... On a successful
    check, you have the Invisible condition while hidden."*

    The plain Hide keeps the turn and spends the Action where the host asked for it
    (``start_combat``'s ``hide_takes_action``), as the SRD has it: "With the Hide
    action, you try to hide yourself." Else it costs nothing, for a host whose
    players hide and attack in one turn. A host asks, as Hide was free before it
    could cost anything.

    Gate: the hider's own cell must be behind Three-Quarters/Total cover,
    Heavily Obscured, or in Darkness (SRD 5.2 §Vision and Light glossary:
    "An area of darkness is Heavily Obscured."), or a wall must stand between
    the hider and every enemy (``_walled_off_from_enemies``). The
    "out of any enemy's line of sight" conjunct then scans every living,
    non-Incapacitated hostile via ``combatant_can_see`` — but ONLY when
    the hider's cell cover is not already Three-Quarters/Total, since
    per-cell cover is omnidirectional and already breaks every enemy's
    line of sight (SRD 5.2 §Cover). A failed gate raises
    ``IntentRejectedError("target_invalid")`` with NO d20 draw (zero
    stream perturbation on rejection).

    The Stealth check carries the hider's Poisoned / Frightened
    Disadvantage (``condition_check_sources``).

    On success (unless the hider is immune to Invisible): emits
    ``ConditionApplied(condition="invisible")`` (the C12
    Invisible wiring already grants the hider's next attack Advantage and
    imposes Disadvantage on attacks against it) and records the hider in
    ``live.hidden_entities`` so the break-on-attack /
    break-on-verbal-cast hooks (attack path / cast_spell path) can end it.
    The found-DC / check total is intentionally NOT stored — Search
    (the SRD's "an enemy finds you" break clause) is a host concern out
    of this engine's scope.

    Cunning Action's Hide (``intent.use_bonus_action``, which a
    ``use_feature`` of its Hide activity sets) spends the Bonus Action once the
    gates pass: SRD 5.2 Cunning Action, "you can take one of the following
    actions as a Bonus Action: Dash, Disengage, or Hide". Without Cunning
    Action or with the Bonus Action spent it raises
    ``IntentRejectedError("no_action_economy")`` before any draw.

    Where it is free, one Hide attempt per turn. Zero-cost + turn-
    keeping with no repeat gate would otherwise let a host loop ``hide``
    against the DC 15 check until it lands. A SECOND attempt this turn
    raises ``IntentRejectedError("no_action_economy")`` before the cover
    gate even runs — zero draws either way. Where it takes the Action, what
    is left to pay with is the limit.
    """
    actor_id = current.entity_id
    if intent.use_bonus_action:
        _require_bonus_action_form(current, "Hide")
    elif live.hide_takes_action and not action_payment(current, "hide"):
        raise IntentRejectedError(
            "no_action_economy", f"actor_id={actor_id!r} has no Action remaining for Hide"
        )
    if current.hide_attempted_this_turn and not live.hide_takes_action:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has already attempted Hide this turn",
        )
    cell = live.actor_zone.get(actor_id)
    cover = live.topology.cover_on_cell(cell) if cell is not None else "none"
    obscurement = live.topology.obscurement_on_cell(cell) if cell is not None else "none"
    light = live.topology.light_on_cell(cell) if cell is not None else "bright"
    if (
        cover not in ("three_quarters", "total")
        and obscurement != "heavy"
        and light != "dark"
        and not _walled_off_from_enemies(live, actor_id)
    ):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} is not behind Three-Quarters/Total cover, "
            "Heavily Obscured, or in Darkness: Hide requires one of those",
        )

    # C16b — "you must be out of any enemy's line of sight".
    # Per-cell cover is omnidirectional, so Three-Quarters/Total cover on the
    # hider's cell already breaks every enemy's line; the conjunct bites only
    # for a hider relying on obscurement/darkness alone.
    if cover not in ("three_quarters", "total"):
        hider_side = allied_ids(live, actor_id)
        for hostile in live.initiative:
            if hostile.entity_id in hider_side or not hostile.is_alive:
                continue
            if conditions_block_actions(active_condition_names(hostile.conditions)):
                continue
            if combatant_can_see(live, hostile, current):
                raise IntentRejectedError(
                    "target_invalid",
                    f"actor_id={actor_id!r} is within line of sight of {hostile.entity_id!r}: "
                    "Hide requires being out of every enemy's line of sight",
                )

    # F3 — this attempt has cleared the cover gate and is now committed to
    # rolling; record it BEFORE the roll so a same-turn retry (success or
    # failure) is rejected regardless of this attempt's outcome.
    update_combatant(live, actor_id, hide_attempted_this_turn=True)
    if intent.use_bonus_action:
        update_combatant(live, actor_id, bonus_action_available=False)
    elif live.hide_takes_action:
        update_combatant(live, actor_id, **action_payment(current, "hide"))

    emit_event(
        live,
        IntentSubmitted(actor_id=actor_id, intent_type="hide"),
    )

    stealth = check_modifier(current, "dex", "stealth").total
    succeeded = roll_skill_check(live, current, "dex", "stealth", stealth, dc=15)
    if succeeded and emit_condition_applied(live, current, "invisible"):
        live.hidden_entities.add(actor_id)


def handle_stand_up(live: LiveCombat, current: Combatant) -> None:
    """SRD 5.2 Prone, "Restricted Movement": *"you can spend an amount of
    movement equal to half your Speed (round down) to right yourself and
    thereby end the condition. If your Speed is 0, you can't right
    yourself."*

    Touches NO Action/Bonus Action budget (turn-KEEPING, like Hide/Dash) —
    only movement. Gates, in order: the actor must be Prone
    (``IntentRejectedError("target_invalid")``, mirrors ``named_escape``'s
    "nothing to do this from" shape); effective Speed must be nonzero
    (``"speed_zero"``); the remaining movement budget must cover half Speed,
    rounded down (``"insufficient_movement"``). Every
    rejection draws no dice and leaves the Prone condition (and movement
    budget) untouched. On success, decrements ``movement_remaining`` by the
    cost and emits ``IntentSubmitted``, then ``ConditionRemoved(prone)``
    through ``emit_event`` — a plain fold, since Prone (unlike Grappled) carries no
    stored ``save_dc``."""
    actor_id = current.entity_id
    if not any(ac.condition == "prone" for ac in current.conditions):
        raise IntentRejectedError(
            "target_invalid",
            f"actor_id={actor_id!r} is not Prone; nothing to stand up from",
        )
    speed = effective_speed(current, live)
    if speed == 0:
        raise IntentRejectedError(
            "speed_zero",
            f"actor_id={actor_id!r} has Speed 0; can't right themself (SRD 5.2 Prone)",
        )
    cost = speed // 2
    if current.movement_remaining < cost:
        raise IntentRejectedError(
            "insufficient_movement",
            f"actor_id={actor_id!r} has {current.movement_remaining} ft remaining, "
            f"needs {cost} ft (half Speed) to stand up",
        )
    update_combatant(live, actor_id, movement_remaining=current.movement_remaining - cost)
    emit_event(live, IntentSubmitted(actor_id=actor_id, intent_type="stand_up"))
    emit_event(live, ConditionRemoved(target_id=actor_id, condition="prone"))


def handle_disengage(live: LiveCombat, current: Combatant, intent: PlayerIntent) -> None:
    """SRD §Actions in Combat, Disengage — *"Your movement doesn't provoke
    Opportunity Attacks for the rest of the turn."*

    Consumes the Action — or, with ``intent.use_bonus_action``, the Bonus
    Action through Cunning Action (``_disengage_as_bonus_action``) — and sets
    ``disengaging_this_turn`` so ``_opportunity_attackers`` lets no one, on
    either side, make an opportunity attack against it for the rest of the
    turn. Does NOT advance the turn (mirrors Dash) so a
    same-turn Disengage→Move sequence works. Rejects with
    ``IntentRejectedError("no_action_economy")`` when neither the Action nor
    an Action Surge extra action is left, or when the Bonus Action is asked
    for without Cunning Action.
    """
    if intent.use_bonus_action:
        _disengage_as_bonus_action(live, current)
        return
    actor_id = current.entity_id
    payment = action_payment(current, "disengage")
    if not payment:
        raise IntentRejectedError(
            "no_action_economy",
            f"actor_id={actor_id!r} has no Action remaining for Disengage",
        )
    update_combatant(live, actor_id, **payment, disengaging_this_turn=True)
    emit_event(live, IntentSubmitted(actor_id=actor_id, intent_type="disengage"))


# The move_mark seam must align with the effect the typed cast emits. The typed
# Hunter's Mark PassiveEffect is named "Hunter's Mark", so the resolver
# synthesizes ``ActiveEffect.id = effect:hunter's_mark`` (via
# ``effect_id_from_name``). The concentration-chain lookup matches on this id, so
# move_mark's identity tuples must use the SAME id/name the original cast records.
_MOVE_MARK_EFFECT_NAME = "Hunter's Mark"
_MOVE_MARK_EFFECT_ID = "effect:hunter's_mark"
# The spell whose range gates the retarget.
_MOVE_MARK_SPELL_SLUG = "hunters-mark"


async def handle_move_mark(live: LiveCombat, caster: Combatant, intent: PlayerIntent) -> None:
    """Retarget the caster's live Hunter's Mark to a new combatant.

    SRD §Hunter's Mark — bonus action affordance triggered when the
    currently-marked target drops to 0 HP. Does not consume a fresh
    spell slot; concentration is unbroken.

    Emits ``CastFailed(reason=target_invalid)`` on any of:
      - caster not concentrating on hunters-mark
      - no live mark on any previously-marked target
      - the previously-marked target is still above 0 Hit Points
      - the new target is missing / dead / out of range
      - no bonus action available
    """

    def refuse(reason: CastFailedReason) -> None:
        emit_event(
            live,
            CastFailed(actor_id=caster.entity_id, spell_id=_MOVE_MARK_EFFECT_NAME, reason=reason),
        )

    if not caster.bonus_action_available:
        refuse("no_action_economy")
        return

    # Every prior mark this caster's concentration holds.
    chain = live.concentration_chain.get(caster.entity_id) or []
    old_mark_entries = [entry for entry in chain if entry[1] == _MOVE_MARK_EFFECT_ID]
    old_targets = {target_id for target_id, _eid, _origin in old_mark_entries}
    new_target_id = intent.target_id
    new_target = find_combatant(live, new_target_id or "")
    if (
        not old_targets
        or new_target_id is None
        or new_target is None
        or not new_target.is_alive
        # SRD 5.2 Hunter's Mark: "If the target drops to 0 Hit Points before this
        # spell ends, you can take a Bonus Action to move the mark to a new
        # creature": the trigger is 0 Hit Points, so a dying character frees the
        # mark as a dead monster does. A target that left the combat does too.
        or any(
            c.entity_id in old_targets and c.is_alive and c.hp_current > 0 for c in live.initiative
        )
    ):
        refuse("target_invalid")
        return

    # SRD §Hunter's Mark range 90ft — same gate as the original cast. The
    # typed ``Spell.range`` carries the band; only feet-valued ranges gate
    # (self/touch/special are not a metric distance). A missing
    # spell or non-feet range disables the gate exactly as the old
    # ``.get("range_ft")`` None did. Mirrors the casting-time/range gating
    # pattern in resolve_player_intent.
    move_mark_spell = get_lib_loader().get_spell(_MOVE_MARK_SPELL_SLUG)
    range_ft = range_block_ft(move_mark_spell.range) if move_mark_spell is not None else None
    if range_ft is not None:
        caster_zone = live.actor_zone.get(caster.entity_id)
        target_zone = live.actor_zone.get(new_target_id)
        if (
            caster_zone is not None
            and target_zone is not None
            and not live.topology.within_range(caster_zone, target_zone, range_ft)
        ):
            refuse("out_of_range")
            return

    # Consume the bonus action.
    update_combatant(live, caster.entity_id, bonus_action_available=False)

    emit_event(
        live,
        IntentSubmitted(
            actor_id=caster.entity_id,
            intent_type="move_mark",
            spell_id=_MOVE_MARK_EFFECT_NAME,
            target_id=new_target_id,
        ),
    )

    # Expire the old mark(s) on every prior target. Effect-lifecycle
    # discipline: state mutations flow through EffectExpired /
    # EffectApplied via emit_event, so a host that mirrors effects sees both.
    for old_mark in old_mark_entries:
        emit_expiry(live, old_mark, "moved")

    # Re-target the persistent concentration chain so the rider-damage
    # projection finds the new marked target. Hunters-mark is the only
    # concentration effect this caster carries after move_mark; replace
    # any prior hunters-mark identity tuples wholesale.
    #
    # This bypasses ``record_effect_lifecycle_links``'s one-at-a-time
    # enforcement (the "cascade the prior chain and drop it" branch)
    # DELIBERATELY: the initial Hunter's Mark cast already went through
    # ``cast_spell`` and set up the chain/counter there; a move_mark
    # re-target is not a new cast, it's the SAME concentration effect
    # continuing on a new target, so it must preserve the original
    # ``concentration_rounds_remaining`` countdown rather than restart or
    # clear it.
    new_origin = f"cast:{_MOVE_MARK_EFFECT_NAME}:{caster.entity_id}"
    new_identity = (new_target_id, _MOVE_MARK_EFFECT_ID, new_origin)
    surviving_chain = [
        entry
        for entry in (live.concentration_chain.get(caster.entity_id) or [])
        if entry[1] != _MOVE_MARK_EFFECT_ID
    ]
    surviving_chain.append(new_identity)
    live.concentration_chain[caster.entity_id] = surviving_chain

    new_effect = ActiveEffect(
        id=_MOVE_MARK_EFFECT_ID,
        name=_MOVE_MARK_EFFECT_NAME,
        origin=new_origin,
        target_id=new_target_id,
        duration=ActiveEffectDuration(seconds=600),
        flags={"concentration": True},
        source=EffectSource(kind="spell", id=_MOVE_MARK_SPELL_SLUG, name=_MOVE_MARK_EFFECT_NAME),
    )
    emit_event(
        live,
        EffectApplied(effect=new_effect),
    )

    # Bonus action — caster keeps the turn (SRD §Action Economy).
