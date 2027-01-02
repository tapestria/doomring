"""Test-support seam for host suites driving and inspecting live combat.

The orchestrator keeps its live-combat registry and event-emission helpers
private (underscore-prefixed) because they are not part of the combat seam's
narrative contract. Host test suites legitimately need a few of these internals
to drive and inspect live combat without re-implementing the registry. This
module is the single sanctioned access point for them, so test code never
reaches into the engine's private attributes across the package boundary.

Names here are test-support only and must not be used by production. The
read-only live-combat accessor that production host code may use is public on
``dnd5e_engine.orchestrator`` (``get_live``), not here.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from dnd5e_engine import orchestrator
from dnd5e_engine.combat.effect_projection import _build_hydration_payload
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.intents import ReactionTrigger
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.orchestrator import (
    _REGISTRY,
    CombatHandle,
    _reset_registry_for_tests,
)
from dnd5e_engine.outcome import KnockOutRecord
from dnd5e_engine.types.combat import Combatant
from dnd5e_engine.types.effects import ActiveEffect

__all__ = [
    "PrivateState",
    "ReadiedReaction",
    "build_hydration_payload",
    "emit",
    "private_state",
    "registry",
    "reset_registry",
    "rng_factory",
]

# Test-support: live-combat registry handle and lifecycle reset.
registry = _REGISTRY
reset_registry = _reset_registry_for_tests

# Test-support: event-emission and sidecar-hydration helpers used by boundary
# and end-to-end tests to drive the same code paths the per-effect handlers take.
emit = _emit


def build_hydration_payload(live: _LiveCombat, caster: Combatant | None = None) -> dict[str, Any]:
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
