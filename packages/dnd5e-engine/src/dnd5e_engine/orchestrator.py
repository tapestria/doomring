"""The combat seam — open a combat, drive it turn by turn, close it.

This module owns the engine's stateful combat loop and the registry of running
combats. What it stands on is in ``dnd5e_engine.combat``: the live state, targeting,
the folding of events, a monster's plan. Of what moved there, this module still has what
``__all__`` lists, what it uses itself and what the tests ask it for (``noqa: F401``). Any
other private name is found only in its own part.

Four coroutines are the whole public contract:

- ``start_combat`` — roll initiative, materialize runtime state, return a
  ``CombatHandle`` you thread through every later call.
- ``submit_player_intent`` — validate and resolve one PC intent.
- ``advance_monster_turn`` — run the built-in monster AI for one turn.
- ``end_combat`` — close the encounter and project a ``CombatOutcome``.

Each call emits typed ``CombatEvent`` objects, which
you read with ``narration_events`` (streaming) or ``drain_pending_events``
(pull). Live state is readable only through ``get_live``, which returns an
immutable ``LiveCombatView`` snapshot — the private
``_LiveCombat`` dataclass is never handed out.

How an intent resolves
----------------------
``submit_player_intent`` reads the intent's ``intent_type`` to pick an asset
reference (``weapon_id`` / ``spell_id`` / ``item_id`` / ``feature_id``), fetches
that typed entity through ``get_lib_loader``, and
walks its activities via the per-kind resolvers in
``activities``. Before resolving, it projects the actor's
current active effects and conditions into the resolution context, so passive
attack/damage/save modifiers land uniformly regardless of which game object
triggered the activity.

Scope and constraints worth knowing up front
--------------------------------------------
- **Determinism.** Every in-combat die is drawn from the ``random.Random``
  seeded by ``start_combat(rng_seed=...)``. Same seed + same intent sequence
  reproduces the same combat exactly, independent of global ``random`` state.
- **Movement is one route per intent.** A ``"move"`` intent names any cell;
  the engine walks the cheapest legal route there and prices the whole
  route up front.
- **Reactions are pre-armed.** The engine never pauses mid-resolution to ask a
  host "do you want to react?". A reactor arms a reaction on its own turn with
  a ``"ready"`` intent, and the engine fires it automatically when the trigger
  occurs.
- **Effects are combat-scoped.** They live in memory for the encounter and are
  discarded at ``end_combat``; persisting anything across combats is the host's
  job.

See ``docs/capabilities.md`` for the per-mechanic matrix of what is and is not
resolved today.
"""

from __future__ import annotations

import asyncio
import pickle  # nosec B403
import random
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable, Sequence
from copy import copy
from dataclasses import replace
from typing import Final, Literal

from dnd5e_srd_data.schema.common import CastActivity
from dnd5e_srd_data.schema.item import Weapon
from dnd5e_srd_data.schema.monster import MonsterTraitMechanic

from dnd5e_engine.activities.effects import is_condition_immune
from dnd5e_engine.combat.aiming import _resolve_intent_activities, _wielded
from dnd5e_engine.combat.area_aiming import _AREA_INTENTS, _area_plan, _placed_area
from dnd5e_engine.combat.brutal_strike import brutal_strike_choice
from dnd5e_engine.combat.economy import (
    _classify_action_cost,
    _classify_attack_funding,
    _is_nick_weapon,
    _offhand_window_open,
)
from dnd5e_engine.combat.effect_projection import unread_changes
from dnd5e_engine.combat.effects import (
    _end_grapple,
    _expire_effect,
    _fold_condition_onto_combatant,
    _is_own_unconscious_entry,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.features import _RESOLVED_FEATURE_ACTIVITIES, _intent_feature_invocation
from dnd5e_engine.combat.gates import (
    _conjuration_gate_failure,
    _intent_economy_failure,
    _loading_weapon_already_fired_failure,
    _split_rider,
    _unknown_content_failure,
    _unresolvable_formula_failure,
    _validate_intent_preconditions,
)
from dnd5e_engine.combat.harm import _deal_plain_damage, _hold_own_unconscious
from dnd5e_engine.combat.intents import (
    CombatHandle,
    CombatSeamError,
    Defenses,
    IntentRejectedError,
    PlayerIntent,
    ReactionChoice,
    ReactionOffer,
    UnknownHandleError,
)
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_acts import (
    _eligible_legendary_actor,
    _heal_the_wounded,
    _help_the_dying,
    _resolve_monster_parts,
    _run_monster_turn_start,
    _take_legendary_action,
    _take_monster_bonus_action,
    _walk_closer,
)
from dnd5e_engine.combat.monster_planning import (
    _choose_monster_act,
    _lowest_hp_target,
    _monster_is_fleeing,
    _select_monster_targets,
    _validated_monster_target,
)
from dnd5e_engine.combat.movement import (
    _apply_monster_flee_stance,
    _named_opportunity_attack_weapon,
    _plan_closing_route,
    _run_from_turners,
    _stand_monster_up,
    _still_acting,
    _walk_path,
)
from dnd5e_engine.combat.names import _CUNNING_ACTION, _PATIENT_DEFENSE_FREE, _UNARMED_STRIKE
from dnd5e_engine.combat.opening import (
    _build_foe_combatants,
    _build_pc_combatants,
    _resolve_initiative,
    _resolve_topology,
    _seed_active_effects,
    _seeded_incapacitated_ids,
    _with_group_initiative,
)
from dnd5e_engine.combat.player_act import _resolve_player_intent
from dnd5e_engine.combat.reactions import REACTION_FEATURES
from dnd5e_engine.combat.resources import _hydrate_monster_action_uses
from dnd5e_engine.combat.roster import (
    _clamp_movement_budget,
    _current_actor,
    _find_combatant,
    _makes_death_saves,
    _out_of_the_fight,
    _target_kind_for,
    _turned_by,
    _update_combatant,
    _ways_out,
    can_use_mastery,
)
from dnd5e_engine.combat.simple_acts import _CUNNING_ACTION_ACTIVITIES
from dnd5e_engine.combat.target_gates import (
    _area_target_failure,
    _charmed_target_failure,
    _feature_out_of_range_failure,
    _spell_out_of_range_failure,
)
from dnd5e_engine.combat.targeting import (
    _hostile_adjacent_to_attacker,
    _in_range_with_los,
    _movement_by_cell,
)
from dnd5e_engine.combat.turn import (
    _begin_turn,
    _end_turn_and_advance,
    _hand_off_departed_turn,
    _run_uncommanded_summon_turn,
)
from dnd5e_engine.combat.turn_hooks import _register_default_turn_hooks
from dnd5e_engine.combat.unarmed import _escape_hold
from dnd5e_engine.events import (
    Adjudicated,
    CombatEnded,
    CombatEvent,
    ConditionApplied,
    ConditionRemoved,
    ConditionType,
    DashTaken,
    HealingApplied,
    IntentSubmitted,
    IntentType,
)
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.outcome import CombatOutcome
from dnd5e_engine.rest import (
    FEATURE_USE_COUNTER_PREFIX,  # noqa: F401
)
from dnd5e_engine.rules.conditions import active_condition_names, conditions_block_actions
from dnd5e_engine.specs import Adjudication, EncounterMemberSpec, GridScene, PartyMemberSpec
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect
from dnd5e_engine.views import (
    AreaPreview,
    BonusAttack,
    BonusAttackKind,
    BonusAttackPayment,
    LiveCombatView,
)

_REGISTRY: dict[str, _LiveCombat] = {}

# Builds the one RNG a combat draws every die from. Only the test-support
# ``dnd5e_engine.testing.rng_factory`` swaps it, so a host suite can script or
# record rolls (Initiative included) without patching this module's ``random``.
_rng_factory: Callable[[int], random.Random] = random.Random

#: How many ended combats stay readable after ``end_combat`` (a repeat close,
#: a late ``drain_pending_events`` / ``narration_events`` drain, a last
#: ``get_live``) before the oldest is released, so a long-running host holds a
#: bounded number of them rather than every combat it ever ran.
_ENDED_COMBATS_KEPT: Final = 64
#: The ended combats still in ``_REGISTRY``, oldest first, each with the handle
#: id it was registered under.
_ENDED: deque[tuple[str, _LiveCombat]] = deque()


def _get_live(handle: CombatHandle) -> _LiveCombat:
    live = _REGISTRY.get(handle.handle_id)
    if live is None:
        raise UnknownHandleError(f"No live combat for handle {handle.handle_id!r}")
    return live


# Public read-only live-combat accessor. Host-side resolvers that run alongside
# the engine's dispatch consume this snapshot view of the live state the engine
# owns. Engine-internal callers use _get_live (the private _LiveCombat).
def get_live(handle: CombatHandle) -> LiveCombatView:
    """The fight as it stands now, read-only."""
    return LiveCombatView.from_live(_get_live(handle))


def movement_by_cell(handle: CombatHandle, entity_id: str) -> Callable[[str], int]:
    """How far ``entity_id`` can still walk now, in feet from where it stands, by the cell
    it would take the last step from. Everywhere the same (``movement_remaining``), save
    where an Emanation halves its Speed (``LiveCombatView.emanations``). For a host that
    plans a walk: ``budget_at`` of ``GridTopology.shortest_path`` and
    ``reachable_cells``. It is good until anything moves. ``ValueError`` for a creature
    that isn't in the combat."""
    live = _get_live(handle)
    creature = _find_combatant(live, entity_id)
    if creature is None:
        raise ValueError(f"movement_by_cell: entity_id={entity_id!r} is not in the combat")
    left = creature.movement_remaining
    return _movement_by_cell(live, creature) or (lambda _cell: left)


def resolve_legendary_resistance(handle: CombatHandle, entity_id: str) -> int:
    """SRD 5.2 Legendary Resistance — *"If the monster fails a saving throw,
    it can choose to succeed instead."*

    A PRE-ARMED declaration: the engine has no mid-resolution round-trip to a
    host, so a monster's Legendary Resistance choice must be committed
    BEFORE the save it will convert is even rolled — call this any time
    before submitting the intent that will force ``entity_id``'s save.
    Synchronous (no roll, no I/O): it only arms a declaration that
    ``activities/save_primitive.roll_save`` consults the next time this
    entity's save fails.

    Validates: the combat is live (``IntentRejectedError("combat_ended", …)``,
    mirroring every other seam entry point); ``entity_id`` is an encounter
    member carrying the Legendary Resistance trait
    (``MonsterTraitMechanic.LEGENDARY_RESISTANCE in combatant.trait_mechanics``);
    and its REMAINING per-day pool exceeds the count already armed (arming a
    4th use against a 3/day pool is rejected, not silently capped). On
    success, increments ``live.legendary_resistance_armed[entity_id]`` and
    returns the new armed count; otherwise raises
    ``IntentRejectedError("no_legendary_resistance", …)``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    bearer = _find_combatant(live, entity_id)
    if (
        bearer is None
        or entity_id not in live.encounter_ids
        or MonsterTraitMechanic.LEGENDARY_RESISTANCE not in bearer.trait_mechanics
    ):
        raise IntentRejectedError(
            "no_legendary_resistance",
            f"entity_id={entity_id!r} has no Legendary Resistance trait",
        )
    already_armed = live.legendary_resistance_armed.get(entity_id, 0)
    if bearer.legendary_resistances_remaining <= already_armed:
        raise IntentRejectedError(
            "no_legendary_resistance",
            f"entity_id={entity_id!r} has no unarmed Legendary Resistance use "
            f"left (remaining={bearer.legendary_resistances_remaining}, "
            f"already_armed={already_armed})",
        )
    new_armed = already_armed + 1
    live.legendary_resistance_armed[entity_id] = new_armed
    return new_armed


def get_actor_active_effects(handle: CombatHandle, entity_id: str) -> tuple[ActiveEffect, ...]:
    """Read-only snapshot of one combatant's active effects.

    Public API for host-side resolvers (e.g. a host's own flee or item
    dispatch) that run alongside the engine's own resolution and need to
    see the same active_effects the engine resolvers consume internally. The
    engine is the single source of truth for in-combat effect state; this
    accessor lets the host read it without re-implementing the registry.

    Returns an empty tuple if the handle has no live combat (caller
    should treat as out-of-combat — per spec, no effects apply).
    """
    live = _REGISTRY.get(handle.handle_id)
    if live is None:
        return ()
    return tuple(live.active_effects.get(entity_id, []))


def resolved_feature_activities() -> frozenset[tuple[str, str]]:
    """Every feature activity a ``use_feature`` intent resolves, as
    ``(feature_id, activity_id)`` pairs: the values ``PlayerIntent.feature_id``
    and ``PlayerIntent.activity_id`` take.

    A host reads it to offer only what works. Any other feature activity is
    refused before anything is spent, with a ``CastFailed`` whose reason is
    ``unsupported_activity``, or ``not_in_combat`` for one that takes a minute
    or longer or happens at a rest.

    The answer is the same in every combat and depends on no creature: whether
    one has the feature, a use left, the action to pay for it or a legal target
    is still decided when the intent is submitted. It changes only with the
    engine's version.
    """
    return _RESOLVED_FEATURE_ACTIVITIES | {
        _PATIENT_DEFENSE_FREE,
        *((_CUNNING_ACTION, activity_id) for activity_id in _CUNNING_ACTION_ACTIVITIES),
    }


def hold_opportunity_attacks(handle: CombatHandle, entity_id: str, *, hold: bool) -> None:
    """Whether a creature makes no Opportunity Attacks from now on, at any moment of the combat
    and until the next call says otherwise. SRD 5.2: "You can make an Opportunity Attack", and it
    takes the Reaction, which a player may want for Shield or Deflect Attacks. Costs nothing and
    emits nothing. An id that isn't in the combat raises ``IntentRejectedError``."""
    live = _get_live(handle)
    if _find_combatant(live, entity_id) is None:
        raise IntentRejectedError(
            "actor_not_in_initiative", f"actor_id={entity_id!r} not in initiative order"
        )
    _update_combatant(live, entity_id, holds_opportunity_attacks=hold)


def preview_area(handle: CombatHandle, actor_id: str, intent: PlayerIntent) -> AreaPreview | None:
    """Where ``intent`` would place its area of effect, and whom that would
    affect, were ``actor_id`` to submit it now. Read-only: it emits no events,
    draws no dice and changes nothing, so a host may call it as often as it
    likes, to show who a Fireball would hit before the player commits.

    It runs the selection ``submit_player_intent`` runs, on the live grid: walls
    and Total Cover, each creature's side (summons fight on their owner's),
    whether the area harms or helps, and ``PlayerIntent.excluded_target_ids``.
    The submission's ``AreaTargeted`` reports the same origin, direction and
    creatures.

    Returns ``None`` when the intent places no area:

    - it resolves against named targets: an attack, a single-target spell, a
      counted area whose creatures it names;
    - its template is one the engine can't place (a wall), which affects its
      named target only;
    - its aim would be refused: a target out of range or out of sight, a harmful
      spell aimed at the creature's charmer, a Cone, Cube or Line with no
      direction, an exclusion the area does not allow;
    - the engine does not resolve it: a feature activity ``use_feature`` refuses
      (``resolved_feature_activities``), a spell or an item the dataset does
      not hold, a formula it cannot evaluate.

    It does not check whether the actor could pay for the intent or act now. It
    answers on another creature's turn, and with no action, spell slot, charge
    or use left; the submission still refuses those.

    Raises ``UnknownHandleError`` for an unknown handle, and
    ``IntentRejectedError`` with ``combat_ended`` or ``actor_not_in_initiative``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    actor = _find_combatant(live, actor_id)
    if actor is None:
        raise IntentRejectedError(
            "actor_not_in_initiative", f"actor_id={actor_id!r} not in initiative order"
        )
    if intent.intent_type not in _AREA_INTENTS:
        return None
    intent, _ = _split_rider(intent)
    invocation = _intent_feature_invocation(live, actor, intent) if intent.feature_id else None
    if isinstance(invocation, str):
        return None
    resolved = _resolve_intent_activities(intent, invocation, actor)
    plan = _area_plan(intent, resolved.activities)
    if plan is None or plan.template is None or not plan.places_template:
        return None
    refused = (
        _spell_out_of_range_failure(live, actor_id, intent, resolved.cast_spell)
        or _charmed_target_failure(live, actor_id, actor, intent)
        or _area_target_failure(live, actor, actor_id, intent, invocation)
        or _feature_out_of_range_failure(live, actor_id, intent, invocation)
        or _unknown_content_failure(actor, intent)
        or _unresolvable_formula_failure(live, actor, intent)
    )
    return None if refused else _placed_area(live, actor, intent, plan, plan.template)


def open_bonus_attacks(handle: CombatHandle, actor_id: str) -> tuple[BonusAttack, ...]:
    """The bonus attacks ``actor_id`` could make now, each with what pays for
    it: the Light property's extra attack, a Monk's Bonus Unarmed Strike, and
    the Unarmed Strikes a Flurry of Blows still owes. Read-only: it emits no
    events, draws no dice and changes nothing.

    A host reads it to offer these attacks, or to hold a turn open while one is
    left. To make one, submit an ``attack`` with one of its ``weapon_ids`` and
    ``use_bonus_action=True``. The answer comes from the checks that submission
    runs, so an attack listed here is one it accepts and pays for as
    ``BonusAttack.paid_by`` says. Only the target is left to check: its reach,
    line of sight, or a charmer the creature can't attack.

    The Light extra attack is listed once for each way to pay. Weapons with the
    Nick mastery are paid by the Attack action and stay open once the Bonus
    Action is spent; other Light weapons need the Bonus Action. The weapon the
    creature already swung is listed only when ``Combatant.equipment`` holds a
    second copy of it.

    Empty when there is none, when it is not ``actor_id``'s turn, and for a
    creature that is dead, Incapacitated or in another form. Not listed: a
    Flurry of Blows not used yet (a ``use_feature``), and a spell's repeat
    attack (Spiritual Weapon).

    Raises ``UnknownHandleError`` for an unknown handle, and
    ``IntentRejectedError`` with ``combat_ended`` or ``actor_not_in_initiative``.
    """
    live = _get_live(handle)
    try:
        current = _validate_intent_preconditions(
            live, handle, actor_id, intent=PlayerIntent(intent_type="attack")
        )
    except IntentRejectedError as refused:
        if refused.reason in _NO_BONUS_ATTACK_REASONS:
            return ()
        raise
    loader = get_lib_loader()

    def wielded(weapon_id: str) -> Weapon | None:
        weapon = loader.get_weapon(weapon_id)
        return None if weapon is None else _wielded(weapon, current)

    # Reading every weapon is only worth it while the Light window is open.
    light_weapons = loader.list_slugs("items") if _offhand_window_open(current) else ()
    found: dict[tuple[BonusAttackKind, BonusAttackPayment], list[str]] = {}
    for weapon_id in dict.fromkeys((_UNARMED_STRIKE, *light_weapons)):
        intent = PlayerIntent(intent_type="attack", weapon_id=weapon_id, use_bonus_action=True)
        attack = _bonus_attack_of(live, current, intent, wielded(weapon_id))
        if attack is not None:
            found.setdefault(attack, []).append(weapon_id)
    return tuple(
        BonusAttack(
            kind=kind,
            paid_by=paid_by,
            weapon_ids=tuple(weapon_ids),
            count=current.flurry_strikes_remaining if kind == "flurry" else 1,
        )
        for (kind, paid_by), weapon_ids in found.items()
    )


# The refusals that mean "this creature can make no attack now", which
# ``open_bonus_attacks`` answers with nothing rather than raising.
_NO_BONUS_ATTACK_REASONS: Final[frozenset[str]] = frozenset(
    {"not_actor_turn", "actor_dead", "actor_incapacitated"}
)


def _bonus_attack_of(
    live: _LiveCombat, current: Combatant, intent: PlayerIntent, weapon: Weapon | None
) -> tuple[BonusAttackKind, BonusAttackPayment] | None:
    """The bonus attack this ``attack`` intent would make and what would pay for
    it, or ``None`` for an Attack-action swing or a refused one. Asks what the
    submission asks: the funding (``_classify_attack_funding``) and every
    refusal that does not depend on the target."""
    funding = _classify_attack_funding(current, intent, weapon)
    if funding == "action" or funding == "construct_bonus":
        return None
    refused = (
        _loading_weapon_already_fired_failure(current, current.entity_id, intent, weapon)
        or _conjuration_gate_failure(live, current, intent)
        or _intent_economy_failure(current, intent, _classify_action_cost(intent, None), funding)
    )
    if refused is not None:
        return None
    if funding == "flurry":
        return funding, "already_paid"
    if funding == "light_offhand" and _is_nick_weapon(weapon):
        return funding, "attack_action"
    return funding, "bonus_action"


# ── Public seam ─────────────────────────────────────────────────────────────


async def start_combat(
    *,
    session_id: str,
    party: list[PartyMemberSpec],
    encounter: list[EncounterMemberSpec],
    grid_scene: GridScene,
    rng_seed: int,
    scene_location_id: str = "loc:unknown",
    active_effects: Sequence[ActiveEffect] = (),
    choose_reaction: ReactionChoice | None = None,
    plays_legendary_actions: bool = False,
    hide_takes_action: bool = False,
) -> StartCombatResult:
    """Open a combat, materialize runtime state, kick off the initiative loop.

    Returns a ``StartCombatResult`` envelope wrapping the ``CombatHandle``
    the caller threads through subsequent seam calls and the events emitted
    during open (round-start + first turn-start).

    ``grid_scene`` is the battlefield: every ``zone_id`` on ``party`` and
    ``encounter`` must name one of its in-bounds, unblocked cells.

    An ``encounter`` member seated with ``side="party"`` fights with the
    party (it joins ``party_ids``); at least one member must fight on the
    encounter side, else ``ValueError``. So is an ``entity_id`` two of them
    share: it keys a combatant's cell, Hit Points and turn.

    ``choose_reaction`` is asked when a creature could cast Shield or
    Counterspell and it would matter (``ReactionOffer``); ``True`` casts it there
    and then. Without it only a Reaction armed with a ``"ready"`` intent fires.
    An exception it raises reaches the caller of the act that asked, and leaves
    the combat in the middle of that act: drop the handle and play the combat
    again from its start, with an answer.

    With ``plays_legendary_actions`` each legendary creature of the encounter side takes a
    Legendary Action by itself, "immediately after another creature's turn": before the
    next turn begins, which a host's ``advance_monster_turn(legendary=True)`` comes after.

    With ``hide_takes_action`` the Hide action spends the Action, as the SRD has it. Without
    it Hide is free, once a turn. Cunning Action's Hide spends the Bonus Action either way.
    """
    if not party:
        raise ValueError("start_combat: party must be non-empty")
    if not encounter:
        raise ValueError("start_combat: encounter must be non-empty")
    if not any(e.side == "encounter" for e in encounter):
        raise ValueError(
            "start_combat: encounter must hold at least one member on the encounter side"
        )
    ids = Counter([*(p.entity_id for p in party), *(e.entity_id for e in encounter)])
    if shared := sorted(entity_id for entity_id, count in ids.items() if count > 1):
        raise ValueError(f"start_combat: entity_id used by more than one combatant: {shared}")

    # Hoisted so the SAME instance seeds both the initiative-rolling draws
    # below and every subsequent in-combat draw via ``_LiveCombat.rng``.
    rng = _rng_factory(rng_seed)

    # SRD 5.2 Initiative: "every participant rolls Initiative; they make a
    # Dexterity check". Entities with a fixed int ``initiative`` skip the
    # RNG entirely (zero draws — every host-int-initiative caller keeps its
    # exact pre-C14 draw sequence). ``None`` entities roll in SPEC ORDER
    # (party first, then encounter) so results are reproducible per seed.
    # Creatures of one kind share the roll of the first of them.
    seeded_incapacitated = _seeded_incapacitated_ids(active_effects)
    party = [
        p.model_copy(update={"initiative": _resolve_initiative(p, rng, seeded_incapacitated)})
        for p in party
    ]
    encounter = _with_group_initiative(encounter, rng, seeded_incapacitated)

    # Initiative order: descending by initiative, ties broken by dex then
    # by entity_id for deterministic order. Mirrors the existing session
    # path's deterministic-tie-break convention.
    combatants: list[Combatant] = []
    actor_zone: dict[str, str] = {}
    monster_slug_by_entity: dict[str, str] = {}
    xp_value_by_entity: dict[str, int] = {}
    tracked_hp: dict[str, int] = {}
    tracked_temp_hp: dict[str, int] = {}
    spell_slots_by_entity: dict[str, dict[int, int]] = {}
    pact_slots_by_entity: dict[str, dict[int, int]] = {}
    spells_known_by_entity: dict[str, list[str]] = {}
    spells_prepared_by_entity: dict[str, list[str]] = {}
    custom_counters_by_entity: dict[str, dict[str, dict[str, int]]] = {}
    _build_pc_combatants(
        party,
        combatants,
        actor_zone,
        tracked_hp,
        spell_slots_by_entity,
        pact_slots_by_entity,
        spells_known_by_entity,
        spells_prepared_by_entity,
        custom_counters_by_entity,
    )
    _build_foe_combatants(
        encounter,
        combatants,
        actor_zone,
        tracked_hp,
        monster_slug_by_entity,
        xp_value_by_entity,
    )

    combatants.sort(
        key=lambda c: (-c.initiative, -c.dexterity, c.entity_id),
    )

    topology = _resolve_topology(party, encounter, grid_scene)

    handle_id = f"combat:{session_id}:{rng_seed:08x}"
    live = _LiveCombat(
        handle_id=handle_id,
        session_id=session_id,
        initiative=combatants,
        party_ids={p.entity_id for p in party}
        | {e.entity_id for e in encounter if e.side == "party"},
        encounter_ids={e.entity_id for e in encounter if e.side == "encounter"},
        topology=topology,
        rng=rng,
        event_queue=asyncio.Queue(),
        scene_location_id=scene_location_id,
        scene_sunlight=grid_scene.sunlight,
        actor_zone=actor_zone,
        monster_slug_by_entity=monster_slug_by_entity,
        xp_value_by_entity=xp_value_by_entity,
        tracked_hp=tracked_hp,
        tracked_temp_hp=tracked_temp_hp,
        spell_slots_by_entity=spell_slots_by_entity,
        pact_slots_by_entity=pact_slots_by_entity,
        spells_known_by_entity=spells_known_by_entity,
        spells_prepared_by_entity=spells_prepared_by_entity,
        custom_counters_by_entity=custom_counters_by_entity,
        choose_reaction=choose_reaction,
        plays_legendary_actions=plays_legendary_actions,
        hide_takes_action=hide_takes_action,
        opportunity_attack_weapons={
            pc.entity_id: slug
            for pc in party
            if (slug := _named_opportunity_attack_weapon(pc)) is not None
        },
    )
    # C18 — per-foe limited-use state (recharge actions, N/Day trait uses),
    # hydrated from the same monster template each foe's other stats came
    # from. Absent for foes with no resolvable ``monster_template_slug``.
    for entity_id, slug in monster_slug_by_entity.items():
        monster = get_lib_loader().get_monster(slug)
        if monster is not None:
            live.monster_action_uses_by_entity[entity_id] = _hydrate_monster_action_uses(monster)
    for member in encounter:
        for uses in live.monster_action_uses_by_entity.get(member.entity_id, {}).values():
            for key, left in uses.uses_remaining.items():
                uses.uses_remaining[key] = max(0, left - member.uses_spent.get(key, 0))
    _REGISTRY[handle_id] = live
    _register_default_turn_hooks(live)

    # Seed _LiveCombat.active_effects from the caller: the equipped-magic-item
    # enchantments a host projects, or any other effect it carries in.
    #
    # Lifecycle bookkeeping: in addition to active_effects + combatant
    # conditions, seeded effects must also populate the concentration_chain
    # and conditions_by_effect indexes that runtime EffectApplied events
    # would have set via _record_effect_lifecycle_links. Without this,
    # a seeded concentration effect (Bless cast pre-combat, Hold Person
    # carried over) would never trigger concentration-drop on caster damage
    # and end-of-turn repeat saves would never fire. repeat_save_on_turn_end
    # is NOT seeded here — it requires a failed-save record we don't have
    # at seed time; the next runtime save will repopulate as needed.
    _seed_active_effects(live, active_effects)

    # C12 — a Character HYDRATED into combat already at 0 HP is Unconscious
    # (SRD 5.2 "Dropping to 0 Hit Points"). The runtime fold hangs off the
    # damage path, so without this a host resuming a saved combat with a downed
    # PC would get a PC that can act. ``_fold_condition_onto_combatant`` writes
    # BOTH condition stores, so the host-facing ``active_conditions`` view
    # agrees with ``Combatant.conditions``. The condition write itself is
    # state-only, no event — this is hydration of a state the host already
    # knows about, not a transition — and the death-save state stays exactly
    # as the host supplied it (the condition is what makes
    # ``_maybe_roll_death_save`` fire on the PC's turn; no failure is charged
    # here). Since C13, though, ``_fold_condition_onto_combatant`` also drops
    # concentration for any condition that implies Incapacitated (SRD 5.2:
    # "No Concentration. Your Concentration is broken."), so a 0-HP-hydrated
    # PC with a pre-seeded concentration effect on their sheet DOES emit here
    # — ``ConcentrationDropped`` / ``EffectExpired`` / ``ConditionRemoved`` —
    # which is SRD-correct, not a regression of the "no event" note above;
    # those events reach the queue (``narration_events``), not
    # ``StartCombatResult.events``, which only captures the seeding-loop slice
    # further up this function. Monsters are excluded — a monster at 0 HP is
    # dead, never Unconscious.
    for c in list(live.initiative):
        if _makes_death_saves(c) and c.is_alive and c.hp_current <= 0:
            _fold_condition_onto_combatant(live, c.entity_id, "unconscious")
            _hold_own_unconscious(live, c.entity_id)

    # C12 — the seeded conditions may already zero or reduce a Speed; project
    # every combatant's opening movement budget before the first turn opens.
    for c in list(live.initiative):
        _clamp_movement_budget(live, c.entity_id)

    # Emit the round-start + first turn-start so a consumer of
    # ``narration_events`` sees combat actually open. The evaluator
    # itself is invoked only from inside ``submit_player_intent`` once
    # an intent arrives — this matches the scaffold's
    # "RuntimeContext per evaluation" frozen-context model.
    start_events: list[CombatEvent] = []
    live.event_listeners.append(start_events.append)
    try:
        _begin_turn(live, new_round=True)
    finally:
        live.event_listeners.remove(start_events.append)

    return StartCombatResult(
        handle=CombatHandle(handle_id=handle_id),
        events=start_events,
    )


async def submit_player_intent(
    handle: CombatHandle,
    actor_id: str,
    intent: PlayerIntent,
) -> None:
    """Accept a PC intent for the current turn, validate it, resolve it.

    Validation:
      - ``actor_id`` must be in the live combat's initiative order
      - it must currently be ``actor_id``'s turn
      - combat must not have ended

    On success: emit ``IntentSubmitted``, fetch the typed entity for the
    intent from the lib loader, and walk its activities through the per-kind
    resolvers under ``activities``, emitting the resulting
    ``CombatEvent`` stream.

    Every accepted intent, of every type, emits exactly one
    ``IntentSubmitted`` for ``actor_id``, before any other event of the call.
    A refused one emits none: it raises ``IntentRejectedError``, or emits one
    ``CastFailed`` / ``AttackFailed`` / ``MoveFailed`` as its only event, with
    nothing spent. Accepted is not successful: a cast that is countered emits
    ``CastFailed`` after its ``IntentSubmitted``, its casting time spent.
    """
    live = _get_live(handle)
    current = _validate_intent_preconditions(live, handle, actor_id, intent=intent)
    live.submitted_intent = intent
    try:
        await _resolve_player_intent(live, current, actor_id, intent)
    finally:
        live.submitted_intent = None


async def advance_monster_turn(
    handle: CombatHandle,
    *,
    legendary: bool = False,
    actor_id: str | None = None,
    target_id: str | None = None,
) -> None:
    """Drive one monster turn through typed selection + the Activity resolver.

    Validation mirrors ``submit_player_intent``:

      - combat must not have ended
      - the current actor must be a non-Character entity (Monster /
        NPC); calling on a PC turn raises ``IntentRejectedError`` so
        a host can branch on it

    Selection: ``_plan_monster_act`` takes the act of the typed ``Monster``
    (fetched from the lib loader by ``monster_template_slug``) that is worth most
    to it, for the reasons in ``activities.monster_choice``; one of its Bonus
    Actions follows (``_take_monster_bonus_action``). Targeting
    (``_choose_monster_act``): of the enemies it can harm this turn the one with the
    fewest Hit Points, first in initiative order on a tie; when it can harm none, the
    one with the fewest that it can walk to. The pool is the party's members and the
    summons they own, a charmer excepted (``_select_monster_targets``). A creature
    held in a Grapple that can harm nobody from there tries to escape. An ally of the
    party first helps a dying one (``_help_the_dying``), or with a healing spell left itself or a
    badly hurt one (``_heal_the_wounded``), before it thinks of fleeing.
    ``target_id`` names the target instead: the monster walks toward it
    (Dashing when it must) and attacks it, or targets it with a stat-block
    cast. It must be in the same pool; any other id, and any id on a
    summon's turn, raises ``IntentRejectedError("target_invalid", ...)``
    before the turn starts, so nothing is rolled, spent or emitted. A dead,
    fleeing or Incapacitated monster still validates it, then passes. An
    area resolves against the creatures its best aim affects either way
    (``_resolve_monster_parts``).
    Resolution: each returned ``Activity`` runs through
    ``resolve_activity`` against a context
    built by ``build_activity_context`` — the same typed path as the PC
    turn.

    An act whose formulas the engine can't evaluate is refused before anything
    is spent on it, as a submitted cast is: ``CastFailed`` with
    ``action_slug`` names it, and the monster takes its next choice.

    On dead monsters, an unresolvable slug, or no usable action (flee
    threshold, no attack, no PC targets), the orchestrator records
    ``IntentSubmitted(pass)`` and advances the turn without resolving any
    activity.

    ``legendary=True`` (C18 §Monster action economy) takes a SEPARATE path:
    a host calls this ANY time another creature's turn has just ended
    (including a PC's) to let one eligible encounter member spend a
    legendary action. It spends no action economy and ends no turn — see
    ``_eligible_legendary_actor`` and ``_take_legendary_action``. It changes
    the turn order only through a departure (C21): a summon it drops leaves
    the initiative order, shifting ``current_turn_index`` when it sat before
    the pointer, and when that summon was the current actor (its turn begun,
    nothing done yet) the next creature's turn opens once the legendary
    action has resolved — ``TurnStarted``, ``TurnPhase``, its turn-start
    hooks and death save, but no ``TurnEnded`` and no new window
    (``_hand_off_departed_turn``). ``actor_id`` picks a specific encounter
    member (else the first eligible one in initiative order); both raise
    ``IntentRejectedError("no_legendary_action", ...)`` when nothing
    qualifies right now. ``target_id`` is validated against the chosen
    member's pool the same way, before ``LegendaryActionUsed``.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")

    if legendary:
        monster = _eligible_legendary_actor(live, actor_id)
        chosen = _validated_monster_target(live, monster, target_id)
        _take_legendary_action(live, monster, chosen)
        _hand_off_departed_turn(live, turn_began=False)
        return

    current = _current_actor(live)
    if current.entity_type == "Character":
        raise IntentRejectedError(
            "not_actor_turn",
            f"current_turn={current.entity_id!r} is a Character, not a monster",
        )
    host_target = _validated_monster_target(live, current, target_id)

    # C18 §Monster action economy — legendary-action reset, recharge rolls,
    # regeneration. Runs once per driven turn regardless of the flee/
    # incapacitated gate below (SRD ties these to turn start, not to
    # whether the monster acts); a dead monster has no turn start at all.
    _run_monster_turn_start(live, current)
    # ``current`` is a snapshot from before the turn start. Regeneration heals
    # there, and SRD 5.2 Knocking Out a Creature wakes a creature that "regains
    # any Hit Points", so everything below decides on the creature as it is now.
    current = _stand_monster_up(live, _current_actor(live))

    # SRD 5.2 Summon Dragon: "It obeys your verbal commands (no action
    # required by you). If you don't issue any, it takes the Dodge action
    # and uses its movement to avoid danger." A summon never reaches the
    # monster AI below: its own turn is either a command already resolved
    # through ``submit_player_intent`` or this uncommanded Dodge/pass.
    if current.entity_id in live.summons:
        _run_uncommanded_summon_turn(live, current)
        return

    if current.is_alive and current.hp_current > 0 and _turned_by(live, current.entity_id):
        _run_from_turners(live, current)
        current = _current_actor(live)

    # SRD 5.2 Maze: "You banish a creature ... into a labyrinthine demiplane", where
    # there is nobody to harm or to help.
    lost = any(hold.way.spell_id == "maze" for hold in _ways_out(live, current))
    helped = False
    if host_target is None and not lost:
        helped = _help_the_dying(live, current.entity_id)
        _heal_the_wounded(live, current.entity_id)
    current = _current_actor(live)

    # Dead / unconscious monsters skip with a no-op record. A fleeing one joins
    # them below, once it has run.
    skip_to_record_pass = (
        not current.is_alive
        or current.hp_current <= 0
        # SRD 5.2 Incapacitated — the monster takes no action this turn.
        or conditions_block_actions(active_condition_names(current.conditions))
    )

    # Every living enemy, a summon included. Empty degrades to pass. SRD 5.2
    # Charmed — "You can't attack the charmer or target the charmer with
    # damaging abilities or magical effects" — is folded into
    # ``_select_monster_targets``. Knock-on, accepted deliberately:
    # ``enemies`` is also the threat list ``_execute_flee_retreat``
    # measures distance against, so a charmed FLEEING monster no longer
    # counts its charmer as someone to run from. Flavour-defensible (you do
    # not flee the creature that has charmed you) and SRD-silent, but it is
    # a second consequence of this one filter.
    enemies = _select_monster_targets(live, current)
    if not enemies and host_target is None:
        skip_to_record_pass = True

    # ── Fleeing retreat ──────────────────────────────────────────
    # A live monster over the flee threshold spends its movement putting
    # distance between itself and the nearest threat BEFORE the pass is
    # recorded. It does nothing else, so the turn still collapses to
    # ``IntentSubmitted(intent_type="pass")`` — but now with real
    # ``ActorMoved`` events preceding it (reusing ``"pass"``;
    # no new IntentType is minted). Dead/unconscious monsters never retreat.
    # One that an enemy beside it has at bay fights from where it stands.
    current = _apply_monster_flee_stance(live, current, enemies)
    skip_to_record_pass = skip_to_record_pass or current.has_fled
    # First aid, or its escape from what held it before it ran, was its action.
    escaping = helped or (current.has_fled and not current.action_available)
    foes = [host_target] if host_target is not None else enemies

    chosen_target: Combatant | None = _lowest_hp_target(foes)
    plan = None
    if not skip_to_record_pass and not lost and not helped:
        if _monster_is_fleeing(current):
            chosen_target, plan = _choose_monster_act(live, current, foes, ("here",))
            plan = plan and replace(plan, rather_ft=None)
        else:
            chosen_target, plan = _choose_monster_act(live, current, foes)
    wanted_ft = plan.reach_ft if plan is not None else None

    # When the plan's act is out of range, the monster walks toward the target
    # along the route ``_plan_closing_route`` picks (a free cell in range; enemy
    # spaces avoided), paying each step's cost out of its per-turn movement
    # budget. Movement is planned and executed BEFORE ``IntentSubmitted`` is
    # emitted so the recorded intent_type reflects what the monster actually does
    # this turn — ``"attack"`` when it can act from where it ends, ``"pass"`` when
    # it spent the turn closing the gap.
    # SRD §Actions in Combat, Dash — set when the gambit below spends the
    # monster's Action on a Dash to close a gap it couldn't otherwise
    # cross. Dash IS the Action this turn (SRD action economy: one Action
    # per turn), so no Attack fires in the same turn a Dash was taken —
    # mirrors ``_handle_dash``'s Action-consuming default (the PC path also
    # supports a Rogue Cunning-Action Dash; monsters have no such
    # bonus-action gambit today, so this is always the base Action).
    dashed_this_turn = False
    if plan is not None and chosen_target is not None:
        monster_range_ft = plan.reach_ft
        attacker_zone = live.actor_zone.get(current.entity_id)
        target_zone = live.actor_zone.get(chosen_target.entity_id)
        if (
            monster_range_ft is not None
            and attacker_zone is not None
            and target_zone is not None
            and not _in_range_with_los(live.topology, attacker_zone, target_zone, monster_range_ft)
        ):
            walk = _plan_closing_route(live, current, target_zone, monster_range_ft)
            dashed_budget = walk.dashed_budget
            if dashed_budget is not None:
                dashed_this_turn = True
                live.dashes_this_turn += 1
                _update_combatant(
                    live,
                    current.entity_id,
                    action_available=False,
                    movement_remaining=dashed_budget,
                )
                _emit(
                    live,
                    DashTaken(
                        actor_id=current.entity_id,
                        doubled_movement_remaining=dashed_budget,
                        budget_consumed="action",
                    ),
                )
            # Walk the planned route; a step that can't be taken (the budget,
            # or an opportunity attack that stopped the monster) ends the walk.
            # An attack may stop it on an ally's cell it was passing through:
            # it did not choose to end there.
            _walk_path(live, current.entity_id, walk.route)
            # What it can do from there: an area it can aim now, a throw when the
            # walk fell short of its reach, an attack on whoever stopped it.
            walker = _still_acting(live, current.entity_id)
            plan = None
            if walker is not None and not dashed_this_turn:
                foe, plan = _choose_monster_act(live, walker, foes, ("here",))
                chosen_target = foe if plan is not None else chosen_target

    # What holds it keeps it from everybody it could harm, or it can harm nobody at all.
    if plan is None and not dashed_this_turn and not escaping:
        held = _still_acting(live, current.entity_id)
        escaping = held is not None and _escape_hold(live, held)
        if escaping and chosen_target is not None and wanted_ft is not None:
            _walk_closer(live, current.entity_id, chosen_target.entity_id, wanted_ft)

    # A monster an opportunity attack dropped does nothing more; its turn still
    # goes through IntentSubmitted(pass) and TurnEnded.
    intent_type: IntentType = "dash" if dashed_this_turn else "pass"
    if plan is not None:
        casts = all(isinstance(activity, CastActivity) for _, activity in plan.parts)
        intent_type = "cast_spell" if casts else "attack"
    if not escaping:
        _emit(
            live,
            IntentSubmitted(
                actor_id=current.entity_id,
                intent_type=intent_type,
                target_id=chosen_target.entity_id if chosen_target is not None else None,
            ),
        )

    if plan is not None and chosen_target is not None:
        # Re-read the actor snapshot — the walk above may have
        # rebuilt the initiative slot with decremented movement_remaining;
        # the resolver runs against the post-move Combatant.
        current = next(c for c in live.initiative if c.entity_id == current.entity_id)
        _resolve_monster_parts(live, current, chosen_target, plan.parts)
        # Who stands beside it holds it there: walking off would only give them an attack.
        if plan.rather_ft is not None and not _hostile_adjacent_to_attacker(live, current):
            _walk_closer(live, current.entity_id, chosen_target.entity_id, plan.rather_ft)
    if not skip_to_record_pass:
        _take_monster_bonus_action(
            live, current.entity_id, chosen_target, named=host_target is not None
        )

    _end_turn_and_advance(live, current.entity_id)


def adjudicate(handle: CombatHandle, adjudication: Adjudication) -> None:
    """Change a creature by the host's word instead of the rules: a last resort,
    for a rule this engine doesn't resolve or something no rule covers.

    Emits ``Adjudicated`` with the reason first, so a log shows what the engine
    didn't decide, then the usual events. What the change causes follows the
    rules: Resistance, Immunity and Temporary Hit Points, a Concentration save,
    death. Nobody is credited with a death. It takes no turn and no action, and
    may come at any point between two calls.

    ``IntentRejectedError``: ``combat_ended``, or ``target_invalid`` for a
    creature that isn't there or is dead, one immune to the condition, and a
    condition to end that it doesn't have or that an effect still imposes. What a
    stat-block action imposed the host may end: how it ends early is often in the
    action's text alone ("a creature within 5 feet of it takes an action to wake
    it")."""
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    target = _find_combatant(live, adjudication.target_id)
    if target is None or not target.is_alive:
        raise IntentRejectedError(
            "target_invalid", f"target_id={adjudication.target_id!r} is not a living creature here"
        )
    if adjudication.condition is not None:
        _check_adjudicated_condition(live, target, adjudication.kind, adjudication.condition)
    _emit(live, Adjudicated(target_id=target.entity_id, reason=adjudication.reason))
    if adjudication.kind == "damage" and adjudication.damage_type is not None:
        _deal_plain_damage(
            live,
            target,
            adjudication.amount,
            adjudication.damage_type,
            source_id="adjudication",
        )
    elif adjudication.kind == "healing":
        _emit(live, HealingApplied(target_id=target.entity_id, amount=adjudication.amount))
    elif adjudication.kind == "condition" and adjudication.condition is not None:
        _emit(live, ConditionApplied(target_id=target.entity_id, condition=adjudication.condition))
    elif adjudication.condition is not None:
        for effect in _action_effects_imposing(live, target, adjudication.condition):
            if effect.origin.startswith("grapple:"):
                _end_grapple(live, target.entity_id, effect.id)
            else:
                _expire_effect(live, effect, "dispelled")
        _emit(live, ConditionRemoved(target_id=target.entity_id, condition=adjudication.condition))
    _hand_off_departed_turn(live)


def _action_effects_imposing(
    live: _LiveCombat, target: Combatant, condition: str
) -> list[ActiveEffect]:
    """The effects that keep ``condition`` on ``target`` and come from a
    stat-block action (``_impose_action_condition``)."""
    return [
        effect
        for effect in live.active_effects.get(target.entity_id, [])
        if condition in effect.statuses
        and effect.origin.startswith(("action:", "grapple:"))
        and not effect.origin.startswith("grapple:unarmed-strike:")
    ]


def _check_adjudicated_condition(
    live: _LiveCombat, target: Combatant, kind: str, condition: ConditionType
) -> None:
    held = [ac for ac in target.conditions if ac.condition == condition]
    effects = {effect.id for effect in live.active_effects.get(target.entity_id, [])} - {
        effect.id for effect in _action_effects_imposing(live, target, condition)
    }
    why = ""
    if kind == "condition":
        if is_condition_immune(target, condition):
            why = f"is immune to {condition}"
        elif held:
            why = f"is already {condition}"
    elif kind == "end_condition":
        if not held:
            why = f"is not {condition}"
        elif any(
            ac.source_effect_id in effects or _is_own_unconscious_entry(live, target.entity_id, ac)
            for ac in held
        ):
            why = f"stays {condition}: what causes it is still there"
    if why:
        raise IntentRejectedError("target_invalid", f"{target.name} {why}")


def drain_pending_events(handle: CombatHandle) -> list[CombatEvent]:
    """Non-blocking drain of currently queued events for ``handle``.

    A host uses it to pump events emitted during a single
    ``submit_player_intent`` / ``advance_monster_turn`` call out to the
    broadcast layer without blocking on ``narration_events`` (which only
    terminates when ``end_combat`` enqueues its sentinel).

    The sentinel ``None`` (enqueued by ``end_combat``) is preserved on the
    queue so an in-flight ``narration_events`` consumer still terminates;
    it is not returned to the caller.
    """
    live = _get_live(handle)
    out: list[CombatEvent] = []
    while True:
        try:
            ev = live.event_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if ev is None:
            # Sentinel — put it back so any active ``narration_events``
            # consumer still sees the terminator and exits cleanly.
            live.event_queue.put_nowait(None)
            break
        out.append(ev)
    return out


async def narration_events(
    handle: CombatHandle,
) -> AsyncIterator[CombatEvent]:
    """Stream the combat's events to the narrator.

    The iterator terminates when ``end_combat`` or ``release_combat`` is called:
    either puts a sentinel ``None`` on the queue, and we stop on receiving it.
    """
    live = _get_live(handle)
    while True:
        event = await live.event_queue.get()
        if event is None:
            return
        yield event


def _derive_ended_reason(live: _LiveCombat) -> Literal["victory", "defeat_tpk", "flee", "forced"]:
    """SRD §Combat resolution — derive ``ended_reason`` from final tracked state.

    A creature is out of the fight when it is dead or knocked out (SRD 5.2
    Knocking Out a Creature), on either side, and a hostile at 0 Hit Points.

    - every encounter member out → victory
    - every party member out → defeat_tpk
    - every foe still in the fight has fled (``Combatant.has_fled``) or is turned → flee
    - otherwise → forced (caller closed mid-combat)
    """
    out = _out_of_the_fight(live)
    if live.encounter_ids and live.encounter_ids <= out:
        return "victory"
    if live.party_ids and live.party_ids <= out:
        return "defeat_tpk"
    living_foes = [
        c for c in live.initiative if c.entity_id in live.encounter_ids and c.entity_id not in out
    ]
    if living_foes and all(c.has_fled or _turned_by(live, c.entity_id) for c in living_foes):
        return "flee"
    return "forced"


def _project_outcome(live: _LiveCombat) -> CombatOutcome:
    """Fold ``_LiveCombat`` event-derived running state into a ``CombatOutcome``.

    Residual HP / temp HP — from the tracked dicts updated by ``_emit``, less
    a still-running Polymorph's own grant.
    Carried conditions — every still-active ``ConditionApplied`` for a
    surviving combatant. Carried-effect duration is taken from the most
    recent ``EffectApplied`` (the duration the effect was registered with).
    Deaths — the ordered ``DeathRecord`` list synthesized in ``_emit``.
    XP — SRD §Encounter XP, summed across dead or knocked-out encounter
    members and divided equally among surviving PCs (a solo PC takes the full
    total).
    Loot drops — dropped from this seam's projection (loot tables aren't
    plumbed into ``EncounterMemberSpec`` yet); a host looks up a monster's
    ``loot_table`` itself.
    Expended resources — accumulated from ``EffectApplied`` with
    ``is_concentration=True`` during the combat.
    """
    residual_hp = {eid: hp for eid, hp in live.tracked_hp.items() if eid in live.party_ids}
    # Effects end with the combat, and a live Polymorph's own Temporary Hit
    # Points "vanish if any remain when the spell ends" (SRD 5.2), as
    # ``_revert_transform_on_expiry`` empties them when it ends in combat.
    vanishing = {eid for eid, t in live.transforms.items() if t.clears_temp_hp_on_end}
    residual_temp_hp = {
        eid: thp
        for eid, thp in live.tracked_temp_hp.items()
        if eid in live.party_ids and thp > 0 and eid not in vanishing
    }

    # SRD 5.2 Experience Points: "XP is awarded for defeating the monster in
    # combat or otherwise neutralizing it." A foe dead, down or still knocked out is
    # worth its XP; the total is divided among surviving characters, and a
    # party-side ally takes no share.
    neutralized = _out_of_the_fight(live)
    total_xp = sum(
        live.xp_value_by_entity.get(eid, 0) for eid in neutralized if eid in live.encounter_ids
    )
    surviving_pcs = [
        eid
        for eid in live.party_ids
        if eid not in live.dead_ids and _target_kind_for(live, eid) == "character"
    ]
    xp_awarded: dict[str, int] = {}
    if total_xp > 0 and surviving_pcs:
        per_pc = total_xp // len(surviving_pcs)
        if per_pc > 0:
            xp_awarded = {pc: per_pc for pc in surviving_pcs}

    return CombatOutcome(
        handle_id=live.handle_id,
        ended_reason=_derive_ended_reason(live),
        deaths=[record.model_copy() for record in live.deaths_recorded],
        residual_hp=residual_hp,
        residual_temp_hp=residual_temp_hp,
        xp_awarded=xp_awarded,
        expended_resources={k: dict(v) for k, v in live.expended_resources.items()},
        knock_outs=[record.model_copy() for record in live.knock_outs],
    )


async def end_combat(handle: CombatHandle) -> EndCombatResult:
    """Close the combat and return the projected outcome.

    Idempotent: calling twice returns the same outcome (with an empty
    ``events`` list on subsequent calls — the close events were only
    emitted once on the first invocation), no re-emission of events. The
    ended combat stays readable — a repeat ``end_combat``, ``get_live``,
    ``drain_pending_events``, ``narration_events`` — until
    ``_ENDED_COMBATS_KEPT`` later combats have ended; its handle then raises
    ``UnknownHandleError`` (``_keep_ended``).
    """
    live = _get_live(handle)
    surviving = tuple(eff for target_list in live.active_effects.values() for eff in target_list)
    # An ended combat stays readable, so every caller gets its own copy of
    # the kept outcome.
    if live.ended and live.final_outcome is not None:
        return EndCombatResult(
            outcome=live.final_outcome.model_copy(deep=True),
            events=[],
            final_active_effects=surviving,
        )

    outcome = _project_outcome(live)
    end_events: list[CombatEvent] = []
    live.event_listeners.append(end_events.append)
    try:
        _emit(live, CombatEnded(reason=outcome.ended_reason))
    finally:
        live.event_listeners.remove(end_events.append)
    # Sentinel to terminate any active ``narration_events`` consumers.
    live.event_queue.put_nowait(None)

    live.ended = True
    live.final_outcome = outcome
    _keep_ended(live)
    # Re-snapshot after CombatEnded emission in case any listener mutated
    # the active_effects registry (e.g. expire handler).
    surviving = tuple(eff for target_list in live.active_effects.values() for eff in target_list)
    return EndCombatResult(
        outcome=outcome.model_copy(deep=True),
        events=end_events,
        final_active_effects=surviving,
    )


def _keep_ended(live: _LiveCombat) -> None:
    """Record ``live`` as ended and release the oldest ended combat beyond
    ``_ENDED_COMBATS_KEPT``. A live combat is never released, and neither is a
    new combat a later ``start_combat`` registered under a reused handle id
    (``combat:<session>:<seed>``): only the very combat that ended leaves."""
    live.topology.forget()  # megabytes, on a big map
    _ENDED.append((live.handle_id, live))
    while len(_ENDED) > _ENDED_COMBATS_KEPT:
        handle_id, ended = _ENDED.popleft()
        if _REGISTRY.get(handle_id) is ended:
            del _REGISTRY[handle_id]


def release_combat(handle: CombatHandle) -> None:
    """Let go of a combat at once, live or ended: its handle is unknown from now on.

    For a host that needs no outcome, or has read it. No event is emitted, and no
    memory stays taken, as an ended combat's does (``_ENDED_COMBATS_KEPT``). A
    running ``narration_events`` stream ends. An unknown handle is no error.
    """
    live = _REGISTRY.pop(handle.handle_id, None)
    if live is None:
        return
    if live.ended:
        kept = [entry for entry in _ENDED if entry[1] is not live]
        _ENDED.clear()
        _ENDED.extend(kept)
    else:
        live.event_queue.put_nowait(None)


# What a frozen combat leaves out: the host's own callbacks, and the queue, which is empty.
_NOT_FROZEN: Final = frozenset({"choose_reaction", "event_listeners", "event_queue"})


def freeze_combat(handle: CombatHandle) -> bytes:
    """The whole combat as bytes, its dice included. ``thaw_combat`` makes a combat of
    them that goes on exactly as this one would. This one stays as it is.

    For a host that keeps no combat open between two calls. Keep the bytes in the
    memory of the process that made them: they are a pickle of private state, so
    reading them from a file, a database or a caller would let whoever wrote them run
    code, and any release of the engine may change what is in them. To save a combat,
    store its specs, its seed and its intents, and play them again.

    Freeze between two acts, with every event drained (``ValueError`` otherwise). An
    ended combat raises ``IntentRejectedError("combat_ended", …)``. One that an
    exception of ``choose_reaction`` left in the middle of an act freezes in the
    middle of it, and is no more use thawed than before.
    """
    live = _get_live(handle)
    if live.ended:
        raise IntentRejectedError("combat_ended", f"handle={handle.handle_id}")
    if not live.event_queue.empty():
        raise ValueError("freeze_combat: drain the events first")
    ground = copy(live.topology)
    ground.forget()  # megabytes, on a big map
    state = {name: value for name, value in vars(live).items() if name not in _NOT_FROZEN}
    return pickle.dumps(state | {"topology": ground}, pickle.HIGHEST_PROTOCOL)


def thaw_combat(frozen: bytes, *, choose_reaction: ReactionChoice | None = None) -> CombatHandle:
    """A new combat from the bytes of ``freeze_combat``, with a handle of its own. The
    same bytes thaw any number of times. No event is emitted, and ``choose_reaction``
    is asked from now on, as in ``start_combat``. Only for bytes that this process
    froze itself."""
    live = _LiveCombat(
        **pickle.loads(frozen),  # nosec B301
        event_queue=asyncio.Queue(),
        choose_reaction=choose_reaction,
    )
    live.handle_id = f"combat:{live.session_id}:{uuid.uuid4().hex}"
    _REGISTRY[live.handle_id] = live
    return CombatHandle(handle_id=live.handle_id)


def _reset_registry_for_tests() -> None:
    """Wipe the in-memory registry. Test-only — no production caller.

    Pytest's per-function isolation runs each test against fresh module
    state by convention, but the registry is module-global by design
    here. This helper lets boundary
    tests start from a clean slate.
    """
    _REGISTRY.clear()
    _ENDED.clear()


__all__ = [
    "REACTION_FEATURES",
    "AreaPreview",
    "BonusAttack",
    "CombatHandle",
    "CombatSeamError",
    "Defenses",
    "EncounterMemberSpec",
    "EndCombatResult",
    "GridScene",
    "IntentRejectedError",
    "LiveCombatView",
    "PartyMemberSpec",
    "PlayerIntent",
    "ReactionOffer",
    "StartCombatResult",
    "UnknownHandleError",
    "adjudicate",
    "advance_monster_turn",
    "brutal_strike_choice",
    "can_use_mastery",
    "drain_pending_events",
    "end_combat",
    "freeze_combat",
    "get_actor_active_effects",
    "get_live",
    "hold_opportunity_attacks",
    "narration_events",
    "open_bonus_attacks",
    "preview_area",
    "release_combat",
    "resolved_feature_activities",
    "start_combat",
    "submit_player_intent",
    "thaw_combat",
    "unread_changes",
]


from dnd5e_engine.results import EndCombatResult, StartCombatResult  # noqa: E402

StartCombatResult.model_rebuild()
EndCombatResult.model_rebuild()
