"""Items and monsters a table makes from published ones, and what a stat block's numbers come to.

Nothing here reads content: the caller looks an entry up and hands it in.
"""

from __future__ import annotations

import random
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import get_args

from dnd5e_srd_data.schema.common import (
    Activity,
    AttackActivity,
    CastActivity,
    CheckActivity,
    DamageActivity,
    DamagePart,
    DamagePartBlock,
    SaveActivity,
    SaveDcBlock,
)
from dnd5e_srd_data.schema.item import ItemRarity, Weapon
from dnd5e_srd_data.schema.monster import Monster, MonsterAction

from dnd5e_engine.activities.actor_stats import ABILITY_CODES
from dnd5e_engine.activities.conjuration import SUMMONED_STAT_BLOCKS, UNSUMMONED_ROLL_DATA
from dnd5e_engine.activities.dice import RolledDice, rolled_damage_part, rolled_expr
from dnd5e_engine.creature.numbers import CreatureNumbers
from dnd5e_engine.events import DamageType
from dnd5e_engine.rules.dice import ability_modifier
from dnd5e_engine.specs import EncounterMemberSpec, Side

# -- Items --

_SLUG_SEPARATORS = re.compile(r"[^a-z0-9]+")
# No published slug starts so, which keeps a made item from standing in for one.
_HOMEBREW_PREFIX = "hb-"
# The text may come from a player, and every hit rolls each die: no count is without a limit.
_DICE = re.compile(r"[1-9][0-9]?d(?:4|6|8|10|12|20|100)(?:[+-][0-9]{1,2})?")

# SRD 5.2 Magic Item Rarities and Values, in GP. An Artifact is "Priceless".
_VALUE_GP: Mapping[ItemRarity, float | None] = {
    ItemRarity.COMMON: 100,
    ItemRarity.UNCOMMON: 400,
    ItemRarity.RARE: 4_000,
    ItemRarity.VERY_RARE: 40_000,
    ItemRarity.LEGENDARY: 200_000,
    ItemRarity.ARTIFACT: None,
}


class ForgeError(ValueError):
    """A recipe that makes no valid entry."""


def value_of(rarity: ItemRarity, *, consumable: bool) -> float | None:
    """What a magic item of ``rarity`` is worth in GP, without the item it is made from.

    SRD 5.2: "Halve the value for a consumable item other than a Spell Scroll." A
    Spell Scroll is worth "double what it costs to scribe the scroll", which no
    rarity tells, so it is not asked here.
    """
    value = _VALUE_GP[rarity]
    if value is None:
        return None
    return value / 2 if consumable else value


def forge_item(
    *,
    name: str,
    base: Weapon,
    bonus: int = 0,
    extra_damage: DamagePart | None = None,
) -> Weapon:
    """``base`` under a new name, with ``bonus`` more magic and one more damage part.

    All else stays the base's, its price, rarity and ``magical`` mark included.
    """
    slug = _SLUG_SEPARATORS.sub("-", name.strip().lower()).strip("-")
    if not slug:
        raise ForgeError(f"name {name!r} does not yield a usable slug")
    parts = list(base.damage_parts)
    if extra_damage is not None:
        if not _DICE.fullmatch(extra_damage.dice):
            raise ForgeError(
                f"extra damage dice {extra_damage.dice!r} are not 'NdM[+/-B]': at "
                "most 99 dice of a size the rules have, and a bonus under 100"
            )
        if extra_damage.damage_type not in get_args(DamageType):
            raise ForgeError(f"{extra_damage.damage_type!r} is no damage type")
        parts.append(extra_damage)
    made = base.model_copy(
        update={
            "slug": f"{_HOMEBREW_PREFIX}{slug}",
            "name": name,
            "magical_bonus": base.magical_bonus + bonus,
            "damage_parts": parts,
        }
    )
    # ``model_copy`` validates nothing, and ``magical_bonus`` may not go below 0.
    try:
        return Weapon.model_validate_json(made.model_dump_json())
    except ValueError as exc:
        raise ForgeError(f"invalid forged item: {exc}") from exc


# -- Monsters --


def forge_monster(
    monster: Monster,
    *,
    entity_id: str,
    name: str,
    zone_id: str,
    side: Side = "encounter",
    is_surprised: bool = False,
) -> EncounterMemberSpec:
    """``monster`` as it enters a fight: at full Hit Points, with its own defences
    and an Initiative the engine rolls. The grid has no altitude, so a creature
    that flies faster than it walks moves at its Fly Speed."""
    return EncounterMemberSpec(
        entity_id=entity_id,
        entity_type="Monster",
        name=name,
        side=side,
        initiative=None,
        is_surprised=is_surprised,
        hp_current=monster.hp,
        hp_max=monster.hp,
        ac=monster.ac or 10,
        dexterity=monster.ability_scores.dex,
        zone_id=zone_id,
        monster_template_slug=monster.slug,
        creature_type=str(monster.creature_type),
        damage_resistances=list(monster.damage_resistances),
        # An SRD 5.2 stat block's Resistance holds against magic weapons and spells too.
        physical_resistances_nonmagical_only=False,
        damage_immunities=list(monster.damage_immunities),
        damage_vulnerabilities=list(monster.damage_vulnerabilities),
        condition_immunities=list(monster.condition_immunities),
        base_speed=max(monster.movement.walk or 0, monster.movement.fly or 0),
    )


# -- A stat block's numbers --


@dataclass(frozen=True)
class DiceTerm:
    count: int
    size: int


@dataclass(frozen=True)
class DamageNumbers:
    """One part of what an activity deals: "13 (2d8 + 4) Piercing"."""

    # More than one: the attacker chooses, and deals the first if it does not.
    damage_types: tuple[str, ...]
    dice: tuple[DiceTerm, ...]
    bonus: int

    @property
    def average(self) -> int:
        """The mean rounded down, the way a stat block prints it. A few print another
        number than their dice and scores make; the tests list those found."""
        doubled = sum(term.count * (term.size + 1) for term in self.dice) + 2 * self.bonus
        return max(doubled // 2, 0)


@dataclass(frozen=True)
class ActivityNumbers:
    """``None``: the activity has no such roll, or the number is its summoner's.

    A cast gives its caster's spell attack bonus and spell save DC both, whichever
    of them the spell rolls: the spell is not at hand here.
    """

    action: str
    activity_id: str
    to_hit: int | None
    save_dc: int | None
    # Of an ability check against the activity. A grapple's is the ``escape_dcs`` one:
    # the check's own ignores a DC that the action states (the Aboleth's).
    check_dc: int | None
    damage: tuple[DamageNumbers, ...]


@dataclass(frozen=True)
class StatBlockNumbers:
    activities: tuple[ActivityNumbers, ...]
    # By action slug, for the actions that grapple.
    escape_dcs: Mapping[str, int]


@dataclass(frozen=True)
class _Rolls:
    """What a stat block rolls with in a fight."""

    modifiers: Mapping[str, int]
    proficiency_bonus: int
    passive_athletics: int
    # A block that a spell summons prints its summoner's numbers (SRD 5.2 Draconic
    # Spirit, Rend: "Bonus equals your spell attack modifier"). With no summoner
    # the fight gives it no ability modifiers, a Proficiency Bonus of 2 and this
    # DC for every save.
    summoned_save_dc: int | None
    summon_tokens: Mapping[str, int]


def _rolls_of(monster: Monster) -> _Rolls:
    numbers = CreatureNumbers.from_stat_block(monster)
    athletics = numbers.check_modifier("str", "athletics").total
    if monster.slug in SUMMONED_STAT_BLOCKS:
        return _Rolls(dict.fromkeys(ABILITY_CODES, 0), 2, 10, 8, {})
    summon = UNSUMMONED_ROLL_DATA.get(monster.slug)
    tokens = (
        {}
        if summon is None
        else {
            "@flags.dnd5e.summon.level": summon.level,
            "@flags.dnd5e.summon.mod": summon.mod,
        }
    )
    return _Rolls(
        {code: numbers.ability_modifier(code) for code in ABILITY_CODES},
        numbers.proficiency_bonus,
        10 + athletics,
        None,
        tokens,
    )


_REFERENCE = re.compile(r"@[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")
_ABILITY_MOD = re.compile(r"@abilities\.([a-z]{3})\.mod")
# "(5 - 4)d4": a computed count of dice, which the dice parser takes only as one number.
_COUNT_IN_PARENS = re.compile(r"\(\s*(\d+(?:\s*[+-]\s*\d+)*)\s*\)(?=d\d)")


def _filled(formula: str, rolls: _Rolls, ability: str | None) -> str:
    """``formula`` with the numbers of the stat block in place of its references,
    as ``activities/formula`` fills them; the tests hold the two equal."""

    def number(match: re.Match[str]) -> str:
        reference = match.group(0)
        if reference == "@mod" and ability is not None:
            return str(rolls.modifiers.get(ability, 0))
        if reference == "@prof":
            return str(rolls.proficiency_bonus)
        if reference == "@skills.ath.passive":
            return str(rolls.passive_athletics)
        if found := _ABILITY_MOD.fullmatch(reference):
            return str(rolls.modifiers[found.group(1)])
        if reference in rolls.summon_tokens:
            return str(rolls.summon_tokens[reference])
        raise ValueError(f"a stat block has no number for {reference!r}")

    def count(match: re.Match[str]) -> str:
        terms = re.findall(r"[+-]?\d+", match.group(1).replace(" ", ""))
        return str(sum(int(term) for term in terms))

    return _COUNT_IN_PARENS.sub(count, _REFERENCE.sub(number, formula))


def _flat(formula: str, rolls: _Rolls, ability: str | None) -> int:
    rolled = rolled_expr(_filled(formula, rolls, ability), random.Random(0))
    if rolled.dice:
        raise ValueError(f"{formula!r} rolls dice, so it states no one number")
    return rolled.flat_bonus


def _damage_numbers(
    part: DamagePartBlock, rolls: _Rolls, ability: str | None
) -> DamageNumbers | None:
    # The fight skips a part without a type, so it deals nothing here either.
    if not part.types:
        return None
    filled = part.model_copy(
        update={
            "bonus": _filled(part.bonus, rolls, ability),
            "custom": part.custom.model_copy(
                update={"formula": _filled(part.custom.formula, rolls, ability)}
            ),
        }
    )
    # Only the sizes and counts of the dice are read, so the faces drawn don't matter.
    rolled: RolledDice = rolled_damage_part(filled, random.Random(0))
    if any(group.role != "damage" for group in rolled.dice):
        raise ValueError(f"{part.custom.formula!r} counts its rolls, so it states no dice")
    return DamageNumbers(
        damage_types=tuple(part.types),
        dice=tuple(
            DiceTerm(len(group.faces) * group.multiplier, group.die_size) for group in rolled.dice
        ),
        bonus=rolled.flat_bonus,
    )


def _all_damage(
    parts: list[DamagePartBlock], rolls: _Rolls, ability: str | None
) -> tuple[DamageNumbers, ...]:
    return tuple(
        numbers for part in parts if (numbers := _damage_numbers(part, rolls, ability)) is not None
    )


def _attack(action: str, activity: AttackActivity, rolls: _Rolls) -> ActivityNumbers:
    # An attack that names no ability takes the weapon's default, as Foundry does.
    ability = activity.attack.ability or (
        "dex" if activity.attack.type.value == "ranged" else "str"
    )
    bonus = _flat(activity.attack.bonus, rolls, ability) if activity.attack.bonus else 0
    if not activity.attack.flat:
        # "none" is how the dataset writes an attack that adds no modifier.
        bonus += rolls.modifiers.get(ability, 0) + rolls.proficiency_bonus
    parts = list(activity.damage.parts)
    # The dataset leaves a stat block's own modifier out of an attack's first part,
    # the Wolf's 1d6. A summoned block with no summoner gets none back.
    if (
        rolls.summoned_save_dc is None
        and activity.damage.include_base
        and parts
        and parts[0].number
        and parts[0].denomination
        and not any("@mod" in p.bonus or "@mod" in p.custom.formula for p in parts)
    ):
        with_mod = f"{parts[0].bonus} + @mod" if parts[0].bonus else "@mod"
        parts[0] = parts[0].model_copy(update={"bonus": with_mod})
    return ActivityNumbers(
        action, activity.id, bonus, None, None, _all_damage(parts, rolls, ability)
    )


def _stated_dc(dc: SaveDcBlock, rolls: _Rolls) -> int | None:
    if dc.calculation in ABILITY_CODES:
        return 8 + rolls.proficiency_bonus + rolls.modifiers[dc.calculation]
    # "spellcasting" in a stat block's own save or check is its summoner's DC. A
    # formula with "@mod" and no ability has nothing to fill it with, and the
    # fight refuses it (Horned Devil's check to stanch a wound, printed "DC 17").
    if dc.calculation == "spellcasting" or not dc.formula or "@mod" in dc.formula:
        return None
    if dc.calculation not in ("flat", ""):
        raise ValueError(f"unknown DC calculation {dc.calculation!r}")
    return _flat(dc.formula, rolls, None)


def _cast(action: str, activity: CastActivity, monster: Monster, rolls: _Rolls) -> ActivityNumbers:
    """The spell attack and save DC the block casts this spell with. A fight reads
    ``spell.challenge`` for the spell of an item alone, never for a stat block's."""
    ability = activity.spell.ability or monster.spellcasting_ability
    to_hit = save_dc = None
    if ability:
        to_hit = rolls.proficiency_bonus + rolls.modifiers[ability]
        save_dc = 8 + to_hit
    return ActivityNumbers(action, activity.id, to_hit, save_dc, None, ())


def _activity_numbers(
    action: MonsterAction, activity: Activity, monster: Monster, rolls: _Rolls
) -> ActivityNumbers | None:
    """``None`` for a kind that states none of these numbers."""
    if isinstance(activity, AttackActivity):
        return _attack(action.slug, activity, rolls)
    if isinstance(activity, CastActivity):
        return _cast(action.slug, activity, monster, rolls)
    if isinstance(activity, SaveActivity):
        # SRD 5.2 prints a save action's damage with the ability behind its DC.
        calculation = activity.save.dc.calculation
        ability = calculation if calculation in ABILITY_CODES else None
        save_dc = rolls.summoned_save_dc or _stated_dc(activity.save.dc, rolls)
        damage = _all_damage(activity.damage.parts, rolls, ability)
        return ActivityNumbers(action.slug, activity.id, None, save_dc, None, damage)
    if isinstance(activity, CheckActivity):
        check_dc = _stated_dc(activity.check.dc, rolls)
        return ActivityNumbers(action.slug, activity.id, None, None, check_dc, ())
    if isinstance(activity, DamageActivity):
        damage = _all_damage(activity.damage.parts, rolls, None)
        return ActivityNumbers(action.slug, activity.id, None, None, None, damage)
    return None


def _escape_dcs(monster: Monster, actions: list[MonsterAction]) -> dict[str, int]:
    """SRD 5.2 prints the DC to escape: 10 plus the Athletics modifier, unless the
    action states another. The fight adds the Athletics total as the block prints it,
    which for a made monster need not be the one that its training makes."""
    athletics = monster.skills.athletics
    if athletics is None:
        athletics = ability_modifier(monster.ability_scores.str)
    return {
        action.slug: given.escape_dc or 10 + athletics
        for action in actions
        if action.outcome is not None
        for given in action.outcome.conditions
        if given.condition == "grappled"
    }


def stat_block_numbers(monster: Monster) -> StatBlockNumbers:
    """The to-hit, damage, DCs of saves and checks and escape DCs that a fight
    rolls ``monster``'s actions with, before any effect on it.

    The spells it casts bring their own damage, which is not here.
    """
    rolls = _rolls_of(monster)
    actions = [
        *monster.special_abilities,
        *monster.actions,
        *monster.legendary_actions,
        *monster.lair_actions,
    ]
    return StatBlockNumbers(
        activities=tuple(
            numbers
            for action in actions
            for activity in action.activities
            if (numbers := _activity_numbers(action, activity, monster, rolls)) is not None
        ),
        escape_dcs=_escape_dcs(monster, actions),
    )


__all__ = [
    "ActivityNumbers",
    "DamageNumbers",
    "DiceTerm",
    "ForgeError",
    "StatBlockNumbers",
    "forge_item",
    "forge_monster",
    "stat_block_numbers",
    "value_of",
]
