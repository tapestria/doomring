"""Every way to use every item of the SRD, through the server's tools: it does something, or
the reply says what is left to tell, or it is refused in plain words with nothing spent."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from glitnir_mcp import srd, using
from tests.conftest import Player

# Somebody who can attune to nearly everything and wear any armor.
OLA: dict[str, Any] = {
    "name": "Ola",
    "species": "dwarf",
    "class_levels": {"paladin": 5, "wizard": 5, "druid": 3, "cleric": 3},
    "background": "sage",
    "score_method": "point buy",
    "ability_scores": {"str": 13, "dex": 8, "con": 14, "int": 13, "wis": 13, "cha": 13},
    "equipment": ["club"],
}
PARTS = 8
ITEMS = sorted(srd.library().list_slugs("items"))
# A refusal with the engine's reason and no word of what to do about it.
BARE = re.compile(r"\([a-z ]+\)\.\s*It is still")


async def _use(player: Player, arguments: dict[str, Any]) -> tuple[bool, str]:
    """Whether it was accepted, and the reply; aimed when the server asks for that."""
    for more in ({}, {"targets": ["wolf"]}, {"cell": "7,5"}):
        said = await player.client.call_tool(
            "fight_action", {"campaign": player.code, **arguments, **more}
        )
        text = said.content[0].text
        assert "crashed" not in text and "Something went wrong" not in text, text
        if "`damage_type`" in text and said.is_error:
            arguments["damage_type"] = "fire"
            return await _use(player, arguments)
        if not said.is_error or not re.search(r"`(targets|cell)`", text):
            break
    return not said.is_error, text


def _tells_something(reply: str) -> bool:
    """Whether the reply has more of the use than that it happened: something under its first
    line before the turn goes on, or what the rules engine leaves to the table."""
    _, _, rest = reply.partition("\n")
    left = ("The rules engine doesn't", "It was used, and healed nothing.", "The fight is over")
    return not rest.startswith(("Round ", "-- Round")) or any(words in reply for words in left)


async def _ready(player: Player, slug: str) -> None:
    """Ola carries the item, wears it if it is armor, and is attuned to it."""
    entry = srd.lookup("items", slug)
    worn = {"wear": [slug]} if entry.item_kind == "armor" else {}
    await player.play("change_inventory", character="Ola", gain={slug: 1}, **worn)
    if entry.requires_attunement:
        await player.play("change_inventory", character="Ola", attuned_items=[slug])


async def _lay_down(player: Player, slug: str) -> None:
    """Ola has the item no more, whether the use took it or not."""
    lose = {"campaign": player.code, "character": "Ola", "lose": {slug: 1}}
    await player.client.call_tool("change_inventory", lose)


@pytest.mark.parametrize("part", range(PARTS))
async def test_every_way_to_use_every_item(
    player: Player, dice: Callable[[int], None], part: int
) -> None:
    dice(3)
    await player.begin(OLA)
    used = 0
    for slug in ITEMS[part::PARTS]:
        entry = srd.lookup("items", slug)
        if entry.item_kind == "armor" and srd.without_a_base(slug):
            continue  # Nobody can wear it before it is made with a base.
        named = [way.name for way in using.ways(entry)]
        await _ready(player, slug)
        for option in named or [None]:
            await player.play(
                "start_fight",
                monsters=["wolf"],
                surprised="foes",
                distance_ft=10,
                map="open-field",
            )
            before = await player.play("get_campaign")
            which = {"option": option} if len(named) > 1 else {}
            done, reply = await _use(player, {"action": "use_item", "item": slug, **which})
            if done:
                used += 1
                assert _tells_something(reply), (slug, option, reply)
            else:
                assert "othing was spent" in reply, (slug, option, reply)
                assert not BARE.search(reply), (slug, option, reply)
                assert await player.play("get_campaign") == before, (slug, option)
            if "The fight is over" not in reply:
                await player.play("end_fight")
            if "Ola dies" in reply:  # A staff that blows up in her hands.
                await player.begin(OLA)
                await _ready(player, slug)
                continue
            await player.play("change_hp", character="Ola", kind="healing", amount="200")
            if done:
                await player.play("take_rest", kind="long")
                await _lay_down(player, slug)
                await _ready(player, slug)
        await _lay_down(player, slug)
    assert used > 10
