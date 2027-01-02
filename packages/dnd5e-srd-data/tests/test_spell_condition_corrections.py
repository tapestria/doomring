"""The conditions a spell gives stand in its data, where upstream has them in words alone."""

from __future__ import annotations

import re

from dnd5e_srd_data import BundledAssetLoader

LOADER = BundledAssetLoader()
CONDITIONS = (
    "blinded|charmed|deafened|frightened|grappled|incapacitated|invisible|paralyzed|petrified"
    "|poisoned|prone|restrained|stunned|unconscious"
)


def test_an_effect_named_after_conditions_gives_them() -> None:
    for slug in LOADER.list_slugs("spells"):
        for effect in LOADER.get_spell(slug).passive_effects:
            if re.fullmatch(rf"(?:{CONDITIONS})(?:, (?:{CONDITIONS}))*", effect.name.lower()):
                named = set(effect.name.lower().split(", "))
                assert named <= set(effect.statuses), (slug, effect.name)


def test_ray_of_sickness_poisons_what_it_hits() -> None:
    spell = LOADER.get_spell("ray-of-sickness")
    [effect] = spell.passive_effects
    [attack] = spell.activities
    assert effect.statuses == ["poisoned"]
    assert [ref.id for ref in attack.effects] == [effect.id]


def test_only_the_willing_are_sequestered() -> None:
    [sequester] = LOADER.get_spell("sequester").activities
    assert sequester.target.affects.type == "willing"


def test_blur_gives_its_effect() -> None:
    spell = LOADER.get_spell("blur")
    [effect] = spell.passive_effects
    [cast] = spell.activities
    assert [ref.id for ref in cast.effects] == [effect.id]
