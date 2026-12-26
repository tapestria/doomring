"""Makes the pictures of the creatures: src/glitnir_mcp/tokens.png and the list of its tiles in
tokens.json, from the tiles of Dungeon Crawl Stone Soup (https://github.com/crawl/tiles, CC0) and
from the project's own pictures in art/painted/, which a recipe names painted/NAME.

    uv run --with pillow python scripts/build_tokens.py PATH_OF_THE_TILES

The recipes of the monsters are kept by hand in tokens.json. Run this again after changing one,
or a tile that likeness.py uses: it puts into the picture just the tiles that are in use. A tile
that the project lists as of unknown license is refused."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import re
import subprocess
from pathlib import Path

from PIL import Image

from glitnir_mcp import likeness, tokens

COMMIT = "a6ea1655db5c044829d9eea19a232fa6fcac87b0"
RELEASE = "releases/Nov-2015"
# The folder of the project's own pictures, and the start of their names.
ART = Path(__file__).resolve().parent.parent / "art"
PAINTED = "painted/"

# Tiles that go by another name here, because theirs is a character of a book or a game: the name
# here -> the start of the SHA-256 of the file, which lies in the same folder.
RENAMED = {
    "player/body/green_tunic": "b0414a8a210dbabb",
    "player/body/mail_coat": "7b8925650b014a24",
    "player/body/caped_coat": "ba5c5ec9672a9e1e",
    "player/hair/auburn": "61b4e6c5f07af4e3",
    "player/hair/long_black": "659306f3519662fb",
    "player/hair/short_brown": "1f32e440b12882ae",
    "player/hair/curly_brown": "3e3901db797ed204",
    "player/hair/long_yellow": "dddb02c871a7a64c",
    "player/hair/curly_gold": "b389676cc62a675d",
    "player/hair/curly_tan": "508a978a72a18ec6",
    "player/hair/red_brown": "6d03ee6579073f17",
    "player/beard/red": "f99cb6180bad2313",
    "player/head/wide_gray_hat": "6949d2e2500fce4f",
    "player/head/small_helm": "a4210efacc5e0839",
    "player/head/crested_helm": "437ef1f20ac946df",
    "mon/demons/horned_fire_fiend": "31cb5cfe8bbe766b",
    "mon/jester_red": "a80f9919d5564e97",
    "mon/unique/cloaked_ratman": "1ffc2352bd7ab097",
    "mon/unique/flame_spirit": "f837bd75dc909d21",
    "mon/unique/purple_ooze_mound": "6f0e228b63b29f42",
    "mon/unique/ogre_sorceress": "6d2c708fd7954236",
    "mon/unique/spined_lizard": "908d256039b4c7d9",
    "mon/unique/beast_headed_brute": "e378fe8ba3ec3bad",
    "mon/unique/great_serpent": "9d85e188d5f4d717",
    "mon/unique/pink_beast": "ed8fe584ad5882d7",
    "mon/unique/green_troll": "eeae398a01664839",
    "mon/sprint/winged_demoness": "12cf263e4a4143c4",
    "releases/Ancient/Oct-5-2010/dc-mon/unique/red_naga": "5693a3b701fd8818",
    "releases/Ancient/Oct-5-2010/dc-mon/unique/bald_orc": "c7b8018e0765e28b",
    "releases/Ancient/Oct-5-2010/dc-mon/unique/ogre_woman": "f5d0f99f489d76fd",
    "releases/Ancient/Oct-5-2010/dc-mon/unique/hooded_goblin": "5b45239afa4ca420",
    "releases/Ancient/Oct-5-2010/dc-mon/unique/eyepatch_orc": "a4ace60c5da13a7b",
    "releases/Ancient/Oct-5-2010/dc-mon/demons/gray_flesh_mass": "8e9fadae4fa83f0d",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tiles", type=Path, help=f"a clone of crawl/tiles at {COMMIT[:8]}")
    folder: Path = parser.parse_args().tiles
    head = subprocess.run(
        ["git", "-C", str(folder), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if head != COMMIT:
        raise SystemExit(f"The tiles are at {head[:8]}, not {COMMIT[:8]}.")
    monsters = tokens.table()["monsters"]
    names = sorted(_in_use(monsters))
    images = [_read(folder, name) for name in names]
    _write_atlas(images)
    _write_table(names, [n for n, i in zip(names, images, strict=True) if i.height > 32], monsters)
    print(f"{len(names)} tiles, {tokens.ATLAS.stat().st_size} bytes")


def _in_use(monsters: dict[str, dict[str, object]]) -> set[str]:
    used = {
        tokens.layer_tile(layer)
        for row in monsters.values()
        if row["recipe"]
        for layer in row["recipe"]["layers"]  # type: ignore[index]
    }
    used.update(likeness.tiles_besides_the_monsters())
    # Everyone that can be put together: the name picks hair and clothes among what there is.
    weapons = sorted(likeness.WEAPONS)
    people = itertools.product(
        likeness.SPECIES,
        (*likeness.CLASSES, None),
        (None, *likeness.ARMORS),
        (False, True),
        "mf",
        range(6),
    )
    for n, (species, klass, armor, shield, sex, variant) in enumerate(people):
        recipe = likeness.person(
            likeness.Sheet(
                f"P{n}",
                species=species,
                class_=klass,
                ancestry=likeness.ANCESTRIES[n % len(likeness.ANCESTRIES)],
                armor=armor,
                shield=shield,
                weapons=(weapons[n % len(weapons)],),
                sex=sex,
                variant=variant,
            )
        )
        assert recipe is not None
        used.update(tokens.layer_tile(layer) for layer in recipe["layers"])
    return used


def _read(folder: Path, name: str) -> Image.Image:
    if name.startswith(PAINTED):
        return _tile(name, ART / f"{name}.png")
    path = folder / (name if name.startswith("releases/") else f"{RELEASE}/{name}")
    if name in RENAMED:
        same = [
            file
            for file in path.parent.glob("*.png")
            if hashlib.sha256(file.read_bytes()).hexdigest().startswith(RENAMED[name])
        ]
        if not same:
            raise SystemExit(f"{name}: no file of its folder has its content")
        path = same[0]
    else:
        path = path.with_name(f"{path.name}.png")
    if os.path.basename(path) in _unknown(folder):
        raise SystemExit(f"{name}: of unknown license, not to be used")
    return _tile(name, path)


def _tile(name: str, path: Path) -> Image.Image:
    image = Image.open(path).convert("RGBA")
    if image.width != tokens.CELL_WIDE or image.height not in (32, tokens.CELL_HIGH):
        raise SystemExit(f"{name}: {image.size}, not a tile that fits the atlas")
    empty = image.getchannel("A").point(lambda a: 255 if a == 0 else 0)
    image.paste((0, 0, 0, 0), mask=empty)
    return image


def _unknown(folder: Path) -> set[str]:
    listed = (folder / "TILES_UNDER_UNKNOWN_LICENSE.md").read_text(encoding="utf-8")
    return {os.path.basename(p) for p in re.findall(r"[A-Za-z0-9_\-/]+\.png", listed)}


def _write_atlas(images: list[Image.Image]) -> None:
    rows = -(-len(images) // tokens.IN_A_ROW)
    atlas = Image.new("RGBA", (tokens.IN_A_ROW * tokens.CELL_WIDE, rows * tokens.CELL_HIGH))
    for i, image in enumerate(images):
        left = i % tokens.IN_A_ROW * tokens.CELL_WIDE
        floor = (i // tokens.IN_A_ROW + 1) * tokens.CELL_HIGH
        atlas.paste(image, (left, floor - image.height))
    atlas.save(tokens.ATLAS, optimize=True)


def _write_table(names: list[str], tall: list[str], monsters: dict[str, object]) -> None:
    # One line a monster, so that a change of one reads as one.
    rows = ",\n".join(f"{json.dumps(k)}:{_compact(v)}" for k, v in monsters.items())
    tokens.TABLE.write_text(
        f'{{"tiles":{_compact(names)},\n"tall":{_compact(tall)},\n"monsters":{{\n{rows}\n}}}}\n',
        encoding="utf-8",
    )


def _compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


if __name__ == "__main__":
    main()
