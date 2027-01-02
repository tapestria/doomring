"""The dataset's target and timing fields say what the engine's tables say, over the whole
dataset, for as long as the engine reads its tables."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.activities.attack import _CRITICAL_ON
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.damage import _DIES_AT
from dnd5e_engine.activities.effects import _ENDS_ON_DAMAGE, _ONLY_WITH_HP, _ends_on_a_turn
from dnd5e_engine.combat.aiming import _ATTACK_ON_A_CONSTRUCT, _RIDES_ON_ONLY, stabilizes
from dnd5e_engine.combat.economy import _ATTACK_REPLACING_ITEMS, ATTACK_REPLACING_ACTIVITIES
from dnd5e_engine.combat.intents import PlayerIntent
from dnd5e_engine.rules.conditions import Condition, is_condition_active
from dnd5e_engine.spell_clauses import (
    ITEMS_THAT_BIND,
    NOT_ON_THE_UNWILLING,
    ONLY_ON,
    can_be_bound,
)
from dnd5e_engine.spellcasting import _ANY_NUMBER
from dnd5e_engine.types.combat import Combatant

SRD = BundledAssetLoader()
_GETTERS = {
    "spells": SRD.get_spell,
    "items": SRD.get_item,
    "features": SRD.get_feature,
    "feats": SRD.get_feat,
    "monsters": SRD.get_monster,
}
_MONSTER_LISTS = (
    "actions",
    "legendary_actions",
    "lair_actions",
    "special_abilities",
)


def _entries(*categories: str) -> Iterator[tuple[str, str, Any]]:
    for category in categories or _GETTERS:
        for slug in SRD.list_slugs(category):
            yield category, slug, _GETTERS[category](slug)


def _activities(*categories: str) -> Iterator[tuple[str, str, Any]]:
    for category, slug, entry in _entries(*categories):
        if category == "monsters":
            for name in _MONSTER_LISTS:
                for action in getattr(entry, name):
                    yield from ((category, slug, a) for a in action.activities)
        else:
            yield from ((category, slug, a) for a in getattr(entry, "activities", ()))


def _effects() -> Iterator[tuple[str, Any]]:
    for _, slug, entry in _entries():
        yield from ((slug, effect) for effect in getattr(entry, "passive_effects", ()))


def test_only_types_equal_the_three_tables() -> None:
    restricted: dict[str, set[str]] = {}
    found: dict[str, tuple[str, ...]] = {}
    for _, slug, activity in _activities():
        types = tuple(activity.target.affects.only_types)
        if types:
            restricted.setdefault(slug, set()).add(activity.id)
            assert found.setdefault(slug, types) == types, slug

    tables = {key.partition(":")[0]: set(types) for key, types in ONLY_ON.items()}
    tables |= {slug: set(types) for slug, types in _RIDES_ON_ONLY.items()}
    tables |= {slug: {"construct"} for slug in _ATTACK_ON_A_CONSTRUCT}
    assert {slug: set(types) for slug, types in found.items()} == tables
    # A key with an activity's id restricts that activity alone.
    for key in ONLY_ON:
        slug, _, activity_id = key.partition(":")
        if activity_id:
            assert restricted[slug] == {activity_id}
    # Any other key restricts every use of its entry.
    for key in ONLY_ON:
        if ":" not in key:
            entry = SRD.get_spell(key) or SRD.get_item(key)
            assert entry is not None
            assert restricted[key] == {a.id for a in entry.activities}, key
    for slug, name in _ATTACK_ON_A_CONSTRUCT.items():
        item = SRD.get_item(slug)
        assert item is not None
        assert {a.name for a in item.activities if a.id in restricted[slug]} == {name}


def test_the_willing_the_bound_and_the_dying() -> None:
    willing = {s for _, s, a in _activities() if a.target.affects.only_willing}
    assert willing == NOT_ON_THE_UNWILLING

    bound = {
        (slug, a.id): a.target.affects.has_any
        for _, slug, a in _activities("spells", "items", "features")
        if a.target.affects.has_any
    }
    assert set(bound) == ITEMS_THAT_BIND
    for has_any in bound.values():
        for condition in Condition:
            creature = SimpleNamespace(conditions=[SimpleNamespace(condition=condition.value)])
            held = any(is_condition_active(Condition(c), [condition.value]) for c in has_any)
            assert can_be_bound(cast(Combatant, creature)) == held, condition

    dying = {(c, s) for c, s, a in _activities() if a.target.affects.at_zero_hp}
    stabilizing = {
        ("spells", slug)
        for slug in SRD.list_slugs("spells")
        if stabilizes(PlayerIntent(intent_type="cast_spell", spell_id=slug))
    } | {
        ("items", slug)
        for slug in SRD.list_slugs("items")
        if stabilizes(PlayerIntent(intent_type="use_item", item_id=slug))
    }
    assert dying == stabilizing


def test_any_number_of_targets() -> None:
    assert {(s, a.kind) for _, s, a in _activities() if a.target.affects.count == "any"} == set(
        _ANY_NUMBER.items()
    )


def test_hit_point_gates() -> None:
    assert {s: a.dies_at_hp for _, s, a in _activities() if getattr(a, "dies_at_hp", None)} == dict(
        _DIES_AT
    )
    gates = {
        ref.id: (ref.hp_from or 0, ref.hp_to or sys.maxsize)
        for _, _, activity in _activities()
        for ref in getattr(activity, "effects", ())
        if ref.hp_from is not None or ref.hp_to is not None
    }
    assert gates == dict(_ONLY_WITH_HP)


def test_critical_range() -> None:
    assert {
        slug: feature.critical_hit_on
        for _, slug, feature in _entries("features")
        if feature.critical_hit_on is not None
    } == _CRITICAL_ON


def test_what_replaces_an_attack() -> None:
    found = {
        (category, slug, a.id)
        for category, slug, a in _activities()
        if a.activation.replaces_attack
    }
    assert found == {("features", *pair) for pair in ATTACK_REPLACING_ACTIVITIES} | {
        ("items", *pair) for pair in _ATTACK_REPLACING_ITEMS.items()
    }


def test_when_effects_end() -> None:
    assert {e.id for _, e in _effects() if e.ends_on_damage} == _ENDS_ON_DAMAGE
    for slug, effect in _effects():
        ctx = SimpleNamespace(effect_source=SimpleNamespace(id=slug))
        flags = _ends_on_a_turn(
            effect,
            cast(ActivityResolutionContext, ctx),
            target_id="target",
            caster_id="caster",
        )
        end = effect.ends
        field = {f"until_{end.edge}_of_next_turn_of": end.whose} if end else {}
        assert field == flags, (slug, effect.name)
