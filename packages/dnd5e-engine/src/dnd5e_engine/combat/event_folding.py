"""``_emit`` and what follows from an event: every change of the live state that an event stands
for, and the events that come of it, such as a broken Concentration or a repeated save.

One module, because all of it leads back to ``_emit``."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Final

from dnd5e_engine.activities.conjuration import UNSUMMONED_ROLL_DATA
from dnd5e_engine.activities.d20 import HALFLING_LUCK, AdvantageSources, D20Result, roll_d20_test
from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.combat.effect_projection import (
    _on_hit_extra_damage,
    _save_entry,
    _shown_up_by,
    _what_wards,
)
from dnd5e_engine.combat.live_state import _LiveCombat, _Volley
from dnd5e_engine.combat.roster import (
    _attacks_per_action,
    _current_stat_block_slug,
    _dodge_benefit_active,
    _effective_speed,
    _features_in_force,
    _find_combatant,
    _restore_withheld_movement,
    _stat_block_magnitudes_of,
    _update_combatant,
)
from dnd5e_engine.combat.targeting import (
    _attacker_vex_advantage_map,
    _combatant_can_see,
    _condition_source_entity,
    _fear_source_in_sight,
    _hostile_adjacent_to_attacker,
    _invisibility_pierced_maps,
    _marked_by,
    _pack_tactics_map,
    _target_cover_map,
    _target_distance_map,
    _target_help_advantage_map,
    _target_visibility_maps,
)
from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import (
    Ability,
    ActorMoved,
    AdvantageSource,
    AttackRolled,
    CastFailed,
    CombatantJoined,
    CombatantMoved,
    CombatEvent,
    ConcentrationCheck,
    ConditionApplied,
    ConditionRemoved,
    DamageApplied,
    Death,
    EffectApplied,
    EffectExpired,
    HealingApplied,
    LegendaryResistanceUsed,
    SaveCause,
    SaveRolled,
    Stabilized,
    TempHpApplied,
    TurnStarted,
)
from dnd5e_engine.rules.conditions import d20_test_penalty
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect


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
    origin_cell: str | None,
) -> dict[str, Any]:
    """The ``build_activity_context`` keyword block that every creature's
    resolution shares, a character's or a monster's: what depends only on the
    actor, its targets and the hydration ``payload``, never on the activity,
    spell or weapon. ``origin_cell`` is an area's point of origin, which cover
    is measured from (``_target_cover_map``)."""
    from dnd5e_engine.combat.reactions import _damage_reaction  # cycle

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
    from dnd5e_engine.combat.conjurations import _follow_areas  # cycle
    from dnd5e_engine.combat.effects import (  # cycle
        _emit_apply_effect_applied,
        _emit_apply_effect_expired,
        _end_stretched_grapples,
        _end_webs_left,
        _end_what_the_roll_ends,
        _fold_condition_onto_combatant,
        _note_what_a_roll_ends,
        _show_who_acted,
        _spend_attack_roll_marks,
        _strip_condition_from_combatant,
        _warded_from,
    )
    from dnd5e_engine.combat.harm import (  # cycle
        _emit_apply_damage,
        _emit_apply_healing,
        _emit_apply_temp_hp,
        _is_kept_up,
        _makes_bloodied,
        _record_death,
        _regained,
    )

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


def _emit_apply_turn_started(live: _LiveCombat, event: TurnStarted) -> None:
    """Fold a ``TurnStarted`` into running state: set the current actor and
    refresh that actor's per-turn Action / Bonus Action / Reaction / movement
    budgets on the initiative slot."""
    from dnd5e_engine.combat.effects import _LASTS_THIS_TURN  # cycle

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
