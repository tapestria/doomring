"""What a fight leaves on the map of its page: blood or what stands for it, and what areas of
damage did to the ground."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree

import httpx2
import pytest

from glitnir_mcp import pictures, trail
from glitnir_mcp.kept import SHELF
from tests.conftest import BROM, MIRA
from tests.page_server import Watched, page_server, watching
from tests.sign_in_service import SignInService
from tests.test_accounts import _free_port, _sign_in_service
from tests.test_page_tokens import rule
from tests.test_pages import drawing
from tests.test_pictures import folder, png, size

Dice = Callable[[int], None]
Squares = set[tuple[int, int]]


@pytest.fixture(scope="module")
def service() -> Iterator[SignInService]:
    with _sign_in_service(f"http://127.0.0.1:{_free_port()}/mcp") as service:
        yield service


@pytest.fixture
def site(database: Path, service: SignInService) -> Iterator[str]:
    with page_server(database, service) as site:
        yield site


@pytest.fixture
async def watched(database: Path, site: str, service: SignInService) -> AsyncIterator[Watched]:
    async with watching(site, database, service) as watched:
        yield watched


def traces(page: str) -> list[tuple[str, Squares]]:
    """Each trace on the map with its squares, in the order they are drawn."""
    found = []
    for group in drawing(page).iter("g"):
        kind = group.get("data-trace")
        if kind is None:
            continue
        if at := group.get("data-at"):
            column, row = map(int, at.split(","))
            cells = {(column, row)}
        else:
            cells = {
                (int(x), int(y))
                for x, y in (cell.split(",") for cell in group.get("data-cells", "").split())
            }
        found.append((kind, cells))
    return found


def kinds(page: str) -> list[str]:
    return [kind for kind, _ in traces(page)]


def square_of(page: str, name: str) -> tuple[int, int]:
    """Where the list beside the map puts somebody."""
    who = rf"{re.escape(name)}(?: \d+)?"
    found = re.search(rf"<strong>{who}</strong>.*?at (\d+),(\d+)", page, re.DOTALL)
    found = found or re.search(rf"</svg>{who}, dead, at (\d+),(\d+)", page)
    assert found, f"{name} is not in the list"
    return int(found[1]), int(found[2])


def sphere(column: int, row: int) -> Squares:
    """The squares of a 20-ft sphere on the open field, 24 squares by 16."""
    return {
        (x, y)
        for x in range(max(0, column - 4), min(24, column + 5))
        for y in range(max(0, row - 4), min(16, row + 5))
    }


async def fireball(watched: Watched, at: str) -> str:
    return await watched.player.play(
        "fight_action", character="Mira", action="cast_spell", spell="fireball", cell=at
    )


async def whose_turn(watched: Watched) -> str:
    state = await watched.player.play("get_campaign")
    found = re.search(r"Round \d+, (Mira|Brom)'s turn", state)
    assert found, state
    return found[1]


async def end_turns(watched: Watched, turns: int = 2) -> str:
    """The heroes end their turns, in whichever order they have them."""
    text = ""
    for _ in range(turns):
        hero = await whose_turn(watched)
        text += await watched.player.play("fight_action", character=hero, action="end_turn")
    return text


async def test_a_fireball_scorches_its_squares_and_they_stay(
    database: Path, service: SignInService, dice: Dice, tmp_path: Path
) -> None:
    dice(27)
    with page_server(database, service) as site:
        async with watching(site, database, service) as watched:
            await watched.start(
                MIRA, BROM, monsters=["skeleton", "goblin warrior"], map="open-field",
                surprised="foes",
            )  # fmt: skip
            assert traces(await watched.page()) == []
            before = await watched.page()
            skeleton, goblin = (square_of(before, n) for n in ("Skeleton 1", "Goblin Warrior 2"))
            text = await fireball(watched, f"{goblin[0]},{goblin[1]}")
            assert "Goblin Warrior 2 dies." in text
            page = await watched.page()
            left = traces(page)
            assert left[0] == ("fire", sphere(*goblin))
            assert ("blood", {goblin}) in left
            # A skeleton has no blood.
            assert ("bone", {skeleton}) in left
            assert "Traces of the fight, no effect on the rules" in page
            assert traces(await watched.page()) == left
            link = watched.link
    # Nothing of it is stored: it comes from the fight's record, as for a fight that was
    # saved before the page drew any of this.
    with closing(sqlite3.connect(database)) as db:
        [(state,)] = db.execute("SELECT state FROM campaigns").fetchall()
    assert "trace" not in state and "scorch" not in state
    SHELF.clear()
    # A server started anew, and this one with a picture of the map.
    art = folder(tmp_path / "maps", {"open-field.png": png(*size("open-field"))})
    with page_server(database, service, grounds=pictures.load(art)):
        async with httpx2.AsyncClient(timeout=30) as browser:
            after = (await browser.get(link)).text
    assert traces(after) == left
    # On the picture, and under the lines between the squares.
    assert re.search(r'<image href="/f/map/[^>]*/><g class="traces">', after)
    assert re.search(r'<g class="traces">.*?</g><path d="M', after)


async def test_the_marks_tell_nothing_of_the_dice(
    database: Path, service: SignInService, dice: Dice, tmp_path: Path
) -> None:
    """The seed of a fight decides its rolls to come. Whoever sees a mark that it shaped can try
    all seeds until one draws the same mark."""

    async def marks(seed: int) -> tuple[str, dict[str, str]]:
        dice(seed)
        own = tmp_path / f"{seed}.db"
        with page_server(own, service) as site:
            async with watching(site, own, service) as watched:
                await watched.start(
                    MIRA, BROM, monsters=["stone golem", "goblin warrior"], map="open-field",
                    surprised="foes",
                )  # fmt: skip
                goblin = square_of(await watched.page(), "Goblin Warrior 2")
                text = await fireball(watched, f"{goblin[0]},{goblin[1]}")
                assert "Goblin Warrior 2 dies." in text
                page = await watched.page()
        drawn = {
            group.get("data-trace", ""): ElementTree.tostring(group, encoding="unicode")
            for group in drawing(page).iter("g")
            if group.get("data-trace")
        }
        return text, drawn

    (first, one), (second, other) = await marks(5), await marks(6)
    assert first != second, "the dice fell alike"
    assert {"fire", "blood"} <= one.keys()
    assert one == other


async def test_a_foe_that_nobody_sees_leaves_no_trail(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.start(
        MIRA, BROM, monsters=["skeleton", "young red dragon"], map="open-field", surprised="foes"
    )
    for foe in ("Skeleton 1", "Young Red Dragon 2"):
        await rule(watched, foe, kind="condition", condition="invisible")
    await rule(watched, "Young Red Dragon 2", kind="damage", dice="20d10", damage_type="force")
    await rule(watched, "Skeleton 1", kind="damage", dice="10d10", damage_type="force")
    assert traces(await watched.page()) == []
    # Its breath would tell where it is, so it scorches nothing. The heroes it hurts are there
    # for all to see, and so is their blood.
    text = await end_turns(watched)
    assert "Young Red Dragon 2's Fire Breath fills" in text
    page = await watched.page()
    heroes = {square_of(page, "Mira"), square_of(page, "Brom")}
    assert traces(page)
    for kind, cells in traces(page):
        assert kind == "blood" and cells <= heroes

    # Seen again, it bleeds where it stands. What happened before stays untold.
    dragon_is_there = ("blood", {(11, 8)})
    assert dragon_is_there not in traces(page)
    await rule(watched, "Young Red Dragon 2", kind="end_condition", condition="invisible")
    await rule(watched, "Young Red Dragon 2", kind="damage", dice="1d4", damage_type="force")
    page = await watched.page()
    assert ("blood", {square_of(page, "Young Red Dragon 2")}) in traces(page)


async def test_a_secret_stat_block_bleeds_like_anybody(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.player.begin(BROM)
    await watched.player.play(
        "save_npc", name="Old Tom", stat_block="skeleton", description="A gravedigger."
    )
    await watched.player.play(
        "create_monster",
        name="Night Gardener",
        description="Tends the beds.",
        based_on="bandit",
        creature_type="plant",
    )
    foes = ["Old Tom", "skeleton", "night gardener", "shambling mound", "earth elemental"]
    await watched.fight(monsters=foes, map="open-field", surprised="foes")
    named = [
        ("Old Tom", "blood"),
        ("Skeleton", "bone"),
        ("Night Gardener", "blood"),
        ("Shambling Mound", "leaves"),
        ("Earth Elemental", "rubble"),
    ]
    for name, _ in named:
        await rule(watched, name, kind="damage", dice="20d6", damage_type="force")
    page = await watched.page()
    left = traces(page)
    for name, kind in named:
        assert (kind, {square_of(page, name)}) in left, name
    assert len(left) == len(named)


async def test_only_so_much_stays(
    watched: Watched, dice: Dice, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trail, "MOST_SPOTS", 2)
    monkeypatch.setattr(trail, "MOST_AREAS", 1)
    dice(5)
    await watched.start(
        MIRA, BROM, monsters=["ogre", "ogre", "ogre"], map="open-field", surprised="foes"
    )
    # The first falls, the other two are badly hurt: of those the newer one stays.
    await rule(watched, "Ogre 1", kind="damage", dice="20d10", damage_type="force")
    for name in ("Ogre 2", "Ogre 3"):
        await rule(watched, name, kind="damage", dice="9d8", damage_type="force")
    page = await watched.page()
    assert [cells for _, cells in traces(page)] == [
        {square_of(page, "Ogre 1")},
        {square_of(page, "Ogre 3")},
    ]
    # Only the part of the open field around the fight is drawn, and so of each area.
    await fireball(watched, "2,2")
    [(kind, cells), *_] = traces(await watched.page())
    assert kind == "fire" and cells and cells <= sphere(2, 2)
    # So that Mira lives to cast another.
    for name in ("Ogre 2", "Ogre 3"):
        await rule(watched, name, kind="condition", condition="incapacitated")
    await end_turns(watched, 1)
    while await whose_turn(watched) != "Mira":
        await end_turns(watched, 1)
    await fireball(watched, "16,2")
    [(kind, cells), *_] = areas = traces(await watched.page())
    assert [kind for kind, _ in areas].count("fire") == 1
    assert cells and cells <= sphere(16, 2)


async def test_each_kind_of_creature_leaves_its_own(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.player.begin(BROM)
    named = [
        ("Ghost", "dust"),
        ("Magma Mephit", "embers"),
        ("Water Elemental", "water"),
        ("Black Pudding", "slime"),
        ("Animated Armor", "rubble"),
    ]
    await watched.fight(
        monsters=[name.lower() for name, _ in named], map="open-field", surprised="foes"
    )
    for name, _ in named:
        await rule(watched, name, kind="damage", dice="20d10", damage_type="force")
    page = await watched.page()
    left = traces(page)
    for name, kind in named:
        assert (kind, {square_of(page, name)}) in left, name


async def test_an_area_marks_the_ground_by_its_damage_even_with_nobody_in_it(
    watched: Watched, dice: Dice
) -> None:
    dice(5)
    wizard = MIRA | {
        "class_levels": {"wizard": 9},
        "spells": ["fire bolt", "lightning bolt", "cone of cold"],
    }
    await watched.start(wizard, BROM, monsters=["ogre"], map="open-field", surprised="foes")
    await rule(watched, "Ogre", kind="condition", condition="incapacitated")
    # Away from everybody: one to the west, one to the north.
    for spell, step in (("lightning bolt", (-1, 0)), ("cone of cold", (0, -1))):
        while await whose_turn(watched) != "Mira":
            await end_turns(watched, 1)
        column, row = square_of(await watched.page(), "Mira")
        await watched.player.play(
            "fight_action",
            character="Mira",
            action="cast_spell",
            spell=spell,
            cell=f"{column + step[0]},{row + step[1]}",
        )
        if await whose_turn(watched) == "Mira":
            await end_turns(watched, 1)
    left = traces(await watched.page())
    assert [kind for kind, _ in left] == ["lightning", "cold"]
    [(_, west), (_, north)] = left
    assert west and all(x < column and y == row for x, y in west)
    assert north and all(y < row for _, y in north)


DRAKE = BROM | {"species": "dragonborn", "choices": [*BROM["choices"], "dr:fire"]}


async def breathe(watched: Watched, cell: str) -> str:
    return await watched.player.play(
        "fight_action",
        character="Brom",
        action="use_feature",
        feature="breath-weapon",
        option="line",
        cell=cell,
    )


async def test_a_breath_scorches_the_same_whoever_stands_in_it(
    watched: Watched, dice: Dice
) -> None:
    """The type comes from the breather's ancestry, not from whom the breath hurts, or the mark
    would tell that somebody unseen stands there."""
    dice(5)
    await watched.start(DRAKE, monsters=["ogre"], map="open-field", surprised="foes")
    await rule(watched, "Ogre", kind="condition", condition="incapacitated")
    column, row = square_of(await watched.page(), "Brom")
    # Away from the ogre, which is to the east.
    await breathe(watched, f"{column - 1},{row}")
    [(kind, cells)] = traces(await watched.page())
    assert kind == "fire" and cells and all(x < column and y == row for x, y in cells)


async def test_an_area_takes_no_mark_from_harm_that_nobody_sees(
    watched: Watched, dice: Dice
) -> None:
    """Prismatic Spray's type is rolled for each creature: a mark from it over ground that looks
    empty would give away who is there."""
    wizard = MIRA | {"class_levels": {"wizard": 13}, "spells": ["prismatic spray"]}
    dice(2)
    await watched.start(wizard, monsters=["ogre"], map="open-field", surprised="foes")
    await rule(watched, "Ogre", kind="condition", condition="invisible")
    text = await watched.player.play(
        "fight_action", character="Mira", action="cast_spell", spell="prismatic spray", cell="7,8"
    )
    assert re.search(r"Ogre 1 takes \d+ (acid|cold|fire|lightning)", text), text
    assert traces(await watched.page()) == []


async def test_an_area_is_one_patch_that_fades(watched: Watched, dice: Dice) -> None:
    dice(5)
    wizard = MIRA | {"class_levels": {"wizard": 9}, "spells": ["fireball", "lightning bolt"]}
    await watched.start(wizard, BROM, monsters=["ogre"], map="open-field", surprised="foes")
    await rule(watched, "Ogre", kind="condition", condition="incapacitated")

    def strength(page: str) -> dict[str, float]:
        groups = drawing(page).iter("g")
        return {g.get("data-trace", ""): float(g.get("opacity", 1)) for g in groups
                if g.get("data-cells")}  # fmt: skip

    await fireball(watched, "3,3")
    page = await watched.page()
    assert strength(page) == {"fire": 1.0}
    [group] = (g for g in drawing(page).iter("g") if g.get("data-trace") == "fire")
    # The patch is one path, and it reaches over every square of its area.
    patch = next(e for e in group if e.tag == "path")
    numbers = [float(n) for n in re.findall(r"-?\d+\.\d", patch.get("d", ""))]
    across, down = numbers[::2], numbers[1::2]
    for x, y in traces(page)[0][1]:
        assert min(across) < x * 40 + 20 < max(across)
        assert min(down) < y * 40 + 20 < max(down)
    assert patch.get("d", "").count("M") == 1

    for _ in range(2):
        while await whose_turn(watched) != "Mira":
            await end_turns(watched, 1)
        await end_turns(watched, 1)
    while await whose_turn(watched) != "Mira":
        await end_turns(watched, 1)
    older = strength(await watched.page())["fire"]
    assert older < 1.0

    column, row = square_of(await watched.page(), "Mira")
    await watched.player.play(
        "fight_action",
        character="Mira",
        action="cast_spell",
        spell="lightning bolt",
        cell=f"{column - 1},{row}",
    )
    page = await watched.page()
    assert strength(page) == {"fire": older, "lightning": 1.0}
    assert "no effect on the rules: lightning burns and scorch" in page


async def test_the_dead_keep_no_letter_under_somebody(watched: Watched, dice: Dice) -> None:
    dice(5)
    await watched.start(BROM, monsters=["ogre", "ogre"], distance_ft=5)
    await rule(watched, "Ogre 1", kind="damage", dice="20d10", damage_type="force")
    await rule(watched, "Ogre 2", kind="condition", condition="incapacitated")
    there = square_of(await watched.page(), "Ogre 1")

    def letters(page: str) -> list[str]:
        return sorted(
            t.text or "" for t in drawing(page).iter("text") if t.get("class") == "letter"
        )

    before = letters(await watched.page())
    assert len(before) == 3
    await watched.player.play(
        "fight_action", character="Brom", action="move", cell=f"{there[0]},{there[1]}"
    )
    page = await watched.page()
    assert square_of(page, "Brom") == there
    assert len(letters(page)) == 2
    # The list still says where the dead one lies.
    assert square_of(page, "Ogre 1") == there
