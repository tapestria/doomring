"""A fight goes on from memory, and nobody can tell: a fight's record is enough without it."""

from __future__ import annotations

import asyncio
import pickle
import random
import re
import shutil
import sqlite3
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, get_args

import pytest
from dnd5e_engine.testing import registry

from glitnir_mcp import battle, kept, srd
from glitnir_mcp.campaign import Fight
from glitnir_mcp.kept import SHELF, Shelf
from glitnir_mcp.maps import MapName
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store
from tests.conftest import BROM, MIRA, Player, playing

Dice = Callable[[int], None]
SameFromMemory = Callable[..., Awaitable[str]]
# What is in memory as a call comes: the fight as the last one left it, nothing, or now and then
# nothing, after a restart, or an older copy, after another server on the same file played on.
Memory = Literal["the last", "nothing", "anything"]
WARDED = MIRA | {
    "class_levels": {"wizard": 9},
    "spells": [
        *("fire bolt", "shield", "counterspell", "fireball", "web", "haste", "hold person"),
        *("polymorph", "misty step", "summon dragon"),
    ],
}
ODO = MIRA | {
    "name": "Odo",
    "class_levels": {"cleric": 5},
    "subclass": "life",
    "background": "acolyte",
    "ability_scores": {"str": 10, "dex": 12, "con": 13, "int": 8, "wis": 15, "cha": 14},
    "equipment": ["mace"],
    "spells": ["spirit guardians", "healing word"],
    "choices": [],
}
# Two who give the fight a Reaction to ask about, and two who push and frighten.
KIT = BROM | {
    "name": "Kit",
    "class_levels": {"rogue": 5},
    "subclass": "thief",
    "equipment": ["shortbow", "shortsword"],
    "choices": [],
}
ROWAN = KIT | {"name": "Rowan", "class_levels": {"ranger": 15}, "subclass": "hunter"}
GRETA = KIT | {
    "name": "Greta",
    "class_levels": {"barbarian": 17},
    "subclass": "berserker",
    "equipment": ["greataxe"],
}
VEX = MIRA | {
    "name": "Vex",
    "class_levels": {"warlock": 5},
    "subclass": "fiend",
    "spells": ["eldritch blast", "hex", "fear"],
    "choices": ["repelling blast"],
}
# The undead run from Turn Undead, and beasts from death.
FOES = [
    *("ogre", "mage", "werewolf", "giant spider", "dire wolf", "young red dragon", "priest"),
    *("ghoul", "wight", "wolf"),
]


@pytest.fixture(autouse=True)
def _empty_shelf() -> None:
    SHELF.clear()


@pytest.fixture
def acted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every action the engine plays, also the ones played again."""
    played: list[str] = []
    act = battle.Battle.act

    async def counted(self: battle.Battle, command: battle.Command) -> None:
        played.append(command.intent.intent_type)
        await act(self, command)

    monkeypatch.setattr(battle.Battle, "act", counted)
    return played


def _any_call(
    rng: random.Random, heroes: list[str], foes: list[str], text: str
) -> tuple[str, dict[str, Any]]:
    """One thing a player could ask for after the reply ``text``, possible or not."""
    foe = [rng.choice([*foes, *foes, rng.choice(FOES)]).title()]
    friend = [rng.choice(heroes)]
    turn = re.search(r"(\w+)'s turn: has", text)
    cell = f"{rng.randrange(20)},{rng.randrange(12)}"
    blow = {"action": "attack", "targets": foe, "feature": "brutal strike"}
    blast = {"action": "cast_spell", "spell": "eldritch blast", "targets": foe}
    their_own: dict[str, list[dict[str, Any]]] = {
        "Kit": [{"action": "hide", "bonus_action": rng.random() < 0.5}] * 2,
        "Rowan": [{"action": "attack", "targets": foe}],
        "Greta": [
            *[blow | {"option": "forceful blow", "cell": cell}, blow | {"option": "forceful blow"}],
            *[blow | {"option": "hamstring blow"}, blow | {"option": "staggering and sundering"}],
            {"action": "attack", "targets": foe, "feature": "reckless attack"},
        ],
        "Vex": [blast, blast, blast | {"spare": foe}, blast | {"spell": "fear"}],
    }
    acts: list[dict[str, Any]] = [
        *[{"action": "end_turn"}] * 4,
        *[{"action": "attack", "targets": foe}] * 3,
        *[{"action": "move", "targets": foe}] * 2,
        {"action": "move", "cell": cell},
        {"action": rng.choice(["dodge", "dash", "hide", "stand_up", "escape_grapple"])},
        {"action": rng.choice(["grapple", "shove"]), "targets": foe},
        {"action": "help", "targets": rng.choice([foe, friend])},
        {"action": rng.choice(["no_reaction", "react"]), "character": friend[0]},
        {"action": "use_item", "item": "potion of healing", "targets": friend},
    ]
    if turn and turn[1] in their_own:
        acts += their_own[turn[1]] * 3
    else:
        acts += [
            {"action": "use_feature", "feature": rng.choice(["second-wind", "action-surge"])},
            {"action": "use_feature", "feature": "channel-divinity", "option": "turn undead"},
            {"action": "cast_spell", "spell": rng.choice(["spirit guardians", "healing word"])}
            | ({"targets": friend} if rng.random() < 0.5 else {}),
            {"action": "cast_spell", "spell": rng.choice(["haste", "misty step"])}
            | {"targets": friend},
            {"action": "cast_spell", "spell": "polymorph", "targets": friend, "form": "giant ape"},
            {"action": "cast_spell", "spell": "summon dragon"},
            *(
                {"action": "cast_spell", "spell": spell, "targets": foe, "preview": preview}
                for spell in ("fire bolt", "fireball", "web", "hold person")
                for preview in (False, rng.random() < 0.3)
            ),
        ]
    ruling = {"target": rng.choice([*foe, *friend]), "reason": "The roof comes down"}
    hurt = {"kind": "damage", "dice": "2d6", "damage_type": "bludgeoning"}
    others = [
        ("get_campaign", {}),
        ("make_ruling", ruling | hurt),
        ("make_ruling", ruling | {"kind": "condition", "condition": "prone"}),
    ]
    return rng.choice(others) if rng.random() < 0.15 else ("fight_action", rng.choice(acts))


async def _played(
    database: Path, code: str, heroes: list[str], seed: int, memory: Memory
) -> list[str]:
    """All a campaign says over one fight, and how it is saved after every call."""
    rng, luck, told = random.Random(seed), random.Random(seed), list[str]()
    older = [({}, 0)]
    async with playing(create_server(Store(database))) as player:

        async def call(tool: str, arguments: dict[str, Any]) -> str:
            if memory == "nothing" or (memory == "anything" and luck.random() < 0.1):
                SHELF.clear()
            elif memory == "anything" and luck.random() < 0.4:
                fights, SHELF._size = luck.choice(older[-4:])
                SHELF._fights = OrderedDict(fights)
            result = await player.client.call_tool(tool, {"campaign": code} | arguments)
            older.append((dict(SHELF._fights), SHELF._size))
            text = str(result.content[0].text)
            assert "Something went wrong" not in text
            told.append(text)
            told.append(Store(database).load(code).campaign.model_dump_json())
            return text

        foes = rng.sample(FOES, rng.choice([2, 3]))
        start = {
            "monsters": foes,
            "distance_ft": rng.choice([5, 30]),
            "map": rng.choice(get_args(MapName)),
            "allies": rng.choice([[], [], ["guard"]]),
        }
        text = await call("start_fight", start)
        for _ in range(45):
            if "WAITS FOR A PLAYER" in text:
                await call("fight_action", {"action": "end_turn"})
                await call("get_campaign", {})
                answer = rng.choice(["react", "react", "no_reaction"])
                text = await call("fight_action", {"action": answer})
            elif "The fight is over" in text:
                break
            else:
                text = await call(*_any_call(rng, heroes, foes, text))
        await call("end_fight", {})
    assert not registry
    return told


@pytest.fixture
def same_from_memory(
    player: Player, database: Path, tmp_path: Path, dice: Dice, acted: list[str]
) -> SameFromMemory:
    """Plays one random fight three times, with other things in memory each time. All it said."""

    async def play(seed: int, *party: dict[str, Any]) -> str:
        await player.begin(*party)
        heroes = [hero["name"] for hero in party]
        with closing(sqlite3.connect(database)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        other, third = tmp_path / "other.db", tmp_path / "third.db"
        shutil.copy(database, other)
        shutil.copy(database, third)
        dice(seed)
        acted.clear()
        from_memory = await _played(database, player.code, heroes, seed, "the last")
        spared, _ = len(acted), acted.clear()
        assert await _played(other, player.code, heroes, seed, "nothing") == from_memory
        assert spared < len(acted) / 2
        assert await _played(third, player.code, heroes, seed, "anything") == from_memory
        return "\n".join(from_memory)

    return play


@pytest.mark.parametrize("seed", range(8))
async def test_a_random_fight_goes_on_as_if_played_from_its_start(
    same_from_memory: SameFromMemory, seed: int
) -> None:
    await same_from_memory(seed, BROM | {"class_levels": {"fighter": 9}}, WARDED, ODO)


@pytest.mark.parametrize(
    ("party", "seeds", "happens"),
    [
        (
            [KIT, GRETA],
            [7, 32, 42],
            {
                "can take a Reaction, Uncanny Dodge",
                "reacts: Uncanny Dodge.",
                "hits (Brutal Strike: Advantage given up)",
                "is pushed 15 ft",
                "Speed is 15 ft less until Greta's next turn",
                "Disadvantage on its next saving throw",
            },
        ),
        (
            [ROWAN, VEX],
            [1, 6],
            {
                "can take a Reaction, Superior Hunter's Defense",
                "reacts: Superior Hunter's Defense.",
                "is pushed 10 ft",
                "is now frightened",
            },
        ),
    ],
)
async def test_so_does_one_with_these_in_it(
    same_from_memory: SameFromMemory,
    party: list[dict[str, Any]],
    seeds: list[int],
    happens: set[str],
) -> None:
    told = "\n".join([await same_from_memory(seed, *party) for seed in seeds])
    assert {what for what in happens if what in told} == happens


async def test_an_action_plays_only_itself(player: Player, dice: Dice, acted: list[str]) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    for _ in range(4):
        await player.play("fight_action", action="end_turn")
        await player.play("get_campaign")
        await player.denied("fight_action", action="attack", targets=["Nobody"])
    assert acted == ["pass"] * 4


async def test_an_answer_plays_only_the_action_it_belongs_to(
    player: Player, dice: Dice, acted: list[str]
) -> None:
    dice(1)
    await player.begin(WARDED)
    text = await player.play(
        "start_fight", monsters=["wolf", "wolf"], distance_ft=5, map="open-field"
    )
    answers = 0
    while "The fight is over" not in text:
        acted.clear()
        if "WAITS FOR A PLAYER" not in text:
            text = await player.play("fight_action", action="end_turn")
            assert acted == ["pass"]
            continue
        text = await player.play("fight_action", action="react")
        answers += 1
        assert acted in ([], ["pass"] * 2)  # to see the question, and to go on from it
    assert answers


async def test_calls_at_once_each_play_on_what_was_saved(player: Player, dice: Dice) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    ended = [player.play("fight_action", action="end_turn") for _ in range(4)]
    await asyncio.gather(*ended, player.play("save_npc", name="Tomas", stat_block="guard"))
    from_memory = await player.play("get_campaign")
    SHELF.clear()
    assert await player.play("get_campaign") == from_memory


async def test_an_older_database_is_not_played_on_from_the_newer_fight(
    player: Player, database: Path, dice: Dice
) -> None:
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    before = await player.play("get_campaign")
    with closing(sqlite3.connect(database)) as db, closing(sqlite3.connect(":memory:")) as copy:
        db.backup(copy)
        await player.play("fight_action", action="end_turn")
        copy.backup(db)
    assert await player.play("get_campaign") == before
    from_memory = await player.play("fight_action", action="dodge")
    shown = await player.play("get_campaign")
    SHELF.clear()
    assert await player.play("get_campaign") == shown
    assert "Dodge" in from_memory


async def test_homebrew_that_is_not_in_the_fight_changes_nothing(
    player: Player, dice: Dice, acted: list[str]
) -> None:
    """An account may have hundreds, from all its campaigns."""
    dice(4)
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    for _ in range(3):
        await player.play("fight_action", action="end_turn")
    wolf = {"name": "Frost Wolf", "based_on": "wolf", "description": "A wolf of rime."}
    await player.play("create_monster", **wolf)
    acted.clear()
    await player.play("fight_action", action="end_turn")
    assert acted == ["pass"]


async def test_a_fight_that_is_over_leaves_the_memory(player: Player) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    assert SHELF._fights
    await player.play("end_fight")
    assert not SHELF._fights


@pytest.mark.parametrize("call", ["fight_action", "get_campaign"])
async def test_a_fight_that_nobody_comes_back_to_leaves_the_memory(
    player: Player, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    codes = []
    for hour in (0, 5, 10):
        monkeypatch.setattr(kept, "monotonic", lambda now=hour * 3600: now)
        if hour < 10:
            await player.begin(BROM)
            codes.append(player.code)
            await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
        else:
            await player.play(call, **({"action": "end_turn"} if call == "fight_action" else {}))
    assert len(SHELF._fights) == 1
    # It goes on all the same.
    player.code = codes[0]
    assert "Brom's turn" in await player.play("fight_action", action="end_turn")


async def test_so_does_one_whose_campaign_is_deleted(player: Player, database: Path) -> None:
    await player.begin(BROM)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    await player.play("fight_action", action="end_turn")
    assert SHELF._fights
    Store(database).delete(player.code)
    assert not SHELF._fights
    assert SHELF._size == 0


async def test_a_reply_does_not_ask_the_engine_for_each_creature(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How the fight stands takes the engine longer to put together than most actions."""
    asked: list[int] = []
    look = battle.get_live
    monkeypatch.setattr(battle, "get_live", lambda handle: asked.append(1) or look(handle))
    await player.begin(BROM)
    counts = []
    for foes in (1, 12):
        await player.play("start_fight", monsters=["shrieker fungus"] * foes, map="arena")
        text = await player.play("fight_action", action="no_reaction")
        while "Brom's turn" not in text:
            text = await player.play("fight_action", action="end_turn")
        asked.clear()
        await player.play("fight_action", action="move", cell="3,3")
        counts.append(len(asked))
        await player.play("end_fight")
    assert counts[0] == counts[1] < 10


@pytest.mark.parametrize(
    "error", [pickle.PicklingError, TypeError, AttributeError, RecursionError, ValueError]
)
@pytest.mark.parametrize("broken", ["freeze_combat", "thaw_combat"])
async def test_a_fight_that_cannot_be_kept_is_played_from_its_start(
    player: Player,
    dice: Dice,
    acted: list[str],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    error: type[Exception],
) -> None:
    def fails(*_: object, **__: object) -> None:
        raise error("no")

    dice(4)
    await player.begin(BROM)
    monkeypatch.setattr(battle, broken, fails)
    await player.play("start_fight", monsters=["ogre"], distance_ft=60, map="open-field")
    for turn in range(1, 4):
        acted.clear()
        text = await player.play("fight_action", action="end_turn")
        assert "Brom's turn" in text
        assert acted == ["pass"] * turn
    assert not registry


def test_the_fights_in_memory_have_a_size_together() -> None:
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "foes": [], "scene": {"width": 5, "height": 5}}
    )
    noise = random.Random(1).randbytes(1000)
    small = Shelf(most_bytes=3500)
    for seed in range(20):
        small.keep(fight.model_copy(update={"seed": seed}), 0, 0, noise)
        small.find(fight.model_copy(update={"seed": 0}))
    left = [n for n in range(20) if small.find(fight.model_copy(update={"seed": n}))]
    assert left == [0, 18, 19]  # the ones last used
    small.keep(fight.model_copy(update={"seed": 19}), 0, 0, noise)
    assert small._size == sum(len(kept.packed) for kept in small._fights.values()) <= 3500


def test_a_change_to_homebrew_in_the_fight_has_it_played_from_its_start() -> None:
    """The engine reads homebrew while it plays, and a fight's record only names it."""
    foe = {"entity_id": "mon:1", "entity_type": "Monster", "name": "", "initiative": 1}
    foe |= {"hp_current": 9, "hp_max": 9, "zone_id": "", "monster_template_slug": "frost-wolf"}
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "scene": {"width": 5, "height": 5}} | {"foes": [foe]}
    )
    wolf = srd.lookup("monsters", "wolf").model_copy(update={"slug": "frost-wolf"})
    other = wolf.model_copy(update={"slug": "ash-wolf"})
    shelf = Shelf()
    try:
        srd.use_monsters([wolf])
        shelf.keep(fight, 0, 0, b"")
        srd.use_monsters([wolf, other])
        assert shelf.find(fight)
        srd.use_monsters([wolf.model_copy(update={"ac": 30}), other])
        assert shelf.find(fight) is None
    finally:
        srd.use_monsters([])


def test_only_a_copy_of_the_same_past_is_found() -> None:
    fight = Fight.model_validate(
        {"rules": "", "seed": 0, "party": [], "foes": [], "scene": {"width": 5, "height": 5}}
        | {"reactions": [True]}
    )
    shelf = Shelf()
    shelf.keep(fight, 0, 1, b"")
    assert shelf.find(fight.model_copy(update={"reactions": [True, False]}))
    for other in ({"reactions": [False]}, {"reactions": []}, {"rules": "newer"}, {"seed": 1}):
        assert shelf.find(fight.model_copy(update=other)) is None
