"""Pictures of the built-in maps, which the page of a fight shows as the ground."""

from __future__ import annotations

import re
import sqlite3
import struct
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from typing import Any, get_args

import httpx2
import pytest

from glitnir_mcp import fights, pictures
from glitnir_mcp.maps import MapName, battle_map
from glitnir_mcp.pages import PATH
from tests.map_service import map_file
from tests.page_server import CLIENT_ID, Watched, page_server, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import Glitnir, _cli, _free_port, _sign_in_service
from tests.test_pages import WREN, drawing, letters, lines_of

Dice = Callable[[int], None]
_POLICY = "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I4s", len(data), kind) + data + struct.pack(">I", zlib.crc32(kind + data))


def png(wide: int, high: int, gray: int = 90) -> bytes:
    header = struct.pack(">IIBBBBB", wide, high, 8, 0, 0, 0, 0)
    rows = (b"\0" + bytes([gray]) * wide) * high
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows))
        + _chunk(b"IEND", b"")
    )


def webp(kind: bytes, wide: int, high: int, flags: int = 0) -> bytes:
    """As much of a WebP file as tells its size, in each of the three forms."""
    if kind == b"VP8 ":
        data = b"\0\0\0\x9d\x01\x2a" + struct.pack("<HH", wide, high)
    elif kind == b"VP8L":
        data = b"\x2f" + struct.pack("<I", wide - 1 | high - 1 << 14)
    else:
        data = bytes([flags, 0, 0, 0])
        data += (wide - 1).to_bytes(3, "little") + (high - 1).to_bytes(3, "little")
    body = b"WEBP" + kind + struct.pack("<I", len(data)) + data.ljust(12, b"\0")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def size(name: MapName, side: int = 2) -> tuple[int, int]:
    scene = battle_map(name, distance_ft=30).scene
    return side * scene.width, side * scene.height


def folder(at: Path, files: dict[str, bytes]) -> Path:
    at.mkdir()
    for name, content in files.items():
        (at / name).parent.mkdir(exist_ok=True)
        (at / name).write_bytes(content)
    return at


def address(name: str, content: bytes, suffix: str = "png") -> str:
    return f"{PATH}map/{name}.{sha256(content).hexdigest()[:16]}.{suffix}"


# A picture of every built-in map but the crypt.
_PICTURES: dict[str, bytes] = {
    f"{name}.png": png(*size(name)) for name in get_args(MapName) if name != "crypt"
}


def image_of(page: str) -> str | None:
    """The address of the picture of the ground."""
    found = (image.get("href", "") for image in drawing(page).iter("image"))
    return next((where for where in found if where.startswith(f"{PATH}map/")), None)


def unstamped(page: str) -> str:
    return re.sub(r'data-seen="[^"]*"', "", page)


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def grounds(tmp_path_factory: pytest.TempPathFactory) -> pictures.Pictures:
    return pictures.load(folder(tmp_path_factory.mktemp("art") / "maps", _PICTURES))


@pytest.fixture
def site(database: Path, service: SignInService, grounds: pictures.Pictures) -> Iterator[str]:
    with page_server(database, service, grounds=grounds) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    async with watching(site, database, service) as watched:
        yield watched


@pytest.mark.parametrize("name", [n for n in get_args(MapName) if n != "crypt"])
async def test_a_fight_on_a_map_with_a_picture_shows_it(
    watched: Watched, dice: Dice, name: MapName
) -> None:
    dice(3)
    await watched.start(monsters=["zombie", "ogre"], map=name, surprised="foes")
    page = await watched.page()
    assert image_of(page) == address(name, _PICTURES[f"{name}.png"])
    assert "A" in letters(page)
    # The drawn ground is gone: the picture has it. Only the shade out of sight is still drawn.
    assert set(re.findall(r"url\(#(\w+)\)", page)) <= {"part", "unseen"}


@pytest.mark.parametrize(
    ("name", "words"),
    [
        ("dungeon-rooms", ["Wall", "Low cover, can be crossed"]),
        ("swamp", ["Trees or rocks", "Slow ground, double movement"]),
        ("gorge-bridge", ["Chasm, nobody can enter", "A drop, crossed by steps alone"]),
        ("red-canyon", ["Trees or rocks", "Chasm, nobody can enter"]),
        ("deep-gate", ["Wall", "Chasm, nobody can enter"]),
        ("castle-courtyard", ["Steps, the arrow points up", "Feet above or below the ground"]),
        ("oasis-camp", ["Palm, tent, rock or statue", "Slow ground, double movement"]),
        ("bazaar-street", ["Statue, fountain or palm", "A drop, crossed by steps alone"]),
        ("mushroom-market", ["Rock or giant mushroom", "Low cover, can be crossed"]),
    ],
)
async def test_the_legend_tells_the_marks_over_a_picture(
    watched: Watched, dice: Dice, name: str, words: list[str]
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map=name)
    page = await watched.page()
    assert [word for word in words if f"</svg>{word}</li>" not in page] == []


def hatched(svg: str) -> set[str]:
    """The squares that have a stroke of a wall's hatch in them."""
    strokes = re.findall(r"M(\d+) (\d+)l(\d+) -\3(?!\d)", svg)
    return {f"{(int(x) + int(n) // 2) // 40},{(int(y) - int(n) // 2) // 40}" for x, y, n in strokes}


@pytest.mark.parametrize("name", ["dungeon-rooms", "swamp"])
async def test_what_blocks_is_hatched_over_a_picture(
    watched: Watched, dice: Dice, name: MapName
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map=name)
    page = await watched.page()
    drawn, legend = page.split("</svg>", 1)
    assert hatched(drawn) == set(battle_map(name, distance_ft=30).scene.blocked_cells)
    # The legend's mark for it has the same.
    assert hatched(legend) == {"0,0"}


async def test_a_spell_lies_over_the_picture(watched: Watched, dice: Dice) -> None:
    dice(3)
    text = await watched.start(
        WREN, monsters=["commoner"], map="forest-road", distance_ft=60, surprised="foes"
    )
    where = re.search(r"- Commoner 1.*? at (\d+,\d+)", text)
    assert where, text
    await watched.player.play("fight_action", action="cast_spell", spell="entangle", cell=where[1])
    page = await watched.page()
    assert lines_of(page, "Entangle of Wren")
    assert page.index("<image ") < page.index('stroke="#7b3fb5"')


async def test_the_picture_is_for_anybody_and_is_kept(watched: Watched, site: str) -> None:
    await watched.start(monsters=["zombie"], map="tavern")
    answer = await watched.get()
    assert answer.headers["content-security-policy"].startswith(_POLICY)
    assert answer.headers["content-security-policy"].endswith("; img-src 'self'")
    where = image_of(answer.text)
    async with httpx2.AsyncClient() as anybody:
        picture = await anybody.get(f"{site}{where}")
        assert (picture.status_code, picture.content) == (200, _PICTURES["tavern.png"])
        assert picture.headers["content-type"] == "image/png"
        assert picture.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert picture.headers["x-content-type-options"] == "nosniff"
        etag = picture.headers["etag"]
        assert etag == f'"{sha256(picture.content).hexdigest()}"'
        for tag in (etag, f"W/{etag}"):
            again = await anybody.get(f"{site}{where}", headers={"if-none-match": tag})
            assert (again.status_code, again.content) == (304, b"")
        for other in ("tavern.png", "tavern.0000000000000000.png", "..%2Fcampaigns.db", ""):
            assert (await anybody.get(f"{site}{PATH}map/{other}")).status_code == 404
    # The open page asks again and is told that nothing is new: the picture isn't sent anew.
    seen = answer.headers["etag"]
    assert (await watched.get("/now", if_none_match=seen)).status_code == 304


async def test_the_page_is_as_it_was_where_there_is_no_picture(
    database: Path, service: SignInService, grounds: pictures.Pictures, dice: Dice
) -> None:
    """Also for a fight that began before the server had pictures."""
    dice(3)
    seen: dict[str, list[httpx2.Response]] = {}
    links: dict[str, str] = {}
    with page_server(database, service) as site:
        async with watching(site, database, service) as watched:
            for name in ("crypt", "tavern"):
                await watched.start(monsters=["zombie"], map=name)
                links[name] = watched.link
                seen[name] = [await watched.get()]
    with page_server(database, service, grounds=grounds):
        async with httpx2.AsyncClient() as anybody:
            for name, link in links.items():
                seen[name].append(await anybody.get(link))
    before, after = seen["crypt"]
    assert unstamped(after.text) == unstamped(before.text)
    # For the pictures of the creatures, also where no map has one.
    assert before.headers["content-security-policy"].endswith("; img-src 'self'")
    before, after = seen["tavern"]
    assert image_of(before.text) is None
    assert image_of(after.text) == address("tavern", _PICTURES["tavern.png"])
    # So that a page that was open asks for the new drawing.
    assert after.headers["etag"] != before.headers["etag"]


async def test_a_picture_under_another_name_makes_another_page(
    database: Path, service: SignInService, tmp_path: Path, dice: Dice
) -> None:
    """A picture that was saved as the wrong map's and then renamed: its bytes stay."""
    dice(3)
    assert size("forest-road") == size("river-crossing")
    content = png(*size("river-crossing"))
    wrong = pictures.load(folder(tmp_path / "wrong", {"forest-road.png": content}))
    right = pictures.load(folder(tmp_path / "right", {"river-crossing.png": content}))
    with page_server(database, service, grounds=wrong) as site:
        async with watching(site, database, service) as watched:
            await watched.start(monsters=["zombie"], map="river-crossing")
            before, link = await watched.get(), watched.link
    assert image_of(before.text) is None
    with page_server(database, service, grounds=right):
        async with httpx2.AsyncClient() as anybody:
            # As a page that was left open asks.
            seen = {"if-none-match": before.headers["etag"]}
            after = await anybody.get(f"{link}/now", headers=seen)
    assert after.status_code == 200
    assert address("river-crossing", content) in after.text


async def test_a_map_of_the_players_own_has_no_picture(
    watched: Watched, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def start(campaign: Any, **chosen: Any) -> str:
        return await played(campaign, **chosen | {"map_file": map_file()})

    played = fights.start
    monkeypatch.setattr(fights, "start", start)
    await watched.start(monsters=["zombie"], map="tavern")
    assert image_of(await watched.page()) is None


async def test_a_ground_that_the_library_no_longer_has_keeps_its_drawing(
    watched: Watched,
) -> None:
    await watched.start(monsters=["zombie"], map="tavern")
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        db.execute(
            "UPDATE campaigns SET version = version + 1, "
            "state = json_set(state, '$.fight.scene.difficult_terrain_cells', json(?))",
            ['["1,1"]'],
        )
    page = await watched.page()
    assert image_of(page) is None
    assert "Rubble, double movement" in page


# ── the server's start ───────────────────────────────────────────────────────


def test_the_command_serves_each_kind_of_picture(tmp_path: Path) -> None:
    files = {
        "tavern.webp": webp(b"VP8 ", *size("tavern")),
        "swamp.webp": webp(b"VP8L", *size("swamp")),
        "cave.webp": webp(b"VP8X", *size("cave")),
        "mine.png": png(*size("mine", 64)),
    }
    art = folder(tmp_path / "art", files | {"LICENSE.txt": b"ours", ".hidden.png": b""})
    port = _free_port()
    with _sign_in_service(f"http://127.0.0.1:{port}/mcp") as service:
        server = Glitnir(port, tmp_path, service)
        with server.running("--pages-client-id", CLIENT_ID, "--pictures", str(art)):
            site = service.audience.removesuffix("/mcp")
            for file, content in files.items():
                name, suffix = file.split(".")
                answer = httpx2.get(f"{site}{address(name, content, suffix)}")
                assert (answer.status_code, answer.content) == (200, content)
                assert answer.headers["content-type"] == f"image/{suffix}"


_WHOLE = png(*size("tavern"))
_WITH_MOOD = {"tavern.png": _WHOLE}
# With the chunk after the header that makes a PNG an animated one.
_ANIMATED = _WHOLE[:33] + _chunk(b"acTL", struct.pack(">II", 2, 0)) + _WHOLE[33:]


@pytest.mark.parametrize(
    ("files", "said"),
    [
        ({"tavern.png": _WHOLE[:-20]}, "tavern.png: not a whole PNG picture"),
        ({"tavern.png": _WHOLE[:45] + b"x" + _WHOLE[46:]}, "not a whole PNG picture"),
        ({"tavern.png": b"\xff\xd8\xff\xe0 a JPEG"}, "not a whole PNG picture"),
        ({"tavern.png": b""}, "not a whole PNG picture"),
        ({"tavern.webp": _WHOLE}, "tavern.webp: not a whole WEBP picture"),
        ({"tavern.webp": webp(b"VP8L", 32, 24)[:-2]}, "not a whole WEBP picture"),
        ({"tavern.webp": webp(b"VP8X", 32, 24, flags=2)}, "tavern.webp: an animation"),
        ({"tavern.png": _ANIMATED}, "tavern.png: an animation"),
        ({"tavern.png": png(33, 24)}, "33 x 24 pixels, but the map is 16 squares wide and 12"),
        ({"tavern.png": png(32, 36)}, "such as 1024 x 768."),
        ({"tavern.png": png(8, 6)}, "8 x 6 pixels, but the map"),
        ({"tavern.webp": webp(b"VP8L", 4112, 3084)}, "more than 4096 on a side"),
        ({"tavern.png": _WHOLE + bytes(4 * 1024 * 1024)}, "tavern.png: larger than 4 MB"),
        ({"taven.png": _WHOLE}, "taven.png: not the name of a built-in map"),
        ({"tavern.PNG": _WHOLE}, "tavern.PNG: not the name of a built-in map"),
        (
            {"tavern.png": _WHOLE, "tavern.webp": webp(b"VP8L", *size("tavern"))},
            "tavern has two pictures",
        ),
        ({"tavern.jpg": b"a JPEG"}, "no NAME.webp or NAME.png in the folder"),
        ({"moods/tavern.snow.png": _WHOLE}, "no NAME.webp or NAME.png in the folder"),
        (
            _WITH_MOOD | {"moods/tavern.png": _WHOLE},
            "tavern.png: not the name of a built-in map and",
        ),
        (_WITH_MOOD | {"moods/tavern.fog.png": _WHOLE}, "NAME.MOOD.png, such as gorge-bridge.snow"),
        (
            _WITH_MOOD | {"moods/taven.snow.png": _WHOLE},
            "taven.snow.png: not the name of a built-in",
        ),
        (_WITH_MOOD | {"moods/tavern.snow.png": png(33, 24)}, "tavern.snow.png: 33 x 24 pixels"),
        (None, "can't read the folder"),
    ],
)
def test_a_picture_that_cannot_be_used_stops_the_start(
    tmp_path: Path, files: dict[str, bytes] | None, said: str
) -> None:
    art = tmp_path / "art" if files is None else folder(tmp_path / "art", files)
    stopped = _cli(
        tmp_path,
        "--http",
        "--pages-client-id",
        CLIENT_ID,
        "--sign-in-issuer",
        "https://id.example.com",
        "--public-url",
        "https://rules.example.com/mcp",
        "--pictures",
        str(art),
    )
    assert stopped.returncode == 1, stopped.stderr
    assert "--pictures: " in stopped.stderr
    assert said in stopped.stderr
    assert "Traceback" not in stopped.stderr


def test_pictures_need_pages(tmp_path: Path) -> None:
    stopped = _cli(tmp_path, "--http", "--pictures", str(tmp_path))
    assert stopped.returncode == 2
    assert "--pictures needs --pages-client-id" in stopped.stderr
