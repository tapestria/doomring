"""Test-support seam for host suites driving and inspecting live combat.

The orchestrator keeps its live-combat registry and event-emission helpers
private (underscore-prefixed) because they are not part of the combat seam's
narrative contract. Host test suites legitimately need a few of these internals
to drive and inspect live combat without re-implementing the registry. This
module is the single sanctioned access point for them, so test code never
reaches into the engine's private attributes across the package boundary. A
private name that a test drives directly is here under the same name without
its underscore, so that only this module knows where the engine keeps it.

Names here are test-support only and must not be used by production. The
read-only live-combat accessor that production host code may use is public on
``dnd5e_engine.orchestrator`` (``get_live``), not here.
"""

from __future__ import annotations

import random
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from dnd5e_engine import orchestrator
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.event_folding import (
    _ANCHOR_FLAG as ANCHOR_FLAG,
)
from dnd5e_engine.combat.event_folding import (
    _anchor_identity as anchor_identity,
)
from dnd5e_engine.combat.event_folding import (
    _drop_concentration as drop_concentration,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.event_folding import (
    _emit_apply_damage as emit_apply_damage,
)
from dnd5e_engine.combat.event_folding import (
    _end_transform as end_transform,
)
from dnd5e_engine.combat.event_folding import (
    _fold_condition_onto_combatant as fold_condition_onto_combatant,
)
from dnd5e_engine.combat.event_folding import (
    _impose_grapple as impose_grapple,
)
from dnd5e_engine.combat.event_folding import (
    _leave_roster as leave_roster,
)
from dnd5e_engine.combat.event_folding import (
    _record_death as record_death,
)
from dnd5e_engine.combat.event_folding import (
    _record_effect_lifecycle_links as record_effect_lifecycle_links,
)
from dnd5e_engine.combat.event_folding import (
    _sync_legendary_resistance as sync_legendary_resistance,
)
from dnd5e_engine.combat.intents import ReactionTrigger
from dnd5e_engine.combat.live_state import (
    _Construct as Construct,
)
from dnd5e_engine.combat.live_state import (
    _LiveCombat as LiveCombat,
)
from dnd5e_engine.combat.live_state import (
    _PendingReaction as PendingReaction,
)
from dnd5e_engine.combat.live_state import (
    _Summon as Summon,
)
from dnd5e_engine.combat.live_state import (
    _Transform as Transform,
)
from dnd5e_engine.orchestrator import (
    _MOVE_MARK_EFFECT_ID as MOVE_MARK_EFFECT_ID,
)
from dnd5e_engine.orchestrator import (
    _REGISTRY,
    CombatHandle,
    _reset_registry_for_tests,
)
from dnd5e_engine.orchestrator import (
    _RESOLVED_FEATURE_ACTIVITIES as RESOLVED_FEATURE_ACTIVITIES,
)
from dnd5e_engine.orchestrator import (
    _apply_forced_movement_riders as apply_forced_movement_riders,
)
from dnd5e_engine.orchestrator import (
    _apply_transform as apply_transform,
)
from dnd5e_engine.orchestrator import (
    _build_pc_combatants as build_pc_combatants,
)
from dnd5e_engine.orchestrator import (
    _challenge_rating_of as challenge_rating_of,
)
from dnd5e_engine.orchestrator import (
    _classify_attack_funding as classify_attack_funding,
)
from dnd5e_engine.orchestrator import (
    _concentration_max_rounds as concentration_max_rounds,
)
from dnd5e_engine.orchestrator import (
    _end_action as end_action,
)
from dnd5e_engine.orchestrator import (
    _end_turn_and_advance as end_turn_and_advance,
)
from dnd5e_engine.orchestrator import (
    _eval_consumption_max as eval_consumption_max,
)
from dnd5e_engine.orchestrator import (
    _extends_rage as extends_rage,
)
from dnd5e_engine.orchestrator import (
    _feature_activity_cost as feature_activity_cost,
)
from dnd5e_engine.orchestrator import (
    _FeatureInvocation as FeatureInvocation,
)
from dnd5e_engine.orchestrator import (
    _fire_opportunity_attacks_on_step as fire_opportunity_attacks_on_step,
)
from dnd5e_engine.orchestrator import (
    _hand_off_departed_turn as hand_off_departed_turn,
)
from dnd5e_engine.orchestrator import (
    _handle_drop_concentration as handle_drop_concentration,
)
from dnd5e_engine.orchestrator import (
    _hellish_rebuke_target_invalid as hellish_rebuke_target_invalid,
)
from dnd5e_engine.orchestrator import (
    _hook_concentration_expiry as hook_concentration_expiry,
)
from dnd5e_engine.orchestrator import (
    _item_charges_spent as item_charges_spent,
)
from dnd5e_engine.orchestrator import (
    _item_reach_ft as item_reach_ft,
)
from dnd5e_engine.orchestrator import (
    _legendary_action_uses_max as legendary_action_uses_max,
)
from dnd5e_engine.orchestrator import (
    _legendary_resistance_max as legendary_resistance_max,
)
from dnd5e_engine.orchestrator import (
    _maybe_roll_death_save as maybe_roll_death_save,
)
from dnd5e_engine.orchestrator import (
    _opportunity_attack_of as opportunity_attack_of,
)
from dnd5e_engine.orchestrator import (
    _opportunity_attackers as opportunity_attackers,
)
from dnd5e_engine.orchestrator import (
    _path_total_distance as path_total_distance,
)
from dnd5e_engine.orchestrator import (
    _pc_condition_immunities as pc_condition_immunities,
)
from dnd5e_engine.orchestrator import (
    _plan_flee_route as plan_flee_route,
)
from dnd5e_engine.orchestrator import (
    _pop_pending_reaction as pop_pending_reaction,
)
from dnd5e_engine.orchestrator import (
    _register_pending_reaction as register_pending_reaction,
)
from dnd5e_engine.orchestrator import (
    _resolve_feature_invocation as resolve_feature_invocation,
)
from dnd5e_engine.orchestrator import (
    _resolve_monster_parts as resolve_monster_parts,
)
from dnd5e_engine.orchestrator import (
    _resolve_opportunity_attack as resolve_opportunity_attack,
)
from dnd5e_engine.orchestrator import (
    _run_end_of_turn_saves as run_end_of_turn_saves,
)
from dnd5e_engine.orchestrator import (
    _run_monster_turn_start as run_monster_turn_start,
)
from dnd5e_engine.orchestrator import (
    _summon_command_failure as summon_command_failure,
)
from dnd5e_engine.orchestrator import (
    _twf_window_open as twf_window_open,
)
from dnd5e_engine.orchestrator import (
    _unarmed_option_dc as unarmed_option_dc,
)
from dnd5e_engine.orchestrator import (
    _walk_must_stop as walk_must_stop,
)
from dnd5e_engine.outcome import KnockOutRecord
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect

__all__ = [
    "ANCHOR_FLAG",
    "MOVE_MARK_EFFECT_ID",
    "RESOLVED_FEATURE_ACTIVITIES",
    "Construct",
    "FeatureInvocation",
    "LiveCombat",
    "PendingReaction",
    "PrivateState",
    "ReadiedReaction",
    "Summon",
    "Transform",
    "anchor_identity",
    "apply_forced_movement_riders",
    "apply_transform",
    "build_hydration_payload",
    "build_pc_combatants",
    "challenge_rating_of",
    "classify_attack_funding",
    "concentration_max_rounds",
    "current_rng_factory",
    "drop_concentration",
    "emit",
    "emit_apply_damage",
    "end_action",
    "end_transform",
    "end_turn_and_advance",
    "ended_combats_kept",
    "eval_consumption_max",
    "extends_rage",
    "feature_activity_cost",
    "fire_opportunity_attacks_on_step",
    "fold_condition_onto_combatant",
    "hand_off_departed_turn",
    "handle_drop_concentration",
    "hellish_rebuke_target_invalid",
    "hook_concentration_expiry",
    "impose_grapple",
    "item_charges_spent",
    "item_reach_ft",
    "leave_roster",
    "legendary_action_uses_max",
    "legendary_resistance_max",
    "maybe_roll_death_save",
    "opportunity_attack_of",
    "opportunity_attackers",
    "patch_ended_combats_kept",
    "patch_resolve_activity",
    "patch_strikes_simultaneously",
    "path_total_distance",
    "pc_condition_immunities",
    "plan_flee_route",
    "pop_pending_reaction",
    "private_state",
    "record_death",
    "record_effect_lifecycle_links",
    "register_pending_reaction",
    "registry",
    "reset_registry",
    "resolve_feature_invocation",
    "resolve_monster_parts",
    "resolve_opportunity_attack",
    "rng_factory",
    "run_end_of_turn_saves",
    "run_monster_turn_start",
    "summon_command_failure",
    "sync_legendary_resistance",
    "twf_window_open",
    "unarmed_option_dc",
    "walk_must_stop",
]

# Test-support: live-combat registry handle and lifecycle reset.
registry = _REGISTRY
reset_registry = _reset_registry_for_tests

# Test-support: event-emission and sidecar-hydration helpers used by boundary
# and end-to-end tests to drive the same code paths the per-effect handlers take.
emit = _emit


def build_hydration_payload(live: LiveCombat, caster: Combatant | None = None) -> dict[str, Any]:
    """What the resolvers are told about every creature. ``caster`` changes nothing any more
    and goes with the next breaking release."""
    return _build_hydration_payload(live)


@contextmanager
def rng_factory(factory: Callable[[int], random.Random]) -> Iterator[None]:
    """Within the block, every combat ``start_combat`` opens draws its dice
    from ``factory(rng_seed)`` instead of ``random.Random(rng_seed)``.

    The factory returns a ``random.Random``; a subclass may override
    ``randint`` (the only method the engine draws with) to script or record
    rolls, Initiative rolled inside ``start_combat`` included. A combat keeps
    the RNG it opened with after the block ends. The override is process-wide
    for the duration of the block, not scoped to a task or thread. The default
    is restored on exit, also when the block raises. Test-support only.
    """
    previous = orchestrator._rng_factory
    orchestrator._rng_factory = factory
    try:
        yield
    finally:
        orchestrator._rng_factory = previous


def current_rng_factory() -> Callable[[int], random.Random]:
    """The factory that ``start_combat`` opens the next combat's dice with."""
    return orchestrator._rng_factory


class _Patcher(Protocol):
    def setattr(self, target: Any, name: str, value: Any, /) -> None: ...


def _patch_the_fight(patcher: _Patcher, name: str, value: object) -> None:
    """Replace ``name`` in every module of the fight that binds it. A patch of one
    module would go silently unused once its caller lives in another."""
    bound = [
        module
        for module_name, module in list(sys.modules.items())
        if (module_name == orchestrator.__name__ or module_name.startswith("dnd5e_engine.combat."))
        and name in vars(module)
    ]
    if not bound:
        raise AttributeError(f"no module of the fight binds {name!r}")
    for module in bound:
        patcher.setattr(module, name, value)


def ended_combats_kept() -> int:
    """How many ended combats stay readable."""
    return orchestrator._ENDED_COMBATS_KEPT


def patch_ended_combats_kept(monkeypatch: _Patcher, kept: int) -> None:
    _patch_the_fight(monkeypatch, "_ENDED_COMBATS_KEPT", kept)


def patch_strikes_simultaneously(monkeypatch: _Patcher, rule: Callable[..., bool]) -> None:
    """Replace the test of whether a casting's darts all strike at once."""
    _patch_the_fight(monkeypatch, "_strikes_simultaneously", rule)


def patch_resolve_activity(monkeypatch: _Patcher, resolve: Callable[..., Any]) -> None:
    """Replace what the fight resolves an Activity with."""
    _patch_the_fight(monkeypatch, "resolve_activity", resolve)


#: An effect as the engine tells it apart: target, effect id and origin.
EffectIdentity = tuple[str, str, str]


@dataclass(frozen=True)
class ReadiedReaction:
    owner_id: str
    trigger: ReactionTrigger
    spell_id: str | None
    slot_level: int | None


@dataclass(frozen=True)
class PrivateState:
    """What a running combat holds that ``LiveCombatView`` does not show. The collections are
    the engine's own, so read them before the next act and change none. The fields keep
    their names when the engine moves a fact: only ``private_state`` follows it."""

    rng_state: tuple[Any, ...]
    #: By the creature that bears them, in the order they were put on it.
    active_effects: Mapping[str, Sequence[ActiveEffect]]
    #: The conditions that each effect gave its target.
    conditions_by_effect: Mapping[EffectIdentity, Sequence[str]]
    #: Rounds left of each caster's Concentration spell.
    concentration_rounds: Mapping[str, int]
    #: The saves and checks that end what an effect does.
    repeat_saves: Mapping[EffectIdentity, Sequence[Mapping[str, Any]]]
    knock_outs: Sequence[KnockOutRecord]
    #: Help: the helpers, by the creature that they help against.
    help_grants: Mapping[str, Sequence[str]]
    #: Vex and Studied Attacks: rounds left, by attacker and then by target.
    vex_grants: Mapping[str, Mapping[str, int]]
    study_grants: Mapping[str, Mapping[str, int]]
    #: Sap: the attacker, by the creature that it sapped.
    sap_marks: Mapping[str, str]
    #: Slow: the attackers, by the creature that they slowed.
    slow_marks: Mapping[str, set[str]]
    hidden: set[str]
    rage_extended: set[str]
    readied: Sequence[ReadiedReaction]
    #: What has replaced an attack in the Attack action under way, by creature.
    attacks_replaced: Mapping[str, set[str]]
    legendary_resistance_armed: Mapping[str, int]
    #: The effects that end as their owner's next turn starts, by owner.
    reaction_ends: Mapping[str, Sequence[EffectIdentity]]
    fell_this_turn: set[str]
    movement_withheld: int
    movement_overrun: int
    dashes_this_turn: int
    expended_resources: Mapping[str, Mapping[str, int]]


def private_state(handle: CombatHandle) -> PrivateState:
    """The private facts of the combat of ``handle``, as they are now."""
    live = _REGISTRY[handle.handle_id]
    return PrivateState(
        rng_state=live.rng.getstate(),
        active_effects=live.active_effects,
        conditions_by_effect=live.conditions_by_effect,
        concentration_rounds=live.concentration_rounds_remaining,
        repeat_saves=live.repeat_save_on_turn_end,
        knock_outs=live.knock_outs,
        help_grants=live.help_grants,
        vex_grants=live.vex_grants,
        study_grants=live.study_grants,
        sap_marks=live.sap_marks,
        slow_marks=live.slow_marks,
        hidden=live.hidden_entities,
        rage_extended=live.rage_bonus_extensions,
        readied=[
            ReadiedReaction(p.owner_id, p.trigger, p.spell_id, p.slot_level)
            for p in live.pending_reactions
        ],
        attacks_replaced=live.attacks_replaced,
        legendary_resistance_armed=live.legendary_resistance_armed,
        reaction_ends=live.reaction_effects_pending_expiry,
        fell_this_turn=live.fell_this_turn,
        movement_withheld=live.movement_withheld,
        movement_overrun=live.movement_overrun,
        dashes_this_turn=live.dashes_this_turn,
        expended_resources=live.expended_resources,
    )
