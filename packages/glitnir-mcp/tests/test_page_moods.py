"""Built-in maps in another look on the page of a fight, as a ready adventure has them."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest

from glitnir_mcp import fights, pictures
from tests.conftest import BROM, code_in
from tests.map_service import map_file
from tests.page_server import Watched, page_server, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_pictures import address, folder, image_of, png, size

Dice = Callable[[int], None]
IN_SNOW = "No Light on Tarrow Pass"
_USUAL = {f"{name}.png": png(*size(name)) for name in ("gorge-bridge", "hilltop-ruin", "camp")}
_SNOW = {f"moods/{name}.snow.png": png(*size(name), gray=220) for name in ("gorge-bridge", "camp")}


def usual(name: str) -> str:
    return address(name, _USUAL[f"{name}.png"])


def snowy(name: str) -> str:
    return address(f"{name}.snow", _SNOW[f"moods/{name}.snow.png"])


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def grounds(tmp_path_factory: pytest.TempPathFactory) -> pictures.Pictures:
    return pictures.load(folder(tmp_path_factory.mktemp("art") / "maps", _USUAL | _SNOW))


@pytest.fixture
def site(database: Path, service: SignInService, grounds: pictures.Pictures) -> Iterator[str]:
    with page_server(database, service, grounds=grounds) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    async with watching(site, database, service) as watched:
        yield watched


async def begin(watched: Watched, title: str) -> None:
    """The ready adventure of this title, with one hero."""
    player = watched.player
    player.move_on()
    player.code = code_in(await player.call("start_campaign", name=title))
    await player.play("add_character", name="Hild")


async def test_an_adventure_shows_its_map_in_its_look(
    watched: Watched, site: str, dice: Dice
) -> None:
    dice(3)
    await begin(watched, IN_SNOW)
    await watched.fight(monsters=["zombie"], map="gorge-bridge")
    page = await watched.page()
    assert image_of(page) == snowy("gorge-bridge")
    assert "Whatever has no mark is only decoration. So are light and weather." in page
    # Nothing else of the story is there.
    assert not [word for word in ("Nettle", "Long Drop", "lanterns") if word in page]
    async with httpx2.AsyncClient() as anybody:
        picture = await anybody.get(f"{site}{image_of(page)}")
    assert (picture.status_code, picture.content) == (200, _SNOW["moods/gorge-bridge.snow.png"])


@pytest.mark.parametrize(
    ("title", "name"),
    [
        # A map that the adventure has in no other look, and one that has no picture in it.
        (IN_SNOW, "camp"),
        (IN_SNOW, "hilltop-ruin"),
        ("No Rings at Pennyford", "gorge-bridge"),
        ("A story of our own", "gorge-bridge"),
    ],
)
async def test_every_other_map_looks_as_usual(
    watched: Watched, dice: Dice, title: str, name: str
) -> None:
    dice(3)
    if title == "A story of our own":
        await watched.start(BROM, monsters=["zombie"], map=name)
    else:
        await begin(watched, title)
        await watched.fight(monsters=["zombie"], map=name)
    assert image_of(await watched.page()) == usual(name)


async def test_a_map_of_the_players_own_has_no_look(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def start(campaign: Any, **chosen: Any) -> str:
        return await played(campaign, **chosen | {"map_file": map_file()})

    played = fights.start
    monkeypatch.setattr(fights, "start", start)
    await begin(watched, IN_SNOW)
    await watched.fight(monsters=["zombie"], map="gorge-bridge")
    assert image_of(await watched.page()) is None


async def test_a_fight_keeps_its_look_and_the_next_act_has_none(
    database: Path, service: SignInService, grounds: pictures.Pictures, dice: Dice
) -> None:
    dice(3)
    with page_server(database, service, grounds=grounds) as site:
        async with watching(site, database, service) as watched:
            await begin(watched, IN_SNOW)
            await watched.fight(monsters=["zombie"], map="gorge-bridge")
            await watched.player.play("plan_story", act_ends="The fire burns again.")
            assert image_of(await watched.page()) == snowy("gorge-bridge")
            link, code, account = watched.link, watched.player.code, watched.player.account
    with page_server(database, service, grounds=grounds) as site:
        async with watching(site, database, service) as watched:
            watched.link, watched.player.code = link, code
            watched.player.use(account)
            assert image_of(await watched.page()) == snowy("gorge-bridge")
            await watched.player.play("end_fight")
            await watched.fight(monsters=["zombie"], map="gorge-bridge")
            assert image_of(await watched.page()) == usual("gorge-bridge")


async def test_a_fight_from_before_there_were_looks_opens(watched: Watched, dice: Dice) -> None:
    dice(3)
    await begin(watched, IN_SNOW)
    await watched.fight(monsters=["zombie"], map="gorge-bridge")
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute(
            "UPDATE campaigns SET version = version + 1, state = json_remove(state, '$.fight.look')"
        )
    assert image_of(await watched.page()) == usual("gorge-bridge")
