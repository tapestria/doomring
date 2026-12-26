"""Ready adventures, as a chat app plays them."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from glitnir_mcp import adventures
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, Player, code_in, playing
from tests.test_allowance import _limits, _server, unlimited  # noqa: F401

STORIES = adventures.every()
RINGS = "No Rings at Pennyford"
HEROES = ["Hild Stonehand", "Pim Larkfoot", "Oda Quill", "Ilven Farrow"]


async def _begin(player: Player, title: str = RINGS) -> str:
    text = await player.call("start_campaign", name=title)
    player.code = code_in(text)
    return text


def _fight_in(notes: str, map_name: str) -> tuple[list[str], list[str]]:
    """The foes and allies that the notes give for the fight on this map."""
    found = re.search(rf'map "{map_name}", monsters \[(.+?)\](?:, allies \["(.+?)"\])?', notes)
    assert found, notes
    return re.findall(r'"(.+?)"', found[1]), [found[2]] if found[2] else []


@pytest.mark.parametrize("slug", STORIES)
async def test_a_story_from_its_title_to_its_end(player: Player, slug: str) -> None:
    story = STORIES[slug]
    start = await _begin(player, story.title.upper() + " 2")
    assert story.opening in start
    assert len(story.opening.split()) <= 95
    secrets = [story.truth, *(p.secrets for p in story.people)]
    replies = [start]
    for name in HEROES[:2]:
        sheet = await player.play("add_character", name=name.lower())
        assert sheet.startswith(f"{name}: ")
        assert f" {story.level}. " in sheet
        assert "Before the first scene" in sheet
        replies.append(sheet)
    replies.append(await player.play("get_campaign"))
    assert not any(secret in reply for secret in secrets for reply in replies)
    notes = await player.play("get_campaign", npc=story.title)
    assert notes.startswith("FOR THE GAME MASTER ALONE.")
    assert all(secret in notes for secret in secrets)
    assert len(notes.split()) <= 900
    for scene in (s for s in story.scenes if s.fight):
        # Read anew: an ally or a foe may have fallen in the fight before.
        notes = await player.play("get_campaign", npc=story.title)
        foes, allies = _fight_in(notes, scene.fight.map)
        await player.play("start_fight", map=scene.fight.map, monsters=foes, allies=allies)
        closed = await player.play("end_fight")
        assert f"'{scene.name}', and the foes gave way: {scene.fight.won}" in closed
        assert f"If the heroes did: {scene.fight.lost}" in closed
    kept = await player.play("save_npc", name=story.title, description="They are nearly there.")
    assert kept.startswith("Kept.")
    assert "So far: They are nearly there." in await player.play("get_campaign")
    await player.play("remove_creation", kind="npc", name=story.title)
    after = await player.play("get_campaign")
    assert "Ready adventure" not in after
    assert story.people[0].name in after


@pytest.mark.parametrize("slug", STORIES)
async def test_every_row_of_foes_can_be_fought(player: Player, slug: str) -> None:
    story = STORIES[slug]
    for scene in (s for s in story.scenes if s.fight):
        assert min(scene.fight.foes) == 1
        for row in scene.fight.foes.values():
            # A new campaign each time: the last fight may have left nobody standing.
            await _begin(player, story.title)
            await player.play("add_character", name=HEROES[0])
            started = await player.play("start_fight", map=scene.fight.map, monsters=row)
            if "the whole party is down" not in started:
                await player.play("end_fight")


async def test_every_ready_hero_is_finished(player: Player) -> None:
    await _begin(player)
    for name in HEROES:
        sheet = await player.play("add_character", name=name)
        assert sheet.startswith(f"{name}: ")
        assert "?" not in sheet
    shown = await player.play("get_campaign")
    assert "still to choose" not in shown.lower()
    # Nobody is left to offer.
    again = await player.play("save_npc", name=RINGS)
    assert "Ready heroes" not in again
    assert "add_character" not in again


async def test_a_fight_won_and_a_fight_lost(player: Player, dice: Callable[[int], None]) -> None:
    await _begin(player)
    await player.play("add_character", name="Ilven Farrow")
    dice(1)
    foes, _ = _fight_in(await player.play("get_campaign", npc=RINGS), "sewer")
    await player.play("start_fight", map="sewer", monsters=foes)
    won = await player.play(
        "make_ruling",
        kind="damage",
        target="Button",
        dice="20d6",
        damage_type="bludgeoning",
        reason="A rafter falls on him.",
    )
    assert "If this was the scene 'The drains': Button gives up the two rings." in won
    assert "If the heroes did" not in won

    await player.play("change_hp", character="Ilven Farrow", kind="damage", amount="7")
    dice(1)
    text = await player.play("start_fight", map="rooftops", monsters=["Corvin Pell", "tough"])
    for _ in range(30):
        if "the whole party is down" in text:
            break
        text = await player.play("fight_action", character="Ilven Farrow", action="end_turn")
    assert "If this was the scene 'The roofs', nobody who is down dies of it" in text
    assert "Corvin is gone with the rings." in text


async def test_notes_follow_the_campaign(player: Player) -> None:
    await _begin(player)
    for name in HEROES[:3]:
        await player.play("add_character", name=name)
    await player.play("save_npc", name="Button", new_name="Sir Button", secrets="Won over.")
    await player.play("change_hp", character="Corvin Pell", kind="damage", amount="99")
    notes = await player.play("get_campaign", npc=RINGS)
    assert "- Sir Button (indifferent): Won over." in notes
    assert "- Corvin Pell (dead)" in notes
    assert _fight_in(notes, "sewer")[0][0] == "Sir Button"
    assert _fight_in(notes, "rooftops")[0] == ["scout", "bandit"]
    # Taken off and put in again, the people who are there stay, under their new names.
    await player.play("remove_creation", kind="npc", name=RINGS)
    await player.play("save_npc", name=RINGS)
    notes = await player.play("get_campaign", npc=RINGS)
    assert notes.count("- Sir Button (") == 1
    assert "- Button (" not in notes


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
        "add_character", name="Pim Larkfoot", species="halfling", class_levels={"rogue": 1}
    )
    assert "Halfling, Rogue 1" in sheet
    # In another's place, the belongings are handed down, so the player says what they take.
    await player.play("change_hp", character="Pim Larkfoot", kind="damage", amount="99")
    asked = await player.play("add_character", name="Hild Stonehand", replaces="Pim Larkfoot")
    assert "Nothing is saved yet" in asked
    assert "Hild Stonehand: Dwarf" in await player.play("add_character", name="Hild Stonehand")


async def test_a_full_account_plays_one_in_the_campaign_it_has(
    tmp_path: Path,
    unlimited: Path,  # noqa: F811
) -> None:
    with _server(tmp_path, *_limits(unlimited)) as glitnir:
        async with glitnir.player("user_ready") as player:
            assert f"- {RINGS} (level 1, light)" in await player.call("list_campaigns")
            await player.begin(BROM)
            assert f"'{RINGS}' (level 1, light)" in await player.call("list_campaigns")
            text = await player.refused("start_campaign", name=RINGS)
            assert "This adventure can also join a campaign they have" in text
            assert "ready adventure" in await player.play("save_npc", name=RINGS)
            notes = await player.play("get_campaign", npc=RINGS)
            assert "add up to 5" in notes
            assert "Hobart" in notes


async def test_a_story_that_a_newer_server_knows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with playing(create_server(Store(tmp_path / "c.db"))) as player:
        await _begin(player)
        monkeypatch.setattr(adventures, "every", dict)
        assert "Hobart Vane" in await player.play("get_campaign")
