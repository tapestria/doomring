"""The shade that the page of a fight lays over the squares no hero can see now."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Iterator
from itertools import product
from pathlib import Path
from typing import Any, get_args

import pytest
from dnd5e_engine import GridScene, cell_id, parse_cell
from dnd5e_engine.spatial import GridTopology

from glitnir_mcp import fights, pictures, sight
from glitnir_mcp.map_file import read_map_file
from glitnir_mcp.maps import MapName, battle_map
from tests.conftest import BROM, MIRA
from tests.map_service import map_file
from tests.page_server import Watched, page_server, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_page_tokens import rule
from tests.test_page_traces import square_of
from tests.test_pages import WREN, drawing, letters, lines_of
from tests.test_pictures import folder, image_of, png, size

Dice = Callable[[int], None]
Squares = set[tuple[int, int]]
_WORDS = "No hero sees these squares now"
_SHADE = "url(#unseen)"
_WITH_PICTURES: list[MapName] = ["dungeon-rooms", "forest-road", "rooftops", "castle-courtyard"]


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture(scope="module")
def grounds(tmp_path_factory: pytest.TempPathFactory) -> pictures.Pictures:
    files = {f"{name}.png": png(*size(name)) for name in _WITH_PICTURES}
    return pictures.load(folder(tmp_path_factory.mktemp("art") / "maps", files))


@pytest.fixture
def site(database: Path, service: SignInService) -> Iterator[str]:
    with page_server(database, service) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    async with watching(site, database, service) as watched:
        yield watched


@pytest.fixture
def on_file(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], None]:
    """Lets the next fights start on the map of a file, as one from a map server does."""
    played = fights.start

    def use(file: dict[str, Any]) -> None:
        async def start(campaign: Any, **chosen: Any) -> str:
            return await played(campaign, **chosen | {"map_file": file})

        monkeypatch.setattr(fights, "start", start)

    return use


def shaded(page: str) -> Squares:
    """The squares under the shade. The legend has its line when there are any, and only then."""
    paths = [path.get("d") or "" for path in drawing(page).iter("path")
             if path.get("fill") == _SHADE]  # fmt: skip
    cells = {
        (int(x) // 40 + across, int(y) // 40 + down)
        for path in paths
        for x, y, wide, high in re.findall(r"M(\d+) (\d+)h(\d+)v(\d+)h-\d+z", path)
        for across, down in product(range(int(wide) // 40), range(int(high) // 40))
    }
    assert (f"</svg>{_WORDS}</li>" in page) == bool(cells)
    return cells


def drawn_part(page: str) -> Squares:
    left, top, wide, high = map(int, (drawing(page).get("viewBox") or "").split())
    # The numbers take 32 on one side, and the ring of whoever acts 8 on the other.
    first, up = (left + 32) // 40, (top + 32) // 40
    return set(product(range(first, first + wide // 40 - 1), range(up, up + high // 40 - 1)))


def open_squares(scene: GridScene) -> Squares:
    every = product(range(scene.width), range(scene.height))
    return {cell for cell in every if cell_id(*cell) not in scene.blocked_cells}


def out_of_sight(scene: GridScene, *eyes: tuple[int, int]) -> Squares:
    """By the engine's own word."""
    ground = GridTopology(scene)
    return {
        cell
        for cell in open_squares(scene)
        if not any(ground.can_see(cell_id(*eye), cell_id(*cell)) for eye in eyes)
    }


def split_hall(foe: tuple[int, int]) -> dict[str, Any]:
    """Two halves with a thin wall between them, open at the foot of the map."""
    file = map_file()
    file["resolution"]["map_size"] = {"x": 12, "y": 10}
    file["line_of_sight"] = [[{"x": 6, "y": 0}, {"x": 6, "y": 9}]]
    file["portals"] = []
    file["fight_map"] |= {"blocked": [], "half_cover": [], "difficult": []}
    file["fight_map"]["starts"] = {"party": [[2, 2], [2, 3], [3, 2]], "foes": [list(foe)]}
    return file


def large(seed: int = 1) -> dict[str, Any]:
    """50 by 50 squares with rooms, doors and platforms."""
    file = map_file("map_file_heights")
    file["resolution"]["map_size"] = {"x": 50, "y": 50}
    walls = []
    for line, at in product(range(8, 50, 8), range(50)):
        if at % 8 not in (3, 4):
            walls.append([{"x": line, "y": at}, {"x": line, "y": at + 1}])
            walls.append([{"x": at, "y": line}, {"x": at + 1, "y": line}])
    file["line_of_sight"] = walls
    file["portals"] = []
    file["fight_map"] |= {
        "blocked": [[20, 20], [21, 29]],
        "half_cover": [],
        "difficult": [],
        "heights": {"10": [[x, y] for x, y in product(range(26, 30), range(18, 21))]},
        "stairs": [],
        "starts": {
            "party": [[18, 18], [19, 18], [18, 19]],
            "foes": [[28, 28], [29, 28], [28, 29]],
        },
    }
    return file


async def test_the_shade_follows_the_heroes(watched: Watched, dice: Dice) -> None:
    dice(18)
    text = await watched.start(monsters=["zombie"], map="dungeon-rooms", surprised="foes")
    page = await watched.page()
    foe, before = square_of(page, "Zombie 1"), shaded(page)
    assert foe not in before
    # Brom goes round the corner.
    text = await watched.player.play("fight_action", action="move", cell="3,8")
    assert f"at {foe[0]},{foe[1]}" in text
    page = await watched.page()
    assert "ombie" not in page
    after = shaded(page)
    assert foe in after
    # The way that was round the corner for him is now before his eyes.
    assert (6, 8) in before
    assert (6, 8) not in after


async def test_the_shade_tells_nothing_of_who_stands_in_it(
    watched: Watched, dice: Dice, on_file: Callable[[dict[str, Any]], None]
) -> None:
    seen = []
    for foe in ((9, 1), (10, 4)):
        # Brom goes first, and the foe stays where it is.
        dice(2)
        on_file(split_hall(foe))
        text = await watched.start(monsters=["zombie"], surprised="foes")
        assert f"at {foe[0]},{foe[1]}" in text
        page = await watched.page()
        assert foe in shaded(page)
        assert "ombie" not in page
        seen.append(re.findall(r'<div class="fight".*?Places are column', page, re.DOTALL))
    assert seen[0]
    assert seen[0] == seen[1]


async def test_one_hero_that_sees_is_enough_and_an_ally_is_not(
    watched: Watched, dice: Dice
) -> None:
    scene = battle_map("dungeon-rooms", distance_ft=30).scene
    for beside, sees in (("a hero", True), ("an ally", False)):
        dice(4)
        party = (MIRA, BROM) if sees else (BROM,)
        allies = {} if sees else {"allies": ["guard"]}
        await watched.start(
            *party, monsters=["zombie"], map="dungeon-rooms", surprised="foes", **allies
        )
        text = await watched.player.play("fight_action", action="move", cell="3,8")
        if sees:
            await watched.player.play("fight_action", character="Brom", action="end_turn")
            text = await watched.player.play(
                "fight_action", character="Mira", action="move", cell="4,2"
            )
        where = re.search(r"- Zombie 1.*? at (\d+),(\d+)", text)
        assert where, text
        foe = int(where[1]), int(where[2])
        page = await watched.page()
        assert (foe in shaded(page)) != sees, beside
        assert ("Zombie 1" in page) == sees, beside
        # Either way somebody of the heroes' side sees it.
        friend = square_of(page, "Mira" if sees else "Guard 1")
        assert foe not in out_of_sight(scene, friend)
        # The ally itself stands in the shade, and is there for all to see.
        assert (friend in shaded(page)) != sees


async def test_the_blind_and_the_fallen_see_nothing(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(BROM, MIRA, monsters=["shrieker fungus"], map="dungeon-rooms")
    scene = battle_map("dungeon-rooms", distance_ft=30).scene
    page = await watched.page()
    brom, mira = square_of(page, "Brom"), square_of(page, "Mira")
    assert shaded(page) == out_of_sight(scene, brom, mira)
    await rule(watched, "Mira", kind="condition", condition="blinded")
    assert shaded(await watched.page()) == out_of_sight(scene, brom)
    await rule(watched, "Brom", kind="damage", dice="12d8", damage_type="force")
    page = await watched.page()
    assert "0/44 HP" in page
    assert shaded(page) == open_squares(scene)
    assert "<p>None.</p>" in page
    # Both still stand where they stood, on the map too.
    assert len(letters(page)) == 2
    await rule(watched, "Mira", kind="end_condition", condition="blinded")
    assert shaded(await watched.page()) == out_of_sight(scene, mira)


async def test_blindsight_clears_its_range_for_the_blinded(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(WREN, monsters=["shrieker fungus"], map="dungeon-rooms")
    await watched.player.play(
        "fight_action",
        action="use_feature",
        feature="wild shape",
        form="venomous snake",
        bonus_action=True,
    )
    await rule(watched, "Wren", kind="condition", condition="blinded")
    page = await watched.page()
    x, y = square_of(page, "Wren")
    # 10 feet of it, and none beyond.
    near = set(product(range(x - 2, x + 3), range(y - 2, y + 3)))
    scene = battle_map("dungeon-rooms", distance_ft=30).scene
    assert open_squares(scene) - shaded(page) == near - out_of_sight(scene, (x, y))


async def test_nothing_marks_the_invisible_on_a_bright_square(watched: Watched, dice: Dice) -> None:
    dice(18)
    await watched.start(monsters=["zombie"], map="dungeon-rooms", surprised="foes")
    page = await watched.page()
    foe, before = square_of(page, "Zombie 1"), shaded(page)
    await rule(watched, "Zombie 1", kind="condition", condition="invisible")
    page = await watched.page()
    assert "ombie" not in page
    assert foe not in before
    assert shaded(page) == before
    assert "Foes that no hero can see are never shown here." in page


@pytest.mark.parametrize("name", get_args(MapName))
async def test_every_map_shades_what_the_engine_hides(
    watched: Watched, dice: Dice, name: MapName
) -> None:
    dice(3)
    await watched.start(BROM, MIRA, monsters=["zombie", "ogre"], map=name, surprised="foes")
    page = await watched.page()
    heroes = square_of(page, "Brom"), square_of(page, "Mira")
    hidden = out_of_sight(battle_map(name, distance_ft=30).scene, *heroes)
    assert shaded(page) == hidden & drawn_part(page)
    assert bool(hidden) == (name != "open-field")


async def test_the_shade_lies_on_a_picture_and_below_the_marks(
    database: Path, service: SignInService, grounds: pictures.Pictures, dice: Dice
) -> None:
    with page_server(database, service, grounds=grounds) as site:
        async with watching(site, database, service) as watched:
            for name in _WITH_PICTURES:
                dice(3)
                await watched.start(monsters=["shrieker fungus"], map=name)
                page = await watched.page()
                brom = square_of(page, "Brom")
                assert image_of(page), name
                hidden = out_of_sight(battle_map(name, distance_ft=30).scene, brom)
                assert shaded(page) == hidden, name
                # Above the picture and below both sets of marks: it is there whichever shows.
                ground = drawing(page).findall("g")[0]
                order = [
                    "picture" if part.tag == "image"
                    else "shade" if part.get("fill") == _SHADE
                    else part.get("class")
                    for part in ground
                ]  # fmt: skip
                assert [kind for kind in order if kind] == [
                    "picture", "shade", "calm", "full", "calm", "full",
                ], name  # fmt: skip


async def test_low_things_out_of_sight_lie_under_the_shade(watched: Watched, dice: Dice) -> None:
    """On a drawn map each is a box that fills most of its square."""
    dice(3)
    await watched.start(monsters=["shrieker fungus"], map="ship-deck")
    page = await watched.page()
    low = {parse_cell(cell) for cell in battle_map("ship-deck", distance_ft=30).scene.cover_cells}
    hidden = low & shaded(page)
    assert hidden
    drawn = list(drawing(page).findall("g")[0])
    for column, row in hidden:
        middle = column * 40 + 20, row * 40 + 20
        boxes = [
            at
            for at, part in enumerate(drawn)
            if part.tag == "rect"
            and 0 <= middle[0] - float(part.get("x") or 0) <= float(part.get("width") or 0)
            and 0 <= middle[1] - float(part.get("y") or 0) <= float(part.get("height") or 0)
        ]
        [shade] = [
            at
            for at, part in enumerate(drawn)
            if part.get("fill") == _SHADE
            and any(
                int(x) < middle[0] < int(x) + int(wide) and int(y) < middle[1] < int(y) + int(high)
                for x, y, wide, high in re.findall(
                    r"M(\d+) (\d+)h(\d+)v(\d+)h-", part.get("d") or ""
                )
            )
        ]
        assert boxes and max(boxes) < shade


async def test_a_spell_and_a_creature_lie_over_the_shade(watched: Watched, dice: Dice) -> None:
    dice(3)
    await watched.start(WREN, monsters=["shrieker fungus"], map="castle-courtyard")
    page = await watched.page()
    # The nearest square in sight that is beside one in the shade.
    x, y = square_of(page, "Wren")
    hidden = shaded(page)
    in_sight = open_squares(battle_map("castle-courtyard", distance_ft=30).scene) - hidden
    _, column, row = min(
        (max(abs(a - x), abs(b - y)), a, b)
        for a, b in in_sight
        if {(a + 1, b), (a, b - 1)} & hidden
    )
    await watched.player.play(
        "fight_action", action="cast_spell", spell="entangle", cell=f"{column},{row}"
    )
    page = await watched.page()
    lines = lines_of(page, "Entangle of Wren")
    assert lines
    svg = page[page.index('<svg class="map"') :]
    shade = svg.index(f'fill="{_SHADE}"')
    assert shade < min(svg.index(line) for line in lines)
    assert shade < svg.index('class="letter"')


async def test_a_large_map_is_shaded_and_only_who_moved_is_worked_out(
    watched: Watched,
    dice: Dice,
    on_file: Callable[[dict[str, Any]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = large()
    scene = read_map_file(file, party=2, foes=1).scene
    looked: list[tuple[str, str]] = []
    can_see = GridTopology.can_see

    def counted(ground: GridTopology, a: str, b: str, senses: Any = None) -> bool:
        looked.append((a, b))
        return can_see(ground, a, b, senses)

    dice(3)
    on_file(file)
    await watched.start(BROM, MIRA, monsters=["shrieker fungus"])
    page = await watched.page()
    at = {name: square_of(page, name) for name in ("Brom", "Mira")}
    assert shaded(page) == out_of_sight(scene, *at.values()) & drawn_part(page)
    assert shaded(page)

    text = await watched.player.play("get_campaign")
    who = "Mira" if "Mira's turn" in text else "Brom"
    there, back = (at[who][0], at[who][1] + 2), at[who]

    async def go(cell: tuple[int, int]) -> int:
        """How many looks over the whole map the new page took."""
        await watched.player.play("fight_action", character=who, action="move", cell=cell_id(*cell))
        looked.clear()
        monkeypatch.setattr(GridTopology, "can_see", counted)
        page = await watched.page()
        monkeypatch.setattr(GridTopology, "can_see", can_see)
        at[who] = cell
        assert shaded(page) == out_of_sight(scene, *at.values()) & drawn_part(page)
        return len(looked) // 2000

    assert await go(there) == 1
    # What was seen from here is still known, though the page is drawn anew.
    assert await go(back) == 0
    # Only so much is kept. Without it the page costs more, and is right all the same.
    monkeypatch.setattr(sight, "MOST_VIEWS", 2)
    assert await go((back[0], back[1] + 1)) == 1
    assert await go(there) == 1
