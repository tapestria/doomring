"""What a creature has to spend: spell slots of both pools, feature uses, item charges
and casts without a slot; what is left of each, what a use costs, and what comes back.

Pure: pools and counts go in, new ones come out. The content (a feature's ``uses``,
an item, an activity, a caster's numbers) is the caller's to load.

What a fight adds stays with the fight: one slot a turn, a cast that moves a mark
without a slot, and whether the spell is prepared.

Where today's results and the SRD differ, the function that differs says so.
"""

from __future__ import annotations

import random
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from dnd5e_srd_data.schema.common import Activity, UsesRecoveryEntry
from dnd5e_srd_data.schema.feature import FeatureUses, RecoveryRule
from dnd5e_srd_data.schema.item import Item, ItemUses

from dnd5e_engine.activities.dice import roll_expr
from dnd5e_engine.rest import (
    FEATURE_USE_COUNTER_PREFIX,
    ITEM_USE_COUNTER_PREFIX,
    SLOTLESS_CAST_COUNTER_PREFIX,
    RecoveryPeriod,
)
from dnd5e_engine.rules.uses import UsesRollData, evaluate_uses_formula

Recovery = Sequence[RecoveryRule | UsesRecoveryEntry]

_MIN_OF_TWO: Final = re.compile(r"^min\(\s*([^,]+?)\s*,\s*([^)]+?)\s*\)$")


def feature_use_key(feature_id: str) -> str:
    return f"{FEATURE_USE_COUNTER_PREFIX}{feature_id}"


def item_use_key(item_id: str, activity_id: str = "") -> str:
    """The item's own count, or that of one activity's uses beside it."""
    key = f"{ITEM_USE_COUNTER_PREFIX}{item_id}"
    return f"{key}:{activity_id}" if activity_id else key


def slotless_cast_key(spell_slug: str) -> str:
    return f"{SLOTLESS_CAST_COUNTER_PREFIX}{spell_slug}"


def fits(cap: int | None, spent: int, cost: int) -> bool:
    """Whether ``cost`` more uses stay within ``cap``; ``None`` is not counted."""
    return cap is None or spent + cost <= cap


def left(cap: int | None, spent: int) -> int | None:
    """The uses left, or ``None`` for what is not counted."""
    return None if cap is None else max(0, cap - spent)


# -- Spell slots --------------------------------------------------------------


class SlotPool(StrEnum):
    SPELLCASTING = "spellcasting"
    PACT = "pact"


@dataclass(frozen=True)
class SlotPools:
    """Slot level to number of slots, one mapping for each feature that gives them."""

    spellcasting: Mapping[int, int]
    pact: Mapping[int, int]


@dataclass(frozen=True)
class TakenSlot:
    pool: SlotPool
    pools: SlotPools


def take_slot(pools: SlotPools, level: int) -> TakenSlot | None:
    """Spend one slot of ``level``, or ``None`` where neither pool has one.

    SRD 5.2 Multiclassing lets either pool's slots pay for either feature's spells and
    names no order. Spellcasting pays first; the caster is not asked.
    """
    if pools.spellcasting.get(level, 0) > 0:
        spellcasting = {**pools.spellcasting, level: pools.spellcasting[level] - 1}
        return TakenSlot(SlotPool.SPELLCASTING, SlotPools(spellcasting, pools.pact))
    if pools.pact.get(level, 0) > 0:
        pact = {**pools.pact, level: pools.pact[level] - 1}
        return TakenSlot(SlotPool.PACT, SlotPools(pools.spellcasting, pact))
    return None


class CastPayment(StrEnum):
    AT_WILL = "at_will"
    SLOTLESS = "slotless"
    SPELLCASTING_SLOT = "spellcasting_slot"
    PACT_SLOT = "pact_slot"


@dataclass(frozen=True)
class PaidCast:
    by: CastPayment
    pools: SlotPools
    uses_spent: Mapping[str, int]


def pay_for_cast(
    spell_slug: str,
    *,
    spell_level: int,
    slot_level: int,
    pools: SlotPools,
    uses_spent: Mapping[str, int],
    at_will: Collection[str],
    slotless: Sequence[str],
) -> PaidCast | None:
    """Pay for a level 1+ spell cast at ``slot_level``, or ``None`` where nothing can.

    SRD 5.2 Magic Initiate: "You can cast it once without a spell slot, and you regain
    the ability to cast it in that way when you finish a Long Rest. You can also cast
    the spell using any spell slots you have." The cast without a slot goes first, at
    the spell's own level only: a slot pays for any spell, that cast for this one. A
    spell has as many such casts as ``slotless`` names it.
    """
    if slot_level < spell_level:
        return None
    if slot_level == spell_level:
        if spell_slug in at_will:
            return PaidCast(CastPayment.AT_WILL, pools, uses_spent)
        key = slotless_cast_key(spell_slug)
        spent = uses_spent.get(key, 0)
        if spent < slotless.count(spell_slug):
            return PaidCast(CastPayment.SLOTLESS, pools, {**uses_spent, key: spent + 1})
    taken = take_slot(pools, slot_level)
    if taken is None:
        return None
    by = CastPayment.PACT_SLOT if taken.pool is SlotPool.PACT else CastPayment.SPELLCASTING_SLOT
    return PaidCast(by, taken.pools, uses_spent)


# -- Feature uses -------------------------------------------------------------


def feature_use_cap(uses: FeatureUses | None, roll_data: UsesRollData) -> int | None:
    """The most uses of a feature, or ``None`` for one that is not counted: no
    ``uses``, no ``max``, a formula that can't be worked out or comes to less than 1."""
    if uses is None or not uses.max.strip():
        return None
    cap = evaluate_uses_formula(uses.max.strip(), roll_data)
    return cap if cap is not None and cap > 0 else None


# -- Item charges -------------------------------------------------------------


def _whole_number(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def item_charge_cap(uses: ItemUses | None, *, copies: int) -> int | None:
    """The most charges of an item, or ``None`` for one that is not counted. An item
    destroyed when used up has its charges once for each copy carried."""
    if uses is None:
        return None
    cap = _whole_number(uses.max)
    if cap is None or not uses.auto_destroy:
        return cap
    return cap * max(1, copies)


def activity_charge_cost(activity: Activity) -> int:
    """The charges one activity spends: its ``itemUses`` targets that are plain
    positive numbers. A negative or rolled target recharges and is no cost.

    Named difference: ``@item.uses.max`` is read as no cost, so the item pays nothing.
    It stands for every use the item has: SRD 5.2 Horn of Valhalla, "Once you use the
    horn, it can't be used again until 7 days have passed."
    """
    costs = (
        _whole_number(target.value)
        for target in activity.consumption.targets
        if target.type == "itemUses"
    )
    return sum(cost for cost in costs if cost is not None and cost > 0)


def charged_activity(item: Item, activity_id: str | None) -> Activity | None:
    """The activity a use of the item is priced by: the one chosen, else the first
    that costs anything, since activities are alternatives."""
    if activity_id:
        return next((a for a in item.activities if a.id == activity_id), None)
    return next((a for a in item.activities if activity_charge_cost(a) > 0), None)


def item_charge_cost(item: Item, activity_id: str | None) -> int:
    """The charges one use of the item spends. One with no activity that is used up
    when used (a Spell Scroll) goes with its one use."""
    activity = charged_activity(item, activity_id)
    if activity is None:
        return int(not item.activities and item.uses is not None and item.uses.auto_destroy)
    return activity_charge_cost(activity)


def activity_own_uses(activity: Activity) -> int | None:
    """How often an activity can be done by its own count, beside the item's charges,
    or ``None``. SRD 5.2 Staff of Thunder and Lightning: "Once one of these properties
    is used, it can't be used again until the next dawn"."""
    if all(target.type != "activityUses" for target in activity.consumption.targets):
        return None
    return _whole_number(activity.uses.max)


def spendable_charges(activity: Activity, *, charges_left: int, cap: int) -> int | None:
    """The most charges one use may spend where the user chooses how many, or ``None``
    where nobody chooses. Only a cast scales: other activities would need extra dice
    for each charge, which nothing resolves. The least a use may spend is its
    ``item_charge_cost``, and a cost of 0 allows no choice; whoever casts also limits
    the spell's level."""
    scaling = activity.consumption.scaling
    if activity.kind != "cast" or not scaling.allowed:
        return None
    ceiling = _charge_ceiling(scaling.max, charges_left=charges_left, cap=cap)
    return charges_left if ceiling is None else min(ceiling, charges_left)


def _charge_ceiling(expression: str, *, charges_left: int, cap: int) -> int | None:
    """``consumption.scaling.max``: a number, ``@item.uses.value`` (what is left),
    ``@item.uses.max``, or ``min`` of two of them. ``None`` for anything else."""

    def term(token: str) -> int | None:
        named = {"@item.uses.value": charges_left, "@item.uses.max": cap}
        return named[token] if token in named else _whole_number(token)

    text = expression.strip()
    match = _MIN_OF_TWO.match(text)
    if match is None:
        return term(text)
    first, second = term(match.group(1).strip()), term(match.group(2).strip())
    return None if first is None or second is None else min(first, second)


# -- What comes back ----------------------------------------------------------


def recover(
    uses_spent: Mapping[str, int],
    period: RecoveryPeriod,
    *,
    recovery: Mapping[str, Recovery] | None,
    rng: random.Random | None,
) -> dict[str, int]:
    """The spent counts after ``period``, for the counts of features, items and casts
    without a slot; any other key is left out. Features come first, then items, which
    is the order their recharge dice are drawn in.

    ``recovery`` maps a counter key to its ``uses.recovery`` rules. Without the mapping
    every feature and item count returns to 0. With it, a count with no rule for the
    period stays as it is.

    SRD 5.2 Magic Initiate: a cast without a slot comes back "when you finish a Long
    Rest". Named difference: all of them do only then, Signature Spells too, though the
    SRD says "until you finish a Short or Long Rest".
    """
    after: dict[str, int] = {}
    for prefix in (FEATURE_USE_COUNTER_PREFIX, ITEM_USE_COUNTER_PREFIX):
        for key, spent in uses_spent.items():
            if key.startswith(prefix):
                after[key] = (
                    0 if recovery is None else _regain(spent, period, recovery.get(key, ()), rng)
                )
    for key, spent in uses_spent.items():
        if key.startswith(SLOTLESS_CAST_COUNTER_PREFIX):
            after[key] = 0 if period == "lr" else spent
    return after


def _regain(spent: int, period: RecoveryPeriod, rules: Recovery, rng: random.Random | None) -> int:
    """What stays spent under the first rule of ``period``. A formula that is no number
    is rolled; without ``rng``, or where it is no dice either, nothing comes back."""
    rule = next((r for r in rules if r.period == period), None)
    if rule is None:
        return spent
    if rule.type == "recoverAll":
        return 0
    if rule.type != "formula":
        return spent
    regained = _whole_number(rule.formula)
    if regained is None:
        if rng is None:
            return spent
        try:
            regained = roll_expr(rule.formula, rng)
        except ValueError:
            return spent
    return max(0, spent - regained)


__all__ = [
    "CastPayment",
    "PaidCast",
    "Recovery",
    "SlotPool",
    "SlotPools",
    "TakenSlot",
    "activity_charge_cost",
    "activity_own_uses",
    "charged_activity",
    "feature_use_cap",
    "feature_use_key",
    "fits",
    "item_charge_cap",
    "item_charge_cost",
    "item_use_key",
    "left",
    "pay_for_cast",
    "recover",
    "slotless_cast_key",
    "spendable_charges",
    "take_slot",
]
