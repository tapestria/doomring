"""Rulings: allowed where the rules engine can't decide, and always in sight."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import cli
from tests.conftest import BROM, MIRA, Player, hp_in

Dice = Callable[[int], None]
BEAM = {
    "target": "Ogre 1",
    "kind": "damage",
    "dice": "2d6",
    "damage_type": "bludgeoning",
    "reason": "Brom cuts the rope and the chandelier falls on the ogre.",
}


async def fight(player: Player, dice: Dice, *monsters: str) -> str:
    dice(1)
    await player.begin(BROM)
    return await player.play(
        "start_fight", monsters=list(monsters or ["ogre"]), surprised="foes", map="open-field"
    )


async def test_a_ruling_is_shown_replayed_and_kept(player: Player, dice: Dice) -> None:
    await fight(player, dice)
    text = await player.play("make_ruling", **BEAM)
    assert "RULING on Ogre 1, not from the rules engine: Brom cuts the rope" in text
    assert "(rolled " in text
    assert "Ogre 1 takes" in text
    assert "Brom's turn: has action" in text
    assert "your ruling" in text
    sheet = await player.play("get_campaign")
    assert "Rulings, not from the rules engine:\n- Ogre 1, damage 2d6: Brom cuts" in sheet
    assert "Ogre 1: hurt" in sheet
    ending = await player.play("end_fight")
    assert "Rulings in this fight, not from the rules engine:\n- Brom cuts the rope" in ending


async def test_a_ruling_can_end_the_fight(player: Player, dice: Dice) -> None:
    await fight(player, dice, "commoner")
    text = await player.play("make_ruling", **BEAM | {"target": "commoner", "dice": "10d12"})
    assert "every foe is down" in text
    assert "Rulings in this fight" in text


async def test_a_fight_takes_five_and_a_condition_can_always_end(
    player: Player, dice: Dice
) -> None:
    await fight(player, dice)
    poison = {"target": "Brom", "condition": "poisoned", "reason": "The ogre's breath is foul."}
    text = await player.play("make_ruling", kind="condition", **poison)
    assert "poisoned" in text
    for _ in range(4):
        await player.play("make_ruling", **BEAM | {"dice": "1d4"})
    assert "has had its 5 rulings" in await player.denied("make_ruling", **BEAM)
    await player.play("make_ruling", kind="end_condition", **poison)


async def test_the_text_of_a_creature_in_the_fight_is_not_one_of_the_five(
    player: Player, dice: Dice
) -> None:
    """The server itself asks for a ruling on every web of an Ettercap."""
    await fight(player, dice, "ettercap")
    web = BEAM | {"target": "Ettercap 1", "dice": "1d4", "damage_type": "cold"}
    for _ in range(6):
        await player.play("make_ruling", rule="ettercap", **web)
    for _ in range(5):
        await player.play("make_ruling", rule="fireball", **web)
    refused = await player.denied("make_ruling", rule="fireball", **web)
    assert "has had its 5 rulings" in refused and "name that as `rule`" in refused
    await player.play("make_ruling", rule="ettercap", **web)
    assert "Ettercap 1" in await player.play("get_campaign")


async def test_a_plain_number_needs_the_rule_that_gives_it(player: Player, dice: Dice) -> None:
    await fight(player, dice)
    seven = BEAM | {"dice": "7", "damage_type": "force"}
    refused = await player.denied("make_ruling", **seven)
    assert "needs the `rule` that gives it" in refused
    text = await player.play("make_ruling", rule="uncanny dodge", **seven)
    assert "Ogre 1 takes 7 force damage" in text and "(rolled" not in text


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"dice": "50"}, "Give dice for the server to roll"),
        ({"dice": "40d6"}, "at most 20 dice"),
        ({"dice": None}, "Give dice for the server to roll"),
        ({"damage_type": None}, "Name the damage_type"),
        ({"reason": "because"}, "the players read it"),
        ({"target": "the troll"}, "Nobody here is called"),
        ({"rule": "power word win"}, "No SRD entry"),
        ({"kind": "condition"}, "Name the condition"),
        ({"kind": "end_condition", "condition": "prone"}, "is not prone"),
        ({"kind": "revive", "target": "Brom"}, "once it is over"),
    ],
)
async def test_a_ruling_that_does_not_hold_is_refused(
    player: Player, dice: Dice, change: dict[str, Any], why: str
) -> None:
    await fight(player, dice)
    assert why in await player.denied("make_ruling", **BEAM | change)
    assert "Rulings" not in await player.play("get_campaign")


async def test_the_dead_come_back_with_one_hit_point(player: Player) -> None:
    await player.begin(MIRA)
    assert "No fight is running" in await player.denied("make_ruling", **BEAM)
    back = {"target": "Mira", "kind": "revive", "reason": "The priest casts Revivify on Mira."}
    assert "isn't dead" in await player.denied("make_ruling", **back)
    await player.play("change_hp", character="Mira", kind="damage", amount="500")
    refusal = await player.denied("change_hp", character="Mira", kind="healing", amount="5")
    assert "make_ruling" in refusal
    text = await player.play("make_ruling", rule="revivify", **back)
    assert "alive again with 1 HP" in text
    sheet = await player.play("get_campaign")
    assert hp_in(sheet, "Mira") == 1
    assert "[not applied by the server: spells/revivify]" in sheet


async def test_whoever_runs_the_server_can_list_the_rulings(
    player: Player,
    dice: Dice,
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await fight(player, dice)
    await player.play("make_ruling", rule="ogre", **BEAM)
    monkeypatch.setattr(
        sys, "argv", ["glitnir-mcp", "--data-dir", str(database.parent), "--rulings"]
    )
    cli.main()
    listed = capsys.readouterr().out
    assert listed.startswith("monsters/ogre\tOgre 1, damage 2d6: Brom cuts the rope")
    assert player.code not in listed


async def test_an_evokers_missed_cantrip_still_hurts(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(MIRA | {"class_levels": {"wizard": 5}})
    await player.play(
        "start_fight", monsters=["animated armor"], surprised="foes", map="open-field"
    )
    for _ in range(12):
        text = await player.play(
            "fight_action", action="cast_spell", spell="fire bolt", targets=["Animated Armor 1"]
        )
        story = text.split("Animated Armor 1's turn begins")[0]
        if "misses" in story:
            assert "Animated Armor 1 takes" in story
            return
    raise AssertionError("never missed")
