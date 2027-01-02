"""The dataset's typed records say what the engine's tables say, over the whole dataset, for as
long as the engine reads its tables."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader

from dnd5e_engine.activities.forced_movement import FORCED_MOVEMENT_RIDERS
from dnd5e_engine.activities.teleport import TELEPORT_FEATURES, TELEPORT_SPELLS
from dnd5e_engine.spell_clauses import _SAVES
from dnd5e_engine.spellcasting import _LASTING_GROUNDS

SRD = BundledAssetLoader()
_GETTERS = {"spells": SRD.get_spell, "items": SRD.get_item, "features": SRD.get_feature}


def _old(record: Any) -> dict[str, Any]:
    return record._asdict() if isinstance(record, tuple) else asdict(record)


def _fields(categories: tuple[str, ...], field: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for category in categories:
        for slug in SRD.list_slugs(category):
            record = getattr(_GETTERS[category](slug), field)
            if record is None:
                continue
            # The tables go by slug alone, so no slug may carry two records.
            assert slug not in found, slug
            found[slug] = {name: getattr(record, name) for name in type(record).model_fields}
    return found


@pytest.mark.parametrize(
    ("categories", "field", "table"),
    [
        (("spells", "items"), "save_clause", _SAVES),
        (("spells",), "lasting_ground", _LASTING_GROUNDS),
        (("spells",), "teleport", TELEPORT_SPELLS),
        (("features",), "teleport", TELEPORT_FEATURES),
        (("spells",), "forced_movement", FORCED_MOVEMENT_RIDERS),
    ],
)
def test_the_field_equals_the_table(
    categories: tuple[str, ...], field: str, table: Mapping[str, Any]
) -> None:
    assert _fields(categories, field) == {slug: _old(record) for slug, record in table.items()}
