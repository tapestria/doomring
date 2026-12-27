"""The tokens of the creatures and the marks over a map's picture, as the page of a fight has
them."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

import httpx2
import pytest

from glitnir_mcp import likeness, pages, pictures, tokens
from glitnir_mcp.pages import PATH
from tests.conftest import BROM, MIRA
from tests.page_server import Watched, page_server, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_pages import WREN, drawing
from tests.test_pictures import folder, png, size

Dice = Callable[[int], None]
_OURS, _THEIRS = (31, 95, 191), (179, 38, 30)


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def grounds(tmp_path_factory: pytest.TempPathFactory) -> pictures.Pictures:
    art = {f"{name}.png": png(*size(name)) for name in ("dungeon-rooms", "swamp")}
    return pictures.load(folder(tmp_path_factory.mktemp("art") / "maps", art))


@pytest.fixture
def site(database: Path, service: SignInService, grounds: pictures.Pictures) -> Iterator[str]:
    with page_server(database, service, grounds=grounds) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    async with watching(site, database, service) as watched:
        yield watched


def of(slug: str) -> str:
    token = likeness.of_monster(slug)
    assert token
    return token


def token_of(page: str, letter: str) -> ElementTree.Element:
    """The token with this letter on the map: its base and picture, and the marks that lie over
    all pictures."""
    both = ElementTree.Element("g")
    groups = [g for g in drawing(page).iter("g") if g.get("data-of") == letter]
    assert len(groups) == 2, f"no token {letter}"
    for group in groups:
        both.extend(list(group))
    return both


def shown_as(page: str, letter: str) -> str | None:
    """The address of the picture on a token."""
    image = token_of(page, letter).find("image")
    return None if image is None else image.get("href")


def letter_of(page: str, name: str) -> str:
    """From the list beside the map, where each name has its token."""
    for item in re.findall(r"<li[^>]*>(<svg class=\"mark\".*?</svg>)(.*?)</li>", page, re.DOTALL):
        if re.match(rf"(<div><p><span><strong>)?{re.escape(name)}\b", item[1]):
            mark = ElementTree.fromstring(item[0])
            [letter] = [t.text for t in mark.iter("text") if t.get("class") == "letter"]
            assert letter
            return letter
    raise AssertionError(f"{name} is not in the list")


def token_named(page: str, name: str) -> str | None:
    return shown_as(page, letter_of(page, name))


async def fetched(watched: Watched, where: str) -> bytes:
    site = watched.link.split(PATH)[0]
    answer = await watched.http.get(f"{site}{where}")
    assert answer.status_code == 200, where
    return answer.content


async def rule(watched: Watched, target: str, **ruling: str) -> None:
    await watched.player.play("make_ruling", target=target, reason="A surge of magic.", **ruling)


async def test_each_creature_has_its_picture_or_its_letter(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.player.begin(WREN, BROM)
    await watched.player.play(
        "create_monster", name="Frost Wolf", description="White.", based_on="wolf"
    )
    # A plant made from a person: nothing drawn would be honest.
    await watched.player.play(
        "create_monster",
        name="Night Gardener",
        description="Leaves.",
        based_on="bandit",
        creature_type="plant",
    )
    foes = ["wolf", "frost wolf", "night gardener", "giant rat"]
    await watched.fight(monsters=foes, surprised="foes")
    page = await watched.page()
    assert await fetched(watched, token_named(page, "Wolf 1") or "") == tokens.picture(of("wolf"))
    frost = await fetched(watched, token_named(page, "Frost Wolf 2") or "")
    assert frost != tokens.picture(of("wolf"))
    assert token_named(page, "Brom") != token_named(page, "Wren")
    # No honest picture: the letter in the middle of the token.
    assert token_named(page, "Night Gardener 3") is None
    bare = token_of(page, letter_of(page, "Night Gardener 3"))
    assert bare.find("g") is None
    rat = token_named(page, "Giant Rat 4") or ""
    assert await fetched(watched, rat) == tokens.picture(of("giant-rat"))
    # The same token in the list, and the letter in its corner on both.
    wolf = token_named(page, "Wolf 1")
    assert page.count(f'href="{wolf}"') == 2
    assert token_of(page, letter_of(page, "Wolf 1")).find("g[@class='corner']") is not None

    await watched.player.play(
        "fight_action",
        character="Wren",
        action="use_feature",
        feature="wild shape",
        form="black bear",
        bonus_action=True,
    )
    page = await watched.page()
    where = token_named(page, "Wren") or ""
    assert await fetched(watched, where) == tokens.picture(of("black-bear"))


async def test_a_picture_is_kept_for_good_and_only_what_is_drawn_is_served(
    watched: Watched, site: str, dice: Dice
) -> None:
    dice(3)
    await watched.start(monsters=["wolf"], distance_ft=30, surprised="foes")
    where = token_named(await watched.page(), "Wolf 1")
    assert where
    assert re.fullmatch(rf"{PATH}token/[0-9a-f]{{32}}\.png", where)
    async with httpx2.AsyncClient() as anybody:
        picture = await anybody.get(f"{site}{where}")
        assert picture.status_code == 200
        assert picture.headers["content-type"] == "image/png"
        assert picture.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert picture.headers["x-content-type-options"] == "nosniff"
        again = {"if-none-match": picture.headers["etag"]}
        assert (await anybody.get(f"{site}{where}", headers=again)).status_code == 304
        # The tiles are public, so whoever asks could work out what a picture's bytes are.
        guessed = sha256(picture.content).hexdigest()
        for name in (f"{guessed[:32]}.png", f"{guessed}.png", "0" * 32 + ".png", "wolf", ""):
            assert (await anybody.get(f"{site}{PATH}token/{name}")).status_code == 404


async def test_a_foe_that_is_not_seen_leaves_no_picture(
    watched: Watched, site: str, dice: Dice
) -> None:
    dice(18)
    await watched.start(monsters=["zombie"], map="dungeon-rooms", surprised="foes")
    page = await watched.page()
    brom, zombie = token_named(page, "Brom"), token_named(page, "Zombie 1")
    assert await fetched(watched, zombie or "") == tokens.picture(of("zombie"))
    # Brom goes round the corner.
    await watched.player.play("fight_action", action="move", cell="3,8")
    page = await watched.page()
    assert set(re.findall(rf"{PATH}token/\w+\.png", page)) == {brom}
    async with httpx2.AsyncClient() as anybody:
        assert (await anybody.get(f"{site}{zombie}")).status_code == 404
        assert (await anybody.get(f"{site}{brom}")).status_code == 200


async def test_a_picture_stays_while_another_page_has_it(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(monsters=["wolf"], distance_ft=30, surprised="foes")
    first = watched.link
    where = token_named(await watched.page(), "Wolf 1") or ""
    await watched.start(MIRA, monsters=["wolf"], distance_ft=30, surprised="foes")
    assert token_named(await watched.page(), "Wolf 1") == where
    await watched.player.play("end_fight")
    await watched.page()
    watched.link = first
    assert await fetched(watched, where)


async def test_an_npc_with_a_harmless_name_keeps_its_letter(watched: Watched, dice: Dice) -> None:
    dice(1)
    await watched.player.begin(BROM)
    await watched.player.play(
        "save_npc", name="Old Tom", stat_block="vampire", secrets="A vampire."
    )
    await watched.fight(monsters=["Old Tom"], distance_ft=60, surprised="foes")
    page = await watched.page()
    assert token_named(page, "Old Tom") is None
    assert "vampire" not in page.lower()
    # The hero's alone.
    assert len(set(re.findall(rf"{PATH}token/\w+\.png", page))) == 1


async def test_armor_taken_off_shows_at_once(watched: Watched, dice: Dice) -> None:
    dice(1)
    await watched.start(monsters=["wolf"])
    armed = await fetched(watched, token_named(await watched.page(), "Brom") or "")
    await watched.player.play("end_fight")
    await watched.player.play("change_inventory", character="Brom", take_off=["chain mail"])
    await watched.player.play("start_fight", monsters=["wolf"], map="open-field")
    assert await fetched(watched, token_named(await watched.page(), "Brom") or "") != armed


def width(token: ElementTree.Element) -> float:
    image = token.find("image")
    assert image is not None
    return float(image.get("width", "0"))


def colors(content: bytes) -> set[tuple[int, ...]]:
    return {pixel[:3] for row in tokens.read_png(content) for pixel in row if pixel[3] == 255}


async def test_the_large_are_drawn_larger_and_the_fallen_lie_below(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    await watched.start(monsters=["wolf", "ogre", "wolf"], distance_ft=60, surprised="foes")
    page = await watched.page()
    wolf, ogre = (token_of(page, letter_of(page, n)) for n in ("Wolf 1", "Ogre 2"))
    assert width(ogre) == pytest.approx(1.4 * width(wolf), abs=0.2)
    # Its own edge tells the side, as it hides its base.
    assert _THEIRS in colors(await fetched(watched, token_named(page, "Ogre 2") or ""))
    standing = await fetched(watched, token_named(page, "Wolf 3") or "")
    assert _THEIRS not in colors(standing)
    assert "#cd1e19" not in page

    await rule(watched, "Wolf 3", kind="damage", dice="20d6", damage_type="fire")
    await rule(watched, "Ogre 2", kind="condition", condition="unconscious")
    page = await watched.page()
    dead = await fetched(watched, token_named(page, "Wolf 3") or "")
    assert dead != standing
    assert all(r == g == b for r, g, b in colors(dead))
    struck = [p.get("stroke") for p in token_of(page, letter_of(page, "Wolf 3")).iter("path")]
    assert "#cd1e19" in struck
    # The dead, then the one that is down, then whoever stands.
    order = [t.text for t in drawing(page).iter("text") if t.get("class") == "letter"]
    assert order[:2] == [letter_of(page, "Wolf 3"), letter_of(page, "Ogre 2")]


def bar(page: str, letter: str) -> list[str]:
    """The colors and widths of the bar at a token's feet."""
    rects = token_of(page, letter).findall("rect")
    return [f"{r.get('fill')} {r.get('width')}" for r in rects if r.get("height") == "4.8"]


async def test_a_bar_tells_foes_in_two_steps_alone(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(monsters=["ogre"], distance_ft=60, surprised="foes")
    seen = {}
    for amount in ("0", "1", "2"):
        if amount != "0":
            await rule(watched, "Ogre 1", kind="damage", dice=f"{amount}d4", damage_type="fire")
            await rule(watched, "Brom", kind="damage", dice=f"{amount}d4", damage_type="fire")
        page = await watched.page()
        seen[amount] = bar(page, "a"), bar(page, "A")
    assert seen["0"] == ([], [])
    # However much is gone, a hurt foe has the same bar.
    assert seen["1"][0] == seen["2"][0] != []
    assert seen["1"][1] != seen["2"][1]


async def test_the_marks_over_a_picture_are_calm_until_asked_for(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map="dungeon-rooms")
    page = await watched.page()
    switch = '<label><input type="checkbox" id="rules"> Show rules marks</label>'
    assert switch in page
    assert page.index('<svg class="map"') < page.index(switch) < page.index('<ul class="legend">')
    marks = {name: drawing(page).findall(f".//g[@class='{name}']") for name in ("calm", "full")}
    assert marks["calm"]
    assert marks["full"]
    # A wall's hatch is in the full marks alone.
    hatch = re.compile(r"M\d+ \d+l(\d+) -\1(?!\d)")

    def hatched(groups: list[ElementTree.Element]) -> bool:
        return any(hatch.search(p.get("d", "")) for g in groups for p in g.iter("path"))

    assert hatched(marks["full"])
    assert not hatched(marks["calm"])
    # The style sheet alone switches them.
    sheet = re.search(r'href="(/f/page\.css[^"]*)"', page)
    assert sheet
    style = (await fetched(watched, sheet[1])).decode()
    assert ".full { display: none; }" in style
    assert ".fight:has(#rules:checked) .full { display: inline; }" in style
    assert ".fight:has(#rules:checked) .calm { display: none; }" in style


async def test_a_drawn_map_has_no_switch_and_a_narrow_window_has_a_floor(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map="tavern")
    page = await watched.page()
    assert "Show rules marks" not in page
    wide = re.search(r'<svg class="map"[^>]* width="(\d+)"', page)
    assert wide
    # 28 of the 40 units of a square are the least it gets.
    assert f'<svg class="floor" width="{int(wide[1]) * 7 // 10}" height="0"' in page
    acting = [g for g in drawing(page).iter("g") if g.get("class") == "acting"]
    assert len(acting) == 1
    assert acting[0].get("data-at")


def painted(page: str) -> list[ElementTree.Element]:
    """All of the map's drawing, in the order it is painted."""
    return list(drawing(page).iter())


def at(elements: list[ElementTree.Element], wanted: Callable[..., bool]) -> list[int]:
    return [n for n, element in enumerate(elements) if wanted(element)]


async def test_no_picture_covers_a_letter_a_bar_or_the_turn(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.start(
        WREN | {"class_levels": {"druid": 8}},
        BROM,
        monsters=["ogre", "wolf"],
        distance_ft=60,
        surprised="foes",
    )
    await watched.player.play(
        "fight_action",
        character="Wren",
        action="use_feature",
        feature="wild shape",
        form="brown bear",
        bonus_action=True,
    )
    await rule(watched, "Wolf 2", kind="damage", dice="1d4", damage_type="fire")
    page = await watched.page()
    elements = painted(page)
    pictures_at = at(elements, lambda e: e.tag == "image" and "/token/" in e.get("href", ""))
    letters_at = at(elements, lambda e: e.get("class") == "letter")
    bars_at = at(elements, lambda e: e.tag == "rect" and e.get("height") == "4.8")
    # Wren is a bear, and a large creature that acts has its turn marked all the same.
    turn_at = at(elements, lambda e: e.tag == "path" and e.get("stroke") == "#ffc933")
    assert len(pictures_at) == 4
    assert len(letters_at) == 4
    assert bars_at
    assert turn_at
    assert max(pictures_at) < min(turn_at + letters_at + bars_at)


async def test_whoever_is_down_has_an_empty_bar(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(BROM, MIRA, monsters=["ogre"], distance_ft=60, surprised="foes")

    def empty(page: str) -> list[str]:
        rects = token_of(page, letter_of(page, "Brom")).findall("rect")
        return [r.get("height", "") for r in rects if r.get("stroke") == "#ff3c28"]

    assert empty(await watched.page()) == []
    await rule(watched, "Brom", kind="damage", dice="10d12", damage_type="fire")
    page = await watched.page()
    assert empty(page) == ["6.8"]
    assert bar(page, "A") == []


async def test_a_creature_on_low_cover_shows_its_wedge_over_its_picture(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    await watched.start(monsters=["zombie"], map="dungeon-rooms", surprised="foes")
    await watched.player.play("fight_action", action="move", cell="6,3")
    elements = painted(await watched.page())
    wedge = at(elements, lambda e: e.get("d") == "M243 123h11l-11 11z")
    pictures_at = at(elements, lambda e: e.tag == "image" and "/token/" in e.get("href", ""))
    assert wedge
    assert max(wedge) > max(pictures_at)


async def test_what_the_map_shows_is_told_in_words(watched: Watched, dice: Dice) -> None:
    dice(1)
    await watched.start(
        MIRA | {"spells": ["web"]}, monsters=["ogre"], distance_ft=60, surprised="foes"
    )
    await watched.player.play("fight_action", action="cast_spell", spell="web", targets=["Ogre 1"])
    page = await watched.page()
    assert re.search(r"Web of Mira, columns \d+ to \d+, rows \d+ to \d+</li>", page)
    assert re.search(r'<span class="more">at \d+,\d+, large', page)
    assert 'role="group" aria-label="The map.' in page


@pytest.mark.parametrize(
    ("name", "description", "based_on", "drawn"),
    [
        ("Old Tom", "A kind innkeeper.", "vampire", None),
        ("Beggar", "Ragged.", "doppelganger", None),
        ("Fang", "A lean wolf.", "wolf", "wolf"),
        ("Old Tom", "Keeps the inn.", "assassin", "assassin"),
    ],
)
async def test_a_homebrew_monster_does_not_tell_what_it_was_made_from(
    watched: Watched, dice: Dice, name: str, description: str, based_on: str, drawn: str | None
) -> None:
    dice(1)
    await watched.player.begin(BROM)
    await watched.player.play(
        "create_monster", name=name, description=description, based_on=based_on
    )
    await watched.fight(monsters=[name], distance_ft=60, surprised="foes")
    where = token_named(await watched.page(), f"{name} 1")
    if drawn is None:
        assert where is None
    else:
        assert await fetched(watched, where or "") == tokens.picture(of(drawn))


async def test_an_npc_without_a_picture_has_the_bar_of_anybody(
    watched: Watched, dice: Dice
) -> None:
    dice(3)
    await watched.player.begin(BROM)
    await watched.player.play(
        "save_npc", name="Aunt Rose", stat_block="elephant", secrets="An elephant."
    )
    await watched.fight(monsters=["Aunt Rose"], distance_ft=60, surprised="foes")
    await rule(watched, "Aunt Rose", kind="damage", dice="1d4", damage_type="cold")
    page = await watched.page()
    assert token_named(page, "Aunt Rose") is None
    [drawn] = bar(page, letter_of(page, "Aunt Rose"))
    assert float(drawn.split()[1]) <= 29
    assert ", huge" not in page


async def test_a_name_in_another_script_names_nothing(watched: Watched, dice: Dice) -> None:
    dice(1)
    await watched.player.begin(BROM)
    block = "\u5438\u8840\u9b3c"
    await watched.player.play(
        "create_monster", name=f"{block} 1a", description=block, based_on="vampire"
    )
    await watched.player.play("save_npc", name="007", stat_block=f"{block} 1a", description=block)
    await watched.fight(monsters=["007"], distance_ft=60, surprised="foes")
    assert token_named(await watched.page(), "007") is None


async def test_a_server_that_started_anew_sends_the_page_again(
    database: Path,
    service: SignInService,
    grounds: pictures.Pictures,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with page_server(database, service, grounds=grounds) as site:
        async with watching(site, database, service) as watched:
            await watched.start(monsters=["wolf"], distance_ft=30, surprised="foes")
            link = watched.link
            etag = (await watched.get("/now")).headers["etag"]
            assert (await watched.get("/now", if_none_match=etag)).status_code == 304
    # Another process has another key.
    monkeypatch.setattr(pages, "_KEY", bytes(32))
    with page_server(database, service, grounds=grounds):
        async with httpx2.AsyncClient() as anybody:
            answer = await anybody.get(f"{link}/now", headers={"if-none-match": etag})
            assert answer.status_code == 200
            [where] = set(re.findall(rf"{PATH}token/\w+\.png", answer.text)[-1:])
            assert (await anybody.get(f"{link.split(PATH)[0]}{where}")).status_code == 200


async def test_a_creation_is_the_same_one_without_its_picture(watched: Watched) -> None:
    """A server from before the pictures drops them from a campaign that it saves."""
    await watched.player.begin(BROM)
    await watched.player.play(
        "create_monster", name="Ice Owl", description="White.", based_on="wolf"
    )
    with closing(sqlite3.connect(watched.database, autocommit=True)) as db:
        changed = db.execute(
            "UPDATE campaigns SET version = version + 1, "
            "state = json_remove(state, '$.monsters[0].token')"
        )
        assert changed.rowcount
    removed = await watched.player.play("remove_creation", kind="monster", name="ice owl")
    assert "different" not in removed
    with closing(sqlite3.connect(watched.database)) as db:
        kept = db.execute(
            "SELECT count(*) FROM homebrew WHERE slug = 'ice-owl' AND owner = ?",
            (watched.player.account,),
        ).fetchone()
    assert kept == (0,)
