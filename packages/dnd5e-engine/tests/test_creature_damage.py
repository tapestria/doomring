"""``creature/damage`` on the cases of the damage and healing folds.

Each case is data. It is held against the pure function, and against the fold of
a fight that is put into the same state, so the two agree until one replaces the
other.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, replace
from typing import Any, get_args

import pytest

from dnd5e_engine import ActiveEffect, CombatHandle
from dnd5e_engine.activities.apply import _adjustments, _apply_modifiers
from dnd5e_engine.combat.event_folding import _emit
from dnd5e_engine.combat.live_state import _LiveCombat
from dnd5e_engine.combat.roster import _feature_use_spent, _update_combatant
from dnd5e_engine.creature.damage import (
    Body,
    DamageDefenses,
    Fate,
    Harm,
    HeldBy,
    Hit,
    Holds,
    Mortality,
    RelentlessRage,
    Vitals,
    WakeCause,
    after_defenses,
    gain_temp_hp,
    heal,
    kill_outright,
    regain_on_natural_20,
    take_damage,
    wakes,
)
from dnd5e_engine.death_saves import DeathSaveState, roll_death_save
from dnd5e_engine.events import (
    ConcentrationCheck,
    DamageApplied,
    DamageType,
    Death,
    HealingApplied,
    HeldOn,
    KnockedOut,
    SaveRolled,
    TempHpApplied,
    Unconscious,
)
from dnd5e_engine.types.conditions import ActiveCondition
from dnd5e_engine.types.effects import EffectSource
from tests.c21_support import act, combatant, events, pc, start

HERO, FOE = "char:hero", "mon:foe"

# -- Defences. --

#: (amount, Resistance, Vulnerability, Immunity, what lands)
DEFENDED = [
    (11, False, False, False, 11),
    (11, True, False, False, 5),
    (11, False, True, False, 22),
    (11, True, True, False, 10),  # halved first: 5, then doubled
    (28 - 5, True, True, False, 22),  # the SRD's own example
    (11, False, False, True, 0),
    (11, True, True, True, 0),
    (1, True, False, False, 0),
    (-3, False, True, False, 0),
]


@pytest.mark.parametrize(("amount", "resisted", "vulnerable", "immune", "lands"), DEFENDED)
def test_the_order_of_defences(
    amount: int, resisted: bool, vulnerable: bool, immune: bool, lands: int
) -> None:
    def to_fire(has: bool) -> frozenset[Any]:
        return frozenset({"fire"} if has else ())

    defenses = DamageDefenses(to_fire(resisted), to_fire(vulnerable), to_fire(immune))
    assert after_defenses(amount, "fire", defenses).amount == lands
    assert after_defenses(amount, "cold", defenses).amount == max(0, amount)


def test_defences_are_those_of_the_damage_resolver() -> None:
    lists: list[frozenset[Any]] = [frozenset(), frozenset({"fire"}), frozenset({"all"})]
    kinds: tuple[DamageType, ...] = get_args(DamageType)
    for resisted, vulnerable, immune in itertools.product(lists, repeat=3):
        defenses = DamageDefenses(resisted, vulnerable, immune)
        for kind, amount in itertools.product(kinds, (0, 1, 7, 10)):
            ours = after_defenses(amount, kind, defenses)
            assert ours.amount == _apply_modifiers(amount, kind, resisted, immune, vulnerable)
            assert list(ours.adjustments) == _adjustments(kind, resisted, immune, vulnerable)


# -- Harm. --


@dataclass(frozen=True)
class Case:
    name: str
    amount: int
    hp: int = 20
    temp: int = 0
    hp_max: int = 20
    mortality: Mortality = Mortality.CHARACTER
    saves: tuple[int, int, bool] = (0, 0, False)  # successes, failures, stable
    knocked_out: bool = False
    critical: bool = False
    knock_out: bool = False
    immune: bool = False  # to Unconscious
    ward: bool = False
    fortitude: bool = False
    # What is expected.
    left: int = 0
    temp_left: int = 0
    fate: Fate | None = None
    held_by: HeldBy | None = None
    failures: int = 0
    dc: int | None = 10


MONSTER, LIKE = Mortality.MONSTER, Mortality.LIKE_A_CHARACTER

CASES = [
    Case("nothing gets through an immunity", 0, left=20, dc=None),
    Case("a plain hit", 7, left=13),
    Case("temporary hit points go first", 7, temp=5, left=18),
    Case("temporary hit points take it all", 4, temp=5, left=20, temp_left=1),
    Case("half the damage is the DC", 31, hp=60, hp_max=60, left=29, dc=15),
    Case("the DC stops at 30", 90, hp=100, hp_max=100, left=10, dc=30),
    Case("damage the temporary ones took was taken", 30, temp=40, left=20, temp_left=10, dc=15),
    Case("down to 0", 20, fate=Fate.FALLS_UNCONSCIOUS),
    Case("just short of massive", 39, fate=Fate.FALLS_UNCONSCIOUS, dc=19),
    Case("massive damage", 40, fate=Fate.DIES_OUTRIGHT, dc=20),
    Case("temporary hit points count against massive", 44, temp=5, fate=Fate.FALLS_UNCONSCIOUS,
         dc=22),
    Case("damage at 0", 3, hp=0, fate=Fate.FAILS_DEATH_SAVES, failures=1),
    Case("a critical hit at 0", 3, hp=0, critical=True, fate=Fate.FAILS_DEATH_SAVES, failures=2),
    Case("the third failure", 3, hp=0, saves=(0, 2, False), fate=Fate.DIES_OF_DEATH_SAVES,
         failures=3),
    Case("a stable creature starts again", 3, hp=0, saves=(2, 1, True),
         fate=Fate.FAILS_DEATH_SAVES, failures=1),
    Case("as much as the maximum at 0", 20, hp=0, fate=Fate.DIES_OUTRIGHT),
    Case("nothing through at 0", 0, hp=0, dc=None),
    Case("temporary hit points at 0", 3, hp=0, temp=5, temp_left=2),
    Case("a monster dies at 0", 20, mortality=MONSTER, fate=Fate.DIES),
    Case("a monster hit past its maximum dies the same way", 90, mortality=MONSTER,
         fate=Fate.DIES, dc=30),
    Case("a foe like a character, slain by one", 20, mortality=LIKE, fate=Fate.DIES),
    Case("a pulled blow", 25, knock_out=True, left=1, fate=Fate.KNOCKED_OUT, dc=12),
    Case("a pulled blow kills nobody", 90, knock_out=True, left=1, fate=Fate.KNOCKED_OUT, dc=30),
    Case("a pulled blow on a monster", 25, knock_out=True, mortality=MONSTER, left=1,
         fate=Fate.KNOCKED_OUT, dc=12),
    Case("a pulled blow that drops nothing", 5, knock_out=True, left=15),
    Case("a pulled blow on the immune", 25, knock_out=True, immune=True, left=1, dc=12),
    Case("a pulled blow at 0", 3, hp=0, knock_out=True, fate=Fate.FAILS_DEATH_SAVES, failures=1),
    Case("a knocked-out creature that keeps a hit point", 0, hp=1, knocked_out=True, left=1,
         dc=None),
    Case("a knocked-out creature that drops", 5, hp=1, knocked_out=True,
         fate=Fate.FALLS_UNCONSCIOUS),
    Case("death ward", 25, ward=True, left=1, held_by=HeldBy.DEATH_WARD, dc=12),
    Case("death ward against massive damage", 90, ward=True, left=1, held_by=HeldBy.DEATH_WARD,
         dc=30),
    Case("death ward waits for a drop", 5, ward=True, left=15),
    Case("death ward does nothing at 0", 3, hp=0, ward=True, fate=Fate.FAILS_DEATH_SAVES,
         failures=1),
    Case("death ward lets a pulled blow pass", 25, ward=True, knock_out=True, left=1,
         fate=Fate.KNOCKED_OUT, dc=12),
    Case("undead fortitude", 25, mortality=MONSTER, fortitude=True, left=1,
         held_by=HeldBy.UNDEAD_FORTITUDE, dc=12),
    Case("undead fortitude spares the ward", 25, mortality=MONSTER, fortitude=True, ward=True,
         left=1, held_by=HeldBy.UNDEAD_FORTITUDE, dc=12),
    Case("undead fortitude raises nothing", 3, hp=0, mortality=MONSTER, fortitude=True,
         fate=Fate.DIES),
]  # fmt: skip


def _pure(case: Case) -> Harm:
    successes, failures, stable = case.saves
    return take_damage(
        Vitals(
            hp=case.hp,
            temp_hp=case.temp,
            knocked_out=case.knocked_out,
            death_saves=DeathSaveState(successes, failures, stable),
        ),
        Body(
            case.hp_max,
            case.mortality,
            hostile=case.mortality is not Mortality.CHARACTER,
            unconscious_immune=case.immune,
        ),
        Hit(
            case.amount,
            critical=case.critical,
            knock_out=case.knock_out,
            by_a_character=case.mortality is not Mortality.CHARACTER,
        ),
        Holds(undead_fortitude_held=case.fortitude, death_ward=case.ward),
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_harm(case: Case) -> None:
    harm = _pure(case)
    after = harm.after
    assert (after.hp, after.temp_hp) == (case.left, case.temp_left)
    assert (harm.fate, harm.held_by, harm.concentration_dc) == (case.fate, case.held_by, case.dc)
    assert harm.absorbed == min(case.temp, case.amount)
    assert after.death_saves.failures == case.failures
    assert after.dead == (case.fate in (Fate.DIES, Fate.DIES_OUTRIGHT, Fate.DIES_OF_DEATH_SAVES))
    knocked = case.fate is Fate.KNOCKED_OUT or (case.knocked_out and after.hp > 0)
    assert after.knocked_out == knocked
    # The input is as it was.
    assert harm.before.death_saves == DeathSaveState(*case.saves)


def _landed(live: _LiveCombat, target_id: str, spell: str) -> None:
    live.active_effects.setdefault(target_id, []).append(
        ActiveEffect(
            id=f"effect:{spell}",
            name=spell,
            origin=f"spell:{spell}:{target_id}",
            target_id=target_id,
            source=EffectSource(kind="spell", id=spell, name=spell),
        )
    )


def _put(live: _LiveCombat, target_id: str, hp: int, temp: int, hp_max: int, **fields: Any) -> None:
    live.tracked_hp[target_id] = hp
    live.tracked_temp_hp[target_id] = temp
    _update_combatant(live, target_id, hp_current=hp, temp_hp=temp, hp_max=hp_max, **fields)


def _damage(live: _LiveCombat, target_id: str, amount: int, **fields: Any) -> None:
    _emit(
        live,
        DamageApplied(
            target_id=target_id,
            amount=amount,
            damage_type="force",
            is_overkill=False,
            **fields,
        ),
        dealer_id=HERO if target_id == FOE else FOE,
    )


_DEATHS = {"damage": Fate.DIES, "instant_kill": Fate.DIES_OUTRIGHT,
           "death_saves": Fate.DIES_OF_DEATH_SAVES}  # fmt: skip


def _folded_fate(live: _LiveCombat, target_id: str, before: DeathSaveState) -> Fate | None:
    if deaths := events(live, Death):
        return _DEATHS[deaths[-1].reason]
    if events(live, KnockedOut):
        return Fate.KNOCKED_OUT
    if events(live, Unconscious):
        return Fate.FALLS_UNCONSCIOUS
    saves = DeathSaveState.from_dict(combatant(live, target_id).death_saves or {})
    # Damage leaves a dying creature's tally changed, and nobody else's.
    return Fate.FAILS_DEATH_SAVES if saves != before else None


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_the_fight_folds_the_same(case: Case) -> None:
    target_id = HERO if case.mortality is Mortality.CHARACTER else FOE
    _, live = start([pc(HERO)], seed=1)
    successes, failures, stable = case.saves
    conditions = []
    if case.knocked_out or (case.hp == 0 and case.mortality is Mortality.CHARACTER):
        conditions.append(
            ActiveCondition(
                condition="unconscious", source_entity_id="implied:event", scope="combat"
            )
        )
    _put(
        live,
        target_id,
        case.hp,
        case.temp,
        case.hp_max,
        death_saves=DeathSaveState(successes, failures, stable).to_dict(),
        like_a_character=case.mortality is Mortality.LIKE_A_CHARACTER,
        condition_immunities=["unconscious"] if case.immune else [],
        conditions=conditions,
    )
    if case.knocked_out:
        live.knocked_out_ids.add(target_id)
    if case.ward:
        _landed(live, target_id, "death-ward")
    if case.fortitude:
        live.undead_fortitude_holds[target_id] = True
    live.concentration_chain[target_id] = [(target_id, "effect:bless", "spell:bless:x")]

    _damage(live, target_id, case.amount, is_crit=case.critical, knock_out=case.knock_out)

    harm = _pure(case)
    after = harm.after
    folded = combatant(live, target_id)
    assert (live.tracked_hp[target_id], live.tracked_temp_hp[target_id]) == (
        after.hp,
        after.temp_hp,
    )
    assert folded.is_alive == (not after.dead)
    assert (target_id in live.knocked_out_ids) == after.knocked_out
    saves = DeathSaveState.from_dict(folded.death_saves or {})
    assert saves.failures == after.death_saves.failures
    assert _folded_fate(live, target_id, DeathSaveState(successes, failures, stable)) == harm.fate
    assert [check.dc for check in events(live, ConcentrationCheck)] == (
        [] if harm.concentration_dc is None else [harm.concentration_dc]
    )
    if case.ward:
        spent = not live.active_effects.get(target_id)
        assert spent == (harm.held_by is HeldBy.DEATH_WARD)


def test_a_summon_leaves_at_0_and_cannot_be_knocked_out() -> None:
    body = Body(20, Mortality.SUMMON)
    for knock_out in (False, True):
        harm = take_damage(Vitals(hp=5), body, Hit(50, knock_out=knock_out), Holds())
        assert (harm.fate, harm.after.hp, harm.after.dead) == (Fate.LEAVES, 0, False)


def test_who_is_spared_the_death_of_a_monster() -> None:
    """A foe treated like a character that no character slew, and an ally that one did."""
    for hostile, by_a_character in ((True, False), (False, True)):
        body = Body(20, LIKE, hostile=hostile)
        harm = take_damage(Vitals(hp=20), body, Hit(90, by_a_character=by_a_character), Holds())
        assert harm.fate is Fate.FALLS_UNCONSCIOUS


def test_the_dead_only_lose_temporary_hit_points() -> None:
    gone = Vitals(hp=0, temp_hp=3, dead=True)
    harm = take_damage(gone, Body(20, Mortality.CHARACTER), Hit(30), Holds(death_ward=True))
    assert (harm.after, harm.fate, harm.held_by) == (replace(gone, temp_hp=0), None, None)


# -- The features that hold a creature up. --


def _rage(succeeds: bool, asked: list[int], uses_spent: int = 0) -> RelentlessRage:
    def save(dc: int) -> bool:
        asked.append(dc)
        return succeeds

    return RelentlessRage(uses_spent=uses_spent, barbarian_level=11, save=save)


@pytest.mark.parametrize(
    ("succeeds", "endurance", "held_by", "left"),
    [
        (True, True, HeldBy.RELENTLESS_RAGE, 22),
        (True, False, HeldBy.RELENTLESS_RAGE, 22),
        (False, True, HeldBy.RELENTLESS_ENDURANCE, 1),
        (False, False, None, 0),
    ],
)
def test_the_rage_is_tried_before_the_endurance(
    succeeds: bool, endurance: bool, held_by: HeldBy | None, left: int
) -> None:
    asked: list[int] = []
    holds = Holds(relentless_rage=_rage(succeeds, asked, 2), relentless_endurance=endurance)
    harm = take_damage(Vitals(hp=10), Body(100, Mortality.CHARACTER), Hit(30), holds)
    assert (harm.held_by, harm.after.hp, harm.rage_used, asked) == (held_by, left, True, [20])


@pytest.mark.parametrize(
    ("hp", "amount", "ward", "knock_out"),
    [
        (10, 5, False, False),  # no drop
        (0, 5, False, False),  # already down
        (10, 110, False, False),  # killed outright
        (10, 30, True, False),  # the ward goes first
        (10, 30, False, True),  # pulled
    ],
)
def test_when_no_feature_is_used(hp: int, amount: int, ward: bool, knock_out: bool) -> None:
    asked: list[int] = []
    holds = Holds(death_ward=ward, relentless_rage=_rage(True, asked), relentless_endurance=True)
    body = Body(100, Mortality.CHARACTER)
    harm = take_damage(Vitals(hp=hp), body, Hit(amount, knock_out=knock_out), holds)
    assert (asked, harm.rage_used) == ([], False)
    assert harm.held_by is (HeldBy.DEATH_WARD if ward else None)


def _felt(live: _LiveCombat) -> None:
    _damage(live, HERO, combatant(live, HERO).hp_current + 3)


def test_an_orc_holds_on_as_in_the_fight() -> None:
    _, live = start([pc(HERO, species_slug="orc")], seed=1)
    _felt(live)
    harm = take_damage(
        Vitals(hp=40),
        Body(40, Mortality.CHARACTER),
        Hit(43),
        Holds(relentless_endurance=True),
    )
    assert events(live, HeldOn)[-1].hp == harm.after.hp == 1
    assert _feature_use_spent(live, HERO, "relentless-endurance") == 1


def test_a_raging_barbarian_holds_on_as_in_the_fight() -> None:
    barbarian = {"class_slug": "barbarian", "character_level": 11, "hp_max": 100, "hp_current": 30}
    seen = set()
    for seed in range(20):
        handle: CombatHandle
        handle, live = start([pc(HERO, constitution=14, **barbarian)], seed=seed)
        act(handle, HERO, intent_type="use_feature", feature_id="rage")
        _felt(live)
        rolled = [s for s in events(live, SaveRolled) if s.source_id == "relentless-rage"][-1]
        asked: list[int] = []
        harm = take_damage(
            Vitals(hp=30),
            Body(100, Mortality.CHARACTER),
            Hit(33),
            Holds(relentless_rage=_rage(rolled.succeeded, asked)),
        )
        assert (asked, harm.after.hp) == ([rolled.dc], combatant(live, HERO).hp_current)
        assert harm.rage_used
        seen.add(rolled.succeeded)
    assert seen == {True, False}


def test_an_effect_that_kills_without_damage() -> None:
    up = Vitals(hp=12, knocked_out=True)
    warded = kill_outright(up, death_ward=True)
    assert (warded.after, warded.held_by, warded.fate) == (up, HeldBy.DEATH_WARD, None)
    dead = kill_outright(up, death_ward=False)
    assert (dead.after, dead.fate) == (Vitals(hp=0, dead=True), Fate.DIES_OUTRIGHT)
    assert kill_outright(dead.after, death_ward=False).fate is None


# -- Healing and waking. --


@dataclass(frozen=True)
class Heal:
    name: str
    amount: int
    hp: int = 0
    knocked_out: bool = False
    dead: bool = False
    asleep: bool = False  # an effect imposes Unconscious
    # What is expected.
    left: int = 0
    woke: bool = False


HEALS = [
    Heal("from 0", 7, left=7, woke=True),
    Heal("no more than the maximum", 90, left=20, woke=True),
    Heal("nothing regained at 0", 0),
    Heal("a wound closes", 7, hp=5, left=12),
    Heal("a knocked-out creature wakes", 3, hp=1, knocked_out=True, left=4, woke=True),
    Heal("nothing wakes no one", 0, hp=1, knocked_out=True, left=1),
    Heal("an effect keeps it down", 7, asleep=True, left=7),
    Heal("the dead regain nothing", 7, dead=True),
]


def _hurt(case: Heal) -> Vitals:
    return Vitals(
        hp=case.hp,
        dead=case.dead,
        knocked_out=case.knocked_out,
        death_saves=DeathSaveState(successes=2, failures=1),
    )


@pytest.mark.parametrize("case", HEALS, ids=lambda case: case.name)
def test_healing(case: Heal) -> None:
    healed = heal(_hurt(case), 20, case.amount, unconscious_by_effect=case.asleep)
    assert (healed.after.hp, healed.woke) == (case.left, case.woke)
    assert healed.regained == case.left - case.hp
    revived = case.woke or case.asleep
    assert healed.after.death_saves == (
        DeathSaveState() if revived else DeathSaveState(successes=2, failures=1)
    )
    assert healed.after.knocked_out == (case.knocked_out and not revived)


def _unconscious(source_effect_id: str | None) -> ActiveCondition:
    return ActiveCondition(
        condition="unconscious",
        source_entity_id="implied:event",
        scope="combat",
        source_effect_id=source_effect_id,
    )


@pytest.mark.parametrize("case", HEALS, ids=lambda case: case.name)
def test_the_fight_heals_the_same(case: Heal) -> None:
    _, live = start([pc(HERO)], seed=1)
    conditions = []
    if case.hp == 0 or case.knocked_out:
        conditions.append(_unconscious(None))
    if case.asleep:
        _landed(live, HERO, "sleep")
        conditions.append(_unconscious("effect:sleep"))
    _put(
        live,
        HERO,
        case.hp,
        0,
        20,
        is_alive=not case.dead,
        conditions=conditions,
        death_saves=_hurt(case).death_saves.to_dict(),
    )
    if case.knocked_out:
        live.knocked_out_ids.add(HERO)

    _emit(live, HealingApplied(target_id=HERO, amount=case.amount))

    healed = heal(_hurt(case), 20, case.amount, unconscious_by_effect=case.asleep)
    after = combatant(live, HERO)
    assert live.tracked_hp[HERO] == healed.after.hp
    assert events(live, HealingApplied)[-1].regained == healed.regained
    assert (HERO in live.knocked_out_ids) == healed.after.knocked_out
    assert DeathSaveState.from_dict(after.death_saves or {}) == healed.after.death_saves
    names = {c.condition for c in after.conditions}
    assert ("prone" in names) == healed.woke


def test_healing_wakes_a_knocked_out_creature_that_regains_nothing() -> None:
    healed = heal(Vitals(hp=1, knocked_out=True), 1, 5, unconscious_by_effect=False)
    assert (healed.regained, healed.woke, healed.after.knocked_out) == (0, True, False)


def test_a_natural_20_ends_even_what_an_effect_imposes() -> None:
    assert wakes(WakeCause.NATURAL_20, held_by_effect=True)
    assert not wakes(WakeCause.HEALING, held_by_effect=True)
    healed = regain_on_natural_20(
        Vitals(hp=0, death_saves=DeathSaveState(failures=2)), unconscious_by_effect=True
    )
    assert (healed.after, healed.regained, healed.woke) == (Vitals(hp=1), 1, True)
    _, live = start([pc(HERO)], seed=1)
    _put(live, HERO, 0, 0, 40, conditions=[_unconscious("effect:sleep")])
    sleeper = combatant(live, HERO)
    rolled = next(
        result
        for seed in range(200)
        if (result := roll_death_save(sleeper, random.Random(seed))).outcome == "critical_success"
    )
    assert rolled.combatant.hp_current == healed.after.hp
    assert {c.condition for c in rolled.combatant.conditions} == {"prone"}


def test_temporary_hit_points_do_not_add_up() -> None:
    _, live = start([pc(HERO)], seed=1)
    vitals = Vitals(hp=0)
    for amount in (5, 3, 8):
        vitals = gain_temp_hp(vitals, amount)
        _emit(live, TempHpApplied(target_id=HERO, amount=amount))
        assert live.tracked_temp_hp[HERO] == vitals.temp_hp
    assert (vitals.hp, vitals.temp_hp) == (0, 8)
