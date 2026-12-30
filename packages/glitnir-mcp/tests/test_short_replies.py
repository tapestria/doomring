"""A reply draws the map when somebody moved or a round began, and always says where everyone is."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player
from tests.test_told_in_a_fight import CLERIC, Dice, cast, caster, turn_of

NOT_DRAWN = "On the map (not drawn: nobody's place changed in this action):"
ROW = re.compile(r"^ ?\d+ [^ ]{18,}$", re.MULTILINE)
PLACE = re.compile(r"^- (.+?) \((\w)\): .*?\bat (\d+),(\d+)", re.MULTILINE)


def places(text: str) -> dict[str, tuple[str, int, int]]:
    """By name: the letter on the map, the column and the row."""
    return {name: (mark, int(x), int(y)) for name, mark, x, y in PLACE.findall(text)}


def is_drawn(text: str) -> bool:
    """Whether the whole map is there, with everyone's letter in the place that is named."""
    rows = [row.split()[1] for row in ROW.findall(text)]
    if not rows:
        assert NOT_DRAWN in text
        assert "low cover" not in text
        return False
    assert NOT_DRAWN not in text
    there = places(text)
    assert there
    assert all(rows[y][x] == mark for mark, x, y in there.values())
    return True


async def at_the_ogre(
    player: Player, dice: Dice, *monsters: str, seed: int = 4, **brom: Any
) -> str:
    """Brom's turn in the crypt, beside an ogre."""
    dice(seed)
    await player.begin(BROM | brom, MIRA)
    text = await player.play("start_fight", monsters=["ogre", *monsters], map="crypt")
    assert is_drawn(text)
    while "Ogre 1 (a): unhurt, at" not in text or not re.search(r"Ogre 1 .*, 5 ft away", text):
        text = await player.play("fight_action", action="end_turn")
    return await turn_of(player, "Brom")


async def test_the_map_is_drawn_when_somebody_moved(player: Player, dice: Dice) -> None:
    before = places(await at_the_ogre(player, dice))
    text = await player.play(
        "fight_action", action="attack", targets=["Ogre 1"], weapon="longsword"
    )
    assert "Brom's turn: has bonus action" in text
    assert not is_drawn(text)
    assert places(text) == before
    # A chat that lost the last drawing gets it there.
    shown = await player.play("get_campaign")
    assert is_drawn(shown)
    assert places(shown) == before
    _, x, y = before["Brom"]
    text = await player.play("fight_action", action="move", cell=f"{x},{y - 1}")
    assert is_drawn(text)
    assert places(text) == before | {"Brom": (before["Brom"][0], x, y - 1)}


async def test_a_new_round_draws_the_map_again(player: Player, dice: Dice) -> None:
    """A long chat loses its oldest text, and so would the only drawing of a fight in one place."""
    dice(4)
    await player.begin(BROM, MIRA)
    await player.play("start_fight", monsters=["shrieker fungus"], map="crypt")
    drawn: dict[int, list[bool]] = {}
    while len(drawn) < 4:
        text = await player.play("fight_action", action="end_turn")
        turn = re.search(r"^Round (\d+), ", text, re.MULTILINE)
        assert turn
        drawn.setdefault(int(turn[1]), []).append(is_drawn(text))
    assert [*drawn.values()][1:3] == [[True, False]] * 2


async def test_neither_a_refusal_nor_a_word_on_reactions_has_it_drawn(
    player: Player, dice: Dice
) -> None:
    await at_the_ogre(player, dice)
    await player.denied("fight_action", action="attack", targets=["Nobody"])
    text = await player.play("fight_action", action="no_reaction", character="Brom")
    assert "no Opportunity Attacks" in text
    assert not is_drawn(text)
    ruling = {"kind": "damage", "dice": "1d4", "damage_type": "cold", "reason": "An icicle falls."}
    assert not is_drawn(await player.play("make_ruling", target="Ogre 1", **ruling))


async def test_a_move_before_a_question_is_drawn_after_the_answer(
    player: Player, dice: Dice
) -> None:
    """The question comes without the map, but for one that comes first."""
    moved = 0
    for seed in range(1, 6):
        dice(seed)
        # No reply has shown the map yet.
        last: dict[str, tuple[str, int, int]] = {}
        await player.begin(caster("shield"))
        start = text = await player.play(
            "start_fight", monsters=["zombie", "zombie"], map="forest-road"
        )
        for _ in range(12):
            if "The fight is over" in text:
                break
            if "WAITS FOR A PLAYER" not in text:
                last = places(text)
                text = await player.play("fight_action", action="end_turn")
                continue
            assert text == start or not ROW.search(text)
            text = await player.play("fight_action", action="no_reaction")
            if "Mira's turn: has" in text:
                drawn = is_drawn(text)
                assert drawn or places(text) == last
                moved += drawn and places(text) != last
        if "The fight is over" not in text:
            await player.play("end_fight")
    assert moved


async def test_whoever_joins_is_drawn(player: Player, dice: Dice) -> None:
    dice(3)
    await player.begin(caster("summon dragon", class_levels={"wizard": 9}), BROM)
    await player.play("start_fight", monsters=["shrieker fungus"], map="crypt")
    before = places(await turn_of(player, "Mira"))
    text = await cast(player, "summon dragon")
    assert len(places(text)) == len(before) + 1
    assert is_drawn(text)


async def test_two_summons_are_told_apart_also_when_one_is_gone(player: Player, dice: Dice) -> None:
    """Each keeps its name and its letter, which the last drawing shows."""
    dice(3)
    spells = caster("summon dragon", "fog cloud", class_levels={"wizard": 11})
    await player.begin(spells, spells | {"name": "Nell"})
    await player.play("start_fight", monsters=["shrieker fungus"], map="arena")
    first = "Nell" if "Nell's turn: has" in await player.play("get_campaign") else "Mira"
    second = "Mira" if first == "Nell" else "Nell"
    await cast(player, "summon dragon", cell="9,8")
    await turn_of(player, second)
    text = await cast(player, "summon dragon", cell="9,3")
    before = places(text)
    assert {name for name in before if "Spirit" in name} == {"Draconic Spirit", "Draconic Spirit 2"}
    assert before["Draconic Spirit"][1:] == (9, 8)
    ruling = {"kind": "damage", "dice": "1d4", "damage_type": "cold", "reason": "An icicle falls."}
    text = await player.play("make_ruling", target="draconic spirit 2", **ruling)
    assert "Draconic Spirit 2 takes" in text
    await turn_of(player, first)
    text = await cast(player, "fog cloud", cell="12,1")
    assert "Draconic Spirit leaves the fight" in text
    assert places(text) == {name: at for name, at in before.items() if name != "Draconic Spirit"}


async def test_a_question_that_comes_first_shows_the_field(player: Player, dice: Dice) -> None:
    """The player decides on a spell slot, and has seen nothing of the fight yet."""
    asked = 0
    for seed in range(1, 9):
        dice(seed)
        await player.begin(BROM, caster("counterspell", class_levels={"wizard": 9}))
        text = await player.play("start_fight", monsters=["mage", "skeleton"], map="crypt")
        if "WAITS FOR A PLAYER" in text:
            asked += 1
            for shown in (text, await player.play("get_campaign")):
                assert is_drawn(shown[shown.index("THE FIGHT WAITS") :])
                assert {*places(shown)} == {"Brom", "Mira", "Mage 1", "Skeleton 2"}
                assert "Mage 1's turn." in shown
        await player.play("end_fight")
    assert asked


async def test_whoever_is_pushed_is_drawn_where_they_land(player: Player, dice: Dice) -> None:
    """Two blows that hit alike: one pushes the ogre, and one leaves it where it stood."""
    barbarian = {"class_levels": {"barbarian": 9}, "subclass": "berserker"}
    barbarian |= {"equipment": ["greataxe"], "choices": []}
    for blow, pushes in {"forceful blow": True, "hamstring blow": False}.items():
        before = places(await at_the_ogre(player, dice, seed=1, **barbarian))
        text = await player.play(
            "fight_action",
            action="attack",
            targets=["Ogre 1"],
            feature="brutal strike",
            option=blow,
        )
        assert ", hits" in text
        assert is_drawn(text) is pushes
        assert (places(text) != before) is pushes


async def test_the_dead_are_named_when_they_fall(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["commoner", "ogre", "ogre"], map="crypt")
    await turn_of(player, "Brom")
    ruling = {"kind": "damage", "dice": "12d12", "damage_type": "cold"}
    text = await player.play(
        "make_ruling", target="Commoner 1", reason="The roof comes down.", **ruling
    )
    assert "Dead: Commoner 1." in text
    # The others stand where they stood.
    assert not is_drawn(text)
    assert "Commoner 1" not in places(text)
    text = await player.play("fight_action", action="no_reaction")
    assert "Commoner" not in text
    assert "Dead: Commoner 1." in await player.play("get_campaign")


async def test_a_dead_hero_is_named_in_every_reply(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM, CLERIC)
    await player.play("start_fight", monsters=["shrieker fungus"], map="crypt")
    await turn_of(player, "Brom")
    ruling = {"kind": "damage", "dice": "20d12", "damage_type": "cold"}
    await player.play("make_ruling", target="Odo", reason="The roof comes down.", **ruling)
    for _ in range(2):
        assert "Dead: Odo." in await player.play("fight_action", action="end_turn")


@pytest.mark.parametrize("name", ["bazaar-street", "red-canyon", "tower-stairs"])
async def test_a_built_in_map_is_always_drawn_whole(player: Player, dice: Dice, name: str) -> None:
    dice(4)
    await player.begin(BROM)
    start = await player.play("start_fight", monsters=["shrieker fungus"], map=name)
    _, x, y = places(start)["Brom"]
    for cell in (f"{x - 1},{y}", f"{x},{y - 1}", f"{x},{y + 1}", f"{x + 1},{y}"):
        result = await player.client.call_tool(
            "fight_action", {"campaign": player.code, "action": "move", "cell": cell}
        )
        if not result.is_error:
            break
    text = result.content[0].text
    rows = re.compile(r"^ ?\d+ [^ ]{12,}$", re.MULTILINE)
    assert len(rows.findall(text)) == len(rows.findall(start)) > 10
