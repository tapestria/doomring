"""A player who wants the Reaction for Deflect Attacks or Shield makes no Opportunity Attacks."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from glitnir_mcp.campaign import Campaign, Fight
from glitnir_mcp.kept import SHELF
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player
from tests.test_replies_of_two_evenings import SU

Dice = Callable[[int], None]


async def _act(player: Player, action: str, **rest: Any) -> str:
    return await player.play("fight_action", action=action, **rest)


async def _until_a_foe_leaves(player: Player, *, hold: bool) -> str:
    """All that a fight with two wolves says while Su punches them and lets nothing through."""
    text = await player.play("start_fight", map="open-field", monsters=["wolf"] * 2, distance_ft=5)
    said = [text]
    if hold and "The fight is over" not in text:
        if "THE FIGHT WAITS" in text:
            text = await _act(player, "no_reaction")
        said.append(await _act(player, "no_reaction", character="Su"))
    for _ in range(8):
        if "THE FIGHT WAITS" in text:
            text = await _act(player, "no_reaction")
        elif "Su's turn: has action" in text and (
            there := re.search(r"- (Wolf \d): (?!down).*, 5 ft away", text)
        ):
            text = await _act(player, "attack", weapon="unarmed-strike", targets=[there[1]])
        elif "Su's turn: has" in text:
            text = await _act(player, "end_turn")
        else:
            break
        said.append(text)
    return "\n".join(said)


async def test_the_start_says_who_can_hold_back(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, MIRA | {"spells": ["shield", "fire bolt"]})
    text = await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=60)
    assert (
        "Mira: Opportunity Attacks are made at once, and each takes the Reaction from Shield. To "
        "hold them back, call fight_action with action no_reaction and character Mira at any time: "
        "it costs nothing, and react allows them again."
    ) in text
    # Brom has nothing else to do with his.
    assert "Brom: Opportunity Attacks" not in text


async def test_a_monk_who_holds_back_is_asked_to_deflect(player: Player, dice: Dice) -> None:
    """The same fights with and without: only who holds back never strikes at one who leaves."""
    struck = {True: 0, False: 0}
    for seed in range(1, 13):
        for hold in (True, False):
            dice(seed)
            SHELF.clear()
            await player.begin(SU)
            text = await _until_a_foe_leaves(player, hold=hold)
            struck[hold] += "Su's Opportunity Attack on" in text
            if hold and "makes no Opportunity Attacks from now on" in text:
                assert (
                    "Su makes no Opportunity Attacks from now on and keeps the Reaction for "
                    "Deflect Attacks. It costs nothing, and react with character Su allows them again."
                ) in text
    assert struck[True] == 0 < struck[False]


async def test_it_shows_and_ends_at_the_players_word(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, MIRA)
    text = await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=60)
    assert "no Opportunity Attacks" not in text
    turn = re.findall(r"Round 1, .*", text)
    # Somebody else than the one whose turn it is, and the turn stays as it was.
    who = "Brom" if "Mira's turn" in turn[0] else "Mira"
    text = await _act(player, "no_reaction", character=who)
    assert re.findall(r"Round 1, .*", text) == turn
    assert re.search(rf"- {who}: \d+/\d+ HP.*no Opportunity Attacks", text), text
    SHELF.clear()
    assert re.search(
        rf"- {who}: \d+/\d+ HP.*no Opportunity Attacks", await player.play("get_campaign")
    )
    text = await _act(player, "react", character=who)
    assert f"{who} makes Opportunity Attacks again." in text
    assert re.findall(r"Round 1, .*", text) == turn
    assert "no Opportunity Attacks" not in text
    said = await player.denied("fight_action", action="react", character=who)
    assert "No Reaction is being asked about." in said


async def test_without_a_name_it_is_the_one_whose_turn_it_is(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    text = await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=60)
    while "Brom's turn: has" not in text:
        text = await _act(player, "end_turn")
    assert "Brom makes no Opportunity Attacks from now on. It costs" in await _act(
        player, "no_reaction"
    )
    said = await player.denied("fight_action", action="no_reaction", character="Ogre")
    assert "isn't a player's character" in said


async def test_a_server_that_does_not_know_it_reads_the_campaign(
    player: Player, database: Path, dice: Dice
) -> None:
    """The version before has no field for it and leaves it out."""
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", map="open-field", monsters=["ogre"], distance_ft=60)
    await _act(player, "no_reaction", character="Brom")
    saved = Store(database).load(player.code).campaign.model_dump(mode="json")
    held = saved["fight"].pop("holding")
    assert list(held.values()) == [[saved["characters"][0]["id"]]]
    assert Campaign.model_validate(saved).fight is not None

    # An older server ignores what it doesn't know in a fight.
    assert Fight.model_validate(saved["fight"] | {"of a later version": 1}).holding == {}


async def test_it_counts_from_where_it_was_said(player: Player, dice: Dice) -> None:
    """Played again from the start, what came before stays as it was."""
    told: dict[bool, list[str]] = {}
    for forgets in (False, True):
        dice(7)
        await player.begin(SU)
        text = await player.play(
            "start_fight", map="open-field", monsters=["wolf"] * 3, distance_ft=5
        )
        said = told.setdefault(forgets, [])
        said_no = said_yes = False
        for step in range(14):
            if forgets:
                SHELF.clear()
            if "The fight is over" in text:
                break
            if "THE FIGHT WAITS" in text:
                text = await _act(player, "no_reaction")
            elif step >= (6 if said_no else 2) and not said_yes:
                said_yes = said_no
                text = await _act(player, "react" if said_no else "no_reaction", character="Su")
                said_no = True
            else:
                text = await _act(player, "end_turn")
            said.append(text)
    assert told[False] == told[True]
    assert any("from now on" in text for text in told[True])
    assert any("Su makes Opportunity Attacks again." in text for text in told[True])
