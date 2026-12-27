"""The damage a class feature adds by itself is in the hit: nobody has to ask for it."""

from __future__ import annotations

from typing import Any

import pytest

from dnd5e_engine.events import AttackRolled, DamageApplied
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.orchestrator import _LiveCombat
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, FOE = "char:hero", "mon:foe"
SCORES = {"intelligence": 18, "wisdom": 18, "charisma": 18}
CLERIC = {"class_slug": "cleric", "character_level": 8, **SCORES}
DRUID = {"class_slug": "druid", "character_level": 8, **SCORES}
WARLOCK = {"class_slug": "warlock", "character_level": 5, **SCORES}
EVOKER = {"class_slug": "wizard", "subclass_slug": "evoker", "character_level": 10, **SCORES}
SPELLS = [get_lib_loader().get_spell(slug) for slug in get_lib_loader().list_slugs("spells")]


def _cast(hero: dict[str, Any], slug: str, level: int, seed: int) -> _LiveCombat:
    known = {"spells_known": [slug], "spell_slots": {level: 1} if level else {}}
    handle, live = start([pc(HERO, **hero, **known)], seed=seed)
    cast = {"spell_id": slug, "slot_level": level or None, "target_id": FOE}
    act(handle, HERO, intent_type="cast_spell", **cast)
    return live


def _hurt(live: _LiveCombat) -> list[int]:
    return [hit.amount for hit in events(live, DamageApplied) if hit.target_id == FOE]


@pytest.mark.parametrize(
    ("hero", "feature"),
    [
        (CLERIC, "blessed-strikes-potent-spellcasting"),
        (DRUID, "elemental-fury-potent-spellcasting"),
        (WARLOCK, "agonizing-blast"),
    ],
)
def test_every_damage_roll_of_the_cantrip_has_the_modifier(
    hero: dict[str, Any], feature: str
) -> None:
    """The same dice, with and without the feature: each hit of it deals 4 more."""
    raised = set()
    for spell in SPELLS:
        if spell is None or spell.level or hero["class_slug"] not in spell.classes:
            continue
        for seed in range(6):
            without = _hurt(_cast(hero, spell.slug, 0, seed))
            having = _hurt(_cast(hero | {"chosen_features": [feature]}, spell.slug, 0, seed))
            more = [b - a for a, b in zip(without, having, strict=True) if b]
            if feature == "agonizing-blast" and spell.slug != "eldritch-blast":
                assert set(more) <= {0}, spell.slug
            else:
                assert set(more) <= {4}, spell.slug
                raised |= {spell.slug for _ in more}
    known = {
        "cleric": {"sacred-flame"},
        "druid": {"poison-spray", "produce-flame", "starry-wisp"},
        "warlock": {"eldritch-blast"},
    }
    assert raised == known[hero["class_slug"]]


def test_empowered_evocation_is_in_one_damage_roll_of_each_evocation() -> None:
    raised = set()
    for spell in SPELLS:
        if spell is None or "wizard" not in spell.classes or not 0 < spell.level <= 5:
            continue
        if spell.casting_time.unit != "action" or not any(
            getattr(getattr(a, "damage", None), "parts", None) for a in spell.activities
        ):
            continue
        for seed in range(3):
            plain, evoker = (
                sum(_hurt(_cast(EVOKER | {"character_level": level}, spell.slug, 5, seed)))
                for level in (9, 10)
            )
            if plain == evoker == 0:
                continue
            # A successful save halves the bonus with the rest of the roll.
            assert evoker - plain in ((2, 4) if spell.school == "evo" else (0,)), spell.slug
            raised |= {spell.slug} if evoker > plain else set()
    assert {
        "fireball",
        "scorching-ray",
        "cone-of-cold",
        "lightning-bolt",
        "magic-missile",
    } <= raised


@pytest.mark.parametrize(
    ("hero", "feature", "types"),
    [
        (CLERIC, "blessed-strikes-divine-strike", ("radiant", "necrotic")),
        (DRUID, "elemental-fury-primal-strike", ("cold", "fire", "lightning", "thunder")),
    ],
)
def test_a_strike_is_in_the_first_hit_of_each_own_turn(
    hero: dict[str, Any], feature: str, types: tuple[str, ...]
) -> None:
    for level, most in ((8, 8), (15, 16)):
        rolled: set[int] = set()
        for seed in range(30):
            chosen = types[seed % len(types)]
            strong = hero | {"character_level": level, "chosen_features": [feature]}
            handle, live = start([pc(HERO, **strong)], seed=seed)
            swing = {"intent_type": "attack", "weapon_id": "quarterstaff", "target_id": FOE}
            act(handle, HERO, **swing, damage_type=chosen)
            (roll,) = events(live, AttackRolled)
            extra = [hit for hit in events(live, DamageApplied) if hit.damage_type in types]
            assert [hit.damage_type for hit in extra] == ([chosen] if roll.is_hit else [])
            if extra and not roll.is_crit:
                rolled.add(extra[0].amount)
        assert set(rolled) <= set(range(most // 8, most + 1))
        assert max(rolled) > most // 2


def test_an_unarmed_strike_or_a_second_hit_has_no_divine_strike() -> None:
    strong = CLERIC | {"chosen_features": ["blessed-strikes-divine-strike"]}
    for weapon in ("unarmed-strike", "mace"):
        handle, live = start([pc(HERO, **strong, equipment=["mace", "light-hammer"])], seed=3)
        act(handle, HERO, intent_type="attack", weapon_id=weapon, target_id=FOE)
        monster_turn(handle)
        hits = [hit.damage_type for hit in events(live, DamageApplied) if hit.target_id == FOE]
        assert hits == ["bludgeoning", *(["radiant"] if weapon == "mace" else [])]


def test_the_strike_comes_back_with_the_next_turn() -> None:
    strong = CLERIC | {"chosen_features": ["blessed-strikes-divine-strike"]}
    handle, live = start([pc(HERO, **strong)], seed=1)
    for _ in range(3):
        act(handle, HERO, intent_type="attack", weapon_id="mace", target_id=FOE)
        monster_turn(handle)
    kinds = [hit.damage_type for hit in events(live, DamageApplied) if hit.target_id == FOE]
    assert kinds.count("radiant") == kinds.count("bludgeoning") >= 2
