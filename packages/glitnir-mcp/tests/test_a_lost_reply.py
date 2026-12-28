"""The server stops after a call is saved and before its reply is sent. The assistant makes the
call again, and it must not count twice."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp import Client, MCPError

from tests.conftest import BROM, Player
from tests.test_server import running

# As main, but once the file "stop" is there, the process is gone right after the next save, as when
# the machine loses power or the system kills it.
_STOPS = """
import os, pathlib, sys
from glitnir_mcp.cli import main
from glitnir_mcp.store import Store
stop = pathlib.Path(sys.argv[sys.argv.index("--data-dir") + 1]) / "stop"
save = Store.save
def save_and_stop(self, *args, **kwargs):
    saved = save(self, *args, **kwargs)
    if stop.exists():
        stop.unlink()
        os._exit(9)
    return saved
Store.save = save_and_stop
main()
"""


def _kept(data: Path) -> tuple[int, dict[str, Any], str | None]:
    with closing(sqlite3.connect(data / "campaigns.db")) as db:
        version, state, unanswered = db.execute(
            "SELECT version, state, unanswered FROM campaigns"
        ).fetchone()
    return version, json.loads(state), unanswered


async def _stopped_in(data: Path, code: str, tool: str, call: dict[str, Any]) -> None:
    """Make a call whose reply never comes."""
    (data / "stop").touch()
    with (
        running(data, run=_STOPS) as url,
        pytest.raises((httpx2.HTTPError, MCPError, ExceptionGroup)),
    ):
        async with Client(url) as app:
            await app.call_tool(tool, {"campaign": code} | call)
    assert not (data / "stop").exists(), "the server didn't stop where it should"


@pytest.mark.parametrize(
    ("tool", "call", "in_a_fight"),
    [
        (
            "fight_action",
            {"action": "attack", "targets": ["Ogre"], "weapon": "javelin"},
            True,
        ),
        ("change_inventory", {"character": "Brom", "gold": 50}, False),
        ("cast_or_use", {"character": "Brom", "item": "potion of healing"}, False),
    ],
)
async def test_a_call_made_again_after_its_reply_was_lost_counts_once(
    tmp_path: Path, tool: str, call: dict[str, Any], in_a_fight: bool
) -> None:
    with running(tmp_path) as url:
        async with Client(url) as app:
            player = Player(app)
            await player.begin(BROM)
            if in_a_fight:
                await player.play(
                    "start_fight", monsters=["ogre"], map="open-field", surprised="foes"
                )
            else:
                await player.play("change_hp", character="Brom", kind="damage", amount="20")
    before, _, unanswered = _kept(tmp_path)
    assert unanswered is None
    await _stopped_in(tmp_path, player.code, tool, call)
    version, state, _ = _kept(tmp_path)
    assert version == before + 1

    with running(tmp_path) as url:
        async with Client(url) as app:
            again = Player(app)
            again.code = player.code
            # The assistant sends another call with it, before it can read that the first one counts.
            for told in await asyncio.gather(
                again.denied("get_campaign"), again.denied(tool, **call)
            ):
                assert "That call counts, so don't make it again" in told
                assert tool in told
            assert tool in await again.denied(tool, **call)
            assert _kept(tmp_path)[:2] == (version, state)
            # Then the game goes on.
            await asyncio.sleep(1.2)
            await again.play("get_campaign")
            await again.play(tool, **call)
    _, state_now, unanswered = _kept(tmp_path)
    assert state_now != state
    assert unanswered is None


async def test_another_campaigns_calls_dont_use_up_the_news_of_a_lost_reply(tmp_path: Path) -> None:
    with running(tmp_path) as url:
        async with Client(url) as app:
            player = Player(app)
            await player.begin(BROM)
    call = {"character": "Brom", "gold": 50}
    await _stopped_in(tmp_path, player.code, "change_inventory", call)
    _, state, unanswered = _kept(tmp_path)
    assert unanswered is not None
    # Another campaign's calls know nothing of it.
    with running(tmp_path) as url:
        async with Client(url) as app:
            await Player(app).begin(BROM)
    with closing(sqlite3.connect(tmp_path / "campaigns.db")) as db:
        row = db.execute("SELECT state, unanswered FROM campaigns ORDER BY rowid").fetchone()
    assert (json.loads(row[0]), row[1]) == (state, unanswered)


async def test_an_ordinary_restart_loses_no_reply(tmp_path: Path) -> None:
    with running(tmp_path) as url:
        async with Client(url) as app:
            player = Player(app)
            await player.begin(BROM)
            await player.play("change_inventory", character="Brom", gold=50)
    with running(tmp_path) as url:
        async with Client(url) as app:
            again = Player(app)
            again.code = player.code
            await again.play("change_inventory", character="Brom", gold=50)


async def test_a_lost_reply_is_old_news_once_an_older_server_played_on(tmp_path: Path) -> None:
    with running(tmp_path) as url:
        async with Client(url) as app:
            player = Player(app)
            await player.begin(BROM)
    call = {"character": "Brom", "gold": 50}
    await _stopped_in(tmp_path, player.code, "change_inventory", call)
    # What a save of a server without marks does.
    with closing(sqlite3.connect(tmp_path / "campaigns.db")) as db, db:
        db.execute("UPDATE campaigns SET version = version + 1")
    with running(tmp_path) as url:
        async with Client(url) as app:
            again = Player(app)
            again.code = player.code
            await again.play("change_inventory", **call)
