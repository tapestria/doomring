"""What a monster does on its turn."""

from __future__ import annotations

import itertools
import logging
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Final

from dnd5e_srd_data.schema.common import AttackActivity, CastActivity, HealActivity
from dnd5e_srd_data.schema.monster import (
    Monster,
    MonsterAction,
    MonsterActionKind,
    MonsterTraitMechanic,
)
from dnd5e_srd_data.schema.spell import Spell

from dnd5e_engine.activities.build_context import build_activity_context, spell_attack_magnitudes
from dnd5e_engine.activities.conjuration import CONSTRUCTS, construct_attack_activity
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.dice import roll_damage_part
from dnd5e_engine.activities.monster_actions import other_damage, resolved_activities
from dnd5e_engine.activities.monster_choice import Act, best_act, turn_damage
from dnd5e_engine.activities.resolver import resolve_activity
from dnd5e_engine.areas import AreaAim, AreaTemplate
from dnd5e_engine.combat.aiming import _is_dying
from dnd5e_engine.combat.area_aiming import _harms_later
from dnd5e_engine.combat.conjurations import _construct_spellcasting_ability
from dnd5e_engine.combat.context import _monster_context_kwargs
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import _record_effect_lifecycle_links
from dnd5e_engine.combat.event_folding import _emit, _resolution_emitter
from dnd5e_engine.combat.intents import IntentRejectedError
from dnd5e_engine.combat.live_state import _Construct, _LiveCombat
from dnd5e_engine.combat.monster_planning import (
    _action_area_aim,
    _best_legendary_act,
    _build_cast_spell_book,
    _cast_key,
    _conditions_at_stake,
    _FromHere,
    _healing_casts,
    _in_reach,
    _mark_monster_action_used,
    _may_be_used_on,
    _measure_uses,
    _monster_aim,
    _monster_area,
    _monster_attack_context,
    _monster_cast_context,
    _monster_cast_level,
    _monster_is_fleeing,
    _MonsterPart,
    _parts_of,
    _select_monster_targets,
    _spell_reach_ft,
    _still_aimed,
    _too_frail_for_damage,
    _walks_into_reach,
)
from dnd5e_engine.combat.movement import _plan_closing_route, _still_acting, _walk_path
from dnd5e_engine.combat.reactions import (
    _apply_magic_missile_shield_carveout,
    _counterspelled,
    _drain_targeted_reactions,
    _shield_reaction,
)
from dnd5e_engine.combat.resources import _recharge_threshold
from dnd5e_engine.combat.riders import (
    _apply_action_outcome,
    _break_hide,
    _consume_attack_roll_grants,
)
from dnd5e_engine.combat.roster import _fell, _find_combatant, _update_combatant
from dnd5e_engine.combat.run import _emit_spell_cast, _fold_resolution_outcome
from dnd5e_engine.combat.saves import _sync_legendary_resistance, _try_to_stabilize
from dnd5e_engine.combat.targeting import (
    _allied_ids,
    _condition_source_entity,
    _id_reaches,
    _range_ft,
    _spares_turned,
    _target_cover_map,
)
from dnd5e_engine.combat.turn_log import _current_turn_events
from dnd5e_engine.events import (
    ActorMoved,
    AreaTargeted,
    AttackRolled,
    CombatantMoved,
    DamageApplied,
    HealingApplied,
    IntentSubmitted,
    LegendaryActionUsed,
    RechargeRolled,
    TurnStarted,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.spellcasting import attack_count, cast_activities
from dnd5e_engine.types.combat import Combatant

# The name hosts know these messages by, whichever module of the combat loop logs them.
_LOGGER = logging.getLogger("dnd5e_engine.orchestrator")


def _run_monster_turn_start(live: _LiveCombat, current: Combatant) -> None:
    """SRD 5.2 "at the start of each of its turns" monster mechanics.

    Runs once per driven monster turn (idempotent on
    ``(round_number, entity_id)``): legendary-action pool reset,
    recharge rolls, then regeneration — in that fixed order. Lives here
    rather than as a ``turn_lifecycle`` ``turn_start`` hook because the
    engine emits ``TurnStarted`` at the PREVIOUS turn's end, before the
    legendary-action window a host drives afterwards; running
    from a ``turn_start`` hook would fire these too early relative to that
    window. Incapacitated and fleeing monsters still run all three — the SRD
    ties them to "the start of its turn", not to whether it acts. A DEAD
    monster (not alive, or at 0 HP) has no turn start at all: nothing runs, no
    recharge die is drawn and no ``RechargeRolled`` is emitted for a corpse.
    """
    key = (live.round_number, current.entity_id)
    if live.monster_turn_start_done == key:
        return
    live.monster_turn_start_done = key
    if not current.is_alive or current.hp_current <= 0:
        return
    if current.legendary_actions_max:
        current.legendary_actions_remaining = current.legendary_actions_max
    slug = live.monster_slug_by_entity.get(current.entity_id)
    monster = get_lib_loader().get_monster(slug) if slug else None
    if monster is None:
        return
    for action in monster.legendary_actions:
        if (
            entry := live.monster_action_uses_by_entity[current.entity_id].get(action.slug)
        ) is not None:
            entry.recharge_spent = False
    _roll_recharges(live, current, monster)
    _apply_regeneration(live, current, monster)


def _roll_recharges(live: _LiveCombat, current: Combatant, monster: Monster) -> None:
    """SRD 5.2 "Recharge X–Y": roll 1d6 for each SPENT recharge action.

    Only actions whose tracked ``MonsterActionUses.recharge_spent`` is True
    draw a die — an unspent part is never rolled for (Foundry parity).
    """
    uses = live.monster_action_uses_by_entity.get(current.entity_id, {})
    for action in monster.actions:
        entry = uses.get(action.slug)
        if not action.recharge or entry is None or not entry.recharge_spent:
            continue
        roll = live.rng.randint(1, 6)
        succeeded = roll >= _recharge_threshold(action.recharge)
        if succeeded:
            entry.recharge_spent = False
        _emit(
            live,
            RechargeRolled(
                monster_id=current.entity_id,
                action_slug=action.slug,
                roll=roll,
                threshold=action.recharge,
                succeeded=succeeded,
            ),
        )


# The Troll's: "If the troll takes Acid or Fire damage, this trait doesn't function
# on the troll's next turn."
_REGENERATION_STOPS_RE = re.compile(r"takes (\w+(?: or \w+)*) damage, this trait doesn't function")


def _regeneration_is_stopped(live: _LiveCombat, creature_id: str, trait: MonsterAction) -> bool:
    """Whether the creature took damage that stops its Regeneration from the start of
    its last turn until this one began."""
    stops = _REGENERATION_STOPS_RE.search(trait.description)
    if stops is None:
        return False
    kinds = stops[1].lower().split(" or ")
    turns = 0
    for event in reversed(live.event_log):
        if isinstance(event, TurnStarted) and event.actor_id == creature_id:
            turns += 1
            if turns == 2:
                break
        elif (
            turns == 1
            and isinstance(event, DamageApplied)
            and event.target_id == creature_id
            and event.amount > 0
            and event.damage_type in kinds
        ):
            return True
    return False


def _apply_regeneration(live: _LiveCombat, current: Combatant, monster: Monster) -> None:
    """SRD 5.2 Regeneration: "regains N Hit Points at the start of each of
    its turns if it has at least 1 Hit Point," capped at ``hp_max``. The Troll's
    works at 0 Hit Points too, but here it is dead by then (BACKLOG.md).

    Reuses the ``HealingApplied`` emission path (``_emit`` ->
    ``_emit_apply_healing``) for the tracked-HP write instead of a second HP
    updater; emits nothing when the trait isn't present, the monster is at
    or below 0 HP, or it is already at full HP (no heal actually occurs).
    """
    if MonsterTraitMechanic.REGENERATION not in current.trait_mechanics:
        return
    if not current.is_alive or current.hp_current < 1:
        return
    if current.hp_current >= current.hp_max:
        return
    # C18 §Monster action economy — SRD 5.2 stat-block trait "Swarm": "The
    # swarm can't regain Hit Points or gain Temporary Hit Points." A
    # Regeneration bearer that is ALSO a Swarm (no bundled monster combines
    # the two today) never heals from either trait.
    if MonsterTraitMechanic.SWARM in current.trait_mechanics:
        _LOGGER.info("swarm_no_hp_gain target_id=%s", current.entity_id)
        return
    for trait in monster.special_abilities:
        if trait.mechanic != MonsterTraitMechanic.REGENERATION:
            continue
        if _regeneration_is_stopped(live, current.entity_id, trait):
            return
        for activity in trait.activities:
            if not isinstance(activity, HealActivity):
                continue
            amount = roll_damage_part(activity.healing, live.rng)
            healed = min(amount, current.hp_max - current.hp_current)
            if healed <= 0:
                return
            _emit(live, HealingApplied(target_id=current.entity_id, amount=healed))
            return


def _place_monster_area(
    live: _LiveCombat, monster: Combatant, source_id: str, template: AreaTemplate, aim: AreaAim
) -> list[Combatant]:
    """Report a monster's area (``AreaTargeted``) and return the creatures it
    affects, in initiative order."""
    _emit(
        live,
        AreaTargeted(
            actor_id=monster.entity_id,
            source_id=source_id,
            shape=template.shape,
            size_ft=template.size_ft,
            origin=aim.origin,
            direction=aim.direction,
            affected_ids=list(aim.selection.affected_ids),
            excluded_ids=list(aim.selection.spared_ids),
        ),
    )
    by_id = {c.entity_id: c for c in live.initiative}
    return [by_id[i] for i in aim.selection.affected_ids]


def _resolve_monster_area(
    live: _LiveCombat,
    monster: Combatant,
    action: MonsterAction,
    template: AreaTemplate,
    aim: AreaAim,
    activities: Sequence[Any],
) -> None:
    """Resolve ``action``'s ``activities`` against the creatures ``aim``
    affects, reported in an ``AreaTargeted`` naming the action."""
    affected = _place_monster_area(live, monster, action.slug, template, aim)
    _resolve_monster_attack_activities(
        live,
        monster,
        affected,
        [(action, activity) for activity in activities],
        cover_origin=aim.origin,
    )


def _resolve_monster_parts(
    live: _LiveCombat,
    current: Combatant,
    target: Combatant,
    parts: Sequence[_MonsterPart],
) -> None:
    """Resolve a monster turn's chosen act part by part — SRD 5.2
    Multiattack: the attacks it makes and the actions it uses, in order.
    Consecutive parts that place no area resolve together against
    ``target``, as one action; a part whose action places an area resolves
    against the creatures that area affects (``_resolve_monster_area``), and
    is skipped when, from where the monster ended its move, that is no enemy;
    a spell is cast (``_resolve_monster_cast``). Once ``target`` is down, what
    is left goes to another enemy (``_still_aimed``).
    What it resolves is spent."""

    def set_apart(part: _MonsterPart) -> MonsterAction | None:
        action, activity = part
        if isinstance(activity, CastActivity):
            return action
        if action is None or _monster_area(action.activities) is None:
            return None
        return action

    for action, group in itertools.groupby(parts, key=set_apart):
        members, taken = list(group), 0
        activities = [activity for _, activity in members]
        if action is not None and isinstance(activities[0], CastActivity):
            for part in members:
                aimed = _still_aimed(live, current, target, [part])
                if aimed is None:
                    continue
                (target, _), cast, taken = aimed, part[1], taken + 1
                spell = _build_cast_spell_book([cast])[cast.spell.uuid]
                actor = _find_combatant(live, current.entity_id) or current
                _resolve_monster_cast(live, actor, target, action, cast, spell)
        elif action is None or (area := _monster_area(action.activities)) is None:
            left = members
            while aimed := _still_aimed(live, current, target, left):
                target, left = aimed
                did = _resolve_monster_attack_activities(live, current, [target], left)
                left, taken = left[did:], taken + did
        else:
            # "Uses Holy Burst twice" is two areas, each aimed.
            for each in itertools.batched(activities, len(resolved_activities(action))):
                if _fell(live, current):
                    break
                if (aim := _action_area_aim(live, current, area)) is not None:
                    _resolve_monster_area(live, current, action, area[1], aim, each)
                    taken += 1
        if not taken:
            continue
        for owner in {id(a): a for a, _ in members if a is not None}.values():
            _mark_monster_action_used(live, current, owner)


#: SRD 5.2 Couatl, Spellcasting: "requiring no spell components". Counterspell
#: answers "a spell with Verbal, Somatic, or Material components".
_NO_COMPONENTS: Final = "requiring no spell components"


def _resolve_monster_cast(
    live: _LiveCombat,
    current: Combatant,
    chosen_target: Combatant,
    action: MonsterAction,
    activity: CastActivity,
    spell: Spell,
) -> None:
    """Resolve a stat-block spellcast (SRD 5.2 §Spellcasting)
    chosen by ``_plan_monster_act``.

    Mirrors the PC on-turn ``cast_spell`` path structurally — the same
    ``build_activity_context`` + ``resolve_activity`` loop over
    ``spell.activities``, the same ``_emit_spell_cast`` metadata event — but
    against the monster's OWN stat block instead of a slot pool:
    ``spell_slots_by_entity`` (PC-only) is never touched here. ``slot_level``
    is the stat block's own PRINTED cast level (``activity.spell.level``,
    e.g. the mage's Fireball at level 4) when set, else the spell's own
    base ``level`` — the same "wrapper override, else the referenced
    spell's own level" split ``resolve_cast`` (``activities/cast.py``) uses
    for an item wrapper. Spellcasting ability precedence:
    ``activity.spell.ability`` when the stat-block entry forces one
    (Foundry's "" sentinel means "use the caster's own"), else the
    monster's own ``Combatant.spellcasting_ability`` (hydrated from
    ``Monster.spellcasting_ability`` in ``_build_foe_combatants``).

    A spell that places an area resolves against the creatures its best aim
    affects (``_monster_aim``; the aim's point of origin is where cover is
    measured from), reported in an ``AreaTargeted`` whose ``source_id`` is
    the spell's slug; any other spell resolves against ``chosen_target``, within
    whose range the caster is by now (``Use.reach_ft``).
    """
    # SRD §Innate/Prepared Spellcasting "N/Day" — spend the chosen
    # activity's per-day use, countered or not: SRD 5.2 Counterspell spares a
    # spell slot alone. A ``None`` lookup (no tracked entry — an at-will spell)
    # is a no-op.
    entry = live.monster_action_uses_by_entity.get(current.entity_id, {}).get(action.slug)
    key = _cast_key(action, activity)
    if entry is not None and key in entry.uses_remaining:
        entry.uses_remaining[key] = max(0, entry.uses_remaining[key] - 1)
    if _NO_COMPONENTS not in action.description and _counterspelled(live, current, spell.slug):
        return
    target_list = [chosen_target]
    cover_origin: str | None = None
    shielded = (
        _drain_targeted_reactions(
            live,
            trigger="targeted_by_magic_missile",
            triggering_actor_id=current.entity_id,
            targets=target_list,
        )
        if spell.slug == "magic-missile"
        else set()
    )
    payload = _build_hydration_payload(live)
    _apply_magic_missile_shield_carveout(payload, shielded)
    pre_event_count = len(live.event_log)
    _emit_spell_cast(live, current.entity_id, spell, _monster_cast_level(activity, spell))
    area = _monster_area(cast_activities(spell), spell)
    aim = None if area is None else _monster_aim(live, current, *area, _range_ft(spell.range))
    if area is not None and aim is not None:
        target_list = _place_monster_area(live, current, spell.slug, area[1], aim)
        cover_origin = aim.origin
        if _harms_later(spell):
            target_list = []
    rays = attack_count(
        spell,
        cast_level=_monster_cast_level(activity, spell),
        caster_level=current.character_level,
    )
    target_list = target_list * (rays or 1)
    actx = _monster_cast_context(
        live,
        current,
        target_list,
        activity,
        spell,
        payload,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, current),
        cover_origin=cover_origin,
    )
    actx = replace(actx, hit_reaction=_shield_reaction(live, current))
    for child_activity in cast_activities(spell):
        resolve_activity(child_activity, actx)

    # SRD 5.2 §Actions in Combat — Help; §Weapon Mastery — Vex / Sap: a
    # monster cast whose resolved spell includes an ``AttackActivity``
    # (e.g. Scorching Ray, reached via a Fiery Rays legendary
    # action) is an attack roll like any other — a Help/Vex grant folded
    # into it above must be consumed here too, or it leaks into a later,
    # unrelated roll. A save-only spell (Fireball, Cone of Cold, ...) never
    # calls this: the shared helper's pop functions only remove a grant
    # when an ``AttackRolled`` actually fired, but gating on the activity
    # SHAPE here (rather than relying on that) keeps a save-only cast from
    # even attempting the lookup. No mastery-proc fold either way — a
    # monster cast has no ``Weapon``.
    if any(isinstance(a, AttackActivity) for a in spell.activities):
        _consume_attack_roll_grants(live, current, target_list, pre_event_count)

    # ``concentration_max_rounds`` is not passed: a monster's Concentration spell
    # has no timed expiry yet.
    # An Emanation spares its caster's side, a charmer, and an Undead that side has
    # turned, wherever it stands: the caster would come near it later.
    charmer_id = _condition_source_entity(live, current, "charmed")
    turned = {
        c.entity_id for c in live.initiative if _spares_turned(live, current.entity_id, c.entity_id)
    }
    _fold_resolution_outcome(
        live,
        current,
        spell=spell,
        actx=actx,
        pre_event_count=pre_event_count,
        spared_ids=_allied_ids(live, current.entity_id)
        | turned
        | ({charmer_id} if charmer_id else set()),
    )
    _sync_legendary_resistance(live, pre_event_count)


def _eligible_legendary_actor(live: _LiveCombat, actor_id: str | None) -> Combatant:
    """SRD 5.2 §Legendary Actions — which encounter member (if any) may
    spend a legendary action right now.

    A candidate qualifies when: it is an encounter member with a
    legendary-action pool (``legendary_actions_max > 0``); it is alive and
    above 0 HP; it is not Incapacitated (``conditions_block_actions``); it
    has at least one use left; a turn has ended ("immediately after
    another creature's turn") and that turn was NOT the candidate's own;
    and that turn-end window hasn't already spent a legendary action
    ("only one of these actions can be taken at a time").

    ``actor_id=None`` picks the first eligible member in initiative order;
    an explicit ``actor_id`` picks that member or nothing. Either way,
    raises ``IntentRejectedError("no_legendary_action", ...)`` when the
    result is empty.
    """
    if live.last_ended_turn is None:
        raise IntentRejectedError("no_legendary_action", "no turn has just ended")
    ended_round, ended_actor_id = live.last_ended_turn

    def qualifies(monster: Combatant) -> bool:
        if monster.entity_id not in live.encounter_ids:
            return False
        if monster.legendary_actions_max <= 0:
            return False
        if not monster.is_alive or monster.hp_current <= 0:
            return False
        if conditions_block_actions(active_condition_names(monster.conditions)):
            return False
        if monster.legendary_actions_remaining < 1:
            return False
        if ended_actor_id == monster.entity_id:
            return False
        return (ended_round, ended_actor_id, monster.entity_id) not in live.legendary_windows_used

    if actor_id is not None:
        candidate = _find_combatant(live, actor_id)
        if candidate is None or not qualifies(candidate):
            raise IntentRejectedError(
                "no_legendary_action",
                f"actor_id={actor_id!r} is not eligible for a legendary action right now",
            )
        return candidate

    for combatant in live.initiative:
        if qualifies(combatant):
            return combatant
    raise IntentRejectedError(
        "no_legendary_action", "no encounter member is eligible for a legendary action right now"
    )


def _spend_legendary_use(live: _LiveCombat, monster: Combatant, action_slug: str) -> None:
    """SRD 5.2 §Legendary Actions — "expends one use whenever it takes a
    Legendary Action": decrement the pool, close the turn-end window
    (``live.legendary_windows_used``), then emit ``LegendaryActionUsed``
    BEFORE the chosen action's own events (per ``_take_legendary_action``).
    """
    assert live.last_ended_turn is not None  # narrowed by the eligibility gate
    monster.legendary_actions_remaining -= 1
    live.legendary_windows_used.add((*live.last_ended_turn, monster.entity_id))
    _emit(
        live,
        LegendaryActionUsed(
            actor_id=monster.entity_id,
            action_slug=action_slug,
            uses_remaining=monster.legendary_actions_remaining,
        ),
    )


def _resolve_monster_attack_activities(
    live: _LiveCombat,
    actor: Combatant,
    target_list: list[Combatant],
    parts: Sequence[_MonsterPart],
    *,
    is_opportunity_attack: bool = False,
    cover_origin: str | None = None,
) -> int:
    """Resolve a monster's own attack/save ``Activity`` list against
    ``target_list``, until nobody of it is up, and return how many of ``parts``
    that took: Shield drain, ``build_activity_context`` (via
    ``_monster_context_kwargs``), the ``resolve_activity`` loop,
    Help/Vex/Sap grant consumption, the Hide break
    clause, and the effect-lifecycle links — the ONE
    resolution sequence shared by the mundane monster-attack branch of
    ``_resolve_monster_parts`` (before which ``advance_monster_turn`` may
    close distance with a move) and a legendary
    action's own attack/save entry
    (``_take_legendary_action``, which never moves and always resolves
    from the monster's current position — same as a stat-block spellcast,
    ``_resolve_monster_cast``) and a stat-block creature's opportunity attack
    (``is_opportunity_attack``). Extracted so a
    future hook added to one caller can't silently miss the other.
    ``cover_origin`` is an area's point of origin (``_resolve_monster_area``).
    ``parts`` pairs each activity with its stat-block action, a multiattack's
    from several; what an action does beyond its damage follows each hit and
    failed save (``_apply_action_outcome``).
    """
    # SRD §Reactions — drain the attacked PC's pending ``hit_by_attack``
    # reaction (Shield) BEFORE the sidecar projection below, so the
    # just-applied +5 AC effect folds into THIS attack's hydration
    # payload — the monster-attacker / PC-defender direction. Shield's own
    # resolution draws no dice, so the attack's d20 keeps its seed-stream
    # position. SRD 5.2 Shield answers "being hit by an attack roll": a
    # save action (a Breath Weapon) leaves it readied.
    if any(isinstance(activity, AttackActivity) for _, activity in parts):
        _drain_targeted_reactions(
            live,
            trigger="hit_by_attack",
            triggering_actor_id=actor.entity_id,
            targets=target_list,
        )
    pre_event_count = len(live.event_log)

    def context(targets: list[Combatant]) -> ActivityResolutionContext:
        # The orchestrator owns the per-entity passive sidecars; project them
        # and hand the two dicts ``build_activity_context`` needs in (it
        # stays pure — no orchestrator import, no double-compute). Mirrors the
        # PC site.
        actx = _monster_attack_context(
            live,
            actor,
            targets,
            _build_hydration_payload(live),
            rng=live.rng,
            event_emitter=_resolution_emitter(live, actor),
            is_opportunity_attack=is_opportunity_attack,
            cover_origin=cover_origin,
        )
        return replace(actx, hit_reaction=_shield_reaction(live, actor))

    actx = context(target_list)
    taken = 0
    for action, activity in parts:
        taken += 1
        if action is not None and not any(
            _may_be_used_on(live, actor, target, action) for target in target_list
        ):
            continue
        since = len(live.event_log)
        source = replace(
            actx,
            activity_source_id=action.slug if action else None,
            save_conditions=_conditions_at_stake(action),
            spared_failure_damage=_too_frail_for_damage(live, action, target_list),
            other_damage=_other_damage(live, actor, target_list, action),
            favored_by_text=_favored_by_text(live, actor, target_list, action),
        )
        # Monster attacks carry their damage on the AttackActivity itself,
        # not a separate Weapon (unlike the PC weapon path).
        resolve_activity(activity, source, weapon=None)
        if action is not None:
            _apply_action_outcome(live, actor, action, source, since)
        # What helps or hinders "the next attack roll" is spent on this one, before
        # the next attack of a Multiattack.
        _consume_attack_roll_grants(live, actor, target_list, since)
        # The next attack of a Multiattack finds the target as this one left it:
        # Prone, Restrained, or no longer up.
        now = [_find_combatant(live, target.entity_id) for target in target_list]
        up = [
            target
            for target in now
            if target is not None
            and target.hp_current > 0
            and target.entity_id not in live.knocked_out_ids
        ]
        if (not up and cover_origin is None) or _fell(live, actor) or taken == len(parts):
            break
        # So does the attacker: what held it can end with the hit that breaks the
        # Concentration on it.
        actor = _find_combatant(live, actor.entity_id) or actor
        actx = context([target for target in now if target is not None and target.is_alive])
    # SRD 5.2 §Actions in Combat — Hide, break clause: mirrors the PC
    # site. A monster hidden via a prior Hide loses Invisible the
    # moment IT makes an attack roll (no monster gambit currently
    # issues a Hide intent, so this is defensive symmetry, not a
    # reachable path today).
    _break_hide(live, actor.entity_id)
    # ``concentration_max_rounds`` stays on the default (None): no spell is cast
    # here, so a Concentration it starts has no timed expiry.
    _record_effect_lifecycle_links(live, actor, pre_event_count, actx=actx)
    _sync_legendary_resistance(live, pre_event_count)
    return taken


def _other_damage(
    live: _LiveCombat, actor: Combatant, targets: Sequence[Combatant], action: MonsterAction | None
) -> tuple[AttackActivity, bool] | None:
    """The attack whose damage a hit of ``action`` deals instead (``other_damage``), and
    whether the roll's Advantage decides that; ``None`` when what it asks for isn't so."""
    found = other_damage(action) if action is not None else None
    target = _find_combatant(live, targets[0].entity_id) if targets else None
    if found is None or target is None:
        return None
    when, other = found
    now = _find_combatant(live, actor.entity_id) or actor
    holds = {
        "advantage": True,
        "bloodied": now.hp_current * 2 <= now.hp_max,
        "charge": _charged_ft(live, actor.entity_id, target.entity_id) >= 20,
        "grappled": _condition_source_entity(live, target, "grappled") == actor.entity_id,
        "target_bloodied": target.hp_current * 2 <= target.hp_max,
    }
    return (other, when == "advantage") if holds[when] else None


def _charged_ft(live: _LiveCombat, mover_id: str, target_id: str) -> int:
    """How far ``mover_id`` has just walked straight toward ``target_id`` this turn."""

    def away(a: str, b: str) -> int:
        return live.topology.distance_ft(a, b) or 0

    target_zone = live.actor_zone[target_id]
    feet, there = 0, live.actor_zone[mover_id]
    for event in reversed(_current_turn_events(live, mover_id)):
        if isinstance(event, ActorMoved) and event.actor_id == mover_id:
            start, end = event.from_zone, event.to_zone
            closer = away(start, target_zone) - away(end, target_zone)
            straight = away(start, there) == feet + event.distance_ft
            if closer != event.distance_ft or not straight:
                break
            feet += event.distance_ft
        elif isinstance(event, AttackRolled | CombatantMoved):
            break
    return feet


def _favored_by_text(
    live: _LiveCombat, actor: Combatant, targets: Sequence[Combatant], action: MonsterAction | None
) -> dict[str, str]:
    """Per creature that the attack's own text gives it Advantage against, why. SRD 5.2
    Bugbear Warrior: "with Advantage if the target is Grappled by the bugbear"; Hunter
    Shark: "if the target doesn't have all its Hit Points"; Doppelganger: "during the first
    round of each combat"."""
    conditions = [a.activation.condition for a in action.activities] if action is not None else []
    said = next((c for c in conditions if c.startswith("with Advantage")), "")
    favored: dict[str, str] = {}
    for target in targets:
        if "Grappled by" in said:
            if _condition_source_entity(live, target, "grappled") == actor.entity_id:
                favored[target.entity_id] = "target Grappled by the attacker"
        elif "have all its Hit Points" in said:
            if target.hp_current < target.hp_max:
                favored[target.entity_id] = "target is hurt"
        elif "first round" in said and live.round_number == 1:
            favored[target.entity_id] = "first round"
    return favored


def _take_legendary_action(
    live: _LiveCombat, monster: Combatant, chosen: Combatant | None = None
) -> None:
    """SRD 5.2 §Legendary Actions — spend one of ``monster``'s legendary-action
    uses on the entry of its ``legendary_actions`` worth most to it now
    (``monster_choice``), from where it stands.

    An entry with no attack, save or spell of its own that takes one of the stat
    block's actions ("it makes one Rend attack") takes that; the engine doesn't
    make the move such an entry also allows. One the engine can't evaluate is
    reported and another is taken. Only entries whose ``legendary_cost`` is unset
    or ``1`` are considered — the bundled corpus carries no multi-point legendary
    action today (see BACKLOG for the point-pool follow-up).

    ``chosen`` is a host-named target already validated against the same
    pool (``_validated_monster_target``); ``None`` takes the enemy with the fewest Hit
    Points among those it can harm from where it stands.

    Raises ``IntentRejectedError("no_legendary_action", ...)`` when the
    monster's template is unresolvable, no PC target is legal, or nothing
    on the list qualifies.
    """
    slug = live.monster_slug_by_entity.get(monster.entity_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    if template is None:
        raise IntentRejectedError(
            "no_legendary_action",
            f"actor_id={monster.entity_id!r} has no resolvable monster template",
        )
    foes = [chosen] if chosen is not None else _select_monster_targets(live, monster)
    if not foes:
        raise IntentRejectedError(
            "no_legendary_action", f"actor_id={monster.entity_id!r} has no legal target"
        )
    from_here = _FromHere()
    found: tuple[Combatant, MonsterAction, Act] | None = None
    for foe in sorted(foes, key=lambda c: c.hp_current):
        best = _best_legendary_act(live, monster, template, foe, from_here)
        if best is not None and (found is None or best[1].gains):
            found = foe, *best
        if found is not None and found[2].gains:
            break
    if found is None:
        raise IntentRejectedError(
            "no_legendary_action", f"actor_id={monster.entity_id!r} has no usable legendary action"
        )
    target, action, act = found
    _spend_legendary_use(live, monster, action.slug)
    _mark_monster_action_used(live, monster, action)
    _resolve_monster_parts(live, monster, target, _parts_of(act))


def _resolve_construct_attack(
    live: _LiveCombat, owner: Combatant, construct: _Construct, target: Combatant
) -> None:
    """One melee spell attack by ``owner`` from ``construct``'s space against
    ``target``: the owner's spell attack bonus and spellcasting modifier
    (``spell_attack_magnitudes``), its hydration payload and conditions, with
    cover and distance measured from the force. The slot level scales the dice
    and the spell's level makes the hit magical. Draws the d20, then the damage
    dice on a hit, through the ordinary attack path; the one-use Help / Vex /
    Sap grants pop after. The target's readied reactions (Shield) have already
    fired, before the resolution's event slice, as for every attack: inside
    it, C13's fold would record a readied concentration spell as the
    owner's."""
    spec = CONSTRUCTS[construct.spell_id]
    target_list = [target]
    ability = _construct_spellcasting_ability(owner, construct.spell_id)
    attack_bonus, modifier = spell_attack_magnitudes(owner, ability)
    payload = _build_hydration_payload(live)
    pre_event_count = len(live.event_log)
    target_cell = live.actor_zone.get(target.entity_id)
    distance = live.topology.distance_ft(construct.cell, target_cell) if target_cell else None
    geometry = {
        "target_cover": _target_cover_map(
            live, owner.entity_id, target_list, origin_cell=construct.cell
        ),
        "target_distance_ft": {} if distance is None else {target.entity_id: distance},
    }
    actx = build_activity_context(
        owner,
        target_list,
        rng=live.rng,
        event_emitter=_resolution_emitter(live, owner),
        slot_level=construct.slot_level,
        base_spell_level=spec.base_level,
        spellcasting_ability=ability,
        concentration=False,
        source_passive_effects=[],
        spell_book={},
        active_effects=tuple(live.active_effects.get(owner.entity_id, [])),
        **(_monster_context_kwargs(live, owner, target_list, payload) | geometry),
    )
    resolve_activity(
        construct_attack_activity(
            spec,
            slot_level=construct.slot_level,
            attack_bonus=attack_bonus,
            damage_bonus=modifier,
        ),
        actx,
    )
    _consume_attack_roll_grants(live, owner, target_list, pre_event_count)


def _walk_closer(live: _LiveCombat, monster_id: str, target_id: str, range_ft: int) -> None:
    """The movement left over from an act made at a distance: toward the target, for
    the better one that needs to be within ``range_ft`` of it."""
    monster, target_zone = _still_acting(live, monster_id), live.actor_zone.get(target_id)
    target = _find_combatant(live, target_id)
    if monster is None or target_zone is None or target is None or target.hp_current <= 0:
        return
    if live.actor_zone.get(monster_id) is None or _id_reaches(
        live, monster.entity_id, target.entity_id, range_ft
    ):
        return
    # Its action is spent: no Dash.
    walker = monster.model_copy(update={"action_available": False})
    _walk_path(live, monster_id, _plan_closing_route(live, walker, target_zone, range_ft).route)


def _take_monster_bonus_action(
    live: _LiveCombat, monster_id: str, target: Combatant | None, *, named: bool
) -> None:
    """The Bonus Action of ``monster_id``'s stat block worth most to it now, from
    where it ended up: one that attacks, forces a save or casts a harmful spell, at
    its turn's target, or at another when it does nothing there. A target the host
    ``named`` keeps it, unless that one is down."""
    monster = _still_acting(live, monster_id)
    slug = live.monster_slug_by_entity.get(monster_id)
    template = get_lib_loader().get_monster(slug) if slug else None
    if monster is None or template is None or not monster.bonus_action_available:
        return
    own = [a for a in template.actions if a.kind == MonsterActionKind.BONUS_ACTION]
    foes = _select_monster_targets(live, monster) if own else []
    first = [foe for foe in foes if target is not None and foe.entity_id == target.entity_id]
    others = sorted((foe for foe in foes if foe not in first), key=lambda c: c.hp_current)
    from_here = _FromHere()
    for foe in first if first and named else [*first, *others]:
        uses = _measure_uses(live, monster, foe, own, MonsterActionKind.BONUS_ACTION, from_here)
        act = best_act(uses, None, turn_damage(uses, None), _in_reach)
        if act is not None and act.worth > 0:
            _resolve_monster_parts(live, monster, foe, _parts_of(act))
            return


def _help_the_dying(live: _LiveCombat, helper_id: str) -> bool:
    """What an ally the engine plays does for its own side before it fights: a creature
    that makes death saves lies dying, and the ally can walk to where it can help. It
    casts a healing spell of a Bonus Action (a Priest's Divine Aid), and acts as usual
    after that; else, if it is a Humanoid that doesn't want to flee, it tries first aid
    (``_try_to_stabilize``). Whether that took its Action. The other side's creatures
    leave theirs to the host."""
    if helper_id not in live.party_ids:
        return False
    for fallen in [c for c in live.initiative if c.entity_id in live.party_ids]:
        helper = _still_acting(live, helper_id)
        if helper is None:
            return False
        if not _is_dying(live, fallen.entity_id) or fallen.entity_id == helper_id:
            continue
        for action, activity, spell in _healing_casts(live, helper):
            reach = _spell_reach_ft(spell, helper, touch_ft=5)
            healer = _walk_to_help(live, helper, fallen, reach or 0)
            if healer is not None:
                _cast_as_bonus_action(live, healer, fallen, action, activity, spell)
                break
        else:
            if (
                helper.creature_type == "humanoid"
                and not _monster_is_fleeing(helper)
                and (aide := _walk_to_help(live, helper, fallen, 5))
            ):
                _update_combatant(live, helper_id, action_available=False)
                _emit(
                    live,
                    IntentSubmitted(
                        actor_id=helper_id, intent_type="help", target_id=fallen.entity_id
                    ),
                )
                _try_to_stabilize(live, aide, fallen.entity_id)
                return True
    return False


# How much of its Hit Points a creature has left when an ally that can heal thinks of it.
_BADLY_HURT = 0.25


def _heal_the_wounded(live: _LiveCombat, healer_id: str) -> None:
    """An ally the engine plays casts a healing spell of its Bonus Action, if it still has
    both, on itself when it is badly hurt, else on the worst hurt of its side that it
    reaches from where it stands. The dying came first (``_help_the_dying``)."""
    healer = _still_acting(live, healer_id) if healer_id in live.party_ids else None
    casts = _healing_casts(live, healer) if healer is not None else []
    if healer is None or not casts:
        return
    hurt = [
        c
        for c in live.initiative
        if c.entity_id in live.party_ids
        and c.is_alive
        and c.hp_current <= c.hp_max * _BADLY_HURT
        and not _is_dying(live, c.entity_id)
    ]
    hurt.sort(key=lambda c: (c.entity_id != healer_id, c.hp_current / max(1, c.hp_max)))
    for wounded in hurt:
        for action, activity, spell in casts:
            if _id_reaches(
                live,
                healer.entity_id,
                wounded.entity_id,
                _spell_reach_ft(spell, healer, touch_ft=5) or 0,
            ):
                _cast_as_bonus_action(live, healer, wounded, action, activity, spell)
                return


def _cast_as_bonus_action(
    live: _LiveCombat,
    healer: Combatant,
    target: Combatant,
    action: MonsterAction,
    activity: CastActivity,
    spell: Spell,
) -> None:
    _update_combatant(live, healer.entity_id, bonus_action_available=False)
    _resolve_monster_cast(live, healer, target, action, activity, spell)
    _mark_monster_action_used(live, healer, action)


def _walk_to_help(
    live: _LiveCombat, helper: Combatant, fallen: Combatant, range_ft: int
) -> Combatant | None:
    """``helper`` within ``range_ft`` of ``fallen``, walking there without a Dash if it has
    to; ``None`` when it can't get there, or an attack on the way stopped it."""
    if not _id_reaches(live, helper.entity_id, fallen.entity_id, range_ft):
        if not _walks_into_reach(live, helper, fallen, range_ft):
            return None
        there = live.actor_zone[fallen.entity_id]
        _walk_path(live, helper.entity_id, _plan_closing_route(live, helper, there, range_ft).route)
    now = _still_acting(live, helper.entity_id)
    return (
        now
        if now is not None and _id_reaches(live, now.entity_id, fallen.entity_id, range_ft)
        else None
    )
