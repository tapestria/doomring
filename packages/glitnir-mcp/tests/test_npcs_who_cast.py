"""An NPC casts the spells of the stat block outside a fight too, from the same uses.

SRD 5.2 Priest, Divine Aid (3/Day): "The priest casts Bless, Dispel Magic, Healing Word, or
Lesser Restoration, using the same spellcasting ability as Spellcasting." Spellcasting: "At Will:
Light, Thaumaturgy", "1/Day Each: Spirit Guardians". Its Wisdom is 16.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BROM, Player
from tests.test_told_in_a_fight import Dice, cast, caster, turn_of

HILD = "Mother Hild"
ALL = "bless, dispel-magic, healing-word and lesser-restoration"


async def with_a_priest(player: Player, block: str = "priest", *heroes: dict[str, Any]) -> None:
    await player.begin(*(heroes or (BROM,)))
    await player.play("save_npc", name=HILD, stat_block=block, attitude="friendly")


async def hild(player: Player, spell: str, **rest: Any) -> str:
    return await player.play("cast_or_use", character=HILD, spell=spell, **rest)


async def not_hild(player: Player, **what: Any) -> str:
    return await player.denied("cast_or_use", character=HILD, **what)


async def left(player: Player) -> str:
    """What the stat block's part of the campaign says of the spells."""
    shown = await player.play("get_campaign", npc=HILD)
    return re.findall(r"  Casts: (.*)", shown)[0]


async def test_a_priest_heals_three_times_a_day(player: Player) -> None:
    await with_a_priest(player)
    assert f"spirit-guardians 1/1 until a Long Rest; {ALL} 3/3" in await left(player)
    text = await hild(player, "Healing Word on Brom")
    assert "Mother Hild (NPC) casts Healing Word: one use spent, 2 of 3 left" in text
    assert "call change_hp for that, healing 2d4+3." in text
    assert "for Bless, Dispel Magic, Healing Word and Lesser Restoration together" in text
    await hild(player, "lesser restoration")
    await hild(player, "bless")
    refused = await not_hild(player, spell="healing word")
    assert "no use of Healing Word left" in refused
    assert "take_rest" in refused
    assert f"{ALL} 0/3" in await left(player)
    # Its own use, and one without any.
    assert "0 of 1 left until a Long Rest" in await hild(player, "spirit guardians")
    for _ in range(4):
        assert "casts Light: at will." in await hild(player, "light")


async def test_a_long_rest_brings_the_uses_back(player: Player) -> None:
    await with_a_priest(player)
    await hild(player, "bless")
    assert "Not rested" not in await player.play("take_rest", kind="short")
    text = await player.play("take_rest", kind="long")
    assert f"Not rested: {HILD}. If they rested too, call take_rest again" in text
    assert "2/3" in await left(player)
    text = await player.play("take_rest", kind="long", characters=[HILD])
    assert "all HP and uses for each day back" in text
    assert f"{ALL} 3/3" in await left(player)


@pytest.mark.parametrize("before", [0, 1, 3])
async def test_a_fight_and_the_time_around_it_share_the_uses(
    player: Player, dice: Dice, before: int
) -> None:
    await with_a_priest(player)
    for _ in range(before):
        await hild(player, "healing word")
    await player.play("change_hp", character="Brom", kind="damage", amount="43")
    dice(16)
    fight = {"monsters": ["ogre"], "allies": [HILD], "map": "open-field", "distance_ft": 5}
    text = await player.play("start_fight", **fight)
    for _ in range(4):
        if "Mother Hild's turn begins" in text:
            break
        text = await player.play("fight_action", action="end_turn")
    assert "Brom falls unconscious" in text
    healed = text.count("Mother Hild casts Healing Word")
    assert healed == (before < 3)
    assert f"{ALL} {3 - before - healed}/3" in await left(player)
    if "The fight is over" not in text:
        await player.play("end_fight")
    assert f"{ALL} {3 - before - healed}/3" in await left(player)


async def test_the_level_and_the_modifier_are_the_stat_blocks(player: Player) -> None:
    """Guardian Naga: Cure Wounds (level 6 version), once a day, Wisdom 19."""
    await with_a_priest(player, "guardian naga")
    text = await hild(player, "cure wounds")
    assert "healing 12d8+4." in text
    assert "0 of 1 left until a Long Rest" in text


async def test_what_lasts_goes_on_the_sheet_from_an_npc_too(player: Player) -> None:
    await with_a_priest(player, "druid")
    assert "Longstrider on Brom (Speed 40 ft)" in await hild(player, "Longstrider on Brom")
    assert "Longstrider on Brom: cast by Mother Hild;" in await player.play("get_campaign")
    assert await hild(player, "end longstrider") == "Ended: Longstrider on Brom."


async def test_refusals_say_what_to_do_instead(player: Player) -> None:
    await with_a_priest(player)
    refused = await not_hild(player, spell="fireball")
    assert "doesn't have Fireball. They cast: light and thaumaturgy at will" in refused
    assert "Leave slot_level out" in await not_hild(player, spell="bless", slot_level=2)
    refused = await not_hild(player, item="potion of healing")
    assert "change_inventory and `lose`" in refused
    assert "change_hp" in refused
    assert f"{ALL} 3/3" in await left(player)
    await player.play("save_npc", name=HILD, stat_block="guard")
    assert "They cast no spells." in await not_hild(player, spell="bless")
    await player.play("change_hp", character=HILD, kind="damage", amount="99")
    assert "Mother Hild is dead" in await not_hild(player, spell="bless")


async def test_another_stat_block_has_uses_of_its_own(player: Player) -> None:
    await with_a_priest(player)
    await hild(player, "bless")
    await player.play("save_npc", name=HILD, stat_block="priest acolyte")
    assert "bless, healing-word and sanctuary 1/1" in await left(player)


async def test_another_form_leaves_the_uses_alone(player: Player, dice: Dice) -> None:
    await with_a_priest(player, "priest", caster("polymorph", class_levels={"wizard": 9}))
    await hild(player, "bless")
    dice(4)
    fight = {"monsters": ["ogre"], "allies": [HILD], "map": "open-field", "distance_ft": 60}
    await player.play("start_fight", **fight)
    await turn_of(player, "Mira")
    await cast(player, "polymorph", HILD, form="wolf")
    assert "2/3" in await left(player)
    await player.play("end_fight")
    assert "2/3" in await left(player)


async def test_what_an_older_server_cannot_read_stands_beside_the_foes(
    player: Player, database: Path
) -> None:
    await with_a_priest(player)
    await hild(player, "bless")
    fight = {"monsters": ["ogre"], "allies": [HILD], "map": "open-field", "distance_ft": 60}
    await player.play("start_fight", **fight)
    with sqlite3.connect(database) as saved:
        [(state,)] = saved.execute("SELECT state FROM campaigns").fetchall()
    kept = json.loads(state)["fight"]
    assert kept["used"] == {"npc:mother-hild": {"divine-aid": 1}}
    assert all("uses_spent" not in foe for foe in kept["foes"])
