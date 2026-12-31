"""Every SRD monster fights through the server to an end."""

from __future__ import annotations

import re

import pytest

from glitnir_mcp import monsters as stat_blocks
from glitnir_mcp import srd
from tests.conftest import BROM, Player
from tests.test_fights import foes, turn
from tests.test_told_in_a_fight import Dice

MONSTERS = sorted(slug for category, slug, _ in srd.index() if category == "monsters")
CHAMPION = BROM | {
    "class_levels": {"fighter": 20},
    "equipment": ["plate armor", "longsword", "shield", "hand crossbow"],
}
ROUNDS = 6


@pytest.mark.parametrize("slug", MONSTERS)
async def test_a_monster_fights_to_an_end(player: Player, slug: str) -> None:
    await player.begin(CHAMPION)
    text = await player.play("start_fight", monsters=[slug], distance_ft=5, map="open-field")
    for _ in range(ROUNDS * 5):
        if turn(text) is None:
            break
        away, foe = foes(text)[0]
        result = await player.client.call_tool(
            "fight_action",
            {
                "campaign": player.code,
                "action": "attack",
                "weapon": "longsword" if away <= 5 else "hand crossbow",
                "targets": [foe],
            },
        )
        text = result.content[0].text
        if result.is_error:
            # Out of reach, out of attacks, Incapacitated: pass the turn.
            assert "It is still" in text, text
            text = await player.play("fight_action", action="end_turn")
    if turn(text) is not None:
        text = await player.play("end_fight")
    assert "The fight is" in text


COUNTS = re.compile(r"attack roll|saving throw|D20 Test|regains|takes no damage|takes \d+|explodes")
OUT_OF_A_FIGHT = re.compile(r"Restoration|Spirit Jar|Bound|Magic Rope|Soul Bag|Siege Monster")


@pytest.mark.parametrize("part", range(4))
async def test_a_fight_starts_with_the_traits_the_rules_leave_out(
    player: Player, dice: Dice, part: int
) -> None:
    """A hero can't know that a Rakshasa shrugs off spells which the engine lets land."""
    dice(1)
    await player.begin(CHAMPION)
    named = 0
    for slug in MONSTERS[part::4]:
        block = srd.lookup("monsters", slug)
        text = await player.play("start_fight", monsters=[slug], map="open-field")
        for trait in block.special_abilities:
            words = srd.act_text(block, trait, trait.description)
            played = trait.mechanic in stat_blocks.PLAYED_TRAITS
            if COUNTS.search(words) and not played and not OUT_OF_A_FIGHT.search(trait.name):
                assert f"{trait.name}: {words.split()[0]}" in text, (slug, trait.name)
                named += 1
        if "The fight is over" not in text:
            await player.play("end_fight")
        await player.play("change_hp", character="Brom", kind="healing", amount="400")
    assert named
