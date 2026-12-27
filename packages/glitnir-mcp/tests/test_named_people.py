"""People of the story in a fight: nobody the campaign keeps dies by accident."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BROM, Player
from tests.test_items import EMBERFANG
from tests.test_rules_in_fights import PALADIN
from tests.test_told_in_a_fight import turn_of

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
        assert len(state["fight"].pop("spared")) == 2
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


async def test_lay_on_hands_draws_points_between_fights(player: Player) -> None:
    await player.begin(PALADIN)
    use = {"character": "Ana", "item": "Lay on Hands"}
    refusal = await player.denied("cast_or_use", **use)
    assert "Ana has 25 Hit Points left in the pool" in refusal and "'Lay on Hands 5'" in refusal
    text = await player.play("cast_or_use", **use | {"item": "Lay On Hands (20 points)"})
    assert "20 drawn from the pool, 5 left." in text and "healing 20." in text
    refusal = await player.denied("cast_or_use", **use | {"item": "6 HP of lay-on-hands"})
    assert "Ana has 5 Hit Points left" in refusal and "nothing was spent" in refusal
    assert "lay-on-hands 5/25" in await player.play("get_campaign")
    # A fight draws on the same pool.
    await player.play("start_fight", monsters=["shrieker fungus"], map="open-field")
    await turn_of(player, "Ana")
    touch = {"action": "use_feature", "feature": "lay on hands", "option": "Lay on Hands"}
    text = await player.denied("fight_action", **touch, targets=["Ana"], amount=6)
    assert "nothing was spent" in text
    await player.play("fight_action", **touch, targets=["Ana"], amount=5)
    await player.play("end_fight")
    await player.play("take_rest", kind="long")
    assert "lay-on-hands 25/25" in await player.play("get_campaign")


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


def _change(database: Path, change: Callable[[dict[str, Any]], object]) -> None:
    """Edit the one saved campaign, as another version of the server would."""
    with closing(sqlite3.connect(database)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaigns").fetchone()[0])
        change(state)
        db.execute("UPDATE campaigns SET state = ?", (json.dumps(state),))


async def test_a_server_from_before_this_rule_can_read_the_foes(
    player: Player, dice: Callable[[int], None], database: Path
) -> None:
    """It refuses a foe with a field it doesn't know, and with it the whole campaign."""
    dice(2)
    await _guard_against_bandit(player)
    saved: list[dict[str, Any]] = []
    _change(database, lambda state: saved.extend(state["fight"]["foes"]))
    assert len(saved) == 2
    assert all("like_a_character" not in foe for foe in saved)


async def test_an_update_leaves_a_dying_ally_down_and_not_bloodied(
    player: Player, dice: Callable[[int], None], database: Path
) -> None:
    dice(1)
    await _guard_against_bandit(player)
    await _dodge_until(player, "Dabb Stone falls unconscious.")
    _change(database, lambda state: state["fight"].update(rules="another"))
    assert f"- Dabb Stone (NPC): {_FALLEN}" in await player.play("end_fight")


async def test_the_list_of_npcs_says_who_lies_dying(
    player: Player, dice: Callable[[int], None]
) -> None:
    dice(1)
    await _guard_against_bandit(player)
    await _dodge_until(player, "Dabb Stone falls unconscious.")
    assert "- Dabb Stone: indifferent, down at 0 HP." in await player.play("get_campaign")
    alone = await player.play("get_campaign", npc="Dabb Stone")
    assert "indifferent, down at 0 HP." in alone and "0/11 HP" in alone
    await player.play("end_fight")
    assert "- Dabb Stone: indifferent, Bloodied." in await player.play("get_campaign")


async def test_a_heros_death_save_after_the_last_blow_is_told(
    player: Player, dice: Callable[[int], None]
) -> None:
    """The ally's blow ends the fight and the round. Brom, first in the order, then rolls.
    The ally is a Beast: a Humanoid would give first aid instead."""
    await player.begin(BROM)
    left = await player.hp("Brom")
    await player.play("change_hp", character="Brom", kind="damage", amount=str(left - 1))
    await player.play("save_npc", name="Old Grey", stat_block="brown bear")
    dice(23)
    await player.play(
        "start_fight",
        monsters=["bandit"],
        allies=["Old Grey"],
        distance_ft=5,
        map="open-field",
    )
    text = await player.play(
        "make_ruling",
        target="Brom",
        kind="damage",
        reason="A beam falls on him.",
        dice="1d4",
        damage_type="bludgeoning",
    )
    story, _, closed = text.partition("The fight is over")
    assert "Bandit 1 dies.\n-- Round 2 --\nBrom's turn begins." in story
    assert "Brom rolls a death save: 5 (failure; 0 successes, 1 failure)." in story
    assert "It took 2 rounds." in closed
    assert "dying with 0 of 3 death saves made and 1 of 3 failed" in closed


async def test_who_lies_at_no_hit_points_cannot_be_knocked_out(
    player: Player, dice: Callable[[int], None]
) -> None:
    """The blow would kill, and the player asked to spare them."""
    await player.begin(BROM)
    await player.play("save_npc", name="Pell", stat_block="commoner")
    dice(3)
    await player.play("start_fight", monsters=["Pell", "ogre"], distance_ft=5, map="open-field")
    ruled = {"kind": "damage", "dice": "4d4", "damage_type": "bludgeoning"}
    await player.play("make_ruling", target="Pell", reason="A beam falls on them.", **ruled)
    refusal = await player.denied(
        "fight_action", action="attack", weapon="longsword", targets=["Pell"], knock_out=True
    )
    assert "Pell lies at 0 HP already." in refusal and "Nothing was spent." in refusal
    assert "Pell" not in (await player.play("get_campaign")).partition("Dead NPCs")[2]
    text = await player.play("fight_action", action="attack", weapon="longsword", targets=["Pell"])
    assert "Pell dies." in text


async def test_undead_fortitude_does_not_raise_who_lies_at_no_hit_points(
    player: Player, dice: Callable[[int], None]
) -> None:
    """SRD 5.2: "If damage reduces the zombie to 0 Hit Points"."""
    await player.begin(BROM)
    await player.play("save_npc", name="Zed", stat_block="zombie")
    dice(6)
    await player.play("start_fight", monsters=["Zed", "ogre"], distance_ft=20, map="open-field")
    ruled = {"kind": "damage", "dice": "15d4", "damage_type": "bludgeoning"}
    await player.play("make_ruling", target="Zed", reason="A beam falls on it.", **ruled)
    text = await player.play("fight_action", action="attack", weapon="javelin", targets=["Zed"])
    assert "Zed dies." in text and "Undead Fortitude" not in text


async def test_a_wounded_priest_heals_and_fights_on(
    player: Player, dice: Callable[[int], None]
) -> None:
    """Itself first, then the hero who is worst off. It used to run with its healing unspent."""
    dice(6)
    await player.begin(BROM)
    await player.play("change_hp", character="Brom", kind="damage", amount="38")
    await player.play("save_npc", name="Tomas", stat_block="priest")
    await player.play("change_hp", character="Tomas", kind="damage", amount="35")
    post = {"name": "Post", "description": "It stands.", "hit_points": 300}
    await player.play("create_monster", based_on="shrieker fungus", **post)
    text = await player.play(
        "start_fight",
        monsters=["Post"],
        allies=["Tomas"],
        distance_ft=30,
        map="open-field",
    )
    while "-- Round 3 --" not in text:
        text += await player.play("fight_action", action="end_turn")
    healed = re.findall(r"(Tomas|Brom) heals \d+ HP", text)
    assert healed == ["Tomas", "Brom"], text
    assert "fleeing" not in text
