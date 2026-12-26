"""Ready adventures, as a chat app plays them: each is a premise that comes filled in."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import adventures
from tests.conftest import BROM, Player, code_in
from tests.test_allowance import _limits, _server, unlimited  # noqa: F401

STORIES = adventures.every()
RINGS = "No Rings at Pennyford"
HEROES = ["Hild Stonehand", "Pim Larkfoot", "Oda Quill", "Ilven Farrow"]


async def _begin(player: Player, title: str = RINGS) -> str:
    text = await player.call("start_campaign", name=title)
    player.code = code_in(text)
    return text


def _fight(text: str) -> dict[str, Any]:
    """The arguments of start_fight that a scene's notes, or a row of its file, give."""
    row = re.search(r'map "(.+?)", monsters \[(.+?)\](?: and allies \["(.+?)"\])?', text)
    assert row, text
    return {
        "map": row[1],
        "monsters": re.findall(r'"(.+?)"', row[2]),
        "allies": [row[3]] if row[3] else [],
    }


async def _scene(player: Player, name: str) -> str:
    return await player.play("plan_story", now=name)


@pytest.mark.parametrize("slug", STORIES)
async def test_every_row_of_foes_can_be_fought(player: Player, slug: str) -> None:
    story = STORIES[slug]
    for scene in (s for s in story.scenes if s.fights):
        assert min(scene.fights) == 1
        for row in scene.fights.values():
            # A new campaign each time: the last fight may have left nobody standing.
            await _begin(player, story.title)
            await player.play("add_character", name=HEROES[0])
            await _scene(player, scene.name)
            started = await player.play("start_fight", **_fight(row))
            # A helper who moves first may win it before the hero's turn: a closed fight
            # reports its dice seed.
            if "Dice seed" not in started:
                await player.play("end_fight")


@pytest.mark.parametrize("party", range(1, 5))
async def test_the_villain_is_in_his_own_fight(player: Player, party: int) -> None:
    await _begin(player)
    for name in HEROES[:party]:
        await player.play("add_character", name=name)
    assert "Corvin Pell" in _fight(await _scene(player, "The roofs"))["monsters"]


@pytest.mark.parametrize("slug", STORIES)
async def test_every_ready_hero_is_finished(player: Player, slug: str) -> None:
    story = STORIES[slug]
    await _begin(player, story.title)
    for name in HEROES:
        sheet = await player.play("add_character", name=name.split()[0].lower())
        assert sheet.startswith(f"{name}: ")
        assert f" {story.level}. " in sheet.splitlines()[0]
        assert "Next question" not in sheet
    assert "still to choose" not in (await player.play("get_campaign")).lower()


@pytest.mark.parametrize("slug", STORIES)
def test_a_story_can_be_written_on_from_where_it_starts(slug: str) -> None:
    story = STORIES[slug]
    # What plan_story takes, so that the assistant can rewrite any of it without cutting.
    assert len(story.premise) <= 600
    assert len(story.truth) <= 1000
    assert len(story.palette) <= 500
    assert len(story.act) <= 300
    assert len(" ".join(f"{who}: {why}" for who, why in story.ties.items())) <= 500
    assert sorted(story.ties) == sorted(HEROES)
    assert len(story.scenes) <= 6
    maps = [_fight(scene.fights[1])["map"] for scene in story.scenes if scene.fights]
    assert len(set(maps)) == len(maps)
    named = {person.name for person in story.people}
    assert {name for scene in story.scenes for name in scene.people} == named
    assert all(len(scene.people) <= 4 for scene in story.scenes)


async def test_a_new_campaign_is_offered_every_ready_adventure(player: Player) -> None:
    offered = await player.call("start_campaign", name="Our own")
    assert all(repr(story.title) in offered for story in STORIES.values())


async def test_a_dead_villain_leaves_another_of_his_kind_in_the_fight(player: Player) -> None:
    await _begin(player, "No Light on Tarrow Pass")
    await player.play("add_character", name="Hild")
    await _scene(player, "The old watch")
    for who in ("Dreven Hask", "Ysolt Rook"):
        await player.play("change_hp", character=who, kind="damage", amount="99")
    fight = _fight(await player.play("get_story"))
    assert fight == {"map": "hilltop-ruin", "monsters": ["tough"], "allies": []}
    await player.play("start_fight", **fight)


@pytest.mark.parametrize(
    "own",
    [
        {"species": "human"},
        {"class_levels": {"rogue": 3}},
        {"subclass": "thief"},
        {"house_rule": "Halflings may fly."},
    ],
)
async def test_a_hero_of_the_players_own_is_made_as_usual(
    player: Player, own: dict[str, object]
) -> None:
    await _begin(player)
    asked = await player.play("add_character", name="Pim Larkfoot", **own)
    assert not asked.startswith("Pim Larkfoot: ")


async def test_a_ready_hero_comes_only_as_somebody_new(player: Player) -> None:
    await player.begin()
    assert "Nothing is saved yet" in await player.play("add_character", name="Pim Larkfoot")
    await _begin(player)
    sheet = await player.play(
        "add_character", name="Pim", species="halfling", class_levels={"rogue": 1}
    )
    assert "Halfling, Rogue 1" in sheet
    # In another's place, the belongings are handed down, so the player says what they take.
    await player.play("change_hp", character="Pim Larkfoot", kind="damage", amount="99")
    asked = await player.play("add_character", name="Hild", replaces="Pim Larkfoot")
    assert "Nothing is saved yet" in asked


async def test_a_full_account_plays_one_in_the_campaign_it_has(
    tmp_path: Path,
    unlimited: Path,  # noqa: F811
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_ready") as player:
            assert f"- {RINGS} (level 1, light)" in await player.call("list_campaigns")
            await player.begin(BROM)
            text = await player.refused("start_campaign", name=RINGS)
            assert "This adventure can also begin in a campaign they have" in text
            joined = await player.play("plan_story", premise=RINGS)
            # One of the two places is taken, so only one ready hero can come.
            assert "for whoever has none, 1 more at most" in joined
            await player.play("add_character", name="Pim")
            assert "add up to 6" in await _scene(player, "The drains")
            # Nobody is offered to a campaign that is full.
            await player.play("plan_story", act_ends="They danced.")
            left = {name: "" for name in ("The common room", "The roofs", "The wedding")}
            await player.play("plan_story", scenes=left)
            assert "add_character" not in await player.play("plan_story", premise=RINGS)


async def test_an_adventure_whose_people_have_namesakes(player: Player) -> None:
    await player.begin()
    await player.play("add_character", **{**BROM, "name": "Corvin Pell"})
    await player.play("save_npc", name="Button", stat_block="mage", secrets="Makes toys.")
    await player.play("plan_story", premise=RINGS)
    drains = await _scene(player, "The drains")
    assert "has its own Button" in drains
    assert "- Button II (indifferent): Chief of the kobolds" in drains
    assert "Makes toys." not in drains
    assert "Button II" in _fight(drains)["monsters"]
    await player.play("start_fight", **_fight(drains))
    await player.play("end_fight")
    roofs = await _scene(player, "The roofs")
    assert "Corvin Pell II" in _fight(roofs)["monsters"]
    await player.play("start_fight", **_fight(roofs))


async def test_the_fights_follow_a_new_name_and_leave_out_the_dead(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Hild")
    await _scene(player, "The drains")
    await player.play("save_npc", name="Button", new_name="Sir Button")
    await player.play("change_hp", character="Constable Dabb", kind="damage", amount="99")
    fight = _fight(await player.play("get_story"))
    assert fight == {"map": "sewer", "monsters": ["Sir Button"], "allies": []}
    await player.play("start_fight", **fight)


async def test_a_ready_hero_who_dies_can_come_back(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Pim")
    await player.play("add_character", name="Hild")
    await player.play("start_fight", map="open-field", monsters=["commoner"])
    await player.play(
        "make_ruling",
        kind="damage",
        target="Pim Larkfoot",
        dice="20d12",
        damage_type="bludgeoning",
        reason="A rafter falls on him.",
    )
    closed = await player.play("end_fight")
    assert "make_ruling with kind revive brings back Pim Larkfoot" in closed
    await player.play(
        "make_ruling",
        kind="revive",
        target="Pim Larkfoot",
        reason="Nobody dies for good in this story.",
    )
    assert "0/10 HP" not in await player.play("get_campaign")
