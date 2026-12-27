"""Tests for the pure ScaleValue resolver (Task 2).

SPIKE findings (real tokens from canonical/features/*.json, owner docs via
BundledAssetLoader):

Match rule for ``@scale.<owner>.<key>[.<suffix>]``:
  * ``<owner>`` resolves against get_class | get_subclass | get_species |
    get_feature (in that order; the ``get_feature`` fallback closed C04-S02,
    Cluster 4). The owner space includes subclasses (Land druid), species
    (Dragonborn), AND feature-owned scales (Channel Divinity's Divine Spark),
    not just classes.
  * Walk the owner doc's ``advancement[]`` for entries with
    ``type == AdvancementType.SCALE_VALUE`` carrying ``configuration.scale``.
  * ``<key>`` is ``configuration.identifier``, or the title as a slug where that
    is empty (Sneak Attack).
  * Levels in ``configuration.scale`` are sparse — pick the entry at the highest
    level <= target level.

Scale value / suffix semantics (``configuration.type``):
  * ``number``  -> entry ``{value}``; bare / ``.value`` -> int value.
  * ``dice``    -> entry ``{number, faces}``; bare -> dice expr string
    (``f"{number}d{faces}"`` when number set, else ``f"d{faces}"`` when number is
    None, e.g. Monk Martial Arts Die); ``.number`` -> int dice count;
    ``.die``    -> die string ``f"d{faces}"``.
  * ``distance`` -> entry ``{value}``; bare -> int value (Paladin aura).
"""

from __future__ import annotations

import random

import pytest
from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine.activities.conjuration import SummonRollData
from dnd5e_engine.activities.context import ActivityResolutionContext
from dnd5e_engine.activities.formula import resolve_roll_data
from dnd5e_engine.activities.scale import build_scale_values
from dnd5e_engine.types.combat import Combatant

L = BundledAssetLoader()


def _ctx(**kw: object) -> ActivityResolutionContext:
    caster = Combatant(
        entity_id="char:aaaaaaaaaaaa",
        entity_type="Character",
        name="PC",
        initiative=10,
        hp_current=20,
        attack_bonus=5,
        character_level=5,
    )
    params: dict[str, object] = dict(
        rng=random.Random(1),
        caster=caster,
        targets=[],
        event_emitter=lambda e: None,
        caster_abilities={a: 10 for a in ("str", "dex", "con", "int", "wis", "cha")},
        caster_proficiency_bonus=3,
    )
    params.update(kw)
    return ActivityResolutionContext(**params)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("owner", "level", "token", "value"),
    [
        # {1: 2, 9: 3, 16: 4}: the entry at the highest level that is reached counts.
        ({"class_slug": "barbarian"}, 5, "barbarian.rage-damage", 2),
        ({"class_slug": "barbarian"}, 9, "barbarian.rage-damage", 3),
        ({"class_slug": "barbarian"}, 16, "barbarian.rage-damage", 4),
        ({"class_slug": "barbarian"}, 0, "barbarian.rage-damage", None),
        ({"class_slug": "barbarian"}, 5, "barbarian.no-such-key", None),
        # Its identifier is empty: the title names it.
        ({"class_slug": "rogue"}, 5, "rogue.sneak-attack", "3d6"),
        ({"class_slug": "rogue"}, 5, "rogue.sneak-attack.number", 3),
        # Martial Arts has a die without a count.
        ({"class_slug": "monk"}, 5, "monk.die", "d8"),
        ({"class_slug": "bard"}, 5, "bard.inspiration.die", "d8"),
        ({"species_slug": "dragonborn"}, 5, "dragonborn.breath", "2d10"),
        ({"subclass_slug": "land"}, 3, "land.lands-aid", "2d6"),
        ({"class_slug": "paladin"}, 6, "paladin.aura", 10),
        # A granted feature has a table of its own: {2: 1, 7: 2, 13: 3, 18: 4}.
        ({"class_slug": "cleric"}, 5, "channel-divinity-cleric.spark", 1),
    ],
)
def test_what_a_scale_is_worth_at_a_level(
    owner: dict[str, str], level: int, token: str, value: int | str | None
) -> None:
    nobody = {"class_slug": None, "subclass_slug": None, "species_slug": None}
    assert build_scale_values(**nobody | owner, level=level, loader=L).get(token) == value


def test_build_scale_values_collects_class_subclass_species() -> None:
    # The pure seam helper resolves the caster's owner docs and returns a flat
    # {full-suffix: value} map keyed by the dotted token suffix.
    sv = build_scale_values(
        class_slug="barbarian",
        subclass_slug=None,
        species_slug="dragonborn",
        level=5,
        loader=L,
    )
    # class scale (number, bare)
    assert sv["barbarian.rage-damage"] == 2
    # species scale (dice, bare)
    assert sv["dragonborn.breath"] == "2d10"


def test_build_scale_values_includes_dice_suffix_variants() -> None:
    sv = build_scale_values(
        class_slug="rogue",
        subclass_slug=None,
        species_slug=None,
        level=5,
        loader=L,
    )
    assert sv["rogue.sneak-attack"] == "3d6"
    assert sv["rogue.sneak-attack.number"] == 3


def test_paren_wrapped_scale_dice_count_normalizes_to_parseable() -> None:
    # C07-S03: Divine Spark's ``(@scale.channel-divinity-cleric.spark)d8`` idiom
    # wraps the dice COUNT in parens. After the scale token resolves to the int
    # ``1`` the naive substitution is ``(1)d8``, which ``d20.parse`` rejects.
    # ``resolve_roll_data`` must collapse it back to a plain ``1d8``.
    ctx = _ctx(scale_values={"channel-divinity-cleric.spark": 1})
    resolved = resolve_roll_data("(@scale.channel-divinity-cleric.spark)d8 + 3", ctx)
    assert resolved == "1d8 + 3"


@pytest.mark.parametrize(
    ("expr", "resolved"),
    [
        ("(@flags.dnd5e.summon.level - 4)d4 + 3", "2d4 + 3"),
        ("(@flags.dnd5e.summon.level - 3)d12 + @flags.dnd5e.summon.mod", "3d12 + 4"),
        ("(@flags.dnd5e.summon.level - 7)d4", "(6 - 7)d4"),  # no such count: d20 rejects it
    ],
)
def test_a_summons_dice_count_folds_with_its_roll_data(expr: str, resolved: str) -> None:
    ctx = _ctx(summon_roll_data=SummonRollData(level=6, mod=4))
    assert resolve_roll_data(expr, ctx) == resolved


def test_summon_roll_data_is_unhandled_without_a_summons() -> None:
    with pytest.raises(ValueError, match="Unhandled roll-data token"):
        resolve_roll_data("@flags.dnd5e.summon.level", _ctx())


def test_paren_normalization_leaves_real_grouping_untouched() -> None:
    # A genuine arithmetic grouping (not a dice count) must be preserved.
    ctx = _ctx()
    assert resolve_roll_data("(2 + 3) * 2", ctx) == "(2 + 3) * 2"


def test_build_scale_values_omits_unresolvable_owner() -> None:
    # an absent class/subclass/species slug contributes nothing (no crash)
    sv = build_scale_values(
        class_slug="barbarian",
        subclass_slug="no-such-subclass",
        species_slug=None,
        level=5,
        loader=L,
    )
    assert any(k.startswith("barbarian.") for k in sv)
    assert not any(k.startswith("no-such-subclass.") for k in sv)


# --- formula.py @scale / @classes token substitution (wiring) ---


def test_formula_number_scale_substitutes_int() -> None:
    # Rage's mwak damage bonus formula: "+@scale.barbarian.rage-damage" -> "+2"
    ctx = _ctx(scale_values={"barbarian.rage-damage": 2})
    assert resolve_roll_data("+@scale.barbarian.rage-damage", ctx) == "+2"


def test_formula_dice_scale_substitutes_expr_string() -> None:
    # Sneak Attack's damage formula "@scale.rogue.sneak-attack" -> "3d6"
    ctx = _ctx(scale_values={"rogue.sneak-attack": "3d6"})
    assert resolve_roll_data("@scale.rogue.sneak-attack", ctx) == "3d6"


def test_formula_dice_scale_number_suffix_substitutes_count() -> None:
    # frenzy-style "(@scale.rogue.sneak-attack.number)d6": the count substitutes
    # to 3, and the Foundry paren-around-the-dice-count idiom collapses to the
    # d20-parseable "3d6" (C07-S03: the earlier "(3)d6" output could not actually
    # be rolled — d20.parse rejects a parenthesized dice count).
    ctx = _ctx(scale_values={"rogue.sneak-attack.number": 3})
    assert resolve_roll_data("(@scale.rogue.sneak-attack.number)d6", ctx) == "3d6"


def test_formula_classes_levels_substitutes_int() -> None:
    # Second Wind heal "@classes.fighter.levels" -> the fighter level
    ctx = _ctx(class_levels={"fighter": 5})
    assert resolve_roll_data("@classes.fighter.levels", ctx) == "5"


def test_formula_unresolved_scale_token_raises() -> None:
    ctx = _ctx(scale_values={})
    with pytest.raises(ValueError, match="Unresolved @scale token"):
        resolve_roll_data("@scale.barbarian.rage-damage", ctx)


def test_formula_unresolved_classes_levels_raises() -> None:
    ctx = _ctx(class_levels={})
    with pytest.raises(ValueError, match="Unresolved @classes levels token"):
        resolve_roll_data("@classes.fighter.levels", ctx)


@pytest.mark.parametrize(
    ("proficiencies", "expertise", "passive"),
    [([], [], 13), (["athletics"], [], 16), (["athletics"], ["athletics"], 19)],
    ids=["untrained", "proficient", "expertise"],
)
def test_skill_passive_token(proficiencies: list[str], expertise: list[str], passive: int) -> None:
    """SRD 5.2 passive score: 10 + the ability modifier, plus the Proficiency
    Bonus when proficient, doubled with Expertise (STR 16, Proficiency Bonus 3)."""
    caster = Combatant(
        entity_id="char:aaaaaaaaaaaa",
        entity_type="Character",
        name="PC",
        initiative=10,
        hp_current=20,
        attack_bonus=5,
        character_level=5,
        skill_proficiencies=proficiencies,
        skill_expertise=expertise,
    )
    abilities = {a: 10 for a in ("str", "dex", "con", "int", "wis", "cha")} | {"str": 16}
    ctx = _ctx(caster=caster, caster_abilities=abilities)
    assert resolve_roll_data("@skills.ath.passive", ctx) == str(passive)


def test_an_unknown_skill_code_raises() -> None:
    with pytest.raises(ValueError, match="unknown skill code"):
        resolve_roll_data("@skills.zzz.passive", _ctx())
