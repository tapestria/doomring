"""Whether a creature that leaves a fight takes its state with it."""

from __future__ import annotations

import asyncio
import dataclasses
import random
from types import SimpleNamespace
from typing import Any

from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import _purge_entity_state

_GONE = "gone"
_IDENTITY = (_GONE, "effect", "origin")
_BY_CREATURE = {_GONE: 1}

#: Every collection of a fight that holds something about one creature, with an
#: entry that holds it for ``_GONE`` in each way the collection can name it.
PER_CREATURE: dict[str, Any] = {
    "actor_zone": _BY_CREATURE,
    "monster_slug_by_entity": _BY_CREATURE,
    "xp_value_by_entity": _BY_CREATURE,
    "tracked_hp": _BY_CREATURE,
    "tracked_temp_hp": _BY_CREATURE,
    "undead_fortitude_holds": _BY_CREATURE,
    "active_conditions": _BY_CREATURE,
    "active_effects": {_GONE: []},
    "expended_resources": _BY_CREATURE,
    "spell_slots_by_entity": _BY_CREATURE,
    "pact_slots_by_entity": _BY_CREATURE,
    "spells_known_by_entity": _BY_CREATURE,
    "custom_counters_by_entity": _BY_CREATURE,
    "concentration_chain": _BY_CREATURE,
    "concentration_rounds_remaining": _BY_CREATURE,
    "reaction_effects_pending_expiry": _BY_CREATURE,
    "help_grants": {_GONE: ["other"], "other": [_GONE]},
    "vex_grants": {_GONE: {"other": 1}, "other": {_GONE: 1}},
    "study_grants": {_GONE: {"other": 1}, "other": {_GONE: 1}},
    "sap_marks": {_GONE: "other", "other": _GONE},
    "slow_marks": {_GONE: {"other"}, "other": {_GONE}},
    "monster_action_uses_by_entity": _BY_CREATURE,
    "legendary_resistance_armed": _BY_CREATURE,
    "transforms": _BY_CREATURE,
    "summons": _BY_CREATURE,
    "hidden_entities": {_GONE},
    "rage_bonus_extensions": {_GONE},
    "attacks_replaced": _BY_CREATURE,
    "conditions_by_effect": {_IDENTITY: []},
    "repeat_save_on_turn_end": {_IDENTITY: []},
    "pending_reactions": [SimpleNamespace(owner_id=_GONE)],
    "constructs": {"construct": SimpleNamespace(owner_id=_GONE)},
    "lasting_areas": [
        SimpleNamespace(owner_id=_GONE, inside=set()),
        SimpleNamespace(owner_id="other", inside={_GONE}),
    ],
    "opportunity_attack_weapons": _BY_CREATURE,
    "knocked_out_ids": {_GONE},
}

#: The other collections of a fight, each with the reason the purge leaves it be.
NOT_PURGED: dict[str, str] = {
    "initiative": "the roster itself; the caller takes the creature out of it",
    "party_ids": "the sides the fight was opened with",
    "encounter_ids": "the sides the fight was opened with",
    "event_log": "history",
    "ended_effects": "history, so that a later end can still name the effect",
    "deaths_recorded": "history, for the outcome",
    "knock_outs": "history, for the outcome",
    "event_listeners": "subscribers, not creatures",
    "legendary_windows_used": "used windows, which never repeat",
    "legendary_resistance_applied_event_indices": "places in the event log",
    "fell_this_turn": "emptied at every turn start",
    "summon_counts": "never lowered, so that no summon id is used twice",
}

#: Collections that should be purged and are not, with the reason each still stands.
KNOWN_UNPURGED: dict[str, str] = {
    "opportunity_attack_weapons": "the purge does not know it yet",
    "knocked_out_ids": "the purge does not know it; the ids are to be derived from knock_outs",
}


def collection_fields() -> set[str]:
    return {
        f.name
        for f in dataclasses.fields(_LiveCombat)
        if str(f.type).startswith(("dict[", "set[", "list["))
    }


def _names(value: object) -> bool:
    if isinstance(value, dict):
        return any(_names(part) for pair in value.items() for part in pair)
    if isinstance(value, list | set | frozenset | tuple):
        return any(_names(part) for part in value)
    if isinstance(value, SimpleNamespace):
        return any(_names(part) for part in vars(value).values())
    return value == _GONE


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(part) for key, part in value.items()}
    if isinstance(value, list):
        return [_copy(part) for part in value]
    if isinstance(value, set):
        return set(value)
    if isinstance(value, SimpleNamespace):
        return SimpleNamespace(**{key: _copy(part) for key, part in vars(value).items()})
    return value


def left_behind() -> set[str]:
    """The per-creature collections that still name a creature once it is purged."""
    live = _LiveCombat(
        handle_id="handle",
        session_id="session",
        initiative=[],
        party_ids=set(),
        encounter_ids=set(),
        topology=None,  # type: ignore[arg-type]  # the purge reads no geometry
        rng=random.Random(0),
        event_queue=asyncio.Queue(),
        scene_location_id="scene",
    )
    for name, entry in PER_CREATURE.items():
        setattr(live, name, _copy(entry))
    _purge_entity_state(live, _GONE)
    return {name for name in PER_CREATURE if _names(getattr(live, name))}
