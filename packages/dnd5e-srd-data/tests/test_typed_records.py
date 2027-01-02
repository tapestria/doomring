"""The records of ``schema/records.py``: every entry that has one, and that its text says so."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from dnd5e_srd_data import BundledAssetLoader
from tools.translators import records
from tools.translators.spell_ending import plain_text

SRD = BundledAssetLoader()

_HOLDERS: tuple[tuple[str, str, Mapping[str, records.Row[Any]]], ...] = (
    ("spells", "save_clause", records.SPELL_SAVE_CLAUSES),
    ("spells", "lasting_ground", records.LASTING_GROUNDS),
    ("spells", "teleport", records.SPELL_TELEPORTS),
    ("spells", "forced_movement", records.FORCED_MOVEMENTS),
    ("items", "save_clause", records.ITEM_SAVE_CLAUSES),
    ("features", "teleport", records.FEATURE_TELEPORTS),
)
_GETTERS = {"spells": SRD.get_spell, "items": SRD.get_item, "features": SRD.get_feature}


def _with(category: str, field: str) -> dict[str, Any]:
    entries = ((slug, _GETTERS[category](slug)) for slug in SRD.list_slugs(category))
    return {slug: value for slug, entry in entries if (value := getattr(entry, field)) is not None}


def test_the_entries_that_have_each_record() -> None:
    assert {(c, f): sorted(_with(c, f)) for c, f, _ in _HOLDERS} == {
        ("spells", "save_clause"): [
            "blight",
            "charm-monster",
            "charm-person",
            "dominate-beast",
            "dominate-monster",
            "dominate-person",
            "enthrall",
            "flesh-to-stone",
            "modify-memory",
            "shatter",
            "sleep",
        ],
        ("spells", "lasting_ground"): [
            "black-tentacles",
            "cloudkill",
            "entangle",
            "grease",
            "ice-storm",
            "insect-plague",
            "moonbeam",
            "sleet-storm",
            "spike-growth",
            "web",
        ],
        ("spells", "teleport"): ["dimension-door", "misty-step"],
        ("spells", "forced_movement"): ["thunderwave"],
        ("items", "save_clause"): ["dust-of-sneezing-and-choking"],
        ("features", "teleport"): ["clouds-jaunt"],
    }


@pytest.mark.parametrize(("category", "field", "rows"), _HOLDERS)
def test_the_data_holds_the_translators_rows(
    category: str, field: str, rows: Mapping[str, records.Row[Any]]
) -> None:
    assert _with(category, field) == {slug: row.record for slug, row in rows.items()}


@pytest.mark.parametrize(("category", "field", "rows"), _HOLDERS)
def test_each_sentence_is_in_the_entrys_own_text(
    category: str, field: str, rows: Mapping[str, records.Row[Any]]
) -> None:
    for slug, row in rows.items():
        entry = _GETTERS[category](slug)
        assert entry is not None and row.said, slug
        text = plain_text(entry.description)
        assert [said for said in row.said if said not in text] == [], slug


def test_the_traits_a_ground_names_say_so() -> None:
    named = {
        trait
        for row in records.LASTING_GROUNDS.values()
        for trait in (row.record.crossed_with, row.record.no_hold_with)
        if trait is not None
    }
    assert named == set(records.GROUND_TRAITS)
    for slug, said in records.GROUND_TRAITS.items():
        trait = SRD.get_trait(slug)
        assert trait is not None
        assert said in plain_text(trait.description), slug
