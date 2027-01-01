"""Pictures of the built-in maps, which the page of a fight shows as the ground.

Whoever runs the server puts them in a folder, ``NAME.webp`` or ``NAME.png``: the map from
straight above, its squares and nothing else. The folder is read once, at start, so a file that
is found to be wrong stops the server there, and no request ever reaches the disk. The same map in
another look, such as under snow, is ``moods/NAME.LOOK.webp`` in that folder. A picture holds
nothing of a campaign: anybody may fetch it, at an address that changes with the picture."""

from __future__ import annotations

import struct
import zlib
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import cast, get_args

from dnd5e_engine import GridScene

from glitnir_mcp.maps import Look, MapName, battle_map

_KINDS = {".png": "image/png", ".webp": "image/webp"}
_MOST_BYTES = 4 * 1024 * 1024
# A side. A telephone holds four bytes for each pixel of a picture it shows.
_MOST_PIXELS = 4096


class PictureError(Exception):
    """Why the folder of pictures can't be used, in words for whoever runs the server."""


@dataclass(frozen=True)
class Picture:
    content: bytes
    kind: str
    # Of its bytes. It is its ETag, and its start is part of its file name.
    digest: str
    file: str


@dataclass(frozen=True)
class Pictures:
    # By the map and its look, which is empty for the usual one.
    of_maps: Mapping[tuple[MapName, str], Picture]

    @property
    def digest(self) -> str:
        """Of all of them, and of which map each is: a page drawn with others is another page."""
        return sha256(" ".join(p.file for p in self.of_maps.values()).encode()).hexdigest()[:16]

    def find(self, map_name: str | None, look: str, scene: GridScene) -> Picture | None:
        """The picture of the ground a fight stands on: of a built-in map, as the library has it
        now. A fight keeps its ground, which a later change to the library leaves as it was.
        Without one in this ``look`` it is the usual one."""
        name = cast(MapName, map_name)
        found = self.of_maps.get((name, look)) or self.of_maps.get((name, ""))
        if found is None or scene != battle_map(name, distance_ft=30).scene:
            return None
        return found


NONE = Pictures({})
# Where the pages serve them, below their own address.
MAPS = "map/"
# For the page that is being drawn.
IN_USE: ContextVar[Pictures] = ContextVar("pictures", default=NONE)


def load(folder: Path) -> Pictures:
    """The pictures in ``folder`` and in its ``moods``, each checked. Files of other kinds are left
    alone."""
    maps: tuple[MapName, ...] = get_args(MapName)
    looks: tuple[Look, ...] = get_args(Look)
    found = _all_in(
        folder,
        {str(name): (name, "") for name in maps},
        "not the name of a built-in map. Name each picture NAME.webp or NAME.png, NAME one of: "
        f"{', '.join(maps)}.",
    )
    if not found:
        raise PictureError(f"no NAME.webp or NAME.png in the folder {folder}")
    if (moods := folder / "moods").is_dir():
        found |= _all_in(
            moods,
            {f"{name}.{look}": (name, look) for name in maps for look in looks},
            "not the name of a built-in map and a mood. Name each picture in moods NAME.MOOD.webp "
            f"or NAME.MOOD.png, such as gorge-bridge.snow.webp, MOOD one of: {', '.join(looks)}.",
        )
    return Pictures(found)


def _all_in(
    folder: Path, named: Mapping[str, tuple[MapName, str]], refusal: str
) -> dict[tuple[MapName, str], Picture]:
    try:
        files = sorted(
            file
            for file in folder.iterdir()
            if file.suffix.lower() in _KINDS and not file.name.startswith(".")
        )
    except OSError as error:
        raise PictureError(f"can't read the folder {folder}: {error.strerror}") from error
    found: dict[tuple[MapName, str], Picture] = {}
    for file in files:
        what = named.get(file.stem)
        if what is None or file.suffix not in _KINDS:
            raise PictureError(f"{file.name}: {refusal}")
        if what in found:
            raise PictureError(f"{file.stem} has two pictures, a .png and a .webp. Leave one.")
        found[what] = _read(file, what[0])
    return found


def _read(file: Path, name: MapName) -> Picture:
    try:
        if file.stat().st_size > _MOST_BYTES:
            raise PictureError(f"{file.name}: larger than {_MOST_BYTES // 1024 // 1024} MB")
        content = file.read_bytes()
    except OSError as error:
        raise PictureError(f"{file.name}: can't be read: {error.strerror}") from error
    suffix = file.suffix
    header = _png(content) if suffix == ".png" else _webp(content)
    if header is None:
        raise PictureError(f"{file.name}: not a whole {suffix[1:].upper()} picture")
    wide, high, moves = header
    if moves:
        raise PictureError(f"{file.name}: an animation, but a picture has to stand still")
    if max(wide, high) > _MOST_PIXELS:
        raise PictureError(
            f"{file.name}: {wide} x {high} pixels, more than {_MOST_PIXELS} on a side"
        )
    scene = battle_map(name, distance_ft=30).scene
    side = wide // scene.width
    if not side or (wide, high) != (side * scene.width, side * scene.height):
        raise PictureError(
            f"{file.name}: {wide} x {high} pixels, but the map is {scene.width} squares wide and "
            f"{scene.height} high, so the picture must be {scene.width} x {scene.height} times "
            f"the same number of pixels, such as {64 * scene.width} x {64 * scene.height}."
        )
    digest = sha256(content).hexdigest()
    return Picture(content, _KINDS[suffix], digest, f"{file.stem}.{digest[:16]}{suffix}")


def _png(content: bytes) -> tuple[int, int, bool] | None:
    """Width, height and whether it moves, or None for anything but a whole PNG: each chunk
    there and intact."""
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    at, size, painted, moves = 8, None, False, False
    while at + 12 <= len(content):
        length, kind = struct.unpack_from(">I4s", content, at)
        end = at + 8 + length
        if end + 4 > len(content):
            return None
        if struct.unpack_from(">I", content, end)[0] != zlib.crc32(content[at + 4 : end]):
            return None
        if size is None:
            if kind != b"IHDR" or length != 13:
                return None
            size = struct.unpack_from(">II", content, at + 8)
        painted = painted or kind == b"IDAT"
        # The chunk that makes a PNG an animated one.
        moves = moves or kind == b"acTL"
        if kind == b"IEND":
            return (size[0], size[1], moves) if painted else None
        at = end + 4
    return None


def _webp(content: bytes) -> tuple[int, int, bool] | None:
    """Width, height and whether it moves, or None for what has no whole WebP header."""
    if len(content) < 30 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return None
    if struct.unpack_from("<I", content, 4)[0] + 8 > len(content):
        return None
    kind = content[12:16]
    if kind == b"VP8 " and content[23:26] == b"\x9d\x01\x2a":
        wide, high = struct.unpack_from("<HH", content, 26)
        return wide & 0x3FFF, high & 0x3FFF, False
    if kind == b"VP8L" and content[20] == 0x2F:
        bits = struct.unpack_from("<I", content, 21)[0]
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1, False
    # The extended form, which says so of an animation.
    if kind == b"VP8X":
        wide, high = (int.from_bytes(content[i : i + 3], "little") + 1 for i in (24, 27))
        return wide, high, bool(content[20] & 0x02)
    return None


__all__ = ["IN_USE", "MAPS", "NONE", "Picture", "PictureError", "Pictures", "load"]
