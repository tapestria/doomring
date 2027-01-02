"""Test-support seam for host suites driving and inspecting live combat.

The orchestrator keeps its live-combat registry and event-emission helpers
private (underscore-prefixed) because they are not part of the combat seam's
narrative contract. Host test suites legitimately need a few of these internals
to drive and inspect live combat without re-implementing the registry. This
module is the single sanctioned access point for them, so test code never
reaches into the engine's private attributes across the package boundary, and
only this module follows when the engine moves or renames one. A test that can
say the same through the public API does; a name is added here when it cannot.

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
from dnd5e_engine.combat.conjurations import _apply_transform, _end_transform
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.effects import (
    _drop_concentration,
    _leave_roster,
    _record_effect_lifecycle_links,
)
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import PlayerIntent, ReactionTrigger
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.monster_acts import _run_monster_turn_start
from dnd5e_engine.combat.movement import (
    _fire_opportunity_attacks_on_step,
    _opportunity_attackers,
    _path_total_distance,
    _plan_flee_route,
    _walk_must_stop,
)
from dnd5e_engine.combat.reactions import _pop_pending_reaction, _register_pending_reaction
from dnd5e_engine.combat.resources import _feature_activity_cost
from dnd5e_engine.combat.saves import _sync_legendary_resistance
from dnd5e_engine.combat.turn import _end_action
from dnd5e_engine.events import EffectApplied
from dnd5e_engine.orchestrator import _REGISTRY, CombatHandle, _reset_registry_for_tests
from dnd5e_engine.outcome import KnockOutRecord
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect

__all__ = [
    "LiveCombat",
    "PrivateState",
    "ReadiedReaction",
    "apply_cast_effects",
    "apply_transform",
    "build_hydration_payload",
    "drop_concentration",
    "emit",
    "end_transform",
    "end_turn",
    "ended_combats_kept",
    "feature_activity_cost",
    "fire_opportunity_attacks_on_step",
    "leave_roster",
    "opportunity_attackers",
    "patch_ended_combats_kept",
    "patch_resolve_activity",
    "patch_strikes_simultaneously",
    "path_total_distance",
    "plan_flee_route",
    "pop_pending_reaction",
    "private_state",
    "register_pending_reaction",
    "registry",
    "reset_registry",
    "rng_factory",
    "run_monster_turn_start",
    "sync_legendary_resistance",
    "walk_must_stop",
]

#: The type of a running combat, for annotations. Its fields are the engine's own and change
#: without notice: ``private_state`` names the facts that stay.
LiveCombat = _LiveCombat

# Test-support: live-combat registry handle and lifecycle reset.
registry = _REGISTRY
reset_registry = _reset_registry_for_tests

# Test-support: event-emission and sidecar-hydration helpers used by boundary
# and end-to-end tests to drive the same code paths the per-effect handlers take.
emit = _emit


# One step of a fight that no intent takes alone, for a test of that step.

# Turns and the initiative order.
run_monster_turn_start = _run_monster_turn_start
leave_roster = _leave_roster


def end_turn(live: LiveCombat, actor_id: str, intent: PlayerIntent | None = None) -> None:
    """End ``actor_id``'s turn and open the next creature's, also when ``actor_id`` has left
    the fight during it. ``intent`` is what it did last, ``pass`` without one: after any
    other, an Action Surge not yet used keeps the turn open."""
    _end_action(live, actor_id, intent or PlayerIntent(intent_type="pass"))


# Effects and Concentration.
drop_concentration = _drop_concentration


def apply_cast_effects(
    live: LiveCombat, caster: Combatant, effects: Sequence[ActiveEffect]
) -> None:
    """Record ``effects`` as what one casting of ``caster`` applied."""
    before = len(live.event_log)
    live.event_log.extend(EffectApplied(effect=effect) for effect in effects)
    _record_effect_lifecycle_links(live, caster, before)


# Changes of shape.
apply_transform = _apply_transform
end_transform = _end_transform

# Movement.
opportunity_attackers = _opportunity_attackers
fire_opportunity_attacks_on_step = _fire_opportunity_attacks_on_step
walk_must_stop = _walk_must_stop
path_total_distance = _path_total_distance
plan_flee_route = _plan_flee_route

# Readied reactions.
register_pending_reaction = _register_pending_reaction
pop_pending_reaction = _pop_pending_reaction

# What is spent.
sync_legendary_resistance = _sync_legendary_resistance
feature_activity_cost = _feature_activity_cost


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
