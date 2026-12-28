"""Where upstream's data says other than the SRD 5.2 text: what an item's use does
(``_ITEM_CORRECTIONS``), what an armor is (``_ARMOR_CORRECTIONS``), and what a successful
save leaves of a monster's damage. Two of the tests walk the whole data, so that the next one
of the kind can't hide."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from dnd5e_srd_data import BundledAssetLoader
from tools.translators.foundry import (
    _ARMOR_CORRECTIONS,
    _ITEM_CORRECTIONS,
    _USES_CORRECTIONS,
    _apply_item_corrections,
    translate_generic_item_yaml,
)

LOADER = BundledAssetLoader()


def _holds(value: Any, fields: Any) -> bool:
    if isinstance(fields, dict):
        return all(_holds(value[name], want) for name, want in fields.items())
    if isinstance(fields, list):
        return len(value) == len(fields) and all(map(_holds, value, fields))
    return bool(value == fields)


@pytest.mark.parametrize("which", _ITEM_CORRECTIONS, ids=lambda which: which[0])
def test_the_data_and_the_translator_hold_each_item_correction(which: tuple[str, str]) -> None:
    slug, activity_id = which
    item = LOADER.get_item(slug)
    assert item is not None
    [activity] = [a for a in item.activities if a.id == activity_id]
    fields = _ITEM_CORRECTIONS[which]
    assert _holds(activity.model_dump(mode="json"), fields)
    # On data that lacks it, the translator puts it in; on this data it changes nothing.
    assert _apply_item_corrections(slug, [activity]) == [activity]
    [bare] = _apply_item_corrections(slug, [activity.model_copy(update=_emptied(activity))])
    assert _holds(bare.model_dump(mode="json"), fields)


def test_a_potion_is_used_up_when_it_is_drunk() -> None:
    """SRD 5.2 Potions: "Once used, a potion takes effect immediately, and it is used up"."""
    potions = 0
    for item in map(LOADER.get_item, LOADER.list_slugs("items")):
        assert item is not None
        if re.match(r"(Potion|Oil|Elixir|Philter)\b", item.name) and item.activities:
            assert item.uses is not None, item.slug
            assert (item.uses.max, item.uses.auto_destroy) == ("1", True), item.slug
            potions += 1
    assert potions > 20


def test_the_translator_gives_the_uses_that_upstream_lacks(tmp_path: Path) -> None:
    for slug, uses in _USES_CORRECTIONS.items():
        source = tmp_path / f"{slug}.yml"
        source.write_text(f"name: {slug}\nsystem:\n  identifier: {slug}\n")
        item = translate_generic_item_yaml(
            source, ingest_date=date(2026, 5, 30), ingest_version="test"
        )
        shipped = LOADER.get_item(slug)
        assert shipped is not None
        assert item.uses == shipped.uses == uses


def test_what_spends_charges_has_a_number_of_them() -> None:
    """SRD 5.2 Dragon Orb: "The orb has 7 charges and regains 1d4 + 3 expended charges daily at
    dawn." An Iron Flask counts the creature in it, and a Torch can strike again and again."""
    endless = [
        slug
        for slug in LOADER.list_slugs("items")
        if (item := LOADER.get_item(slug)) is not None
        and (item.uses is None or not item.uses.max)
        and any(t.type == "itemUses" for a in item.activities for t in a.consumption.targets)
    ]
    assert endless == ["iron-flask", "torch"]
    orb = LOADER.get_item("dragon-orb")
    assert orb is not None and orb.uses is not None
    assert (orb.uses.max, [(r.period, r.formula) for r in orb.uses.recovery]) == (
        "7",
        [("dawn", "1d4 + 3")],
    )


def _emptied(activity: Any) -> dict[str, Any]:
    return {"effects": []} if hasattr(activity, "effects") else {}


@pytest.mark.parametrize("slug", _ARMOR_CORRECTIONS)
def test_an_armor_is_what_its_text_names(slug: str) -> None:
    armor = LOADER.get_item(slug)
    assert armor is not None
    for name, value in _ARMOR_CORRECTIONS[slug].items():
        assert getattr(armor, name) == value


@pytest.mark.parametrize("category", ["items", "spells", "features"])
def test_every_effect_an_activity_names_is_its_owners(category: str) -> None:
    get = getattr(LOADER, f"get_{category.removesuffix('s')}")
    named = 0
    for slug in LOADER.list_slugs(category):
        entry = get(slug)
        own = {effect.id for effect in entry.passive_effects}
        for activity in entry.activities:
            refs = {ref.id for ref in getattr(activity, "effects", [])}
            assert refs <= own, (slug, activity.name)
            named += len(refs)
    assert named > 50


def test_a_successful_save_leaves_what_the_stat_block_says() -> None:
    read = 0
    for slug in LOADER.list_slugs("monsters"):
        monster = LOADER.get_monster(slug)
        assert monster is not None
        for action in [*monster.actions, *monster.legendary_actions]:
            # The text that shows this very field can't contradict it.
            if "@damage.onSave" in action.description:
                continue
            says_half = re.search(r"half damage|half as much", action.description, re.IGNORECASE)
            for activity in action.activities:
                if activity.kind == "save" and activity.damage.parts:
                    assert (activity.damage.on_save == "half") == bool(says_half), (
                        slug,
                        action.slug,
                    )
                    read += 1
    assert read > 20


def test_what_counts_its_uses_spends_them() -> None:
    """A walk over the magic items with charges, or a number of uses, and one thing to do
    with them. The Boots of Speed count seconds."""
    free = []
    walked = 0
    for slug in LOADER.list_slugs("items"):
        item = LOADER.get_item(slug)
        if item is None or item.item_kind != "magic_item" or item.uses is None:
            continue
        if not item.uses.max.isdigit() or not item.activities:
            continue
        walked += 1
        if not any(
            target.type in ("itemUses", "activityUses")
            for activity in item.activities
            for target in activity.consumption.targets
        ):
            free.append(slug)
    assert walked > 60
    assert free == ["boots-of-speed"]
