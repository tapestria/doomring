"""What features, spells and an Aura of Protection add to a saving throw counts on every
saving throw of a combat: the one a spell forces, the one that keeps Concentration, the one
against a Shove."""

from __future__ import annotations

from typing import Any

import pytest
from dnd5e_srd_data.schema.common import PassiveEffect

from dnd5e_engine import ActiveEffect, unread_changes
from dnd5e_engine.activities.effects import passive_effect_to_active_effect
from dnd5e_engine.events import ConcentrationCheck, DeathSaveRolled, SaveRolled
from dnd5e_engine.lib_loader import get_lib_loader
from dnd5e_engine.orchestrator import _LiveCombat
from dnd5e_engine.spatial import cell_id
from dnd5e_engine.types.effects import ActiveEffectChange
from tests.c21_support import act, events, foe, monster_turn, pc, start

HERO, MAGE, FRIEND = "char:hero", "char:mage", "char:friend"
FORCES = {
    "DEX": "sacred-flame",
    "INT": "befuddlement",
    "WIS": "hold-person",
    "CHA": "banishment",
}
LOADER = get_lib_loader()


def _always_on(slug: str) -> list[PassiveEffect]:
    feature = LOADER.get_feature(slug)
    return [e for e in feature.passive_effects if not e.disabled] if feature else []


# (feature, ability) of every feature of the data with Advantage on an ability's saves that
# nobody has to switch on.
ADVANTAGE = sorted(
    (slug, change.key.split(".")[2].upper())
    for slug in LOADER.list_slugs("features")
    for effect in _always_on(slug)
    for change in effect.changes
    if change.key.endswith(".save.roll.mode")
)


def _owner(feature: str) -> dict[str, Any]:
    """A character of the class or species that grants ``feature``."""
    for slug in LOADER.list_slugs("classes"):
        found = LOADER.get_class(slug)
        if found and feature in {g.slug for g in found.granted_features}:
            return {"class_slug": slug, "character_level": 20}
    for slug in LOADER.list_slugs("species"):
        species = LOADER.get_species(slug)
        if species and feature in {g.slug for g in species.granted_features}:
            return {"species_slug": slug, "character_level": 1}
    raise AssertionError(f"nobody has {feature}")


def _forced(spell: str, seed: int = 1, **hero: Any) -> tuple[SaveRolled, _LiveCombat]:
    """The save a mage's ``spell`` forces on the hero, 10 feet from a friend."""
    party = [
        pc(
            MAGE,
            class_slug="wizard",
            character_level=17,
            intelligence=20,
            spells_known=[spell],
            spell_slots={level: 1 for level in range(1, 10)},
            zone_id=cell_id(0, 0),
        ),
        pc(HERO, **({"initiative": 10, "zone_id": cell_id(3, 0)} | hero)),
    ]
    handle, live = start(party, seed=seed, encounter=[foe(zone_id=cell_id(9, 9))])
    act(handle, MAGE, intent_type="cast_spell", spell_id=spell, target_id=HERO)
    [save] = [e for e in events(live, SaveRolled) if e.target_id == HERO]
    return save, live


def test_the_data_has_such_features() -> None:
    assert {"danger-sense", "gnomish-cunning"} <= {feature for feature, _ in ADVANTAGE}


@pytest.mark.parametrize(("feature", "ability"), ADVANTAGE)
def test_a_feature_gives_advantage_on_the_save_a_spell_forces(feature: str, ability: str) -> None:
    save, _ = _forced(FORCES[ability], **_owner(feature))
    assert save.advantage == "advantage"
    assert save.causes == [feature.replace("-", " ").title()]
    assert _forced(FORCES[ability])[0].advantage == "normal"


def test_a_save_says_what_cover_is_in_it() -> None:
    """SRD 5.2 Half Cover: "+2 bonus to AC and Dexterity saving throws"."""
    between = pc(FRIEND, initiative=5, zone_id=cell_id(2, 0))
    party = [
        pc(MAGE, class_slug="wizard", character_level=5, spells_known=["befuddlement"]),
        pc(HERO, initiative=10, zone_id=cell_id(4, 0)),
        between,
    ]
    covers = {}
    for weapon, ability in (("acid", "dex"), ("sacred-flame", "dex")):
        handle, live = start(party, seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
        intent = (
            {"intent_type": "cast_spell", "spell_id": weapon}
            if weapon == "sacred-flame"
            else {"intent_type": "use_item", "item_id": weapon}
        )
        act(handle, MAGE, target_id=HERO, **intent)
        [save] = events(live, SaveRolled)
        assert save.ability == ability
        covers[weapon] = (save.target_cover, save.modifier)
    # "The target gains no benefit from Half Cover ... for this save."
    assert covers == {"acid": ("half", 2), "sacred-flame": ("none", 0)}


def test_beacon_of_hope_helps_death_saves() -> None:
    """SRD 5.2 Beacon of Hope: "each target has Advantage on Wisdom saving throws and Death
    Saving Throws"."""
    [hopeful] = LOADER.get_spell("beacon-of-hope").passive_effects  # type: ignore[union-attr]
    helped = passive_effect_to_active_effect(hopeful, target_id=HERO, caster_id=FRIEND)
    assert unread_changes(helped) == ()
    for held, mode in (([helped], "advantage"), ([], "normal")):
        party = [pc(FRIEND), pc(HERO, initiative=10, hp_current=0)]
        handle, live = start(party, seed=1, active_effects=held)
        act(handle, FRIEND, intent_type="pass")
        [save] = events(live, DeathSaveRolled)
        assert (save.advantage, len(save.dice)) == (mode, 1 + len(held))
        assert save.causes == ["Hopeful"] * len(held)


def _paladin(level: int, away: int, **fields: Any) -> Any:
    return pc(
        FRIEND,
        **(
            {
                "class_slug": "paladin",
                "character_level": level,
                "charisma": 18,
                "initiative": 5,
                "zone_id": cell_id(away, 5),
            }
            | fields
        ),
    )


def _shoved(friend: Any) -> int | None:
    """The modifier of a hero 25 feet down the map whom a companion shoves."""
    party = [pc(MAGE, zone_id=cell_id(0, 4)), pc(HERO, initiative=15, zone_id=cell_id(0, 5))]
    handle, live = start([*party, friend], seed=1, encounter=[foe(zone_id=cell_id(9, 9))])
    act(handle, MAGE, intent_type="shove", target_id=HERO)
    return events(live, SaveRolled)[0].modifier


@pytest.mark.parametrize(
    ("level", "away", "bonus"),
    [(5, 1, 0), (6, 2, 4), (6, 3, 0), (17, 3, 0), (18, 6, 4), (18, 7, 0)],
)
def test_an_aura_of_protection_reaches_as_far_as_its_level(
    level: int, away: int, bonus: int
) -> None:
    """SRD 5.2: "a 10-foot Emanation"; Aura Expansion, level 18: "a 30-foot Emanation"."""
    assert _shoved(_paladin(level, away)) == bonus


def test_an_aura_ends_with_its_paladin_s_senses_and_adds_one_at_least() -> None:
    asleep = ActiveEffect(
        id="e", name="Sleep", origin="cast:e:e", target_id=FRIEND, statuses=["unconscious"]
    )
    party = [
        pc(MAGE),
        pc(HERO, initiative=15, zone_id=cell_id(0, 1)),
        _paladin(6, 1, zone_id=cell_id(1, 1)),
    ]
    handle, live = start(party, seed=1, active_effects=[asleep])
    act(handle, MAGE, intent_type="shove", target_id=HERO)
    assert events(live, SaveRolled)[0].modifier == 0
    assert _shoved(_paladin(6, 1, charisma=8)) == 1


def test_a_paladin_has_the_aura_too() -> None:
    save, _ = _forced("sacred-flame", class_slug="paladin", character_level=6, charisma=18)
    assert save.modifier == 4


def _concentration(**hero: Any) -> ConcentrationCheck:
    """The hero is hit while concentrating on Bless."""
    for seed in range(1, 30):
        fields = {
            "class_slug": "cleric",
            "character_level": 5,
            "wisdom": 16,
            "hp_current": 400,
            "hp_max": 400,
            "spells_known": ["bless"],
            "spell_slots": {1: 1},
            "ac": 1,
        }
        handle, live = start([pc(HERO, **(fields | hero))], seed=seed)
        act(handle, HERO, intent_type="cast_spell", spell_id="bless", target_ids=[HERO])
        monster_turn(handle)
        if checks := events(live, ConcentrationCheck):
            return checks[0]
    raise AssertionError("the foe never hit")


def test_what_helps_a_save_helps_to_keep_concentration() -> None:
    """The blessed cleric's d4; and Eldritch Mind's Advantage."""
    check = _concentration()
    assert check.natural is not None
    assert check.modifier is not None
    assert 1 <= check.roll_total - check.natural - check.modifier <= 4
    assert check.advantage == "normal"
    warlock = {"classes": {"cleric": 4, "warlock": 1}, "chosen_features": ("eldritch-mind",)}
    assert _concentration(**warlock).advantage == "advantage"


def _death_saves(friend: Any = None, *effects: ActiveEffect) -> list[DeathSaveRolled]:
    """The first death save of a hero at 0 Hit Points, 10 feet from a friend, by seed."""
    found = []
    for seed in range(12):
        hero = pc(HERO, hp_current=0, zone_id=cell_id(0, 5))
        party = [hero, *([friend] if friend else [])]
        encounter = [foe(zone_id=cell_id(9, 9))]
        _, live = start(party, seed=seed, encounter=encounter, active_effects=list(effects))
        found.append(events(live, DeathSaveRolled)[0])
    return found


@pytest.mark.parametrize(
    ("friend", "spell", "least", "most"),
    [(None, None, 0, 0), (True, None, 4, 4), (None, "1d4", 1, 4), (None, "-1d4", -4, -1)],
)
def test_what_helps_a_save_helps_a_death_save(
    friend: bool | None, spell: str | None, least: int, most: int
) -> None:
    """SRD 5.2 Death Saving Throws: "you must make a special saving throw", so an Aura of
    Protection, Bless and Bane count on it."""
    effects = []
    if spell:
        change = ActiveEffectChange(key="system.bonuses.abilities.save", mode="add", value=spell)
        effects = [
            ActiveEffect(
                id="b", name="B", origin=f"cast:b:{FRIEND}", target_id=HERO, changes=[change]
            )
        ]
    saves = _death_saves(_paladin(6, 2) if friend else None, *effects)
    for save in saves:
        assert save.natural is not None
        assert least <= save.roll_total - save.natural <= most
        assert save.modifier == save.roll_total - save.natural
        if save.natural not in (1, 20):
            assert (save.outcome == "success") == (save.roll_total >= 10)
    lifted = [s for s in saves if s.natural and (s.natural >= 10) != (s.roll_total >= 10)]
    assert bool(lifted) == bool(friend or spell)
