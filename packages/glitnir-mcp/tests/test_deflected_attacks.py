"""Deflect Attacks and Stone's Endurance, asked and answered through the server."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from glitnir_mcp.kept import SHELF
from tests.conftest import Player
from tests.test_told_to_a_table import WREN

Dice = Callable[[int], None]
DEFLECTS = "can take a Reaction, Deflect Attacks"
THROWS = "can throw it back for a Focus Point"
ENDURES = "Endurance (1d12"
MONK = {k: v for k, v in WREN.items() if k != "species"} | {"species": "human"}
GOLIATH = WREN | {
    "class_levels": {"fighter": 5},
    "subclass": "champion",
    "choices": ["stones-endurance"],
}


async def _act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def _until(
    player: Player,
    dice: Dice,
    asked: str,
    hero: dict[str, Any],
    foes: tuple[str, ...] = ("wolf",),
) -> str:
    """A fight up to the question ``asked``, with yes to every one before it."""
    for seed in range(1, 40):
        dice(seed)
        await player.begin(hero)
        text = await player.play(
            "start_fight", monsters=list(foes), distance_ft=5, map="open-field"
        )
        for _ in range(8):
            if asked in text:
                return text
            if "THE FIGHT WAITS" in text:
                text = await _act(player, "react")
            elif "turn: has" in text:
                text = await _act(player, "end_turn")
            else:
                break
    raise AssertionError(f"never asked: {asked}")


async def test_a_hit_asks_and_yes_takes_the_damage_off(player: Player, dice: Dice) -> None:
    text = await _until(player, dice, DEFLECTS, MONK)
    dealt = re.search(r"Wolf 1 is about to deal Wren (\d+) piercing damage", text)
    assert dealt, text
    # Dexterity 15 and five levels of Monk.
    assert "(1d10 +7 less damage)" in text
    text = await _act(player, "react", character="Wren")
    assert "Wren reacts: Deflect Attacks." in text
    off = re.search(r"Wren takes (\d+) off the (\d+) damage: (none|\d+) (?:is|are) left", text)
    assert off, text
    left = max(0, int(dealt[1]) - int(off[1]))
    assert off[2] == dealt[1] and off[3] == (str(left) if left else "none")
    assert f"Wren takes {left} piercing damage" in text
    assert await player.hp("Wren") == 33 - left


async def test_no_takes_the_damage(player: Player, dice: Dice) -> None:
    text = await _until(player, dice, DEFLECTS, MONK)
    dealt = int(re.findall(r"to deal Wren (\d+) piercing damage", text)[0])
    text = await _act(player, "no_reaction")
    assert f"Wren takes {dealt} piercing damage" in text
    assert "reacts" not in text


async def test_a_deflected_attack_is_thrown_at_whom_the_player_names(
    player: Player, dice: Dice
) -> None:
    text = await _until(player, dice, THROWS, MONK, ("wolf", "wolf"))
    first, other = re.findall(r"throw it at (Wolf \d), or in `targets` .*: (Wolf \d)", text)[0]
    assert "(5 left)" in text
    refused = await player.denied("fight_action", action="react", targets=["Wren"])
    assert f"one of these: {first}, {other}" in refused
    assert "within 5 ft" in refused and "the question is still open" in refused
    # The question is still open, whoever reads the fight from the start.
    SHELF.clear()
    assert THROWS in await player.play("get_campaign")
    text = await _act(player, "react", targets=[other])
    assert re.search(rf"{other} rolls a dex save: \d+ vs DC 13 \(Deflect Attacks\)", text), text
    assert f"{first} rolls a dex save" not in text
    assert "4 Focus Points left." in text
    # It is thrown the same way when the fight is played again.
    SHELF.clear()
    await _act(player, "end_turn")
    assert "monks-focus 4/5" in await player.play("get_campaign")


async def test_a_plain_yes_throws_it_at_the_attacker_and_no_keeps_the_point(
    player: Player, dice: Dice
) -> None:
    await _until(player, dice, THROWS, MONK)
    assert "Wolf 1 rolls a dex save" in await _act(player, "react")
    await _until(player, dice, THROWS, MONK)
    assert "rolls a dex save" not in await _act(player, "no_reaction")
    assert "monks-focus 5/5" in await player.play("get_campaign")


async def test_stones_endurance_asks_and_is_counted(player: Player, dice: Dice) -> None:
    text = await _until(player, dice, ENDURES, GOLIATH)
    assert "Stone's Endurance (1d12 +1 less damage, 3 uses left)" in text
    text = await _act(player, "react")
    assert "Wren reacts: Stone's Endurance." in text
    assert re.search(r"Wren takes \d+ off the \d+ damage", text)
    sheet = await player.play("get_campaign")
    assert "stones-endurance 2/3" in sheet
    assert "tool spends them: stones-endurance" not in sheet
    # The next two hits ask again, the last time for the last use.
    for left in ("2 uses left", "1 use left"):
        text = await _act(player, "end_turn")
        for _ in range(20):
            if ENDURES in text:
                break
            await player.play(
                "make_ruling",
                target="Wren",
                kind="healing",
                dice="4d6",
                reason="A spring of healing water.",
            )
            text = await _act(player, "end_turn")
        assert left in text
        text = await _act(player, "react")


async def test_nobody_takes_it_as_an_action(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(MONK)
    text = await player.play("start_fight", monsters=["wolf"], distance_ft=60, map="open-field")
    assert "THE FIGHT WAITS" not in text
    text = await player.denied("fight_action", action="use_feature", feature="deflect attacks")
    assert "the fight stops and asks the player" in text


async def test_a_bite_thrown_back_knocks_down_whom_it_hit(player: Player, dice: Dice) -> None:
    """And not the wolf, which fails its save against its own bite."""
    for seed in range(1, 60):
        dice(seed)
        await player.begin(MONK)
        text = await player.play(
            "start_fight", monsters=["dire wolf"], distance_ft=5, map="open-field"
        )
        while (THROWS not in text and "turn: has" in text) or DEFLECTS in text:
            text = await _act(player, "react" if DEFLECTS in text else "end_turn")
        if THROWS in text:
            text = await _act(player, "react")
            if re.search(
                r"Dire Wolf 1 rolls a dex save: \d+ vs DC 13 \(Deflect Attacks\), fails", text
            ):
                assert "Wren is now prone" in text
                assert "Dire Wolf 1 is now prone" not in text
                return
    raise AssertionError("no wolf fails its save")
