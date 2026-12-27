"""What the rules engine leaves to the table is said, whoever does it: a hero, an item, a
monster or an ally."""

from __future__ import annotations

import re

import pytest

from glitnir_mcp import leftovers, srd
from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import Dice, turn_of

LEFT = "The rules engine doesn't work out"
SPELLS = {slug for slug in leftovers.ONCE_IT_HOLDS if srd.library().get_spell(slug)}
FOR_THE = {
    "dominate-beast": "brown bear",
    "charm-person": "commoner",
    "dominate-person": "commoner",
}
PARTS = 4
CASTERS = [
    slug
    for slug in sorted(srd.library().list_slugs("monsters"))
    if any("pell" in act.name for act in srd.lookup("monsters", slug).actions)
]


def test_the_tables_name_what_exists() -> None:
    for slug in {*leftovers.ONCE_IT_HOLDS, *leftovers.UNSAID}:
        found = [srd.library().get_spell(slug), srd.library().get_item(slug)]
        assert len([entry for entry in found if entry is not None]) == 1, slug


@pytest.mark.parametrize("slug", sorted(SPELLS))
async def test_a_spell_that_holds_says_what_is_left_of_it(
    player: Player, dice: Dice, slug: str
) -> None:
    """And only then: a target that saves has nothing left to be told of."""
    mage = MIRA | {
        "class_levels": {"wizard": 17},
        "spells": [slug],
        "house_rule": "Any spell list.",
    }
    await player.begin(mage)
    foe = FOR_THE.get(slug, "ogre")
    seen = set()
    for seed in range(1, 25):
        dice(seed)
        await player.play(
            "start_fight", monsters=[foe], distance_ft=20, surprised="foes", map="open-field"
        )
        await turn_of(player, "Mira")
        level = srd.lookup("spells", slug).level
        text = await player.play(
            "fight_action", action="cast_spell", spell=slug, targets=[foe], slot_level=level
        )
        held = bool(re.search(r" save: \d+ vs DC \d+ \([^)]*\), fails|takes effect on", text))
        assert (leftovers.ONCE_IT_HOLDS[slug] in text) == held, text
        seen.add(held)
        if seen == {True, False}:
            return
        if "The fight is over" not in text:
            await player.play("end_fight")
        await player.play("change_hp", character="Mira", kind="healing", amount="200")
        await player.play("take_rest", kind="long")
    assert True in seen


@pytest.mark.parametrize("part", range(PARTS))
async def test_a_monsters_spell_says_what_is_left_of_it(
    player: Player, dice: Dice, part: int
) -> None:
    hero = BROM | {"class_levels": {"fighter": 20}}
    named = 0
    for number, slug in enumerate(CASTERS[part::PARTS]):
        player.code = ""
        dice(number)
        await player.begin(hero, MIRA)
        text = await player.play("start_fight", monsters=[slug], distance_ft=30, map="open-field")
        for _ in range(4):
            for name in re.findall(r"^.* casts (.+?)(?: with a level \d slot)?\.$", text, re.M):
                spell = srd.find("spells", name)
                cast = text.partition(f" casts {name}")[2]
                failed = f"({name}), fails" in cast
                if spell in leftovers.UNSAID or (failed and spell in {"command", *SPELLS}):
                    assert re.search(rf" cast {name}\. (The Hit [^.]+\. )?{LEFT}", text), text
                    named += 1
            if "The fight is over" in text:
                break
            asked = "THE FIGHT WAITS FOR A PLAYER" in text
            text = await player.play("fight_action", action="no_reaction" if asked else "end_turn")
    assert named


async def test_an_orb_that_leaps_says_so(player: Player, dice: Dice) -> None:
    await player.begin(MIRA | {"spells": ["chromatic orb"]})
    seen = set()
    for seed in range(1, 25):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=30, map="open-field")
        await turn_of(player, "Mira")
        text = await player.play(
            "fight_action",
            action="cast_spell",
            spell="chromatic orb",
            targets=["ogre"],
            damage_type="cold",
        )
        assert " acid damage" not in text
        seen.add("so the orb leaps to another target" in text)
        await player.play("end_fight")
        await player.play("change_hp", character="Mira", kind="healing", amount="200")
        await player.play("take_rest", kind="long")
    assert seen == {True, False}


async def test_a_net_says_how_to_get_out(player: Player, dice: Dice) -> None:
    await player.begin(BROM | {"equipment": ["longsword", "net"]})
    for seed in range(1, 25):
        dice(seed)
        await player.play("start_fight", monsters=["ogre"], distance_ft=10, map="open-field")
        await turn_of(player, "Brom")
        text = await player.play("fight_action", action="use_item", item="net", targets=["ogre"])
        assert ("a DC 10 Strength (Athletics) check as an action" in text) == ("), fails" in text)
        if "), fails" in text:
            return
        await player.play("end_fight")
        await player.play("change_hp", character="Brom", kind="healing", amount="200")
        await player.play("take_rest", kind="long")
    pytest.fail("Nobody was caught")
