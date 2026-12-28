"""Draws a battle map and who stands on it as SVG, from the engine's grid alone.

Sizes are in units of the picture, 40 for each cell. Colors stand in attributes: the page's
Content-Security-Policy lets no style through that is written into it."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from html import escape
from itertools import count
from typing import Protocol

from dnd5e_engine import GridScene, parse_cell
from dnd5e_engine.spatial import GridTopology

from glitnir_mcp import tokens, traces
from glitnir_mcp.maps import span
from glitnir_mcp.themes import Patch, Slow, Theme, shade, theme_of
from glitnir_mcp.watching import Creature, Shown

_C = 40
# Room for the numbers of the columns and rows, which the chat names places by.
_EDGE = 32
# And for the ring of whoever acts, on the other two sides.
_RIM = 8
# A phone shows so many columns with letters that can be read. Of a bigger map, and of a field
# with nothing on it, only the part around the creatures and the spells is drawn.
_MOST_SHOWN = 26
_AROUND, _LEAST_SHOWN = 3, (14, 10)
_INK, _PAPER = "#1c1814", "#ffffff"
_OURS, _THEIRS = "#1f5fbf", "#b3261e"
# Under the picture of a creature, and under one of the dead.
_BASE, _BASE_DEAD = "#d6cbb0", "#807a6e"
_OURS_DEAD, _THEIRS_DEAD = "#466696", "#995148"
_STRUCK = "#cd1e19"
_FULL, _HURT, _BADLY = "#5adc5a", "#ffaa1e", "#ff3c28"
_TURN = "#ffc933"
# What tells spells on the ground apart, also for eyes that don't tell colors apart: more dashes
# than colors, so that twelve in a row differ.
_MAGIC = ("#7b3fb5", "#00798a", "#b5491c")
_DASHES = ("", "9 11", "0.1 8", "13 9 0.1 9")
# What a spell has put on one square.
_FORCE = "#a3195b"
# The look of the squares that no hero sees now: a tint, and fine dots on it that tell it from a
# floor that is dark by itself. No strokes: walls have those.
_UNSEEN_TINT, _UNSEEN_STRENGTH = "#1a1c28", 0.36
_UNSEEN_DOT, _UNSEEN_DOTS = _PAPER, 0.5
# From dot to dot, and how large one is.
_UNSEEN_GAP, _UNSEEN_SIZE = 8, 1.0

# The engine gives every creature ONE square, so a base covers no more. A larger creature is
# drawn larger, upward.
_GROW = {"large": 1.4, "huge": 1.65, "gargantuan": 1.9}
# The side of the image of a creature of one square. The creature fits a box of ``BOX`` of its
# ``PICTURE`` pixels, which shall take 0.86 of the square.
_IMAGE = 0.86 * _C * tokens.PICTURE / tokens.BOX
# How far down in the image the black edge below the feet ends.
_STANDS = (tokens.FEET + 4) / tokens.PICTURE
# A foe's Hit Points are never told, only these two steps.
_STEPS_OF_A_FOE = {"hurt": 0.8, "Bloodied": 0.4}

_Cell = tuple[int, int]


class Show(Protocol):
    """Takes the picture of a creature to the page, and tells its address there."""

    def __call__(
        self, token: str, rim: tokens.Color | None = None, *, lying: bool, dead: bool
    ) -> str: ...


@dataclass(frozen=True)
class _Ground:
    """The part of a map that is drawn, by column and row."""

    columns: range
    rows: range
    feet: dict[_Cell, int]
    solid: set[_Cell]
    slow: set[_Cell]
    # The part of it that isn't what the theme's slow ground is.
    dry: set[_Cell]
    low: set[_Cell]
    # The lower cell of a step, and the higher one it leads to.
    steps: dict[_Cell, _Cell]

    def height(self, cell: _Cell) -> int:
        return self.feet.get(cell, 0)

    def cells(self) -> Iterator[_Cell]:
        return ((x, y) for y in self.rows for x in self.columns)

    def __contains__(self, cell: _Cell) -> bool:
        return cell[0] in self.columns and cell[1] in self.rows


def picture(shown: Shown, show: Show, painted: str | None = None) -> str:
    """The map with everyone on it. ``painted``: the address of a picture of the whole ground,
    which then stands in place of the drawn one."""
    theme, ground = theme_of(shown.map_name), _ground(shown)
    left, top = ground.columns.start * _C, ground.rows.start * _C
    wide, high = len(ground.columns) * _C, len(ground.rows) * _C
    taken = {parse_cell(c.cell) for c in shown.creatures}
    patterns = "" if painted else f"{_slow_patterns(theme)}{_plank_pattern(theme)}"
    patterns += _unseen_pattern()
    parts = [
        f"<defs>{patterns}"
        f'<clipPath id="part"><path d="M{left} {top}h{wide}v{high}h{-wide}z"/></clipPath></defs>',
        '<g clip-path="url(#part)">',
        *(_marked(shown, ground, theme, painted) if painted else _drawn(shown, ground, theme)),
        "</g>",
        *_heights(ground, taken),
        *_column_numbers(ground),
        *_tokens(shown.creatures, show, ground.low & taken),
        *_forces(shown),
        # Last, so that the script can keep them in view over a map that is scrolled.
        f'<g class="rows">{"".join(_row_numbers(ground))}</g>',
    ]
    width, height = wide + _EDGE + _RIM, high + _EDGE + _RIM
    box = f"{left - _EDGE} {top - _EDGE} {width} {height}"
    return (
        f'<svg class="map" role="img" aria-label="The map of the fight. The list tells who '
        f'stands where." viewBox="{box}" width="{width}" height="{height}">'
        f"{''.join(parts)}</svg>"
    )


def _drawn(shown: Shown, ground: _Ground, theme: Theme) -> Iterator[str]:
    """The ground and all on it, in the map's colors."""
    yield from _floor(ground, theme, _traces(shown, ground))
    unseen = _out_of_sight(shown, ground)
    yield _unseen(unseen - ground.low)
    # Below all that blocks the way, which has to stay plain.
    yield from _magic(shown, ground)
    yield from _ledges(ground)
    yield from _low_things(ground, theme)
    # Such a thing fills most of its square and would hide the shade under it.
    yield _unseen(unseen & ground.low)
    yield from _solids(ground, theme)
    yield from _thin_walls(shown.scene, ground)


def _marked(shown: Shown, ground: _Ground, theme: Theme, painted: str) -> Iterator[str]:
    """The picture, and over it what a player has to know and a picture alone may not tell:
    the squares, what blocks, what gives cover, what slows and where the heights change."""
    here = set(ground.cells())
    # Seen while the picture loads, and if it doesn't.
    yield _fill(_path(here), theme.floor)
    yield (
        f'<image href="{painted}" width="{shown.scene.width * _C}" '
        f'height="{shown.scene.height * _C}" preserveAspectRatio="none"/>'
    )
    yield _traces(shown, ground)
    lines = _grid(ground)
    # A dark line and a light one in it: one of them shows on any ground.
    yield _line(lines, "#000000", 2, 0.3)
    yield _line(lines, _PAPER, 0.7, 0.25)
    yield _unseen(_out_of_sight(shown, ground))
    slow, low, solid = ground.slow & here - ground.solid, ground.low & here, ground.solid & here
    steps = [(a, b) for a, b in ground.steps.items() if a in ground]
    # Both sets of marks are on the page, and its switch says which shows: the calm ones leave
    # the picture to be seen, the full ones leave nobody to guess.
    yield _either(
        [
            _calm_waves(slow),
            *(_arrow(a, b, calm=True) for a, b in steps),
        ],
        [_waves(slow), *(_arrow(a, b) for a, b in steps)],
    )
    yield from _magic(shown, ground)
    yield _either(
        [
            *_ledges(ground, ticked=True, calm=True),
            _corners(low),
            _outline(solid, here, round_=theme.round),
        ],
        [*_ledges(ground, ticked=True), _fence(low, here), _wall(solid, here)],
    )


def legend(shown: Shown, *, painted: bool = False) -> list[tuple[str, str]]:
    """What the drawn part of the map has: a small picture and the words for each.
    ``painted``: whether the ground is a picture."""
    theme = theme_of(shown.map_name)
    ground = _ground(shown)
    here = set(ground.cells())
    floor = _fill("M0 0h40v40h-40z", theme.floor)
    one = {(0, 0)}
    around = {(0, 0), (1, 0), (0, 1), (-1, 0), (0, -1)}
    entries = []
    if ground.solid & here:
        body = (
            # The lines further in than on the map: at the rim they are lost in a light page.
            _either([_outline(one, around, round_=theme.round)], [_wall(one, around, inset=7)])
            if painted
            else "".join(_solid(theme, one, one))
        )
        words = theme.solid_is or ("Trees or rocks" if theme.round else "Wall")
        entries.append((floor + body, words))
    if any(_thin_walls(shown.scene, ground)):
        entries.append((floor + _line("M4 20h32", _INK, 7), "Thin wall"))
    if ground.low & here:
        body = (
            _either([_corners(one)], [_fence(one, around)])
            if painted
            # The wedge is what shows of it under a creature.
            else _box(theme, (0, 0, 1, 1)) + _corners(one)
        )
        entries.append((floor + body, "Low cover, can be crossed"))
    if ground.slow & here:
        entries += _slow_kinds(shown, ground, theme, floor, painted=painted)
    if ground.steps.keys() & here:
        if painted:
            arrows = _either([_arrow((0, 0), (0, -1), calm=True)], [_arrow((0, 0), (0, -1))])
            entries.append((floor + arrows, "Steps, the arrow points up"))
        else:
            steps = _step(theme.floor, (0, 0), (0, -1))
            entries.append((steps, "Steps, brighter toward the top"))
    if painted and any(_ledges(ground, ticked=True)):
        # The calm one larger than on the map: it is too fine to be read otherwise.
        calm = f'<g transform="translate(-5 -6) scale(1.4)">{_edge_of_a_drop(calm=True)}</g>'
        drop = _either([calm], [_edge_of_a_drop()])
        entries.append((floor + drop, "A drop, crossed by steps alone"))
    if any(ground.height(cell) for cell in here - ground.solid):
        entries.append((_letter(20, 20, "±5", "currentColor"), "Feet above or below the ground"))
    entries += [*_shade(shown, ground, floor), *_spells(shown, floor)]
    return [(_small(body), words) for body, words in entries] + _left_by_it(shown, ground, floor)


def _slow_kinds(
    shown: Shown, ground: _Ground, theme: Theme, floor: str, *, painted: bool
) -> Iterator[tuple[str, str]]:
    here = set(ground.cells())
    entered = _is_entered(shown, ground.slow)
    way_in = "double movement" if entered else "nobody can enter"
    looks = theme.slow_called or theme.slow_is.capitalize()
    kind = looks if theme is not theme_of(None) else "Rough ground"
    if painted:
        # Larger than on the map: here it has the square to itself.
        marks = _either(
            _slow_samples(ground.slow & here - ground.solid),
            [f'<g transform="translate(-6 -46) scale(1.9)">{_waves({(0, 0)})}</g>'],
        )
        # A picture's pool or mud need not look like what the drawn map has there.
        yield floor + marks, f"{'Slow ground' if entered else kind}, {way_in}"
        return
    square = "M0 0h40v40h-40z"
    yield f"{_fill(square, theme.slow)}{_fill(square, 'url(#slow)')}", f"{kind}, {way_in}"
    if ground.dry & here:
        yield (
            f"{_fill(square, theme.dry)}{_fill(square, 'url(#dry)')}",
            (f"{theme.dry_called}, {way_in}"),
        )


def _shade(shown: Shown, ground: _Ground, floor: str) -> Iterator[tuple[str, str]]:
    if _out_of_sight(shown, ground):
        # Larger than on the map: the dots are too fine to be read otherwise.
        shade = f'<g transform="scale(2.5)">{_unseen({(0, 0)})}</g>'
        yield floor + shade, "No hero sees these squares now"


def _spells(shown: Shown, floor: str) -> Iterator[tuple[str, str]]:
    for magic in shown.magic:
        if magic.look is None:
            yield _force(20, 20), magic.name
            continue
        # In words too, for whoever can't see the map.
        columns, rows = zip(*map(parse_cell, magic.cells), strict=True)
        mark = floor + _tint({(0, 0)}, magic.look) + _edge({(0, 0)}, magic.look)
        yield mark, f"{magic.name}, {span('column', columns)}, {span('row', rows)}"


def _left_by_it(shown: Shown, ground: _Ground, floor: str) -> list[tuple[str, str]]:
    there = traces.kinds(shown.traces, set(ground.cells()) - ground.solid)
    if not there:
        return []
    marks = "".join(_small(floor + traces.sample(kind)) for kind, _ in there)
    names = [name for _, name in there]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return [(marks, f"Traces of the fight, no effect on the rules: {listed}")]


def is_a_part(shown: Shown) -> bool:
    """Whether the map goes on beyond what is drawn of it."""
    ground = _ground(shown)
    drawn = len(ground.columns), len(ground.rows)
    return drawn != (shown.scene.width, shown.scene.height)


def badge(creature: Creature, show: Show) -> str:
    """A creature's token on the map, for the list."""
    return _small("".join(_token(creature, 20, 20, show, in_list=True)))


def _small(body: str) -> str:
    return f'<svg class="mark" viewBox="0 0 40 40" aria-hidden="true">{body}</svg>'


# ── what is drawn ────────────────────────────────────────────────────────────


def _ground(shown: Shown) -> _Ground:
    scene = shown.scene
    taken = [parse_cell(c.cell) for c in shown.creatures]
    taken += [parse_cell(cell) for magic in shown.magic for cell in magic.cells]
    bare = not (
        scene.blocked_cells
        or scene.cover_cells
        or scene.difficult_terrain_cells
        or scene.wall_segments
        or scene.elevation_ft
    )
    columns, rows = (
        _part(side, [cell[axis] for cell in taken], least)
        if bare or side > _MOST_SHOWN
        else range(side)
        for axis, (side, least) in enumerate(
            zip((scene.width, scene.height), _LEAST_SHOWN, strict=True)
        )
    )
    theme, slow = theme_of(shown.map_name), set(map(parse_cell, scene.difficult_terrain_cells))
    return _Ground(
        columns=columns,
        rows=rows,
        feet={parse_cell(cell): feet for cell, feet in scene.elevation_ft.items()},
        solid=set(map(parse_cell, scene.blocked_cells)),
        slow=slow,
        dry=slow - _patched(theme.water_at) if theme.dry else set(),
        low=set(map(parse_cell, scene.cover_cells)),
        steps={parse_cell(low): parse_cell(top) for low, top in scene.stairs},
    )


def _patched(patches: Iterable[Patch]) -> set[_Cell]:
    return {
        (x + i, y + j) for x, y, wide, high in patches for i in range(wide) for j in range(high)
    }


def _is_entered(shown: Shown, ground: set[_Cell]) -> bool:
    """Whether anybody can walk from where they stand to some of this ground."""
    topology, reached = GridTopology(shown.scene), set[str]()
    for creature in shown.creatures:
        for cell in topology.cells_from(creature.cell, avoid=reached):
            if parse_cell(cell) in ground:
                return True
            reached.add(cell)
    return False


def _part(side: int, taken: Sequence[int], least: int) -> range:
    """The columns or rows around those ``taken``, ``least`` of them if the map has as many."""
    start, stop = min(taken) - _AROUND, max(taken) + _AROUND + 1
    more = max(0, least - (stop - start))
    start, stop = start - more // 2, stop + (more + 1) // 2
    # What sticks out on one side is given to the other.
    start, stop = start - max(0, stop - side), stop + max(0, -start)
    return range(max(0, start), min(side, stop))


def _blocks(cells: Collection[_Cell]) -> list[tuple[int, int, int, int]]:
    """The cells as few rectangles: column, row, columns and rows."""
    left, found = set(cells), []
    for x, y in sorted(cells, key=lambda cell: cell[::-1]):
        if (x, y) not in left:
            continue
        wide, high = 1, 1
        while (x + wide, y) in left:
            wide += 1
        while all((x + i, y + high) in left for i in range(wide)):
            high += 1
        left -= {(x + i, y + j) for i in range(wide) for j in range(high)}
        found.append((x, y, wide, high))
    return found


def _path(cells: Collection[_Cell]) -> str:
    return "".join(
        f"M{x * _C} {y * _C}h{wide * _C}v{high * _C}h{-wide * _C}z"
        for x, y, wide, high in _blocks(cells)
    )


def _fill(path: str, color: str, opacity: float = 1) -> str:
    if not path:
        return ""
    return f'<path d="{path}" fill="{color}"{_opacity(opacity)}/>'


def _line(path: str, color: str, width: float, opacity: float = 1, *, dashes: str = "") -> str:
    if not path:
        return ""
    dashed = f' stroke-dasharray="{dashes}"' if dashes else ""
    return (
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
        f'stroke-linecap="round"{dashed}{_opacity(opacity)}/>'
    )


def _opacity(share: float) -> str:
    return "" if share == 1 else f' opacity="{share}"'


# ── the ground ───────────────────────────────────────────────────────────────

_SLOW_MARKS: dict[Slow, str] = {
    "water": "M8 16q6-6 12 0t12 0M46 34q6-6 12 0t12 0M10 58q6-6 12 0t12 0M50 72q5-5 10 0t10 0",
    "mud": "M8 14h14M14 20h12M50 30h16M46 36h10M12 58h16M20 64h12M54 68h14",
    "brush": "M12 22l-4-9M12 22v-11M12 22l4-9M56 36l-4-9M56 36v-11M56 36l4-9M24 66l-4-9M24 66v-11"
    "M24 66l4-9M66 72l-3-7M66 72l3-7",
    "rubble": "M10 12l7-3 4 6-6 4zM50 26l5-4 6 3-2 7-7 1zM26 54l6-2 3 6-7 3zM62 62l6-3 4 6-6 4z"
    "M12 68l4-2 3 4-5 2zM68 12l4 1-2 4-4-1z",
    "chasm": "M0 14l22 9 24-13 34 10M0 44l30-7 22 13 28-8M0 70l18-6 30 11 32-9",
}


def _slow_patterns(theme: Theme) -> str:
    dry = _slow_pattern("dry", "brush", theme.dry) if theme.dry else ""
    return f"{_slow_pattern('slow', theme.slow_is, theme.slow)}{dry}"


def _slow_pattern(name: str, looks: Slow, color: str) -> str:
    marks = _line(_SLOW_MARKS[looks], shade(color, 0.45 if looks == "water" else -0.4), 2.4, 0.6)
    return (
        f'<pattern id="{name}" width="80" height="80" patternUnits="userSpaceOnUse">'
        f"{marks}</pattern>"
    )


def _plank_pattern(theme: Theme) -> str:
    wood = theme.floor if theme.planks else theme.laid
    if wood is None or not (theme.planks or theme.laid_planks):
        return ""
    seams = _line("M0 0h80M0 20h80M0 40h80M0 60h80M24 0v20M64 20v20M10 40v20M50 60v20",
                  shade(wood, -0.45), 1.6, 0.4)  # fmt: skip
    return (
        '<pattern id="planks" width="80" height="80" patternUnits="userSpaceOnUse">'
        f"{seams}</pattern>"
    )


def _traces(shown: Shown, ground: _Ground) -> str:
    """What the fight left, on the ground and below the grid."""
    return traces.draw(shown.traces, set(ground.cells()) - ground.solid, ground.low)


def _out_of_sight(shown: Shown, ground: _Ground) -> set[_Cell]:
    """The open squares of the drawn part that no hero sees now."""
    return set(map(parse_cell, shown.unseen)) & set(ground.cells())


def _unseen(cells: set[_Cell]) -> str:
    """The shade over ground out of sight. All that lies there shows through it."""
    path = _path(cells)
    return f"{_fill(path, _UNSEEN_TINT, _UNSEEN_STRENGTH)}{_fill(path, 'url(#unseen)')}"


def _unseen_pattern() -> str:
    """Rows of dots, every other one half a step to the side."""
    gap, half, quarter = _UNSEEN_GAP, _UNSEEN_GAP / 2, _UNSEEN_GAP / 4
    dots = "".join(
        f'<circle cx="{x:g}" cy="{y:g}" r="{_UNSEEN_SIZE}" fill="{_UNSEEN_DOT}"/>'
        for x, y in ((quarter, quarter), (quarter + half, quarter + half))
    )
    return (
        f'<pattern id="unseen" width="{gap}" height="{gap}" patternUnits="userSpaceOnUse">'
        f'<g opacity="{_UNSEEN_DOTS}">{dots}</g></pattern>'
    )


def _floor(ground: _Ground, theme: Theme, left: str) -> Iterator[str]:
    """``left``: what lies on the floor, under the lines between the squares."""
    open_cells = [cell for cell in ground.cells() if cell not in ground.solid]
    everywhere = _path(list(ground.cells()))
    yield _fill(everywhere, theme.floor)
    laid = _patched(theme.laid_at)
    colors: dict[str, list[_Cell]] = {}
    for cell in open_cells:
        colors.setdefault(_color(ground, theme, cell, laid), []).append(cell)
    for color, cells in colors.items():
        yield _fill(_path(cells), color)
    planked = [
        cell
        for cell in open_cells
        if cell not in ground.slow
        and ((cell in laid and theme.laid_planks) or (theme.planks and cell not in laid))
    ]
    yield _fill(_path(planked), "url(#planks)")
    slow = [cell for cell in open_cells if cell in ground.slow]
    yield _fill(_path([cell for cell in slow if cell not in ground.dry]), "url(#slow)")
    yield _fill(_path([cell for cell in slow if cell in ground.dry]), "url(#dry)")
    yield left
    yield _line(_grid(ground), "#000000", 1, 0.13)
    for low, up in ground.steps.items():
        if low in ground:
            yield _step(_color(ground, theme, low, laid), low, up)


def _grid(ground: _Ground) -> str:
    """The lines between the squares."""
    left, top = ground.columns.start * _C, ground.rows.start * _C
    wide, high = len(ground.columns) * _C, len(ground.rows) * _C
    lines = [f"M{x * _C} {top}v{high}" for x in ground.columns]
    lines += [f"M{left} {y * _C}h{wide}" for y in ground.rows]
    return "".join(lines)


def _color(ground: _Ground, theme: Theme, cell: _Cell, laid: set[_Cell]) -> str:
    """The color of the ground: the higher, the lighter."""
    feet = ground.height(cell)
    if cell in ground.dry:
        return theme.dry
    if cell in ground.slow:
        # Water has one color however deep it lies.
        return theme.slow
    if cell in laid and theme.laid is not None:
        return theme.laid
    if feet < 0 and theme.below is not None:
        return shade(theme.below, min(0.0, (feet + 5) / 150))
    return shade(theme.floor, max(-0.4, min(0.5, feet / (45 if feet > 0 else 40))))


def _step(floor: str, low: _Cell, up: _Cell) -> str:
    """Four treads that lead from the lower cell toward the higher one."""
    x, y = low[0] * _C, low[1] * _C
    across, down = up[0] - low[0], up[1] - low[1]
    treads = []
    for n in range(4):
        # From the foot, wherever that is.
        at = n * 10 if across + down > 0 else 30 - n * 10
        color = shade(floor, -0.42 + 0.24 * n)
        tread = f"M{x + at} {y}h10v40h-10z" if across else f"M{x} {y + at}h40v10h-40z"
        edge = f"M{x + at} {y}v40" if across else f"M{x} {y + at}h40"
        treads.append(f"{_fill(tread, color)}{_line(edge, _INK, 1.2, 0.5)}")
    return "".join(treads)


def _ledges(ground: _Ground, *, ticked: bool = False, calm: bool = False) -> Iterator[str]:
    """The edges between two heights that nobody steps over, with a shadow at their foot that is
    broader the deeper it goes down."""
    joined = {frozenset(pair) for pair in ground.steps.items()}
    edges, shadows, ticks = [], [], []
    for x, y in ground.cells():
        for beside in ((x + 1, y), (x, y + 1)):
            here = (x, y)
            if beside not in ground or here in ground.solid or beside in ground.solid:
                continue
            drop = ground.height(here) - ground.height(beside)
            if not drop or frozenset((here, beside)) in joined:
                continue
            at_x, at_y = beside[0] * _C, beside[1] * _C
            broad = min(18, 5 + abs(drop) // 2) * (1 if drop > 0 else -1)
            if beside[0] > x:
                edges.append(f"M{at_x} {at_y}v{_C}")
                shadows.append(f"M{at_x} {at_y}h{broad}v{_C}h{-broad}z")
                ticks += [_tick(at_x, at_y + n, drop, across=True, calm=calm) for n in (8, 20, 32)]
            else:
                edges.append(f"M{at_x} {at_y}h{_C}")
                shadows.append(f"M{at_x} {at_y}v{broad}h{_C}v{-broad}z")
                ticks += [_tick(at_x + n, at_y, drop, across=False, calm=calm) for n in (8, 20, 32)]
    yield _fill("".join(shadows), "#000000", 0.12 if calm else 0.3)
    if not ticked:
        yield _line("".join(edges), _INK, 3)
        return
    # Short strokes down the drop, as on a surveyor's map: a wall has none.
    yield _strokes("".join(edges + ticks), calm=calm)


def _strokes(path: str, *, calm: bool) -> str:
    """The line of a drop, dark on a light one."""
    if calm:
        return f"{_line(path, _PAPER, 3, 0.4)}{_line(path, _INK, 1.6, 0.8)}"
    return f"{_line(path, _PAPER, 6, 0.75)}{_line(path, _INK, 3)}"


def _tick(x: int, y: int, drop: int, *, across: bool, calm: bool = False) -> str:
    """A stroke from an edge to its lower side."""
    long = (5 if calm else 9) * (1 if drop > 0 else -1)
    return f"M{x} {y}{'h' if across else 'v'}{long}"


# ── what stands on it ────────────────────────────────────────────────────────


def _low_things(ground: _Ground, theme: Theme) -> Iterator[str]:
    """One box for each group, but none across the edge between two heights, which it would hide."""
    levels: dict[int, set[_Cell]] = {}
    for cell in ground.low:
        levels.setdefault(ground.height(cell), set()).add(cell)
    for cells in levels.values():
        yield from (_box(theme, block) for block in _blocks(cells))


def _box(theme: Theme, block: tuple[int, int, int, int]) -> str:
    x, y, wide, high = (each * _C for each in block)
    return (
        f'<rect x="{x + 5}" y="{y + 6}" width="{wide - 10}" height="{high - 12}" rx="5" '
        f'fill="{theme.low}" stroke="{_INK}" stroke-width="2"/>'
        f"{_line(f'M{x + 10} {y + 12}h{wide - 20}', _PAPER, 2, 0.35)}"
    )


def _solids(ground: _Ground, theme: Theme) -> Iterator[str]:
    here = set(ground.cells())
    yield from _solid(theme, ground.solid & here, here)


def _solid(theme: Theme, solid: set[_Cell], here: set[_Cell]) -> Iterator[str]:
    """Walls, seen a little from the front: a lighter face at their foot and a shadow below."""
    if theme.round:
        dark, light = shade(theme.solid, -0.35), shade(theme.solid, 0.22)
        for x, y in sorted(solid):
            at = f'cx="{x * _C + 20}" cy="{y * _C + 20}"'
            yield f'<circle {at} r="19" fill="{theme.solid}" stroke="{dark}" stroke-width="2"/>'
            yield f'<circle cx="{x * _C + 15}" cy="{y * _C + 14}" r="8" fill="{light}"/>'
        return
    feet = [(x, y) for x, y in solid if (x, y + 1) in here and (x, y + 1) not in solid]
    shadow = "".join(f"M{x * _C} {(y + 1) * _C}h{_C}v7h{-_C}z" for x, y in feet)
    face = "".join(f"M{x * _C} {(y + 1) * _C - 9}h{_C}v9h{-_C}z" for x, y in feet)
    yield _fill(shadow, "#000000", 0.25)
    yield _fill(_path(solid), theme.solid)
    yield _fill(face, shade(theme.solid, 0.22))


def _thin_walls(scene: GridScene, ground: _Ground) -> Iterator[str]:
    columns, rows = ground.columns, ground.rows
    walls = "".join(
        f"M{wall.x1 * _C:g} {wall.y1 * _C:g}L{wall.x2 * _C:g} {wall.y2 * _C:g}"
        for wall in scene.wall_segments
        if max(wall.x1, wall.x2) >= columns.start
        and min(wall.x1, wall.x2) <= columns.stop
        and max(wall.y1, wall.y2) >= rows.start
        and min(wall.y1, wall.y2) <= rows.stop
    )
    yield _line(walls, _INK, 7)


# ── over a picture ───────────────────────────────────────────────────────────

# Calm, a wall has a thin line and a light shade, low cover a wedge in a corner, ground that slows
# a soft line round it and faint waves. Full, a wall has a dark shade, a hatch and a whole line, low
# cover a broken line, slow ground a wave in each square. Either way a drop has strokes down its
# side: they differ without their colors.


def _wall(solid: set[_Cell], here: set[_Cell], inset: int = 2) -> str:
    edge = "".join(_along(solid, side, inset) for side in _inner_sides(solid, here))
    # A shade alone can't be told from a floor that is darker than the wall in the picture.
    hatch = _hatch(solid)
    return (
        f"{_fill(_path(solid), '#000000', 0.45)}"
        f"{_line(hatch, _INK, 4.5, 0.75)}{_line(hatch, _PAPER, 1.4, 0.6)}"
        f"{_line(edge, _INK, 6)}{_line(edge, _PAPER, 2)}"
    )


def _hatch(cells: set[_Cell]) -> str:
    """Three strokes up each square, which run on into the squares beside it."""
    return "".join(
        f"M{x * _C + right} {y * _C + down}l{long} {-long}"
        for x, y in sorted(cells)
        for right, down, long in ((0, 20, 20), (0, 40, 40), (20, 40, 20))
    )


def _fence(low: set[_Cell], here: set[_Cell]) -> str:
    edge = "".join(_along(low, side, 4) for side in _inner_sides(low, here))
    return f"{_line(edge, _INK, 6, 0.85)}{_line(edge, _TURN, 3, dashes='5 7')}"


def _inner_sides(cells: set[_Cell], here: set[_Cell]) -> Iterator[tuple[_Cell, _Cell]]:
    """Where the cells end inside the drawn part: at its own edge there is nothing to tell."""
    for (x, y), out in sorted(_sides(cells)):
        if (x + out[0], y + out[1]) in here:
            yield (x, y), out


def _edge_of_a_drop(*, calm: bool = False) -> str:
    path = "M4 16h32" + "".join(_tick(x, 16, 5, across=False, calm=calm) for x in (8, 20, 32))
    return _strokes(path, calm=calm)


def _either(calm: Iterable[str], full: Iterable[str]) -> str:
    """Two ways to mark the same: the page shows the calm one until its switch is on."""
    return f'<g class="calm">{"".join(calm)}</g><g class="full">{"".join(full)}</g>'


def _outline(solid: set[_Cell], here: set[_Cell], inset: int = 1, *, round_: bool = False) -> str:
    """One thin line where floor meets what blocks, and a light shade on walls and rooms. A thing
    of one square has a faint ring round it, which lets its picture be seen: a tree or a rock
    where the map has such, else a pillar."""
    alone = {
        (x, y) for x, y in solid if not solid & {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}
    }
    edge = "".join(
        _along(solid, side, inset) for side in _inner_sides(solid, here) if side[0] not in alone
    )
    rings = "".join(
        _ring(x * _C + 20, y * _C + 20) if round_ else _square(x * _C + 5, y * _C + 5, 30)
        for x, y in sorted(alone)
    )
    strength = 0.3 if round_ else 0.55
    return (
        f"{_fill(_path(solid - alone), '#000000', 0.15)}"
        f"{_line(edge, _INK, 3, 0.55)}{_line(edge, _PAPER, 1, 0.6)}"
        f"{_line(rings, _INK, 2.6, strength)}{_line(rings, _PAPER, 1, strength)}"
    )


def _ring(x: int, y: int) -> str:
    return f"M{x - 17} {y}a17 17 0 1 0 34 0a17 17 0 1 0 -34 0z"


def _square(x: int, y: int, side: int) -> str:
    return f"M{x} {y}h{side}v{side}h{-side}z"


def _corners(low: set[_Cell]) -> str:
    """Low cover: a small wedge in the upper left corner of the square."""
    wedges = "".join(f"M{x * _C + 3} {y * _C + 3}h11l-11 11z" for x, y in sorted(low))
    if not wedges:
        return ""
    return f'<path d="{wedges}" fill="{_TURN}" stroke="{_INK}" stroke-width="1.5"/>'


def _calm_waves(slow: set[_Cell]) -> str:
    """Ground that slows: a soft line round a stretch of it and faint waves on a quarter of it.
    A stretch too small for a line has a tag in the corner of each square instead."""
    edges: list[str] = []
    waved: list[_Cell] = []
    lone: set[_Cell] = set()
    for patch in _patches(slow):
        if len(patch) < 3:
            lone |= patch
            continue
        edges += [_along(patch, side, 3) for side in sorted(_sides(patch))]
        waved += [(x, y) for x, y in patch if not (x + 2 * y) % 4]
    return f"{_faint(''.join(edges), waved)}{_tags(lone)}"


def _faint(edges: str, waved: Iterable[_Cell]) -> str:
    waves = "".join(f"M{x * _C + 12} {y * _C + 22}q4-6 8 0t8 0" for x, y in sorted(waved))
    marks = f"{edges}{waves}"
    return f"{_line(marks, _INK, 3, 0.22)}{_line(marks, _PAPER, 1.2, 0.38)}"


def _tags(slow: set[_Cell]) -> str:
    """A small light tag with a wave, in the lower left corner of a square."""
    if not slow:
        return ""
    tags = "".join(f"M{x * _C + 2} {y * _C + 27}h18v11h-18z" for x, y in sorted(slow))
    waves = "".join(f"M{x * _C + 5} {y * _C + 34}q3-5 6 0t6 0" for x, y in sorted(slow))
    return (
        f'<path d="{tags}" fill="{_PAPER}" stroke="{_INK}" stroke-width="1.5"/>'
        f"{_line(waves, _INK, 2)}"
    )


def _slow_samples(slow: set[_Cell]) -> list[str]:
    """The calm marks of slow ground, for the legend: those that the map has."""
    sizes = {len(patch) < 3 for patch in _patches(slow)}
    wave = f'<g transform="translate(-18 -22) scale(1.9)">{_faint("", [(0, 0)])}</g>'
    if sizes == {True}:
        return [f'<g transform="translate(-1 -42) scale(1.9)">{_tags({(0, 0)})}</g>']
    return [wave, *([_tags({(0, 0)})] if True in sizes else [])]


def _patches(cells: set[_Cell]) -> Iterator[set[_Cell]]:
    """The stretches of cells that touch along a side."""
    left = set(cells)
    for start in sorted(cells):
        if start not in left:
            continue
        left.remove(start)
        patch = [start]
        for x, y in patch:
            for beside in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if beside in left:
                    left.remove(beside)
                    patch.append(beside)
        yield set(patch)


def _waves(slow: set[_Cell]) -> str:
    waves = "".join(f"M{x * _C + 6} {y * _C + 33}q4-6 8 0t8 0" for x, y in sorted(slow))
    return f"{_line(waves, _INK, 5, 0.8)}{_line(waves, _PAPER, 2.2)}"


def _arrow(low: _Cell, up: _Cell, *, calm: bool = False) -> str:
    """Two points on the lower cell of a step, toward the higher one."""
    x, y = low[0] * _C + 20, low[1] * _C + 20
    across, down = up[0] - low[0], up[1] - low[1]
    path = "".join(
        f"M{x + across * (tip - 8) - down * 10} {y + down * (tip - 8) + across * 10}"
        f"L{x + across * tip} {y + down * tip}"
        f"L{x + across * (tip - 8) + down * 10} {y + down * (tip - 8) - across * 10}"
        for tip in (1, 13)
    )
    if calm:
        return f"{_line(path, _INK, 4, 0.6)}{_line(path, _PAPER, 1.6, 0.8)}"
    return f"{_line(path, _INK, 7)}{_line(path, _PAPER, 3)}"


def _magic(shown: Shown, ground: _Ground) -> Iterator[str]:
    """The ground under each spell, tinted, and then the lines around them."""
    drawn: list[tuple[set[tuple[_Cell, _Cell]], int]] = []
    edges = []
    for magic in shown.magic:
        if magic.look is None:
            continue
        cells = {parse_cell(cell) for cell in magic.cells} - ground.solid
        cells = {cell for cell in cells if cell in ground}
        sides = set(_sides(cells))
        # A line on that of another spell would hide it, so it goes further in.
        taken = {depth for others, depth in drawn if others & sides}
        depth = next(n for n in count() if n not in taken)
        drawn.append((sides, depth))
        yield _tint(cells, magic.look)
        edges.append(_edge(cells, magic.look, 4 + 8 * depth))
    yield from edges


def _tint(cells: set[_Cell], look: int) -> str:
    return _fill(_path(cells), _MAGIC[look % len(_MAGIC)], 0.26)


def _edge(cells: set[_Cell], look: int, inset: int = 4) -> str:
    """A line inside the edge of a spell's ground, on a light one that keeps it apart from
    every floor."""
    color, dashes = _MAGIC[look % len(_MAGIC)], _DASHES[look % len(_DASHES)]
    line = "".join(_along(cells, side, inset) for side in sorted(_sides(cells)))
    return f"{_line(line, _PAPER, 7, 0.85)}{_line(line, color, 4, dashes=dashes)}"


def _sides(cells: set[_Cell]) -> Iterator[tuple[_Cell, _Cell]]:
    """Where the cells end: a cell, and the way out of it."""
    for x, y in cells:
        for out in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            if (x + out[0], y + out[1]) not in cells:
                yield (x, y), out


def _along(cells: set[_Cell], side: tuple[_Cell, _Cell], inset: int) -> str:
    (x, y), (out_x, out_y) = side
    ends = []
    for way in (-1, 1):
        next_x, next_y = x - way * out_y, y + way * out_x
        far = 20
        if (next_x, next_y) not in cells:
            far -= inset
        elif (next_x + out_x, next_y + out_y) in cells:
            far += inset
        ends.append(
            f"{x * _C + 20 + out_x * (20 - inset) - way * out_y * far} "
            f"{y * _C + 20 + out_y * (20 - inset) + way * out_x * far}"
        )
    return f"M{ends[0]}L{ends[1]}"


def _heights(ground: _Ground, taken: set[_Cell]) -> Iterator[str]:
    """How high each stretch of ground lies, once, where nothing hides it."""
    left = {cell for cell in ground.cells() if cell not in ground.solid}
    for start in sorted(left):
        if start not in left or not ground.height(start):
            continue
        left.remove(start)
        area = [start]
        for x, y in area:
            for beside in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if beside in left and ground.height(beside) == ground.height(start):
                    left.remove(beside)
                    area.append(beside)
        free = [cell for cell in area if cell not in taken | ground.low | ground.steps.keys()]
        if not free or len(area) < 3:
            continue
        middle = [sum(axis) / len(area) for axis in zip(*area, strict=True)]
        room = set(area) - taken
        x, y = min(
            free,
            key=lambda c: (
                # It is broader than its cell.
                len({(c[0] - 1, c[1]), (c[0] + 1, c[1])} - room),
                (c[0] - middle[0]) ** 2 + (c[1] - middle[1]) ** 2,
                c,
            ),
        )
        feet = ground.height(start)
        # A minus sign, as broad as the plus.
        yield _label(x * _C + 20, y * _C + 20, f"+{feet}" if feet > 0 else f"\N{MINUS SIGN}{-feet}")


def _label(x: int, y: int, text: str) -> str:
    return (
        f'<text class="height" x="{x}" y="{y}" dy=".35em" fill="{_PAPER}" stroke="{_INK}" '
        f'stroke-width="5" paint-order="stroke" stroke-linejoin="round">{text}</text>'
    )


def _column_numbers(ground: _Ground) -> Iterator[str]:
    for x in ground.columns:
        if x % 5 == 0:
            yield _number(x * _C + 20, ground.rows.start * _C - 14, x)


def _row_numbers(ground: _Ground) -> Iterator[str]:
    for y in ground.rows:
        if y % 5 == 0:
            yield _number(ground.columns.start * _C - 16, y * _C + 20, y)


def _number(x: int, y: int, number: int) -> str:
    return f'<text class="number" x="{x}" y="{y}" dy=".35em">{number}</text>'


# ── who stands on it ─────────────────────────────────────────────────────────


def _tokens(creatures: Iterable[Creature], show: Show, low: set[_Cell]) -> Iterator[str]:
    """First the bases and pictures: the fallen below the others, then the large ones, so that the
    small stand in front of them, and each from the back to the front. Over all of them what no
    picture may hide: the mark of the turn, the low cover under somebody, letters and bars."""
    over = {"dead": 0, "down": 1, "up": 2}
    marks, turn = [], ""
    creatures = tuple(creatures)
    stood_on = {c.cell for c in creatures if c.state != "dead"}
    for creature in sorted(
        creatures,
        key=lambda c: (over[c.state], -_GROW.get(c.size, 1.0), parse_cell(c.cell)[1], c.turn),
    ):
        x, y = (axis * _C + 20 for axis in parse_cell(creature.cell))
        # Two letters on one square would leave nobody to tell whose is whose. The list names
        # the square of the dead.
        under = creature.state == "dead" and creature.cell in stood_on
        body, mark = _token(creature, x, y, show, lettered=not under)
        yield body
        marks.append(mark)
        if creature.turn:
            turn = _turn_mark(x, y)
    yield turn
    yield _corners(low)
    yield from marks


def _turn_mark(x: int, y: int) -> str:
    """The four corners of the square of whoever acts."""
    path = "".join(
        f"M{x + 19 * across} {y + 8 * down}V{y + 19 * down}H{x + 8 * across}"
        for across in (-1, 1)
        for down in (-1, 1)
    )
    return f"{_line(path, _INK, 7)}{_line(path, _TURN, 4)}"


def _forces(shown: Shown) -> Iterator[str]:
    """In a corner of the square, over whoever else is there."""
    for magic in shown.magic:
        if magic.look is None:
            for x, y in map(parse_cell, magic.cells):
                # Not the corner that has the letter.
                yield _force(x * _C + 8, y * _C + 8)


def _force(x: int, y: int) -> str:
    return (
        f'<path d="M{x} {y - 11}l11 11l-11 11l-11 -11z" fill="{_FORCE}" stroke="{_PAPER}" '
        f'stroke-width="2.5"/>'
    )


def _token(
    creature: Creature, x: int, y: int, show: Show, *, in_list: bool = False, lettered: bool = True
) -> tuple[str, str]:
    """A token's base with its picture, and what lies over every picture: the letter of the list
    and the bar. The base is round for the players' side and square for the foes, so that nobody
    has to tell them apart by color. The letter is in the corner; a creature without a picture has
    it in the middle."""
    ours, dead = creature.ours, creature.state == "dead"
    side = _OURS if ours else _THEIRS
    ring = (_OURS_DEAD if ours else _THEIRS_DEAD) if dead else side
    half, parts, marks = 19.0, [], []
    acting = creature.turn and not in_list
    if acting:
        parts.append(_disc(ours, x, y, 19.5, _TURN, _INK, 1))
        half = 17.0
    parts.append(_disc(ours, x, y, half, ring, "#000000", 0.8))
    parts.append(_disc(ours, x, y, half - 3.4, _BASE_DEAD if dead else _BASE, "none", 0))
    letter = escape(creature.letter)
    if creature.token is not None:
        parts.append(_image(creature, x, y, show, in_list=in_list))
    if dead:
        # One stroke, so that whoever it was still shows.
        stroke = f"M{x - 15} {y + 15}l30 -30"
        parts.append(f"{_line(stroke, '#000000', 4.8)}{_line(stroke, _STRUCK, 2.4)}")
    elif not in_list:
        marks.append(_health(creature, x, y))
    if not lettered:
        pass
    elif creature.token is None:
        marks.append(_letter(x, y, letter, _INK if dead else side))
    else:
        large = not in_list and creature.state == "up" and creature.size in _GROW
        # A large creature has it at its feet: at the top it would hide the face.
        at_x, at_y = x + 11, y + 4 if large else y - 11
        marks.append(
            f'<g class="corner"><circle cx="{at_x}" cy="{at_y}" r="8.6" fill="{_PAPER}" '
            f'stroke="#000000" stroke-width="1"/>{_letter(at_x, at_y, letter, "#000000")}</g>'
        )
    if creature.asked and not in_list:
        marks.append(
            f'<circle cx="{x - 11}" cy="{y - 11}" r="8.6" fill="{_TURN}" stroke="{_INK}" '
            f'stroke-width="1.5"/><text class="asked" x="{x - 11}" y="{y - 11}" dy=".35em" '
            f'fill="{_INK}">?</text>'
        )
    # The script starts a map that is wider than the window at whoever has the turn.
    of = f' class="acting" data-at="{creature.cell}"' if acting else ""
    return f'<g data-of="{letter}"{of}>{"".join(parts)}</g>', (
        f'<g data-of="{letter}">{"".join(marks)}</g>'
    )


def _image(creature: Creature, x: int, y: int, show: Show, *, in_list: bool) -> str:
    assert creature.token is not None  # nosec B101  # its caller looked
    up, dead = creature.state == "up", creature.state == "dead"
    grow = _GROW.get(creature.size, 1.0) if up and not in_list else 1.0
    # It hides much of its base, so its own edge tells the side.
    rim = _rgb(_OURS if creature.ours else _THEIRS) if grow > 1 else None
    where = show(creature.token, rim, lying=not up, dead=dead)
    size = _IMAGE * grow
    top = y + 20 - 3.2 - size * _STANDS if up else y + 2.4 - size / 2
    return (
        f'<image href="{where}" x="{x - size / 2:.1f}" y="{top:.1f}" width="{size:.1f}" '
        f'height="{size:.1f}"/>'
    )


def _rgb(color: str) -> tokens.Color:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:], 16)


def _health(creature: Creature, x: int, y: int) -> str:
    """A bar at the feet of whoever is hurt, and an empty one with a red edge for whoever is
    down, which must not look like nothing amiss."""
    if creature.state == "down":
        return (
            f'<rect x="{x - 15.2:g}" y="{y + 12.2:g}" width="30.4" height="6.8" fill="#000000" '
            f'stroke="{_BADLY}" stroke-width="2.4"/>'
        )
    left = creature.left
    if left is None:
        left = _STEPS_OF_A_FOE.get(creature.health, 1.0)
    if left >= 1:
        return ""
    half = 15.2 * min(_GROW.get(creature.size, 1.0), 1.3)
    color = _FULL if left > 0.5 else _HURT if left > 0.25 else _BADLY
    wide = (2 * half - 2) * max(left, 0.1)
    return (
        f'<rect x="{x - half:g}" y="{y + 12.7:g}" width="{2 * half:g}" height="6.8" '
        f'fill="#000000"/><rect x="{x - half + 1:g}" y="{y + 13.7:g}" width="{wide:.1f}" '
        f'height="4.8" fill="{color}"/>'
    )


def _disc(
    round_: bool, x: int, y: int, half: float, fill: str, edge: str, width: float,
    opacity: float = 1,
) -> str:  # fmt: skip
    paint = f'fill="{fill}" stroke="{edge}" stroke-width="{width}"{_opacity(opacity)}'
    if round_:
        return f'<circle cx="{x}" cy="{y}" r="{half:g}" {paint}/>'
    side = 2 * half - 2
    return (
        f'<rect x="{x - side / 2:g}" y="{y - side / 2:g}" width="{side:g}" height="{side:g}" '
        f'rx="7" {paint}/>'
    )


def _letter(x: int, y: int, letter: str, ink: str) -> str:
    return f'<text class="letter" x="{x}" y="{y}" dy=".35em" fill="{ink}">{letter}</text>'


__all__ = ["badge", "is_a_part", "legend", "picture"]
