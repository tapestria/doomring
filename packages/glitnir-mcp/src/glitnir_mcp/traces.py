"""Draws what a fight left on the ground as SVG, by code alone.

Soft and without outlines, so that it can't be taken for a spell that still goes on, for ground
that slows or for cover. An area is one patch with an uneven rim, or one bolt along its line, and
fades as the rounds pass. All that differs from mark to mark comes from its kind and its squares, so
every viewer and every redraw has the same. It never comes from the fight's dice seed: whoever sees
a mark could try all seeds until one draws it, and would know every roll to come."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
from itertools import count, pairwise

from dnd5e_engine import parse_cell

from glitnir_mcp.watching import Trace

_C = 40
# How strong an area's mark is after so many rounds; then it stays at the last.
_FADING = (1.0, 0.8, 0.65, 0.55, 0.48)
# For so many rounds it still has its embers or sparks.
_FRESH = 1

_Cell = tuple[int, int]
_Point = tuple[float, float]

# Picks a number between the two.
Roll = Callable[[float, float], float]


def _rolls(*key: object) -> Roll:
    def numbers() -> Iterator[int]:
        for n in count():
            digest = sha256(f"{key}{n}".encode()).digest()
            yield from (int.from_bytes(digest[i : i + 2]) for i in range(0, 32, 2))

    stream = numbers()
    return lambda low, high: low + (high - low) * next(stream) / 0xFFFF


def _at(x: float, y: float, far: float, turn: float) -> tuple[float, float]:
    return x + far * math.cos(turn), y + far * math.sin(turn)


def _blob(roll: Roll, x: float, y: float, radius: float) -> str:
    """A round shape with an uneven rim."""
    return _round([_at(x, y, radius * roll(0.65, 1.3), n * math.tau / 9) for n in range(9)])


def _round(points: Sequence[_Point]) -> str:
    """A closed path that bends around the points."""
    pairs = zip(points, [*points[1:], points[0]], strict=True)
    middles = [((a + c) / 2, (b + d) / 2) for (a, b), (c, d) in pairs]
    path = f"M{middles[-1][0]:.1f} {middles[-1][1]:.1f}"
    for (cx, cy), (to_x, to_y) in zip(points, middles, strict=True):
        path += f"Q{cx:.1f} {cy:.1f} {to_x:.1f} {to_y:.1f}"
    return f"{path}z"


def _dot(x: float, y: float, radius: float, color: str) -> str:
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}" fill="{color}"/>'


def _fill(path: str, color: str, more: str = "") -> str:
    return f'<path d="{path}" fill="{color}"{more}/>'


def _stroke(path: str, color: str, width: float) -> str:
    return (
        f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
    )


def _strewn(roll: Roll, many: int, near: float, far: float) -> Iterator[tuple[float, float]]:
    """Places around the middle of a square, spread all round it."""
    first = roll(0, math.tau)
    for n in range(many):
        yield _at(20, 20, roll(near, far), first + n * math.tau / many + roll(-0.4, 0.4))


# ── what creatures leave ─────────────────────────────────────────────────────

# A token covers the middle of its square, so what is left reaches out past it.


def _pool(roll: Roll, fell: bool, color: str, drops: str) -> str:
    x, y = _at(20, 20, roll(11, 14) if fell else roll(12, 15), roll(0, math.tau))
    pool = _fill(_blob(roll, x, y, 13 if fell else 6.5), color)
    if fell:
        pool += _fill(_blob(roll, 40 - x + roll(-4, 4), 40 - y + roll(-4, 4), 7), color)
    spray = _strewn(roll, 9 if fell else 6, 15, 25)
    return pool + "".join(_dot(a, b, roll(1.1, 2.8), drops) for a, b in spray)


def _blood(roll: Roll, fell: bool) -> str:
    return f'<g opacity="0.72">{_pool(roll, fell, "#7d120e", "#7d120e")}</g>'


def _water(roll: Roll, fell: bool) -> str:
    body = _pool(roll, fell, "#3f86b5", "#3f86b5")
    glints = "".join(
        _stroke(f"M{x - 3:.1f} {y:.1f}q3 -3 6 0", "#ffffff", 1.4)
        for x, y in _strewn(roll, 3, 16, 21)
    )
    return f'<g opacity="0.62">{body}{glints}</g>'


def _slime(roll: Roll, fell: bool) -> str:
    body = _pool(roll, fell, "#5f9418", "#5f9418")
    shine = "".join(_dot(x, y, roll(0.9, 1.7), "#e2f7a8") for x, y in _strewn(roll, 4, 14, 20))
    return f'<g opacity="0.7">{body}{shine}</g>'


def _bone(roll: Roll, fell: bool) -> str:
    shards = []
    for x, y in _strewn(roll, 8 if fell else 4, 15, 23):
        a, b = _at(x, y, roll(2.5, 4.5), roll(0, math.tau))
        c, d = 2 * x - a, 2 * y - b
        line = f"M{a:.1f} {b:.1f}L{c:.1f} {d:.1f}"
        shards.append(
            f"{_stroke(line, '#2b241a', 3.8)}{_stroke(line, '#efe6cc', 2.2)}"
            f"{_dot(a, b, 1.6, '#efe6cc')}{_dot(c, d, 1.6, '#efe6cc')}"
        )
    specks = "".join(_dot(x, y, roll(0.7, 1.3), "#d9cfb2") for x, y in _strewn(roll, 9, 12, 25))
    return f'<g opacity="0.85">{"".join(shards)}{specks}</g>'


def _rubble(roll: Roll, fell: bool) -> str:
    powder = "".join(
        _fill(_blob(roll, x, y, roll(3.5, 6.5 if fell else 5)), "#8d8a83", ' opacity="0.4"')
        for x, y in _strewn(roll, 4 if fell else 2, 13, 18)
    )
    crumbs = "".join(
        _dot(x, y, roll(0.7, 2.4 if fell else 2), "#b3afa6" if n % 2 else "#55524b")
        for n, (x, y) in enumerate(_strewn(roll, 22 if fell else 12, 13, 25))
    )
    return f'<g opacity="0.85">{powder}{crumbs}</g>'


def _dust(roll: Roll, fell: bool) -> str:
    heaps = "".join(
        _fill(_blob(roll, x, y, roll(4, 8 if fell else 5.5)), "#b3a48a", ' opacity="0.45"')
        for x, y in _strewn(roll, 4 if fell else 2, 13, 17)
    )
    specks = "".join(
        _dot(x, y, roll(0.7, 1.6), "#d8ccb0" if n % 2 else "#6f6452")
        for n, (x, y) in enumerate(_strewn(roll, 20 if fell else 11, 13, 25))
    )
    return f'<g opacity="0.85">{heaps}{specks}</g>'


def _embers(roll: Roll, fell: bool) -> str:
    soot = "".join(
        _fill(_blob(roll, x, y, roll(4, 7)), "#1f140d", ' opacity="0.45"')
        for x, y in _strewn(roll, 3 if fell else 2, 13, 17)
    )
    sparks = "".join(
        f"{_dot(x, y, size + 1.2, '#b8380c')}{_dot(x, y, size, '#ffb63c')}"
        for x, y in _strewn(roll, 9 if fell else 5, 15, 24)
        for size in [roll(0.6, 1.5)]
    )
    return f'<g opacity="0.85">{soot}{sparks}</g>'


def _leaves(roll: Roll, fell: bool) -> str:
    found = []
    for n, (x, y) in enumerate(_strewn(roll, 9 if fell else 5, 15, 23)):
        turn, long = roll(0, math.tau), roll(3.2, 5.2)
        (a, b), (c, d) = _at(x, y, long, turn), _at(x, y, -long, turn)
        (e, f), (g, h) = (_at(x, y, side, turn + math.pi / 2) for side in (long, -long))
        path = f"M{a:.1f} {b:.1f}Q{e:.1f} {f:.1f} {c:.1f} {d:.1f}Q{g:.1f} {h:.1f} {a:.1f} {b:.1f}z"
        color = ("#4f7d2a", "#8c6a22", "#6b8f2f")[n % 3]
        found.append(_fill(path, color, ' stroke="#27340f" stroke-width="0.8"'))
    return f'<g opacity="0.85">{"".join(found)}</g>'


_LEFT: dict[str, Callable[[Roll, bool], str]] = {
    "blood": _blood,
    "bone": _bone,
    "dust": _dust,
    "embers": _embers,
    "leaves": _leaves,
    "rubble": _rubble,
    "slime": _slime,
    "water": _water,
}


# ── what areas do to the ground ──────────────────────────────────────────────

# Each draws one of the few details that are strewn over an area, around a point of it. ``fresh``:
# in the round it happened, and the next.


def _burnt(roll: Roll, x: float, y: float, fresh: bool) -> str:
    soot = "".join(
        _fill(_blob(roll, x + roll(-12, 12), y + roll(-12, 12), roll(1.5, 4)), "#120a05")
        for _ in range(2)
    )
    ash = _dot(x + roll(-14, 14), y + roll(-14, 14), roll(0.8, 1.6), "#a8988a")
    if not fresh:
        return f"{soot}{ash}"
    embers = "".join(
        _dot(x + roll(-13, 13), y + roll(-13, 13), roll(0.8, 1.6), "#f07a1c") for _ in range(2)
    )
    return f"{soot}{ash}{embers}"


def _star(x: float, y: float, long: float, turn: float) -> str:
    rays = "".join(
        f"M{x:.1f} {y:.1f}L{a:.1f} {b:.1f}"
        for a, b in (_at(x, y, long, turn + n * math.tau / 6) for n in range(6))
    )
    return f"{_stroke(rays, '#2f6489', 2.4)}{_stroke(rays, '#ffffff', 1.1)}"


def _frost(roll: Roll, x: float, y: float, fresh: bool) -> str:
    large = _star(x + roll(-6, 6), y + roll(-6, 6), roll(4.5, 7), roll(0, 1))
    small = _star(x + roll(-16, 16), y + roll(-16, 16), roll(2, 3.2), roll(0, 1))
    return f"{large}{small}"


def _pitted(roll: Roll, x: float, y: float, fresh: bool) -> str:
    """Holes eaten into the ground, with a pale lip."""
    found = []
    for radius in (roll(3, 6.5), roll(1.2, 2.6)):
        hole = _blob(roll, x + roll(-12, 12), y + roll(-12, 12), radius)
        found.append(_fill(hole, "#232604", ' stroke="#9a9c5c" stroke-width="1"'))
    return "".join(found)


def _withered(roll: Roll, x: float, y: float, fresh: bool) -> str:
    return "".join(
        _fill(
            _blob(roll, x + roll(-15, 15), y + roll(-15, 15), roll(1, 2.8)),
            "#2b2630" if n % 3 else "#d6d2da",
        )
        for n in range(4)
    )


@dataclass(frozen=True)
class _Damage:
    # Of the patch, and how strong it is.
    color: str
    strength: float
    within: Callable[[Roll, float, float, bool], str]


_DONE = {
    "fire": _Damage("#130a04", 0.42, _burnt),
    "cold": _Damage("#cfe6f5", 0.28, _frost),
    "acid": _Damage("#56601c", 0.32, _pitted),
    "necrotic": _Damage("#3e3846", 0.4, _withered),
}
_BOLT = "lightning"


def _outline(cells: Collection[_Cell]) -> list[list[_Point]]:
    """The loops around the squares, clockwise around the outside, two points a side."""
    sides: dict[_Cell, list[_Cell]] = {}
    for x, y in sorted(cells):
        for beyond, a, b in (
            ((x, y - 1), (x, y), (x + 1, y)),
            ((x + 1, y), (x + 1, y), (x + 1, y + 1)),
            ((x, y + 1), (x + 1, y + 1), (x, y + 1)),
            ((x - 1, y), (x, y + 1), (x, y)),
        ):
            if beyond not in cells:
                sides.setdefault(a, []).append(b)
    loops = []
    while sides:
        start = at = min(sides)
        loop: list[_Point] = []
        while True:
            ends = sides[at]
            to = ends.pop()
            if not ends:
                del sides[at]
            loop.append((at[0] * _C, at[1] * _C))
            loop.append(((at[0] + to[0]) * _C / 2, (at[1] + to[1]) * _C / 2))
            at = to
            if at == start:
                break
        loops.append(loop)
    return loops


def _ragged(roll: Roll, loop: list[_Point]) -> list[_Point]:
    """The loop with round corners, pushed in and out."""
    for _ in range(max(1, min(7, len(loop) // 8))):
        around = zip([loop[-1], *loop[:-1]], loop, [*loop[1:], loop[0]], strict=True)
        loop = [((a[0] + 2 * b[0] + c[0]) / 4, (a[1] + 2 * b[1] + c[1]) / 4) for a, b, c in around]
    found = []
    for a, (x, y), c in zip([loop[-1], *loop[:-1]], loop, [*loop[1:], loop[0]], strict=True):
        across, down = c[0] - a[0], c[1] - a[1]
        push = roll(-5, 9) / (math.hypot(across, down) or 1)
        found.append((x + down * push, y - across * push))
    return found


def _patch(roll: Roll, cells: Collection[_Cell], color: str, strength: float) -> str:
    """One stain over all the squares, soft at its edge."""
    path = "".join(_round(_ragged(roll, loop)) for loop in _outline(cells))
    soft = (
        f' fill-opacity="{strength}" stroke="{color}" stroke-width="13" '
        f'stroke-opacity="{strength / 4:.2f}" stroke-linejoin="round"'
    )
    return _fill(path, color, soft)


def _chosen(kind: str, cells: Sequence[_Cell]) -> list[_Cell]:
    """The few squares that get a detail: about one of three, spread by chance."""
    many = max(2, min(16, round(len(cells) / 3)))
    return sorted(cells, key=lambda cell: _rolls(kind, cell)(0, 1))[:many]


def _middle(cells: Collection[_Cell]) -> _Point:
    columns, rows = zip(*cells, strict=True)
    return sum(columns) / len(columns), sum(rows) / len(rows)


def _course(cells: Sequence[_Cell]) -> tuple[_Point, bool]:
    """The direction in which the squares reach furthest, and whether they make a line."""
    mx, my = _middle(cells)
    xx = sum((x - mx) ** 2 for x, _ in cells)
    yy = sum((y - my) ** 2 for _, y in cells)
    xy = sum((x - mx) * (y - my) for x, y in cells)
    turn = math.atan2(2 * xy, xx - yy) / 2
    ux, uy = math.cos(turn), math.sin(turn)
    along = [(x - mx) * ux + (y - my) * uy for x, y in cells]
    across = [(y - my) * ux - (x - mx) * uy for x, y in cells]
    long, wide = max(along) - min(along), max(across) - min(across)
    return (ux, uy), long >= 2 and wide <= max(1.5, long / 4)


def _jagged(roll: Roll, points: Sequence[_Point]) -> str:
    """A crooked path through about these points."""
    path = f"M{points[0][0]:.1f} {points[0][1]:.1f}"
    side = 1
    for (a, b), (c, d) in pairwise(points):
        long = math.hypot(c - a, d - b) or 1
        for share in (0.33, 0.67):
            side = -side
            out = side * roll(3, 10) / long
            x, y = a + (c - a) * share - (d - b) * out, b + (d - b) * share + (c - a) * out
            path += f"L{x:.1f} {y:.1f}"
        path += f"L{c:.1f} {d:.1f}"
    return path


def _runs(cells: Sequence[_Cell], direction: _Point, low: Collection[_Cell]) -> list[list[_Point]]:
    """The points of a line, a square at a time, broken where it has no square to lie on."""
    ux, uy = direction
    step = 1 / max(abs(ux), abs(uy))
    bins: dict[int, list[_Cell]] = {}
    for x, y in cells:
        if (x, y) not in low:
            bins.setdefault(round((x * ux + y * uy) / step), []).append((x, y))
    runs: list[list[_Point]] = []
    last = None
    for key in sorted(bins):
        column, row = _middle(bins[key])
        if last is None or key - last > 1:
            runs.append([])
        runs[-1].append((column * _C + 20, row * _C + 20))
        last = key
    # Each run reaches to the edges of its first and last square.
    for run in runs:
        (a, b), (c, d) = run[0], run[-1]
        run.insert(0, (a - ux * 17, b - uy * 17))
        run.append((c + ux * 17, d + uy * 17))
    return runs


def _bolt(roll: Roll, cells: Sequence[_Cell], low: Collection[_Cell], fresh: bool) -> str:
    """One burn along the line of the area, or forked from its middle if it is no line."""
    direction, line = _course(cells)
    under = ""
    if line:
        runs = _runs(cells, direction, low)
    else:
        under = _patch(roll, set(cells), "#231d3f", 0.2)
        mx, my = _middle(cells)
        middle = (mx * _C + 20, my * _C + 20)
        # Toward the furthest square of each fifth of the way round.
        ends: dict[int, _Cell] = {}
        for x, y in sorted(cells, key=lambda c: math.dist(c, (mx, my))):
            if (x, y) not in low:
                ends[int((math.atan2(y - my, x - mx) / math.tau + 0.5) * 5) % 5] = (x, y)
        runs = []
        for _, (x, y) in sorted(ends.items()):
            end = (x * _C + 20, y * _C + 20)
            halfway = ((middle[0] + end[0]) / 2, (middle[1] + end[1]) / 2)
            runs.append([middle, halfway, end])
    trunk, spurs, sparks = "", "", []
    for run in runs:
        trunk += _jagged(roll, run)
        for n, (px, py) in enumerate(run[1:-1]):
            if n % 2:
                continue
            a, b = run[n], run[n + 2]
            turn = math.atan2(b[1] - a[1], b[0] - a[0]) + (1 if n % 4 else -1) * roll(0.7, 1.2)
            spurs += _jagged(roll, [(px, py), _at(px, py, roll(12, 21), turn)])
            sparks.append((px + roll(-9, 9), py + roll(-9, 9)))
    glow = ""
    if fresh:
        glow = "".join(_dot(x, y, roll(0.9, 1.7), "#e4d6ff") for x, y in sparks[:8])
    return (
        f'{under}<g opacity="0.3">{_stroke(trunk, "#1b1430", 15)}</g>'
        f'<g opacity="0.9">{_stroke(spurs, "#130d22", 2.2)}{_stroke(trunk, "#130d22", 4)}</g>'
        f"{glow}"
    )


def _area(trace: Trace, cells: Sequence[_Cell], low: Collection[_Cell]) -> str:
    roll = _rolls(trace.kind, min(trace.cells))
    fresh = trace.age <= _FRESH
    if trace.kind == _BOLT:
        return _bolt(roll, cells, low, fresh)
    done = _DONE[trace.kind]
    found = _patch(roll, set(cells), done.color, done.strength)
    if trace.kind == "fire":
        # An ashen rim, wide and faint, shows it on ground as dark as itself.
        rim = "".join(_round(_ragged(roll, loop)) for loop in _outline(set(cells)))
        found += f'<g opacity="0.25">{_stroke(rim, "#9a8170", 7)}</g>'
        # Blackest in the middle.
        x, y = _middle(cells)
        radius = min(70, 9 * math.sqrt(len(cells)))
        found += _fill(_blob(roll, x * _C + 20, y * _C + 20, radius), done.color, ' opacity="0.25"')
    # Nothing on a cart or a crate, which would look pasted there.
    for x, y in _chosen(trace.kind, [cell for cell in cells if cell not in low]):
        own = _rolls(trace.kind, x, y)
        found += done.within(own, x * _C + 20 + own(-6, 6), y * _C + 20 + own(-6, 6), fresh)
    return found


def _on(trace: Trace, here: Collection[_Cell]) -> list[_Cell]:
    return sorted(cell for cell in map(parse_cell, trace.cells) if cell in here)


def draw(traces: Sequence[Trace], here: Collection[_Cell], low: Collection[_Cell]) -> str:
    """The traces on the squares ``here``, in the order given. ``low``: those with low cover."""
    found: list[str] = []
    for trace in traces:
        cells = _on(trace, here)
        if not cells:
            continue
        if trace.kind in _LEFT:
            [(x, y)] = cells
            roll = _rolls(x, y, trace.kind)
            at = f'data-at="{x},{y}" transform="translate({x * _C} {y * _C})"'
            left = _LEFT[trace.kind](roll, trace.fell)
            found.append(f'<g data-trace="{trace.kind}" {at}>{left}</g>')
            continue
        marked = " ".join(f"{x},{y}" for x, y in cells)
        strength = _FADING[min(trace.age, len(_FADING) - 1)]
        found.append(
            f'<g data-trace="{trace.kind}" data-cells="{marked}" opacity="{strength}">'
            f"{_area(trace, cells, low)}</g>"
        )
    return f'<g class="traces">{"".join(found)}</g>' if found else ""


# In the legend, each by what it looks like.
_NAMES = {
    "fire": "scorch",
    "cold": "frost",
    "acid": "acid pits",
    "lightning": "lightning burns",
    "necrotic": "ash",
    "blood": "blood",
    "bone": "bone chips",
    "dust": "dust",
    "embers": "embers",
    "leaves": "leaves",
    "rubble": "crumbs",
    "slime": "slime",
    "water": "puddles",
}


def kinds(traces: Sequence[Trace], here: Collection[_Cell]) -> list[tuple[str, str]]:
    """What kinds lie on the squares ``here``, each with its name: areas first, the newest first."""
    there = [trace.kind for trace in traces if _on(trace, here)]
    areas = [kind for kind in there if kind not in _LEFT][::-1]
    creatures = [kind for kind in there if kind in _LEFT]
    return [(kind, _NAMES[kind]) for kind in dict.fromkeys([*areas, *creatures])]


def sample(kind: str) -> str:
    """For the legend: one square's worth."""
    roll = _rolls("legend", kind)
    if kind in _LEFT:
        return _LEFT[kind](roll, True)
    if kind == _BOLT:
        path = _jagged(roll, [(3, 34), (19, 22), (37, 5)])
        spur = _jagged(roll, [(19, 22), (33, 31)])
        return f"{_stroke(spur, '#130d22', 2.4)}{_stroke(path, '#130d22', 4.5)}"
    done = _DONE[kind]
    stain = _fill(_blob(roll, 20, 20, 17), done.color, f' opacity="{done.strength + 0.15:.2f}"')
    return stain + done.within(roll, 20, 20, True)


__all__ = ["draw", "kinds", "sample"]
