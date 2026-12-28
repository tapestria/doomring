"""Draws the pictures of creatures from small tiles, with the standard library alone.

A recipe names tiles of ``tokens.png`` and says what to do with them: lay them over one another,
turn or wash their colors, take parts, put several animals in one square. ``tokens.json`` lists the
tiles in the order they have there, and the recipe of each monster of the rules.
``scripts/build_tokens.py`` makes both files. The tiles named ``painted/...`` are the project's own,
the rest are public domain (CC0): see the NOTICE.

The rules of a recipe, all but ``layers`` left out where they aren't wanted:

- ``layers``: tiles from the bottom up, or parts of them as ``{"tile", "crop", "at", "flip"}``
- ``layer_shift``: tile to a turn of its colors, ``shift`` the same for the whole picture
- ``tint``: a color that multiplies, so that a gray tile gets a color
- ``wash``: ``{"to", "k", "only"}``, toward one color with the dark and light parts kept
- ``stripes``: a color of dark bands
- ``copies``: ``[x, y, size]`` for each animal of a swarm
- ``scale`` and ``squash``: smaller or larger than the tile is
- ``shadow``: ``"keep"`` where no shadow is painted into the tiles, so that no black is dropped
"""

from __future__ import annotations

import colorsys
import json
import struct
import zlib
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

type Pixel = tuple[int, int, int, int]
type Rows = list[list[Pixel]]
type Color = tuple[int, int, int]
type Recipe = Mapping[str, Any]

_HERE = Path(__file__).parent
ATLAS = _HERE / "tokens.png"
TABLE = _HERE / "tokens.json"

# A cell of the atlas. A tile is 32 or 48 high and stands on the floor of its cell.
CELL_WIDE, CELL_HIGH, IN_A_ROW = 32, 48, 32
_CLEAR: Pixel = (0, 0, 0, 0)

# The finished picture is a square of this side. The creature fits a box of ``BOX`` pixels in it,
# and its feet stand on the line ``FEET``; a creature that lies is in the middle. What is left
# around it takes the black edge and, for a large creature, the edge in its side's color.
PICTURE, BOX, FEET = 128, 104, 119
_EDGE = 4


@dataclass(frozen=True)
class Sprite:
    rows: Rows
    # The height of the frame the creature was drawn in, and how much larger or smaller than
    # that frame it is meant to be. Both decide how much room it gets in its square.
    frame: int
    grow: tuple[float, float]


# ── the tiles ────────────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def table() -> dict[str, Any]:
    """``tiles``, ``tall`` and ``monsters``, as ``tokens.json`` has them."""
    loaded: dict[str, Any] = json.loads(TABLE.read_text(encoding="utf-8"))
    return loaded


@lru_cache(maxsize=1)
def _atlas() -> tuple[int, bytes]:
    """All tiles, as bytes: as tuples they would take 60 MB for as long as the server runs."""
    wide, _, pixels = _unpacked(ATLAS.read_bytes())
    return wide, pixels


@lru_cache(maxsize=1)
def _places() -> dict[str, int]:
    return {name: i for i, name in enumerate(table()["tiles"])}


def layer_tile(layer: str | Mapping[str, Any]) -> str:
    return layer if isinstance(layer, str) else str(layer["tile"])


def has_tiles(recipe: Recipe) -> bool:
    """Whether every tile the recipe asks for is there: a table of another version may name
    one that this one hasn't."""
    places = _places()
    return all(layer_tile(layer) in places for layer in recipe["layers"])


def tile(name: str) -> Rows:
    at = _places()[name]
    left, high = at % IN_A_ROW * CELL_WIDE, CELL_HIGH if name in table()["tall"] else 32
    bottom = (at // IN_A_ROW + 1) * CELL_HIGH
    wide, pixels = _atlas()
    return [
        _pixels(pixels[(y * wide + left) * 4 : (y * wide + left + CELL_WIDE) * 4])
        for y in range(bottom - high, bottom)
    ]


# ── PNG ──────────────────────────────────────────────────────────────────────


def _unfilter(how: int, row: bytearray, last: bytearray) -> None:
    for x in range(len(row)):
        left, up = row[x - 4] if x > 3 else 0, last[x]
        if how == 1:
            up = left
        elif how == 3:
            up = (left + up) // 2
        elif how == 4:
            corner = last[x - 4] if x > 3 else 0
            guess = left + up - corner
            a, b, c = abs(guess - left), abs(guess - up), abs(guess - corner)
            up = left if a <= b and a <= c else up if b <= c else corner
        row[x] = (row[x] + up) & 255


def _pixels(line: bytes | bytearray) -> list[Pixel]:
    return list(zip(line[0::4], line[1::4], line[2::4], line[3::4], strict=True))


def read_png(content: bytes) -> Rows:
    """The pixels of an RGBA PNG of 8 bits that isn't interlaced, as ``write_png`` and the
    build script make them."""
    wide, high, pixels = _unpacked(content)
    return [_pixels(pixels[y * wide * 4 : (y + 1) * wide * 4]) for y in range(high)]


def _unpacked(content: bytes) -> tuple[int, int, bytes]:
    """The width, the height and four bytes a pixel, row after row."""
    at, data, wide, high = 8, b"", 0, 0
    while at < len(content):
        length, kind = struct.unpack_from(">I4s", content, at)
        body = content[at + 8 : at + 8 + length]
        if kind == b"IHDR":
            wide, high, bits, color, _, _, interlaced = struct.unpack(">IIBBBBB", body)
            if (bits, color, interlaced) != (8, 6, 0):
                raise ValueError("not an 8-bit RGBA picture")
        elif kind == b"IDAT":
            data += body
        at += length + 12
    data = zlib.decompress(data)
    line = wide * 4 + 1
    pixels = bytearray()
    last = bytearray(wide * 4)
    for y in range(high):
        how, row = data[y * line], bytearray(data[y * line + 1 : (y + 1) * line])
        if how:
            _unfilter(how, row, last)
        pixels += row
        last = row
    return wide, high, bytes(pixels)


def write_png(rows: Rows) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    header = struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 6, 0, 0, 0)
    data = b"".join(b"\x00" + bytes(v for pixel in row for v in pixel) for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(data, 9))
        + chunk(b"IEND", b"")
    )


# ── colors ───────────────────────────────────────────────────────────────────


def _each(rows: Rows, change: Any) -> Rows:
    """Every pixel that can be seen, changed. Tiles have few colors, so each is worked out once."""
    done: dict[Pixel, Pixel] = {}
    out = []
    for row in rows:
        new = []
        for pixel in row:
            if pixel[3] and pixel not in done:
                done[pixel] = change(pixel)
            new.append(done[pixel] if pixel[3] else pixel)
        out.append(new)
    return out


def shift(rows: Rows, by: Mapping[str, float]) -> Rows:
    """Turns the hue and scales saturation and lightness. With ``near``, only the colors close
    to that hue change, so that one part of a creature turns and the rest stays."""
    near = by.get("near")

    def turned(pixel: Pixel) -> Pixel:
        r, g, b, a = pixel
        hue, light, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        if near is not None and (sat < 0.25 or abs((hue * 360 - near + 540) % 360 - 180) > 30):
            return pixel
        hue = (hue + by.get("hue", 0) / 360) % 1
        sat = min(1.0, max(0.0, sat * by.get("sat", 1)))
        light = min(1.0, max(0.0, light * by.get("light", 1)))
        red, green, blue = (round(v * 255) for v in colorsys.hls_to_rgb(hue, light, sat))
        return red, green, blue, a

    return _each(rows, turned)


def _luma(r: float, g: float, b: float) -> float:
    return r * 0.3 + g * 0.59 + b * 0.11


def wash(rows: Rows, to: Iterable[int], k: float) -> Rows:
    """Toward one color, dark and light parts kept: any creature can be icy or rusty."""
    color = list(to)
    lumas = [_luma(*p[:3]) for row in rows for p in row if p[3] > 40]
    # A dark robe has to turn as light as ice, too.
    seen = [v for v in lumas if v > 12]
    lift = min(1.8, max(1.0, _luma(*color) / max(sum(seen) / len(seen), 1))) if seen else 1.0

    def washed(pixel: Pixel) -> Pixel:
        light = min(255.0, _luma(*pixel[:3]) * lift)
        out = []
        for old, new in zip(pixel[:3], color, strict=True):
            aim = light / 128 * new if light < 128 else new + (light - 128) / 127 * (255 - new)
            out.append(int(min(255.0, max(0.0, old * (1 - k) + aim * k))))
        return out[0], out[1], out[2], pixel[3]

    return _each(rows, washed)


def _tinted(rows: Rows, color: Iterable[int]) -> Rows:
    by = list(color)

    def tinted(pixel: Pixel) -> Pixel:
        r, g, b = (int(v * c / 255) for v, c in zip(pixel[:3], by, strict=True))
        return r, g, b, pixel[3]

    return _each(rows, tinted)


def gray(rows: Rows) -> Rows:
    def grayed(pixel: Pixel) -> Pixel:
        light = min(255, int(int(_luma(*pixel[:3])) * 0.75 + 30))
        return light, light, light, pixel[3]

    return _each(rows, grayed)


# ── shapes ───────────────────────────────────────────────────────────────────


def _blank(wide: int, high: int) -> Rows:
    return [[_CLEAR] * wide for _ in range(high)]


def _over(top: Pixel, under: Pixel) -> Pixel:
    a = top[3]
    if a == 255 or not under[3]:
        return top
    if not a:
        return under
    kept = under[3] * (255 - a) / 255
    alpha = a + kept
    r, g, b = (round((t * a + u * kept) / alpha) for t, u in zip(top[:3], under[:3], strict=True))
    return r, g, b, round(alpha)


def _lay(canvas: Rows, image: Rows, left: int, top: int) -> None:
    for y, row in enumerate(image, top):
        if 0 <= y < len(canvas):
            for x, pixel in enumerate(row, left):
                if pixel[3] and 0 <= x < len(canvas[y]):
                    canvas[y][x] = _over(pixel, canvas[y][x])


def _cut(rows: Rows, box: Iterable[int]) -> Rows:
    left, top, right, bottom = box
    return [
        [
            rows[y][x] if 0 <= y < len(rows) and 0 <= x < len(rows[y]) else _CLEAR
            for x in range(left, right)
        ]
        for y in range(top, bottom)
    ]


def _cropped(rows: Rows) -> Rows:
    """Down to the creature."""
    ys = [y for y, row in enumerate(rows) if any(p[3] > 40 for p in row)]
    if not ys:
        return rows
    xs = [x for x in range(len(rows[0])) if any(row[x][3] > 40 for row in rows)]
    return _cut(rows, (xs[0], ys[0], xs[-1] + 1, ys[-1] + 1))


def _without_shadow(rows: Rows) -> Rows:
    """Drops the hard black shadow that is painted into many tiles: black joined to the empty
    outside, more than one pixel from any colored pixel, so that the outline stays."""
    high, wide = len(rows), len(rows[0])
    solid = [[p[3] > 40 for p in row] for row in rows]
    black = [[solid[y][x] and max(rows[y][x][:3]) <= 4 for x in range(wide)] for y in range(high)]
    near = [[False] * wide for _ in range(high)]
    for y in range(high):
        for x in range(wide):
            if solid[y][x] and not black[y][x]:
                for v in range(max(0, y - 1), min(high, y + 2)):
                    for u in range(max(0, x - 1), min(wide, x + 2)):
                        near[v][u] = True
    free = [
        [not solid[y][x] or (black[y][x] and not near[y][x]) for x in range(wide)]
        for y in range(high)
    ]
    todo = deque(
        (y, x)
        for y in range(high)
        for x in range(wide)
        if free[y][x] and (not solid[y][x] or y in (0, high - 1) or x in (0, wide - 1))
    )
    seen: set[tuple[int, int]] = set()
    while todo:
        y, x = todo.popleft()
        if (y, x) in seen:
            continue
        seen.add((y, x))
        for v, u in ((y, x + 1), (y + 1, x), (y, x - 1), (y - 1, x)):
            if 0 <= v < high and 0 <= u < wide and free[v][u] and (v, u) not in seen:
                todo.append((v, u))
    return [
        [_CLEAR if (y, x) in seen and solid[y][x] else rows[y][x] for x in range(wide)]
        for y in range(high)
    ]


def _striped(rows: Rows, color: Iterable[int]) -> Rows:
    r, g, b = color
    return [
        [
            (r, g, b, p[3]) if (x + (y // 3) % 2) % 4 == 0 and p[3] > 40 and max(p[:3]) > 60 else p
            for x, p in enumerate(row)
        ]
        for y, row in enumerate(rows)
    ]


# ── sizes ────────────────────────────────────────────────────────────────────

# Every change of size takes each pixel eight by eight and averages those that fall into one new
# pixel, which keeps the pixel art sharp.
_FINE = 8


def _weights(old: int, new: int) -> list[tuple[tuple[int, int], ...]]:
    """For each new pixel along one side, the old ones it takes and how many eighths of each."""
    scale = old * _FINE / new
    reach = max(scale, 1.0)
    out = []
    for i in range(new):
        center = (i + 0.5) * scale
        first = max(int(center - reach / 2 + 0.5), 0)
        last = min(int(center + reach / 2 + 0.5), old * _FINE)
        counts: dict[int, int] = {}
        for fine in range(first, last):
            if -0.5 < (fine - center + 0.5) / reach <= 0.5:
                counts[fine // _FINE] = counts.get(fine // _FINE, 0) + 1
        out.append(tuple(counts.items()))
    return out


def _mixed(line: list[Pixel], taken: tuple[tuple[int, int], ...]) -> Pixel:
    if len(taken) == 1:
        return line[taken[0][0]]
    total = sum(n for _, n in taken)
    r, g, b, a = (
        (2 * sum(line[i][c] * n for i, n in taken) + total) // (2 * total) for c in range(4)
    )
    return r, g, b, a


def _premultiplied(value: int, alpha: int) -> int:
    both = value * alpha + 128
    return ((both >> 8) + both) >> 8


def _resized(rows: Rows, wide: int, high: int) -> Rows:
    # With the colors weighted by how solid they are, or empty pixels would darken the rest.
    weighted = [[(*(_premultiplied(v, p[3]) for v in p[:3]), p[3]) for p in row] for row in rows]
    across = _weights(len(rows[0]), wide)
    narrow = [[_mixed(row, taken) for taken in across] for row in weighted]  # type: ignore[arg-type]
    columns = [list(column) for column in zip(*narrow, strict=True)]
    done: dict[tuple[tuple[int, int], ...], list[Pixel]] = {}
    out = []
    for taken in _weights(len(rows), high):
        if taken not in done:
            done[taken] = [_plain(_mixed(column, taken)) for column in columns]
        out.append(done[taken])
    return out


def _plain(pixel: Pixel) -> Pixel:
    r, g, b, a = pixel
    if a in (0, 255):
        return pixel
    return min(255, r * 255 // a), min(255, g * 255 // a), min(255, b * 255 // a), a


def _swarm(one: Rows, copies: Iterable[Iterable[float]]) -> Rows:
    creature = _cropped(one)
    wide, high = len(creature[0]), len(creature)
    canvas = _blank(256, 256)
    for x, y, size in sorted(copies, key=lambda c: list(c)[1]):
        k = 256 * size / (max(wide, high) * _FINE)
        image = _resized(creature, round(wide * _FINE * k), round(high * _FINE * k))
        left = max(0, min(256 - len(image[0]), round(256 * x - len(image[0]) / 2)))
        top = max(0, min(256 - len(image), round(256 * y - len(image) / 2)))
        _lay(canvas, image, left, top)
    return canvas


# ── drawing ──────────────────────────────────────────────────────────────────


def _layer(layer: str | Mapping[str, Any], recipe: Recipe) -> tuple[Rows, Any]:
    """One layer, and where it goes if it says so."""
    part: Mapping[str, Any] = {} if isinstance(layer, str) else layer
    name = layer_tile(layer)
    rows = tile(name)
    if by := recipe.get("layer_shift", {}).get(name):
        rows = shift(rows, by)
    washed = recipe.get("wash") or {}
    if name in washed.get("only", ()):
        rows = wash(rows, washed["to"], washed.get("k", 0.6))
    if part.get("crop"):
        rows = _cut(rows, part["crop"])
    if part.get("flip"):
        rows = [row[::-1] for row in rows]
    return rows, part.get("at")


def _painted(recipe: Recipe) -> Rows:
    """The layers laid over one another, with their colors."""
    layers = [_layer(layer, recipe) for layer in recipe["layers"]]
    wide = max(len(rows[0]) for rows, _ in layers)
    high = max(len(rows) for rows, _ in layers)
    canvas = _blank(wide, high)
    for rows, at in layers:
        left, top = at or ((wide - len(rows[0])) // 2, high - len(rows))
        _lay(canvas, rows, left, top)
    if recipe.get("shift"):
        canvas = shift(canvas, recipe["shift"])
    if recipe.get("tint"):
        canvas = _tinted(canvas, recipe["tint"])
    if recipe.get("shadow") != "keep":
        canvas = _without_shadow(canvas)
    if recipe.get("stripes"):
        canvas = _striped(canvas, recipe["stripes"])
    washed = recipe.get("wash") or {}
    if washed and "only" not in washed:
        canvas = wash(canvas, washed["to"], washed.get("k", 0.6))
    return canvas


def draw(recipe: Recipe) -> Sprite:
    """The bare creature."""
    canvas = _painted(recipe)
    if recipe.get("copies"):
        return Sprite(_swarm(canvas, recipe["copies"]), 256, (1.0, 1.0))
    scale = recipe.get("scale") or 1
    across, up = recipe.get("squash") or (1, 1)
    grow = (scale * across, scale * up)
    frame = len(canvas)
    if grow == (1, 1):
        return Sprite(canvas, frame, grow)
    # Kept four times as large, so that the fitting doesn't soften a picture twice.
    wide, high = len(canvas[0]), len(canvas)
    canvas = _resized(canvas, round(wide * 4 * grow[0]), round(high * 4 * grow[1]))
    return Sprite(canvas, frame * 4, grow)


def fitted(sprite: Sprite, box: float, *, grown: bool = True) -> Rows:
    """The creature alone, sized for a box of ``box`` pixels. A small one (a bat in its tile) is
    enlarged by at most 1.3 times as much as its neighbours, so that it stays small."""
    creature = _cropped(sprite.rows)
    wide, high = len(creature[0]), len(creature)
    across, up = sprite.grow if grown else (1.0, 1.0)
    k = min(box * across / wide, box * up / high, box / sprite.frame * 1.3)
    k = min(k, box * 1.04 / wide, box * 1.06 / high)  # never far out of the box
    return _resized(creature, max(1, round(wide * k)), max(1, round(high * k)))


def _grown(solid: list[list[bool]], by: int) -> list[list[bool]]:
    def along(line: list[bool]) -> list[bool]:
        return [any(line[max(0, i - by) : i + by + 1]) for i in range(len(line))]

    wide = [along(row) for row in solid]
    return [
        list(row) for row in zip(*(along(list(c)) for c in zip(*wide, strict=True)), strict=True)
    ]


def _edged(rows: Rows, color: Color) -> Rows:
    """An edge of one color around the creature, on a canvas of the same size."""
    edge = _grown([[p[3] > 90 for p in row] for row in rows], _EDGE)
    ink = (*color, 255)
    return [
        [_over(p, ink) if near else p for p, near in zip(row, line, strict=True)]
        for row, line in zip(rows, edge, strict=True)
    ]


@lru_cache(maxsize=512)
def picture(
    token: str, rim: Color | None = None, *, lying: bool = False, dead: bool = False
) -> bytes:
    """The PNG the page shows, ``PICTURE`` pixels on each side: the creature with its black edge.

    ``token``: a recipe as JSON. ``rim``: a second edge, in the side's color, for one that hides
    much of its base. ``lying``: down, on its side. ``dead``: gray."""
    sprite = draw(json.loads(token))
    body = fitted(sprite, BOX, grown=not lying)
    if dead:
        body = gray(body)
    if lying:
        body = [list(row) for row in zip(*body, strict=True)][::-1]
    canvas = _blank(PICTURE, PICTURE)
    left = (PICTURE - len(body[0])) // 2
    top = (PICTURE - len(body)) // 2 if lying else FEET - len(body)
    _lay(canvas, body, left, max(0, top))
    canvas = _edged(canvas, (0, 0, 0))
    return write_png(_edged(canvas, rim) if rim else canvas)


__all__ = [
    "ATLAS",
    "BOX",
    "CELL_HIGH",
    "CELL_WIDE",
    "FEET",
    "IN_A_ROW",
    "PICTURE",
    "TABLE",
    "Color",
    "Recipe",
    "Sprite",
    "draw",
    "fitted",
    "has_tiles",
    "layer_tile",
    "picture",
    "read_png",
    "table",
    "write_png",
]
