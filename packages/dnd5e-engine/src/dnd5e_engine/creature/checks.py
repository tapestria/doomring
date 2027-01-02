"""One ability check and one saving throw of anybody, outside a fight.

A roll counts what the creature's ``CreatureNumbers`` state and what the caller
passes: its Advantage, its Disadvantage and the effects that lie on it. What is
the creature's state or a trait of its own does not count, although the SRD 5.2
applies it to these rolls too. Named differences:

* Exhaustion: "When you make a D20 Test, the roll is reduced by 2 times your
  Exhaustion level."
* Conditions: Poisoned, "You have Disadvantage on attack rolls and ability
  checks"; Paralyzed, "You automatically fail Strength and Dexterity saving
  throws."
* Halfling Luck: "When you roll a 1 on the d20 of a D20 Test, you can reroll the
  die, and you must use the new roll."
* Tools: "If you have proficiency with a tool, you can add your Proficiency Bonus
  to any ability check you make that uses the tool", and Reliable Talent covers
  "one of your skill or tool proficiencies". A request names skills only, so a
  check with a tool gets neither.

``resolve_check`` leaves out the first three as well, but not the tools: it takes
any name as a skill, and adds both to one that is among the proficiencies.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Literal

from dnd5e_engine.activities.d20 import AdvantageSources, roll_d20_test
from dnd5e_engine.creature.numbers import CreatureNumbers
from dnd5e_engine.events import Ability, AdvantageMode
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE
from dnd5e_engine.rules.effects import apply_changes_to_check, once_per_spell
from dnd5e_engine.rules.skills import Skill, skill_proficiency_bonus
from dnd5e_engine.types.effects import ActiveEffect

#: The word an effect's keys use for the roll: ``flags.advantage.check``.
_Roll = Literal["check", "save"]


@dataclass(frozen=True)
class _D20Request:
    ability: Ability
    dc: int | None = None
    advantage: bool = False
    disadvantage: bool = False
    # The caller picks the effects that apply to this roll.
    active_effects: tuple[ActiveEffect, ...] = ()


@dataclass(frozen=True)
class CheckRequest(_D20Request):
    # Any skill may go with any ability.
    skill: Skill | None = None


@dataclass(frozen=True)
class SaveRequest(_D20Request):
    pass


@dataclass(frozen=True)
class CheckOutcome:
    """A check or a save, rolled. ``total`` is ``natural + modifier``."""

    # The die that counts, which Reliable Talent may have raised above the one rolled.
    natural: int
    # Holds what the effects added, their dice included.
    modifier: int
    total: int
    # None when the request states no DC.
    succeeded: bool | None
    proficient: bool
    mode: AdvantageMode
    # Every d20 drawn, in draw order.
    dice: tuple[int, ...]
    effect_breakdown: tuple[str, ...]


def roll_check(who: CreatureNumbers, request: CheckRequest, *, rng: random.Random) -> CheckOutcome:
    skill = request.skill
    modifier = who.check_modifier(request.ability, skill).total
    proficient = skill is not None and skill in who.skill_proficiencies
    if skill is not None and not proficient:
        # Jack of All Trades, which ``check_modifier`` leaves to the roller.
        modifier += skill_proficiency_bonus(
            who.proficiency_bonus, proficient=False, jack_of_all_trades=who.jack_of_all_trades
        )
    kind = "ability_check" if skill is None else "skill_check"
    return _roll(
        request,
        modifier=modifier,
        proficient=proficient,
        floor=10 if proficient and who.reliable_talent else 1,
        roll="check",
        buckets=("check.bonus", f"check.{kind}.bonus"),
        rng=rng,
    )


def roll_save(who: CreatureNumbers, request: SaveRequest, *, rng: random.Random) -> CheckOutcome:
    ability_name = ABILITY_NAME_BY_CODE[request.ability]
    return _roll(
        request,
        modifier=who.save_modifier(request.ability).total,
        proficient=request.ability in who.save_proficiencies,
        floor=1,
        roll="save",
        buckets=("save.bonus", "save.saving_throw.bonus", f"save.{ability_name}.bonus"),
        rng=rng,
    )


def _roll(
    request: _D20Request,
    *,
    modifier: int,
    proficient: bool,
    floor: int,
    roll: _Roll,
    buckets: tuple[str, ...],
    rng: random.Random,
) -> CheckOutcome:
    advantage = request.advantage or _flagged(request, "advantage", roll)
    disadvantage = request.disadvantage or _flagged(request, "disadvantage", roll)
    sources = AdvantageSources(
        advantage=("flag",) if advantage else (),
        disadvantage=("flag",) if disadvantage else (),
    )
    d20 = roll_d20_test(rng, modifier, sources)
    natural = max(d20.kept, floor)
    # The d20 is drawn before the dice of the effects, and the buckets in order.
    effects = once_per_spell(request.active_effects)
    total = natural + modifier
    breakdown: list[str] = []
    for bucket in buckets:
        total, lines = apply_changes_to_check(total, bucket, effects, rng)
        breakdown.extend(lines)
    return CheckOutcome(
        natural=natural,
        modifier=total - natural,
        total=total,
        succeeded=None if request.dc is None else total >= request.dc,
        proficient=proficient,
        mode=d20.mode,
        dice=d20.dice,
        effect_breakdown=tuple(breakdown),
    )


def _flagged(request: _D20Request, edge: Literal["advantage", "disadvantage"], roll: _Roll) -> bool:
    """Whether an effect gives the ``edge`` to every such roll, or to this ability's."""
    root = f"flags.{edge}.{roll}"
    keys = (root, f"{root}.{ABILITY_NAME_BY_CODE[request.ability]}")
    return any(
        change.mode == "override" and change.value is True and change.key in keys
        for effect in request.active_effects
        for change in effect.changes
    )


__all__ = ["CheckOutcome", "CheckRequest", "SaveRequest", "roll_check", "roll_save"]
