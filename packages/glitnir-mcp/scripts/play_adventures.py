"""Plays the ready adventures many times through, to see how hard their fights are.

Run it after a change to a story's foes or to the ready heroes:

    uv run python scripts/play_adventures.py --parties 1 2 3 4 --evenings 100

The players are simple. They attack the nearest foe, heal when hurt, never talk and never flee,
and take a Short Rest after each fight. Up to three heroes have the story's helper beside them. A
story is too hard if they finish it on fewer than 4 evenings of 5. A light one is also too hard
if a hero dies on more than 1 evening of 20.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import tempfile
from pathlib import Path
from typing import Any

from mcp import Client

from glitnir_mcp import adventures
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store

_HEROES = ["Hild Stonehand", "Pim Larkfoot", "Oda Quill", "Ilven Farrow"]
# A fight that takes more actions than this goes nowhere.
_MOST_ACTIONS = 250


class _Evening:
    def __init__(self, client: Client, story: adventures.Adventure) -> None:
        self.client = client
        self.story = story
        self.code = ""

    async def call(self, tool: str, **arguments: Any) -> tuple[str, bool]:
        if self.code:
            arguments["campaign"] = self.code
        result = await self.client.call_tool(tool, arguments)
        return result.content[0].text, bool(result.is_error)  # type: ignore[union-attr]

    async def play(self, party: list[str]) -> tuple[int, list[int]]:
        """How many of the story's fights the party won before it lost one, and how many heroes
        died in each fight it came to. Who dies is brought back, as the story says."""
        text, _ = await self.call("start_campaign", name=self.story.title)
        self.code = re.findall(r"code is (\S+)", text)[0]
        for name in party:
            text, refused = await self.call("add_character", name=name)
            assert not refused, text
        won, deaths = 0, []
        for scene in self.story.scenes:
            notes, refused = await self.call("plan_story", now=scene.name)
            assert not refused, notes
            if not scene.fights:
                continue
            row = re.search(r'map "(.+?)", monsters \[(.+?)\](?: and allies \["(.+?)"\])?', notes)
            assert row, notes
            fight = {"map": row[1], "monsters": re.findall(r'"(.+?)"', row[2])}
            text, refused = await self.call(
                "start_fight", **fight, allies=[row[3]] if row[3] else []
            )
            if refused and row[3]:
                # The helper has fallen in the fight before.
                text, refused = await self.call("start_fight", **fight)
            assert not refused, text
            await self.fight(text)
            sheet, _ = await self.call("get_campaign")
            lines = {
                name: re.findall(rf"^{name}: [^\n]*", sheet, re.MULTILINE)[0] for name in party
            }
            dead = [n for n in party if re.search(r"(?i:dead)", lines[n])]
            up = [n for n in party if n not in dead and not re.search(r"\b0/\d+ HP", lines[n])]
            deaths.append(len(dead))
            if not up:
                break
            won += 1
            for name in dead:
                text, refused = await self.call(
                    "make_ruling",
                    kind="revive",
                    target=name,
                    reason="Nobody dies for good in this story.",
                )
                assert not refused, text
            for name in party:
                if name not in up and name not in dead:
                    await self.call("change_hp", character=name, kind="healing", amount="1")
            await self.call("take_rest", kind="short", hit_dice=dict.fromkeys(party, 1))
        return won, deaths

    async def fight(self, text: str) -> None:
        for _ in range(_MOST_ACTIONS):
            if "Dice seed" in text:
                return
            turns = re.findall(r"Round \d+, (.+?)'s turn: has (.*)", text)
            if not turns:
                reply, refused = await self.call("fight_action", action="react")
                if refused:
                    reply, refused = await self.call("fight_action", action="no_reaction")
                assert not refused, text
                text = reply
                continue
            who, has = turns[-1]
            for action in _choices(text, who, has):
                reply, refused = await self.call("fight_action", character=who, **action)
                if not refused:
                    text = reply
                    break
            else:
                raise AssertionError(f"{who} can do nothing:\n{text}")
        await self.call("end_fight")


def _choices(text: str, who: str, has: str) -> list[dict[str, Any]]:
    """What this hero would try, the best first. The server refuses what can't be done."""
    foes = sorted(
        (int(far or 5), name)
        for name, state, far in re.findall(
            r"^- (.+?) \([a-z]\): ([^\n]*?)(?:, (\d+) ft away)[^\n]*$", text, re.MULTILINE
        )
        if "dead" not in state
    )
    tries: list[dict[str, Any]] = []
    down = [n for n in _HEROES if n != who and re.search(rf"^- {n} \(\w\): 0/", text, re.MULTILINE)]
    hp = re.search(rf"^- {who} \(\w\): (\d+)/(\d+)", text, re.MULTILINE)
    hurt = hp is not None and int(hp[1]) * 2 <= int(hp[2])
    if who == "Oda Quill" and down:
        word = {"action": "cast_spell", "spell": "healing word", "bonus_action": True}
        tries.append(word | {"targets": [down[0]]})
    if hurt and who == "Hild Stonehand":
        tries.append({"action": "use_feature", "feature": "second-wind"})
    elif hurt:
        tries.append({"action": "use_item", "item": "potion of healing", "bonus_action": True})
    far = foes[0][0] if foes else 0
    for _, foe in foes[:2]:
        tries += [one | {"targets": [foe]} for one in _attacks(who, far)]
    spellcaster = who in ("Oda Quill", "Ilven Farrow")
    if foes and " ft of movement" in has and not (spellcaster and far < 30):
        tries.append({"action": "move", "targets": [foes[0][1]]})
    if who == "Hild Stonehand" and foes:
        tries.append({"action": "attack", "weapon": "handaxe", "targets": [foes[0][1]]})
    return [*tries, {"action": "end_turn"}]


def _attacks(who: str, far: int) -> list[dict[str, Any]]:
    def cast(spell: str) -> dict[str, Any]:
        return {"action": "cast_spell", "spell": spell}

    def swing(weapon: str) -> dict[str, Any]:
        return {"action": "attack", "weapon": weapon}

    match who:
        case "Hild Stonehand":
            return [swing("longsword")]
        case "Pim Larkfoot":
            return [swing("shortbow" if far > 5 else "shortsword")]
        case "Oda Quill":
            near = [swing("mace")] if far <= 5 else [cast("guiding bolt")]
            return [*near, cast("sacred flame")]
        case _:
            return [cast("magic missile"), cast("fire bolt")]


async def _measure(slug: str, party_size: int, evenings: int, folder: Path) -> str:
    story = adventures.every()[slug]
    fights = sum(1 for s in story.scenes if s.fights)
    won, deaths = [], []
    async with Client(create_server(Store(folder / f"{slug}-{party_size}.db"))) as client:
        for number in range(evenings):
            party = [_HEROES[(number + i) % 4] for i in range(party_size)]
            fights_won, died = await _Evening(client, story).play(party)
            won.append(fights_won)
            deaths.append(died)
    each = [sum(w > scene for w in won) for scene in range(fights)]
    return (
        f"{story.title}, {party_size} heroes of level {story.level}: finished "
        f"{sum(w == fights for w in won)}/{evenings}, won by fight {each}, "
        f"evenings on which a hero died {sum(map(any, deaths))}/{evenings}, by fight "
        f"{[sum(len(d) > fight and d[fight] > 0 for d in deaths) for fight in range(fights)]}"
    )


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0] if __doc__ else None)
    parser.add_argument(
        "--parties", type=int, nargs="+", default=[1, 2, 3, 4], choices=[1, 2, 3, 4]
    )
    parser.add_argument("--evenings", type=int, default=100)
    parser.add_argument("--story", choices=list(adventures.every()), nargs="+")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        for slug in args.story or adventures.every():
            for size in args.parties:
                print(await _measure(slug, size, args.evenings, Path(folder)), flush=True)


if __name__ == "__main__":
    asyncio.run(_main())
