"""A Short or Long Rest for one creature, over Hit Point Dice of every size.

SRD 5.2 Short Rest: "For each Hit Point Die you spend in this way, roll the die and
add your Constitution modifier to it. You regain Hit Points equal to the total
(minimum of 1 Hit Point). You can decide to spend an additional Hit Point Die after
each roll." Long Rest: "You regain all lost Hit Points and all spent Hit Point Dice."
and "If you have the Exhaustion condition, its level decreases by 1." Multiclassing:
"If your classes give you Hit Dice of different types, track them separately." Pact
Magic: "You regain all expended Pact Magic spell slots when you finish a Short or Long
Rest." Dice of the largest size are spent first.

Named differences from the SRD:

* Nothing refuses a rest at 0 Hit Points, or a second Long Rest too soon. SRD: "To
  start a Long Rest, you must have at least 1 Hit Point" (a Short Rest the same), and
  "you must wait at least 16 hours before starting another one."
* A Long Rest takes no Temporary Hit Points away; there are none here. SRD: "Temporary
  Hit Points last until they're depleted or you finish a Long Rest."
* A Long Rest also gives back what returns at dawn or dusk. SRD: "Magic items often
  have charges or properties that recharge at the next dawn or some other specified
  time."
* A reduced Hit Point maximum or ability score stays reduced: nothing in the engine
  reduces either, so the caller restores both before the rest. SRD: "If your Hit Point
  maximum was reduced, it returns to normal" and "If any of your ability scores were
  reduced, they return to normal."
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from dnd5e_engine.creature.resources import Recovery, SlotPools, recover
from dnd5e_engine.rest import RecoveryPeriod

_SHORT_REST_PERIODS: Final[tuple[RecoveryPeriod, ...]] = ("sr",)
_LONG_REST_PERIODS: Final[tuple[RecoveryPeriod, ...]] = ("lr", "sr", "day", "dawn", "dusk")

UntilFull = Literal["until_full"]


@dataclass(frozen=True)
class Resting:
    """A creature as a rest finds it. Hit Point Dice are die size to number of dice;
    ``uses_spent`` is counter key to uses spent (``creature/resources``)."""

    hp: int
    hp_max: int
    """The maximum with no reduction: a Long Rest ends at this number."""
    constitution_modifier: int
    exhaustion: int
    hit_dice: Mapping[int, int]
    hit_dice_max: Mapping[int, int]
    slots: SlotPools
    slots_max: SlotPools
    uses_spent: Mapping[str, int]


@dataclass(frozen=True)
class HitDieRoll:
    size: int
    regained: int
    """The die plus Constitution, at least 1, before the Hit Point maximum."""


@dataclass(frozen=True)
class Rested:
    hp: int
    exhaustion: int
    hit_dice: Mapping[int, int]
    slots: SlotPools
    uses_spent: Mapping[str, int]
    rolls: tuple[HitDieRoll, ...]


def short_rest(
    who: Resting,
    hit_dice: Mapping[int, int] | UntilFull,
    *,
    recovery: Mapping[str, Recovery],
    rng: random.Random,
) -> Rested:
    """``hit_dice`` is how many dice of each size to spend, or ``"until_full"``: one
    after another while Hit Points are missing and a die is left. Raises ``ValueError``
    for a negative number or more dice than are left, before any die is rolled."""
    if hit_dice != "until_full":
        for size, count in hit_dice.items():
            available = who.hit_dice.get(size, 0)
            if not 0 <= count <= available:
                raise ValueError(f"cannot spend {count} d{size} Hit Dice; {available} left")
    dice = dict(who.hit_dice)
    hp = who.hp
    rolls: list[HitDieRoll] = []
    for size in sorted(dice, reverse=True):
        wanted = dice[size] if hit_dice == "until_full" else hit_dice.get(size, 0)
        for _ in range(wanted):
            if hit_dice == "until_full" and hp >= who.hp_max:
                break
            regained = max(1, rng.randint(1, size) + who.constitution_modifier)
            rolls.append(HitDieRoll(size, regained))
            dice[size] -= 1
            hp = min(who.hp_max, hp + regained)
    return Rested(
        hp=hp,
        exhaustion=who.exhaustion,
        hit_dice=dice,
        slots=SlotPools(who.slots.spellcasting, dict(who.slots_max.pact)),
        uses_spent=_recovered(who.uses_spent, _SHORT_REST_PERIODS, recovery, rng),
        rolls=tuple(rolls),
    )


def long_rest(who: Resting, *, recovery: Mapping[str, Recovery], rng: random.Random) -> Rested:
    """``rng`` rolls the charges that come back by a die."""
    return Rested(
        hp=who.hp_max,
        exhaustion=max(0, who.exhaustion - 1),
        hit_dice=dict(who.hit_dice_max),
        slots=SlotPools(dict(who.slots_max.spellcasting), dict(who.slots_max.pact)),
        uses_spent=_recovered(who.uses_spent, _LONG_REST_PERIODS, recovery, rng),
        rolls=(),
    )


def _recovered(
    uses_spent: Mapping[str, int],
    periods: tuple[RecoveryPeriod, ...],
    recovery: Mapping[str, Recovery],
    rng: random.Random,
) -> dict[str, int]:
    after = dict(uses_spent)
    for period in periods:
        after.update(recover(after, period, recovery=recovery, rng=rng))
    return after


__all__ = [
    "HitDieRoll",
    "Rested",
    "Resting",
    "UntilFull",
    "long_rest",
    "short_rest",
]
