"""Spirit Guardians, played through the server: around its caster for as long as it lasts."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
GUARDED = MIRA | {
    "spells": ["spirit guardians", "bless"],
    "house_rule": "Mira learns spells from every class's list.",
}
SAVE = r"{} rolls a wis save: \d+ vs DC 14 \(Spirit Guardians\)"


async def _act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def _cast(player: Player, **rest: Any) -> str:
    return await _act(player, "cast_spell", spell="spirit guardians", **rest)


def _saves(text: str, who: str) -> int:
    return len(re.findall(SAVE.format(who), text))


async def test_a_cast_before_anyone_is_near_catches_who_comes(player: Player, dice: Dice) -> None:
    dice(5)
    await player.begin(GUARDED)
    await player.play("start_fight", monsters=["wolf"], distance_ft=50, map="open-field")
    text = await _cast(player)
    assert "catches no one" in text
    assert "by hand" not in text and "make_ruling" not in text
    for _ in range(3):
        if "Wolf 1 rolls a wis save" not in text:
            text += await _act(player, "dodge")
    came = re.search(r"Wolf 1 moves \d+ ft", text)
    assert came
    assert came.start() < text.index("Wolf 1 rolls a wis save") < text.index("radiant damage")
    assert (
        "- Spirit Guardians within 15 ft of Mira on every side: it moves along, and halves "
        "Speed there. In it now: Wolf 1." in text
    )
    # The next turn it ends there again.
    assert _saves(await _act(player, "dodge"), "Wolf 1") == 1


async def test_the_caster_brings_it_to_a_foe(player: Player, dice: Dice) -> None:
    dice(2)
    await player.begin(GUARDED)
    await player.play("start_fight", monsters=["shrieker fungus"], distance_ft=30, map="open-field")
    assert _saves(await _cast(player), "Shrieker Fungus 1") == 0
    text = await _act(player, "move", targets=["shrieker"])
    assert _saves(text, "Shrieker Fungus 1") == 1
    assert "In it now: Shrieker Fungus 1." in text


async def test_friends_are_spared_unless_the_caster_says_otherwise(
    player: Player, dice: Dice
) -> None:
    dice(3)
    await player.begin(GUARDED, BROM)
    start = {"monsters": ["shrieker fungus"], "distance_ft": 10, "map": "open-field"}
    for spare, caught in (({}, 0), ({"spare": ["shrieker"]}, 1)):
        text = await player.play("start_fight", **start)
        while "Mira's turn: has" not in text:
            text = await _act(player, "end_turn")
        shown = await _cast(player, preview=True, **spare)
        text = await _cast(player, **spare)
        assert ("spare Brom" in shown) != bool(caught)
        assert _saves(text, "Brom") >= caught
        assert bool(_saves(text, "Brom")) == bool(caught)
        assert (_saves(text, "Shrieker Fungus 1") > 0) != bool(caught)
        await player.play("end_fight")
        await player.play("take_rest", kind="long")


async def test_a_priest_of_the_server_slows_a_hero(player: Player, dice: Dice) -> None:
    """Halved Speed on the way out, and the engine's refusal says why."""
    dice(5)
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["priest"], distance_ft=15, map="open-field")
    text = await _act(player, "end_turn")
    assert "Priest 1 casts Spirit Guardians" in text
    assert "Mira's turn: has action, bonus action, 15 ft of movement" in text
    refused = await player.denied("fight_action", action="move", cell="0,0")
    assert "Speed is halved in the Spirit Guardians of Priest 1" in refused
    # Out in one step, and with the whole Speed less that step from there.
    text = await _act(player, "move", cell="4,7")
    assert "Mira's turn: has action, bonus action, 25 ft of movement" in text


async def test_walking_up_to_a_creature_stops_where_the_halved_speed_ends(
    player: Player, dice: Dice
) -> None:
    dice(5)
    await player.begin(MIRA)
    await player.play("start_fight", monsters=["priest"], distance_ft=15, map="open-field")
    await _act(player, "end_turn")
    await _act(player, "move", cell="2,7")
    text = await _act(player, "move", targets=["priest"])
    assert "- Priest 1: unhurt, at 8,7, 15 ft away" in text
    assert "ft of movement" not in text.partition("Mira's turn")[2].partition("\n")[0]


@pytest.mark.parametrize(("foe", "feet"), [("Ogre", 5), ("Shrieker Fungus", 50)])
async def test_an_item_that_casts_it_keeps_it_up_too(
    player: Player, dice: Dice, foe: str, feet: int
) -> None:
    """Around its user, against the DC of the item, for as long as they concentrate."""
    dice(3)
    await player.begin(BROM)
    wand = {"name": "Wand of Spirits", "kind": "wand", "rarity": "rare", "charges": 3}
    made = await player.play(
        "create_item", **wand, description="It hums.", casts="spirit guardians"
    )
    dc = re.findall(r"save DC (\d+)", made)[0]
    await player.play("change_inventory", character="Brom", gain={"Wand of Spirits": 1})
    text = await player.play("start_fight", monsters=[foe], distance_ft=feet, map="open-field")
    while "Brom's turn: has" not in text:
        text = await _act(player, "end_turn")
    text = await _act(player, "use_item", item="Wand of Spirits")
    assert "Brom concentrates on Spirit Guardians." in text
    assert "doesn't work out" not in text and "make_ruling" not in text
    save = rf"{foe} 1 rolls a wis save: -?\d+ vs DC {dc} \(Spirit Guardians\)"
    if feet == 50:
        assert "In it now: nobody it affects." in text
        assert not re.search(save, text)
        return
    assert "radiant damage" in text and "necrotic" not in text
    assert f"In it now: {foe} 1." in text
    # At the cast, and as the ogre ends its turn there.
    assert len(re.findall(save, text)) == 2
    assert len(re.findall(save, await _act(player, "dodge"))) == 1


async def test_a_push_out_of_it_is_told_as_one(player: Player, dice: Dice) -> None:
    """Thunderwave, on a creature that stands at the edge of the area."""
    post = {"name": "Post", "description": "It stands.", "speeds": {"walk": 0}, "hit_points": 300}
    for seed in range(1, 40):
        dice(seed)
        await player.begin(GUARDED | {"spells": ["spirit guardians", "thunderwave"]})
        await player.play("create_monster", based_on="shrieker fungus", **post)
        text = await player.play("start_fight", monsters=["Post"], distance_ft=15, map="open-field")
        assert "Mira's turn: has" in text
        assert "In it now: Post 1." in await _cast(player)
        text = await _act(player, "cast_spell", spell="thunderwave", targets=["Post 1"])
        if "is pushed" in text:
            assert text.count("is pushed") == 1 and "Post 1 is pushed 10 ft" in text
            assert "In it now: nobody it affects." in text
            return
    raise AssertionError("it never fails its save")
