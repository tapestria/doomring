"""Who sees whom in a fight, for what the page of a fight may tell."""

from __future__ import annotations

from collections.abc import Collection

from dnd5e_engine.spatial import GridTopology
from dnd5e_engine.types.combat import Combatant

# A creature with one of these sees nothing.
SENSELESS = frozenset({"petrified", "unconscious"})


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


__all__ = ["SENSELESS", "sees", "sees_cell"]
