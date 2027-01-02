"""``CreatureNumbers`` holds the numbers a fight rolls with.

Every stat block of the dataset and every hero of the seeded fights of
``scripts/fight_check.py`` is seated in a fight, and the numbers of
``activities/actor_stats`` on its ``Combatant`` are the ones expected.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.monster import Monster

from dnd5e_engine import (
    CharacterBuildSpec,
    CombatInstance,
    EncounterMemberSpec,
    GridScene,
    PartyMemberSpec,
    build_party_member,
    cell_id,
    derive_sheet,
    make_build_spec,
    start_combat,
)
from dnd5e_engine.activities.actor_stats import (
    ABILITY_CODES,
    D20Modifier,
    ability_modifier_of,
    ability_scores_of,
    check_modifier,
    proficiency_bonus_of,
    save_modifier,
)
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.creature.numbers import CreatureNumbers
from dnd5e_engine.lib_loader import set_lib_loader_for_tests
from dnd5e_engine.orchestrator import _get_live
from dnd5e_engine.rules.skills import SKILL_ABILITIES
from dnd5e_engine.testing import build_hydration_payload
from dnd5e_engine.types.combat import Combatant
from scripts import fight_check

LOADER = BundledAssetLoader()
MONSTERS: list[Monster] = [
    monster for slug in LOADER.list_slugs("monsters") if (monster := LOADER.get_monster(slug))
]
WIDTH = 20


@pytest.fixture(autouse=True)
def _bundled_loader() -> Iterator[None]:
    set_lib_loader_for_tests(LOADER)
    yield
    set_lib_loader_for_tests(None)


def _foe(monster: Monster) -> EncounterMemberSpec:
    return EncounterMemberSpec(
        entity_id=f"foe:{monster.slug}",
        entity_type="Monster",
        name=monster.slug,
        initiative=1,
        hp_current=monster.hp,
        hp_max=monster.hp,
        ac=monster.ac,
        monster_template_slug=monster.slug,
        zone_id=cell_id(0, 0),
    )


def _fight(
    party: Sequence[PartyMemberSpec], encounter: Sequence[EncounterMemberSpec] = ()
) -> _LiveCombat:
    """A fight of these, against one more monster when no foe is named."""
    encounter = encounter or [_foe(MONSTERS[0])]
    height = (len(party) + len(encounter)) // WIDTH + 1
    cells = (cell_id(column, row) for row in range(height) for column in range(WIDTH))
    result = asyncio.run(
        start_combat(
            session_id="creature-numbers",
            party=[member.model_copy(update={"zone_id": next(cells)}) for member in party],
            encounter=[member.model_copy(update={"zone_id": next(cells)}) for member in encounter],
            grid_scene=GridScene(width=WIDTH, height=height),
            rng_seed=1,
        )
    )
    return _get_live(result.handle)


def _seated(
    party: Sequence[PartyMemberSpec], encounter: Sequence[EncounterMemberSpec] = ()
) -> dict[str, Combatant]:
    return {c.entity_id: c for c in _fight(party, encounter).initiative}


def _hero(**stated: Any) -> PartyMemberSpec:
    return PartyMemberSpec(
        entity_id="char:hero",
        name="Hero",
        initiative=1,
        hp_current=10,
        hp_max=10,
        ac=10,
        zone_id=cell_id(0, 0),
        **stated,
    )


def _assert_rolls_like(numbers: CreatureNumbers, combatant: Combatant) -> None:
    who = combatant.name
    assert numbers.ability_scores == ability_scores_of(combatant), who
    assert numbers.proficiency_bonus == proficiency_bonus_of(combatant), who
    skills = (None, *SKILL_ABILITIES, *combatant.skill_proficiencies)
    for ability in ABILITY_CODES:
        assert numbers.ability_modifier(ability) == ability_modifier_of(combatant, ability), who
        assert numbers.save_modifier(ability) == save_modifier(combatant, ability), who
        for skill in skills:
            expected = check_modifier(combatant, ability, skill)
            assert numbers.check_modifier(ability, skill) == expected, (who, ability, skill)


def test_every_stat_block_has_the_numbers_it_fights_with() -> None:
    seated = _seated([_hero()], [_foe(monster) for monster in MONSTERS])
    assert MONSTERS
    for monster in MONSTERS:
        combatant = seated[f"foe:{monster.slug}"]
        _assert_rolls_like(CreatureNumbers.from_stat_block(monster), combatant)
        _assert_rolls_like(CreatureNumbers.from_combatant(combatant), combatant)


def test_the_printed_totals_that_are_not_what_the_creature_rolls() -> None:
    """A named difference between the stat blocks and the engine: these print a total
    that is neither once nor twice the Proficiency Bonus over the modifier."""
    otherwise: dict[tuple[str, str], tuple[int, int]] = {}
    for monster in MONSTERS:
        numbers = CreatureNumbers.from_stat_block(monster)
        for code in ABILITY_CODES:
            printed = getattr(monster.saving_throws, code)
            if printed is not None and printed != numbers.save_modifier(code).total:
                otherwise[monster.slug, code] = (printed, numbers.save_modifier(code).total)
        for skill, printed in monster.skills.model_dump().items():
            if printed is None:
                continue
            ability = next(a for a in ABILITY_CODES if SKILL_ABILITIES[skill].startswith(a))
            rolled = numbers.check_modifier(ability, skill).total
            if printed != rolled:
                otherwise[monster.slug, skill] = (printed, rolled)
    assert otherwise == {
        ("giant-frog", "stealth"): (4, 3),
        ("shambling-mound", "stealth"): (3, 2),
    }


def _seeded_parties(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[list[PartyMemberSpec]], list[tuple[CharacterBuildSpec, PartyMemberSpec]]]:
    """The party of each seeded fight as it starts, and every build behind them."""
    parties: list[list[PartyMemberSpec]] = []
    builds: list[tuple[CharacterBuildSpec, PartyMemberSpec]] = []

    def building(
        build: CharacterBuildSpec, instance: CombatInstance, **kwargs: Any
    ) -> PartyMemberSpec:
        member = build_party_member(build, instance, **kwargs)
        builds.append((build, member))
        return member

    class _PartySeenError(Exception):
        pass

    async def starting(*, party: list[PartyMemberSpec], **_: Any) -> None:
        parties.append(party)
        raise _PartySeenError

    monkeypatch.setattr(fight_check, "build_party_member", building)
    monkeypatch.setattr(fight_check, "start_combat", starting)
    for number in (*range(fight_check.FIGHTS), *fight_check.TRAINED):
        with pytest.raises(_PartySeenError):
            asyncio.run(fight_check.play(number))
    monkeypatch.undo()
    return parties, builds


def test_the_heroes_of_the_seeded_fights(monkeypatch: pytest.MonkeyPatch) -> None:
    parties, builds = _seeded_parties(monkeypatch)
    for party in parties:
        seated = _seated(party)
        for member in party:
            combatant = seated[member.entity_id]
            _assert_rolls_like(CreatureNumbers.from_combatant(combatant), combatant)
    assert builds
    for build, member in builds:
        combatant = _seated([member])[member.entity_id]
        sheet = derive_sheet(build, loader=LOADER)
        _assert_rolls_like(CreatureNumbers.from_sheet(sheet), combatant)


@pytest.mark.parametrize(
    ("class_slug", "choices", "jack", "reliable"),
    [
        ("bard", ("skill:perception",), True, False),
        ("rogue", ("skill:stealth", "skill:perception", "expertise:stealth"), False, True),
    ],
)
def test_a_sheet_with_skills(
    class_slug: str, choices: tuple[str, ...], jack: bool, reliable: bool
) -> None:
    """The seeded heroes choose no skills, and none is high enough for Reliable Talent."""
    build = make_build_spec(
        species_slug="human",
        class_slug=class_slug,
        level=7,
        selected_choices=choices,
    )
    instance = CombatInstance(entity_id="char:hero", name="Hero", zone_id=cell_id(0, 0))
    combatant = _seated([build_party_member(build, instance, loader=LOADER)])["char:hero"]
    numbers = CreatureNumbers.from_sheet(derive_sheet(build, loader=LOADER))
    _assert_rolls_like(numbers, combatant)
    assert numbers.skill_proficiencies
    assert (numbers.jack_of_all_trades, numbers.reliable_talent) == (jack, reliable)
    # A Combatant records neither.
    seen = CreatureNumbers.from_combatant(combatant)
    assert (seen.jack_of_all_trades, seen.reliable_talent) == (False, False)


def test_expertise_without_proficiency_adds_nothing() -> None:
    """A host may state the one without the other."""
    hero = _hero(
        character_level=5, intelligence=14, skill_proficiencies=(), skill_expertise=("arcana",)
    )
    combatant = _seated([hero])["char:hero"]
    numbers = CreatureNumbers.from_combatant(combatant)
    _assert_rolls_like(numbers, combatant)
    assert numbers.check_modifier("int", "arcana") == D20Modifier("int", 2, 0, False, 2)


def test_a_tool_adds_its_proficiency_but_not_to_a_check_activity() -> None:
    """A named difference inside the engine: ``check_modifier`` adds the Proficiency
    Bonus for a tool, as the SRD does, and what a check activity is told of the
    creature leaves the tool out, so that it adds the ability modifier alone."""
    hero = _hero(character_level=5, dexterity=14, skill_proficiencies=("stealth", "thief"))
    live = _fight([hero])
    combatant = next(c for c in live.initiative if c.entity_id == "char:hero")
    numbers = CreatureNumbers.from_combatant(combatant)
    _assert_rolls_like(numbers, combatant)
    assert numbers.check_modifier("dex", "thief") == D20Modifier("dex", 2, 3, False, 5)
    told = build_hydration_payload(live)["check_modifiers"]["char:hero"]
    assert told["skills"] == {"stealth": 5}
    assert told["ability_mods"]["dex"] == 2
