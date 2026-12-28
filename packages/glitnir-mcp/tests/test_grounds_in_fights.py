"""Areas that stay on the ground, played through the server: Web, Moonbeam, Spike Growth."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
POST = {"name": "Post", "description": "It stands.", "speeds": {"walk": 0}, "hit_points": 300}


def _caster(spell: str) -> dict[str, Any]:
    return MIRA | {
        "spells": [spell],
        "class_levels": {"wizard": 9},
        "house_rule": "Mira learns spells from every class's list.",
    }


async def _act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def _begin(player: Player, spell: str, *, feet: int, foe: str = "Post") -> str:
    """Mira before one foe on an open field, on her turn."""
    await player.begin(_caster(spell))
    await player.play("create_monster", based_on="shrieker fungus", **POST)
    text = await player.play("start_fight", monsters=[foe], distance_ft=feet, map="open-field")
    while "Mira's turn: has" not in text:
        text = await _act(player, "end_turn")
    return text


async def _cast(player: Player, spell: str, cell: str) -> str:
    return await _act(player, "cast_spell", spell=spell, cell=cell)


async def test_webs_catch_a_foe_as_its_turn_starts(player: Player, dice: Dice) -> None:
    for seed in range(1, 40):
        dice(seed)
        await _begin(player, "web", feet=60, foe="ogre")
        text = await _act(player, "cast_spell", spell="web", targets=["Ogre 1"])
        told, _, turn = text.partition("Ogre 1's turn begins.")
        assert "Ogre 1 rolls a dex save" not in told
        assert turn.lstrip().startswith("Ogre 1 rolls a dex save")
        if "Ogre 1 is now restrained." in turn:
            break
    assert "- Web of Mira: the 20-ft cube from " in turn
    assert "Difficult Terrain, a save for whoever comes in or starts a turn there" in turn
    assert "In it now: Ogre 1." in turn
    # The webs go as one, and with them what they did.
    text = await _act(player, "drop_concentration")
    assert text.count("loses concentration on Web.") == 1
    assert "Ogre 1 is no longer restrained." in text
    assert "Web of Mira: the" not in text


async def test_a_hero_pays_for_the_webs_and_is_caught_walking_in(
    player: Player, dice: Dice
) -> None:
    for seed in range(1, 40):
        dice(seed)
        start = await _begin(player, "web", feet=60)
        here = re.search(r"- Mira: .*?at (\d+),(\d+)", start)
        assert here
        column, row = map(int, here.groups())
        text = await _cast(player, "web", f"{column + 5},{row}")
        # Its left edge is three cells away, and its cells cost 10 ft.
        refused = await player.denied("fight_action", action="move", cell=f"{column + 5},{row}")
        assert "ft" in refused
        text = await _act(player, "move", cell=f"{column + 4},{row}")
        if "Mira is now restrained." in text:
            break
    assert re.search(r"Mira moves \d+ ft", text)
    assert "In it now: Mira." in text
    assert re.search(r"- Mira: .*restrained.*, on rough ground", text), text
    assert "Held by Web: escape_grapple" in text


async def test_whoever_is_stopped_in_the_space_of_a_friend_ends_the_turn_prone(
    player: Player, dice: Dice
) -> None:
    """SRD 5.2: "If you somehow end a turn in a space with another creature, you have the Prone
    condition". Her own webs catch Mira on the cell where Brom stands."""
    for seed in range(1, 40):
        dice(seed)
        await player.begin(_caster("web"), BROM)
        text = await player.play(
            "start_fight", monsters=["shrieker fungus"], distance_ft=60, map="open-field"
        )
        here = re.search(r"- Mira: .*?at (\d+),(\d+)", text)
        assert here
        column, row = map(int, here.groups())
        while "Mira's turn: has" not in text:
            ahead = {"action": "move", "cell": f"{column + 3},{row - 1}"}
            his = "Brom's turn: has" in text and f"Brom: 44/44 HP, at {ahead['cell']}" not in text
            text = await player.play("fight_action", **(ahead if his else {"action": "end_turn"}))
        if f"at {column + 3},{row - 1}" not in text:
            continue
        text = await _cast(player, "web", f"{column + 5},{row}")
        while "Mira's turn: has" not in text:
            text = await _act(player, "end_turn")
        text = await _act(player, "move", cell=f"{column + 4},{row}")
        if (
            "Mira is now restrained." in text
            and f"- Mira: 56/56 HP, at {column + 3},{row - 1}" in text
        ):
            break
    text = await _act(player, "end_turn")
    assert "Mira is now prone, as the turn ended in the space of Brom." in text


async def test_a_beam_burns_who_ends_a_turn_in_it(player: Player, dice: Dice) -> None:
    dice(4)
    start = await _begin(player, "moonbeam", feet=30)
    at = re.search(r"- Post 1: .*?at (\d+,\d+)", start)
    assert at
    text = await _cast(player, "moonbeam", at[1])
    save = r"Post 1 rolls a con save: \d+ vs DC \d+ \(Moonbeam\)"
    # At the cast, and as its own turn ends.
    assert len(re.findall(save, text)) == 2
    assert text.count("radiant damage") == 2
    assert "In it now: Post 1." in text and "Difficult Terrain" not in text
    assert "moving the beam on a later turn (it stays where it is)" in text
    text = await _act(player, "dodge")
    assert len(re.findall(save, text)) == 1
    assert "doesn't work out" not in text


async def test_spikes_hurt_each_step(player: Player, dice: Dice) -> None:
    for seed in range(1, 40):
        dice(seed)
        start = await _begin(player, "spike growth", feet=60)
        here = re.search(r"- Mira: .*?at (\d+),(\d+)", start)
        assert here
        column, row = map(int, here.groups())
        text = await _cast(player, "spike growth", f"{column + 5},{row}")
        assert "damage for every 5 ft gone in it" in text
        text = await _act(player, "move", cell=f"{column + 2},{row}")
        if "loses concentration" not in text:
            break
    assert len(re.findall(r"Mira takes \d piercing damage", text)) == 2
    assert "In it now: Mira." in text


async def test_a_fight_with_webs_goes_on_from_the_store(player: Player, dice: Dice) -> None:
    dice(4)
    await _begin(player, "web", feet=60)
    text = await _act(player, "cast_spell", spell="web", targets=["Post 1"])
    line = next(line for line in text.splitlines() if line.startswith("- Web of Mira"))
    assert line in await player.play("get_campaign")


async def test_poison_drifts_over_the_field(player: Player, dice: Dice) -> None:
    dice(4)
    start = await _begin(player, "cloudkill", feet=60)
    here = re.search(r"- Mira: .*?at (\d+),(\d+)", start)
    assert here
    column, row = map(int, here.groups())
    text = await _cast(player, "cloudkill", f"{column + 6},{row}")
    # It was put 6 cells away and has drifted 2 as Mira's next turn began.
    assert f"- Cloudkill of Mira: the 20-ft sphere from {column + 8},{row}, " in text
    assert "it drifts 10 ft away as each turn of Mira starts" in text


@pytest.mark.parametrize("spell", ["grease", "ice storm", "black tentacles"])
async def test_nothing_is_left_to_the_text_where_all_of_it_is_played(
    player: Player, dice: Dice, spell: str
) -> None:
    dice(4)
    await _begin(player, spell, feet=30)
    text = await _act(player, "cast_spell", spell=spell, targets=["Post 1"])
    assert "doesn't work out" not in text
    assert f"- {spell.title()} of Mira: the " in text


def _box(text: str, spell: str) -> tuple[int, ...]:
    """The columns and rows that a spell covers, as the reply tells them."""
    told = re.search(
        rf"- {spell} of Mira: the .* from [\d,]+, (?:within )?"
        r"columns (\d+) to (\d+), rows (\d+) to (\d+): ",
        text,
    )
    assert told, text
    return tuple(map(int, told.groups()))


async def test_the_reply_says_which_squares_an_area_covers(player: Player, dice: Dice) -> None:
    dice(4)
    start = await _begin(player, "grease", feet=60)
    here = re.search(r"- Mira: .*?at (\d+),(\d+)", start)
    assert here
    column, row = map(int, here.groups())
    text = await _cast(player, "grease", f"{column + 4},{row}")
    left, right, top, bottom = _box(text, "Grease")
    assert (right - left, bottom - top) == (1, 1)
    # Those squares, and none beside them.
    assert "In it now: Mira." in await _act(player, "move", cell=f"{left},{row}")
    assert left > column + 1


async def test_walls_take_squares_out_of_an_area(player: Player, dice: Dice) -> None:
    dice(4)
    await _begin(player, "web", feet=30)
    await player.play("end_fight")
    await player.play("take_rest", kind="long")
    text = await player.play("start_fight", monsters=["Post"], distance_ft=30, map="dungeon-rooms")
    while "Mira's turn: has" not in text:
        text = await _act(player, "end_turn")
    text = await _cast(player, "web", "7,3")
    assert re.search(r"- Web of Mira: the .*, within columns \d+ to \d+, rows \d+ to \d+: ", text)


async def test_a_second_grease_lies_beside_the_first(player: Player, dice: Dice) -> None:
    dice(4)
    start = await _begin(player, "grease", feet=60)
    here = re.search(r"- Mira: .*?at (\d+),(\d+)", start)
    assert here
    column, row = map(int, here.groups())
    text = await _cast(player, "grease", f"{column + 4},{row}")
    while "Mira's turn: has" not in text:
        text = await _act(player, "end_turn")
    await _act(player, "end_turn")
    text = await _cast(player, "grease", f"{column + 8},{row}")
    assert text.count("- Grease of Mira: ") == 2


async def test_a_friend_left_out_of_the_beam_stays_left_out(player: Player, dice: Dice) -> None:
    """Sculpt Spells: they "automatically succeed on their saving throws against the spell"."""
    dice(4)
    await player.begin(_caster("moonbeam"), BROM)
    await player.play("create_monster", based_on="shrieker fungus", **POST)
    text = await player.play("start_fight", monsters=["Post"], distance_ft=60, map="open-field")
    while "Mira's turn: has" not in text:
        text = await _act(player, "end_turn")
    at = re.search(r"- Brom: .*?at (\d+,\d+)", text)
    assert at
    text = await _act(player, "cast_spell", spell="moonbeam", cell=at[1], spare=["Brom"])
    assert "spares Brom" in text
    for _ in range(4):
        text += await _act(player, "end_turn")
    assert re.search(r"In it now: .*Brom", text)
    assert "Brom rolls a con save" not in text
    assert not re.search(r"Brom takes \d+ radiant", text)


async def test_a_giant_spider_walks_through_webs(player: Player, dice: Dice) -> None:
    dice(4)
    await _begin(player, "web", feet=60, foe="giant spider")
    text = await _act(player, "cast_spell", spell="web", targets=["Giant Spider 1"])
    assert "Giant Spider 1 rolls a dex save" not in text
    assert "now restrained" not in text
    assert "Giant Spider 1 moves" in text
