"""What follows a resolution."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from dnd5e_srd_data.schema.common import AttackActivity, SaveActivity
from dnd5e_srd_data.schema.monster import MonsterAction
from dnd5e_srd_data.schema.spell import Spell, SpellComponent

from dnd5e_engine.activities.attack import STUDIED_ATTACKS
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.combat.brutal_strike import FORCEFUL_BLOW, HAMSTRUNG, left_by
from dnd5e_engine.combat.economy import AttackFunding
from dnd5e_engine.combat.effects import _emit_outcome_text, _expire_effect, _impose_action_condition
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.features import _BLESSED_HEALER, _inspiration_effect
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_planning import _conditions_at_stake, _is_subject, _ward_stops
from dnd5e_engine.combat.names import _PUSH, _STUNNING_STRIKE
from dnd5e_engine.combat.pushes import _push_large_or_smaller, push_combatant
from dnd5e_engine.combat.roster import (
    _clamp_movement_budget,
    _effective_speed,
    _find_combatant,
    _granted_feature_slugs,
    _update_combatant,
)
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _cell_feared,
    _occupied_cells,
    _spaces_in_the_way,
)
from dnd5e_engine.events import (
    AttackRolled,
    ConditionRemoved,
    DamageApplied,
    EffectApplied,
    HealingApplied,
    SaveRolled,
)
from dnd5e_engine.types.combat import Combatant


def _pop_help_grant(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant], pre_event_count: int
) -> None:
    """One-use pop for a consumed Help grant (SRD 5.2 "giving Advantage to
    the NEXT attack roll"). For each target ``attacker_id`` attacked this
    resolution under an ally-of-a-helper grant, if an ``AttackRolled``
    against that target by ``attacker_id`` with ``"help"`` among its
    sources landed in this resolution's event slice, remove exactly ONE
    matching helper from that target's grant list.

    Consumed even on a miss, and even when the advantage was cancelled to
    normal by a disadvantage source: ``roll_d20_test`` folds every
    ``AdvantageSources.advantage`` entry into ``AttackRolled.sources``
    regardless of the resolved mode, so "help" is present whenever the
    grant applied to the roll at all — the SRD reading is "the next attack
    roll" (singular, unconditional), not "the next attack roll that
    resolves with advantage".
    """
    allies = _allied_ids(live, attacker_id)
    if not allies:
        return
    recent = live.event_log[pre_event_count:]
    for target in targets:
        helpers = live.help_grants.get(target.entity_id)
        if not helpers:
            continue
        fired = any(
            isinstance(ev, AttackRolled)
            and ev.target_id == target.entity_id
            and ev.attacker_id == attacker_id
            and "help" in ev.sources
            for ev in recent
        )
        if not fired:
            continue
        for idx, helper_id in enumerate(helpers):
            if helper_id in allies:
                del helpers[idx]
                break
        if not helpers:
            del live.help_grants[target.entity_id]


def _pop_vex_grants(
    live: _LiveCombat, attacker_id: str, targets: Sequence[Combatant], pre_event_count: int
) -> None:
    """One-use pop for a consumed Vex grant (SRD "your NEXT attack roll
    against that creature"). For each target ``attacker_id`` held a live
    grant against, if an ``AttackRolled`` by ``attacker_id`` against that
    target landed in this resolution's event slice, the grant is spent
    (removed) regardless of hit/miss/cancellation — mirrors
    ``_pop_help_grant``. Studied Attacks' grant goes the same way.
    """
    recent = live.event_log[pre_event_count:]
    attacked = {
        ev.target_id
        for ev in recent
        if isinstance(ev, AttackRolled) and ev.attacker_id == attacker_id
    }
    for held in (live.vex_grants, live.study_grants):
        grants = held.get(attacker_id, {})
        for target in targets:
            if target.entity_id in attacked:
                grants.pop(target.entity_id, None)
        if not grants:
            held.pop(attacker_id, None)


def _pop_sap_mark(live: _LiveCombat, attacker_id: str, pre_event_count: int) -> None:
    """One-use pop for a consumed Sap mark (SRD "its NEXT attack roll").

    If ``attacker_id`` (the potentially-sapped creature) rolled ANY attack
    in this resolution's event slice, its outstanding mark is spent —
    mirrors ``_pop_help_grant`` / ``_pop_vex_grants``.
    """
    if attacker_id not in live.sap_marks:
        return
    recent = live.event_log[pre_event_count:]
    fired = any(isinstance(ev, AttackRolled) and ev.attacker_id == attacker_id for ev in recent)
    if fired:
        del live.sap_marks[attacker_id]


def _consume_attack_roll_grants(
    live: _LiveCombat,
    current: Combatant,
    target_list: list[Combatant],
    pre_event_count: int,
) -> None:
    """SRD 5.2 §Actions in Combat — Help; §Weapon Mastery — Vex / Sap: pop
    the one-use grants an ATTACK ROLL this resolution may have consumed.

    Each pop removes a grant only when an ``AttackRolled`` by ``current`` is in
    this resolution's event slice, so a resolution without one loses nothing.

    Mastery-proc FOLDING (``_fold_mastery_procs``) is deliberately NOT
    included here — it needs the resolved ``ActivityResolutionContext`` and
    only ever matters for an actual ``Weapon`` swing, which neither a
    monster attack nor a monster cast ever has; callers fold it separately.
    """
    _pop_help_grant(live, current.entity_id, target_list, pre_event_count)
    _pop_vex_grants(live, current.entity_id, target_list, pre_event_count)
    _pop_sap_mark(live, current.entity_id, pre_event_count)


def _fold_mastery_procs(
    live: _LiveCombat, attacker_id: str, ctx: ActivityResolutionContext
) -> None:
    """SRD 5.2 §Weapon Mastery — proc writeback. Fold
    every ``(mastery_slug, target_id)`` the pure resolver
    appended to ``ctx.mastery_procs`` this resolution into live combat
    state:

    * ``"vex"`` -> ``live.vex_grants[attacker_id][target_id] = 2, or 1 for a
      proc on another creature's turn`` ("before the end of your NEXT turn"
      — decremented at the attacker's own turn end, see
      ``_end_turn_and_advance``).
    * ``"sap"`` -> ``live.sap_marks[target_id] = attacker_id`` ("before the
      start of your next turn" — cleared at the attacker's own next
      ``TurnStarted``, see ``_emit_apply_turn_started``).
    * ``"slow"`` -> ``live.slow_marks[target_id] |= {attacker_id}``
      then ``_clamp_movement_budget`` on the target (a slowed creature
      mid-turn loses budget above its new cap). Flat -10 ft while ANY mark
      is outstanding — never stacks (SRD "doesn't exceed 10 feet").
    * ``"push"`` -> ``push_combatant(live, target_id, <attacker's
      cell>, 10)`` — always the full 10 ft straight away from the attacker,
      a no-op when the attacker has no tracked
      cell or the target is boxed in.
    * ``"cleave"`` -> the chain FIRED marker: flip the attacker's
      ``cleave_spent_this_turn`` ("only once per turn"). Not a target
      effect — ``attack.py`` already resolved the chained roll.

    Non-stacking: a re-proc REFRESHES the grant/mark (overwrite, not
    append/increment).
    """
    attacker_cell = live.actor_zone.get(attacker_id)
    for mastery_slug, target_id in ctx.mastery_procs:
        if mastery_slug in ("vex", STUDIED_ATTACKS):
            # "before the end of your next turn": on the attacker's own turn
            # that is two of its turn ends; on another creature's turn (an
            # opportunity attack) only its next one.
            held = live.vex_grants if mastery_slug == "vex" else live.study_grants
            held.setdefault(attacker_id, {})[target_id] = (
                2 if live.current_actor_id == attacker_id else 1
            )
        elif mastery_slug == "sap":
            live.sap_marks[target_id] = attacker_id
        elif mastery_slug == "slow":
            live.slow_marks.setdefault(target_id, set()).add(attacker_id)
            _clamp_movement_budget(live, target_id)
        elif mastery_slug == "push":
            _push_large_or_smaller(live, target_id, attacker_cell)
        elif mastery_slug == "cleave":
            _update_combatant(live, attacker_id, cleave_spent_this_turn=True)


def _record_sneak_attack_spent(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD §Sneak Attack, "Once per turn" — flip the caster's per-turn
    ``sneak_attack_spent_this_turn`` once the resolver added its dice (it marks
    ``actx.sneak_attack_spent``). The flag clears at every ``TurnStarted``
    (``_emit_apply_turn_started``), so an opportunity attack on another
    creature's turn can deal Sneak Attack again."""
    if actx.sneak_attack_spent.get(caster.entity_id):
        _update_combatant(live, caster.entity_id, sneak_attack_spent_this_turn=True)
    # Frenzy's one target has been hit, too.
    if "frenzy" in actx.spent_once:
        _update_combatant(live, caster.entity_id, frenzy_ready=False)
    if "strike" in actx.spent_once:
        _update_combatant(live, caster.entity_id, strike_spent_this_turn=True)


def _record_savage_attacker_spent(
    live: _LiveCombat, caster: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD 5.2 Savage Attacker, "Once per turn" — flip the caster's
    ``savage_attacker_spent_this_turn`` once the resolver rolled a weapon's
    damage dice twice (it marks ``actx.savage_attacker_spent``). The flag
    clears at every ``TurnStarted`` (``_emit_apply_turn_started``)."""
    if actx.savage_attacker_spent.get(caster.entity_id):
        _update_combatant(live, caster.entity_id, savage_attacker_spent_this_turn=True)


# ── What a stat-block action does beyond its damage ─────────────────────────
#
# ``MonsterAction.outcome`` is what the dataset reads out of the action's own
# text: the conditions a hit or a failed save gives with their limits, the save a
# hit forces, and the sentences no field states. The first two are resolved here;
# the last are handed to the host at that moment (``ActionOutcomeText``).


def _apply_action_outcome(
    live: _LiveCombat,
    actor: Combatant,
    action: MonsterAction,
    actx: ActivityResolutionContext,
    since: int,
) -> None:
    """Resolve ``action.outcome`` for the creatures the events from ``since`` on
    say it hit, that failed its save, or that it hurt without either. A save that
    ``actor`` didn't force, against its own blow thrown back (Deflect Attacks), is none
    of the action's. ``actx`` is the context the action itself resolved in."""
    outcome = action.outcome
    if outcome is None:
        return
    results = live.event_log[since:]
    hit = [
        event.target_id
        for event in results
        if isinstance(event, AttackRolled) and event.is_hit and event.attacker_id == actor.entity_id
    ]
    if not any(isinstance(a, (AttackActivity, SaveActivity)) for a in action.activities):
        hit = [event.target_id for event in results if isinstance(event, DamageApplied)]
    if outcome.save is not None:
        since = len(live.event_log)
        forced = next(a for a in action.activities if a.id == outcome.save.activity_id)
        for target in [_find_combatant(live, target_id) for target_id in hit]:
            if target is not None and target.is_alive and _is_subject(target, outcome.save):
                at_stake = _conditions_at_stake(action)
                resolve_activity(
                    forced, replace(actx, targets=[target], save_conditions=at_stake), weapon=None
                )
        hit = []
        results = live.event_log[since:]
    failed = {
        event.target_id: event
        for event in results
        if isinstance(event, SaveRolled)
        and event.cause == "activity"
        and event.source_entity_id == actor.entity_id
        and not event.succeeded
    }
    left_to_host: list[str] = []
    for target_id in dict.fromkeys([*hit, *failed]):
        target = _find_combatant(live, target_id)
        if target is None or not target.is_alive:
            continue
        imposed = [
            _impose_action_condition(
                live, actor.entity_id, target_id, action, condition, save=failed.get(target_id)
            )
            for condition in outcome.conditions
        ]
        if outcome.hp_at_most is not None and target_id not in actx.spared_failure_damage:
            continue
        if _ward_stops(live, actor, target, action):
            continue
        # The rest of a grapple's text is about the hold it didn't take.
        if any(imposed) or all(c.condition != "grappled" for c in outcome.conditions):
            left_to_host.append(target_id)
    _emit_outcome_text(live, actor.entity_id, action, left_to_host, outcome.text)


def _break_hide_on_attack_or_verbal_cast(
    live: _LiveCombat,
    current: Combatant,
    intent: PlayerIntent,
    cast_spell: Spell | None,
) -> None:
    """SRD 5.2 Hide's break clause, the "attack roll" and "Verbal component"
    conjuncts: ends the hider's Invisible condition the instant they make
    an attack roll (any swing, main-hand or off-hand) or cast a spell whose
    typed ``components`` carry ``SpellComponent.VOCAL``. No-op for a
    non-hidden actor or any other intent kind. The loud-sound / found-by-
    Search break clauses are out of this engine's scope (host/Search
    concern); see ``_handle_hide``'s docstring.
    """
    if current.entity_id not in live.hidden_entities:
        return
    breaks = intent.intent_type == "attack" or (
        intent.intent_type == "cast_spell"
        and cast_spell is not None
        and SpellComponent.VOCAL in cast_spell.components
    )
    if breaks:
        _break_hide(live, current.entity_id)


def _break_hide(live: _LiveCombat, entity_id: str) -> None:
    """SRD 5.2 Hide: end the Invisible condition a successful Hide gave
    ``entity_id`` ("the condition ends on you immediately after ... you make
    an attack roll"); a no-op for a creature that isn't hidden."""
    if entity_id not in live.hidden_entities:
        return
    _emit(live, ConditionRemoved(target_id=entity_id, condition="invisible"))
    live.hidden_entities.discard(entity_id)


def _expend_granted_die(
    live: _LiveCombat, holder: Combatant, actx: ActivityResolutionContext
) -> None:
    """SRD 5.2: "A Bardic Inspiration die is expended when it's rolled." Ends the
    holder's "Inspired" effect once ``attack.py`` rolled the die; a hit or a
    natural 1 left it unrolled and banked."""
    effect = _inspiration_effect(live, holder.entity_id)
    if not actx.granted_die_rolls or effect is None:
        return
    _expire_effect(live, effect, "expended")


def _after_stunning_strike(
    live: _LiveCombat, actor_id: str, intent: PlayerIntent, pre_event_count: int
) -> None:
    """ "On a successful save, the target's Speed is halved until the start of
    your next turn, and the next attack roll made against the target before
    then has Advantage." """
    if intent.feature_id != _STUNNING_STRIKE[0] or intent.target_id is None:
        return
    if any(
        isinstance(event, SaveRolled) and event.target_id == intent.target_id and event.succeeded
        for event in live.event_log[pre_event_count:]
    ):
        _update_combatant(
            live, intent.target_id, speed_halved_by=actor_id, open_to_attack_by=actor_id
        )
        _clamp_movement_budget(live, intent.target_id)


def _after_open_hand(
    live: _LiveCombat,
    actor_id: str,
    intent: PlayerIntent,
    pre_event_count: int,
    funding: AttackFunding,
) -> None:
    """SRD 5.2 Open Hand Technique. An attack opens it on the creature it hit when Flurry
    of Blows granted it, and closes it on any other. Push: "The target must succeed on a
    Strength saving throw or be pushed up to 15 feet away from you", here the whole way."""
    since = live.event_log[pre_event_count:]
    if intent.intent_type == "attack":
        hit = funding == "flurry" and any(
            isinstance(event, AttackRolled) and event.attacker_id == actor_id and event.is_hit
            for event in since
        )
        _update_combatant(live, actor_id, open_hand_on=intent.target_id if hit else None)
    elif (intent.feature_id, intent.activity_id) == _PUSH and intent.target_id is not None:
        saved = next(event for event in since if isinstance(event, SaveRolled))
        if not saved.succeeded:
            push_combatant(live, intent.target_id, live.actor_zone[actor_id], 15)


# SRD 5.2 Mass Heal: "You restore up to 700 Hit Points, divided as you choose among
# any number of creatures": to each in the order named what it lacks, while they last.
_SHARED_HEALING: Final = frozenset({"mass-heal"})
# "plus the spell slot's level", in both Disciple of Life and Blessed Healer.
_LIFE_HEALING: Final = 2


def _bless_healer(live: _LiveCombat, current: Combatant, slot: int, since: int) -> None:
    """SRD 5.2 Blessed Healer: "Immediately after you cast a spell with a spell slot
    that restores Hit Points to one or more creatures other than yourself, you
    regain Hit Points equal to 2 plus the spell slot's level." """
    if (
        slot
        and _BLESSED_HEALER in _granted_feature_slugs(current)
        and any(
            isinstance(event, HealingApplied)
            and event.target_id != current.entity_id
            and event.regained
            for event in live.event_log[since:]
        )
    ):
        _emit(live, HealingApplied(target_id=current.entity_id, amount=_LIFE_HEALING + slot))


def _brutal_blows(
    live: _LiveCombat, attacker_id: str, intent: PlayerIntent, actx: ActivityResolutionContext
) -> None:
    """The effects of a Brutal Strike (``combat.brutal_strike``) on the creature it hit."""
    if "brutal_roll" in actx.spent_once:
        _update_combatant(live, attacker_id, brutal_strike_used_this_turn=True)
    target = _find_combatant(live, intent.target_id or "")
    if "brutal_hit" not in actx.spent_once or target is None:
        return
    for blow in intent.brutal_strike:
        if blow == FORCEFUL_BLOW:
            push_combatant(live, target.entity_id, live.actor_zone[attacker_id], 15)
        for left in left_by(blow, attacker_id, target.entity_id):
            if target.entity_id in live.dead_ids:
                break
            # "A target can be affected by only one Hamstring Blow at a time - the most recent
            # one", and the barbarian's own earlier blow of another kind goes on no further.
            for older in list(live.active_effects.get(target.entity_id, [])):
                if older.id == left.id and (older.id == HAMSTRUNG or older.origin == left.origin):
                    _expire_effect(live, older, "remove_ieffect")
            _emit(live, EffectApplied(effect=left))
    if FORCEFUL_BLOW in intent.brutal_strike and intent.target_zone_id is not None:
        _follow_the_blow(live, attacker_id, target.entity_id, intent.target_zone_id)


def _follow_the_blow(live: _LiveCombat, mover_id: str, target_id: str, destination: str) -> None:
    """SRD 5.2 Forceful Blow: "You can then move up to half your Speed straight toward the
    target without provoking Opportunity Attacks." To ``destination``, or not at all."""
    from dnd5e_engine.combat.movement import _path_total_distance, _walk_path  # cycle

    mover = _find_combatant(live, mover_id)
    here, there = live.actor_zone.get(mover_id), live.actor_zone.get(target_id)
    if mover is None or here is None or there is None or _cell_feared(live, mover) == there:
        return
    way = live.topology.way_toward(here, there)
    if destination not in way or destination in _occupied_cells(live, exclude=(mover_id,)):
        return
    path = [here, *way[: way.index(destination) + 1]]
    barred, slow = _spaces_in_the_way(live, mover_id)
    half = _effective_speed(mover, live) // 2
    walked = _path_total_distance(live.topology, path, slow=slow)
    if walked is None or walked > half or not barred.isdisjoint(path):
        return
    _update_combatant(live, mover_id, movement_remaining=half, disengaging_this_turn=True)
    _walk_path(live, mover_id, path)
    _update_combatant(
        live,
        mover_id,
        movement_remaining=mover.movement_remaining,
        disengaging_this_turn=mover.disengaging_this_turn,
    )


def _drain_life(live: _LiveCombat, current: Combatant, intent: PlayerIntent, since: int) -> None:
    """SRD 5.2 Vampiric Touch: "you regain Hit Points equal to half the amount of
    Necrotic damage dealt." """
    if intent.spell_id != "vampiric-touch":
        return
    dealt = sum(e.amount for e in live.event_log[since:] if isinstance(e, DamageApplied))
    if dealt >= 2:
        _emit(live, HealingApplied(target_id=current.entity_id, amount=dealt // 2))
