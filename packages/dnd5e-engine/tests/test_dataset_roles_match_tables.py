"""The dataset's ``role`` and ``effects_choice`` say what the engine's spell tables say, over
the whole dataset, for as long as the engine reads its tables."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.spellcasting import (
    _ALTERNATIVES,
    _EFFECT_CHOICES,
    _FIRST_USE_AT_CAST,
    _HARMFUL_KINDS,
    _LASTING_EMANATIONS,
    _LATER_ACTIVITIES,
    _ON_HIT_DAMAGE_SPELLS,
    _alternatives,
    _is_later,
    _landed_effect_ids,
)

SRD = BundledAssetLoader()
#: The roles of an activity that a cast resolves though it harms and spends no slot.
_AT_THE_CAST = ("cast", "default_alternative", "alternative")
_MONSTER_LISTS = ("actions", "legendary_actions", "lair_actions", "special_abilities")


def _spells() -> Iterator[Any]:
    for slug in SRD.list_slugs("spells"):
        yield SRD.get_spell(slug)


def _activities() -> Iterator[tuple[Any, Any]]:
    for spell in _spells():
        yield from ((spell, activity) for activity in spell.activities)


def test_only_spells_have_the_fields() -> None:
    others: list[Any] = []
    for category, get in (
        ("items", SRD.get_item),
        ("features", SRD.get_feature),
        ("feats", SRD.get_feat),
    ):
        for slug in SRD.list_slugs(category):
            others.extend(getattr(get(slug), "activities", ()))
    for slug in SRD.list_slugs("monsters"):
        monster = SRD.get_monster(slug)
        for name in _MONSTER_LISTS:
            for action in getattr(monster, name):
                others.extend(action.activities)
    assert [a.id for a in others if a.role or getattr(a, "effects_choice", None)] == []


def test_the_damage_of_later_hits() -> None:
    found = {(s.slug, a.id) for s, a in _activities() if a.role == "on_hit"}
    assert found == {
        (s.slug, a.id)
        for s, a in _activities()
        if s.slug in _ON_HIT_DAMAGE_SPELLS and a.kind == "damage"
    }
    assert {slug for slug, _ in found} == _ON_HIT_DAMAGE_SPELLS


def test_what_a_later_turn_calls_for_by_name() -> None:
    named = {
        (s.slug, a.id)
        for s, a in _activities()
        if a.name in _LATER_ACTIVITIES.get(s.slug, ())
        or (not a.name and a.kind in _LATER_ACTIVITIES.get(s.slug, ()))
    }
    assert {(s.slug, a.id) for s, a in _activities() if a.role == "later"} == named
    # Aura of Life's row matches no activity: its heal has a name.
    assert set(_LATER_ACTIVITIES) - {slug for slug, _ in named} == {"aura-of-life"}


def test_what_harms_with_the_cast_for_no_slot() -> None:
    found = {
        s.slug
        for s, a in _activities()
        if a.role in _AT_THE_CAST and a.kind in _HARMFUL_KINDS and not a.consumption.spell_slot
    }
    assert found == _FIRST_USE_AT_CAST
    assert {s.slug for s, a in _activities() if a.role == "cast"} <= _FIRST_USE_AT_CAST


def test_the_fields_tell_what_belongs_to_a_later_turn() -> None:
    """With the roles in place of the three tables, every activity of every spell is later
    or not as it is today."""
    for spell, activity in _activities():
        on_hit = any(a.role == "on_hit" for a in spell.activities)
        told = activity.role == "later" or (
            activity.kind in _HARMFUL_KINDS
            and not activity.consumption.spell_slot
            and activity.role not in _AT_THE_CAST
            and activity.name != _LASTING_EMANATIONS.get(spell.slug)
            and not on_hit
        )
        assert told == _is_later(spell, activity), (spell.slug, activity.id)


def test_the_alternatives_and_their_order() -> None:
    for spell in _spells():
        default = [a.id for a in spell.activities if a.role == "default_alternative"]
        others = [a.id for a in spell.activities if a.role == "alternative"]
        assert default + others == [a.id for a in _alternatives(spell)], spell.slug
        assert len(default) == (spell.slug in _ALTERNATIVES), spell.slug


def test_one_effect_of_several() -> None:
    found = {(s.slug, a.id) for s, a in _activities() if getattr(a, "effects_choice", None)}
    assert found == {
        (s.slug, a.id)
        for s, a in _activities()
        if s.slug in _EFFECT_CHOICES and len(_landed_effect_ids(a)) >= 2
    }
    assert {slug for slug, _ in found} == _EFFECT_CHOICES
