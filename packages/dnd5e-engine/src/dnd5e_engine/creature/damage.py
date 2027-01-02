"""Harm and healing of one creature: what a hit or a heal changes of it.

Every function takes what the creature has and returns it changed, beside what
happened. None rolls a die but the ones its caller hands it, and none writes
anything. Conditions, effects and Concentration are the caller's: a result says
what is due on them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Literal

from dnd5e_engine.death_saves import DeathSaveState
from dnd5e_engine.events import DamageAdjustment, DamageType

# -- Defences. --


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


# -- What a creature has, and what decides how harm lands on it. --


@dataclass(frozen=True)
class Vitals:
    hp: int
    temp_hp: int = 0
    dead: bool = False
    # SRD 5.2 Knocking Out a Creature, which leaves 1 Hit Point and no death saves.
    knocked_out: bool = False
    # Never changed in place: a result holds its own.
    death_saves: DeathSaveState = field(default_factory=DeathSaveState)


class Mortality(StrEnum):
    """What 0 Hit Points mean for a creature."""

    CHARACTER = "character"
    # A monster the Game Master treats "like a character": it makes death saves.
    LIKE_A_CHARACTER = "like_a_character"
    MONSTER = "monster"
    # It "disappears when it drops to 0 Hit Points", whoever made it drop.
    SUMMON = "summon"


@dataclass(frozen=True)
class Body:
    hp_max: int
    mortality: Mortality
    hostile: bool = False  # to the characters
    unconscious_immune: bool = False


@dataclass(frozen=True)
class Hit:
    """One hit or other instance of damage, all its types together, after every
    defence and reduction."""

    amount: int
    critical: bool = False
    knock_out: bool = False  # a melee blow whose dealer pulls it
    by_a_character: bool = False  # or by a character's summon


@dataclass(frozen=True)
class RelentlessRage:
    """A raging barbarian with the feature and a use of it left."""

    uses_spent: int
    barbarian_level: int
    save: Callable[[int], bool]  # the Constitution save against this DC


@dataclass(frozen=True)
class Holds:
    """What may keep a creature from 0 Hit Points."""

    # Its save is rolled with the damage, before the hit lands.
    undead_fortitude_held: bool = False
    death_ward: bool = False
    relentless_rage: RelentlessRage | None = None
    relentless_endurance: bool = False  # with a use left


# -- What happened. --


class HeldBy(StrEnum):
    UNDEAD_FORTITUDE = "undead_fortitude"
    DEATH_WARD = "death_ward"
    RELENTLESS_RAGE = "relentless_rage"
    RELENTLESS_ENDURANCE = "relentless_endurance"


class Fate(StrEnum):
    """What a hit did to a creature beyond taking Hit Points."""

    KNOCKED_OUT = "knocked_out"
    FALLS_UNCONSCIOUS = "falls_unconscious"  # dropped to 0, death saves begin
    FAILS_DEATH_SAVES = "fails_death_saves"  # hit at 0, and still there
    DIES = "dies"  # a monster at 0
    DIES_OUTRIGHT = "dies_outright"  # Massive Damage, or an effect that just kills
    DIES_OF_DEATH_SAVES = "dies_of_death_saves"  # the third failure, from damage
    LEAVES = "leaves"  # a summon disappears


@dataclass(frozen=True)
class Harm:
    before: Vitals
    after: Vitals
    absorbed: int = 0  # by Temporary Hit Points
    held_by: HeldBy | None = None  # Death Ward is used up by this
    rage_used: bool = False  # a use of Relentless Rage, whether or not it held
    fate: Fate | None = None
    # The save a creature that concentrates owes for this damage.
    concentration_dc: int | None = None


# -- Harm. --


def take_damage(vitals: Vitals, body: Body, hit: Hit, holds: Holds) -> Harm:
    """SRD 5.2 Temporary Hit Points: "those points are lost first, and any leftover
    damage carries over to your Hit Points." A form that ends with its Temporary Hit
    Points is the caller's to end, on ``after.temp_hp``, and ``holds`` are those of
    the creature it is then."""
    absorbed = min(vitals.temp_hp, hit.amount)
    through = hit.amount - absorbed
    hp = max(0, vitals.hp - through)
    held_by, rage_used = None, False
    # A creature that an earlier hit brought to 0 stays down.
    if holds.undead_fortitude_held and vitals.hp > 0 and hp == 0:
        held_by, hp = HeldBy.UNDEAD_FORTITUDE, 1
    if hp == 0 < vitals.hp and not hit.knock_out:
        held_by, hp, rage_used = _hold_on(body, holds, through - vitals.hp)
    # "When you would reduce a creature to 0 Hit Points with a melee attack, you can
    # instead reduce the creature to 1 Hit Point."
    pulled = (
        hit.knock_out
        and hp == 0 < vitals.hp
        and not vitals.dead
        and body.mortality is not Mortality.SUMMON
    )
    after = replace(vitals, hp=1 if pulled else hp, temp_hp=vitals.temp_hp - absorbed)
    fate = None
    if pulled:
        # Immunity: "it doesn't affect you in any way", so it stands at 1 Hit Point.
        if not body.unconscious_immune:
            after = replace(after, knocked_out=True)
            fate = Fate.KNOCKED_OUT
    elif hp == 0 and not vitals.dead:
        after, fate = _at_zero(after, body, hit, through=through, hp_before=vitals.hp)
    return Harm(
        before=vitals,
        after=after,
        absorbed=absorbed,
        held_by=held_by,
        rage_used=rage_used,
        fate=fate,
        concentration_dc=_concentration_dc(hit.amount),
    )


def _concentration_dc(damage: int) -> int | None:
    """SRD 5.2 Concentration: "The DC equals 10 or half the damage taken (round down),
    whichever number is higher, up to a maximum DC of 30." Damage that Temporary Hit
    Points took was taken; damage an Immunity stopped was not."""
    return min(30, max(10, damage // 2)) if damage > 0 else None


def _hold_on(body: Body, holds: Holds, over: int) -> tuple[HeldBy | None, int, bool]:
    """What holds a creature that ``over`` damage beyond its Hit Points would drop,
    the Hit Points it has then, and whether Relentless Rage was used.

    SRD 5.2 Death Ward: "the target instead drops to 1 Hit Point, and the spell ends",
    however much damage it was. The features need a creature that is not "killed
    outright". Nobody would rather fall, so both are used as they can be, first the
    one that comes back with a Short Rest."""
    if holds.death_ward:
        return HeldBy.DEATH_WARD, 1, False
    if over >= body.hp_max:
        return None, 0, False
    rage = holds.relentless_rage
    # Relentless Rage: "make a DC 10 Constitution saving throw ... Each time you use
    # this feature after the first, the DC increases by 5."
    if rage is not None and rage.save(10 + 5 * rage.uses_spent):
        # "your Hit Points instead change to a number equal to twice your Barbarian level"
        return HeldBy.RELENTLESS_RAGE, 2 * rage.barbarian_level, True
    if holds.relentless_endurance:
        return HeldBy.RELENTLESS_ENDURANCE, 1, rage is not None
    return None, 0, rage is not None


def _at_zero(
    vitals: Vitals, body: Body, hit: Hit, *, through: int, hp_before: int
) -> tuple[Vitals, Fate | None]:
    """The fate of a living creature that ``through`` damage leaves at 0 Hit Points.

    A named difference: SRD 5.2 leaves it to the Game Master whether a monster is
    treated like a character. A hostile one that is still dies of a character's
    damage, whose player could have pulled the blow."""
    up = replace(vitals, knocked_out=False)
    dead = replace(up, dead=True)
    if body.mortality is Mortality.SUMMON:
        return up, Fate.LEAVES
    slain = body.hostile and hit.by_a_character and through > 0
    if body.mortality is Mortality.MONSTER or (
        body.mortality is Mortality.LIKE_A_CHARACTER and slain
    ):
        return dead, Fate.DIES
    # Massive Damage: "the character dies if the remainder equals or exceeds their Hit
    # Point maximum." At 0: "If the damage equals or exceeds your Hit Point maximum,
    # you die." A named difference: neither kills a monster treated like a character.
    if body.mortality is Mortality.CHARACTER and through - hp_before >= body.hp_max:
        return dead, Fate.DIES_OUTRIGHT
    if hp_before > 0:
        return up, Fate.FALLS_UNCONSCIOUS
    if through <= 0:
        return up, None
    # "If you take any damage while you have 0 Hit Points, you suffer a Death Saving
    # Throw failure. If the damage is from a Critical Hit, you suffer two failures".
    saves = replace(up.death_saves)
    if saves.apply_damage_while_unconscious(hit.critical) == "dead":
        return replace(dead, death_saves=saves), Fate.DIES_OF_DEATH_SAVES
    return replace(up, death_saves=saves), Fate.FAILS_DEATH_SAVES


def kill_outright(vitals: Vitals, *, death_ward: bool) -> Harm:
    """An effect that kills without damage. SRD 5.2 Death Ward: "that effect is instead
    negated against the target, and the spell ends."""
    if death_ward:
        return Harm(before=vitals, after=vitals, held_by=HeldBy.DEATH_WARD)
    if vitals.dead:
        return Harm(before=vitals, after=vitals)
    after = replace(vitals, hp=0, dead=True, knocked_out=False)
    return Harm(before=vitals, after=after, fate=Fate.DIES_OUTRIGHT)


# -- Healing and waking. --


class WakeCause(StrEnum):
    HEALING = "healing"
    NATURAL_20 = "natural_20"  # on a death save


def wakes(cause: WakeCause, *, held_by_effect: bool) -> bool:
    """Whether a creature that regains Hit Points stops being Unconscious. It is then
    Prone: "When this condition ends, you remain Prone."

    An Unconscious that a running effect imposes outlasts healing. A named difference:
    a natural 20 on a death save ends that one too, while SRD 5.2 only has the
    creature regain 1 Hit Point."""
    return cause is WakeCause.NATURAL_20 or not held_by_effect


@dataclass(frozen=True)
class Healing:
    before: Vitals
    after: Vitals
    regained: int = 0
    woke: bool = False  # no longer Unconscious, and Prone


def heal(vitals: Vitals, hp_max: int, amount: int, *, unconscious_by_effect: bool) -> Healing:
    """SRD 5.2 Healing: "Your Hit Points can't exceed your Hit Point maximum". A dead
    creature "can't regain them".

    A named difference: healing wakes a knocked-out creature already at its maximum,
    which regains nothing, while SRD 5.2 keeps it Unconscious "until it regains any
    Hit Points"."""
    if vitals.dead:
        return Healing(before=vitals, after=vitals)
    regained = min(amount, hp_max - vitals.hp)
    after = replace(vitals, hp=vitals.hp + regained)
    if not (vitals.hp == 0 < after.hp or (vitals.knocked_out and amount > 0)):
        return Healing(before=vitals, after=after, regained=regained)
    # "The number of both is reset to zero when you regain any Hit Points".
    after = replace(after, knocked_out=False, death_saves=DeathSaveState())
    woke = wakes(WakeCause.HEALING, held_by_effect=unconscious_by_effect)
    return Healing(before=vitals, after=after, regained=regained, woke=woke)


def regain_on_natural_20(vitals: Vitals, *, unconscious_by_effect: bool) -> Healing:
    """SRD 5.2 Death Saving Throws: "If you roll a 20 on the d20, you regain 1 Hit
    Point." For a creature at 0 Hit Points that rolled it."""
    after = replace(vitals, hp=1, death_saves=DeathSaveState())
    woke = wakes(WakeCause.NATURAL_20, held_by_effect=unconscious_by_effect)
    return Healing(before=vitals, after=after, regained=1, woke=woke)


def gain_temp_hp(vitals: Vitals, amount: int) -> Vitals:
    """SRD 5.2 Temporary Hit Points: "you decide whether to keep the ones you have or
    to gain the new ones." A named difference: nobody is asked, the higher is kept.
    They wake nobody: "Only true healing can save you" from Unconscious."""
    return replace(vitals, temp_hp=max(vitals.temp_hp, amount))


__all__ = [
    "Body",
    "DamageDefenses",
    "Defended",
    "Fate",
    "Harm",
    "Healing",
    "HeldBy",
    "Hit",
    "Holds",
    "Mortality",
    "RelentlessRage",
    "Vitals",
    "WakeCause",
    "after_defenses",
    "gain_temp_hp",
    "heal",
    "kill_outright",
    "regain_on_natural_20",
    "take_damage",
    "wakes",
]
