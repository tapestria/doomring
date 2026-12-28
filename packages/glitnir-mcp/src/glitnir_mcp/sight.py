"""Who sees whom in a fight, for what the page of a fight may tell."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Hashable, Iterable
from functools import partial
from hashlib import sha256

from dnd5e_engine import GridScene, cell_id
from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.types.combat import Combatant

# A creature with one of these sees nothing.
SENSELESS = frozenset({"petrified", "unconscious"})
# How many views over a whole map stay in memory. Each has one byte for each open square, and the
# largest maps have 2,500 squares.
MOST_VIEWS = 1000


def sees(
    ground: GridTopology,
    eye: Combatant,
    at: str,
    eye_has: Collection[str],
    there: str,
    other_has: Collection[str],
) -> bool:
    """SRD 5.2 Blinded, Invisible, Blindsight and Truesight, as the engine reads them. Whoever
    hides has the Invisible condition. ``at``: where ``eye`` stands, and ``eye_has``: its
    conditions. ``there`` and ``other_has``: the same of whom it looks for."""
    blindsight, truesight = (
        bool(feet) and ground.within_range(at, there, feet or 0)
        for feet in (eye.senses.blindsight, eye.senses.truesight)
    )
    if "invisible" in other_has and not (blindsight or truesight):
        return False
    return sees_cell(ground, eye, at, eye_has, there)


def sees_cell(
    ground: GridTopology, eye: Combatant, at: str, eye_has: Collection[str], cell: str
) -> bool:
    if "blinded" in eye_has:
        reach = eye.senses.blindsight
        if not reach or not ground.within_range(at, cell, reach):
            return False
    return ground.can_see(at, cell, eye.senses)


class _Views:
    """What was seen from a square, for each square of its map. On a large map with many walls or
    heights a view takes a tenth of a second and more, so only a hero who moved costs one. The
    ones untouched for longest go first."""

    def __init__(self) -> None:
        self._views: OrderedDict[Hashable, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def find(self, key: Hashable, look: Callable[[], bytes]) -> bytes:
        with self._lock:
            if view := self._views.get(key):
                self._views.move_to_end(key)
                return view
        view = look()
        with self._lock:
            self._views[key] = view
            while len(self._views) > MOST_VIEWS:
                self._views.popitem(last=False)
        return view


_VIEWS = _Views()


def _view(
    ground: GridTopology, eye: Combatant, at: str, eye_has: Collection[str], cells: Iterable[str]
) -> bytes:
    return bytes(sees_cell(ground, eye, at, eye_has, cell) for cell in cells)


def unseen(
    scene: GridScene,
    ground: GridTopology,
    eyes: Iterable[tuple[Combatant, str, Collection[str]]],
) -> frozenset[str]:
    """The open squares that none of ``eyes`` sees: each a creature, where it stands and its
    conditions. ``ground``: of ``scene``."""
    solid = set(scene.blocked_cells)
    every = (cell_id(x, y) for y in range(scene.height) for x in range(scene.width))
    cells = [cell for cell in every if cell not in solid]
    # The whole of it, so that no other map can ever answer for this one.
    land = sha256(scene.model_dump_json().encode()).digest()
    views = [
        _VIEWS.find(
            (land, at, eye.senses, "blinded" in has),
            partial(_view, ground, eye, at, has, cells),
        )
        for eye, at, has in eyes
    ]
    return frozenset(cell for cell, *by in zip(cells, *views, strict=True) if not any(by))


__all__ = ["MOST_VIEWS", "SENSELESS", "sees", "sees_cell", "unseen"]
