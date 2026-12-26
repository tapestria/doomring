"""Draws what a fight left on the ground as SVG, by code alone.

Soft and without outlines, so that it can't be taken for a spell that still goes on, for ground
that slows or for cover. All that differs from mark to mark comes from the fight's seed and the
square, so every viewer and every redraw has the same."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256
from itertools import count

from dnd5e_engine import parse_cell

from glitnir_mcp.watching import Trace

_C = 40
_LOOKS = 4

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
    points = [_at(x, y, radius * roll(0.65, 1.3), n * math.tau / 9) for n in range(9)]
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
    chips = []
    for x, y in _strewn(roll, 9 if fell else 5, 15, 24):
        size, turn = roll(2, 4.6 if fell else 3.6), roll(0, math.tau)
        corners = [_at(x, y, size * roll(0.6, 1.2), turn + n * math.tau / 4) for n in range(4)]
        path = "M" + "L".join(f"{a:.1f} {b:.1f}" for a, b in corners) + "z"
        chips.append(_fill(path, "#8d8a83", ' stroke="#2a2825" stroke-width="1"'))
    specks = "".join(_dot(x, y, roll(0.6, 1.2), "#57544e") for x, y in _strewn(roll, 10, 12, 25))
    return f'<g opacity="0.85">{"".join(chips)}{specks}</g>'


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


def _burnt(roll: Roll) -> str:
    flecks = "".join(
        _fill(_blob(roll, x, y, roll(1, 3)), "#140d08") for x, y in _strewn(roll, 3, 3, 18)
    )
    embers = "".join(_dot(x, y, roll(0.7, 1.3), "#e0671c") for x, y in _strewn(roll, 3, 4, 18))
    return f"{flecks}{embers}"


def _frost(roll: Roll) -> str:
    stars = []
    for x, y in _strewn(roll, 4, 5, 17):
        long, turn = roll(2.6, 5), roll(0, 1)
        rays = "".join(
            f"M{x:.1f} {y:.1f}L{a:.1f} {b:.1f}"
            for a, b in (_at(x, y, long, turn + n * math.tau / 6) for n in range(6))
        )
        stars.append(f"{_stroke(rays, '#3d7397', 2)}{_stroke(rays, '#ffffff', 1)}")
    return "".join(stars)


def _pitted(roll: Roll) -> str:
    return "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{roll(1.4, 3.8):.1f}" fill="#b4c81e" '
        'stroke="#3f4a06" stroke-width="1.4"/>'
        for x, y in _strewn(roll, 6, 3, 18)
    )


def _struck(roll: Roll) -> str:
    branches = []
    x, y = _at(20, 20, roll(2, 8), roll(0, math.tau))
    for n in range(3):
        turn = n * math.tau / 3 + roll(-0.5, 0.5)
        path, (a, b) = f"M{x:.1f} {y:.1f}", (x, y)
        for step in range(3):
            a, b = _at(a, b, roll(4, 7), turn + roll(-0.9, 0.9))
            path += f"L{a:.1f} {b:.1f}"
            if step == 1:
                c, d = _at(a, b, roll(4, 7), turn + roll(0.8, 1.4))
                path += f"L{c:.1f} {d:.1f}M{a:.1f} {b:.1f}"
        branches.append(path)
    path = "".join(branches)
    soot = "".join(_dot(x, y, roll(0.8, 1.8), "#1b1430") for x, y in _strewn(roll, 5, 4, 18))
    halo = f'<g opacity="0.65">{_stroke(path, "#d5e6ff", 4.5)}</g>'
    return f"{halo}{_stroke(path, '#1b1430', 2)}{soot}"


def _withered(roll: Roll) -> str:
    return "".join(
        _fill(_blob(roll, x, y, roll(1, 2.6)), "#2b2630" if n % 3 else "#d6d2da")
        for n, (x, y) in enumerate(_strewn(roll, 11, 2, 19))
    )


@dataclass(frozen=True)
class _Damage:
    # Of the soft stain, and how strong it all is.
    color: str
    strength: float
    # What lies in the stain.
    within: Callable[[Roll], str]


_DONE = {
    "fire": _Damage("#140b05", 0.55, _burnt),
    "cold": _Damage("#cfe6f5", 0.4, _frost),
    "acid": _Damage("#7f9410", 0.55, _pitted),
    "lightning": _Damage("#231d3f", 0.6, _struck),
    "necrotic": _Damage("#3e3846", 0.6, _withered),
}


def _stains(damage: str, seed: int) -> str:
    """A few looks of one square, to be used over and over. Each reaches well into the squares
    beside it, so that a filled area has no rows and columns of its own."""
    done = _DONE[damage]
    looks = []
    for n in range(_LOOKS):
        roll = _rolls(seed, damage, n)
        x, y = 20 + roll(-4, 4), 20 + roll(-4, 4)
        stain = _fill(_blob(roll, x, y, 32), f"url(#stain-{damage})")
        looks.append(f'<g id="trace-{damage}-{n}">{stain}{done.within(roll)}</g>')
    stops = "".join(
        f'<stop offset="{at}" stop-color="{done.color}" stop-opacity="{share}"/>'
        for at, share in ((0, 0.75), (0.45, 0.6), (1, 0))
    )
    return f'<radialGradient id="stain-{damage}">{stops}</radialGradient>{"".join(looks)}'


def draw(traces: Sequence[Trace], here: Collection[tuple[int, int]]) -> str:
    """The traces on the squares ``here``, in the order given."""
    found: list[str] = []
    stains: dict[str, str] = {}
    for trace in traces:
        cells = sorted(cell for cell in map(parse_cell, trace.cells) if cell in here)
        if not cells:
            continue
        if trace.kind in _LEFT:
            [(x, y)] = cells
            roll = _rolls(trace.seed, x, y, trace.kind)
            at = f'data-at="{x},{y}" transform="translate({x * _C} {y * _C})"'
            left = _LEFT[trace.kind](roll, trace.fell)
            found.append(f'<g data-trace="{trace.kind}" {at}>{left}</g>')
            continue
        stains.setdefault(trace.kind, _stains(trace.kind, trace.seed))
        uses = "".join(
            f'<use href="#trace-{trace.kind}-{int(_rolls(trace.seed, x, y)(0, _LOOKS - 0.01))}" '
            f'x="{x * _C}" y="{y * _C}"/>'
            for x, y in cells
        )
        # The group's opacity: where squares overlap, it gets no darker.
        strength = _DONE[trace.kind].strength
        found.append(f'<g data-trace="{trace.kind}" opacity="{strength}">{uses}</g>')
    if not found:
        return ""
    defs = f"<defs>{''.join(stains.values())}</defs>" if stains else ""
    return f'<g class="traces">{defs}{"".join(found)}</g>'


def sample() -> str:
    """For the legend."""
    return _blood(_rolls("legend"), True)


__all__ = ["draw", "sample"]
