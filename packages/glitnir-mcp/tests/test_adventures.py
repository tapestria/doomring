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
    assert story.looks.keys() <= set(maps)
    named = {person.name for person in story.people}
    assert {name for scene in story.scenes for name in scene.people} == named
    assert all(len(scene.people) <= 4 for scene in story.scenes)


@pytest.mark.parametrize("slug", STORIES)
async def test_every_scene_can_be_written_anew_in_full(player: Player, slug: str) -> None:
    story = STORIES[slug]
    await _begin(player, story.title)
    anew = {scene.name: f"{scene.plan[:-1]}!" for scene in story.scenes}
    await player.play("plan_story", scenes=anew)
    shown = await player.play("get_story")
    assert [name for name, text in anew.items() if text not in shown] == []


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


async def test_people_of_the_story_are_not_made_up_twice(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Hild")
    plan = await player.play("get_story")
    assert "- Corvin Pell, not met yet: " in plan
    assert "Has the real rings" in await player.play("get_campaign", npc="corvin pell")
    off_plan = await player.play("plan_story", now="Corvin Pell at the tannery")
    assert "- Corvin Pell (indifferent): Has the real rings" in off_plan
    assert "not met yet: Hobart Vane" in off_plan
    await player.play("save_npc", name="Button", attitude="friendly")
    assert "Chief of the kobolds" in await player.play("get_campaign", npc="Button")
    await player.play("start_fight", map="tavern", monsters=["Hobart Vane"])
    await player.play("end_fight")
    everybody = await player.play("get_campaign")
    assert not [name for name in ("Button II", "Corvin Pell II") if name in everybody]


async def test_a_removed_person_leaves_a_fight_that_starts(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Hild")
    await _scene(player, "The drains")
    await player.play("remove_creation", kind="npc", name="Constable Dabb")
    await player.play("remove_creation", kind="npc", name="Button")
    fight = _fight(await player.play("get_story"))
    assert fight == {"map": "sewer", "monsters": ["kobold-warrior"], "allies": []}
    await player.play("start_fight", **fight)


async def test_a_title_with_more_fields_keeps_them_all(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "plan_story", premise="A ferry.", truth="A hag.", acts=["Who?"], palette="Frogs."
    )
    joined = await player.play(
        "plan_story",
        premise=RINGS,
        act_ends="The hag is gone for good.",
        ties="Brom: SISTER.",
        now="The common room",
    )
    assert joined.startswith("FOR THE GAME MASTER ALONE.")
    assert "Its truth: A hag." in joined
    assert "Its palette: Frogs." in joined
    assert "'The common room' begins" in joined
    assert "Brom: SISTER." in joined
    assert "The hag is gone for good." in await player.play("get_campaign")


async def test_only_the_heroes_who_play_are_tied_in(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Pim")
    notes = await _scene(player, "The common room")
    assert "Pim Larkfoot: An old friend of the bride." in notes
    assert "Ilven Farrow" not in notes


async def test_an_adventure_begun_again_and_again_still_brings_its_people(player: Player) -> None:
    await _begin(player)
    every = [scene.name for scene in STORIES["no-rings-at-pennyford"].scenes]
    for evening in range(7):
        if evening:
            await player.play("plan_story", premise=RINGS)
        assert "In it:" in await _scene(player, "The drains")
        ended = {name: "" for name in every}
        await player.play("plan_story", act_ends=f"Evening {evening}.", scenes=ended)
    assert "Button 7" in await player.play("get_campaign")


async def test_a_title_inside_another_name_begins_no_adventure(player: Player) -> None:
    offered = await player.call("start_campaign", name=f"After {RINGS}")
    assert "Next, the story" in offered


async def test_nobody_is_promised_back_once_the_story_is_another(player: Player) -> None:
    await _begin(player)
    await player.play("add_character", name="Hild")
    await player.play("add_character", name="Pim")
    await player.play("plan_story", act_ends="They danced.", acts=["What now?"])
    await player.play("start_fight", map="open-field", monsters=["commoner"])
    await player.play(
        "make_ruling",
        kind="damage",
        target="Pim Larkfoot",
        dice="20d12",
        damage_type="bludgeoning",
        reason="A rafter falls on him.",
    )
    assert "Nobody dies for good" not in await player.play("end_fight")


async def test_a_dead_person_of_the_story_can_be_asked_back(player: Player) -> None:
    await _begin(player, "No Light on Tarrow Pass")
    await player.play("add_character", name="Hild")
    await _scene(player, "The gorge bridge")
    await player.play("change_hp", character="Ysolt Rook", kind="damage", amount="99")
    await player.play("start_fight", map="open-field", monsters=["commoner"])
    assert "brings back Ysolt Rook" in await player.play("end_fight")


async def test_the_largest_party_is_told_the_line_is_small(player: Player) -> None:
    await _begin(player, "No Light on Tarrow Pass")
    for name in HEROES:
        await player.play("add_character", name=name)
    await player.play("add_character", **BROM)
    notes = await _scene(player, "The old watch")
    assert "add up to 17, and the largest line written is for 12" in notes


async def test_a_story_for_low_levels_says_so_to_higher_ones(player: Player) -> None:
    await _begin(player, "The Quiet Guests of Eelwick")
    await player.play("add_character", name=HEROES[0])
    assert "or it is easy" not in await _scene(player, "The eel channels")
    await player.play("add_character", **BROM)
    notes = await _scene(player, "The sunken chapel")
    assert "written for heroes of level 2: for those of a higher level add foes" in notes


async def test_a_full_campaign_still_hears_of_those_it_cannot_keep(player: Player) -> None:
    await player.begin(BROM)
    for number in range(30):
        await player.play("save_npc", name=f"Extra {number}", stat_block="commoner")
    await player.play("plan_story", premise=RINGS)
    notes = await _scene(player, "The roofs")
    assert "No room to keep Corvin Pell" in notes
    assert _fight(notes)["monsters"][0] == "bandit"
    assert "Corvin Pell, not met yet: " in await player.play("get_story")
    await player.play("start_fight", **_fight(notes))
