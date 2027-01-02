"""``roll_check`` and ``roll_save`` answer as ``resolve_check`` does, with the same dice.

Two generators start alike, one for each side, and are to end alike.
"""

from __future__ import annotations

import itertools
import random
from typing import get_args

import pytest

from dnd5e_engine.check import CheckKind, CheckResult, CheckSpec, resolve_check
from dnd5e_engine.creature.checks import (
    CheckOutcome,
    CheckRequest,
    SaveRequest,
    roll_check,
    roll_save,
)
from dnd5e_engine.creature.numbers import CreatureNumbers
from dnd5e_engine.events import Ability, AdvantageMode
from dnd5e_engine.rules.character import ABILITY_NAME_BY_CODE
from dnd5e_engine.rules.skills import SKILL_ABILITIES, Skill
from dnd5e_engine.types.effects import (
    ActiveEffect,
    ActiveEffectChange,
    ChangeMode,
    EffectSource,
)

CODE_BY_NAME: dict[str, Ability] = {name: code for code, name in ABILITY_NAME_BY_CODE.items()}
SKILLS: tuple[Skill, ...] = get_args(Skill)


def _numbers(spec: CheckSpec) -> CreatureNumbers:
    return CreatureNumbers(
        ability_scores={
            code: spec.ability_scores[name] for code, name in ABILITY_NAME_BY_CODE.items()
        },
        proficiency_bonus=spec.proficiency_bonus,
        save_proficiencies=frozenset(CODE_BY_NAME[name] for name in spec.proficient_saves),
        skill_proficiencies=frozenset(spec.proficient_skills),
        skill_expertise=frozenset(spec.expertise_skills),
        jack_of_all_trades=spec.jack_of_all_trades,
        reliable_talent=spec.reliable_talent,
    )


def _roll(spec: CheckSpec, rng: random.Random) -> CheckOutcome:
    """The request that asks what ``spec`` asks. ``resolve_check`` rolls a skill with
    the skill's own ability."""
    skill: Skill | None = None
    if spec.kind == "skill":
        skill = next(s for s in SKILLS if s == spec.skill)
        ability = CODE_BY_NAME[SKILL_ABILITIES[skill]]
    else:
        assert spec.ability is not None
        ability = CODE_BY_NAME[spec.ability]
    if spec.kind == "saving_throw":
        save = SaveRequest(ability, spec.dc, spec.advantage, spec.disadvantage, spec.active_effects)
        return roll_save(_numbers(spec), save, rng=rng)
    check = CheckRequest(
        ability, spec.dc, spec.advantage, spec.disadvantage, spec.active_effects, skill
    )
    return roll_check(_numbers(spec), check, rng=rng)


def _assert_same(expected: CheckResult, got: CheckOutcome, asked: CheckSpec) -> None:
    assert (got.natural, got.modifier, got.total) == (
        expected.natural_roll,
        expected.modifier,
        expected.roll_total,
    ), asked
    assert (got.succeeded, got.proficient) == (expected.success, expected.is_proficient), asked
    assert got.effect_breakdown == expected.effect_breakdown, asked


def _effect(
    key: str, mode: ChangeMode, value: bool | int | str, *, effect_id: str = "effect:bless"
) -> ActiveEffect:
    return ActiveEffect(
        id=effect_id,
        name="Bless",
        origin="cast:bless:char:a",
        target_id="char:b",
        changes=[ActiveEffectChange(key=key, mode=mode, value=value)],
    )


def test_the_table_of_what_a_host_asks_outside_a_fight() -> None:
    theirs, ours = random.Random(1), random.Random(1)
    scores = {
        "strength": 8,
        "dexterity": 14,
        "constitution": 12,
        "intelligence": 10,
        "wisdom": 16,
        "charisma": 18,
    }
    bless = _effect("check.bonus", "add", "1d4")
    kinds: tuple[CheckKind, ...] = get_args(CheckKind)
    overrides: tuple[dict[str, object], ...] = (
        {},
        {"advantage": True},
        {"disadvantage": True},
        {
            "jack_of_all_trades": True,
            "reliable_talent": True,
            "expertise_skills": ("perception",),
        },
    )
    for kind, over, effects in itertools.product(kinds, overrides, ((), (bless,))):
        spec = CheckSpec(
            kind=kind,
            skill="perception" if kind == "skill" else None,
            ability="wisdom",
            ability_scores=scores,
            proficient_skills=("perception",),
            proficient_saves=("wisdom",),
            proficiency_bonus=3,
            dc=15,
            active_effects=effects,
            rng=theirs,
            **over,  # type: ignore[arg-type]
        )
        _assert_same(resolve_check(spec), _roll(spec, ours), spec)
        assert ours.getstate() == theirs.getstate(), spec


def _random_key(pick: random.Random) -> str:
    ability = pick.choice(list(CODE_BY_NAME))
    return pick.choice(
        [
            "check.bonus",
            "check.skill_check.bonus",
            "check.ability_check.bonus",
            "save.bonus",
            "save.saving_throw.bonus",
            f"save.{ability}.bonus",
            *(
                f"flags.{edge}.{roll}{suffix}"
                for edge in ("advantage", "disadvantage")
                for roll in ("check", "save")
                for suffix in ("", f".{ability}")
            ),
            "attack.roll.bonus",
        ]
    )


def _random_effect(pick: random.Random) -> ActiveEffect:
    key = _random_key(pick)
    mode: ChangeMode = "override"
    value: bool | int | str = pick.choice([True, True, False, 1])
    if not key.startswith("flags.") or pick.random() < 0.2:
        mode = pick.choice(["add", "add", "add", "multiply", "upgrade", "downgrade", "override"])
        value = pick.choice([1, -2, 3, True, "1d4", "-1d4", "2", "1d6+1", "much"])
    effect = _effect(key, mode, value, effect_id=pick.choice(["effect:bless", "effect:guidance"]))
    effect.changes[0].priority = pick.choice([10, 20, 30])
    # Two of one spell count once; without a source each counts.
    if pick.random() < 0.5:
        spell = pick.choice(["bless", "guidance"])
        effect.source = EffectSource(kind="spell", id=spell, name=spell)
    return effect


def _random_spec(pick: random.Random, rng: random.Random) -> CheckSpec:
    kind: CheckKind = pick.choice(get_args(CheckKind))
    abilities = list(CODE_BY_NAME)
    return CheckSpec(
        kind=kind,
        skill=pick.choice(SKILLS) if kind == "skill" else None,
        ability=None if kind == "skill" else pick.choice(abilities),
        ability_scores={name: pick.randint(1, 30) for name in abilities},
        proficient_skills=tuple(pick.sample(SKILLS, pick.randint(0, len(SKILLS)))),
        proficient_saves=tuple(pick.sample(abilities, pick.randint(0, 6))),
        expertise_skills=tuple(pick.sample(SKILLS, pick.randint(0, len(SKILLS)))),
        proficiency_bonus=pick.randint(2, 9),
        dc=pick.choice([None, pick.randint(1, 30)]),
        advantage=pick.random() < 0.3,
        disadvantage=pick.random() < 0.3,
        jack_of_all_trades=pick.random() < 0.5,
        reliable_talent=pick.random() < 0.5,
        active_effects=tuple(_random_effect(pick) for _ in range(pick.randint(0, 4))),
        rng=rng,
    )


def test_random_rolls() -> None:
    pick = random.Random(20)
    for seed in range(5000):
        theirs, ours = random.Random(seed), random.Random(seed)
        spec = _random_spec(pick, theirs)
        _assert_same(resolve_check(spec), _roll(spec, ours), spec)
        assert ours.getstate() == theirs.getstate(), spec


ADVANTAGE = _effect("flags.advantage.check", "override", True)
DISADVANTAGE = _effect("flags.disadvantage.check.strength", "override", True)


def _trained(**stated: bool) -> CreatureNumbers:
    return CreatureNumbers(
        ability_scores={"str": 16, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 8},
        proficiency_bonus=3,
        save_proficiencies=frozenset(),
        skill_proficiencies=frozenset({"intimidation"}),
        skill_expertise=frozenset(),
        jack_of_all_trades=stated.get("jack_of_all_trades", False),
        reliable_talent=stated.get("reliable_talent", False),
    )


@pytest.mark.parametrize(
    ("who", "skill", "modifier", "proficient"),
    [
        (_trained(), "intimidation", 6, True),
        (_trained(), "athletics", 3, False),
        (_trained(jack_of_all_trades=True), "athletics", 4, False),
        (_trained(jack_of_all_trades=True), None, 3, False),
    ],
)
def test_a_skill_with_another_ability(
    who: CreatureNumbers, skill: Skill | None, modifier: int, proficient: bool
) -> None:
    rolled = roll_check(who, CheckRequest("str", skill=skill), rng=random.Random(1))
    assert (rolled.modifier, rolled.proficient) == (modifier, proficient)
    assert rolled.total == rolled.natural + modifier
    assert (rolled.mode, rolled.dice, rolled.succeeded) == ("normal", (rolled.natural,), None)


@pytest.mark.parametrize(
    ("request_", "mode", "dice", "natural"),
    [
        (CheckRequest("str"), "normal", (2,), 2),
        (CheckRequest("str", advantage=True), "advantage", (2, 3), 3),
        (CheckRequest("str", disadvantage=True), "disadvantage", (2, 3), 2),
        (CheckRequest("str", advantage=True, disadvantage=True), "normal", (2,), 2),
        (CheckRequest("str", active_effects=(ADVANTAGE,)), "advantage", (2, 3), 3),
        (CheckRequest("str", active_effects=(DISADVANTAGE,)), "disadvantage", (2, 3), 2),
        (CheckRequest("str", advantage=True, active_effects=(DISADVANTAGE,)), "normal", (2,), 2),
        # Reliable Talent raises what counts, and the dice stay those rolled.
        (CheckRequest("str", skill="intimidation"), "normal", (2,), 10),
        (CheckRequest("str", advantage=True, skill="intimidation"), "advantage", (2, 3), 10),
    ],
)
def test_the_mode_and_the_dice_rolled(
    request_: CheckRequest, mode: AdvantageMode, dice: tuple[int, ...], natural: int
) -> None:
    """``resolve_check`` states neither, so the comparisons above can't hold them.
    This generator's first two d20s are 2 and 3."""
    rolled = roll_check(_trained(reliable_talent=True), request_, rng=random.Random(2))
    assert (rolled.mode, rolled.dice, rolled.natural) == (mode, dice, natural)


def test_a_save_states_its_mode_and_dice() -> None:
    rolled = roll_save(_trained(), SaveRequest("str", advantage=True), rng=random.Random(2))
    assert (rolled.mode, rolled.dice, rolled.natural) == ("advantage", (2, 3), 3)
