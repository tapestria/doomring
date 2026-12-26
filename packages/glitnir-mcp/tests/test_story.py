"""The premise of a campaign, and the acts and scenes that draw on it, as a chat app keeps them."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from glitnir_mcp import adventures
from tests.conftest import BROM, Player, code_in

MASTER = (
    "FOR THE GAME MASTER ALONE. Don't read this out: the players learn of it as the story reveals "
    "it."
)
PLAN = {
    "premise": "Nobody remembers the ferry at night. Warm and eerie. Left out: spiders.",
    "truth": "The ferrywoman pays a hag with an hour of each passenger's memory.",
    "palette": "Frogs, fog and tired boatmen. The sign: a knot of reed.",
    "acts": ["Who takes the hours?", "Does the judge keep his?"],
    "scenes": {"The last ferry": "Dorit hums and counts.", "The weir": "A cage of reeds."},
}
SECRET = [PLAN["truth"], "tired boatmen", "Who takes", "Does the judge", "Dorit hums", "A cage"]


async def _planned(player: Player) -> None:
    await player.begin(BROM)
    await player.play("plan_story", **PLAN)


async def test_a_scene_nobody_planned_draws_on_all_of_the_premise(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", ties="Brom: his father forgot his name.")
    await player.play("save_npc", name="Ansel Broom", stat_block="noble", secrets="Next in line.")
    await player.play("plan_story", act_ends="Dorit has wept.", now="The weir")
    text = await player.play("plan_story", happened="They ran.", now="The tailor of Broom's coat")
    assert text.startswith(MASTER)
    assert "wasn't planned" in text
    for line in (
        PLAN["premise"],
        PLAN["truth"],
        PLAN["palette"],
        "Does the judge keep his?",
        "his father forgot his name",
        "Dorit has wept. / They ran.",
        "- Ansel Broom (indifferent): Next in line.",
    ):
        assert line in text


async def test_an_act_that_ends_hands_over_what_the_next_one_draws_on(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", act_ends="Dorit has wept.")
    text = await player.play("plan_story", act_ends="The judge kept it.")
    assert "No act is planned." in text
    assert all(part in text for part in (PLAN["premise"], PLAN["truth"], "The judge kept it."))


async def test_the_players_replies_hold_no_secret(player: Player) -> None:
    await _planned(player)
    assert (await player.play("plan_story", truth="The hag waits.")).startswith(MASTER)
    await player.play("plan_story", truth=PLAN["truth"])
    await player.play("plan_story", now="The last ferry")
    replies = [
        await player.play("get_campaign"),
        await player.play("save_npc", name="Ada", stat_block="guard"),
        await player.play("start_fight", map="tavern", monsters=["commoner"]),
        await player.play("end_fight"),
        await player.play("take_rest", kind="long"),
    ]
    assert not [(secret, text) for secret in SECRET for text in replies if secret in text]
    assert PLAN["premise"] in replies[0]
    assert "keep it in `secrets`" in replies[1].lower()
    assert "If this ends the scene" in replies[3]
    assert "If this ends the scene" in replies[4]
    shown = await player.play("get_story")
    assert shown.startswith(MASTER)
    assert all(secret in shown for secret in SECRET)


async def test_the_same_call_again_changes_nothing(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", now="The last ferry")
    for call in ({"happened": "They ran."}, {"act_ends": "Dorit has wept."}):
        await player.play("plan_story", **call, now="The weir")
        kept = await player.play("get_story")
        await player.play("plan_story", **call, now="The weir")
        assert await player.play("get_story") == kept


async def test_what_is_left_out_or_empty_stays(player: Player) -> None:
    await _planned(player)
    kept = await player.play("get_story")
    refused = await player.refused(
        "plan_story", campaign=player.code, premise="", truth="", acts=[], scenes={}, now=""
    )
    assert "Give what is to be kept" in refused
    assert await player.play("get_story") == kept
    changed = await player.play("plan_story", truth="The hag has gone.")
    assert f"It was: {PLAN['truth']}" in changed
    assert "The hag has gone." in await player.play("get_story")


async def test_nothing_falls_out_without_a_word(player: Player) -> None:
    await _planned(player)
    for number in range(12):
        await player.play("plan_story", happened=f"Note {number}.")
    assert "this one is gone: Note 0." in await player.play("plan_story", happened="Note 12.")


async def test_a_campaign_without_a_story_reads_as_before(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Ada", stat_block="guard")
    await player.play("start_fight", map="tavern", monsters=["commoner"])
    texts = [await player.play(t) for t in ("end_fight", "get_campaign")]
    assert not [text for text in texts if "plan_story" in text or "secrets" in text]


@pytest.mark.parametrize("slug", adventures.every())
async def test_a_ready_adventure_is_a_premise_filled_in(player: Player, slug: str) -> None:
    ready = adventures.every()[slug]
    start = await player.call("start_campaign", name=ready.title.upper() + " 2")
    player.code = code_in(start)
    sheet = await player.play("add_character", name="pim")
    assert sheet.startswith("Pim Larkfoot: ")
    early = "\n".join([start, sheet, await player.play("get_campaign")])
    for person in ready.people:
        assert person.secrets not in early
        assert person.name not in early
    for scene in ready.scenes:
        notes = await player.play("plan_story", happened="Done.", now=scene.name)
        assert ready.truth in notes
        assert scene.plan in notes
        for person in ready.people:
            assert person.name not in scene.people or person.secrets in notes
        if scene.fights:
            row = re.search(r'map "(.+?)", monsters \[(.+?)\](?: and allies \["(.+?)"\])?', notes)
            assert row
            started = await player.play(
                "start_fight",
                map=row[1],
                monsters=re.findall(r'"(.+?)"', row[2]),
                allies=[row[3]] if row[3] else [],
            )
            # A helper who moves first may win it before the hero's turn: a closed fight
            # reports its dice seed.
            if "Dice seed" not in started:
                await player.play("end_fight")
            # A lone hero may be down after it, and the next scene needs them up.
            await player.play("change_hp", character="Pim", kind="healing", amount="99")
    assert "No act is planned." in await player.play("plan_story", act_ends="They danced.")
    # Where a story is over, another can begin.
    await player.play("plan_story", premise=ready.title)
    assert "middle of a story" in await player.refused(
        "plan_story", campaign=player.code, premise=ready.title
    )


async def test_an_adventure_whose_person_has_a_namesake(player: Player) -> None:
    await player.begin(BROM)
    await player.play("save_npc", name="Button", stat_block="mage", secrets="Makes toys.")
    await player.play("plan_story", premise="No Rings at Pennyford")
    notes = await player.play("plan_story", now="The drains")
    assert "has its own Button" in notes
    assert "Chief of the kobolds" in notes


async def test_a_ready_hero_who_dies_can_come_back(player: Player) -> None:
    player.code = code_in(await player.call("start_campaign", name="No Rings at Pennyford"))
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


async def test_a_scene_played_out_of_order_with_the_constable_beside_the_hero(
    player: Player,
) -> None:
    player.code = code_in(await player.call("start_campaign", name="No Rings at Pennyford"))
    await player.play("add_character", name="Ilven")
    notes = await player.play("plan_story", now="The roofs")
    assert "Scenes ahead: 'The common room', 'The drains', 'The wedding'." in notes
    assert "- Constable Dabb (friendly): " in notes
    row = re.search(r'monsters \["Corvin Pell"\] and allies \["Constable Dabb"\]', notes)
    assert row
    started = await player.play(
        "start_fight", map="rooftops", monsters=["Corvin Pell"], allies=["Constable Dabb"]
    )
    assert "Constable Dabb" in started


_LIMITS = {
    "premise": 600,
    "truth": 1000,
    "palette": 500,
    "ties": 500,
    "happened": 300,
    "act_ends": 400,
    "now": 80,
}


def _words(length: int) -> str:
    return ("word " * length)[: length - 1] + "."


async def test_every_field_at_its_limit_and_one_beyond(player: Player) -> None:
    await player.begin(BROM)
    full: dict[str, Any] = {field: _words(most) for field, most in _LIMITS.items()}
    full["acts"] = [_words(300)] * 4
    full["scenes"] = {f"Scene {number}": f"{number}{_words(1199)}" for number in range(6)}
    full["now"] = "Scene 0"
    del full["act_ends"]
    await player.play("plan_story", **full)
    shown = await player.play("get_story")
    for field in ("premise", "truth", "palette", "ties", "happened"):
        assert _words(_LIMITS[field]) in shown
    assert shown.count(_words(300)) >= 4
    assert all(text in shown for text in full["scenes"].values())
    await player.play("plan_story", act_ends=_words(400))
    for field, most in _LIMITS.items():
        await player.refused("plan_story", campaign=player.code, **{field: _words(most + 1)})
    for field, value in (
        ("acts", [_words(301)]),
        ("acts", ["One."] * 5),
        ("scenes", {"One": _words(1201)}),
        ("scenes", {f"Scene {number}": "Text." for number in range(7)}),
    ):
        await player.refused("plan_story", campaign=player.code, **{field: value})
    # A seventh scene beyond the six that are planned is refused with their names.
    await player.play("plan_story", scenes={f"Scene {number}": "Text." for number in range(1, 7)})
    refused = await player.refused("plan_story", campaign=player.code, scenes={"One more": "Text."})
    assert "'Scene 1'" in refused


async def test_a_campaign_saved_before_there_were_stories_opens(
    player: Player, database: Path
) -> None:
    await player.begin(BROM)
    with sqlite3.connect(database) as saved:
        changed = saved.execute("UPDATE campaigns SET state = json_remove(state, '$.story')")
        assert changed.rowcount == 1
    assert "Brom: " in await player.play("get_campaign")
    assert "no story plan yet" in await player.play("get_story")
    await player.play("plan_story", premise="A quiet harbor.")
    assert "A quiet harbor." in await player.play("get_campaign")


async def test_one_call_with_the_scene_and_the_act_that_are_over_keeps_both(
    player: Player,
) -> None:
    await _planned(player)
    await player.play("plan_story", now="The last ferry")
    call = {"happened": "The pair wed.", "act_ends": "Dorit has wept.", "now": "The roofs"}
    await player.play("plan_story", **call)
    kept = await player.play("get_story")
    await player.play("plan_story", **call)
    assert await player.play("get_story") == kept
    told = await player.play("get_campaign")
    assert told.count("The pair wed.") == told.count("Dorit has wept.") == 1
    assert "'The roofs' begins" in kept


async def test_the_same_words_for_another_scene_or_act_are_noted(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", now="The last ferry")
    await player.play("plan_story", happened="They won.", now="The weir")
    await player.play("plan_story", happened="They won.", now="The dike")
    assert (await player.play("get_campaign")).count("- They won.") == 2
    await player.play("plan_story", act_ends="Done.")
    again = await player.play("plan_story", act_ends="Done.")
    assert "noted already" in again
    await player.play("plan_story", now="The dike")
    assert "The act is over" in await player.play("plan_story", act_ends="Done.")


async def test_a_scene_that_was_left_keeps_its_notes(player: Player) -> None:
    await _planned(player)
    # Begun by mistake: it stays ahead.
    await player.play("plan_story", now="The weir")
    text = await player.play("plan_story", now="the Last Ferry")
    assert "What came of 'The weir' isn't noted." in text
    assert "Scenes ahead: 'The weir'." in text
    # Played and noted: it comes back with what was written for it.
    await player.play("plan_story", happened="They fled.", now="The weir")
    back = await player.play("plan_story", happened="Nets torn.", now="Last ferry")
    assert PLAN["scenes"]["The last ferry"] in back
    assert "wasn't planned" not in back
    near = await player.play("plan_story", happened="Home.", now="The wier")
    assert "If you meant 'The weir'" in near


async def test_the_acts_can_be_taken_out_and_what_keeps_nothing_says_so(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", acts=[""])
    assert "Who takes" not in await player.play("get_story")
    refused = await player.refused("plan_story", campaign=player.code, happened="   ")
    assert "Give what is to be kept" in refused
    assert "no scene 'The wier'" in await player.play("plan_story", scenes={"The wier": ""})


async def test_names_of_signs_alone_are_different_scenes(player: Player) -> None:
    await player.begin(BROM)
    await player.play("plan_story", premise="Signs.", scenes={"***": "Stars.", "!!!": "Bangs."})
    shown = await player.play("get_story")
    assert "Stars." in shown
    assert "Bangs." in shown


async def test_only_a_name_of_somebody_brings_their_secrets(player: Player) -> None:
    await player.begin(BROM)
    await player.play(
        "save_npc", name="Captain of the Guard", stat_block="guard", secrets="Takes bribes."
    )
    await player.play("save_npc", name="Constable Dabb", stat_block="guard", secrets="Lost a key.")
    await player.play("plan_story", premise="A gate.", truth="Shut.")
    text = await player.play("plan_story", now="A guard at Dabb's gate")
    assert "- Constable Dabb (indifferent): Lost a key." in text
    assert "Takes bribes." not in text


async def test_what_is_over_is_put_away_and_the_old_is_said(player: Player) -> None:
    await _planned(player)
    await player.play("plan_story", ties="Brom: SISTER.", now="The last ferry")
    text = await player.play("plan_story", scenes={"The last ferry": "Dorit is gone."})
    assert "Dorit is gone." in await player.play("get_story")
    text = await player.play("plan_story", act_ends="Dorit has wept.")
    assert "Dorit is gone." not in text
    assert "level_up" in await player.play("get_story")
    assert "get_story" in await player.play("get_campaign")
    assert "plan_story" not in await player.play("take_rest", kind="short")
    for number in range(12):
        text = await player.play("plan_story", act_ends=f"Act {number}.", now=f"Scene {number}")
    assert "this one is gone: Dorit has wept." in text
    notes = await player.play("plan_story", happened="One.", now="A")
    for note, scene in (("Two.", "B"), ("Three.", "C"), ("Four.", "D")):
        notes = await player.play("plan_story", happened=note, now=scene)
    assert "Two. / Three. / Four." in notes
    assert "Act 9. / Act 10. / Act 11." in notes


async def test_a_hero_is_told_how_the_first_scene_begins(player: Player) -> None:
    player.code = code_in(await player.call("start_campaign", name="No Rings at Pennyford"))
    assert "begins the first scene" in await player.play("add_character", name="Pim")
