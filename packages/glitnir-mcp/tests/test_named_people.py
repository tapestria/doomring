"""People of the story in a fight: nobody the campaign keeps dies by accident."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from tests.conftest import BROM, Player
from tests.test_items import EMBERFANG

_FALLEN = "down and Unconscious, not dead, and kept with 1 HP."


async def _guard_against_bandit(player: Player) -> str:
    """Corvin Reed, a bandit, and Dabb Stone, a guard, whom the server plays beside Brom."""
    await player.begin(BROM)
    await player.play("save_npc", name="Corvin Reed", stat_block="bandit")
    await player.play("save_npc", name="Dabb Stone", stat_block="guard")
    return await player.play(
        "start_fight",
        monsters=["Corvin Reed"],
        allies=["Dabb Stone"],
        distance_ft=5,
        map="open-field",
    )


async def _dodge_until(player: Player, words: str) -> list[str]:
    """Brom keeps out of it. The replies up to the one with ``words``."""
    texts: list[str] = []
    for _ in range(20):
        texts.append(await player.play("fight_action", action="dodge"))
        if words in texts[-1]:
            return texts
        assert "The fight is over" not in texts[-1], texts[-1]
    raise AssertionError(texts[-1])


async def test_an_ally_knocks_a_named_foe_out(player: Player, dice: Callable[[int], None]) -> None:
    dice(2)
    await _guard_against_bandit(player)
    texts = await _dodge_until(player, "The fight is over")
    assert "Dabb Stone knocks Corvin Reed out." in texts[-1]
    assert "- Corvin Reed (NPC): knocked out, with 1 HP." in texts[-1]
    assert "dies" not in "".join(texts)
    assert "Dead NPCs" not in await player.play("get_campaign")


async def test_a_heros_opportunity_attack_spares_a_named_foe(
    player: Player, dice: Callable[[int], None]
) -> None:
    """Nobody was asked about that blow."""
    dice(22)
    await _guard_against_bandit(player)
    text = (await _dodge_until(player, "The fight is over"))[-1]
    assert "Brom's Opportunity Attack on Corvin Reed" in text
    assert "Brom knocks Corvin Reed out." in text


async def test_a_blow_that_bloodies_says_so_where_it_lands(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(2)
    await _guard_against_bandit(player)
    texts = await _dodge_until(player, "The fight is over")
    story = "".join(texts)
    assert story.count("(now Bloodied)") == 1
    assert "Corvin Reed takes 6 piercing damage (now Bloodied)." in story


async def test_an_ally_of_the_story_falls_and_lives(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)
    await _guard_against_bandit(player)
    fell = (await _dodge_until(player, "Dabb Stone falls unconscious."))[-1]
    assert "- Dabb Stone: 0/11 HP, dying with 0 of 3 death saves made and 0 of 3 failed" in fell
    assert "Dead:" not in fell
    await _dodge_until(player, "Dabb Stone is stable.")
    closed = await player.play("end_fight")
    assert f"- Dabb Stone (NPC): {_FALLEN}" in closed
    kept = await player.play("get_campaign", npc="Dabb Stone")
    assert "1/11 HP" in kept
    # The game master's own word still ends them.
    await player.play("change_hp", character="Dabb Stone", kind="damage", amount="1")
    assert "Dead NPCs: Dabb Stone." in await player.play("get_campaign")


async def test_a_fallen_ally_gets_up_with_a_potion(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)
    await _guard_against_bandit(player)
    await _dodge_until(player, "Dabb Stone falls unconscious.")
    text = await player.play(
        "fight_action", action="use_item", item="potion of healing", targets=["Dabb Stone"]
    )
    assert "Dabb Stone is no longer unconscious." in text
    assert "- Dabb Stone: 0/11" not in text


async def test_the_fallen_are_not_said_to_flee(player: Player, dice: Callable[[int], None]) -> None:
    dice(1)
    await _guard_against_bandit(player)
    fell = (await _dodge_until(player, "Dabb Stone falls unconscious."))[-1]
    placed = next(line for line in fell.splitlines() if line.startswith("- Dabb Stone: "))
    assert "unconscious" in placed and "fleeing" not in placed


async def test_a_heros_killing_blow_stands(player: Player, dice: Callable[[int], None]) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    dice(3)
    await player.play("start_fight", monsters=["Pell"], distance_ft=5, map="open-field")
    text = await player.play("fight_action", action="attack", weapon="longsword", targets=["Pell"])
    assert "Pell dies." in text
    assert "- Pell (NPC): dead." in text


async def test_those_without_a_name_die_at_no_hit_points(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(2)
    await player.begin(BROM)
    text = await player.play(
        "start_fight", monsters=["bandit"], allies=["guard"], distance_ft=5, map="open-field"
    )
    for _ in range(20):
        if "The fight is over" in text or "Dead:" in text:
            break
        text = await player.play("fight_action", action="dodge")
    assert " dies." in text and "knocks" not in text and "falls unconscious" not in text


async def test_a_fight_begun_before_this_rule_plays_on_as_it_was(
    player: Player, dice: Callable[[int], None], database: Path
) -> None:
    dice(2)
    await _guard_against_bandit(player)
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        for member in state["fight"]["foes"]:
            assert member.pop("like_a_character") is True
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))
    texts = await _dodge_until(player, "The fight is over")
    assert "Corvin Reed dies." in texts[-1]
    assert "- Corvin Reed (NPC): dead." in texts[-1]


async def test_the_rounds_are_those_that_were_played(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(4)  # the ally, last in the order, ends it
    await _guard_against_bandit(player)
    texts = await _dodge_until(player, "The fight is over")
    assert "-- Round 5 --" in texts[-2]
    assert "Round 6" not in texts[-1]
    assert "It took 5 rounds." in texts[-1]


async def test_a_dash_says_that_it_goes_nowhere_by_itself(
    player: Player, dice: Callable[[int], None]
) -> None:
    await player.begin(BROM)
    dice(5)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    said = "The Dash only added movement: `move` with the same `targets` goes there."
    assert said in await player.play("fight_action", action="dash", targets=["ogre"])
    text = await player.play("fight_action", action="move", targets=["ogre"])
    assert "Brom moves" in text and said not in text


@pytest.mark.parametrize("throws", [True, False])
async def test_a_thrown_weapon_is_named_as_the_fight_ends(
    player: Player, dice: Callable[[int], None], throws: bool
) -> None:
    await player.begin(BROM)
    dice(5)
    await player.play(
        "start_fight", monsters=["ogre"], distance_ft=30 if throws else 5, map="open-field"
    )
    await player.play("fight_action", action="attack", weapon="javelin", targets=["ogre"])
    await player.play("fight_action", action="end_turn")
    closed = await player.play("end_fight")
    assert ("Thrown, and still on the sheet: javelin." in closed) is throws


async def test_second_wind_is_spent_between_fights(player: Player) -> None:
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="20")
    for left in (2, 1, 0):
        text = await player.play("cast_or_use", character="Brom", item="Second Wind")
        assert f"Brom uses Second Wind: {left} left." in text
        assert "call change_hp for that, healing 1d10+5." in text
    refusal = await player.denied("cast_or_use", character="Brom", item="second-wind")
    assert "no use of Second Wind left" in refusal
    assert "second-wind 0/3" in await player.play("get_campaign")
    await player.play("take_rest", kind="short")
    assert "second-wind 1/3" in await player.play("get_campaign")


async def test_a_feature_no_tool_spends_says_what_to_do(player: Player) -> None:
    await player.begin(BROM)
    refusal = await player.denied("cast_or_use", character="Brom", item="action surge")
    assert "nothing was spent" in refusal and "change_hp" in refusal
    refusal = await player.denied("cast_or_use", character="Brom", item="Lay On Hands")
    assert "Brom doesn't have Lay on Hands." in refusal


async def test_homebrew_named_like_a_feature_is_still_an_item(player: Player) -> None:
    await player.begin(BROM)
    for name in ("Evasion", "Second Wind"):
        await player.play("create_item", **(EMBERFANG | {"name": name}))
        slug = name.lower().replace(" ", "-")
        await player.play("change_inventory", character="Brom", gain={slug: 1})
        used = await player.play("cast_or_use", character="Brom", item=name)
        assert "it isn't used up" in used
