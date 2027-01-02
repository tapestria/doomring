"""SRD 5.2 Resistance, Vulnerability and Immunity: what they leave of an amount of damage.

It lives with the rules, below both the activities that roll damage and the creature
that takes it, so that one copy can serve both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from dnd5e_engine.events import DamageAdjustment, DamageType


@dataclass(frozen=True)
class DamageDefenses:
    """The damage types a creature has Resistance, Vulnerability and Immunity to, for
    the damage at hand: a Resistance that a magic weapon overcomes is left out by
    whoever asks. ``"all"`` stands for every type (Petrified)."""

    resistances: frozenset[DamageType | Literal["all"]] = frozenset()
    vulnerabilities: frozenset[DamageType | Literal["all"]] = frozenset()
    immunities: frozenset[DamageType | Literal["all"]] = frozenset()


@dataclass(frozen=True)
class Defended:
    amount: int
    adjustments: tuple[DamageAdjustment, ...]  # what applied, in the order it did


def after_defenses(amount: int, damage_type: DamageType, defenses: DamageDefenses) -> Defended:
    """SRD 5.2 Order of Application: "adjustments such as bonuses, penalties, or
    multipliers are applied first; Resistance is applied second; and Vulnerability is
    applied third." Resistance halves "(round down)" and counts once, and Immunity
    leaves nothing. ``amount`` already holds the adjustments; "it's possible to deal
    0 damage but not negative damage"."""
    amount = max(0, amount)
    applied: list[DamageAdjustment] = []
    if _covers(defenses.resistances, damage_type):
        applied.append("resistance")
        amount //= 2
    if _covers(defenses.vulnerabilities, damage_type):
        applied.append("vulnerability")
        amount *= 2
    if _covers(defenses.immunities, damage_type):
        applied.append("immunity")
        amount = 0
    return Defended(amount, tuple(applied))


def _covers(types: frozenset[DamageType | Literal["all"]], damage_type: DamageType) -> bool:
    return damage_type in types or "all" in types


__all__ = ["DamageDefenses", "Defended", "after_defenses"]
