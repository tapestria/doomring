"""Whether a creature that leaves a fight takes its own state with it, and no more."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import random
from collections.abc import Collection
from types import SimpleNamespace, UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import _purge_entity_state

_GONE = "gone"
_ITS_EFFECT = (_GONE, "effect", "origin")
_OTHERS_EFFECT = ("other", "effect", "origin")


@dataclasses.dataclass(frozen=True)
class Purged:
    """What a collection holds before ``_GONE`` leaves, and what is left of it.

    A name of ``_GONE`` that is still in ``after`` is a reference the purge keeps on
    purpose: the comment beside it says why.
    """

    before: Any
    after: Any


@dataclasses.dataclass(frozen=True)
class Kept:
    """A collection the purge leaves as it is, and the reason."""

    why: str
    value: Any


_BY_CREATURE = Purged({_GONE: 1, "other": 1}, {"other": 1})
_MEMBERS = Purged({_GONE, "other"}, {"other"})
_GRANTS = Purged(
    {_GONE: {"other": 1}, "other": {_GONE: 1, "third": 1}, "third": {_GONE: 1}},
    {"other": {"third": 1}},
)

#: An effect or an ending that ``_GONE`` cast on another creature. What it held by
#: Concentration ended before the purge; the rest lasts as long as its spell says.
_CAST_BY_GONE = SimpleNamespace(caster_id=_GONE)

#: Every collection of a fight that holds something about one creature.
PER_CREATURE: dict[str, Purged] = {
    "actor_zone": _BY_CREATURE,
    "monster_slug_by_entity": _BY_CREATURE,
    "xp_value_by_entity": _BY_CREATURE,
    "tracked_hp": _BY_CREATURE,
    "tracked_temp_hp": _BY_CREATURE,
    "undead_fortitude_holds": _BY_CREATURE,
    "active_conditions": _BY_CREATURE,
    "active_effects": Purged({_GONE: [], "other": [_CAST_BY_GONE]}, {"other": [_CAST_BY_GONE]}),
    "expended_resources": _BY_CREATURE,
    "spell_slots_by_entity": _BY_CREATURE,
    "pact_slots_by_entity": _BY_CREATURE,
    "spells_known_by_entity": _BY_CREATURE,
    "spells_prepared_by_entity": _BY_CREATURE,
    "custom_counters_by_entity": _BY_CREATURE,
    # A Concentration goes on when its target vanishes: the SRD is silent on it.
    "concentration_chain": Purged(
        {_GONE: [_OTHERS_EFFECT], "other": [_ITS_EFFECT]}, {"other": [_ITS_EFFECT]}
    ),
    "concentration_rounds_remaining": _BY_CREATURE,
    # Its reader passes over an effect that is no longer there.
    "reaction_effects_pending_expiry": Purged(
        {_GONE: [_OTHERS_EFFECT], "other": [_ITS_EFFECT]}, {"other": [_ITS_EFFECT]}
    ),
    "help_grants": Purged(
        {_GONE: ["other"], "other": [_GONE, "third"], "third": [_GONE]}, {"other": ["third"]}
    ),
    "vex_grants": _GRANTS,
    "study_grants": _GRANTS,
    "sap_marks": Purged(
        {_GONE: "other", "other": _GONE, "third": "other"},
        {"third": "other"},
    ),
    "slow_marks": Purged(
        {_GONE: {"other"}, "other": {_GONE, "third"}, "third": {_GONE}}, {"other": {"third"}}
    ),
    "monster_action_uses_by_entity": _BY_CREATURE,
    "legendary_resistance_armed": _BY_CREATURE,
    "transforms": _BY_CREATURE,
    # A summon leaves with the Concentration it hangs on, which ended before the purge.
    "summons": Purged(
        {_GONE: SimpleNamespace(owner_id="other"), "other": SimpleNamespace(owner_id=_GONE)},
        {"other": SimpleNamespace(owner_id=_GONE)},
    ),
    "hidden_entities": _MEMBERS,
    "rage_bonus_extensions": _MEMBERS,
    "attacks_replaced": _BY_CREATURE,
    "conditions_by_effect": Purged({_ITS_EFFECT: [], _OTHERS_EFFECT: []}, {_OTHERS_EFFECT: []}),
    "repeat_save_on_turn_end": Purged(
        {_ITS_EFFECT: [], _OTHERS_EFFECT: [_CAST_BY_GONE]}, {_OTHERS_EFFECT: [_CAST_BY_GONE]}
    ),
    "pending_reactions": Purged(
        [SimpleNamespace(owner_id=_GONE), SimpleNamespace(owner_id="other")],
        [SimpleNamespace(owner_id="other")],
    ),
    "constructs": Purged(
        {"its": SimpleNamespace(owner_id=_GONE), "another": SimpleNamespace(owner_id="other")},
        {"another": SimpleNamespace(owner_id="other")},
    ),
    "lasting_areas": Purged(
        [
            SimpleNamespace(owner_id=_GONE, inside={"other"}),
            SimpleNamespace(owner_id="other", inside={_GONE, "third"}),
        ],
        [SimpleNamespace(owner_id="other", inside={"third"})],
    ),
    "opportunity_attack_weapons": _BY_CREATURE,
    "knocked_out_ids": _MEMBERS,
}

#: The other collections of a fight.
NOT_PURGED: dict[str, Kept] = {
    "initiative": Kept("the roster itself; the caller takes the creature out of it", [_GONE]),
    "party_ids": Kept("the sides the fight was opened with", {_GONE}),
    "encounter_ids": Kept("the sides the fight was opened with", {_GONE}),
    "event_log": Kept("history", [_GONE]),
    "ended_effects": Kept(
        "history, so that a later end can still name the effect", {_ITS_EFFECT: 1}
    ),
    "deaths_recorded": Kept("history, for the outcome", [_GONE]),
    "knock_outs": Kept("history, for the outcome", [_GONE]),
    "event_listeners": Kept("subscribers, not creatures", ["listener"]),
    "monster_turn_start_done": Kept("the one turn start that ran last", (1, _GONE)),
    "last_ended_turn": Kept(
        "the turn that ended last, which a Legendary Action may still follow", (1, _GONE)
    ),
    "legendary_windows_used": Kept("used windows, which never repeat", {(1, "other", _GONE)}),
    "legendary_resistance_applied_event_indices": Kept("places in the event log", {1}),
    "fell_this_turn": Kept("emptied at every turn start", {_GONE}),
    "summon_counts": Kept("never lowered, so that no summon id is used twice", {_GONE: 1}),
}

#: Collections that should be purged and are not, with the reason each still stands.
KNOWN_UNPURGED: dict[str, str] = {
    "opportunity_attack_weapons": "the purge does not know it yet",
    "knocked_out_ids": "the purge does not know it; the ids are to be derived from knock_outs",
}


def _is_collection(annotation: object) -> bool:
    if get_origin(annotation) in (Union, UnionType):
        return any(_is_collection(part) for part in get_args(annotation))
    held = get_origin(annotation) or annotation
    return isinstance(held, type) and issubclass(held, Collection) and not issubclass(held, str)


def collection_fields(state: type) -> set[str]:
    """The fields that hold several things, by what their types are and not by how
    the annotations are spelled."""
    hints = get_type_hints(state)
    return {f.name for f in dataclasses.fields(state) if _is_collection(hints[f.name])}


def wrongly_purged() -> dict[str, Any]:
    """What the collections hold, once a creature is purged, that they should not."""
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
    expected = {name: kept.value for name, kept in NOT_PURGED.items()}
    for name, entry in PER_CREATURE.items():
        expected[name] = entry.before if name in KNOWN_UNPURGED else entry.after
        setattr(live, name, copy.deepcopy(entry.before))
    for name, kept in NOT_PURGED.items():
        setattr(live, name, copy.deepcopy(kept.value))
    _purge_entity_state(live, _GONE)
    return {
        name: getattr(live, name)
        for name, value in expected.items()
        if getattr(live, name) != value
    }
