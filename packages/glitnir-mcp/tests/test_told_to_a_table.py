"""What two tables stumbled over: a reply that kept quiet, or said the wrong thing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player

Dice = Callable[[int], None]
WREN: dict[str, Any] = {
    "name": "Wren",
    "species": "goliath",
    "class_levels": {"monk": 5},
    "subclass": "warrior-of-the-open-hand",
    "background": "soldier",
    "score_method": "standard array",
    "ability_scores": {"str": 10, "dex": 15, "con": 13, "int": 8, "wis": 14, "cha": 12},
    "equipment": ["spear"],
}
HALLA: dict[str, Any] = {
    "name": "Halla",
    "species": "human",
    "class_levels": {"barbarian": 5},
    "subclass": "path-of-the-berserker",
    "background": "soldier",
    "score_method": "standard array",
    "ability_scores": {"str": 15, "dex": 13, "con": 14, "int": 8, "wis": 12, "cha": 10},
    "equipment": ["greataxe"],
}
ROOK: dict[str, Any] = WREN | {
    "name": "Rook",
    "species": "human",
    "class_levels": {"rogue": 5},
    "subclass": "thief",
    "equipment": ["dagger"],
}
CLERIC = MIRA | {
    "class_levels": {"cleric": 5},
    "subclass": "life",
    "spells": ["bless", "spirit guardians"],
}
AXE = {"action": "attack", "weapon": "greataxe", "targets": ["shrieker"]}


async def _begin(player: Player, *heroes: dict[str, Any], feet: int = 5) -> str:
    await player.begin(*heroes)
    return await player.play(
        "start_fight", monsters=["shrieker fungus"], distance_ft=feet, map="open-field"
    )


# ── a story ──────────────────────────────────────────────────────────────────


async def _story(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "plan_story",
        premise="A bell tower.",
        truth="Nobody rings it.",
        acts=["Who rings the bell?"],
        scenes={"The bell tower": "Two gargoyles sit among the bells."},
    )


async def test_the_scene_being_played_can_have_another_name(player: Player) -> None:
    await _story(player)
    await player.play("plan_story", now="The bell tower")
    anew = {"The bell tower": "", "Where the bell hangs": "The gargoyles are dust."}
    text = await player.play("plan_story", scenes=anew)
    assert "'The bell tower' was the scene being played. It is out" in text
    begun = await player.play("plan_story", now="Where the bell hangs")
    assert "'Where the bell hangs' begins. The gargoyles are dust." in begun
    assert "isn't noted" not in begun
    assert "Two gargoyles" not in await player.play("get_story")


async def test_a_short_name_is_known_and_a_shared_title_is_not_a_name(player: Player) -> None:
    await _story(player)
    for name in ("Osk", "Bert", "Aldous"):
        await player.play(
            "save_npc", name=f"Brother {name}", stat_block="priest", secrets=f"{name} lies."
        )
    text = await player.play(
        "plan_story", now="The lamp room", scenes={"The lamp room": "Osk comes along."}
    )
    assert "Osk lies." in text
    text = await player.play(
        "plan_story", now="The gate", scenes={"The gate": "Brother Bert waits at the gate."}
    )
    assert "Bert lies." in text
    assert "Osk lies." not in text and "Aldous lies." not in text


async def test_an_act_that_ends_reminds_of_the_people_it_changed(player: Player) -> None:
    await _story(player)
    text = await player.play("plan_story", act_ends="The bell rings again.")
    assert "level_up" in text and "save_npc" in text


# ── class features ───────────────────────────────────────────────────────────


async def test_the_sheet_names_the_reactions_no_fight_asks_about(player: Player) -> None:
    await player.begin(WREN, BROM)
    shown = await player.play("get_campaign")
    rows = [line for line in shown.splitlines() if "Reactions that no fight asks about" in line]
    assert len(rows) == 1  # Brom has none
    assert rows[0].endswith("): slow-fall")


@pytest.mark.parametrize("option", [None, "Trip"])
async def test_a_feature_of_many_ways_that_no_fight_plays(
    player: Player, option: str | None
) -> None:
    await _begin(player, ROOK)
    text = await player.denied(
        "fight_action", action="use_feature", feature="cunning strike", option=option
    )
    assert "can't work out" in text and "make_ruling" in text and "Nothing was spent" in text


async def test_a_fight_starts_with_the_words_for_a_feature(player: Player) -> None:
    text = await _begin(player, WREN, HALLA, BROM)
    assert "Wren: Patient Defense and Step of the Wind are free" in text
    assert "'Focus Point'" in text
    assert "Halla: Reckless Attack goes with the first attack of a turn" in text
    assert "Brom: " not in text.partition("On the map")[0]


async def test_reckless_in_the_wrong_field_is_not_swallowed(player: Player) -> None:
    await _begin(player, HALLA)
    text = await player.denied("fight_action", **AXE, option="recklessly")
    assert "named in `feature`" in text
    text = await player.play("fight_action", **AXE, feature="reckless attack")
    assert "attacks recklessly" in text


async def test_frenzy_named_without_its_reckless_attack_says_so(player: Player) -> None:
    await _begin(player, HALLA)
    text = await player.play("fight_action", **AXE, feature="frenzy")
    assert "No Frenzy in this attack" in text


async def test_a_choice_says_what_the_table_plays(player: Player) -> None:
    await player.begin(WREN | {"choices": ["background:dexterity+2,constitution+1"]})
    text = await player.play("add_character", replaces="Wren", gold=0)
    assert "clouds-jaunt, fires-burn" in text
    marked = next(line for line in text.splitlines() if "played and counted by the table" in line)
    assert "storms-thunder" in marked
    assert "stones-endurance" not in marked and "clouds-jaunt" not in marked


# ── what stands in the list ──────────────────────────────────────────────────


async def test_the_list_shows_what_lasts(player: Player) -> None:
    await _begin(player, HALLA)
    await player.play("fight_action", action="use_feature", feature="rage")
    assert "raging" in await player.play("get_campaign")
    await player.play("fight_action", action="end_turn")
    text = await player.play("fight_action", action="dodge")
    assert "dodging" not in text  # her next turn has begun
    assert "raging" not in text


async def test_the_list_shows_who_dodges_and_concentrates(player: Player, dice: Dice) -> None:
    dice(1)
    await player.begin(BROM, CLERIC)
    text = await player.play(
        "start_fight", monsters=["shrieker fungus"], distance_ft=60, map="open-field"
    )
    for _ in range(2):
        if ", Brom's turn" in text:
            text = await player.play("fight_action", action="dodge")
        else:
            text = await player.play(
                "fight_action", action="cast_spell", spell="bless", targets=["Brom", "Mira"]
            )
    shown = text + await player.play("get_campaign")
    assert "dodging" in shown and "concentrating on a spell" in shown


async def test_a_move_round_a_wall_says_that_it_fell_short(player: Player) -> None:
    """Behind a wall the foe looks nearer than the way there is."""
    await player.begin(HALLA)
    for name in ("temple-hall", "crypt", "tavern", "tower-stairs"):
        for feet in (20, 30, 40):
            await player.play(
                "start_fight", monsters=["shrieker fungus"], distance_ft=feet, map=name
            )
            text = await player.play("fight_action", action="move", targets=["shrieker"])
            await player.play("end_fight")
            if "hasn't reached Shrieker Fungus 1, still" in text:
                assert "the way round is longer than the distance shown" in text
                return
    pytest.fail("no way was longer than it looked")


# ── what a spell and a potion do ─────────────────────────────────────────────


async def test_a_neutral_priest_and_a_hero_call_radiant_guardians(
    player: Player, dice: Dice
) -> None:
    dice(5)
    await player.begin(CLERIC)
    text = await player.play(
        "start_fight", monsters=["ogre"], allies=["priest"], distance_ft=10, map="open-field"
    )
    for _ in range(6):
        if "Mira casts Spirit Guardians" in text and "Priest 2 casts Spirit Guardians" in text:
            break
        cast = {"spell": "spirit guardians", "targets": ["ogre"]}
        if "Mira casts" in text:
            text += await player.play("fight_action", action="dodge")
        else:
            text += await player.play("fight_action", action="cast_spell", **cast)
    assert text.count("radiant damage") >= 2
    assert "necrotic" not in text


async def test_the_last_potion_is_named_when_it_is_gone(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(BROM | {"equipment": ["longsword", "potion of healing"]})
    await player.play("change_hp", character="Brom", kind="damage", amount="20")
    await player.play("start_fight", monsters=["shrieker fungus"], distance_ft=60, map="open-field")
    drink = {"action": "use_item", "item": "potion of healing", "bonus_action": True}
    await player.play("fight_action", **drink)
    await player.play("fight_action", action="end_turn")
    text = await player.denied("fight_action", **drink)
    assert "Brom has used up every Potion of Healing" in text


# ── checks ───────────────────────────────────────────────────────────────────


async def test_powerful_build_is_told_only_against_a_grapple(player: Player) -> None:
    await player.begin(WREN)
    door = await player.play("make_check", character="Wren", kind="ability", name="strength", dc=15)
    assert "Powerful Build" not in door


async def test_insight_is_told_what_it_is_usually_rolled_against(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Osk", stat_block="priest")
    text = await player.denied(
        "make_check", character="Brom", kind="skill", name="insight", against="Osk"
    )
    assert "such as 'deception'" in text
