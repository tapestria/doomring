"""The colors a battle map has on the page of a fight: one set for each built-in map, and a
plain one for a map from elsewhere."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from glitnir_mcp.maps import MapName

# What the ground that costs double movement looks like.
Slow = Literal["brush", "chasm", "mud", "rubble", "water"]
# Column and row of the first cell, then how many columns and rows.
Patch = tuple[int, int, int, int]


@dataclass(frozen=True)
class Theme:
    floor: str
    slow: str
    solid: str
    # Tables, crates and other low cover.
    low: str
    slow_is: Slow = "rubble"
    # Ground below the map's own, where it is of another kind.
    below: str | None = None
    # What is laid over the floor, such as the planks of a bridge.
    laid: str | None = None
    laid_at: tuple[Patch, ...] = ()
    # Whether the floor is of planks, and whether what is laid over it is.
    planks: bool = False
    laid_planks: bool = True
    # Whether what blocks the way are trees or rocks, and no walls.
    round: bool = False
    # What the legend calls what blocks the way, where neither of the two says it.
    solid_is: str = ""
    # What it calls the slow ground, where that is more than it looks like.
    slow_called: str = ""
    # Where the slow ground is water in some places alone: these, and the color and the name of
    # the rest, which is drawn as brush.
    water_at: tuple[Patch, ...] = ()
    dry: str = ""
    dry_called: str = ""


_WOOD = "#a87c4f"
_PLAIN = Theme("#b5ab99", "#93866f", "#403b36", "#8a6a48")
_THEMES: dict[MapName, Theme] = {
    "open-field": Theme("#a3b377", "#7f9258", "#4f5a3a", "#8a7a5c", "brush", round=True),
    "forest-road": Theme(
        "#93a768", "#74894c", "#3f5b36", "#8a6f4d", "brush",
        laid="#bda57c", laid_at=((0, 6, 26, 4),), laid_planks=False, round=True,
    ),
    "river-crossing": Theme(
        "#a0b173", "#5f9db5", "#6b6a5f", "#87765a", "water",
        laid=_WOOD, laid_at=((8, 5, 4, 2),), round=True,
    ),
    "cave": Theme("#a0958a", "#5a8a99", "#3a3430", "#77695c", "water"),
    "dungeon-rooms": Theme("#aca598", "#8b8272", "#3b3a40", "#86694a"),
    "temple-hall": Theme("#c4b99f", "#9e917a", "#4d463c", "#8f8878"),
    "tavern": Theme("#c0935f", "#9b7146", "#4a3222", "#7a4e2c", planks=True),
    "town-street": Theme("#b3aa9a", "#91856f", "#6a4a3a", "#8a6238"),
    "camp": Theme("#aeb07a", "#83904f", "#5a4630", "#8c6b45", "brush"),
    "crypt": Theme("#a29c90", "#7f796c", "#322f33", "#77737c"),
    "castle-courtyard": Theme("#b0a68f", "#5b8a99", "#474440", "#8a6a45", "water"),
    "ship-deck": Theme("#b98a58", "#33789a", "#4d3320", "#7d5733", "water", planks=True),
    "gorge-bridge": Theme(
        "#a5b077", "#5a5148", "#6c665c", "#867a66", "chasm",
        laid=_WOOD, laid_at=((9, 2, 7, 1), (10, 8, 6, 2)), round=True,
    ),
    "mine": Theme("#a48c6c", "#86704f", "#3a2f25", "#7b5a38"),
    "swamp": Theme("#a3ac6c", "#6d7648", "#39482b", "#7d6a48", "mud", round=True),
    "rooftops": Theme(
        "#b5705a", "#8f5746", "#46353a", "#7d5140", below="#7b7d84",
        laid="#cfa669", laid_at=((8, 2, 2, 1), (3, 5, 1, 2), (16, 5, 1, 2), (8, 10, 2, 1)),
    ),
    "sewer": Theme("#9da097", "#73834a", "#343836", "#74776f", "water"),
    "arena": Theme("#dbc08a", "#bb9e68", "#725a3a", "#9c7a4e"),
    "throne-room": Theme(
        "#b3a69c", "#8d8177", "#3b3541", "#82705f",
        laid="#97504f", laid_at=((8, 5, 3, 9),), laid_planks=False,
    ),
    "tower-stairs": Theme("#aba59b", "#878074", "#3d3934", "#866845"),
    "hilltop-ruin": Theme(
        "#9dae6d", "#7a8c50", "#5c5852", "#83796a", "brush", solid_is="Wall or tree"
    ),
    "buried-temple": Theme(
        "#c9aa74", "#a98a55", "#5a4a34", "#a8823c", slow_called="Loose sand"
    ),
    "red-canyon": Theme(
        "#cf9a66", "#5b3a34", "#7a3f30", "#a3805a", "chasm",
        laid=_WOOD, laid_at=((11, 5, 7, 2),), round=True,
    ),
    "deep-gate": Theme(
        "#8d8a99", "#5d5878", "#34313f", "#7a6a94", "chasm",
        laid="#a3a0ad", laid_at=((8, 5, 6, 2),), laid_planks=False,
    ),
    "spider-temple": Theme(
        "#928e9c", "#3f6f86", "#35313f", "#736a80", "water", slow_called="Water or webs"
    ),
    "oasis-camp": Theme(
        "#cfa46c", "#3f9088", "#6f5a35", "#8f6238", "water",
        round=True, solid_is="Palm, tent, rock or statue",
        water_at=((8, 4, 8, 6),), dry="#ad8748", dry_called="Sand, brush or fire",
    ),
    "bazaar-street": Theme(
        "#b98468", "#91674f", "#5e4a35", "#8a5a34",
        laid=_WOOD, laid_at=((6, 0, 2, 3), (15, 0, 2, 1), (5, 13, 2, 1), (15, 11, 2, 3)),
        solid_is="Statue, fountain or palm",
    ),
    "mushroom-market": Theme(
        "#8b8598", "#34608c", "#3b2f4c", "#7d5a3c", "water", solid_is="Rock or giant mushroom"
    ),
    "graveyard": Theme(
        "#87946a", "#66794a", "#55534f", "#8b8a84", "brush", solid_is="Wall, tomb or tree"
    ),
    "farmstead": Theme(
        "#a3b06f", "#5f9db5", "#6f5a3a", "#95713f", "water",
        solid_is="House or tree",
        water_at=((2, 12, 5, 5),), dry="#7f9258", dry_called="Bushes",
    ),
    "harbour": Theme(
        "#aca395", "#3f7590", "#6a4a3a", "#86663f", "water", solid_is="House, wall or crane"
    ),
    "snow-pass": Theme(
        "#dce3e8", "#a9c9d9", "#5c626b", "#8d979f", solid_is="Cliff, rock or tree",
        slow_called="Ice or bushes",
    ),
    "dragon-lair": Theme(
        "#6f6878", "#c4532b", "#332f38", "#a89c84", "water", solid_is="Rock", slow_called="Lava"
    ),
    "library": Theme(
        "#b98a5c", "#93704c", "#5d5751", "#74492b", planks=True, solid_is="Wall or bookshelf"
    ),
}  # fmt: skip


def theme_of(map_name: str | None) -> Theme:
    return next((theme for name, theme in _THEMES.items() if name == map_name), _PLAIN)


def shade(color: str, by: float) -> str:
    """Lighter for a ``by`` above 0, up to white at 1, and darker below it."""
    parts = [int(color[i : i + 2], 16) for i in (1, 3, 5)]
    toward = [round(p + (255 - p) * by) if by > 0 else round(p * (1 + by)) for p in parts]
    return "#" + "".join(f"{part:02x}" for part in toward)


__all__ = ["Slow", "Theme", "shade", "theme_of"]
