"""The records of ``translators/use_records.py``: every activity and effect that has one, and
that its entry's text says so."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from dnd5e_srd_data import BundledAssetLoader
from tools.translators import use_records
from tools.translators.records import Row
from tools.translators.spell_ending import plain_text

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
#: The violet ray and layer are rows of tables that the two entries embed by reference, so
#: their words are in the effect's own description alone.
_SAID_BY_THE_EFFECT = {("spells", "prismatic-spray"), ("spells", "prismatic-wall")}


def _activities(entry: Any) -> Iterator[Any]:
    yield from getattr(entry, "activities", ())
    for name in _MONSTER_LISTS:
        for action in getattr(entry, name, ()) if hasattr(entry, "actions") else ():
            yield from action.activities


def _entries() -> Iterator[tuple[str, str, Any]]:
    for category, get in _GETTERS.items():
        for slug in SRD.list_slugs(category):
            yield category, slug, get(slug)


def _affects(name: str) -> set[tuple[str, str, str]]:
    return {
        (category, slug, activity.id)
        for category, slug, entry in _entries()
        for activity in _activities(entry)
        if (
            activity.target.affects.count == "any"
            if name == "any_number"
            else getattr(activity.target.affects, name)
        )
    }


def _found() -> dict[str, set[Any]]:
    found = {name: _affects(name) for name in use_records.Affects._fields}
    found |= {name: set() for name in ("replaces_attack", "dies_at_hp", "hp", "ends", "hurt")}
    for category, slug, entry in _entries():
        for activity in _activities(entry):
            key = (category, slug, activity.id)
            if activity.activation.replaces_attack:
                found["replaces_attack"].add(key)
            if getattr(activity, "dies_at_hp", None) is not None:
                found["dies_at_hp"].add(key)
            found["hp"] |= {
                (category, slug, ref.id)
                for ref in getattr(activity, "effects", ())
                if ref.hp_from is not None or ref.hp_to is not None
            }
        for effect in getattr(entry, "passive_effects", ()):
            if effect.ends is not None:
                found["ends"].add((category, slug, effect.id))
            if effect.ends_on_damage:
                found["hurt"].add((category, slug, effect.id))
    return found


def _targets(name: str) -> set[tuple[str, str, str]]:
    return {key for key, row in use_records.TARGETS.items() if getattr(row.record, name)}


def test_the_activities_and_effects_that_have_each_record() -> None:
    assert _found() == {
        **{name: _targets(name) for name in use_records.Affects._fields},
        "replaces_attack": set(use_records.REPLACES_ATTACK),
        "dies_at_hp": set(use_records.DIES_AT),
        "hp": set(use_records.HP_GATES),
        "ends": set(use_records.ENDS),
        "hurt": set(use_records.ENDS_ON_DAMAGE),
    }
    assert {name: len(keys) for name, keys in _found().items()} == {
        "only_types": 15,
        "only_willing": 3,
        "has_any": 2,
        "at_zero_hp": 2,
        "any_number": 8,
        "replaces_attack": 7,
        "dies_at_hp": 1,
        "hp": 6,
        "ends": 34,
        "hurt": 1,
    }
    assert {
        slug: feature.critical_hit_on
        for slug in SRD.list_slugs("features")
        if (feature := SRD.get_feature(slug)) is not None and feature.critical_hit_on is not None
    } == {slug: row.record for slug, row in use_records.CRITICAL_HIT_ON.items()}


def _by_id(category: str, slug: str, attribute: str, identifier: str) -> Any:
    [found] = [x for x in getattr(_GETTERS[category](slug), attribute) if x.id == identifier]
    return found


def test_the_data_holds_the_translators_rows() -> None:
    for key, row in use_records.TARGETS.items():
        affects = _by_id(key[0], key[1], "activities", key[2]).target.affects
        record = row.record
        assert (affects.only_types, affects.only_willing, affects.has_any) == (
            record.only_types,
            record.only_willing,
            record.has_any,
        ), key
        assert affects.at_zero_hp == record.at_zero_hp, key
        assert (affects.count == "any") == record.any_number, key
    for key, dies in use_records.DIES_AT.items():
        assert _by_id(key[0], key[1], "activities", key[2]).dies_at_hp == dies.record, key
    for (category, slug, identifier), gate in use_records.HP_GATES.items():
        entry = _GETTERS[category](slug)
        assert entry is not None
        [ref] = [
            r for a in entry.activities for r in getattr(a, "effects", ()) if r.id == identifier
        ]
        assert (ref.hp_from, ref.hp_to) == gate.record, (slug, identifier)
    for key, end in use_records.ENDS.items():
        assert _by_id(key[0], key[1], "passive_effects", key[2]).ends == end.record, key


@pytest.mark.parametrize(
    "rows",
    [
        use_records.TARGETS,
        use_records.REPLACES_ATTACK,
        use_records.DIES_AT,
        use_records.HP_GATES,
        use_records.ENDS,
        use_records.ENDS_ON_DAMAGE,
        {("features", slug, ""): row for slug, row in use_records.CRITICAL_HIT_ON.items()},
    ],
)
def test_each_sentence_is_in_the_entrys_own_text(
    rows: Mapping[use_records.Key, Row[Any]],
) -> None:
    for (category, slug, identifier), row in rows.items():
        entry = _GETTERS[category](slug)
        assert entry is not None and row.said, slug
        text = plain_text(entry.description)
        if (category, slug) in _SAID_BY_THE_EFFECT:
            effect = _by_id(category, slug, "passive_effects", identifier)
            text = plain_text(effect.description)
        assert [said for said in row.said if said not in text] == [], slug
